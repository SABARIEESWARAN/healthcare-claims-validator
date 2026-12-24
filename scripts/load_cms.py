"""Stage one combined CMS NCCI release from the original CMS ZIP downloads.

Usage: python scripts/load_cms.py FOLDER_WITH_ZIPS
The release is staged only; an approver must approve and activate it in the UI.
"""
import argparse
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import store  # noqa: E402
from app.cms_parser import parse_cms_mue_csv, parse_cms_ptp_txt  # noqa: E402
from app.engine import build_snapshot  # noqa: E402

# (kind, setting, ZIP name prefix, member suffix)
SOURCES = [
    ("ptp", "practitioner", "ccipra", ".txt"),
    ("ptp", "outpatient", "ccioph", ".txt"),
    ("mue", "practitioner", "practitionerservicesmuetable", ".csv"),
    ("mue", "dme", "dmesupplierservicesmuetable", ".csv"),
    ("mue", "outpatient", "outpatient", ".csv"),  # facility outpatient hospital
]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--release-id", default="CMS-2027Q1")
    ap.add_argument("--start", default="2027-01-01")
    ap.add_argument("--end", default="2027-03-31")
    ap.add_argument("--medicaid", action="store_true",
                    help="load the Medicaid outpatient PTP file into its own database")
    args = ap.parse_args()
    sources = SOURCES
    if args.medicaid:
        sources = [("ptp", "outpatient", "2027_q1_ncci_ptp_edits-outpatient", ".txt")]
        store.DB = store.DB.with_name("claimguard_medicaid.db")
        if args.release_id == "CMS-2027Q1":
            args.release_id = "CMS-MCD-2027Q1"

    store.init_db()
    rid = args.release_id
    if rid in store.release_statuses():
        sys.exit(f"Release {rid} already exists; pass a new --release-id.")

    rules = {"ptp": [], "mue": []}
    coverage = {"ptp": [], "mue": []}
    provenance = {}
    zips = sorted(args.folder.glob("*.zip"))
    for kind, setting, prefix, suffix in sources:
        found = [z for z in zips if (prefix in z.name.lower() and "mue" in z.name.lower()
                 if prefix == "outpatient" else z.name.lower().startswith(prefix))]
        if not found:
            print(f"MISSING {setting} {kind.upper()}: will report not_evaluated")
            continue
        if len(found) > 1:
            sys.exit(f"Several ZIPs match {prefix}: keep only one version.")
        with zipfile.ZipFile(found[0]) as zf:
            name = next(n for n in zf.namelist() if n.lower().endswith(suffix))
            raw = zf.read(name)
        common = dict(filename=name, setting=setting, release_id=rid)
        if kind == "ptp":
            rows, prov = parse_cms_ptp_txt(raw, **common)
        else:
            rows, prov = parse_cms_mue_csv(raw, start=args.start, end=args.end, **common)
        rules[kind] += rows
        coverage[kind].append((setting, args.start, args.end))
        provenance[f"{setting}_{kind}"] = prov
        print(f"{setting:13} {kind.upper()}: {len(rows):>9,} rows")

    if not provenance:
        sys.exit("No CMS ZIPs found.")

    # Validates every rule (dates, indicators, overlaps) before anything is saved.
    build_snapshot(rid, rules["ptp"], rules["mue"],
                   ptp_coverage=coverage["ptp"], mue_coverage=coverage["mue"],
                   source="CMS_IMPORTED_STAGED")
    store.save_release(
        rid, rules["ptp"], rules["mue"],
        source="CMS_IMPORTED_STAGED", status="staged", staged_by="cms_loader",
        coverage={f"{k}_coverage": [dict(setting=s, start=a, end=b) for s, a, b in v]
                  for k, v in coverage.items()},
        provenance=provenance,
    )
    store.log_audit("cms_loader", "import_cms_release", "release", rid,
                    {k: v["sha256"] for k, v in provenance.items()})
    print(f"Staged {rid}. Approve and activate it in the UI.")


if __name__ == "__main__":
    main()
