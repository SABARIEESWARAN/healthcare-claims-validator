"""Official CMS NCCI file parsers and normalized claim/rule CSV loaders.

Supports the actual layouts observed on CMS.gov Q1 2027 Practitioner Services
downloads (AMA copyright preamble, cp1252 encoding, multi-line quoted headers,
and verbose MAI strings such as '2 Date of Service Edit: Policy'), plus full
Medicare NCCI tab-delimited PTP tables (YYYYMMDD dates and '*' open deletion).

All parsers record SHA-256 checksums, source filename, record counts, and
optional download URL / timestamp metadata without inventing codes or rules.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .engine import SETTINGS

_MAI_PREFIX_RE = re.compile(r"^\s*([123])(?:\b|\s)")
_CCMI_RE = re.compile(r"^\s*([019])\s*$")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _decode_cms_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("Unable to decode file as UTF-8, cp1252, or latin-1")


def parse_cms_date(value: str | None) -> str | None:
    if value is None:
        return None
    s = value.strip()
    if not s or s == "*" or s == "-":
        return None
    if len(s) == 8 and s.isdigit():
        return date(int(s[:4]), int(s[4:6]), int(s[6:8])).isoformat()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return date.fromisoformat(s).isoformat()
    raise ValueError(f"Unrecognized CMS date format: {value!r}")


def _extract_mai(value: str) -> str:
    m = _MAI_PREFIX_RE.match(value or "")
    if not m:
        raise ValueError(f"Invalid CMS MAI value: {value!r}")
    return m.group(1)


def _extract_ccmi(value: str) -> str:
    m = _CCMI_RE.match(value or "")
    if not m:
        raise ValueError(f"Invalid CMS CCMI value: {value!r}")
    return m.group(1)


def _build_provenance(
    *,
    filename: str,
    raw_bytes: bytes,
    parser_name: str,
    record_count: int,
    setting: str,
    release_id: str,
    source_url: str | None = None,
    effective: str | None = None,
    end: str | None = None,
    skipped_rows: int = 0,
) -> dict[str, Any]:
    return {
        "filename": filename,
        "sha256": sha256_bytes(raw_bytes),
        "byte_size": len(raw_bytes),
        "parser": parser_name,
        "setting": setting,
        "release_id": release_id,
        "source_url": source_url,
        "downloaded_at": datetime.now(timezone.utc).isoformat(),
        "effective_start": effective,
        "effective_end": end,
        "record_count": record_count,
        "skipped_rows": skipped_rows,
        "contains_ama_cpt_notice": b"American Medical Association" in raw_bytes[:4096],
    }


def parse_cms_mue_csv(
    raw_bytes: bytes,
    *,
    filename: str,
    setting: str,
    release_id: str,
    start: str,
    end: str,
    source_url: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse an official CMS Medicare NCCI MUE CSV table."""
    if setting not in SETTINGS:
        raise ValueError(f"Invalid setting: {setting!r}")
    start_iso = parse_cms_date(start)
    end_iso = parse_cms_date(end)
    if not start_iso or not end_iso or end_iso < start_iso:
        raise ValueError("MUE start and end dates must be valid with end >= start")

    text = _decode_cms_bytes(raw_bytes)
    reader = csv.reader(io.StringIO(text, newline=""))
    rows = list(reader)
    if not rows:
        raise ValueError("CMS MUE CSV file is empty")

    # Skip AMA copyright preamble / blank rows to find header row
    hdr_idx = None
    for idx, row in enumerate(rows):
        if not row:
            continue
        first = row[0].replace("\n", " ").replace("\r", " ").strip().lower()
        if "hcpcs" in first and "code" in first:
            hdr_idx = idx
            break
    if hdr_idx is None:
        raise ValueError("CMS MUE header row ('HCPCS/CPT Code') not found")

    header = [re.sub(r"\s+", " ", c).strip().lower() for c in rows[hdr_idx]]
    if len(header) < 3 or "mue" not in header[1] or "indicator" not in header[2]:
        raise ValueError(f"Unexpected CMS MUE CSV columns: {header}")

    rules: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    skipped = 0
    for line_no, row in enumerate(rows[hdr_idx + 1 :], start=hdr_idx + 2):
        if not row or not row[0].strip():
            skipped += 1
            continue
        if len(row) < 3:
            raise ValueError(f"Malformed MUE row {line_no}: expected >=3 columns, got {len(row)}")
        code = row[0].strip().upper()
        if code in seen_codes:
            raise ValueError(f"Duplicate MUE code {code} at row {line_no}")
        seen_codes.add(code)

        val_str = row[1].strip()
        if not val_str.isdigit():
            raise ValueError(f"Non-integer MUE value {val_str!r} for code {code} at row {line_no}")
        mai = _extract_mai(row[2])
        rationale = row[3].strip() if len(row) >= 4 else ""
        rules.append(
            {
                "rule_id": f"CMS-MUE-{release_id}-{setting[:3].upper()}-{code}",
                "setting": setting,
                "code": code,
                "value": int(val_str),
                "mai": mai,
                "mai_label": row[2].strip(),
                "rationale": rationale,
                "start": start_iso,
                "end": end_iso,
            }
        )

    if not rules:
        raise ValueError("No valid MUE data rows found in CMS CSV")

    provenance = _build_provenance(
        filename=filename,
        raw_bytes=raw_bytes,
        parser_name="cms_mue_csv",
        record_count=len(rules),
        setting=setting,
        release_id=release_id,
        source_url=source_url,
        effective=start_iso,
        end=end_iso,
        skipped_rows=skipped,
    )
    return rules, provenance


def parse_cms_ptp_txt(
    raw_bytes: bytes,
    *,
    filename: str,
    setting: str,
    release_id: str,
    default_effective: str | None = None,
    default_deletion: str | None = None,
    source_url: str | None = None,
    is_delta: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse an official CMS tab-delimited PTP file (full table or delta TXT).

    - Full table layout: Column 1, Column 2, (*=prior to 1996), Effective Date
      (YYYYMMDD), Deletion Date (YYYYMMDD or *), Modifier Indicator (0/1/9), Rationale.
    - Quarterly change delta layout: Column 1, Column 2, Modifier Indicator (0/1/9).
    """
    if setting not in SETTINGS:
        raise ValueError(f"Invalid setting: {setting!r}")

    text = _decode_cms_bytes(raw_bytes)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter="\t")
    rows = enumerate(reader)  # streamed: full tables have millions of rows
    hdr_idx = None
    header_row: list[str] = []
    for idx, row in rows:
        if row and "col1\tcol2" in row[0].lower():
            # The Medicaid header sits inside the quoted disclaimer cell.
            hdr_idx, header_row = idx, ["col1", "col2", "effdt", "deldt", "modifier", "rationale"]
            break
        names = tuple(c.strip().lower() for c in row[:2])
        if len(row) >= 3 and names in {("column 1", "column 2"), ("col1", "col2")}:
            hdr_idx, header_row = idx, row
            break
    if hdr_idx is None:
        raise ValueError("CMS PTP header row ('Column 1\\tColumn 2') not found")

    header = [re.sub(r"\s+", " ", c).strip().lower() for c in header_row]
    # Medicare has an extra "prior to 1996" column; Medicaid (Col1/Col2) does not.
    first = 2 if header[0] == "col1" else 3
    full_layout = len(header) >= 6
    if not full_layout and not is_delta:
        # Auto-detect 3-column quarterly delta file only when explicitly allowed
        raise ValueError(
            f"Expected full CMS PTP layout (>=6 columns), got {len(header)}: {header}. "
            "Set is_delta=True for quarterly Additions/Deletions/CCMIChgs files."
        )

    def_eff = parse_cms_date(default_effective)
    def_del = parse_cms_date(default_deletion)
    if not full_layout and not def_eff:
        raise ValueError("default_effective is required when parsing a CMS PTP delta TXT file")

    rules: list[dict[str, Any]] = []
    skipped = 0
    for line_no, row in ((i + 1, r) for i, r in rows):
        if not row or not row[0].strip():
            skipped += 1
            continue
        if full_layout:
            if len(row) < 6:
                raise ValueError(f"Malformed full PTP row {line_no}: expected >=6 columns, got {len(row)}")
            col1 = row[0].strip().upper()
            col2 = row[1].strip().upper()
            eff = parse_cms_date(row[first])
            dele = parse_cms_date(row[first + 1])
            ccmi = _extract_ccmi(row[first + 2])
            rationale = sys.intern(row[first + 3].strip()) if len(row) > first + 3 else ""
            if not eff:
                raise ValueError(f"Missing effective date at PTP row {line_no}")
        else:
            if len(row) < 3:
                raise ValueError(f"Malformed delta PTP row {line_no}: expected >=3 columns, got {len(row)}")
            col1 = row[0].strip().upper()
            col2 = row[1].strip().upper()
            eff = def_eff
            dele = def_del
            ccmi = _extract_ccmi(row[2])
            rationale = ""

        if col1 == col2:
            raise ValueError(f"PTP row {line_no} has identical Column 1 and Column 2: {col1}")

        col1, col2 = sys.intern(col1), sys.intern(col2)
        rules.append(
            {
                "rule_id": f"CMS-PTP-{release_id}-{setting[:3].upper()}-{col1}-{col2}-{eff.replace('-', '')}",
                "setting": setting,
                "column1": col1,
                "column2": col2,
                "effective": eff,
                "deletion": dele,
                "ccmi": ccmi,
                "rationale": rationale,
            }
        )

    if not rules:
        raise ValueError("No valid PTP data rows found in CMS TXT")

    provenance = _build_provenance(
        filename=filename,
        raw_bytes=raw_bytes,
        parser_name="cms_ptp_delta_txt" if not full_layout else "cms_ptp_full_txt",
        record_count=len(rules),
        setting=setting,
        release_id=release_id,
        source_url=source_url,
        effective=def_eff,
        end=def_del,
        skipped_rows=skipped,
    )
    return rules, provenance


def parse_claims_csv(raw_bytes: bytes) -> list[dict[str, Any]]:
    """Parse normalized ClaimGuard claim-line CSV upload into list of dicts."""
    required = {
        "claim_id",
        "line_no",
        "beneficiary_id",
        "provider_id",
        "setting",
        "code",
        "date_of_service",
        "units",
    }
    text = _decode_cms_bytes(raw_bytes)
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if not reader.fieldnames:
        raise ValueError("Claim CSV file is empty or missing headers")
    headers = {h.strip() for h in reader.fieldnames if h}
    missing = sorted(required - headers)
    if missing:
        raise ValueError(f"Claim CSV missing required columns: {', '.join(missing)}")

    lines: list[dict[str, Any]] = []
    for idx, row in enumerate(reader, start=2):
        if not row or not (row.get("claim_id") or "").strip():
            continue
        raw_mods = (row.get("modifiers") or "").strip()
        mods = [m.strip().upper() for m in re.split(r"[;,|\s]+", raw_mods) if m.strip()] if raw_mods else []
        try:
            line_no = int((row["line_no"] or "").strip())
            units = int((row["units"] or "").strip())
        except ValueError as exc:
            raise ValueError(f"Invalid integer at CSV row {idx}") from exc
        lines.append(
            {
                "claim_id": row["claim_id"].strip(),
                "line_no": line_no,
                "beneficiary_id": row["beneficiary_id"].strip(),
                "provider_id": row["provider_id"].strip(),
                "setting": row["setting"].strip().lower(),
                "code": row["code"].strip().upper(),
                "date_of_service": parse_cms_date(row["date_of_service"]),
                "units": units,
                "modifiers": mods,
            }
        )
    if not lines:
        raise ValueError("Claim CSV contains no claim lines")
    return lines
