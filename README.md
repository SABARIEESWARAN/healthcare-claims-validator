# ClaimGuard AI — Full-Stack Payment Integrity Platform (v3.0.0-demo)

A deterministic, explainable, time-aware healthcare claims validation platform built with **FastAPI + Python stdlib rules engine + SQLite governance/audit store + multi-tab browser UI**.

## Critical Data & Licensing Notice
- Bundled default rules (`data/demo_*.json`) and claims (`data/demo_claim_lines.csv`) are fictional (`SYNTHETIC_DEMO`) and **not CMS-validated**.
- Full official CMS Medicare PTP tables are behind the AMA CPT license agreement (`/license/ama`) and were **not** downloaded or bypassed.
- Non-gated official CMS Q1 2027 Practitioner Services MUE CSV and PTP quarterly delta files were downloaded solely to verify real parser layouts and SHA-256 provenance **outside** this repository/ZIP; zero raw CPT-coded CMS files are redistributed here.
- Never upload PHI to a prototype environment.

## Quick Start (Python 3.10+)
```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```
Open http://127.0.0.1:8000 (API docs: http://127.0.0.1:8000/docs).

### Local Demo Accounts (RBAC & Two-Person Approval)
Enabled by default for local demos (`CLAIMGUARD_DEMO_AUTH=1`; set `CLAIMGUARD_DEMO_AUTH=0` in production and provide `CLAIMGUARD_SECRET`):
- `editor` / `editor123` (`editor`: stage releases, draft rules, run AI drafts)
- `approver` / `approver123` (`approver`: approve/reject others' drafts & releases, activate, rollback)
- `admin` / `admin123` (`admin`: all actions + user list + SQLite backup)
- `viewer` / `viewer123` (`viewer`: read-only)

## Run Verification Scripts
```bash
python -m unittest discover -s tests -v
python scripts/evaluate_gold.py
python scripts/benchmark.py
```

## Measured Results (23 December 2026, Remote Linux VM, Python 3.12.16)
- **Automated Tests:** **22 passed, 0 failed** (13 engine + 4 API + 5 V3/CMS/RBAC/AI/monitoring tests).
- **Real CMS Q1 2027 Parser Check (local staging, excluded from ZIP):**
  - `MCR_MUE_PractitionerServices_Eff_01-01-2027_R1.csv`: **15,275 rows** (`MAI 1`: 41, `MAI 2`: 5,533, `MAI 3`: 9,701)
  - `MCR_NCCI_Additions_Eff_01-01-2027.txt`: **4,192 rows**
  - `MCR_NCCI_Deletions_Eff_01-01-2027.txt`: **9,066 rows**
  - `MCR_NCCI_CCMIChgs_Eff_01-01-2027.txt`: **19 rows**
- **360-Case Synthetic Gold Evaluation (`SYNTHETIC_GOLD_TEST_SET`):**
  - PTP: TP=71, FP=0, FN=0, Precision=`1.0`, Recall=`1.0`, F1=`1.0`
  - MUE: TP=90, FP=0, FN=0, Precision=`1.0`, Recall=`1.0`, F1=`1.0`
  - MAI 3 `review_required` accuracy: `100%` | Coverage-gap `not_evaluated` accuracy: `100%` | Invalid input rejection: `100%`
  - *(Verifies deterministic engine semantics only; not an official CMS coding accuracy claim.)*
- **End-to-End Throughput Benchmark (200,000 synthetic PTP + 15,275 synthetic MUE rules, 4-CPU Linux x86_64):**
  - Index build: **3.16 s**
  - 10,000 lines: **0.14 s** (`71,634 lines/s`)
  - 100,000 lines: **1.49 s** (`67,052 lines/s`)
  - 500,000 lines: **7.58 s** (`66,008 lines/s`)
  - **1,000,000 lines: 14.76 s** (read/parse `2.93 s`, eval `10.87 s`, write `0.51 s`, **`67,750 lines/s`**, chunk p50 `105.9 ms`, p95 `117.8 ms`, peak RSS **`272.9 MB`**, 59,622 results) — **well under the 60 s target**. *(Reproduce on the actual target laptop before submission.)*

## Architecture Overview
```
app/
  engine.py      — Immutable Snapshot, SnapshotHolder, CMS FAQ modifier sets, MAI 1/2/3, coverage gaps, warnings
  cms_parser.py  — Official CMS MUE CSV & PTP full/delta TXT parsers (cp1252, AMA preamble, SHA-256 provenance) + claim CSV loader
  desynpuf.py    — Wide-to-long DE-SynPUF Carrier Claims (HCPCS_CD_1..13) transformer (explicit synthetic field tags)
  registry.py    — Multi-quarter QuarterlyRegistry, rule diffing, impact simulation, draft conflict detection
  auth.py        — Stdlib scrypt + HMAC-SHA256 bearer auth & RBAC
  store.py       — SQLite persistence, migrations, audit logs, users, online backup()
  assistant.py   — Safe offline NL-to-RuleDraft parser & diff/impact summarizers (non-authoritative)
  monitoring.py  — Statistical drift/anomaly alerts (fixed thresholds + robust MAD z-score)
  main.py        — FastAPI v3.0.0-demo backend serving all API routes + dashboard
static/          — Zero-CDN multi-tab HTML/CSS/JS dashboard
scripts/         — evaluate_gold.py (360 synthetic cases) & benchmark.py (10k–1M end-to-end)
data/            — Synthetic demo rules/claims, gold set JSON, CMS coder-review template CSV
reports/         — Latest measured JSON reports served by the dashboard
tests/           — test_engine.py, test_api.py, test_v3_features.py
```

## Remaining Work for Production / Official CMS Validation
1. Accept the AMA CPT license directly on CMS.gov to download the full quarterly Practitioner/Outpatient/DME PTP tables locally and ingest via `POST /api/releases/import-cms`.
2. Populate `data/cms_gold_template.csv` with certified-coder-reviewed cases backed by official CMS NCCI manuals.
3. Re-run `scripts/benchmark.py` on the target submission laptop and stress-test concurrent API workers.
4. Disable `CLAIMGUARD_DEMO_AUTH`, set `CLAIMGUARD_SECRET`, migrate SQLite to PostgreSQL if multi-instance deployment is required, and place behind TLS/SSO.

## v3.1 security changes
- Release IDs are immutable; approval needs a staged release; rollback needs a previously activated one.
- Claims are only evaluated against activated releases. Use simulate to preview others.
- Evaluation, history, audit, rules and drafts require login.
- With `CLAIMGUARD_DEMO_AUTH=0`: set `CLAIMGUARD_SECRET`, then create users with `scripts/manage_users.py`. Demo accounts are refused.
- With several workers, set `CLAIMGUARD_SECRET` so tokens work on all of them.

## v3.2 changes
- A CMS import is treated as a partial PTP table: codes outside its column-one range are `not_evaluated`.
- Upload limit is 80 MB (`CLAIMGUARD_MAX_UPLOAD_MB`). One PTP file per release; the full-table reader is untested on real CMS files.
- The measured results above are from v3.0. Rerun tests and benchmark on your own machine.

## Load the official CMS Q1 2027 tables
Put the unmodified CMS ZIPs in one folder outside the repo, then run:
```bash
python scripts/load_cms.py path/to/cms_zips
```
Restart the server, sign in as `approver`, approve `CMS-2027Q1` and activate it.
Loads PTP (practitioner, outpatient) and MUE (practitioner, DME) for 2027-01-01 to 2027-03-31. Outpatient MUE is loaded only if its ZIP is present. Allow about 2 GB of RAM. Do not commit or share `data/claimguard.db`: it holds AMA-licensed CPT codes.

### Medicaid outpatient PTP (reference only)
```bash
python scripts/load_cms.py path/to/cms_zips --medicaid
CLAIMGUARD_DB=data/claimguard_medicaid.db uvicorn app.main:app --reload
```
PowerShell: `$env:CLAIMGUARD_DB="data/claimguard_medicaid.db"` before `uvicorn`. It is a separate database so Medicaid and Medicare edits never mix. No Medicaid MUE is loaded. The CMS file says state Medicaid programs should not use it as their edit file.
