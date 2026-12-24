import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

from app import main, store
from app.auth import create_token


async def _asgi_request(app, method: str, path: str, query: dict | None = None, body: dict | None = None):
    raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
    query_string = urlencode(query or {}).encode("utf-8")
    headers = [(b"host", b"testserver"), (b"authorization", f"Bearer {create_token('admin', 'admin')}".encode())]
    if body is not None:
        headers.append((b"content-type", b"application/json"))
        headers.append((b"content-length", str(len(raw_body)).encode("utf-8")))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": query_string,
        "headers": headers,
        "server": ("testserver", 80),
    }

    sent = False
    done = asyncio.Event()
    status_code = 500
    response_headers = []
    chunks = []

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        await done.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = message["status"]
            response_headers.extend(message.get("headers", []))
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))
            if not message.get("more_body", False):
                done.set()

    await app(scope, receive, send)
    payload_bytes = b"".join(chunks)
    return status_code, dict((k.decode().lower(), v.decode()) for k, v in response_headers), payload_bytes


def request(method: str, path: str, query: dict | None = None, body: dict | None = None):
    return asyncio.run(_asgi_request(main.app, method, path, query=query, body=body))


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_db = store.DB
        store.DB = Path(self.tmp.name) / "test.db"
        store.init_db()
        main.load_demo()

    def tearDown(self):
        store.DB = self.orig_db
        self.tmp.cleanup()

    def test_health_and_rules_and_releases(self):
        code, _hdrs, raw = request("GET", "/api/health")
        self.assertEqual(code, 200)
        health = json.loads(raw)
        self.assertEqual(health["active_release"], "DEMO-2026-Q1")
        self.assertFalse(health["cms_validated"])
        self.assertFalse(health["coverage_is_inferred"])

        code, _hdrs, raw = request("GET", "/api/rules", query={"include_rules": "true"})
        self.assertEqual(code, 200)
        rules = json.loads(raw)
        self.assertEqual(rules["ptp_rule_count"], 2)
        self.assertEqual(rules["mue_rule_count"], 3)
        self.assertEqual(len(rules["ptp_rules"]), 2)
        self.assertEqual(len(rules["mue_rules"]), 3)
        self.assertEqual(rules["ptp_coverage"][0]["end"], "2026-03-31")

        code, _hdrs, raw = request("GET", "/api/releases")
        self.assertEqual(code, 200)
        rels = json.loads(raw)
        self.assertEqual(rels["active_release"], "DEMO-2026-Q1")
        self.assertTrue(rels["releases"][0]["active"])

    def test_evaluate_counts_mai3_and_coverage_gap_and_history(self):
        lines = [
            {"claim_id": "CLM1", "line_no": 1, "beneficiary_id": "B1", "provider_id": "P1",
             "setting": "practitioner", "code": "DEMO100", "date_of_service": "2026-02-10", "units": 1},
            {"claim_id": "CLM1", "line_no": 2, "beneficiary_id": "B1", "provider_id": "P1",
             "setting": "practitioner", "code": "DEMO200", "date_of_service": "2026-02-10", "units": 1},
            {"claim_id": "CLM2", "line_no": 1, "beneficiary_id": "B1", "provider_id": "P1",
             "setting": "practitioner", "code": "DEMO700", "date_of_service": "2026-02-10", "units": 5},
            {"claim_id": "CLM3", "line_no": 1, "beneficiary_id": "B1", "provider_id": "P1",
             "setting": "practitioner", "code": "DEMO500", "date_of_service": "2026-02-10", "units": 1},
            {"claim_id": "CLM3", "line_no": 2, "beneficiary_id": "B1", "provider_id": "P1",
             "setting": "practitioner", "code": "DEMO600", "date_of_service": "2026-02-10", "units": 1,
             "modifiers": ["59"]},
        ]
        code, _hdrs, raw = request("POST", "/api/evaluate", body={"lines": lines})
        self.assertEqual(code, 200)
        data = json.loads(raw)
        self.assertEqual(data["flag_count"], 1)
        self.assertEqual(data["review_required_count"], 1)
        self.assertEqual(data["bypassed_candidate_count"], 1)
        self.assertEqual(data["not_evaluated_count"], 0)
        self.assertEqual(data["result_count"], 3)
        self.assertTrue(len(data["warnings"]) >= 1)  # batch_complete not attested

        # Out-of-coverage Q2 line must report not_evaluated, not flag
        q2 = [{"claim_id": "Q2", "line_no": 1, "beneficiary_id": "B1", "provider_id": "P1",
               "setting": "practitioner", "code": "DEMO100", "date_of_service": "2026-04-01", "units": 1}]
        code, _hdrs, raw = request("POST", "/api/evaluate", body={"lines": q2, "batch_complete": True})
        self.assertEqual(code, 200)
        q2_data = json.loads(raw)
        self.assertEqual(q2_data["flag_count"], 0)
        self.assertEqual(q2_data["not_evaluated_count"], 2)
        self.assertEqual(q2_data["warnings"], [])

        # History endpoints reflect accurate breakdown
        code, _hdrs, raw = request("GET", "/api/history")
        self.assertEqual(code, 200)
        hist = json.loads(raw)
        self.assertEqual(len(hist), 2)
        self.assertEqual(hist[0]["flag_count"], 0)
        self.assertEqual(hist[0]["not_evaluated_count"], 2)
        self.assertEqual(hist[1]["flag_count"], 1)
        self.assertEqual(hist[1]["review_required_count"], 1)

        code, _hdrs, raw = request("GET", f"/api/history/{data['evaluation_id']}")
        self.assertEqual(code, 200)
        detail = json.loads(raw)
        self.assertEqual(detail["counts"]["review_required"], 1)

    def test_draft_validation_and_persistence(self):
        # Missing column2 for PTP draft rejected with 422
        code, _hdrs, _raw = request("POST", "/api/drafts", body={
            "rule_type": "PTP", "rule_id": "BAD-1", "setting": "practitioner",
            "code": "A", "ccmi": "0", "effective": "2026-01-01",
        })
        self.assertEqual(code, 422)

        # Valid MUE draft persists
        code, _hdrs, raw = request("POST", "/api/drafts", body={
            "rule_type": "MUE", "rule_id": "D-MUE-1", "setting": "practitioner",
            "code": "DEMO900", "value": 2, "mai": "3", "start": "2026-01-01", "end": "2026-03-31",
        })
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(raw)["saved"])

        code, _hdrs, raw = request("GET", "/api/drafts")
        self.assertEqual(code, 200)
        self.assertEqual(len(json.loads(raw)), 1)

    def test_download_endpoints_work(self):
        code, _hdrs, raw = request("GET", "/api/download-rules")
        self.assertEqual(code, 200)
        info = json.loads(raw)
        for key in ("ptp_file", "mue_file"):
            c, _h, body = request("GET", info[key])
            self.assertEqual(c, 200)
            self.assertIsInstance(json.loads(body), list)


if __name__ == "__main__":
    unittest.main()
