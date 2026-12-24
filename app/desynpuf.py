"""Transform historical CMS DE-SynPUF Carrier Claims rows into ClaimGuard lines.

DE-SynPUF Carrier Claims (2008-2010) store up to 13 procedure codes per claim
in wide columns HCPCS_CD_1..HCPCS_CD_13. Line-level modifiers and units are not
present in the core wide layout, so defaults are explicitly tagged as synthetic.
"""

from __future__ import annotations

import csv
import io
from typing import Any

from .cms_parser import parse_cms_date


def transform_desynpuf_carrier_csv(
    raw_bytes: bytes,
    *,
    default_setting: str = "practitioner",
    default_units: int = 1,
    provider_column: str = "PRF_PHYSN_NPI_1",
) -> dict[str, Any]:
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if not reader.fieldnames:
        raise ValueError("DE-SynPUF CSV is empty or missing headers")
    required = {"DESYNPUF_ID", "CLM_ID", "CLM_FROM_DT"}
    headers = {h.strip().upper() for h in reader.fieldnames if h}
    missing = sorted(required - headers)
    if missing:
        raise ValueError(f"DE-SynPUF CSV missing required columns: {', '.join(missing)}")

    lines: list[dict[str, Any]] = []
    source_rows = 0
    for row in reader:
        source_rows += 1
        norm = {k.strip().upper(): (v or "").strip() for k, v in row.items() if k}
        bene = norm["DESYNPUF_ID"]
        claim_id = norm["CLM_ID"]
        dos = parse_cms_date(norm["CLM_FROM_DT"])
        if not bene or not claim_id or not dos:
            continue

        line_no = 0
        for slot in range(1, 14):
            code = norm.get(f"HCPCS_CD_{slot}", "").upper()
            if not code:
                continue
            line_no += 1
            provider = norm.get(f"PRF_PHYSN_NPI_{slot}") or norm.get(provider_column.upper()) or "UNKNOWN_PROV"
            lines.append(
                {
                    "claim_id": claim_id,
                    "line_no": line_no,
                    "beneficiary_id": bene,
                    "provider_id": provider,
                    "setting": default_setting,
                    "code": code,
                    "date_of_service": dos,
                    "units": default_units,
                    "modifiers": [],
                    "synthetic_fields": ["units", "modifiers", "setting"],
                    "source_dataset": "DE_SYNPUF_CARRIER_TRANSFORMED",
                }
            )

    return {
        "source_rows": source_rows,
        "line_count": len(lines),
        "synthetic_disclaimer": (
            "Units, modifiers, and setting defaulted during wide-to-long transform; "
            "DE-SynPUF covers 2008-2010 and is not real 2026 claims data."
        ),
        "lines": lines,
    }
