"""
Integration test: simulates nights from poor to excellent and runs the whole pipeline.

Run: python pipeline/test_pipeline.py
"""
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pytest

from pipeline import batch
from pipeline.batch import run_pipeline
from pipeline.simulate import simulate_night
from server.db import connect
from server.timeutil import utc_iso, utcnow

QUALITIES = [0.1, 0.2, 0.35, 0.4, 0.5, 0.6, 0.7, 0.75, 0.85, 0.95]


@pytest.fixture(scope="module")
def nights(tmp_path_factory):
    """(db path, summaries) of ten nights processed in order."""
    path = str(tmp_path_factory.mktemp("nights") / "basecamp.db")
    start = datetime.now().replace(hour=22, minute=30, second=0, microsecond=0)
    summaries = []
    for i, quality in enumerate(QUALITIES):
        session_id = simulate_night(
            quality, start - timedelta(days=len(QUALITIES) - i), path, seed=i)
        summaries.append(run_pipeline(session_id, path))
    return path, summaries


def test_every_step_succeeds(nights):
    path, summaries = nights
    assert [s["errors"] for s in summaries] == [[]] * len(QUALITIES)
    with connect(path) as conn:
        statuses = {r[0] for r in conn.execute("SELECT status FROM sleep_sessions")}
    assert statuses == {"COMPLETE"}


def test_better_nights_score_higher(nights):
    totals = [s["scores"]["total_score"] for s in nights[1]]
    assert all(0 <= t <= 100 for t in totals)
    assert sum(totals[-3:]) / 3 > sum(totals[:3]) / 3 + 10


def test_sleep_is_shorter_than_time_in_bed(nights):
    path, summaries = nights
    with connect(path) as conn:
        in_bed = {r["id"]: r["duration_hours"] for r in conn.execute(
            "SELECT id, duration_hours FROM sleep_sessions")}
    for s in summaries:
        slept = s["features"]["total_sleep_duration_hours"]
        assert slept == pytest.approx(in_bed[s["session_id"]] * s["staging"]["sleep_efficiency"])
        assert 0 < slept < in_bed[s["session_id"]]


def test_running_again_replaces_the_results(nights):
    path, summaries = nights
    again = run_pipeline(summaries[-1]["session_id"], path, notify=False, maintenance=False)
    with connect(path) as conn:
        for table in ("recovery_scores", "night_features"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == len(QUALITIES)
    assert again["errors"] == []


def test_one_failing_step_does_not_stop_the_rest(nights, monkeypatch):
    path, summaries = nights

    def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("pipeline.anomaly.detect_anomaly", broken)
    summary = run_pipeline(summaries[-1]["session_id"], path, notify=False, maintenance=False)
    assert summary["errors"] == ["anomaly: boom"]
    assert summary["report"] and summary["scores"]["total_score"] is not None


def test_night_without_any_sensor_data_gets_no_score(db, add_night):
    session_id = add_night(0)
    summary = run_pipeline(session_id, db, notify=False, maintenance=False)
    assert summary["errors"] == []
    assert summary["scores"]["total_score"] is None
    assert summary["staging"] is None


def test_missing_running_and_short_sessions_are_refused(db, add_night):
    assert "No finished" in run_pipeline(None, db)["errors"][0]
    assert "not found" in run_pipeline(99, db)["errors"][0]
    assert "minimum" in run_pipeline(add_night(0, hours=1.0), db)["errors"][0]


def test_prune_keeps_recent_raw_data(db):
    with connect(db) as conn:
        for days in (0, 400):
            ts = utc_iso(utcnow() - timedelta(days=days))
            conn.execute("INSERT INTO csi_signals (timestamp, node_id, level, shape1, shape2, "
                         "shape3) VALUES (?, 'n', 1, 1, 1, 1)", (ts,))
            conn.execute("INSERT INTO sensor_readings (timestamp, co2_ppm) VALUES (?, 500)", (ts,))
    batch._step_prune(db)
    with connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM csi_signals").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM sensor_readings").fetchone()[0] == 2


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
