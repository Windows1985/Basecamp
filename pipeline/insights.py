"""
Which habits go together with which nights?

Pairs every evening-log answer and bedroom condition with how that night went, and
reports the rank correlations that survive a correction for testing many pairs at
once. It finds associations in one person's data; it cannot show what causes what.
"""
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from server.config import INSIGHTS_MIN_NIGHTS
from server.db import connect
from server.timeutil import to_local

MIN_CORRELATION = 0.3
FALSE_DISCOVERY_RATE = 0.10

# name -> (label, how to show a value)
FACTORS = {
    "caffeine_hour":    ("last caffeine", lambda v: f"{int(v):02d}:{int(v % 1 * 60):02d}"),
    "exercise":         ("exercise", lambda v: f"{v:.0%} of days"),
    "stress":           ("stress", lambda v: f"{v:.1f}/10"),
    "screen_gap":       ("time between screens and bed", lambda v: f"{v:.0f} min"),
    "bedtime_hour":     ("bedtime", lambda v: f"{int(v) % 24:02d}:{int(v % 1 * 60):02d}"),
    "peak_co2":         ("peak CO2", lambda v: f"{v:.0f} ppm"),
    "mean_temperature": ("bedroom temperature", lambda v: f"{v:.1f}°C"),
}
OUTCOMES = {
    "total_score":                 ("recovery score", lambda v: f"{v:.0f}"),
    "deep_sleep_proportion":       ("deep sleep", lambda v: f"{v:.0%}"),
    "sleep_efficiency":            ("sleep efficiency", lambda v: f"{v:.0%}"),
    "sleep_onset_latency_minutes": ("time to fall asleep", lambda v: f"{v:.0f} min"),
    "awakening_count":             ("awakenings", lambda v: f"{v:.1f}"),
    "recovery":                    ("how recovered you felt", lambda v: f"{v:.1f}/10"),
}
# The score is computed from these, so finding that they correlate says nothing
_CIRCULAR = {("peak_co2", "total_score"), ("mean_temperature", "total_score")}


def _hour(text):
    """'14:30' -> 14.5, or None."""
    try:
        hours, minutes = str(text).split(":")[:2]
        return int(hours) + int(minutes) / 60
    except ValueError:
        return None


def _load_nights(db_path):
    """One dict per scored night holding every factor and outcome that is known."""
    with connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT ss.bed_entry, rs.total_score, nf.features_json,
                   ev.caffeine_last_dose, ev.exercise, ev.stress, ev.screen_off_time,
                   ml.recovery
            FROM sleep_sessions ss
            JOIN latest_scores rs ON rs.session_id = ss.id
            LEFT JOIN night_features nf ON nf.session_id = ss.id
            LEFT JOIN evening_log ev
                   ON ev.id = (SELECT MAX(id) FROM evening_log WHERE session_id = ss.id)
            LEFT JOIN morning_log ml
                   ON ml.id = (SELECT MAX(id) FROM morning_log WHERE session_id = ss.id)
            ORDER BY ss.bed_entry
            """
        ).fetchall()

    nights = []
    for row in rows:
        entry = to_local(row["bed_entry"])
        bedtime = entry.hour + entry.minute / 60
        bedtime += 24 if bedtime < 12 else 0      # 00:30 comes after 23:30
        screen_off = _hour(row["screen_off_time"])
        screen_gap = None if screen_off is None else (bedtime - screen_off) * 60 % 1440
        nights.append({
            **(json.loads(row["features_json"]) if row["features_json"] else {}),
            "total_score": row["total_score"],
            "recovery": row["recovery"],
            "caffeine_hour": _hour(row["caffeine_last_dose"]),
            "exercise": row["exercise"],
            "stress": row["stress"],
            # Screens off after getting into bed wraps round to almost 24 h
            "screen_gap": 0.0 if screen_gap is not None and screen_gap > 720 else screen_gap,
            "bedtime_hour": bedtime,
        })
    return nights


def _pairs(nights, factor, outcome):
    both = [(n[factor], n[outcome]) for n in nights
            if n.get(factor) is not None and n.get(outcome) is not None]
    return np.array(both, dtype=float).reshape(-1, 2).T


def _correlate(x, y):
    """(rho, p), or None if there are too few nights or nothing varies."""
    from scipy.stats import spearmanr

    if len(x) < INSIGHTS_MIN_NIGHTS or np.ptp(x) == 0 or np.ptp(y) == 0:
        return None
    result = spearmanr(x, y)
    return float(result.statistic), float(result.pvalue)


def _describe(factor, outcome, x, y):
    """Compare the nights above and below the factor's median."""
    (factor_label, show_factor), (outcome_label, show_outcome) = FACTORS[factor], OUTCOMES[outcome]
    high = x > np.median(x)
    if not high.any():                # more than half the nights share the top value
        high = x >= np.median(x)
    low = ~high
    if factor == "exercise":
        return (f"On days with exercise, {outcome_label} averaged {show_outcome(y[high].mean())}, "
                f"against {show_outcome(y[low].mean())} without.")
    return (f"With {factor_label} around {show_factor(x[high].mean())}, {outcome_label} averaged "
            f"{show_outcome(y[high].mean())}, against {show_outcome(y[low].mean())} "
            f"around {show_factor(x[low].mean())}.")


def compute_insights(db_path):
    """
    Returns {"nights", "nights_needed", "findings", "score_agreement"}.

    findings        : strongest first, each {factor, outcome, correlation, nights, text}
    score_agreement : correlation between the recovery score and the morning rating,
                      or None; tells how far the score can be trusted for this person
    """
    nights = _load_nights(db_path)
    tested = []
    for factor in FACTORS:
        for outcome in OUTCOMES:
            if (factor, outcome) in _CIRCULAR:
                continue
            x, y = _pairs(nights, factor, outcome)
            result = _correlate(x, y)
            if result:
                tested.append((*result, factor, outcome, x, y))

    # Benjamini-Hochberg: with ~40 pairs, two would look significant by chance alone
    tested.sort(key=lambda t: t[1])
    keep = max((i for i, t in enumerate(tested, 1)
                if t[1] <= FALSE_DISCOVERY_RATE * i / len(tested)), default=0)
    findings = [
        {
            "factor": FACTORS[factor][0],
            "outcome": OUTCOMES[outcome][0],
            "correlation": round(rho, 2),
            "nights": len(x),
            "text": _describe(factor, outcome, x, y),
        }
        for rho, _, factor, outcome, x, y in tested[:keep] if abs(rho) >= MIN_CORRELATION
    ]
    findings.sort(key=lambda f: abs(f["correlation"]), reverse=True)

    agreement = _correlate(*_pairs(nights, "total_score", "recovery"))
    return {
        "nights": len(nights),
        "nights_needed": INSIGHTS_MIN_NIGHTS,
        "findings": findings,
        "score_agreement": round(agreement[0], 2) if agreement else None,
    }


if __name__ == "__main__":
    from server.config import DB_PATH

    result = compute_insights(DB_PATH)
    print(f"{result['nights']} scored nights")
    for finding in result["findings"]:
        print(f"  [{finding['correlation']:+.2f}] {finding['text']}")
    if not result["findings"]:
        print("  No reliable associations yet.")
