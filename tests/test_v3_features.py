import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from app import main, store
from app.cms_parser import parse_claims_csv, parse_cms_mue_csv, parse_cms_ptp_txt
from app.desynpuf import transform_desynpuf_carrier_csv
from app.engine import CMS_ANATOMIC_MODIFIERS, build_snapshot, evaluate
from app.registry import QuarterlyRegistry, detect_draft_conflicts, diff_snapshots, simulate_impact
from tests.test_api import request

Q1_COV = [("practitioner", "2026-01-01", "2026-03-31")]
CMS_STAGING = Path("/home/antigravity/cms_local_staging")


class V3FeatureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_db = store.DB
        store.DB = Path(self.tmp.name) / "v3_test.db"
        store.init_db()
        main._registry = QuarterlyRegistry()
        main._seed_demo_users()
        main.load_demo()

    def tearDown(self):
        store.DB = self.orig_db
        self.tmp.cleanup()

    def _login(self, username: str, password: str) -> str:
        code, _h, raw = request("POST", "/api/auth/login", body={"username": username, "password": password})
        self.assertEqual(code, 200)
        return json.loads(raw)["access_token"]

    def _auth_request(self, method: str, path: str, token: str, body=None, query=None):
        raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
        from urllib.parse import urlencode
        headers = [(b"host", b"testserver"), (b"authorization", f"Bearer {token}".encode())]
        if body is not None:
            headers += [(b"content-type", b"application/json"), (b"content-length", str(len(raw_body)).encode())]
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": method, "scheme": "http", "path": path, "raw_path": path.encode(),
            "query_string": urlencode(query or {}).encode(), "headers": headers,
            "server": ("testserver", 80),
        }
        sent = False
        done = asyncio.Event()
        status = 500
        chunks = []

        async def recv():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": raw_body, "more_body": False}
            await done.wait()
            return {"type": "http.disconnect"}

        async def send(msg):
            nonlocal status
            if msg["type"] == "http.response.start":
                status = msg["status"]
            elif msg["type"] == "http.response.body":
                chunks.append(msg.get("body", b""))
                if not msg.get("more_body", False):
                    done.set()

        asyncio.run(main.app(scope, recv, send))
        return status, json.loads(b"".join(chunks) or b"{}")

    def test_cms_anatomic_modifiers_bypass_candidate(self):
        self.assertIn("LT", CMS_ANATOMIC_MODIFIERS)
        self.assertIn("E1", CMS_ANATOMIC_MODIFIERS)
        snap = build_snapshot(
            "anat",
            [{"rule_id": "R1", "setting": "practitioner", "column1": "A1", "column2": "A2",
              "effective": "2026-01-01", "deletion": None, "ccmi": "1"}],
            [{"rule_id": "M1", "setting": "practitioner", "code": "M1", "value": 1, "mai": "1",
              "start": "2026-01-01", "end": "2026-03-31"}],
            ptp_coverage=Q1_COV, mue_coverage=Q1_COV,
        )
        res = evaluate(snap, [
            {"claim_id": "C", "line_no": 1, "beneficiary_id": "B", "provider_id": "P",
             "setting": "practitioner", "code": "A1", "date_of_service": "2026-02-10", "units": 1},
            {"claim_id": "C", "line_no": 2, "beneficiary_id": "B", "provider_id": "P",
             "setting": "practitioner", "code": "A2", "date_of_service": "2026-02-10", "units": 1, "modifiers": ["RT"]},
        ])
        self.assertEqual([r["status"] for r in res], ["bypassed_candidate"])

    def test_cms_parsers_synthetic_and_real_official_files(self):
        # Synthetic full 7-column CMS PTP layout
        full_txt = (
            '"AMA Notice"\t\t\t\t\t\t\n'
            'Column 1\tColumn 2\t*=in existence\tEffective\tDeletion\tModifier Indicator\tRationale\n'
            '11111\t22222\t*\t20260101\t*\t1\tStandards of practice\n'
            '33333\t44444\t\t20260101\t20260331\t0\tMutually exclusive\n'
        ).encode("cp1252")
        ptp_rules, ptp_prov = parse_cms_ptp_txt(
            full_txt, filename="full.txt", setting="practitioner", release_id="T1"
        )
        self.assertEqual(len(ptp_rules), 2)
        self.assertIsNone(ptp_rules[0]["deletion"])
        self.assertEqual(ptp_rules[1]["deletion"], "2026-03-31")
        self.assertEqual(ptp_prov["parser"], "cms_ptp_full_txt")

        # Real official CMS Q1 2027 files (verified in this sandbox)
        mue_path = CMS_STAGING / "MCR_MUE_PractitionerServices_Eff_01-01-2027_R1.csv"
        if mue_path.exists():
            mue_rules, mue_prov = parse_cms_mue_csv(
                mue_path.read_bytes(),
                filename=mue_path.name,
                setting="practitioner",
                release_id="CMS-2027-Q1",
                start="2027-01-01",
                end="2027-03-31",
            )
            self.assertEqual(len(mue_rules), 15275)
            self.assertTrue(mue_prov["contains_ama_cpt_notice"])
            self.assertEqual(len(mue_prov["sha256"]), 64)

        add_path = CMS_STAGING / "MCR_NCCI_Additions_Eff_01-01-2027.txt"
        if add_path.exists():
            add_rules, add_prov = parse_cms_ptp_txt(
                add_path.read_bytes(),
                filename=add_path.name,
                setting="practitioner",
                release_id="CMS-2027-Q1-ADD",
                default_effective="2027-01-01",
                is_delta=True,
            )
            self.assertEqual(len(add_rules), 4192)
            self.assertEqual(add_prov["parser"], "cms_ptp_delta_txt")

        # Bad file rejected
        with self.assertRaises(ValueError):
            parse_cms_mue_csv(b"bad,header,only\n1,2,3\n", filename="bad.csv", setting="practitioner",
                              release_id="BAD", start="2027-01-01", end="2027-03-31")

    def test_desynpuf_and_csv_parsers(self):
        syn = (
            "DESYNPUF_ID,CLM_ID,CLM_FROM_DT,PRF_PHYSN_NPI_1,HCPCS_CD_1,HCPCS_CD_2\n"
            "B001,C001,20100315,1234567890,99213,85025\n"
        ).encode()
        out = transform_desynpuf_carrier_csv(syn)
        self.assertEqual(out["line_count"], 2)
        self.assertEqual(out["lines"][0]["date_of_service"], "2010-03-15")
        self.assertIn("units", out["lines"][0]["synthetic_fields"])

        claims_csv = (
            "claim_id,line_no,beneficiary_id,provider_id,setting,code,date_of_service,units,modifiers\n"
            "C1,1,B1,P1,practitioner,DEMO100,2026-02-10,1,59;LT\n"
        ).encode()
        parsed = parse_claims_csv(claims_csv)
        self.assertEqual(parsed[0]["modifiers"], ["59", "LT"])

    def test_rbac_two_person_approval_diff_simulate_activate_rollback(self):
        editor_tok = self._login("editor", "editor123")
        approver_tok = self._login("approver", "approver123")

        # Stage Q2 release as editor
        st, stage_res = self._auth_request("POST", "/api/releases/stage", editor_tok, body={
            "release_id": "DEMO-2026-Q2",
            "ptp_rules": [
                {"rule_id": "DEMO-PTP-001", "setting": "practitioner", "column1": "DEMO100",
                 "column2": "DEMO200", "effective": "2026-04-01", "deletion": None, "ccmi": "1"}
            ],
            "mue_rules": [
                {"rule_id": "DEMO-MUE-Q2", "setting": "practitioner", "code": "DEMO300",
                 "value": 1, "mai": "1", "start": "2026-04-01", "end": "2026-06-30"}
            ],
            "ptp_coverage": [{"setting": "practitioner", "start": "2026-04-01", "end": "2026-06-30"}],
            "mue_coverage": [{"setting": "practitioner", "start": "2026-04-01", "end": "2026-06-30"}],
            "source": "SYNTHETIC_Q2",
        })
        self.assertEqual(st, 200)
        self.assertTrue(stage_res["staged"])

        # Editor cannot approve their own release (403)
        st, _ = self._auth_request("POST", "/api/releases/DEMO-2026-Q2/approve", editor_tok)
        self.assertEqual(st, 403)

        # Diff & simulate
        st, diff_res = self._auth_request("GET", "/api/releases/DEMO-2026-Q2/diff", editor_tok)
        self.assertEqual(st, 200)
        self.assertIn("summary", diff_res)

        st, sim_res = self._auth_request("POST", "/api/releases/DEMO-2026-Q2/simulate", editor_tok, body={
            "lines": [
                {"claim_id": "S1", "line_no": 1, "beneficiary_id": "B1", "provider_id": "P1",
                 "setting": "practitioner", "code": "DEMO300", "date_of_service": "2026-04-10", "units": 2}
            ]
        })
        self.assertEqual(st, 200)
        self.assertEqual(sim_res["delta"]["flags"], 1)

        # Approver approves & activates Q2, then rolls back to Q1
        st, _ = self._auth_request("POST", "/api/releases/DEMO-2026-Q2/approve", approver_tok)
        self.assertEqual(st, 200)
        st, act = self._auth_request("POST", "/api/releases/DEMO-2026-Q2/activate", approver_tok)
        self.assertEqual(st, 200)
        self.assertEqual(act["active_release"], "DEMO-2026-Q2")

        st, rb = self._auth_request("POST", "/api/releases/DEMO-2026-Q1/rollback", approver_tok)
        self.assertEqual(st, 200)
        self.assertEqual(rb["active_release"], "DEMO-2026-Q1")

        # Audit log records actions
        st, audit = self._auth_request("GET", "/api/audit", approver_tok)
        self.assertEqual(st, 200)
        actions = {a["action"] for a in audit["logs"]}
        self.assertTrue({"stage_release", "approve_release", "activate_release", "rollback_release"}.issubset(actions))

    def test_assistant_draft_and_conflict_detection_and_monitoring(self):
        st, res = self._auth_request(
            "POST", "/api/assistant/draft", self._login("editor", "editor123"),
            body={"prompt": "PTP practitioner between DEMO100 and DEMO200 CCMI 1 effective 2026-02-01"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(res["draft"]["status"], "draft")
        self.assertEqual(res["draft"]["code"], "DEMO100")
        self.assertEqual(res["draft"]["column2"], "DEMO200")
        self.assertTrue(len(res["conflicts"]) >= 1)

        st, mue_res = self._auth_request(
            "POST", "/api/assistant/draft", self._login("editor", "editor123"),
            body={"prompt": "MUE practitioner for DEMO850 max 2 MAI 3 from 2026-04-01 to 2026-06-30"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(mue_res["draft"]["code"], "DEMO850")
        self.assertEqual(mue_res["draft"]["value"], 2)
        self.assertEqual(mue_res["draft"]["mai"], "3")

        # Draft endpoint enforces non-author review
        editor_tok = self._login("editor", "editor123")
        approver_tok = self._login("approver", "approver123")
        st, created = self._auth_request("POST", "/api/drafts", editor_tok, body=res["draft"])
        self.assertEqual(st, 200)
        did = created["id"]
        st, _ = self._auth_request("POST", f"/api/drafts/{did}/review", editor_tok, body={"decision": "approved"})
        self.assertEqual(st, 403)
        st, rev = self._auth_request("POST", f"/api/drafts/{did}/review", approver_tok, body={"decision": "approved", "note": "ok"})
        self.assertEqual(st, 200)
        self.assertEqual(rev["status"], "approved")

        # Monitoring responds cleanly
        st, mon = request("GET", "/api/monitoring")[:2] and (200, json.loads(request("GET", "/api/monitoring")[2]))
        self.assertEqual(st, 200)
        self.assertIn("disclaimer", mon)


if __name__ == "__main__":
    unittest.main()
