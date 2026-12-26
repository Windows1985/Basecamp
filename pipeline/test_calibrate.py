"""
Tests for pipeline/calibrate.py and how staging uses it.

Run: python pipeline/test_calibrate.py
"""
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import numpy as np
import pytest

from pipeline.calibrate import (
    calibration_due, compute_thresholds, deep_breathing_range, movement_thresholds,
)
from pipeline.staging import _heuristic_single, load_thresholds
from server.config import MOVEMENT_THRESHOLD_HIGH, MOVEMENT_THRESHOLD_LOW
from server.db import connect

_rng = np.random.default_rng(42)
MOVEMENT = _rng.uniform(0.0, 0.3, 100)
BREATHING = _rng.uniform(10.0, 20.0, 100)


@pytest.fixture
def add_csi_night(db, add_night):
    def add(day):
        add_night(day)
        start = datetime(2026, 1, 1, 22) + timedelta(days=day)
        with connect(db) as conn:
            conn.executemany(
                "INSERT INTO csi_readings (timestamp, breathing_rate, movement_power, node_id) "
                "VALUES (?, ?, ?, 'node1')",
                [((start + timedelta(seconds=30 * i)).isoformat(), float(br), float(mp))
                 for i, (mp, br) in enumerate(zip(MOVEMENT, BREATHING, strict=True))])
    return add


def _rows(db):
    with connect(db) as conn:
        return conn.execute("SELECT * FROM personal_thresholds ORDER BY id").fetchall()


def test_needs_seven_nights(db, add_csi_night):
    for day in range(6):
        add_csi_night(day)
    assert compute_thresholds(db) is None
    assert _rows(db) == []
    add_csi_night(6)
    assert compute_thresholds(db).nights_used == 7
    assert [r["is_active"] for r in _rows(db)] == [1]


def test_thresholds_follow_the_sleepers_own_signal():
    q1, median, q3 = np.percentile(MOVEMENT, [25, 50, 75])
    calm, awake = movement_thresholds(MOVEMENT)
    assert calm == pytest.approx(np.clip(
        median, MOVEMENT_THRESHOLD_LOW / 2, MOVEMENT_THRESHOLD_LOW * 2))
    assert awake == pytest.approx(np.clip(
        2 * q3 - q1, MOVEMENT_THRESHOLD_HIGH / 2, MOVEMENT_THRESHOLD_HIGH * 2))
    low, high = deep_breathing_range(BREATHING)
    assert low == pytest.approx(max(8, BREATHING.mean() - 2 * BREATHING.std()))
    assert high == pytest.approx(BREATHING.mean())


def test_thresholds_stay_plausible_for_odd_data():
    for movement in (np.zeros(50), np.full(50, 100.0)):
        calm, awake = movement_thresholds(movement)
        assert MOVEMENT_THRESHOLD_LOW / 2 <= calm <= MOVEMENT_THRESHOLD_LOW * 2
        assert MOVEMENT_THRESHOLD_HIGH / 2 <= awake <= MOVEMENT_THRESHOLD_HIGH * 2
    assert deep_breathing_range(np.array([5.0, 60.0]))[0] == 8.0
    assert deep_breathing_range(np.array([50.0, 60.0]))[1] == 25.0


def test_recalibration_replaces_the_active_row(db, add_csi_night):
    for day in range(7):
        add_csi_night(day)
    compute_thresholds(db)
    compute_thresholds(db)
    assert [r["is_active"] for r in _rows(db)] == [0, 1]


def test_calibration_is_due_once_a_week(db, add_csi_night):
    assert calibration_due(db)
    for day in range(7):
        add_csi_night(day)
    compute_thresholds(db)
    with connect(db) as conn:       # as if computed right after the seventh night
        conn.execute("UPDATE personal_thresholds SET computed_at = '2026-01-08T12:00:00'")
    assert not calibration_due(db)
    for day in range(7, 14):
        assert not calibration_due(db)
        add_csi_night(day)
    assert calibration_due(db)


def _window(mp, br):
    return {"mp": mp, "br": br, "presence": True, "still_dist": 50, "moving_dist": 0,
            "audio_tier": "silence"}


def test_staging_uses_the_defaults_until_calibrated(db):
    assert load_thresholds(db) is None
    between = (MOVEMENT_THRESHOLD_LOW + MOVEMENT_THRESHOLD_HIGH) / 2
    assert _heuristic_single(_window(between, 14.0), 0.9, thr=None)[0] == "LIGHT_REM"


def test_staging_uses_the_personal_thresholds(db):
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO personal_thresholds (computed_at, nights_used, movement_low, "
            "movement_high, breathing_low, breathing_high, breathing_mean, is_active) "
            "VALUES ('2026-01-08', 7, 0.05, 0.999, 18.0, 20.0, 19.0, 1)")
    personal = load_thresholds(db)
    assert (personal.movement_high, personal.breathing_low) == (0.999, 18.0)
    window = _window(0.01, 14.0)      # deep by default, too slow for this person
    assert _heuristic_single(window, 0.9, thr=None)[2]
    assert not _heuristic_single(window, 0.9, thr=personal)[2]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
