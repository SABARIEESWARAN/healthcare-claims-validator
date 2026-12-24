"""Quarterly release registry, rule diffing, conflict checks, and impact simulation."""

from __future__ import annotations

from datetime import date
from threading import Lock
from typing import Any, Sequence

from .engine import Snapshot, _date, _date_covered, evaluate_with_summary


class QuarterlyRegistry:
    """Thread-safe registry mapping multiple quarterly releases by coverage window."""

    def __init__(self, initial: Snapshot | None = None) -> None:
        self._lock = Lock()
        self._snapshots: dict[str, Snapshot] = {}
        self._active_id: str | None = None
        if initial is not None:
            self._snapshots[initial.release_id] = initial
            self._active_id = initial.release_id

    def register(self, snapshot: Snapshot, *, make_active: bool = False) -> None:
        with self._lock:
            self._snapshots[snapshot.release_id] = snapshot
            if make_active or self._active_id is None:
                self._active_id = snapshot.release_id

    def activate(self, release_id: str) -> Snapshot:
        with self._lock:
            snap = self._snapshots.get(release_id)
            if snap is None:
                raise KeyError(f"Release not loaded in registry: {release_id}")
            self._active_id = release_id
            return snap

    def active(self) -> Snapshot:
        with self._lock:
            if self._active_id is None or self._active_id not in self._snapshots:
                raise RuntimeError("No active release snapshot is loaded")
            return self._snapshots[self._active_id]

    def get(self, release_id: str) -> Snapshot | None:
        with self._lock:
            return self._snapshots.get(release_id)

    def resolve_for_date(self, setting: str, dos: date | str,
                         eligible: set[str] | None = None) -> Snapshot:
        target = _date(dos)
        with self._lock:
            active_id = self._active_id
            active_snap = self._snapshots.get(active_id) if active_id else None
            if active_snap and (
                _date_covered(active_snap.ptp_coverage, setting, target)
                or _date_covered(active_snap.mue_coverage, setting, target)
            ):
                return active_snap
            for snap in reversed(list(self._snapshots.values())):
                if eligible is not None and snap.release_id not in eligible:
                    continue
                if _date_covered(snap.ptp_coverage, setting, target) or _date_covered(
                    snap.mue_coverage, setting, target
                ):
                    return snap
            if active_snap is None:
                raise RuntimeError("No active release snapshot is loaded")
            return active_snap

    def list_ids(self) -> list[str]:
        with self._lock:
            return list(self._snapshots.keys())


def _ptp_signature(rule: dict[str, Any]) -> tuple[Any, ...]:
    return (
        rule["ccmi"],
        rule["effective"].isoformat(),
        rule["deletion"].isoformat() if rule.get("deletion") else None,
        bool(rule.get("is_em_column2", False)),
        tuple(sorted(rule["allowed_modifiers"])) if rule.get("allowed_modifiers") is not None else None,
    )


def _mue_signature(rule: dict[str, Any]) -> tuple[Any, ...]:
    return (rule["value"], rule["mai"], rule["start"].isoformat(), rule["end"].isoformat())


def diff_snapshots(old_snap: Snapshot, new_snap: Snapshot, sample_limit: int = 50) -> dict[str, Any]:
    old_ptp = {
        (k[0], k[1], k[2], r["effective"].isoformat()): r
        for k, rows in old_snap.ptp.items()
        for r in rows
    }
    new_ptp = {
        (k[0], k[1], k[2], r["effective"].isoformat()): r
        for k, rows in new_snap.ptp.items()
        for r in rows
    }
    ptp_added = [
        {"setting": k[0], "column1": k[1], "column2": k[2], "ccmi": new_ptp[k]["ccmi"], "effective": k[3]}
        for k in sorted(set(new_ptp) - set(old_ptp))
    ]
    ptp_removed = [
        {"setting": k[0], "column1": k[1], "column2": k[2], "ccmi": old_ptp[k]["ccmi"], "effective": k[3]}
        for k in sorted(set(old_ptp) - set(new_ptp))
    ]
    ptp_modified = [
        {
            "setting": k[0],
            "column1": k[1],
            "column2": k[2],
            "effective": k[3],
            "old_ccmi": old_ptp[k]["ccmi"],
            "new_ccmi": new_ptp[k]["ccmi"],
            "old_deletion": old_ptp[k]["deletion"].isoformat() if old_ptp[k]["deletion"] else None,
            "new_deletion": new_ptp[k]["deletion"].isoformat() if new_ptp[k]["deletion"] else None,
        }
        for k in sorted(set(old_ptp) & set(new_ptp))
        if _ptp_signature(old_ptp[k]) != _ptp_signature(new_ptp[k])
    ]

    old_mue = {
        (k[0], k[1], r["start"].isoformat()): r
        for k, rows in old_snap.mue.items()
        for r in rows
    }
    new_mue = {
        (k[0], k[1], r["start"].isoformat()): r
        for k, rows in new_snap.mue.items()
        for r in rows
    }
    mue_added = [
        {"setting": k[0], "code": k[1], "value": new_mue[k]["value"], "mai": new_mue[k]["mai"], "start": k[2]}
        for k in sorted(set(new_mue) - set(old_mue))
    ]
    mue_removed = [
        {"setting": k[0], "code": k[1], "value": old_mue[k]["value"], "mai": old_mue[k]["mai"], "start": k[2]}
        for k in sorted(set(old_mue) - set(new_mue))
    ]
    mue_modified = [
        {
            "setting": k[0],
            "code": k[1],
            "start": k[2],
            "old_value": old_mue[k]["value"],
            "new_value": new_mue[k]["value"],
            "old_mai": old_mue[k]["mai"],
            "new_mai": new_mue[k]["mai"],
        }
        for k in sorted(set(old_mue) & set(new_mue))
        if _mue_signature(old_mue[k]) != _mue_signature(new_mue[k])
    ]

    return {
        "from_release": old_snap.release_id,
        "to_release": new_snap.release_id,
        "ptp": {
            "added_count": len(ptp_added),
            "removed_count": len(ptp_removed),
            "modified_count": len(ptp_modified),
            "added": ptp_added[:sample_limit],
            "removed": ptp_removed[:sample_limit],
            "modified": ptp_modified[:sample_limit],
        },
        "mue": {
            "added_count": len(mue_added),
            "removed_count": len(mue_removed),
            "modified_count": len(mue_modified),
            "added": mue_added[:sample_limit],
            "removed": mue_removed[:sample_limit],
            "modified": mue_modified[:sample_limit],
        },
    }


def simulate_impact(
    baseline: Snapshot,
    candidate: Snapshot,
    lines: Sequence[dict[str, Any]],
    *,
    batch_complete: bool | None = None,
) -> dict[str, Any]:
    before = evaluate_with_summary(baseline, lines, batch_complete=batch_complete)
    after = evaluate_with_summary(candidate, lines, batch_complete=batch_complete)

    def key_map(results: list[dict[str, Any]]) -> dict[tuple[str, int, str], dict[str, Any]]:
        return {(r["claim_id"], r["line_no"], r["edit"]): r for r in results}

    bm = key_map(before["results"])
    am = key_map(after["results"])

    newly_flagged = []
    cleared = []
    changed = []
    for k in sorted(set(bm) | set(am)):
        b_item = bm.get(k)
        a_item = am.get(k)
        b_status = b_item["status"] if b_item else "clean"
        a_status = a_item["status"] if a_item else "clean"
        if b_status == a_status:
            continue
        entry = {
            "claim_id": k[0],
            "line_no": k[1],
            "edit": k[2],
            "before_status": b_status,
            "after_status": a_status,
            "after_rule_id": a_item["rule_id"] if a_item else "",
        }
        changed.append(entry)
        if a_status == "flag" and b_status != "flag":
            newly_flagged.append(entry)
        elif b_status == "flag" and a_status != "flag":
            cleared.append(entry)

    return {
        "baseline_release": baseline.release_id,
        "candidate_release": candidate.release_id,
        "line_count": len(lines),
        "before_counts": before["counts"],
        "after_counts": after["counts"],
        "delta": {
            "flags": after["counts"]["flag"] - before["counts"]["flag"],
            "review_required": after["counts"]["review_required"] - before["counts"]["review_required"],
            "bypassed_candidate": (
                after["counts"]["bypassed_candidate"] - before["counts"]["bypassed_candidate"]
            ),
            "not_evaluated": after["counts"]["not_evaluated"] - before["counts"]["not_evaluated"],
        },
        "newly_flagged": newly_flagged[:50],
        "cleared": cleared[:50],
        "changed": changed[:100],
    }


def detect_draft_conflicts(snapshot: Snapshot, draft: dict[str, Any]) -> list[str]:
    """Check a draft rule against the active snapshot for duplicates and interval overlaps."""
    warnings: list[str] = []
    rule_id = (draft.get("rule_id") or "").strip().upper()
    setting = draft.get("setting")
    rule_type = draft.get("rule_type")

    if rule_type == "PTP":
        for rows in snapshot.ptp.values():
            for r in rows:
                if r["rule_id"] == rule_id:
                    warnings.append(f"Duplicate rule_id already active: {rule_id}")
        col1 = (draft.get("code") or "").strip().upper()
        col2 = (draft.get("column2") or "").strip().upper()
        eff = _date(draft["effective"]) if draft.get("effective") else None
        dele = _date(draft["deletion"]) if draft.get("deletion") else None
        if eff and draft.get("ccmi") != "9":
            for r in snapshot.ptp.get((setting, col1, col2), ()):
                if r["ccmi"] == "9":
                    continue
                r_end = r["deletion"] or date.max
                d_end = dele or date.max
                if eff <= r_end and r["effective"] <= d_end:
                    warnings.append(
                        f"Overlaps active PTP rule {r['rule_id']} ({col1}->{col2}, "
                        f"{r['effective']} to {r['deletion'] or 'open'}, CCMI {r['ccmi']})"
                    )
        # Flag opposite direction purely as informational notice
        if snapshot.ptp.get((setting, col2, col1)):
            warnings.append(
                f"Informational: reverse directional PTP pair {col2}->{col1} exists in {setting}."
            )
    else:
        for rows in snapshot.mue.values():
            for r in rows:
                if r["rule_id"] == rule_id:
                    warnings.append(f"Duplicate rule_id already active: {rule_id}")
        code = (draft.get("code") or "").strip().upper()
        start = _date(draft["start"]) if draft.get("start") else None
        end = _date(draft["end"]) if draft.get("end") else None
        if start and end:
            for r in snapshot.mue.get((setting, code), ()):
                if start <= r["end"] and r["start"] <= end:
                    warnings.append(
                        f"Overlaps active MUE rule {r['rule_id']} ({code}, "
                        f"max {r['value']}, MAI {r['mai']}, {r['start']} to {r['end']})"
                    )
    return warnings
