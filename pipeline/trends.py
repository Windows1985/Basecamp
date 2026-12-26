"""
pipeline/trends.py — Trend-aware analysis over the last 7–14 nights.

For each numeric feature available in the database history, computes linear
regression slopes, z-scores, and persistence indicators.  Runs as a second
attribution pass after per-night SHAP analysis.
"""
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from server.daemon import setup_logging
from server.db import connect
from server.timeutil import utc_iso

log = setup_logging("trends")

# ---------------------------------------------------------------------------
# Per-feature configuration
# ---------------------------------------------------------------------------

# Slope threshold (units/night) above which a trend is considered significant.
# Only features listed here are analysed.
SLOPE_THRESHOLDS = {
    "total_score":                2.0,
    "architecture_score":         2.0,
    "continuity_score":           2.0,
    "breathing_score":            2.0,
    "environment_score":          2.0,
    "peak_co2":                   20.0,
    "temperature_optimality":     0.05,
    "deep_sleep_proportion":      0.007,   # ≈ 3 min per 7-hour night
    "total_sleep_duration_hours": 0.1,
    "awakening_count":            0.3,
    "sleep_onset_latency_minutes": 2.0,
    "apnea_count":                0.3,
    "snoring_duration_minutes":   2.0,
    "breathing_regularity":       0.02,
    "voc_peak":                   5.0,
    "light_intrusion_events":     0.3,
    "sleep_efficiency":           0.02,
}

# True → a higher value is better sleep (slope > 0 = improving).
_HIGHER_IS_BETTER = {
    "total_score":                True,
    "architecture_score":         True,
    "continuity_score":           True,
    "breathing_score":            True,
    "environment_score":          True,
    "total_sleep_duration_hours": True,
    "deep_sleep_proportion":      True,
    "rem_proportion":             True,
    "sleep_efficiency":           True,
    "breathing_regularity":       True,
    "peak_co2":                   False,
    "temperature_optimality":     True,
    "awakening_count":            False,
    "sleep_onset_latency_minutes": False,
    "apnea_count":                False,
    "snoring_duration_minutes":   False,
    "voc_peak":                   False,
    "voc_mean":                   False,
    "light_intrusion_events":     False,
    "total_movement_score":       False,
}

# Human-readable feature labels for display.
_FEATURE_LABELS = {
    "total_score":                "recovery score",
    "architecture_score":         "architecture score",
    "continuity_score":           "continuity score",
    "breathing_score":            "breathing score",
    "environment_score":          "environment score",
    "peak_co2":                   "room CO2",
    "temperature_optimality":     "bedroom temperature comfort",
    "deep_sleep_proportion":      "deep sleep",
    "total_sleep_duration_hours": "sleep duration",
    "awakening_count":            "awakenings",
    "sleep_onset_latency_minutes": "sleep onset",
    "apnea_count":                "breathing pauses",
    "snoring_duration_minutes":   "snoring",
    "breathing_regularity":       "breathing regularity",
    "sleep_efficiency":           "sleep efficiency",
    "voc_peak":                   "air quality (VOC)",
    "light_intrusion_events":     "light intrusions",
}

# Units appended to the slope magnitude in descriptions.
_FEATURE_UNITS = {
    "total_score":                "pts",
    "architecture_score":         "pts",
    "continuity_score":           "pts",
    "breathing_score":            "pts",
    "environment_score":          "pts",
    "peak_co2":                   "ppm",
    "total_sleep_duration_hours": "h",
    "awakening_count":            "",
    "sleep_onset_latency_minutes": "min",
    "apnea_count":                "",
    "snoring_duration_minutes":   "min",
    "sleep_efficiency":           "%",
    "light_intrusion_events":     "",
}

# Attribution factor (shap_values.feature_key) belonging to each feature
_ATTRIBUTION_KEY = {
    "deep_sleep_proportion":      "deep",
    "rem_proportion":             "rem",
    "total_sleep_duration_hours": "duration",
    "peak_co2":                   "co2",
    "temperature_optimality":     "temperature",
    "awakening_count":            "awakenings",
    "sleep_onset_latency_minutes": "onset",
    "apnea_count":                "apnea",
    "snoring_duration_minutes":   "snoring",
    "breathing_regularity":       "regularity",
    "sleep_efficiency":           "efficiency",
    "voc_peak":                   "voc",
    "light_intrusion_events":     "light",
}

_SCORE_COLUMNS = ("total_score", "architecture_score", "continuity_score",
                  "breathing_score", "environment_score")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _get_direction(feature_name: str, slope_7: float) -> str:
    """Return 'improving' or 'declining' based on slope sign and goal direction."""
    higher_better = _HIGHER_IS_BETTER.get(feature_name, True)
    if higher_better:
        return "improving" if slope_7 > 0 else "declining"
    else:
        return "improving" if slope_7 < 0 else "declining"


def _magnitude_description(feature_name: str, slope_7: float, nights: int) -> str:
    """
    Build a description like 'room CO2 rising ~25 ppm/night over 7 nights'.

    Says rising or falling, never improving or declining: "CO2 declining" for a
    room that gets stuffier every night reads as the opposite of what happened.
    """
    label = _FEATURE_LABELS.get(feature_name, feature_name.replace("_", " "))
    unit = _FEATURE_UNITS.get(feature_name, "")
    amount = abs(slope_7)
    if feature_name == "deep_sleep_proportion":
        amount, unit = amount * 420, "min"      # minutes of a 7 h night
    elif feature_name == "sleep_efficiency":
        amount *= 100

    digits = 0 if amount >= 10 else (1 if amount >= 1 else 2)
    verb = "rising" if slope_7 > 0 else "falling"
    space = "" if unit in ("", "%") else " "
    return f"{label} {verb} ~{amount:.{digits}f}{space}{unit}/night over {nights} nights"


def build_factor_display(feature_name: str, slope_7: float, nights: int = 7) -> dict:
    """Public helper: build display dict from raw feature_trends row."""
    return {
        "feature_name":         feature_name,
        "direction":            _get_direction(feature_name, slope_7),
        "magnitude_description": _magnitude_description(feature_name, slope_7, nights),
        "nights_observed":      nights,
    }


def _trend_strength(feature_name, slope_7):
    """Slope in multiples of its threshold, so ppm and hours can be ranked together."""
    return abs(slope_7) / SLOPE_THRESHOLDS.get(feature_name, 1.0)


def load_persistent_factors(conn, session_id):
    """Persistent trends stored for a session, strongest first."""
    rows = conn.execute(
        "SELECT feature_name, slope_7 FROM feature_trends "
        "WHERE session_id = ? AND is_persistent = 1", (session_id,),
    ).fetchall()
    rows.sort(key=lambda r: _trend_strength(r["feature_name"], r["slope_7"]), reverse=True)
    return [build_factor_display(r["feature_name"], r["slope_7"]) for r in rows]


def _attribution_direction(signs):
    """'positive' / 'negative' if more than 60 % of at least 4 nights agree, else None."""
    if len(signs) < 4:
        return None
    share = sum(s > 0 for s in signs) / len(signs)
    return "positive" if share > 0.6 else ("negative" if share < 0.4 else None)


def _load_history(conn, session_id, max_sessions):
    """
    Up to max_sessions scored nights before this one, oldest first.

    Each is a dict of features and scores plus "_effects": {attribution key: points}.
    """
    rows = conn.execute(
        f"""
        SELECT ss.id, ss.duration_hours, nf.features_json,
               {", ".join("rs." + c for c in _SCORE_COLUMNS)}
        FROM sleep_sessions ss
        JOIN latest_scores rs ON rs.session_id = ss.id
        LEFT JOIN night_features nf ON nf.session_id = ss.id
        WHERE ss.bed_entry < (SELECT bed_entry FROM sleep_sessions WHERE id = ?)
          AND ss.id != ?
        ORDER BY ss.bed_entry DESC LIMIT ?
        """,
        (session_id, session_id, max_sessions),
    ).fetchall()
    history = []
    for row in reversed(rows):
        effects = conn.execute(
            "SELECT feature_key, shap_value FROM shap_values "
            "WHERE session_id = ? AND feature_key IS NOT NULL", (row["id"],),
        ).fetchall()
        history.append({
            "total_sleep_duration_hours": row["duration_hours"],
            **(json.loads(row["features_json"]) if row["features_json"] else {}),
            **{c: row[c] for c in _SCORE_COLUMNS},
            "_effects": {e["feature_key"]: e["shap_value"] for e in effects},
        })
    return history


def _slope(values):
    return float(np.polyfit(np.arange(len(values), dtype=float), values, 1)[0])


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def compute_trends(session_id: int, features_today: dict, db_path: str,
                   min_sessions: int = 7):
    """
    Compute trend metrics for tonight's features against the nights before.

    Writes results to feature_trends (replacing any existing rows for this session).

    A trend is persistent when the 7-night slope passes its threshold, tonight is
    clearly outside the 14-night average on the same side, and the feature's
    effect on the score does not point the other way.

    Returns a list of persistent-factor dicts, strongest first, or None if fewer
    than min_sessions earlier nights exist.
    """
    with connect(db_path) as conn:
        history = _load_history(conn, session_id, max_sessions=14)
    if len(history) < min_sessions:
        log.info(
            f"Trend analysis skipped for session {session_id}: "
            f"only {len(history)} historical sessions (need {min_sessions})"
        )
        return None

    trend_rows, persistent = [], []
    for feature_name, threshold in SLOPE_THRESHOLDS.items():
        today = features_today.get(feature_name)
        past = [h[feature_name] for h in history if h.get(feature_name) is not None]
        if today is None or len(past) < min_sessions:
            continue

        slope_7, slope_14 = _slope(past[-7:]), _slope(past)
        std = float(np.std(past))
        z_score = float(np.clip((today - np.mean(past)) / std, -4.0, 4.0)) if std else None

        key = _ATTRIBUTION_KEY.get(feature_name)
        shap_direction = _attribution_direction(
            [h["_effects"][key] for h in history[-7:] if key in h["_effects"]])
        improving = _get_direction(feature_name, slope_7) == "improving"

        is_persistent = (
            abs(slope_7) > threshold
            and z_score is not None
            and abs(z_score) > 1.5
            and (z_score > 0) == (slope_7 > 0)
            and (shap_direction is None or (shap_direction == "positive") == improving)
        )
        trend_rows.append((feature_name, slope_7, slope_14, float(np.mean(past[-7:])),
                           z_score, shap_direction, int(is_persistent)))
        if is_persistent:
            persistent.append({**build_factor_display(feature_name, slope_7),
                               "slope_7": slope_7})

    computed_at = utc_iso()
    with connect(db_path) as conn:
        conn.execute("DELETE FROM feature_trends WHERE session_id = ?", (session_id,))
        conn.executemany(
            """
            INSERT INTO feature_trends
              (computed_at, session_id, feature_name, slope_7, slope_14, mean_7,
               z_score, shap_direction, is_persistent)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [(computed_at, session_id, *row) for row in trend_rows],
        )
    log.info(f"Trend analysis session {session_id}: "
             f"{len(trend_rows)} features, {len(persistent)} persistent")

    persistent.sort(key=lambda f: _trend_strength(f["feature_name"], f["slope_7"]), reverse=True)
    return persistent
