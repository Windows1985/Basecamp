"""
Generates a formatted recovery report and sends it via ntfy.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pipeline.attribution import load_factors
from pipeline.trends import load_persistent_factors
from server import notify
from server.db import connect
from server.timeutil import local_hhmm

MAX_TRENDS = 2
LOW_CONFIDENCE_NOTE_PCT = 20

# What to try when a factor cost the most points. Keys as in pipeline/score.py.
_ADVICE = {
    "deep": "keep the bedroom cool and dark, and avoid alcohol and late exercise.",
    "rem": "most REM comes late in the night, so protect the last hour of sleep.",
    "efficiency": "go to bed only when sleepy, and keep the same wake-up time.",
    "duration": "go to bed 30-60 minutes earlier to get closer to 7.5h.",
    "awakenings": "cut caffeine after 2pm and keep a consistent bedtime.",
    "onset": "put screens away and dim the lights an hour before bed.",
    "regularity": "try sleeping on your side.",
    "apnea": "try sleeping on your side. This is not a diagnosis; if pauses keep "
             "showing up, talk to a doctor.",
    "snoring": "try sleeping on your side to keep the airway open.",
    "co2": "crack a window or leave the bedroom door open tonight.",
    "temperature": "aim for 18-20°C in the bedroom.",
    "voc": "air the bedroom before bed.",
    "light": "block light sources and keep the phone face down.",
}


def _recommendation(conn, session_id):
    """One actionable sentence about whatever cost the most points."""
    worst = conn.execute(
        "SELECT feature_name, feature_key FROM shap_values "
        "WHERE session_id = ? AND shap_value < 0 AND feature_key IS NOT NULL "
        "ORDER BY shap_value LIMIT 1", (session_id,),
    ).fetchone()
    if worst is None or worst["feature_key"] not in _ADVICE:
        return "Nothing stood out. Keep doing what you are doing."
    advice = _ADVICE[worst["feature_key"]]
    return f"{worst['feature_name']}: {advice}"


def _bullets(lines):
    return "\n".join(f"  - {line}" for line in lines) or "  - (none)"


def build_report(session_id, db_path):
    """(report text, total score or None), or (None, None) if the night has no score."""
    with connect(db_path) as conn:
        score = conn.execute(
            "SELECT rs.*, ss.bed_entry, ss.bed_exit, ss.duration_hours "
            "FROM latest_scores rs JOIN sleep_sessions ss ON ss.id = rs.session_id "
            "WHERE rs.session_id = ?", (session_id,),
        ).fetchone()
        if score is None:
            return None, None
        positives, negatives = load_factors(conn, session_id)
        trends = load_persistent_factors(conn, session_id)[:MAX_TRENDS]
        recommendation = _recommendation(conn, session_id)

    def points(name):
        value = score[f"{name}_score"]
        return "n/a" if value is None else f"{value:.0f}"

    total = score["total_score"]
    headline = (f"Recovery: {total:.0f}/100" if total is not None
                else "Recovery: not enough sensor data for a score")
    sections = [
        f"{headline}\nIn bed {local_hhmm(score['bed_entry'])}-{local_hhmm(score['bed_exit'])} "
        f"({score['duration_hours'] or 0:.1f}h)",
        f"Architecture: {points('architecture')}  Continuity: {points('continuity')}  "
        f"Breathing: {points('breathing')}  Environment: {points('environment')}",
        f"Positive:\n{_bullets(positives)}",
        f"Negative:\n{_bullets(negatives)}",
    ]
    if trends:
        lines = (t["magnitude_description"] for t in trends)
        sections.append("Trends:\n" + "\n".join(
            f"  {line[0].upper()}{line[1:]}" for line in lines))
    sections.append(f"Recommendation: {recommendation}")

    low_conf = score["low_confidence_pct"] or 0
    if low_conf > LOW_CONFIDENCE_NOTE_PCT:
        sections.append(f"Note: breathing rate unavailable for {low_conf:.0f}% of the night "
                        "due to signal quality.")
    return "\n\n".join(sections), total


def generate_report(session_id, db_path, send=True):
    """
    Build the report for a scored session, push it via ntfy unless send is False,
    and return it.
    """
    report, total = build_report(session_id, db_path)
    if report is None:
        return "No recovery score found for this session."
    if send:
        if total is None:
            title, priority = "Basecamp: night recorded, no score", "default"
        else:
            title = f"Basecamp Recovery: {total:.0f}/100"
            priority = "high" if total < 50 else ("default" if total < 75 else "low")
        notify.push(title, report, tags=["zzz"], priority=priority,
                    click=notify.app_link("/dashboard"))
    return report
