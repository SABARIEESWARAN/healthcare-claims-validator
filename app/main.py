import json
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import store
from .assistant import draft_rule_from_text, summarize_diff, summarize_impact
from .auth import create_token, get_current_user, hash_password, require_role, verify_password, verify_token
from .cms_parser import parse_claims_csv, parse_cms_mue_csv, parse_cms_ptp_txt
from .desynpuf import transform_desynpuf_carrier_csv
from .engine import Snapshot, build_snapshot, count_results, evaluate_with_summary
from .models import (
    AssistantDraftRequest,
    DraftReviewRequest,
    EvaluateRequest,
    LoginRequest,
    RuleDraft,
    RuleImportRequest,
    SimulateRequest,
)
from .monitoring import analyze_operational_metrics
from .registry import QuarterlyRegistry, detect_draft_conflicts, diff_snapshots, simulate_impact

BASE = Path(__file__).resolve().parent.parent
_registry = QuarterlyRegistry()

DEMO_RELEASE_ID = "DEMO-2026-Q1"
DEMO_COVERAGE = [("practitioner", date(2026, 1, 1), date(2026, 3, 31))]
MAX_UPLOAD_BYTES = int(os.environ.get("CLAIMGUARD_MAX_UPLOAD_MB", "80")) * 1024 * 1024
DEMO_AUTH_ENABLED = os.environ.get("CLAIMGUARD_DEMO_AUTH", "1") != "0"


def _seed_demo_users() -> None:
    if not DEMO_AUTH_ENABLED:
        return
    # Local hackathon demo accounts ONLY. Disable with CLAIMGUARD_DEMO_AUTH=0 in production.
    for uname, pwd, role in (
        ("editor", os.environ.get("CLAIMGUARD_EDITOR_PASSWORD", "editor123"), "editor"),
        ("approver", os.environ.get("CLAIMGUARD_APPROVER_PASSWORD", "approver123"), "approver"),
        ("admin", os.environ.get("CLAIMGUARD_ADMIN_PASSWORD", "admin123"), "admin"),
        ("viewer", os.environ.get("CLAIMGUARD_VIEWER_PASSWORD", "viewer123"), "viewer"),
    ):
        if store.get_user(uname) is None:
            store.upsert_user(uname, hash_password(pwd), role, is_demo=True)


def _serialize_coverage(cov: tuple[tuple[str, date, date | None], ...]) -> list[dict[str, Any]]:
    return [
        {
            "setting": setting,
            "start": start.isoformat(),
            "end": end.isoformat() if end is not None else None,
        }
        for setting, start, end in cov
    ]


def _serialize_ptp_rules(snapshot: Snapshot, search: str = "", limit: int = 200) -> list[dict[str, Any]]:
    q = search.strip().upper()
    rows: list[dict[str, Any]] = []
    for entries in snapshot.ptp.values():
        for r in entries:
            if q and q not in r["rule_id"] and q not in r["column1"] and q not in r["column2"]:
                continue
            rows.append(
                {
                    "rule_id": r["rule_id"],
                    "setting": r["setting"],
                    "column1": r["column1"],
                    "column2": r["column2"],
                    "ccmi": r["ccmi"],
                    "effective": r["effective"].isoformat(),
                    "deletion": r["deletion"].isoformat() if r["deletion"] else None,
                    "is_em_column2": r.get("is_em_column2", False),
                    "allowed_modifiers": (
                        sorted(r["allowed_modifiers"])
                        if r.get("allowed_modifiers") is not None
                        else None
                    ),
                }
            )
            if len(rows) >= limit:
                break
        if len(rows) >= limit:
            break
    rows.sort(key=lambda x: (x["setting"], x["rule_id"]))
    return rows


def _serialize_mue_rules(snapshot: Snapshot, search: str = "", limit: int = 200) -> list[dict[str, Any]]:
    q = search.strip().upper()
    rows: list[dict[str, Any]] = []
    for entries in snapshot.mue.values():
        for r in entries:
            if q and q not in r["rule_id"] and q not in r["code"]:
                continue
            rows.append(
                {
                    "rule_id": r["rule_id"],
                    "setting": r["setting"],
                    "code": r["code"],
                    "value": r["value"],
                    "mai": r["mai"],
                    "start": r["start"].isoformat(),
                    "end": r["end"].isoformat(),
                }
            )
            if len(rows) >= limit:
                break
        if len(rows) >= limit:
            break
    rows.sort(key=lambda x: (x["setting"], x["rule_id"]))
    return rows


def _load_persisted_releases() -> None:
    for item in store.get_releases():
        rid = item["release_id"]
        if _registry.get(rid) is not None:
            continue
        full = store.get_release_full(rid)
        if not full:
            continue
        cov = full["coverage"]
        ptp_cov = cov.get("ptp_coverage")
        mue_cov = cov.get("mue_coverage")
        snap = build_snapshot(
            rid,
            full["ptp_rules"],
            full["mue_rules"],
            ptp_coverage=[(c["setting"], c["start"], c["end"]) for c in ptp_cov] if ptp_cov is not None else None,
            mue_coverage=[(c["setting"], c["start"], c["end"]) for c in mue_cov] if mue_cov is not None else None,
            ptp_code_range=cov.get("ptp_code_range"), source=full["source"],
            cms_validated=full["cms_validated"],
            metadata=full["provenance"],
        )
        _registry.register(snap, make_active=(full["status"] == "active"))


def load_demo() -> Snapshot:
    ptp = json.loads((BASE / "data" / "demo_ptp_rules.json").read_text())
    mue = json.loads((BASE / "data" / "demo_mue_rules.json").read_text())
    snapshot = build_snapshot(
        DEMO_RELEASE_ID,
        ptp,
        mue,
        ptp_coverage=DEMO_COVERAGE,
        mue_coverage=DEMO_COVERAGE,
        source="SYNTHETIC_DEMO",
        cms_validated=False,
        metadata={"quarter": "2026Q1", "note": "Synthetic demonstration fixtures only"},
    )
    _registry.register(snapshot, make_active=True)
    cov_payload = {
        "ptp_coverage": _serialize_coverage(snapshot.ptp_coverage),
        "mue_coverage": _serialize_coverage(snapshot.mue_coverage),
    }
    store.save_release(
        DEMO_RELEASE_ID,
        ptp,
        mue,
        source="SYNTHETIC_DEMO",
        status="active",
        staged_by="system",
        approved_by="system-demo-seed",
        coverage=cov_payload,
        provenance={"quarter": "2026Q1", "note": "Synthetic demonstration fixtures only"},
        cms_validated=False,
        overwrite=False,
    )
    return snapshot


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if not DEMO_AUTH_ENABLED and not os.environ.get("CLAIMGUARD_SECRET"):
        raise RuntimeError("Set CLAIMGUARD_SECRET when demo auth is off")
    store.init_db()
    _seed_demo_users()
    load_demo()
    _load_persisted_releases()
    yield


app = FastAPI(
    title="ClaimGuard AI",
    version="3.0.0-demo",
    description=(
        "Deterministic claims-edit platform with CMS parsers, quarterly release governance, "
        "RBAC two-person approval, impact simulation, gold-set metrics, and safe draft assistance."
    ),
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


def _released_ids() -> set[str]:
    """Releases that went through approval and activation."""
    return {r for r, s in store.release_statuses().items() if s in {"active", "superseded"}}


def _require_new_release(release_id: str) -> None:
    if release_id in store.release_statuses():
        raise HTTPException(409, f"Release '{release_id}' already exists; releases are immutable, use a new ID")


def _operator(user: dict[str, Any] = Depends(get_current_user)) -> None:
    require_role(user, {"editor", "approver", "admin"})


READ = [Depends(get_current_user)]
WRITE = [Depends(_operator)]


def _sync_active() -> None:
    # The database is the source of truth, so every worker process follows activations.
    active = next((r for r, s in store.release_statuses().items() if s == "active"), None)
    try:
        current = _registry.active().release_id
    except RuntimeError:
        current = None
    if active and active != current:
        _resolve_snapshot_or_404(active)
        _registry.activate(active)


def _active_snapshot() -> Snapshot:
    _sync_active()
    try:
        return _registry.active()
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc


def _resolve_snapshot_or_404(release_id: str) -> Snapshot:
    snap = _registry.get(release_id)
    if snap is not None:
        return snap
    full = store.get_release_full(release_id)
    if full is None:
        raise HTTPException(404, f"Release '{release_id}' not found")
    cov = full["coverage"]
    ptp_cov = cov.get("ptp_coverage")
    mue_cov = cov.get("mue_coverage")
    snap = build_snapshot(
        release_id,
        full["ptp_rules"],
        full["mue_rules"],
        ptp_coverage=[(c["setting"], c["start"], c["end"]) for c in ptp_cov] if ptp_cov is not None else None,
        mue_coverage=[(c["setting"], c["start"], c["end"]) for c in mue_cov] if mue_cov is not None else None,
        ptp_code_range=cov.get("ptp_code_range"), source=full["source"],
        cms_validated=full["cms_validated"],
        metadata=full["provenance"],
    )
    _registry.register(snap, make_active=False)
    return snap


def _optional_user(authorization: str | None = Header(default=None)) -> dict[str, Any] | None:
    if not authorization:
        return None
    if not authorization.lower().startswith("bearer "):
        return None
    return verify_token(authorization.split(" ", 1)[1].strip())


def _eval_payload(
    req: list[dict[str, Any]],
    *,
    batch_complete: bool | None = None,
    release_id: str | None = None,
    auto_select_release: bool = False,
) -> dict[str, Any]:
    if release_id:
        if release_id not in _released_ids():
            raise HTTPException(409, "Unapproved releases can only be previewed with simulate")
        snap = _resolve_snapshot_or_404(release_id)
        summary = evaluate_with_summary(snap, req, batch_complete=batch_complete)
        results = summary["results"]
        counts = summary["counts"]
        warnings = summary["warnings"]
        active_rel = snap.release_id
        source = snap.source
        cms_val = snap.cms_validated
        inferred = snap.coverage_is_inferred
    elif auto_select_release:
        grouped: dict[str, list[dict[str, Any]]] = {}
        eligible = _released_ids()
        for rid in eligible:
            _resolve_snapshot_or_404(rid)
        for line in req:
            chosen = _registry.resolve_for_date(line["setting"], line["date_of_service"], eligible)
            grouped.setdefault(chosen.release_id, []).append(line)
        results = []
        warnings = []
        for rid, batch_lines in grouped.items():
            snap = _resolve_snapshot_or_404(rid)
            sub = evaluate_with_summary(snap, batch_lines, batch_complete=batch_complete)
            results.extend(sub["results"])
            for w in sub["warnings"]:
                if w not in warnings:
                    warnings.append(w)
        counts = count_results(results)
        active_rel = ",".join(sorted(grouped.keys()))
        source = "MULTI_RELEASE"
        cms_val = all(_resolve_snapshot_or_404(r).cms_validated for r in grouped)
        inferred = any(_resolve_snapshot_or_404(r).coverage_is_inferred for r in grouped)
    else:
        snap = _active_snapshot()
        summary = evaluate_with_summary(snap, req, batch_complete=batch_complete)
        results = summary["results"]
        counts = summary["counts"]
        warnings = summary["warnings"]
        active_rel = snap.release_id
        source = snap.source
        cms_val = snap.cms_validated
        inferred = snap.coverage_is_inferred

    eval_id = store.save_evaluation(req, results)
    return {
        "evaluation_id": eval_id,
        "release_id": active_rel,
        "source": source,
        "cms_validated": cms_val,
        "coverage_is_inferred": inferred,
        "batch_complete": batch_complete,
        "line_count": len(req),
        "result_count": counts["total_results"],
        "flag_count": counts["flag"],
        "review_required_count": counts["review_required"],
        "bypassed_candidate_count": counts["bypassed_candidate"],
        "not_evaluated_count": counts["not_evaluated"],
        "counts": counts,
        "warnings": warnings,
        "results": results,
    }


async def _read_upload_limited(upload: UploadFile) -> bytes:
    data = await upload.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"Upload exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit")
    return data


@app.get("/")
def home():
    return FileResponse(BASE / "static" / "index.html")


@app.get("/api/health")
def health():
    snap = _active_snapshot()
    return {
        "status": "ok",
        "version": app.version,
        "active_release": snap.release_id,
        "loaded_releases": _registry.list_ids(),
        "source": snap.source,
        "rules_are_fictional": not snap.cms_validated,
        "cms_validated": snap.cms_validated,
        "coverage_is_inferred": snap.coverage_is_inferred,
        "demo_auth_enabled": DEMO_AUTH_ENABLED,
    }


# ---------- Authentication ----------

@app.post("/api/auth/login")
def login(payload: LoginRequest):
    user = store.get_user(payload.username.strip())
    if (not user or not verify_password(payload.password, user["password_hash"])
            or (user["is_demo"] and not DEMO_AUTH_ENABLED)):
        raise HTTPException(401, "Invalid username or password")
    token = create_token(user["username"], user["role"])
    store.log_audit(user["username"], "login", "user", user["username"], {"role": user["role"]})
    return {
        "access_token": token,
        "token_type": "bearer",
        "username": user["username"],
        "role": user["role"],
        "is_demo": bool(user["is_demo"]),
    }


@app.get("/api/auth/me")
def me(user: dict[str, Any] = Depends(get_current_user)):
    return {"username": user["sub"], "role": user["role"]}


@app.get("/api/auth/users")
def list_users(user: dict[str, Any] = Depends(get_current_user)):
    require_role(user, {"admin"})
    return {"users": store.list_users()}


# ---------- Rules & Releases ----------

@app.get("/api/rules", dependencies=READ)
def rules(
    include_rules: bool = False,
    search: str = "",
    limit: int = Query(default=200, ge=1, le=2000),
    release_id: str | None = None,
):
    snap = _resolve_snapshot_or_404(release_id) if release_id else _active_snapshot()
    payload: dict[str, Any] = {
        "release_id": snap.release_id,
        "source": snap.source,
        "cms_validated": snap.cms_validated,
        "coverage_is_inferred": snap.coverage_is_inferred,
        "ptp_rule_count": snap.ptp_rule_count,
        "mue_rule_count": snap.mue_rule_count,
        "ptp_coverage": _serialize_coverage(snap.ptp_coverage),
        "mue_coverage": _serialize_coverage(snap.mue_coverage),
        "metadata": dict(snap.metadata),
    }
    if include_rules:
        payload["ptp_rules"] = _serialize_ptp_rules(snap, search=search, limit=limit)
        payload["mue_rules"] = _serialize_mue_rules(snap, search=search, limit=limit)
    return payload


@app.get("/api/releases", dependencies=READ)
def releases():
    snap = _active_snapshot()
    items = store.get_releases()
    for item in items:
        item["active"] = item["release_id"] == snap.release_id
    return {"active_release": snap.release_id, "releases": items}


@app.post("/api/releases/stage")
def stage_release(payload: RuleImportRequest, user: dict[str, Any] = Depends(get_current_user)):
    require_role(user, {"editor", "admin"})
    _require_new_release(payload.release_id)
    try:
        ptp_cov = [(c.setting, c.start, c.end) for c in payload.ptp_coverage] if payload.ptp_coverage else None
        mue_cov = [(c.setting, c.start, c.end) for c in payload.mue_coverage] if payload.mue_coverage else None
        snap = build_snapshot(
            payload.release_id,
            payload.ptp_rules,
            payload.mue_rules,
            ptp_coverage=ptp_cov,
            mue_coverage=mue_cov,
            source=payload.source,
            cms_validated=False,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    _registry.register(snap, make_active=False)
    cov_payload = {
        "ptp_coverage": _serialize_coverage(snap.ptp_coverage),
        "mue_coverage": _serialize_coverage(snap.mue_coverage),
    }
    store.save_release(
        snap.release_id,
        payload.ptp_rules,
        payload.mue_rules,
        source=payload.source,
        status="staged",
        staged_by=user["sub"],
        coverage=cov_payload,
        provenance={"staged_at": datetime.now(timezone.utc).isoformat()},
        cms_validated=False,
        overwrite=False,
    )
    store.log_audit(
        user["sub"],
        "stage_release",
        "release",
        snap.release_id,
        {"ptp_count": snap.ptp_rule_count, "mue_count": snap.mue_rule_count},
    )
    return {
        "staged": True,
        "release_id": snap.release_id,
        "ptp_rule_count": snap.ptp_rule_count,
        "mue_rule_count": snap.mue_rule_count,
        "coverage": cov_payload,
        "staged_by": user["sub"],
    }


@app.post("/api/releases/import-cms")
async def import_cms_release(
    release_id: str = Form(...),
    setting: str = Form("practitioner"),
    effective_start: str = Form(...),
    effective_end: str = Form(...),
    source_url: str = Form(""),
    mue_file: UploadFile = File(...),
    ptp_file: UploadFile | None = File(default=None),
    ptp_is_delta: bool = Form(False),
    user: dict[str, Any] = Depends(get_current_user),
):
    require_role(user, {"editor", "admin"})
    _require_new_release(release_id)
    try:
        mue_bytes = await _read_upload_limited(mue_file)
        mue_rules, mue_prov = parse_cms_mue_csv(
            mue_bytes,
            filename=mue_file.filename or "mue.csv",
            setting=setting,
            release_id=release_id,
            start=effective_start,
            end=effective_end,
            source_url=source_url or None,
        )
        ptp_rules: list[dict[str, Any]] = []
        ptp_prov: dict[str, Any] | None = None
        if ptp_file is not None:
            ptp_bytes = await _read_upload_limited(ptp_file)
            ptp_rules, ptp_prov = parse_cms_ptp_txt(
                ptp_bytes,
                filename=ptp_file.filename or "ptp.txt",
                setting=setting,
                release_id=release_id,
                default_effective=effective_start,
                default_deletion=None if not ptp_is_delta else effective_end,
                source_url=source_url or None,
                is_delta=ptp_is_delta,
            )

        cov_windows = [(setting, effective_start, effective_end)]
        code_range = None
        if ptp_file is not None:
            cols = [r["column1"] for r in ptp_rules]
            # A delta file is not a table, so it completes no code range.
            code_range = ("", "") if ptp_is_delta or not cols else (min(cols), max(cols))
        snap = build_snapshot(
            release_id,
            ptp_rules,
            mue_rules,
            ptp_coverage=cov_windows if ptp_file is not None else [],
            mue_coverage=cov_windows,
            ptp_code_range=code_range,
            source="CMS_IMPORTED_STAGED",
            cms_validated=False,
            metadata={"mue_provenance": mue_prov, "ptp_provenance": ptp_prov},
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    _registry.register(snap, make_active=False)
    cov_payload = {
        "ptp_coverage": _serialize_coverage(snap.ptp_coverage),
        "mue_coverage": _serialize_coverage(snap.mue_coverage),
    }
    cov_payload["ptp_code_range"] = snap.ptp_code_range
    provenance = {"mue": mue_prov, "ptp": ptp_prov}
    store.save_release(
        snap.release_id,
        ptp_rules,
        mue_rules,
        source="CMS_IMPORTED_STAGED",
        status="staged",
        staged_by=user["sub"],
        coverage=cov_payload,
        provenance=provenance,
        cms_validated=False,
        overwrite=False,
    )
    store.log_audit(
        user["sub"],
        "import_cms_release",
        "release",
        snap.release_id,
        {"mue_sha256": mue_prov["sha256"], "mue_count": len(mue_rules), "ptp_count": len(ptp_rules)},
    )
    return {
        "staged": True,
        "release_id": snap.release_id,
        "ptp_rule_count": len(ptp_rules),
        "mue_rule_count": len(mue_rules),
        "provenance": provenance,
        "notice": "Staged only. Independent validation and two-person approval required before activation.",
    }


@app.get("/api/releases/{release_id}/diff", dependencies=READ)
def release_diff(release_id: str, base: str | None = None):
    base_snap = _resolve_snapshot_or_404(base) if base else _active_snapshot()
    target_snap = _resolve_snapshot_or_404(release_id)
    diff = diff_snapshots(base_snap, target_snap)
    diff["summary"] = summarize_diff(diff)
    return diff


@app.post("/api/releases/{release_id}/simulate", dependencies=READ)
def release_simulate(release_id: str, payload: SimulateRequest):
    base_snap = (
        _resolve_snapshot_or_404(payload.baseline_release_id)
        if payload.baseline_release_id
        else _active_snapshot()
    )
    target_snap = _resolve_snapshot_or_404(release_id)
    lines = [x.model_dump(mode="json") for x in payload.lines]
    impact = simulate_impact(base_snap, target_snap, lines, batch_complete=payload.batch_complete)
    impact["summary"] = summarize_impact(impact)
    return impact


@app.post("/api/releases/{release_id}/approve")
def approve_release(release_id: str, user: dict[str, Any] = Depends(get_current_user)):
    require_role(user, {"approver", "admin"})
    rel = store.get_release_full(release_id)
    if rel is None:
        raise HTTPException(404, f"Release '{release_id}' not found")
    if rel["staged_by"] and rel["staged_by"] == user["sub"]:
        raise HTTPException(403, "Two-person rule: stager cannot approve their own release")
    if rel["status"] != "staged":
        raise HTTPException(409, "Only a staged release can be approved")
    store.update_release_status(release_id, "approved", approved_by=user["sub"])
    store.log_audit(user["sub"], "approve_release", "release", release_id, {"previous_status": rel["status"]})
    return {"release_id": release_id, "status": "approved", "approved_by": user["sub"]}


@app.post("/api/releases/{release_id}/activate")
def activate_release(release_id: str, user: dict[str, Any] = Depends(get_current_user)):
    require_role(user, {"approver", "admin"})
    rel = store.get_release_full(release_id)
    if rel is None:
        raise HTTPException(404, f"Release '{release_id}' not found")
    if rel["status"] not in {"approved", "active", "superseded"}:
        raise HTTPException(409, f"Release '{release_id}' must be approved before activation (status={rel['status']})")
    prev = _active_snapshot()
    _resolve_snapshot_or_404(release_id)
    store.set_active(release_id)
    _registry.activate(release_id)
    store.log_audit(
        user["sub"],
        "activate_release",
        "release",
        release_id,
        {"previous_active": prev.release_id},
    )
    return {"active_release": release_id, "previous_release": prev.release_id}


@app.post("/api/releases/{release_id}/rollback")
def rollback_release(release_id: str, user: dict[str, Any] = Depends(get_current_user)):
    require_role(user, {"approver", "admin"})
    rel = store.get_release_full(release_id)
    if rel is None:
        raise HTTPException(404, f"Release '{release_id}' not found")
    if rel["status"] not in {"active", "superseded"}:
        raise HTTPException(409, "Rollback is only allowed to a previously activated release")
    prev = _active_snapshot()
    _resolve_snapshot_or_404(release_id)
    store.set_active(release_id)
    _registry.activate(release_id)
    store.log_audit(
        user["sub"],
        "rollback_release",
        "release",
        release_id,
        {"rolled_back_from": prev.release_id},
    )
    return {"active_release": release_id, "rolled_back_from": prev.release_id}


# ---------- Evaluation ----------

@app.post("/api/evaluate", dependencies=WRITE)
def run_evaluation(payload: EvaluateRequest):
    try:
        req = [x.model_dump(mode="json") for x in payload.lines]
        return _eval_payload(
            req,
            batch_complete=payload.batch_complete,
            release_id=payload.release_id,
            auto_select_release=payload.auto_select_release,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/evaluate/csv", dependencies=WRITE)
async def run_evaluation_csv(
    file: UploadFile = File(...),
    batch_complete: bool | None = Form(default=None),
    auto_select_release: bool = Form(default=False),
):
    raw = await _read_upload_limited(file)
    try:
        lines = parse_claims_csv(raw)
        return _eval_payload(lines, batch_complete=batch_complete, auto_select_release=auto_select_release)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/evaluate/desynpuf", dependencies=WRITE)
async def transform_and_evaluate_desynpuf(
    file: UploadFile = File(...),
    run_eval: bool = Form(default=False),
):
    raw = await _read_upload_limited(file)
    try:
        transformed = transform_desynpuf_carrier_csv(raw)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not run_eval or not transformed["lines"]:
        return transformed
    eval_res = _eval_payload(transformed["lines"], batch_complete=None, auto_select_release=True)
    return {**transformed, "evaluation": eval_res}


# ---------- History & Audit ----------

@app.get("/api/history", dependencies=READ)
def get_history(limit: int = Query(default=50, ge=1, le=500)):
    return store.history(limit=limit)


@app.get("/api/history/{eval_id}", dependencies=READ)
def get_history_detail(eval_id: int):
    item = store.get_evaluation(eval_id)
    if item is None:
        raise HTTPException(404, f"Evaluation {eval_id} not found")
    return item


@app.get("/api/audit", dependencies=READ)
def get_audit(limit: int = Query(default=100, ge=1, le=500)):
    return {"logs": store.get_audit_logs(limit=limit)}


# ---------- Drafts & Conflict Checks ----------

@app.get("/api/drafts", dependencies=READ)
def get_drafts():
    return store.drafts()


@app.post("/api/drafts", dependencies=WRITE)
def create_draft(draft: RuleDraft, user: dict[str, Any] | None = Depends(_optional_user)):
    data = draft.model_dump(mode="json")
    actor = user["sub"] if user else "anonymous-demo"
    conflicts = detect_draft_conflicts(_active_snapshot(), data)
    draft_id = store.save_draft(data, created_by=actor, conflicts=conflicts)
    store.log_audit(actor, "create_draft", "draft", str(draft_id), {"rule_id": data["rule_id"], "conflicts": len(conflicts)})
    return {
        "saved": True,
        "id": draft_id,
        "draft": data,
        "created_by": actor,
        "conflicts": conflicts,
        "message": "Draft saved only. It is not executable and requires human review.",
    }


@app.post("/api/drafts/{draft_id}/review")
def review_draft_endpoint(
    draft_id: int,
    payload: DraftReviewRequest,
    user: dict[str, Any] = Depends(get_current_user),
):
    require_role(user, {"approver", "admin"})
    existing = store.get_draft(draft_id)
    if existing is None:
        raise HTTPException(404, f"Draft {draft_id} not found")
    if existing["created_by"] and existing["created_by"] == user["sub"]:
        raise HTTPException(403, "Two-person rule: draft author cannot review their own draft")
    store.review_draft(draft_id, payload.decision, user["sub"], payload.note)
    store.log_audit(
        user["sub"],
        f"draft_{payload.decision}",
        "draft",
        str(draft_id),
        {"note": payload.note},
    )
    return {"id": draft_id, "status": payload.decision, "reviewed_by": user["sub"], "note": payload.note}


# ---------- V3.0 Optional Assistant, Monitoring & Reports ----------

@app.post("/api/assistant/draft", dependencies=WRITE)
def assistant_draft(payload: AssistantDraftRequest):
    try:
        res = draft_rule_from_text(payload.prompt, rule_id=payload.rule_id)
        res["conflicts"] = detect_draft_conflicts(_active_snapshot(), res["draft"])
        return res
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/monitoring", dependencies=READ)
def monitoring():
    return analyze_operational_metrics(store.history(limit=100))


@app.get("/api/evaluation/gold-latest")
def gold_latest():
    p = BASE / "reports" / "gold_evaluation_latest.json"
    if not p.exists():
        return {"available": False, "message": "Run scripts/evaluate_gold.py to generate metrics."}
    return {"available": True, **json.loads(p.read_text())}


@app.get("/api/benchmarks/latest")
def benchmarks_latest():
    p = BASE / "reports" / "benchmark_latest.json"
    if not p.exists():
        return {"available": False, "message": "Run scripts/benchmark.py to generate measurements."}
    return {"available": True, **json.loads(p.read_text())}


@app.post("/api/admin/backup")
def admin_backup(user: dict[str, Any] = Depends(get_current_user)):
    require_role(user, {"admin"})
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = BASE / "data" / "backups" / f"claimguard_backup_{stamp}.db"
    path = store.backup_db(dest)
    store.log_audit(user["sub"], "backup_db", "database", dest.name)
    return {"backup_created": True, "path": path}


# ---------- Downloads ----------

@app.get("/api/demo-dataset")
def demo_dataset():
    return FileResponse(BASE / "data" / "demo_claim_lines.csv", filename="demo_claim_lines.csv")


@app.get("/api/rules/ptp-file")
def download_ptp_rules():
    return FileResponse(
        BASE / "data" / "demo_ptp_rules.json",
        media_type="application/json",
        filename="demo_ptp_rules.json",
    )


@app.get("/api/rules/mue-file")
def download_mue_rules():
    return FileResponse(
        BASE / "data" / "demo_mue_rules.json",
        media_type="application/json",
        filename="demo_mue_rules.json",
    )


@app.get("/api/download-rules")
def download_rules():
    return {
        "ptp_file": "/api/rules/ptp-file",
        "mue_file": "/api/rules/mue-file",
        "source": "SYNTHETIC_DEMO",
        "warning": "Fictional educational fixtures. Not CMS rules.",
    }
