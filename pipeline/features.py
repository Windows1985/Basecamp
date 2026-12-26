"""
Extracts sleep features from raw sensor data for a given session.

A feature that was not measured is None. Nothing is filled in with a "typical"
value: a made-up 1000 ppm would be scored, explained and trended like a real one.
"""
import json
import logging
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pipeline.csi import LOW_CONFIDENCE_THRESHOLD, extract_csi_features, load_csi_windows
from server.db import connect
from server.timeutil import to_unix, utc_iso

logger = logging.getLogger(__name__)

_LOW_CONFIDENCE_WARN_PCT = 80.0  # null out breathing if more than this % is low quality
_LIGHT_LUX = 5.0                 # brighter than this counts as a light intrusion
_SETTLING_MINUTES = 30           # lights are still on just after getting into bed
_RISING_MINUTES = 10             # ... and come on just before getting up

# Filled in by pipeline/staging.py; None on nights without CSI data
STAGING_KEYS = (
    "deep_sleep_proportion", "rem_proportion", "awakening_count",
    "sleep_onset_latency_minutes", "sleep_efficiency",
)


def _column(rows, name):
    """One column as floats, NULL becoming NaN."""
    return np.array([np.nan if r[name] is None else r[name] for r in rows], dtype=float)


def _stat(function, values):
    """function(valid values), or None if there are none."""
    valid = values[~np.isnan(values)]
    return float(function(valid)) if valid.size else None


def _count_runs(mask):
    """Number of separate stretches of True."""
    mask = np.asarray(mask, dtype=int)
    return int(np.sum(np.diff(np.concatenate(([0], mask))) == 1))


def _breathing_features(session_id, rows):
    breathing, quality = _column(rows, "br"), _column(rows, "sq")
    low_quality = np.nan_to_num(quality, nan=1.0) < LOW_CONFIDENCE_THRESHOLD
    low_pct = 100.0 * float(np.mean(low_quality)) if len(rows) else 0.0
    features = {
        "mean_breathing_rate": None,
        "std_breathing_rate": None,
        "breathing_regularity": None,
        "csi_low_confidence_pct": low_pct,
        "csi_quality_mean": _stat(np.mean, quality),
    }
    usable = breathing[~low_quality & (breathing > 2)]
    if low_pct > _LOW_CONFIDENCE_WARN_PCT:
        logger.warning("Session %s: %.0f%% of CSI windows are low confidence, "
                       "breathing rate not reported", session_id, low_pct)
    elif usable.size:
        features["mean_breathing_rate"] = float(np.mean(usable))
        features["std_breathing_rate"] = float(np.std(usable))
        if usable.size >= 5:
            smooth = np.convolve(usable, np.ones(5) / 5, mode="valid")
            features["breathing_regularity"] = float(1.0 / (1.0 + np.var(smooth)))
    return features


def _environment_features(rows, bed_entry, bed_exit):
    features = dict.fromkeys((
        "mean_co2", "peak_co2", "peak_co2_time", "mean_temperature",
        "temperature_optimality", "mean_humidity", "voc_mean", "voc_peak",
        "light_intrusion_events",
    ))
    if not rows:
        return features

    co2 = _column(rows, "co2_ppm")
    features["mean_co2"] = _stat(np.mean, co2)
    features["peak_co2"] = _stat(np.max, co2)
    if features["peak_co2"] is not None:
        features["peak_co2_time"] = rows[int(np.nanargmax(co2))]["timestamp"]

    temperature = _stat(np.mean, _column(rows, "temperature"))
    features["mean_temperature"] = temperature
    if temperature is not None:
        # Best at 18-20 °C; falls to 0 three degrees outside that range
        outside = max(0.0, abs(temperature - 19.0) - 1.0)
        features["temperature_optimality"] = max(0.0, 1.0 - outside / 3.0)

    features["mean_humidity"] = _stat(np.mean, _column(rows, "humidity"))
    voc = _column(rows, "voc_index")
    features["voc_mean"] = _stat(np.mean, voc)
    features["voc_peak"] = _stat(np.max, voc)

    lux = np.fmax(_column(rows, "light_lux"), _column(rows, "max_lux"))
    if not np.all(np.isnan(lux)):
        t = np.array([to_unix(r["timestamp"]) for r in rows])
        dark_hours = ((t >= to_unix(bed_entry) + _SETTLING_MINUTES * 60)
                      & (t <= to_unix(bed_exit) - _RISING_MINUTES * 60))
        features["light_intrusion_events"] = _count_runs(
            np.nan_to_num(lux, nan=0.0)[dark_hours] > _LIGHT_LUX)
    return features


def extract_features(session_id, db_path):
    """Load all sensor data for a session and return a feature dictionary."""
    # Refresh csi_readings from the raw signal; does nothing if there is none
    try:
        extract_csi_features(session_id, db_path)
    except Exception:
        logger.exception("Session %s: CSI extraction failed", session_id)

    with connect(db_path) as conn:
        session = conn.execute(
            "SELECT bed_entry, bed_exit, duration_hours FROM sleep_sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        if session is None:
            raise ValueError(f"Session {session_id} not found")
        if session["bed_exit"] is None or session["duration_hours"] is None:
            raise ValueError(f"Session {session_id} has not ended")
        bounds = (session["bed_entry"], session["bed_exit"])

        csi_rows = load_csi_windows(conn, *bounds)
        sensor_rows = conn.execute(
            "SELECT timestamp, temperature, humidity, co2_ppm, voc_index, light_lux, max_lux "
            "FROM sensor_readings WHERE timestamp >= ? AND timestamp <= ? ORDER BY timestamp",
            bounds,
        ).fetchall()
        audio = conn.execute(
            "SELECT COUNT(*) AS chunks, "
            "COALESCE(SUM(CASE WHEN tier='snore' THEN duration_seconds END), 0) AS snore_s "
            "FROM audio_chunks WHERE timestamp >= ? AND timestamp <= ?", bounds,
        ).fetchone()
        snore_pauses = conn.execute(
            "SELECT COUNT(*) FROM radar_events WHERE event_type='possible_apnea' "
            "AND timestamp >= ? AND timestamp <= ?", bounds,
        ).fetchone()[0]

    # Breathing stopped: near-zero rate (CSI), or snoring that broke off for 10 s or
    # more and resumed (audio). Neither source running means unknown, not zero.
    breathing_stops = _count_runs(np.nan_to_num(_column(csi_rows, "br"), nan=99.0) < 2.0)
    has_evidence = bool(csi_rows) or audio["chunks"] > 0

    movement = _column(csi_rows, "mp")
    return {
        "session_id": session_id,
        # Time in bed; batch.py takes off the time awake once the stages are known
        "total_sleep_duration_hours": float(session["duration_hours"]),
        **dict.fromkeys(STAGING_KEYS),
        **_breathing_features(session_id, csi_rows),
        "total_movement_score": _stat(lambda m: np.sum(m) * 30, movement),
        "apnea_count": breathing_stops + snore_pauses if has_evidence else None,
        "snoring_duration_minutes": audio["snore_s"] / 60.0 if audio["chunks"] else None,
        **_environment_features(sensor_rows, *bounds),
    }


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

def save_features(session_id, features, db_path):
    """Keep a night's features, so later steps need not re-read pruned raw data."""
    with connect(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO night_features (session_id, computed_at, features_json) "
            "VALUES (?, ?, ?)", (session_id, utc_iso(), json.dumps(features)),
        )


def load_features(session_id, db_path):
    """Features stored for a session, or {} if it was never processed."""
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT features_json FROM night_features WHERE session_id=?", (session_id,)
        ).fetchone()
    return json.loads(row["features_json"]) if row else {}
