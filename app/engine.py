from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from threading import Lock
from types import MappingProxyType
from typing import Any, Mapping, Sequence

SETTINGS = frozenset({"practitioner", "outpatient", "dme"})

# Official CMS Medicare NCCI PTP-associated modifiers per CMS NCCI FAQ Library
# (https://www.cms.gov/medicare/coding-billing/national-correct-coding-initiative-ncci-edits/medicare-ncci-faq-library,
#  verified April 13, 2026). Modifier presence alone never establishes clinical
# appropriateness; medical-record documentation is always required.
CMS_ANATOMIC_MODIFIERS = frozenset({
    "E1", "E2", "E3", "E4",
    "FA", "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9",
    "TA", "T1", "T2", "T3", "T4", "T5", "T6", "T7", "T8", "T9",
    "LT", "RT", "LC", "LD", "RC", "LM", "RI",
})
CMS_DISTINCT_SERVICE_MODIFIERS = frozenset({"59", "XE", "XP", "XS", "XU"})
CMS_EM_MODIFIERS = frozenset({"24", "25", "27", "57"})
CMS_GLOBAL_OR_REPEAT_MODIFIERS = frozenset({"58", "78", "79", "91"})
CMS_GENERAL_MODIFIERS = (
    CMS_ANATOMIC_MODIFIERS | CMS_DISTINCT_SERVICE_MODIFIERS | CMS_GLOBAL_OR_REPEAT_MODIFIERS
)
CMS_ALL_PTP_MODIFIERS = CMS_GENERAL_MODIFIERS | CMS_EM_MODIFIERS

# Backward-compatible aliases
DEMO_DISTINCT_SERVICE_MODIFIERS = CMS_DISTINCT_SERVICE_MODIFIERS
DEMO_EM_MODIFIERS = CMS_EM_MODIFIERS
DEMO_GLOBAL_OR_REPEAT_MODIFIERS = CMS_GLOBAL_OR_REPEAT_MODIFIERS
DEMO_GENERAL_MODIFIERS = CMS_GENERAL_MODIFIERS
DEMO_MODIFIERS = CMS_ALL_PTP_MODIFIERS


@dataclass(frozen=True)
class Snapshot:
    release_id: str
    ptp: Mapping[tuple[str, str, str], tuple[dict[str, Any], ...]]
    mue: Mapping[tuple[str, str], tuple[dict[str, Any], ...]]
    ptp_coverage: tuple[tuple[str, date, date | None], ...]
    mue_coverage: tuple[tuple[str, date, date | None], ...]
    source: str = "SYNTHETIC_DEMO"
    cms_validated: bool = False
    coverage_is_inferred: bool = True
    ptp_code_range: tuple[str, str] | None = None  # column-one codes of a partial table
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    @property
    def ptp_rule_count(self) -> int:
        return sum(len(v) for v in self.ptp.values())

    @property
    def mue_rule_count(self) -> int:
        return sum(len(v) for v in self.mue.values())


class SnapshotHolder:
    """Thread-safe container enabling atomic swap of immutable rule snapshots."""

    def __init__(self, initial: Snapshot | None = None) -> None:
        self._lock = Lock()
        self._snapshot = initial

    def get(self) -> Snapshot:
        snap = self._snapshot
        if snap is None:
            raise RuntimeError("No active rule snapshot is loaded")
        return snap

    def swap(self, new_snapshot: Snapshot) -> Snapshot | None:
        if not isinstance(new_snapshot, Snapshot):
            raise TypeError("new_snapshot must be a Snapshot instance")
        with self._lock:
            previous = self._snapshot
            self._snapshot = new_snapshot
            return previous


def _date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value.strip())
    raise ValueError(f"Invalid date value: {value!r}")


def _norm_code(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip().upper()


def _norm_modifiers(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        items = [part.strip().upper() for part in raw.split(",") if part.strip()]
        return tuple(items)
    if isinstance(raw, (list, tuple, set)):
        return tuple(str(m).strip().upper() for m in raw if str(m).strip())
    raise ValueError(f"Invalid modifiers field: {raw!r}")


def _validate_coverage(
    entries: Sequence[Any], label: str
) -> tuple[tuple[str, date, date | None], ...]:
    normalized: list[tuple[str, date, date | None]] = []
    for entry in entries:
        if isinstance(entry, dict):
            setting = entry.get("setting")
            start = _date(entry["start"])
            end_raw = entry.get("end")
        else:
            setting, start_raw, end_raw = entry
            start = _date(start_raw)
        if setting not in SETTINGS:
            raise ValueError(f"Invalid {label} coverage setting: {setting!r}")
        end = _date(end_raw) if end_raw is not None else None
        if end is not None and end < start:
            raise ValueError(f"{label} coverage end precedes start for {setting}")
        normalized.append((setting, start, end))
    return tuple(normalized)


def build_snapshot(
    release_id: str,
    ptp_rules: Sequence[dict[str, Any]],
    mue_rules: Sequence[dict[str, Any]],
    *,
    ptp_coverage: Sequence[Any] | None = None,
    mue_coverage: Sequence[Any] | None = None,
    ptp_code_range: Sequence[str] | None = None,
    source: str = "SYNTHETIC_DEMO",
    cms_validated: bool = False,
    metadata: Mapping[str, Any] | None = None,
) -> Snapshot:
    if not isinstance(release_id, str) or not release_id.strip():
        raise ValueError("release_id must be a non-empty string")
    release_id = release_id.strip()

    pidx: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    midx: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    inferred_ptp_cov: set[tuple[str, date, date | None]] = set()
    inferred_mue_cov: set[tuple[str, date, date | None]] = set()

    for r in ptp_rules:
        rule_id = _norm_code(r.get("rule_id"), "PTP rule_id")
        setting = r.get("setting")
        ccmi = str(r.get("ccmi", ""))
        if setting not in SETTINGS or ccmi not in {"0", "1", "9"}:
            raise ValueError(f"Invalid PTP rule: {rule_id}")
        col1 = _norm_code(r.get("column1"), "PTP column1")
        col2 = _norm_code(r.get("column2"), "PTP column2")
        if col1 == col2:
            raise ValueError(f"PTP rule {rule_id} has identical column1 and column2: {col1}")
        eff = _date(r["effective"])
        dele = _date(r["deletion"]) if r.get("deletion") else None
        if dele and dele < eff and ccmi != "9":
            raise ValueError(f"PTP deletion precedes effective date for {rule_id}")

        allowed_mods_raw = r.get("allowed_modifiers")
        allowed_mods = (
            frozenset(_norm_modifiers(allowed_mods_raw))
            if allowed_mods_raw is not None
            else None
        )
        is_em_col2 = bool(r.get("is_em_column2", False))

        pidx[(setting, col1, col2)].append(
            {
                **r,
                "rule_id": rule_id,
                "setting": setting,
                "column1": col1,
                "column2": col2,
                "ccmi": ccmi,
                "effective": eff,
                "deletion": dele,
                "allowed_modifiers": allowed_mods,
                "is_em_column2": is_em_col2,
            }
        )
        inferred_ptp_cov.add((setting, eff, dele))

    for r in mue_rules:
        rule_id = _norm_code(r.get("rule_id"), "MUE rule_id")
        setting = r.get("setting")
        mai = str(r.get("mai", ""))
        raw_val = r.get("value")
        if (
            setting not in SETTINGS
            or mai not in {"1", "2", "3"}
            or isinstance(raw_val, bool)
            or not isinstance(raw_val, (int, str))
        ):
            raise ValueError(f"Invalid MUE rule: {rule_id}")
        try:
            value = int(raw_val)
        except ValueError as exc:
            raise ValueError(f"Invalid MUE value for {rule_id}: {raw_val!r}") from exc
        if value < 0:
            raise ValueError(f"Invalid MUE rule value (<0): {rule_id}")

        code = _norm_code(r.get("code"), "MUE code")
        start = _date(r["start"])
        end = _date(r["end"])
        if end < start:
            raise ValueError(f"MUE end precedes start for {rule_id}")

        midx[(setting, code)].append(
            {
                **r,
                "rule_id": rule_id,
                "setting": setting,
                "code": code,
                "mai": mai,
                "value": value,
                "start": start,
                "end": end,
            }
        )
        inferred_mue_cov.add((setting, start, end))

    explicit_ptp = ptp_coverage is not None
    explicit_mue = mue_coverage is not None

    if not explicit_ptp and not pidx:
        raise ValueError("A release requires PTP rules or explicit ptp_coverage")
    if not explicit_mue and not midx:
        raise ValueError("A release requires MUE rules or explicit mue_coverage")

    for key, rows in pidx.items():
        rows.sort(key=lambda x: x["effective"])
        live = [x for x in rows if x["ccmi"] != "9"]
        for a, b in zip(live, live[1:]):
            if a["deletion"] is None or b["effective"] <= a["deletion"]:
                raise ValueError(f"Overlapping PTP intervals for {key}")

    for key, rows in midx.items():
        rows.sort(key=lambda x: x["start"])
        for a, b in zip(rows, rows[1:]):
            if b["start"] <= a["end"]:
                raise ValueError(f"Overlapping MUE intervals for {key}")

    final_ptp_cov = (
        _validate_coverage(ptp_coverage, "PTP")
        if explicit_ptp
        else tuple(sorted(inferred_ptp_cov, key=lambda t: (t[0], t[1], t[2] or date.max)))
    )
    final_mue_cov = (
        _validate_coverage(mue_coverage, "MUE")
        if explicit_mue
        else tuple(sorted(inferred_mue_cov, key=lambda t: (t[0], t[1], t[2] or date.max)))
    )

    return Snapshot(
        release_id=release_id,
        ptp=MappingProxyType({k: tuple(v) for k, v in pidx.items()}),
        mue=MappingProxyType({k: tuple(v) for k, v in midx.items()}),
        ptp_coverage=final_ptp_cov,
        mue_coverage=final_mue_cov,
        source=source,
        cms_validated=bool(cms_validated),
        coverage_is_inferred=not (explicit_ptp and explicit_mue),
        ptp_code_range=tuple(ptp_code_range) if ptp_code_range else None,
        metadata=MappingProxyType(dict(metadata or {})),
    )


def _normalize_line(line: dict[str, Any]) -> dict[str, Any]:
    claim_id = _norm_code(line.get("claim_id"), "claim_id")
    line_no = line.get("line_no")
    if isinstance(line_no, bool) or not isinstance(line_no, int) or line_no < 1:
        raise ValueError(f"Invalid line_no for claim {claim_id}: {line_no!r}")
    beneficiary_id = _norm_code(line.get("beneficiary_id"), "beneficiary_id")
    provider_id = _norm_code(line.get("provider_id"), "provider_id")
    setting = line.get("setting")
    if setting not in SETTINGS:
        raise ValueError(f"Invalid setting for {claim_id}/{line_no}: {setting!r}")
    code = _norm_code(line.get("code"), "code")
    dos = _date(line.get("date_of_service"))
    units = line.get("units")
    if isinstance(units, bool) or not isinstance(units, int) or units <= 0:
        raise ValueError(f"Invalid units for {claim_id}/{line_no}: {units!r}")
    modifiers = _norm_modifiers(line.get("modifiers"))
    return {
        "claim_id": claim_id,
        "line_no": line_no,
        "beneficiary_id": beneficiary_id,
        "provider_id": provider_id,
        "setting": setting,
        "code": code,
        "date_of_service": dos,
        "units": units,
        "modifiers": modifiers,
    }


def _date_covered(
    coverage: Sequence[tuple[str, date, date | None]], setting: str, dos: date
) -> bool:
    return any(
        s == setting and start <= dos and (end is None or dos <= end)
        for s, start, end in coverage
    )


def _evaluate_ptp_modifier(rule: dict[str, Any], modifiers: tuple[str, ...]) -> tuple[str, str]:
    c1, c2, ccmi = rule["column1"], rule["column2"], rule["ccmi"]
    if ccmi == "0":
        return "flag", f"Directional PTP pair {c1}->{c2}, CCMI 0 (no modifier bypass allowed)"

    allowed = rule.get("allowed_modifiers")
    if allowed is not None:
        matched = [m for m in modifiers if m in allowed]
        if matched:
            return (
                "bypassed_candidate",
                f"Rule-listed modifier {', '.join(matched)} present; human/CMS validation required ({c1}->{c2})",
            )
        return (
            "flag",
            f"Directional PTP pair {c1}->{c2}, CCMI 1 (no allowed modifier present)",
        )

    eligible_pool = (
        DEMO_MODIFIERS if rule.get("is_em_column2") else DEMO_GENERAL_MODIFIERS
    )
    matched = [m for m in modifiers if m in eligible_pool]
    if matched:
        return (
            "bypassed_candidate",
            f"Modifier candidate {', '.join(matched)} present; human/CMS validation required ({c1}->{c2})",
        )

    restricted_em = [m for m in modifiers if m in DEMO_EM_MODIFIERS]
    if restricted_em and not rule.get("is_em_column2"):
        return (
            "flag",
            f"Directional PTP pair {c1}->{c2}, CCMI 1 (E/M modifier {', '.join(restricted_em)} "
            f"not applied to non-E/M Column 2 context)",
        )
    return "flag", f"Directional PTP pair {c1}->{c2}, CCMI 1 (no qualifying modifier present)"


def count_results(results: Sequence[dict[str, Any]]) -> dict[str, int]:
    counts = {
        "total_results": len(results),
        "flag": 0,
        "review_required": 0,
        "bypassed_candidate": 0,
        "not_evaluated": 0,
        "ptp_flags": 0,
        "mue_flags": 0,
        "mue_review_required": 0,
    }
    for item in results:
        status = item.get("status")
        edit = item.get("edit")
        if status in counts:
            counts[status] += 1
        if status == "flag" and edit == "PTP":
            counts["ptp_flags"] += 1
        elif status == "flag" and edit == "MUE":
            counts["mue_flags"] += 1
        elif status == "review_required" and edit == "MUE":
            counts["mue_review_required"] += 1
    return counts


def evaluate_with_summary(
    snapshot: Snapshot,
    lines: Sequence[dict[str, Any]],
    *,
    batch_complete: bool | None = None,
) -> dict[str, Any]:
    """Evaluate claim lines and return results, status counts, and warnings.

    Batch completeness contract: all relevant lines for each
    (setting, beneficiary_id, provider_id, date_of_service) scope should be
    submitted in the same batch.
    """
    out: list[dict[str, Any]] = []
    warnings: list[str] = []
    groups: dict[tuple[str, str, str, date], list[dict[str, Any]]] = defaultdict(list)
    seen_line_keys: set[tuple[str, int]] = set()
    duplicate_keys: list[str] = []

    for raw in lines:
        line = _normalize_line(raw)
        line_key = (line["claim_id"], line["line_no"])
        if line_key in seen_line_keys:
            duplicate_keys.append(f"{line['claim_id']}/{line['line_no']}")
        else:
            seen_line_keys.add(line_key)
        groups[
            (
                line["setting"],
                line["beneficiary_id"],
                line["provider_id"],
                line["date_of_service"],
            )
        ].append(line)

    if batch_complete is False:
        warnings.append(
            "Batch marked incomplete: cross-claim MAI 2/3 unit totals and PTP checks "
            "may miss related lines outside this batch."
        )
    elif batch_complete is None and lines:
        warnings.append(
            "Batch completeness not attested by caller: ensure all lines for each "
            "setting/beneficiary/provider/date-of-service scope are included."
        )

    if snapshot.coverage_is_inferred:
        warnings.append(
            "Release coverage intervals were inferred from loaded rules; explicit "
            "release coverage metadata is required for production CMS releases."
        )

    if duplicate_keys:
        sample = ", ".join(sorted(set(duplicate_keys))[:5])
        warnings.append(f"Duplicate claim/line identifier(s) detected: {sample}")

    def emit(line: dict[str, Any], edit: str, status: str, rule_id: str, reason: str) -> None:
        out.append(
            {
                "claim_id": line["claim_id"],
                "line_no": line["line_no"],
                "edit": edit,
                "status": status,
                "rule_id": rule_id,
                "release_id": snapshot.release_id,
                "date_of_service": line["date_of_service"].isoformat(),
                "reason": reason,
                "source": snapshot.source,
            }
        )

    for (setting, _bene, _provider, dos), group in groups.items():
        mue_covered = _date_covered(snapshot.mue_coverage, setting, dos)
        ptp_covered = _date_covered(snapshot.ptp_coverage, setting, dos)

        by_code: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for line in group:
            by_code[line["code"]].append(line)

        for code, same in by_code.items():
            if not mue_covered:
                for line in same:
                    emit(
                        line,
                        "MUE",
                        "not_evaluated",
                        "",
                        f"No MUE table coverage for {setting} on {dos.isoformat()}",
                    )
                continue
            for rule in snapshot.mue.get((setting, code), ()):
                if not (rule["start"] <= dos <= rule["end"]):
                    continue
                threshold = rule["value"]
                if rule["mai"] == "1":
                    for line in same:
                        if line["units"] > threshold:
                            emit(
                                line,
                                "MUE",
                                "flag",
                                rule["rule_id"],
                                f"Line units {line['units']} exceed {threshold} (MAI 1)",
                            )
                else:
                    total = sum(x["units"] for x in same)
                    if total > threshold:
                        if rule["mai"] == "2":
                            status = "flag"
                            prefix = "Absolute daily policy limit"
                        else:
                            status = "review_required"
                            prefix = "Clinical-benchmark threshold; requires clinical review"
                        for line in same:
                            emit(
                                line,
                                "MUE",
                                status,
                                rule["rule_id"],
                                f"{prefix}: {total} > {threshold} (MAI {rule['mai']})",
                            )

        rng = snapshot.ptp_code_range
        if ptp_covered and rng and len(by_code) > 1:
            for code, same in by_code.items():
                if not rng[0] <= code <= rng[1]:
                    for line in same:
                        emit(line, "PTP", "not_evaluated", "",
                             f"PTP pairs with {code} as column one are outside the loaded table")

        if not ptp_covered:
            for line in group:
                emit(
                    line,
                    "PTP",
                    "not_evaluated",
                    "",
                    f"No PTP table coverage for {setting} on {dos.isoformat()}",
                )
            continue

        codes = list(by_code)
        for c1 in codes:
            for c2 in codes:
                if c1 == c2:
                    continue
                for rule in snapshot.ptp.get((setting, c1, c2), ()):
                    if (
                        rule["ccmi"] == "9"
                        or dos < rule["effective"]
                        or (rule["deletion"] is not None and dos > rule["deletion"])
                    ):
                        continue
                    for target in by_code[c2]:
                        status, reason = _evaluate_ptp_modifier(rule, target["modifiers"])
                        emit(target, "PTP", status, rule["rule_id"], reason)

    return {
        "release_id": snapshot.release_id,
        "source": snapshot.source,
        "cms_validated": snapshot.cms_validated,
        "coverage_is_inferred": snapshot.coverage_is_inferred,
        "batch_complete": batch_complete,
        "line_count": len(lines),
        "counts": count_results(out),
        "warnings": warnings,
        "results": out,
    }


def evaluate(
    snapshot: Snapshot,
    lines: Sequence[dict[str, Any]],
    *,
    batch_complete: bool | None = None,
) -> list[dict[str, Any]]:
    """Backward-compatible wrapper returning only the edit result rows."""
    return evaluate_with_summary(snapshot, lines, batch_complete=batch_complete)["results"]
