"""Scores, attribution, anomalies and insights on hand-made features."""
import numpy as np
import pytest

from pipeline.anomaly import detect_anomaly
from pipeline.attribution import generate_attribution
from pipeline.features import _environment_features
from pipeline.insights import compute_insights
from pipeline.score import calculate_recovery_score
from server.config import INSIGHTS_MIN_NIGHTS
from server.db import connect

GOOD = {
    "deep_sleep_proportion": 0.22, "rem_proportion": 0.25, "sleep_efficiency": 0.93,
    "total_sleep_duration_hours": 7.8, "awakening_count": 1, "sleep_onset_latency_minutes": 12,
    "breathing_regularity": 0.8, "apnea_count": 0, "snoring_duration_minutes": 3,
    "peak_co2": 750, "peak_co2_time": "2026-01-02T03:00:00", "temperature_optimality": 0.95,
    "mean_temperature": 19.0, "voc_peak": 110, "light_intrusion_events": 0,
    "csi_low_confidence_pct": 5.0,
}


def score(db, session_id, **changes):
    return calculate_recovery_score({**GOOD, **changes}, session_id, db)


def test_good_night_scores_high(db, add_night):
    assert score(db, add_night(0))["total_score"] > 90


def test_unmeasured_value_neither_costs_nor_earns_points(db, add_night):
    night = add_night(0)
    full = score(db, night)["environment_score"]
    assert score(db, night, peak_co2=None)["environment_score"] == pytest.approx(full, abs=5)
    assert score(db, night, peak_co2=2500)["environment_score"] < full - 30


def test_mostly_unmeasured_night_has_no_total(db, add_night):
    only_room = {k: None for k in GOOD if k not in (
        "peak_co2", "temperature_optimality", "voc_peak", "light_intrusion_events")}
    result = score(db, add_night(0), **only_room)
    assert result["total_score"] is None and result["architecture_score"] is None
    assert result["environment_score"] > 90


def attribution(db, night, **changes):
    features = {**GOOD, **changes}
    scores = calculate_recovery_score(features, night, db)
    return generate_attribution(night, features, scores, db)


def test_good_values_are_positives_and_bad_ones_negatives(db, add_night):
    """'CO2 peaked at 2000ppm' could be listed as a positive."""
    positives, negatives, _ = attribution(
        db, add_night(0), peak_co2=2000, deep_sleep_proportion=0.05)
    assert "Deep sleep was low at 5% of sleep (target: 20%)" == negatives[0]
    assert any("CO2 peaked at 2000ppm" in text for text in negatives)
    assert not any("CO2" in text or "Deep" in text for text in positives)


@pytest.mark.parametrize("within_target, bad", [
    ({"peak_co2": 999}, {"peak_co2": 1100}),
    ({"temperature": 20.0}, {"temperature": 22.0}),
    ({"temperature": 18.0}, {"temperature": 16.0}),
    ({"sleep_onset_latency_minutes": 19}, {"sleep_onset_latency_minutes": 45}),
    ({"total_sleep_duration_hours": 7.5}, {"total_sleep_duration_hours": 4.5}),
    ({"rem_proportion": 0.25}, {"rem_proportion": 0.05}),
])
def test_a_value_within_its_stated_target_never_hurts(db, add_night, within_target, bad):
    night = add_night(0)

    def negatives(change):
        change = dict(change)
        if "temperature" in change:
            rows = [{"timestamp": "2026-01-02T03:00:00", "temperature": change.pop("temperature"),
                     "humidity": 50.0, "co2_ppm": 750, "voc_index": 100, "light_lux": 0.0,
                     "max_lux": 0.0}]
            measured = _environment_features(rows, "2026-01-01T22:00:00", "2026-01-02T06:00:00")
            change = {k: measured[k] for k in ("mean_temperature", "temperature_optimality")}
        features = {**GOOD, **change}
        scores = calculate_recovery_score(features, night, db)
        return [t for t in generate_attribution(night, features, scores, db)[1] if "target" in t]

    assert not negatives(within_target)
    assert negatives(bad)


def test_attribution_only_mentions_what_was_measured(db, add_night):
    night = add_night(0)
    attribution(db, night, peak_co2=None, apnea_count=None)
    with connect(db) as conn:
        keys = {r[0] for r in conn.execute("SELECT feature_key FROM shap_values")}
    assert "co2" not in keys and "apnea" not in keys and "deep" in keys


def test_points_add_up_to_the_score(db, add_night):
    """Each factor's points are its share of the distance from a 75-point night."""
    night = add_night(0)
    scores = score(db, night, peak_co2=1400, awakening_count=4)
    generate_attribution(night, {**GOOD, "peak_co2": 1400, "awakening_count": 4}, scores, db)
    with connect(db) as conn:
        points = conn.execute("SELECT SUM(shap_value) FROM shap_values").fetchone()[0]
    assert 75 + points == pytest.approx(scores["total_score"], abs=0.1)


# --- Anomalies --------------------------------------------------------------

def test_anomaly_needs_seven_earlier_nights(db, add_night):
    for day in range(6):
        add_night(day, total=70)
    assert detect_anomaly(add_night(6, total=20), db) == (None, None)


def test_unusual_night_is_flagged_and_described(db, add_night):
    for day in range(10):
        add_night(day, total=70 + day % 3)
    unusual, text = detect_anomaly(add_night(10, total=30), db)
    assert unusual and "overall recovery score (30) is far lower than your typical 71" in text


def test_small_change_after_identical_nights_is_normal(db, add_night):
    """The spread of identical nights is zero, which made two points look extreme."""
    for day in range(10):
        add_night(day, total=70)
    assert detect_anomaly(add_night(10, total=72), db)[0] is False


def test_forest_joins_in_after_sixty_nights(db, add_night):
    rng = np.random.default_rng(1)
    for day in range(65):
        add_night(day, total=float(rng.normal(70, 5)))
    assert detect_anomaly(add_night(65, total=70), db)[0] is False
    assert detect_anomaly(add_night(66, total=20), db)[0] is True


# --- Insights ---------------------------------------------------------------

def _nights_with_stress(db, add_night, effect):
    rng = np.random.default_rng(3)
    for day in range(INSIGHTS_MIN_NIGHTS + 10):
        stress = int(rng.integers(1, 11))
        night = add_night(day, total=float(80 - effect * stress + rng.normal(0, 3)))
        with connect(db) as conn:
            conn.execute("INSERT INTO evening_log (timestamp, date, session_id, stress) "
                         "VALUES ('t', ?, ?, ?)", (f"night {day}", night, stress))


def test_real_association_is_found(db, add_night):
    _nights_with_stress(db, add_night, effect=4)
    finding = compute_insights(db)["findings"][0]
    assert (finding["factor"], finding["outcome"]) == ("stress", "recovery score")
    assert finding["correlation"] < -0.8


def test_noise_is_not_reported(db, add_night):
    _nights_with_stress(db, add_night, effect=0)
    assert compute_insights(db)["findings"] == []


def test_insights_wait_for_enough_nights(db, add_night):
    add_night(0, total=70)
    result = compute_insights(db)
    assert (result["nights"], result["findings"]) == (1, [])
    assert result["nights_needed"] == INSIGHTS_MIN_NIGHTS
