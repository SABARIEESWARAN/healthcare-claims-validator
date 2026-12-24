"""Operational anomaly & drift monitoring using robust statistical baselines.

Every alert is strictly an operational review signal — never proof of fraud,
waste, abuse, or overpayment.
"""

from __future__ import annotations

import statistics
from typing import Any, Sequence


def analyze_operational_metrics(history_items: Sequence[dict[str, Any]]) -> dict[str, Any]:
    if not history_items:
        return {
            "mode": "insufficient_data",
            "run_count": 0,
            "alerts": [],
            "metrics": {},
            "disclaimer": "Operational review signal only — not proof of fraud or overpayment.",
        }

    flag_rates = []
    review_rates = []
    not_eval_rates = []
    for item in history_items:
        lines = max(int(item.get("line_count") or 0), 1)
        flag_rates.append(int(item.get("flag_count") or 0) / lines)
        review_rates.append(int(item.get("review_required_count") or 0) / lines)
        not_eval_rates.append(int(item.get("not_evaluated_count") or 0) / lines)

    latest = history_items[0]
    latest_lines = max(int(latest.get("line_count") or 0), 1)
    latest_flag = flag_rates[0]
    latest_review = review_rates[0]
    latest_not_eval = not_eval_rates[0]

    alerts: list[dict[str, Any]] = []
    mode = "fixed_threshold_baseline" if len(history_items) < 5 else "robust_mad_zscore"

    if mode == "fixed_threshold_baseline":
        if latest_not_eval > 0.0:
            alerts.append(
                {
                    "type": "operational_review_signal",
                    "metric": "not_evaluated_rate",
                    "severity": "high" if latest_not_eval >= 0.2 else "medium",
                    "value": round(latest_not_eval, 4),
                    "message": (
                        f"Latest run #{latest.get('id')} has {latest_not_eval:.1%} not_evaluated lines "
                        "(possible missing quarterly release coverage)."
                    ),
                }
            )
        if latest_flag >= 0.6:
            alerts.append(
                {
                    "type": "operational_review_signal",
                    "metric": "flag_rate",
                    "severity": "medium",
                    "value": round(latest_flag, 4),
                    "message": (
                        f"Latest run #{latest.get('id')} has elevated flag rate ({latest_flag:.1%}); "
                        "verify batch composition and rule version."
                    ),
                }
            )
    else:
        for metric_name, series in (
            ("flag_rate", flag_rates),
            ("review_required_rate", review_rates),
            ("not_evaluated_rate", not_eval_rates),
        ):
            baseline = series[1:]
            med = statistics.median(baseline)
            abs_devs = [abs(x - med) for x in baseline]
            mad = statistics.median(abs_devs) or 0.05
            z = 0.6745 * (series[0] - med) / mad
            if abs(z) >= 3.5:
                alerts.append(
                    {
                        "type": "operational_review_signal",
                        "metric": metric_name,
                        "severity": "high" if abs(z) >= 5 else "medium",
                        "value": round(series[0], 4),
                        "baseline_median": round(med, 4),
                        "robust_z": round(z, 2),
                        "message": (
                            f"{metric_name} ({series[0]:.1%}) shifted sharply vs baseline median "
                            f"{med:.1%} (robust z={z:.2f})."
                        ),
                    }
                )

    return {
        "mode": mode,
        "run_count": len(history_items),
        "latest_run_id": latest.get("id"),
        "metrics": {
            "latest_line_count": latest_lines,
            "latest_flag_rate": round(latest_flag, 4),
            "latest_review_required_rate": round(latest_review, 4),
            "latest_not_evaluated_rate": round(latest_not_eval, 4),
            "avg_flag_rate": round(sum(flag_rates) / len(flag_rates), 4),
        },
        "alerts": alerts,
        "disclaimer": "Operational review signal only — not proof of fraud or overpayment.",
    }
