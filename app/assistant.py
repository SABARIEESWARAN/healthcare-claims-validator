"""Optional V3.0 AI-assisted rule drafting & plain-English change summaries.

Safety guarantees:
- Strictly outside the authoritative claim decision path.
- Never executes generated code and never activates or approves rules.
- Outputs schema-validated non-executable RuleDraft payloads only.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from .models import RuleDraft

_SETTING_WORDS = r"(?:practitioner|outpatient|dme|between|pair|code|codes|for|rule|edit)"
_CODE_TOK = rf"(?!{_SETTING_WORDS}\b)([A-Z0-9]{{4,10}})"

_PTP_RE = re.compile(
    rf"\bptp\b.*?(?:between|pair|codes?)?\s+{_CODE_TOK}\s*(?:->|and|to|,)\s*{_CODE_TOK}",
    re.I,
)
_MUE_RE = re.compile(
    rf"\bmue\b.*?\b(?:for|code)\s+{_CODE_TOK}.*?(?:limit|threshold|value|max|to)\s*(?:of\s*)?(\d+)",
    re.I,
)
_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_CCMI_RE = re.compile(r"\b(?:ccmi|modifier\s+indicator)\s*(?:=|:|of)?\s*([019])\b", re.I)
_MAI_RE = re.compile(r"\bmai\s*(?:=|:|of)?\s*([123])\b", re.I)
_SETTING_RE = re.compile(r"\b(practitioner|outpatient|dme)\b", re.I)


def draft_rule_from_text(prompt: str, *, rule_id: str | None = None) -> dict[str, Any]:
    """Deterministically parse a structured rule draft from natural language.

    Designed as a safe offline baseline that can be swapped behind an optional
    LLM provider while keeping strict Pydantic schema validation and mandatory
    human approval.
    """
    text = (prompt or "").strip()
    if len(text) < 8:
        raise ValueError("Please describe the rule (type, code(s), indicator/value, dates).")

    setting_m = _SETTING_RE.search(text)
    setting = setting_m.group(1).lower() if setting_m else "practitioner"
    dates = _DATE_RE.findall(text)

    ptp_m = _PTP_RE.search(text)
    if ptp_m:
        col1, col2 = ptp_m.group(1).upper(), ptp_m.group(2).upper()
        ccmi_m = _CCMI_RE.search(text)
        ccmi = ccmi_m.group(1) if ccmi_m else "0"
        eff = dates[0] if dates else date.today().isoformat()
        dele = dates[1] if len(dates) >= 2 else None
        is_em = bool(re.search(r"\be/?m\b", text, re.I))
        draft = RuleDraft(
            rule_type="PTP",
            rule_id=(rule_id or f"DRAFT-PTP-{col1}-{col2}").upper(),
            setting=setting,
            code=col1,
            column2=col2,
            ccmi=ccmi,
            effective=eff,
            deletion=dele,
            is_em_column2=is_em,
            source="AI_ASSISTED_DRAFT",
            status="draft",
        )
        return {
            "draft": draft.model_dump(mode="json"),
            "engine": "deterministic_nl_parser_v1",
            "requires_human_approval": True,
            "explanation": (
                f"Drafted directional PTP edit {col1} -> {col2} ({setting}), CCMI {ccmi}, "
                f"effective {eff}" + (f", deleted {dele}." if dele else ", open-ended.")
            ),
            "disclaimer": "Draft only. Not executed until validated and approved by an authorized reviewer.",
        }

    mue_m = _MUE_RE.search(text)
    if mue_m:
        code = mue_m.group(1).upper()
        value = int(mue_m.group(2))
        mai_m = _MAI_RE.search(text)
        mai = mai_m.group(1) if mai_m else "3"
        start = dates[0] if dates else "2026-01-01"
        end = dates[1] if len(dates) >= 2 else "2026-03-31"
        draft = RuleDraft(
            rule_type="MUE",
            rule_id=(rule_id or f"DRAFT-MUE-{code}").upper(),
            setting=setting,
            code=code,
            value=value,
            mai=mai,
            start=start,
            end=end,
            source="AI_ASSISTED_DRAFT",
            status="draft",
        )
        return {
            "draft": draft.model_dump(mode="json"),
            "engine": "deterministic_nl_parser_v1",
            "requires_human_approval": True,
            "explanation": (
                f"Drafted MUE edit for {code} ({setting}): max {value} units, MAI {mai}, "
                f"covering {start} to {end}."
            ),
            "disclaimer": "Draft only. Not executed until validated and approved by an authorized reviewer.",
        }

    raise ValueError(
        "Could not extract a valid PTP or MUE draft. Examples: "
        "'PTP practitioner between DEMO800 and DEMO900 CCMI 1 effective 2026-04-01' or "
        "'MUE practitioner for DEMO850 max 2 MAI 3 from 2026-04-01 to 2026-06-30'."
    )


def summarize_diff(diff: dict[str, Any]) -> str:
    p, m = diff["ptp"], diff["mue"]
    return (
        f"Comparing {diff['from_release']} -> {diff['to_release']}: "
        f"PTP +{p['added_count']} added / -{p['removed_count']} removed / {p['modified_count']} modified; "
        f"MUE +{m['added_count']} added / -{m['removed_count']} removed / {m['modified_count']} modified. "
        "Review impact simulation before approving activation."
    )


def summarize_impact(impact: dict[str, Any]) -> str:
    d = impact["delta"]
    return (
        f"Impact simulation on {impact['line_count']} lines ({impact['baseline_release']} -> "
        f"{impact['candidate_release']}): flags {d['flags']:+d}, review_required {d['review_required']:+d}, "
        f"bypassed_candidate {d['bypassed_candidate']:+d}, not_evaluated {d['not_evaluated']:+d}."
    )
