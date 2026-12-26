"""
Rule-based attribution that explains what drove the recovery score up or down.

Every subscore becomes one factor, worth the points it added to or took from the
total compared with a good night. Results go to the shap_values table (the name is
historical: these are exact contributions of a linear score, not model SHAP values).
"""
import logging
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pipeline.score import SUBSCORE_WEIGHTS
from server.config import RECOVERY_WEIGHTS
from server.db import connect
from server.timeutil import to_local, utc_iso

log = logging.getLogger("attribution")

# A subscore at or above this helped the night, below it hurt. The sentence and the
# sign both follow from it, so "REM was low" can never be listed as a positive.
GOOD_SUBSCORE = 0.75

TOP_FACTORS = 3


def _fmt_time(value):
    """Stored UTC timestamp -> local time like '3:40am'."""
    dt = to_local(value)
    if dt is None:
        return "an unknown time"
    return f"{dt.hour % 12 or 12}:{dt.minute:02d}{'am' if dt.hour < 12 else 'pm'}"


def _plural(count, noun):
    return f"{count:.0f} {noun}{'' if count == 1 else 's'}"


def _describe(name, good, f):
    """One sentence about a subscore; `good` is which side of GOOD_SUBSCORE it is on."""
    hours = f["total_sleep_duration_hours"]
    if name == "deep":
        share = f["deep_sleep_proportion"]
        return (f"Deep sleep was solid at {share * hours:.1f}h ({share:.0%} of sleep)" if good
                else f"Deep sleep was low at {share:.0%} of sleep (target: 20%)")
    if name == "rem":
        share = f["rem_proportion"]
        return (f"REM sleep was good at an estimated {share:.0%} of sleep" if good
                else f"REM sleep was low at an estimated {share:.0%} of sleep (target: 25%)")
    if name == "efficiency":
        share = f["sleep_efficiency"]
        return (f"Sleep efficiency was {share:.0%}" if good
                else f"Sleep efficiency was low at {share:.0%} (target: 85%)")
    if name == "duration":
        # Without stages only the time in bed is known
        what = "Sleep" if f.get("sleep_efficiency") is not None else "Time in bed"
        return (f"{what} was long enough at {hours:.1f}h" if good
                else f"{what} was short at {hours:.1f}h (target: 7.5h)")
    if name == "awakenings":
        count = f["awakening_count"]
        if count == 0:
            return "No awakenings detected"
        return (f"Only {_plural(count, 'brief awakening')}" if good
                else f"{_plural(count, 'awakening')} broke up the night")
    if name == "onset":
        minutes = int(f["sleep_onset_latency_minutes"] + 0.5)   # 14.5 -> 15, like the dashboard
        return (f"Fell asleep in {minutes} minutes" if good
                else f"Falling asleep took {minutes} minutes (target: under 20)")
    if name == "regularity":
        return "Breathing was regular" if good else "Breathing rate was irregular"
    if name == "apnea":
        count = f["apnea_count"]
        return ("No breathing pauses detected" if count == 0
                else f"{_plural(count, 'possible breathing pause')} detected")
    if name == "snoring":
        minutes = f["snoring_duration_minutes"]
        return ("Little or no snoring" if minutes < 5
                else f"Snored for about {minutes:.0f} minutes")
    if name == "co2":
        peak = f"{f['peak_co2']:.0f}ppm"
        return (f"CO2 stayed low, peaking at {peak}" if good
                else f"CO2 peaked at {peak} at {_fmt_time(f.get('peak_co2_time'))} "
                     "(target: under 1000ppm)")
    if name == "temperature":
        temp = f["mean_temperature"]
        if temp is None:
            return "Bedroom temperature was comfortable" if good else "Bedroom temperature was off"
        state = "comfortable" if good else ("cool" if temp < 19 else "warm")
        return f"Bedroom was {state} at {temp:.1f}°C" + ("" if good else " (target: 18-20°C)")
    if name == "voc":
        return (f"Air quality was {'good' if good else 'poor'} "
                f"(peak VOC index {f['voc_peak']:.0f})")
    count = f["light_intrusion_events"]
    return ("The room stayed dark all night" if count == 0
            else f"{_plural(count, 'light intrusion')} during the night")


def split_factors(rows):
    """
    (positives, negatives): the TOP_FACTORS strongest sentences of each sign.

    rows: (points, sentence) pairs. Both lists start with the biggest effect.
    """
    ordered = sorted(rows, key=lambda r: r[0])
    return (
        [text for value, text in reversed(ordered) if value > 0][:TOP_FACTORS],
        [text for value, text in ordered if value < 0][:TOP_FACTORS],
    )


def load_factors(conn, session_id):
    """Stored (positives, negatives) for a session."""
    return split_factors([
        (r["shap_value"], r["feature_name"]) for r in conn.execute(
            "SELECT feature_name, shap_value FROM shap_values WHERE session_id = ?",
            (session_id,))
    ])


def generate_attribution(session_id, features, scores, db_path):
    """
    Explain a scored night. Returns (positives, negatives, persistent_factors).

    positives, negatives : plain-English sentences, biggest effect first
    persistent_factors   : multi-night trends, see pipeline/trends.py
    """
    factors = []   # (points, sentence, key)
    for component, weights in SUBSCORE_WEIGHTS.items():
        for name, share in weights.items():
            value = scores["subscores"].get(name)
            if value is None:
                continue
            points = 100 * RECOVERY_WEIGHTS[component] * share * (value - GOOD_SUBSCORE)
            sentence = _describe(name, value >= GOOD_SUBSCORE, {
                "mean_temperature": None, **features})
            factors.append((points, sentence, name))

    now = utc_iso()
    with connect(db_path) as conn:
        conn.execute("DELETE FROM shap_values WHERE session_id = ?", (session_id,))
        conn.executemany(
            "INSERT INTO shap_values (session_id, timestamp, feature_name, shap_value, "
            "feature_key) VALUES (?, ?, ?, ?, ?)",
            [(session_id, now, text, points, key) for points, text, key in factors],
        )

    # Second pass: trends over the last 7-14 nights. Supplemental, so it may fail alone.
    persistent = []
    try:
        from pipeline.trends import compute_trends
        persistent = compute_trends(session_id, {**features, **scores}, db_path) or []
    except Exception:
        log.exception("Trend analysis failed for session %s", session_id)

    positives, negatives = split_factors([(points, text) for points, text, _ in factors])
    return positives, negatives, persistent
