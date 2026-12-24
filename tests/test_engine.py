import json
import threading
import unittest
from datetime import date
from pathlib import Path

from app.engine import (
    SnapshotHolder,
    build_snapshot,
    count_results,
    evaluate,
    evaluate_with_summary,
)

BASE = Path(__file__).resolve().parents[1]
P = json.loads((BASE / "data/demo_ptp_rules.json").read_text())
M = json.loads((BASE / "data/demo_mue_rules.json").read_text())
Q1_COV = [("practitioner", "2026-01-01", "2026-03-31")]


def line(
    claim,
    n,
    code,
    units=1,
    bene="B1",
    dos="2026-02-10",
    mods=None,
    setting="practitioner",
    provider="P1",
):
    return {
        "claim_id": claim,
        "line_no": n,
        "beneficiary_id": bene,
        "provider_id": provider,
        "setting": setting,
        "code": code,
        "date_of_service": dos,
        "units": units,
        "modifiers": mods or [],
    }


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.s = build_snapshot("demo", P, M, ptp_coverage=Q1_COV, mue_coverage=Q1_COV)

    def test_ptp_direction_flags_column2_regardless_of_line_order(self):
        r1 = evaluate(self.s, [line("C", 1, "DEMO100"), line("C", 2, "DEMO200")])
        self.assertEqual([(x["line_no"], x["status"]) for x in r1 if x["edit"] == "PTP"], [(2, "flag")])

        # Reversing line numbers on the claim still flags DEMO200 (Column 2, now line 1).
        r2 = evaluate(self.s, [line("C", 1, "DEMO200"), line("C", 2, "DEMO100")])
        self.assertEqual([(x["line_no"], x["status"]) for x in r2 if x["edit"] == "PTP"], [(1, "flag")])

    def test_ptp_ccmi0_blocks_modifier_bypass(self):
        r = evaluate(self.s, [line("C", 1, "DEMO100"), line("C", 2, "DEMO200", mods=["59"])])
        ptp = [x for x in r if x["edit"] == "PTP"]
        self.assertEqual([(x["line_no"], x["status"]) for x in ptp], [(2, "flag")])

    def test_ptp_ccmi1_modifiers_and_em_context_restriction(self):
        # Distinct-service modifier yields bypass candidate
        r_ok = evaluate(self.s, [line("C", 1, "DEMO500"), line("C", 2, "DEMO600", mods=["59"])])
        self.assertEqual([(x["line_no"], x["status"]) for x in r_ok if x["edit"] == "PTP"], [(2, "bypassed_candidate")])

        # E/M-only modifier (25) does NOT bypass a non-E/M Column 2 rule
        r_em = evaluate(self.s, [line("C", 1, "DEMO500"), line("C", 2, "DEMO600", mods=["25"])])
        ptp_em = [x for x in r_em if x["edit"] == "PTP"]
        self.assertEqual(ptp_em[0]["status"], "flag")
        self.assertIn("non-E/M", ptp_em[0]["reason"])

        # Explicit is_em_column2=True allows E/M modifier candidate
        em_snap = build_snapshot(
            "em-demo",
            [{
                "rule_id": "PTP-EM",
                "setting": "practitioner",
                "column1": "DEMO500",
                "column2": "DEMO600",
                "effective": "2026-01-01",
                "deletion": None,
                "ccmi": "1",
                "is_em_column2": True,
            }],
            M,
            ptp_coverage=Q1_COV,
            mue_coverage=Q1_COV,
        )
        r_em_ok = evaluate(em_snap, [line("C", 1, "DEMO500"), line("C", 2, "DEMO600", mods=["25"])])
        self.assertEqual([x["status"] for x in r_em_ok if x["edit"] == "PTP"], ["bypassed_candidate"])

        # Rule-specific allowed_modifiers overrides general pool
        restricted_snap = build_snapshot(
            "mod-list",
            [{
                "rule_id": "PTP-MOD",
                "setting": "practitioner",
                "column1": "DEMO500",
                "column2": "DEMO600",
                "effective": "2026-01-01",
                "deletion": None,
                "ccmi": "1",
                "allowed_modifiers": ["XE"],
            }],
            M,
            ptp_coverage=Q1_COV,
            mue_coverage=Q1_COV,
        )
        r_no = evaluate(restricted_snap, [line("C", 1, "DEMO500"), line("C", 2, "DEMO600", mods=["59"])])
        self.assertEqual([x["status"] for x in r_no if x["edit"] == "PTP"], ["flag"])
        r_yes = evaluate(restricted_snap, [line("C", 1, "DEMO500"), line("C", 2, "DEMO600", mods=["XE"])])
        self.assertEqual([x["status"] for x in r_yes if x["edit"] == "PTP"], ["bypassed_candidate"])

    def test_ptp_ccmi9_and_deletion_date_boundary(self):
        snap = build_snapshot(
            "hist",
            [
                {
                    "rule_id": "PTP-DEL",
                    "setting": "practitioner",
                    "column1": "C1",
                    "column2": "C2",
                    "effective": "2026-01-01",
                    "deletion": "2026-02-10",
                    "ccmi": "0",
                },
                {
                    "rule_id": "PTP-9",
                    "setting": "practitioner",
                    "column1": "C1",
                    "column2": "C2",
                    "effective": "2026-03-01",
                    "deletion": "2026-02-01",
                    "ccmi": "9",
                },
            ],
            M,
            ptp_coverage=Q1_COV,
            mue_coverage=Q1_COV,
        )
        on_del = evaluate(snap, [line("C", 1, "C1", dos="2026-02-10"), line("C", 2, "C2", dos="2026-02-10")])
        self.assertEqual([x["status"] for x in on_del if x["edit"] == "PTP"], ["flag"])
        after_del = evaluate(snap, [line("C", 1, "C1", dos="2026-02-11"), line("C", 2, "C2", dos="2026-02-11")])
        self.assertEqual([x for x in after_del if x["edit"] == "PTP"], [])

    def test_mai1_line_scope(self):
        r = evaluate(self.s, [line("C", 1, "DEMO300", 2), line("C", 2, "DEMO300", 2)])
        self.assertFalse([x for x in r if x["edit"] == "MUE"])
        r = evaluate(self.s, [line("C", 1, "DEMO300", 3)])
        self.assertEqual([(x["status"], x["rule_id"]) for x in r if x["edit"] == "MUE"], [("flag", "DEMO-MUE-001")])

    def test_mai2_cross_claim_and_date_normalization(self):
        # Mix string ISO date and datetime.date object in the same batch
        r = evaluate(
            self.s,
            [
                line("C1", 1, "DEMO400", 2, dos="2026-02-10"),
                line("C2", 1, "DEMO400", 2, dos=date(2026, 2, 10)),
            ],
        )
        mue = [x for x in r if x["edit"] == "MUE"]
        self.assertEqual(len(mue), 2)
        self.assertTrue(all(x["status"] == "flag" for x in mue))

    def test_mai3_emits_review_required_not_flag(self):
        r = evaluate(self.s, [line("C1", 1, "DEMO700", 3), line("C2", 1, "DEMO700", 2)])
        mue = [x for x in r if x["edit"] == "MUE"]
        self.assertEqual(len(mue), 2)
        self.assertTrue(all(x["status"] == "review_required" for x in mue))
        counts = count_results(mue)
        self.assertEqual(counts["flag"], 0)
        self.assertEqual(counts["review_required"], 2)
        self.assertEqual(counts["mue_review_required"], 2)

    def test_explicit_coverage_prevents_open_ended_ptp_false_coverage(self):
        # Even though demo PTP rules have deletion=None, explicit Q1 coverage marks Q2 as not_evaluated.
        r = evaluate(self.s, [line("C", 1, "DEMO100", dos="2026-04-01"), line("C", 2, "DEMO200", dos="2026-04-01")])
        self.assertTrue(any(x["edit"] == "PTP" and x["status"] == "not_evaluated" for x in r))
        self.assertTrue(any(x["edit"] == "MUE" and x["status"] == "not_evaluated" for x in r))

    def test_empty_quarter_allowed_with_explicit_coverage(self):
        empty = build_snapshot("empty-q", [], [], ptp_coverage=Q1_COV, mue_coverage=Q1_COV)
        summary = evaluate_with_summary(empty, [line("C", 1, "ANY1")], batch_complete=True)
        self.assertFalse(empty.coverage_is_inferred)
        self.assertEqual(summary["results"], [])
        self.assertEqual(summary["warnings"], [])

    def test_mue_and_ptp_historical_coverage_gap(self):
        r = evaluate(self.s, [line("C", 1, "DEMO300", 1, dos="2009-01-01")])
        self.assertTrue(any(x["edit"] == "MUE" and x["status"] == "not_evaluated" for x in r))
        self.assertTrue(any(x["edit"] == "PTP" and x["status"] == "not_evaluated" for x in r))

    def test_inferred_coverage_and_batch_completeness_and_duplicate_warnings(self):
        inferred = build_snapshot("inf", P, M)
        self.assertTrue(inferred.coverage_is_inferred)
        summary = evaluate_with_summary(
            inferred,
            [line("C1", 1, "DEMO100"), line("C1", 1, "DEMO100")],
            batch_complete=False,
        )
        joined = " | ".join(summary["warnings"])
        self.assertIn("incomplete", joined.lower())
        self.assertIn("inferred", joined.lower())
        self.assertIn("duplicate", joined.lower())

    def test_invalid_releases_and_inputs(self):
        with self.assertRaises(ValueError):
            build_snapshot("bad", [], [])
        with self.assertRaises(ValueError):
            build_snapshot(
                "dup-code",
                [{
                    "rule_id": "X",
                    "setting": "practitioner",
                    "column1": "A",
                    "column2": "A",
                    "effective": "2026-01-01",
                    "deletion": None,
                    "ccmi": "0",
                }],
                M,
            )
        with self.assertRaises(ValueError):
            build_snapshot("overlap-ptp", P + [P[0]], M)
        with self.assertRaises(ValueError):
            build_snapshot("overlap-mue", P, M + [M[0]])
        with self.assertRaises(ValueError):
            evaluate(self.s, [line("C", 1, "DEMO300", units=True)])
        with self.assertRaises(ValueError):
            evaluate(self.s, [line("C", 1, "DEMO300", units=0)])

    def test_concurrent_snapshot_reload_consistency(self):
        snap_a = build_snapshot(
            "REL-A",
            P,
            M,
            ptp_coverage=Q1_COV,
            mue_coverage=Q1_COV,
            source="SYNTHETIC_A",
        )
        snap_b = build_snapshot(
            "REL-B",
            [{
                "rule_id": "B-PTP-1",
                "setting": "practitioner",
                "column1": "DEMO100",
                "column2": "DEMO200",
                "effective": "2026-01-01",
                "deletion": None,
                "ccmi": "1",
            }],
            M,
            ptp_coverage=Q1_COV,
            mue_coverage=Q1_COV,
            source="SYNTHETIC_B",
        )
        holder = SnapshotHolder(snap_a)
        batch = [line("C", 1, "DEMO100"), line("C", 2, "DEMO200", mods=["59"])]
        errors = []
        seen_releases = set()
        lock = threading.Lock()

        def reader():
            try:
                for _ in range(150):
                    snap = holder.get()
                    res = evaluate(snap, batch)
                    rels = {x["release_id"] for x in res}
                    assert rels == {snap.release_id}, f"Mixed releases: {rels} vs {snap.release_id}"
                    with lock:
                        seen_releases.update(rels)
            except Exception as exc:
                with lock:
                    errors.append(exc)

        def writer():
            for i in range(100):
                holder.swap(snap_b if i % 2 == 0 else snap_a)

        threads = [threading.Thread(target=reader) for _ in range(4)] + [threading.Thread(target=writer)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        self.assertTrue(seen_releases.issubset({"REL-A", "REL-B"}))
        self.assertTrue(len(seen_releases) >= 1)


if __name__ == "__main__":
    unittest.main()


class PartialTableTest(unittest.TestCase):
    def test_codes_outside_loaded_range_are_not_evaluated(self):
        from app.engine import build_snapshot, evaluate
        ptp = [{"rule_id": "R", "setting": "practitioner", "column1": "A100", "column2": "A200",
                "effective": "2026-01-01", "deletion": None, "ccmi": "0"}]
        cov = [("practitioner", "2026-01-01", "2026-03-31")]
        snap = build_snapshot("T", ptp, [], ptp_coverage=cov, mue_coverage=cov, ptp_code_range=("A100", "A150"))
        lines = [{"claim_id": "C", "line_no": n, "beneficiary_id": "B", "provider_id": "P", "setting": "practitioner",
                  "code": c, "date_of_service": "2026-02-01", "units": 1} for n, c in ((1, "Z900"), (2, "Z901"))]
        self.assertEqual([r["status"] for r in evaluate(snap, lines)], ["not_evaluated"] * 2)
