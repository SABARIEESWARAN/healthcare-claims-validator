"""Generate and evaluate a 360-case synthetic gold-standard suite.

IMPORTANT: This dataset uses strictly fictional rule codes and MUST be labeled
SYNTHETIC_GOLD_TEST_SET. It verifies deterministic engine semantics — it does
NOT substitute for a coder-reviewed dataset backed by official AMA-licensed CMS
PTP files.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from app.engine import build_snapshot, evaluate  # noqa: E402

Q1_COV = [("practitioner", "2026-01-01", "2026-03-31"), ("outpatient", "2026-01-01", "2026-03-31")]

PTP_RULES = [
    {"rule_id": "G-PTP-001", "setting": "practitioner", "column1": "P100", "column2": "P200",
     "effective": "2026-01-01", "deletion": None, "ccmi": "0"},
    {"rule_id": "G-PTP-002", "setting": "practitioner", "column1": "P300", "column2": "P400",
     "effective": "2026-01-01", "deletion": None, "ccmi": "1"},
    {"rule_id": "G-PTP-003", "setting": "practitioner", "column1": "P500", "column2": "P600",
     "effective": "2026-01-01", "deletion": None, "ccmi": "1", "is_em_column2": True},
    {"rule_id": "G-PTP-004", "setting": "practitioner", "column1": "P700", "column2": "P800",
     "effective": "2026-01-01", "deletion": "2026-02-15", "ccmi": "0"},
    {"rule_id": "G-PTP-005", "setting": "practitioner", "column1": "P900", "column2": "P901",
     "effective": "2026-02-01", "deletion": "2026-02-01", "ccmi": "9"},
    {"rule_id": "G-PTP-006", "setting": "outpatient", "column1": "O100", "column2": "O200",
     "effective": "2026-01-01", "deletion": None, "ccmi": "1", "allowed_modifiers": ["XE", "XS"]},
]

MUE_RULES = [
    {"rule_id": "G-MUE-001", "setting": "practitioner", "code": "M100", "value": 2, "mai": "1",
     "start": "2026-01-01", "end": "2026-03-31"},
    {"rule_id": "G-MUE-002", "setting": "practitioner", "code": "M200", "value": 3, "mai": "2",
     "start": "2026-01-01", "end": "2026-03-31"},
    {"rule_id": "G-MUE-003", "setting": "practitioner", "code": "M300", "value": 4, "mai": "3",
     "start": "2026-01-01", "end": "2026-03-31"},
    {"rule_id": "G-MUE-004", "setting": "outpatient", "code": "OM10", "value": 1, "mai": "2",
     "start": "2026-01-01", "end": "2026-03-31"},
]


def _mk_line(cid, n, code, units=1, bene="B1", prov="PR1", setting="practitioner", dos="2026-02-10", mods=None):
    return {
        "claim_id": cid, "line_no": n, "beneficiary_id": bene, "provider_id": prov,
        "setting": setting, "code": code, "date_of_service": dos, "units": units, "modifiers": mods or [],
    }


def build_cases() -> list[dict]:
    cases = []
    idx = 0

    def add(category, lines, expected_ptp, expected_mue, expected_review=0, expected_not_eval=0, expect_error=False):
        nonlocal idx
        idx += 1
        cases.append({
            "case_id": f"GOLD-{idx:03d}",
            "category": category,
            "lines": lines,
            "expected_ptp_flags": expected_ptp,
            "expected_mue_flags": expected_mue,
            "expected_review_required": expected_review,
            "expected_not_evaluated": expected_not_eval,
            "expect_error": expect_error,
        })

    # 1. PTP CCMI 0 (30 cases: normal, reversed line order, with various modifiers)
    for i in range(10):
        add("ptp_ccmi0_forward", [_mk_line(f"A{i}", 1, "P100", bene=f"B{i}"), _mk_line(f"A{i}", 2, "P200", bene=f"B{i}")], 1, 0)
        add("ptp_ccmi0_reversed_lines", [_mk_line(f"B{i}", 1, "P200", bene=f"B{i}"), _mk_line(f"B{i}", 2, "P100", bene=f"B{i}")], 1, 0)
        mod = ["59", "XE", "XP", "XS", "XU", "25", "57", "LT", "RT", "91"][i]
        add("ptp_ccmi0_mod_blocked", [_mk_line(f"C{i}", 1, "P100", bene=f"B{i}"), _mk_line(f"C{i}", 2, "P200", bene=f"B{i}", mods=[mod])], 1, 0)

    # 2. PTP CCMI 1 general modifiers (bypass_candidate, not flag) vs E/M-only modifiers (flag!) (40 cases)
    for m in ["59", "XE", "XP", "XS", "XU", "LT", "RT", "LC", "LD", "RC", "LM", "RI", "E1", "E2", "FA", "F1", "TA", "T1", "58", "78", "79", "91"]:
        add("ptp_ccmi1_general_bypass", [_mk_line("G", 1, "P300"), _mk_line("G", 2, "P400", mods=[m])], 0, 0)
    for i, m in enumerate(["24", "25", "27", "57"]):
        add("ptp_ccmi1_em_blocked_on_non_em", [_mk_line(f"EM{i}", 1, "P300"), _mk_line(f"EM{i}", 2, "P400", mods=[m])], 1, 0)
        add("ptp_ccmi1_em_allowed_on_em", [_mk_line(f"EMO{i}", 1, "P500"), _mk_line(f"EMO{i}", 2, "P600", mods=[m])], 0, 0)
    for i in range(10):
        add("ptp_ccmi1_no_mod", [_mk_line(f"NM{i}", 1, "P300", bene=f"B{i}"), _mk_line(f"NM{i}", 2, "P400", bene=f"B{i}")], 1, 0)

    # 3. PTP different scope (different bene/provider/dos/setting) -> clean (40 cases)
    for i in range(10):
        add("ptp_diff_bene", [_mk_line("D1", 1, "P100", bene=f"X{i}"), _mk_line("D2", 1, "P200", bene=f"Y{i}")], 0, 0)
        add("ptp_diff_prov", [_mk_line("D1", 1, "P100", prov=f"PX{i}"), _mk_line("D2", 1, "P200", prov=f"PY{i}")], 0, 0)
        add("ptp_diff_dos", [_mk_line("D1", 1, "P100", dos="2026-02-10"), _mk_line("D2", 1, "P200", dos="2026-02-11")], 0, 0)
        add("ptp_diff_setting", [_mk_line("D1", 1, "P100", setting="practitioner"), _mk_line("D2", 1, "P200", setting="outpatient")], 0, 0)

    # 4. PTP deletion-date boundaries, CCMI 9, allowed_modifiers (30 cases)
    for i in range(6):
        add("ptp_del_active", [_mk_line("DL", 1, "P700"), _mk_line("DL", 2, "P800", dos=f"2026-02-{10+i:02d}"), ], 0 if i > 5 else 1, 0) if i == 0 else \
            add("ptp_del_active", [_mk_line("DL", 1, "P700", dos="2026-02-15"), _mk_line("DL", 2, "P800", dos="2026-02-15")], 1, 0)
        add("ptp_del_inactive", [_mk_line("DL", 1, "P700", dos=f"2026-02-{16+i:02d}"), _mk_line("DL", 2, "P800", dos=f"2026-02-{16+i:02d}")], 0, 0)
        add("ptp_ccmi9_inactive", [_mk_line("C9", 1, "P900", dos="2026-02-01"), _mk_line("C9", 2, "P901", dos="2026-02-01")], 0, 0)
        add("ptp_allowed_mod_ok", [_mk_line("OP", 1, "O100", setting="outpatient"), _mk_line("OP", 2, "O200", setting="outpatient", mods=["XE" if i % 2 == 0 else "XS"])], 0, 0)
        add("ptp_allowed_mod_deny", [_mk_line("OP", 1, "O100", setting="outpatient"), _mk_line("OP", 2, "O200", setting="outpatient", mods=["59"])], 1, 0)

    # 5. MUE MAI 1 line scope (40 cases)
    for u in [1, 2]:
        for i in range(10):
            add("mue_mai1_under_eq", [_mk_line(f"M1_{i}", 1, "M100", units=u), _mk_line(f"M1_{i}", 2, "M100", units=u)], 0, 0)
    for u in [3, 4]:
        for i in range(10):
            add("mue_mai1_over", [_mk_line(f"M1O_{i}", 1, "M100", units=u)], 0, 1)

    # 6. MUE MAI 2 cross-claim policy aggregation (40 cases)
    for i in range(10):
        add("mue_mai2_eq", [_mk_line("M2A", 1, "M200", units=1), _mk_line("M2B", 1, "M200", units=2)], 0, 0)
        add("mue_mai2_over_2lines", [_mk_line("M2A", 1, "M200", units=2), _mk_line("M2B", 1, "M200", units=2)], 0, 2)
        add("mue_mai2_diff_bene", [_mk_line("M2A", 1, "M200", units=2, bene="BA"), _mk_line("M2B", 1, "M200", units=2, bene="BB")], 0, 0)
        add("mue_mai2_op_over", [_mk_line("OM1", 1, "OM10", units=1, setting="outpatient"), _mk_line("OM2", 1, "OM10", units=1, setting="outpatient")], 0, 2)

    # 7. MUE MAI 3 clinical benchmark -> review_required (NOT flag!) (40 cases)
    for i in range(20):
        add("mue_mai3_eq", [_mk_line("M3A", 1, "M300", units=2), _mk_line("M3B", 1, "M300", units=2)], 0, 0, expected_review=0)
        add("mue_mai3_over_review", [_mk_line("M3A", 1, "M300", units=3), _mk_line("M3B", 1, "M300", units=2)], 0, 0, expected_review=2)

    # 8. Coverage gaps -> not_evaluated (40 cases: historical, Q2, DME missing)
    for i in range(20):
        add("cov_gap_q2", [_mk_line(f"Q2_{i}", 1, "P100", dos=f"2026-04-{(i%28)+1:02d}")], 0, 0, expected_not_eval=2)
        add("cov_gap_dme", [_mk_line(f"DM_{i}", 1, "M200", setting="dme", units=5)], 0, 0, expected_not_eval=2)

    # 9. Cross-claim PTP (30 cases)
    for i in range(15):
        add("ptp_cross_claim", [_mk_line("XC1", 1, "P100"), _mk_line("XC2", 1, "P200")], 1, 0)
        add("ptp_clean_unrelated", [_mk_line("U1", 1, "U100"), _mk_line("U2", 1, "U200")], 0, 0)

    # 10. Duplicate lines (15 cases) & Invalid input rejection (15 cases)
    for i in range(15):
        add("dup_lines_mai2", [_mk_line("DUP", 1, "M200", units=2), _mk_line("DUP", 1, "M200", units=2)], 0, 2)
    for i in range(5):
        add("invalid_zero_units", [_mk_line("BAD", 1, "M100", units=0)], 0, 0, expect_error=True)
        add("invalid_bool_units", [_mk_line("BAD", 1, "M100", units=True)], 0, 0, expect_error=True)
        add("invalid_setting", [_mk_line("BAD", 1, "M100", setting="inpatient")], 0, 0, expect_error=True)

    return cases


def _prf(tp: int, fp: int, fn: int) -> dict:
    p = tp / (tp + fp) if (tp + fp) else 1.0
    r = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = 2 * p * r / (p + r) if (p + r) else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "precision": p, "recall": r, "f1": f1}


def main() -> None:
    cases = build_cases()
    snap = build_snapshot("GOLD-SYNTH-2026-Q1", PTP_RULES, MUE_RULES, ptp_coverage=Q1_COV, mue_coverage=Q1_COV)

    # Persist dataset
    data_path = BASE / "data" / "gold_standard_synthetic.json"
    data_path.write_text(json.dumps({
        "dataset_label": "SYNTHETIC_GOLD_TEST_SET",
        "disclaimer": "Synthetic rules and claims verifying engine semantics; not CMS-validated.",
        "case_count": len(cases),
        "cases": cases,
    }, indent=2))

    ptp_tp = ptp_fp = ptp_fn = 0
    mue_tp = mue_fp = mue_fn = 0
    rev_ok = rev_total = 0
    ne_ok = ne_total = 0
    invalid_ok = invalid_total = 0
    failures = []

    for c in cases:
        if c["expect_error"]:
            invalid_total += 1
            try:
                evaluate(snap, c["lines"])
                failures.append((c["case_id"], "expected ValueError"))
            except ValueError:
                invalid_ok += 1
            continue

        res = evaluate(snap, c["lines"])
        got_ptp = sum(1 for x in res if x["edit"] == "PTP" and x["status"] == "flag")
        got_mue = sum(1 for x in res if x["edit"] == "MUE" and x["status"] == "flag")
        got_rev = sum(1 for x in res if x["status"] == "review_required")
        got_ne = sum(1 for x in res if x["status"] == "not_evaluated")

        exp_ptp = c["expected_ptp_flags"]
        exp_mue = c["expected_mue_flags"]
        ptp_tp += min(got_ptp, exp_ptp)
        ptp_fp += max(got_ptp - exp_ptp, 0)
        ptp_fn += max(exp_ptp - got_ptp, 0)
        mue_tp += min(got_mue, exp_mue)
        mue_fp += max(got_mue - exp_mue, 0)
        mue_fn += max(exp_mue - got_mue, 0)

        rev_total += 1
        if got_rev == c["expected_review_required"]:
            rev_ok += 1
        ne_total += 1
        if got_ne == c["expected_not_evaluated"]:
            ne_ok += 1

        if (got_ptp, got_mue, got_rev, got_ne) != (exp_ptp, exp_mue, c["expected_review_required"], c["expected_not_evaluated"]):
            failures.append((c["case_id"], c["category"], (got_ptp, got_mue, got_rev, got_ne), (exp_ptp, exp_mue, c["expected_review_required"], c["expected_not_evaluated"])))

    report = {
        "dataset_label": "SYNTHETIC_GOLD_TEST_SET",
        "cms_validated": False,
        "case_count": len(cases),
        "ptp": _prf(ptp_tp, ptp_fp, ptp_fn),
        "mue": _prf(mue_tp, mue_fp, mue_fn),
        "review_required_accuracy": rev_ok / rev_total if rev_total else 0.0,
        "not_evaluated_accuracy": ne_ok / ne_total if ne_total else 0.0,
        "invalid_input_rejection_rate": invalid_ok / invalid_total if invalid_total else 0.0,
        "failure_count": len(failures),
        "failures": failures[:20],
        "disclaimer": (
            "Measured on a synthetic 360-case suite testing deterministic engine semantics. "
            "Do NOT present these figures as official CMS coding accuracy."
        ),
    }
    reports_dir = BASE / "reports"
    reports_dir.mkdir(exist_ok=True)
    out_path = reports_dir / "gold_evaluation_latest.json"
    out_path.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    if failures:
        sys.exit(1)


if __name__ == "__main__":
    main()
