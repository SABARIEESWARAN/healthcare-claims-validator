import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .engine import count_results

DB = Path(os.environ.get("CLAIMGUARD_DB") or Path(__file__).resolve().parent.parent / "data" / "claimguard.db")


def conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


def _ensure_column(c: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    cols = {row["name"] for row in c.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db() -> None:
    DB.parent.mkdir(parents=True, exist_ok=True)
    with conn() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS releases(
              release_id TEXT PRIMARY KEY,
              activated_at TEXT NOT NULL,
              source TEXT NOT NULL,
              ptp_json TEXT NOT NULL,
              mue_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS evaluations(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              created_at TEXT NOT NULL,
              request_json TEXT NOT NULL,
              result_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS rule_drafts(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              created_at TEXT NOT NULL,
              draft_json TEXT NOT NULL,
              status TEXT NOT NULL DEFAULT 'draft'
            );
            CREATE TABLE IF NOT EXISTS users(
              username TEXT PRIMARY KEY,
              password_hash TEXT NOT NULL,
              role TEXT NOT NULL,
              created_at TEXT NOT NULL,
              is_demo INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS audit_logs(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              created_at TEXT NOT NULL,
              actor TEXT NOT NULL,
              action TEXT NOT NULL,
              target_type TEXT NOT NULL,
              target_id TEXT NOT NULL,
              details_json TEXT NOT NULL DEFAULT '{}'
            );
            """
        )
        # Backwards-compatible column migrations for existing databases
        _ensure_column(c, "releases", "status", "TEXT NOT NULL DEFAULT 'active'")
        _ensure_column(c, "releases", "staged_by", "TEXT")
        _ensure_column(c, "releases", "approved_by", "TEXT")
        _ensure_column(c, "releases", "approved_at", "TEXT")
        _ensure_column(c, "releases", "coverage_json", "TEXT NOT NULL DEFAULT '{}'")
        _ensure_column(c, "releases", "provenance_json", "TEXT NOT NULL DEFAULT '{}'")
        _ensure_column(c, "releases", "cms_validated", "INTEGER NOT NULL DEFAULT 0")

        _ensure_column(c, "rule_drafts", "created_by", "TEXT")
        _ensure_column(c, "rule_drafts", "reviewed_by", "TEXT")
        _ensure_column(c, "rule_drafts", "review_note", "TEXT")
        _ensure_column(c, "rule_drafts", "updated_at", "TEXT")
        _ensure_column(c, "rule_drafts", "conflicts_json", "TEXT NOT NULL DEFAULT '[]'")


def log_audit(
    actor: str,
    action: str,
    target_type: str,
    target_id: str,
    details: dict[str, Any] | None = None,
) -> int:
    with conn() as c:
        cur = c.execute(
            "INSERT INTO audit_logs(created_at, actor, action, target_type, target_id, details_json) "
            "VALUES(?,?,?,?,?,?)",
            (
                datetime.now(timezone.utc).isoformat(),
                actor,
                action,
                target_type,
                target_id,
                json.dumps(details or {}, default=str),
            ),
        )
        return int(cur.lastrowid)


def get_audit_logs(limit: int = 100) -> list[dict[str, Any]]:
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [
            {
                "id": r["id"],
                "created_at": r["created_at"],
                "actor": r["actor"],
                "action": r["action"],
                "target_type": r["target_type"],
                "target_id": r["target_id"],
                "details": json.loads(r["details_json"]),
            }
            for r in rows
        ]


def upsert_user(username: str, password_hash: str, role: str, *, is_demo: bool = False) -> None:
    with conn() as c:
        c.execute(
            "INSERT OR IGNORE INTO users(username, password_hash, role, created_at, is_demo) VALUES(?,?,?,?,?)",
            (username, password_hash, role, datetime.now(timezone.utc).isoformat(), int(is_demo)),
        )


def get_user(username: str) -> dict[str, Any] | None:
    with conn() as c:
        row = c.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        return dict(row) if row else None


def list_users() -> list[dict[str, Any]]:
    with conn() as c:
        return [
            dict(r)
            for r in c.execute("SELECT username, role, created_at, is_demo FROM users ORDER BY username")
        ]


def save_release(
    release_id: str,
    ptp: list[dict[str, Any]],
    mue: list[dict[str, Any]],
    *,
    source: str = "SYNTHETIC_DEMO",
    status: str = "active",
    staged_by: str | None = None,
    approved_by: str | None = None,
    coverage: dict[str, Any] | None = None,
    provenance: dict[str, Any] | None = None,
    cms_validated: bool = False,
    overwrite: bool = False,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    sql = (
        """
        INSERT OR REPLACE INTO releases(
          release_id, activated_at, source, ptp_json, mue_json,
          status, staged_by, approved_by, approved_at, coverage_json, provenance_json, cms_validated
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
        """
        if overwrite
        else """
        INSERT OR IGNORE INTO releases(
          release_id, activated_at, source, ptp_json, mue_json,
          status, staged_by, approved_by, approved_at, coverage_json, provenance_json, cms_validated
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
        """
    )
    with conn() as c:
        c.execute(
            sql,
            (
                release_id,
                now,
                source,
                json.dumps(ptp, default=str),
                json.dumps(mue, default=str),
                status,
                staged_by,
                approved_by,
                now if approved_by else None,
                json.dumps(coverage or {}, default=str),
                json.dumps(provenance or {}, default=str),
                int(cms_validated),
            ),
        )


def update_release_status(
    release_id: str,
    status: str,
    *,
    approved_by: str | None = None,
    mark_activated: bool = False,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with conn() as c:
        if approved_by:
            c.execute(
                "UPDATE releases SET status = ?, approved_by = ?, approved_at = ? WHERE release_id = ?",
                (status, approved_by, now, release_id),
            )
        elif mark_activated:
            c.execute(
                "UPDATE releases SET status = ?, activated_at = ? WHERE release_id = ?",
                (status, now, release_id),
            )
        else:
            c.execute("UPDATE releases SET status = ? WHERE release_id = ?", (status, release_id))


def get_release_full(release_id: str) -> dict[str, Any] | None:
    with conn() as c:
        r = c.execute("SELECT * FROM releases WHERE release_id = ?", (release_id,)).fetchone()
        if r is None:
            return None
        return {
            "release_id": r["release_id"],
            "activated_at": r["activated_at"],
            "source": r["source"],
            "status": r["status"],
            "staged_by": r["staged_by"],
            "approved_by": r["approved_by"],
            "approved_at": r["approved_at"],
            "cms_validated": bool(r["cms_validated"]),
            "ptp_rules": json.loads(r["ptp_json"]),
            "mue_rules": json.loads(r["mue_json"]),
            "coverage": json.loads(r["coverage_json"] or "{}"),
            "provenance": json.loads(r["provenance_json"] or "{}"),
        }


def get_releases() -> list[dict[str, Any]]:
    with conn() as c:
        rows = c.execute(
            "SELECT release_id, activated_at, source, status, staged_by, approved_by, "
            "approved_at, coverage_json, provenance_json, cms_validated "
            "FROM releases ORDER BY activated_at DESC"
        )
        return [
            {
                "release_id": x["release_id"],
                "activated_at": x["activated_at"],
                "source": x["source"],
                "status": x["status"],
                "staged_by": x["staged_by"],
                "approved_by": x["approved_by"],
                "approved_at": x["approved_at"],
                "cms_validated": bool(x["cms_validated"]),
                "coverage": json.loads(x["coverage_json"] or "{}"),
                "provenance": json.loads(x["provenance_json"] or "{}"),
            }
            for x in rows
        ]


def save_evaluation(req: list[dict[str, Any]], res: list[dict[str, Any]]) -> int:
    with conn() as c:
        cur = c.execute(
            "INSERT INTO evaluations(created_at, request_json, result_json) VALUES(?,?,?)",
            (
                datetime.now(timezone.utc).isoformat(),
                json.dumps(req, default=str),
                json.dumps(res, default=str),
            ),
        )
        return int(cur.lastrowid)


def history(limit: int = 50) -> list[dict[str, Any]]:
    with conn() as c:
        rows = c.execute(
            "SELECT id, created_at, request_json, result_json FROM evaluations "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        items: list[dict[str, Any]] = []
        for r in rows:
            results = json.loads(r["result_json"])
            req = json.loads(r["request_json"])
            counts = count_results(results)
            first = results[0] if results else {}
            items.append(
                {
                    "id": r["id"],
                    "created_at": r["created_at"],
                    "line_count": len(req),
                    "result_count": counts["total_results"],
                    "flag_count": counts["flag"],
                    "review_required_count": counts["review_required"],
                    "bypassed_candidate_count": counts["bypassed_candidate"],
                    "not_evaluated_count": counts["not_evaluated"],
                    "release_id": first.get("release_id"),
                    "source": first.get("source"),
                }
            )
        return items


def get_evaluation(eval_id: int) -> dict[str, Any] | None:
    with conn() as c:
        row = c.execute(
            "SELECT id, created_at, request_json, result_json FROM evaluations WHERE id = ?",
            (eval_id,),
        ).fetchone()
        if row is None:
            return None
        req = json.loads(row["request_json"])
        results = json.loads(row["result_json"])
        return {
            "id": row["id"],
            "created_at": row["created_at"],
            "line_count": len(req),
            "counts": count_results(results),
            "request": req,
            "results": results,
        }


def save_draft(
    draft: dict[str, Any],
    *,
    created_by: str | None = None,
    conflicts: list[str] | None = None,
) -> int:
    now = datetime.now(timezone.utc).isoformat()
    with conn() as c:
        cur = c.execute(
            "INSERT INTO rule_drafts(created_at, draft_json, status, created_by, updated_at, conflicts_json) "
            "VALUES(?,?,?,?,?,?)",
            (
                now,
                json.dumps(draft, default=str),
                "draft",
                created_by,
                now,
                json.dumps(conflicts or []),
            ),
        )
        return int(cur.lastrowid)


def get_draft(draft_id: int) -> dict[str, Any] | None:
    with conn() as c:
        r = c.execute("SELECT * FROM rule_drafts WHERE id = ?", (draft_id,)).fetchone()
        if r is None:
            return None
        return {
            "id": r["id"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
            "draft": json.loads(r["draft_json"]),
            "status": r["status"],
            "created_by": r["created_by"],
            "reviewed_by": r["reviewed_by"],
            "review_note": r["review_note"],
            "conflicts": json.loads(r["conflicts_json"] or "[]"),
        }


def review_draft(draft_id: int, status: str, reviewed_by: str, note: str = "") -> None:
    now = datetime.now(timezone.utc).isoformat()
    with conn() as c:
        c.execute(
            "UPDATE rule_drafts SET status = ?, reviewed_by = ?, review_note = ?, updated_at = ? WHERE id = ?",
            (status, reviewed_by, note, now, draft_id),
        )


def drafts() -> list[dict[str, Any]]:
    with conn() as c:
        return [
            {
                "id": r["id"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
                "draft": json.loads(r["draft_json"]),
                "status": r["status"],
                "created_by": r["created_by"],
                "reviewed_by": r["reviewed_by"],
                "review_note": r["review_note"],
                "conflicts": json.loads(r["conflicts_json"] or "[]"),
            }
            for r in c.execute("SELECT * FROM rule_drafts ORDER BY id DESC")
        ]


def backup_db(destination: Path) -> str:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with conn() as src, sqlite3.connect(destination) as dst:
        src.backup(dst)
    return str(destination)


def release_statuses() -> dict[str, str]:
    with conn() as c:
        return {r["release_id"]: r["status"] for r in c.execute("SELECT release_id, status FROM releases")}


def set_active(release_id: str) -> None:
    """Switch the live release in one transaction."""
    with conn() as c:
        c.execute("UPDATE releases SET status='superseded' WHERE status='active' AND release_id<>?", (release_id,))
        c.execute("UPDATE releases SET status='active', activated_at=? WHERE release_id=?",
                  (datetime.now(timezone.utc).isoformat(), release_id))


def set_user(username: str, password_hash: str, role: str) -> None:
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO users(username, password_hash, role, created_at, is_demo) VALUES(?,?,?,?,0)",
                  (username, password_hash, role, datetime.now(timezone.utc).isoformat()))
