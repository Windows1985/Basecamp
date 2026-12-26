"""
pipeline/calibrate.py — Compute adaptive personal thresholds from historical CSI data.

After 7+ nights of real data, replaces the fixed movement/breathing constants from
server/config.py with values derived from the user's own signal distribution.
"""
import os
import sys
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pipeline.csi import load_csi_windows
from server.config import MOVEMENT_THRESHOLD_HIGH, MOVEMENT_THRESHOLD_LOW
from server.daemon import setup_logging
from server.db import connect
from server.timeutil import utc_iso

log = setup_logging("calibrate")

# Physiologically valid breathing rate range (BPM) for clamping
_BR_PHYS_MIN = 8.0
_BR_PHYS_MAX = 25.0


def movement_thresholds(movement):
    """
    (calm, awake) movement thresholds for one person's nights.

    calm:  below this sleeper's median.
    awake: above P75 + IQR, i.e. unusual for this sleeper. Using P75 itself, as
           earlier versions did, labels a quarter of every night as awake by
           definition: sleep efficiency fell from 96% to 75% the day the
           calibration switched on.

    Both stay within a factor of two of the defaults, so a week of odd nights
    cannot push the classifier somewhere absurd.
    """
    q1, median, q3 = np.percentile(movement, [25, 50, 75])

    def near(value, default):
        return float(np.clip(value, default / 2, default * 2))

    return near(median, MOVEMENT_THRESHOLD_LOW), near(2 * q3 - q1, MOVEMENT_THRESHOLD_HIGH)


def deep_breathing_range(breathing):
    """
    (low, high) breathing rate during deep sleep: slow for this sleeper, so from
    two standard deviations below their own mean up to the mean.
    """
    mean, std = float(np.mean(breathing)), float(np.std(breathing))
    return max(_BR_PHYS_MIN, mean - 2.0 * std), min(_BR_PHYS_MAX, mean)


def calibration_due(db_path, every=7):
    """True if never calibrated, or `every` nights have finished since the last time."""
    with connect(db_path) as conn:
        last = conn.execute(
            "SELECT computed_at FROM personal_thresholds WHERE is_active=1 "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if last is None:
            return True
        newer = conn.execute(
            "SELECT COUNT(*) FROM sleep_sessions WHERE bed_exit > ?", (last["computed_at"],)
        ).fetchone()[0]
    return newer >= every


def compute_thresholds(db_path, min_nights=7):
    """
    Derive personal movement and breathing thresholds from the last 30 nights of
    CSI readings.

    Returns a SimpleNamespace with computed fields on success, or None if fewer
    than min_nights nights of CSI data are available.  On success, deactivates any
    existing active row and writes a new is_active=1 row to personal_thresholds.
    """
    movement, breathing, nights = [], [], 0
    with connect(db_path) as conn:
        sessions = conn.execute(
            "SELECT bed_entry, bed_exit FROM sleep_sessions WHERE bed_exit IS NOT NULL "
            "ORDER BY bed_entry DESC LIMIT 30"
        ).fetchall()
        for session in sessions:
            rows = load_csi_windows(conn, session["bed_entry"], session["bed_exit"])
            nights += bool(rows)
            movement += [r["mp"] for r in rows if r["mp"] is not None]
            breathing += [r["br"] for r in rows if r["br"] is not None and r["br"] > 2.0]

    if nights < min_nights or not movement or not breathing:
        log.info(f"Calibration skipped: {nights} nights with CSI data (need {min_nights})")
        return None

    movement_low, movement_high = movement_thresholds(movement)
    breathing_low, breathing_high = deep_breathing_range(breathing)
    result = SimpleNamespace(
        computed_at=utc_iso(),
        nights_used=nights,
        movement_low=movement_low,
        movement_high=movement_high,
        breathing_low=breathing_low,
        breathing_high=breathing_high,
        breathing_mean=float(np.mean(breathing)),
    )

    with connect(db_path) as conn:
        conn.execute("UPDATE personal_thresholds SET is_active = 0")
        conn.execute(
            """
            INSERT INTO personal_thresholds
              (computed_at, nights_used, movement_low, movement_high,
               breathing_low, breathing_high, breathing_mean, is_active)
            VALUES (:computed_at, :nights_used, :movement_low, :movement_high,
                    :breathing_low, :breathing_high, :breathing_mean, 1)
            """,
            vars(result),
        )
    log.info(
        f"Personal thresholds from {nights} nights: "
        f"movement=[{movement_low:.3f}, {movement_high:.3f}]  breathing="
        f"[{breathing_low:.1f}, {breathing_high:.1f}] BPM"
    )
    return result
