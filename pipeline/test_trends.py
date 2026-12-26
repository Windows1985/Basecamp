"""Tests for pipeline/trends.py and how the report uses it. Run: python pipeline/test_trends.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pytest

from pipeline.report import generate_report
from pipeline.trends import _get_direction, build_factor_display, compute_trends
from server.db import connect


@pytest.fixture
def trend(db, add_night):
    """trend(past totals, tonight) -> (persistent factors, stored total_score row)."""
    def run(past, tonight):
        for day, total in enumerate(past):
            add_night(day, total=total)
        session_id = add_night(len(past))
        factors = compute_trends(session_id, {"total_score": tonight}, db)
        with connect(db) as conn:
            row = conn.execute("SELECT * FROM feature_trends WHERE session_id = ? "
                               "AND feature_name = 'total_score'", (session_id,)).fetchone()
        return factors, row
    return run


def test_needs_seven_earlier_nights(trend):
    assert trend([60 + i for i in range(6)], 66) == (None, None)


def test_slope_is_points_per_night(trend):
    factors, row = trend([60 + 2 * i for i in range(8)], 76)
    assert factors is not None
    assert row["slope_7"] == pytest.approx(2.0)


def test_flat_history_is_no_trend(trend):
    factors, row = trend([50] * 8, 50)
    assert factors == []
    assert row["z_score"] is None        # no spread to compare with


def test_steep_rise_is_persistent(trend):
    factors, _ = trend([40 + 5 * i for i in range(8)], 80)
    assert [f["feature_name"] for f in factors] == ["total_score"]
    assert factors[0]["direction"] == "improving"


def test_rise_that_ended_tonight_is_not_persistent(trend):
    """Rising for a week, but tonight far below the average: that trend is over."""
    factors, row = trend([40 + 5 * i for i in range(8)], 20)
    assert row["slope_7"] > 2 and row["z_score"] < -1.5
    assert factors == []


def test_z_score_is_clamped(trend):
    _, row = trend([50 + i * 0.01 for i in range(8)], 1000)
    assert row["z_score"] == 4.0


@pytest.mark.parametrize("feature, slope, direction", [
    ("total_score", 3, "improving"), ("total_score", -3, "declining"),
    ("peak_co2", -25, "improving"), ("peak_co2", 25, "declining"),
])
def test_direction_knows_which_way_is_better(feature, slope, direction):
    assert _get_direction(feature, slope) == direction


def test_description_says_which_way_the_value_moves():
    """'room CO2 declining' used to describe CO2 going up."""
    text = build_factor_display("peak_co2", 25.0)["magnitude_description"]
    assert text == "room CO2 rising ~25 ppm/night over 7 nights"


def _add_trends(db, session_id, slopes):
    with connect(db) as conn:
        conn.executemany(
            "INSERT INTO feature_trends (computed_at, session_id, feature_name, slope_7, "
            "is_persistent) VALUES ('t', ?, ?, ?, 1)",
            [(session_id, name, slope) for name, slope in slopes.items()])


def test_report_without_trends_has_no_trend_section(db, add_night):
    assert "Trends:" not in generate_report(add_night(0, total=72), db, send=False)


def test_report_shows_the_two_strongest_trends(db, add_night):
    session_id = add_night(0, total=65)
    _add_trends(db, session_id, {
        "total_score": 5.0, "peak_co2": 30.0, "architecture_score": 3.5,
        "deep_sleep_proportion": -0.028})
    section = generate_report(session_id, db, send=False).split("Trends:")[1]
    lines = [line for line in section.splitlines() if "/night" in line]
    assert len(lines) == 2
    # 4 times its threshold; peak_co2 has the larger number but only 1.5 times
    assert "deep sleep" in lines[0].lower()
    assert "recovery score" in lines[1].lower()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
