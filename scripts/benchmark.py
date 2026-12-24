"""End-to-end ClaimGuard AI benchmark: 10k, 100k, 500k, and 1,000,000 claim lines.

Measures rule index build, CSV read/parse, deterministic evaluation, output write,
total end-to-end time, throughput (lines/sec), chunk median/p95 latency, and
peak RSS memory. Uses synthetic rules/claims — never claims CMS accuracy.
"""

from __future__ import annotations

import csv
import json
import platform
import resource
import statistics
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from app.engine import build_snapshot, evaluate  # noqa: E402

PTP_RULE_COUNT = 200_000
MUE_RULE_COUNT = 15_275  # matches real Q1 2027 practitioner MUE row count
SIZES = [10_000, 100_000, 500_000, 1_000_000]
CHUNK_SIZE = 10_000  # batch unit representing natural beneficiary/provider/day shards


def _peak_rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def _build_synthetic_rules():
    ptp = []
    for i in range(PTP_RULE_COUNT):
        c1 = f"C{i % 4000:04d}"
        c2 = f"D{(i // 4000) * 10 + (i % 50):04d}"
        ptp.append({
            "rule_id": f"BP-{i:06d}",
            "setting": "practitioner",
            "column1": c1,
            "column2": c2,
            "effective": "2026-01-01",
            "deletion": None,
            "ccmi": "0" if i % 2 == 0 else "1",
        })
    # Ensure distinct (c1, c2) pairs without overlaps
    seen = set()
    dedup_ptp = []
    for r in ptp:
        k = (r["column1"], r["column2"])
        if k in seen or r["column1"] == r["column2"]:
            continue
        seen.add(k)
        dedup_ptp.append(r)

    mue = []
    for i in range(MUE_RULE_COUNT):
        mue.append({
            "rule_id": f"BM-{i:05d}",
            "setting": "practitioner",
            "code": f"C{i:04d}" if i < 4000 else f"M{i:05d}",
            "value": 2 + (i % 3),
            "mai": "1" if i % 10 == 0 else ("2" if i % 3 == 0 else "3"),
            "start": "2026-01-01",
            "end": "2026-03-31",
        })
    return dedup_ptp, mue


def _write_claim_csv(path: Path, n_lines: int) -> None:
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["claim_id", "line_no", "beneficiary_id", "provider_id", "setting", "code", "date_of_service", "units", "modifiers"])
        codes_c = [f"C{i:04d}" for i in range(200)]
        codes_d = [f"D{i:04d}" for i in range(50)]
        for i in range(n_lines):
            claim_idx = i // 5
            line_no = (i % 5) + 1
            bene = f"B{claim_idx:06d}"
            prov = f"P{claim_idx % 50:03d}"
            code = codes_c[claim_idx % 200] if line_no == 1 else codes_d[i % 50]
            dos = f"2026-02-{(claim_idx % 20) + 1:02d}"
            units = 4 if (i % 37 == 0) else 1
            mod = "59" if (i % 11 == 0) else ""
            w.writerow([f"CLM{claim_idx:06d}", line_no, bene, prov, "practitioner", code, dos, units, mod])


def run_size(snap, tmp_dir: Path, n_lines: int) -> dict:
    in_csv = tmp_dir / f"claims_{n_lines}.csv"
    out_jsonl = tmp_dir / f"results_{n_lines}.jsonl"
    _write_claim_csv(in_csv, n_lines)

    read_t = 0.0
    eval_t = 0.0
    write_t = 0.0
    chunk_latencies_ms = []
    flag_count = 0
    review_count = 0
    total_results = 0

    t_start = time.perf_counter()
    with open(in_csv, newline="") as fin, open(out_jsonl, "w") as fout:
        reader = csv.reader(fin)
        next(reader)  # skip header
        batch = []
        t_read0 = time.perf_counter()
        for row in reader:
            mods = (row[8],) if row[8] else ()
            batch.append({
                "claim_id": row[0],
                "line_no": int(row[1]),
                "beneficiary_id": row[2],
                "provider_id": row[3],
                "setting": row[4],
                "code": row[5],
                "date_of_service": row[6],
                "units": int(row[7]),
                "modifiers": mods,
            })
            if len(batch) >= CHUNK_SIZE:
                read_t += time.perf_counter() - t_read0
                t_e0 = time.perf_counter()
                res = evaluate(snap, batch, batch_complete=True)
                dt_e = time.perf_counter() - t_e0
                eval_t += dt_e
                chunk_latencies_ms.append(dt_e * 1000.0)
                t_w0 = time.perf_counter()
                for item in res:
                    fout.write(json.dumps(item) + "\n")
                    if item["status"] == "flag":
                        flag_count += 1
                    elif item["status"] == "review_required":
                        review_count += 1
                write_t += time.perf_counter() - t_w0
                total_results += len(res)
                batch = []
                t_read0 = time.perf_counter()
        if batch:
            read_t += time.perf_counter() - t_read0
            t_e0 = time.perf_counter()
            res = evaluate(snap, batch, batch_complete=True)
            dt_e = time.perf_counter() - t_e0
            eval_t += dt_e
            chunk_latencies_ms.append(dt_e * 1000.0)
            t_w0 = time.perf_counter()
            for item in res:
                fout.write(json.dumps(item) + "\n")
                if item["status"] == "flag":
                    flag_count += 1
                elif item["status"] == "review_required":
                    review_count += 1
            write_t += time.perf_counter() - t_w0
            total_results += len(res)
    total_t = time.perf_counter() - t_start

    in_csv.unlink(missing_ok=True)
    out_jsonl.unlink(missing_ok=True)

    sorted_lat = sorted(chunk_latencies_ms)
    p95_idx = min(len(sorted_lat) - 1, int(0.95 * len(sorted_lat)))
    return {
        "lines": n_lines,
        "total_seconds": round(total_t, 3),
        "read_parse_seconds": round(read_t, 3),
        "eval_seconds": round(eval_t, 3),
        "write_seconds": round(write_t, 3),
        "lines_per_sec": round(n_lines / total_t, 1),
        "eval_lines_per_sec": round(n_lines / max(eval_t, 1e-6), 1),
        "chunk_median_ms": round(statistics.median(sorted_lat), 2),
        "chunk_p95_ms": round(sorted_lat[p95_idx], 2),
        "total_results": total_results,
        "flag_count": flag_count,
        "review_required_count": review_count,
        "peak_rss_mb": round(_peak_rss_mb(), 1),
        "under_60s": total_t < 60.0,
    }


def main() -> None:
    print("Building synthetic rules...")
    ptp, mue = _build_synthetic_rules()
    t0 = time.perf_counter()
    snap = build_snapshot(
        "BENCH-2026-Q1",
        ptp,
        mue,
        ptp_coverage=[("practitioner", date(2026, 1, 1), date(2026, 3, 31))],
        mue_coverage=[("practitioner", date(2026, 1, 1), date(2026, 3, 31))],
        source="SYNTHETIC_BENCHMARK",
    )
    index_build_s = time.perf_counter() - t0
    print(f"Built snapshot ({len(ptp):,} PTP, {len(mue):,} MUE) in {index_build_s:.2f}s (RSS {_peak_rss_mb():.1f} MB)")

    runs = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for n in SIZES:
            print(f"Running {n:,} lines end-to-end...")
            res = run_size(snap, tmp_dir, n)
            print(
                f"  {n:>9,} lines | total={res['total_seconds']:>6.2f}s | "
                f"read={res['read_parse_seconds']:.2f}s eval={res['eval_seconds']:.2f}s write={res['write_seconds']:.2f}s | "
                f"{res['lines_per_sec']:,.0f} lines/s | peak={res['peak_rss_mb']:.0f} MB | results={res['total_results']:,}"
            )
            runs.append(res)

    import os
    report = {
        "benchmark_label": "END_TO_END_SYNTHETIC_VM_BENCHMARK",
        "ptp_rules": len(ptp),
        "mue_rules": len(mue),
        "index_build_seconds": round(index_build_s, 3),
        "chunk_size": CHUNK_SIZE,
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "cpu_count": os.cpu_count(),
        },
        "runs": runs,
        "one_million": next((r for r in runs if r["lines"] == 1_000_000), None),
        "disclaimer": (
            "Measured inside the remote Linux VM using synthetic rules and 5-line claims. "
            "Includes CSV read/parse, evaluation, and JSONL output write. Reproduce on target laptop before final submission."
        ),
    }
    reports_dir = BASE / "reports"
    reports_dir.mkdir(exist_ok=True)
    out = reports_dir / "benchmark_latest.json"
    out.write_text(json.dumps(report, indent=2))
    print(f"Saved report to {out}")


if __name__ == "__main__":
    main()
