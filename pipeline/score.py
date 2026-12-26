"""
Calculates the four-component weighted recovery score and persists it.

Each component is a weighted mean of subscores between 0 and 1. A subscore whose
feature was not measured is left out and the remaining weights are scaled up, so a
broken CO2 sensor neither costs nor earns points.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from server.config import RECOVERY_WEIGHTS
from server.db import connect
from server.timeutil import utc_iso

# component -> {subscore: share of the component}
SUBSCORE_WEIGHTS = {
    "architecture": {"deep": 0.35, "rem": 0.25, "efficiency": 0.20, "duration": 0.20},
    "continuity": {"awakenings": 0.60, "onset": 0.40},
    "breathing": {"regularity": 0.30, "apnea": 0.45, "snoring": 0.25},
    "environment": {"co2": 0.40, "temperature": 0.30, "voc": 0.15, "light": 0.15},
}

# Below this share of the total weight a score would mostly describe what was
# missing, so none is given. Without CSI (no staging) a night reaches about 0.4.
MIN_COVERAGE = 0.5


def _clamp(value, lo=0.0, hi=1.0):
    return max(lo, min(hi, value))


def _co2_score(peak):
    # 0.75, where attribution turns from "helped" to "hurt", is at the 1000 ppm target
    if peak <= 800:
        return 1.0
    if peak <= 1000:
        return 1.0 - (peak - 800) / 200 * 0.25
    if peak <= 1500:
        return 0.75 - (peak - 1000) / 500 * 0.45
    return max(0.0, 0.3 - (peak - 1500) / 1000 * 0.3)


# subscore -> (feature it needs, function of that feature)
_SUBSCORES = {
    # Targets: deep 20 %, REM 25 %, efficiency 85 %, duration 7.5 h
    "deep":        ("deep_sleep_proportion", lambda v: v / 0.20),
    "rem":         ("rem_proportion", lambda v: v / 0.25),
    "efficiency":  ("sleep_efficiency", lambda v: v / 0.85),
    "duration":    ("total_sleep_duration_hours", lambda v: v / 7.5),
    # Targets: no awakenings, asleep within 20 min
    "awakenings":  ("awakening_count", lambda v: 1.0 - v * 0.12),
    "onset":       ("sleep_onset_latency_minutes", lambda v: 1.0 - max(0.0, v - 20.0) / 40.0),
    "regularity":  ("breathing_regularity", lambda v: v * 1.5),
    "apnea":       ("apnea_count", lambda v: 1.0 - v * 0.18),
    "snoring":     ("snoring_duration_minutes", lambda v: 1.0 - v / 60.0),
    "co2":         ("peak_co2", _co2_score),
    "temperature": ("temperature_optimality", lambda v: v),
    "voc":         ("voc_peak", lambda v: 1.0 - max(0.0, v - 100) / 200),
    "light":       ("light_intrusion_events", lambda v: 1.0 - v * 0.2),
}


def compute_subscores(features):
    """{subscore: 0..1, or None if its feature was not measured}."""
    return {
        name: None if features.get(key) is None else _clamp(function(features[key]))
        for name, (key, function) in _SUBSCORES.items()
    }


def _weighted_mean(values, weights):
    """(mean over the values that exist, share of the weight they cover)."""
    known = {k: w for k, w in weights.items() if values.get(k) is not None}
    covered = sum(known.values())
    if not covered:
        return None, 0.0
    return sum(values[k] * w for k, w in known.items()) / covered, covered


def calculate_recovery_score(features, session_id, db_path):
    """
    Compute the four-component weighted recovery score from extracted features.

    Writes scores to recovery_scores (replacing an earlier run for this session) and
    returns them, with the subscores that drove them under "subscores". Components
    without any data are None; so is the total if too little was measured.
    """
    subscores = compute_subscores(features)
    components, coverage = {}, 0.0
    for component, weights in SUBSCORE_WEIGHTS.items():
        components[component], covered = _weighted_mean(subscores, weights)
        coverage += covered * RECOVERY_WEIGHTS[component]

    # Breathing measured through a poor signal is worth less: above 50 % of
    # low-confidence windows, discount it proportionally
    low_conf_pct = float(features.get("csi_low_confidence_pct") or 0.0)
    if low_conf_pct > 50.0 and components["breathing"] is not None:
        components["breathing"] *= 1.0 - (low_conf_pct - 50.0) / 100.0

    total, _ = _weighted_mean(components, RECOVERY_WEIGHTS)

    def points(value):
        return None if value is None else round(_clamp(value) * 100, 1)

    scores = {
        "session_id": session_id,
        **{f"{name}_score": points(value) for name, value in components.items()},
        "total_score": points(total) if coverage >= MIN_COVERAGE else None,
        "low_confidence_pct": low_conf_pct or None,
    }
    with connect(db_path) as conn:
        conn.execute("DELETE FROM recovery_scores WHERE session_id = ?", (session_id,))
        conn.execute(
            """
            INSERT INTO recovery_scores
              (session_id, timestamp, architecture_score, continuity_score,
               breathing_score, environment_score, total_score, low_confidence_pct)
            VALUES (:session_id, :timestamp, :architecture_score, :continuity_score,
                    :breathing_score, :environment_score, :total_score, :low_confidence_pct)
            """,
            {**scores, "timestamp": utc_iso()},
        )
    return {**scores, "coverage": round(coverage, 2), "subscores": subscores}
