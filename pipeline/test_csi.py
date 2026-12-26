"""CSI: from raw packets to breathing rate and movement, on synthetic nights with known answers."""
import numpy as np
import pytest

from pipeline.csi import _fuse_nodes, _process_node, extract_csi_features
from pipeline.csi_signal import (
    N_SUBCARRIERS,
    SIGNAL_NAMES,
    USED_SUBCARRIERS,
    downsample,
    packet_signals,
)
from pipeline.csi_synthetic import generate_synthetic_csi
from server.config import MOVEMENT_THRESHOLD_HIGH, MOVEMENT_THRESHOLD_LOW
from server.db import connect
from server.timeutil import from_unix, parse_ts, to_unix


def signals(seconds, bpm, seed=1, gain_error=0.0, **kwargs):
    """20 Hz signals of a synthetic recording; gain_error in dB on the reported gain."""
    csi, truth = generate_synthetic_csi(seconds, bpm, rng_seed=seed, **kwargs)
    error = np.random.default_rng(seed).normal(0, gain_error, len(csi))
    return downsample(packet_signals(csi, truth["gain_db"] + error), 5)


def windows(values):
    return _process_node(np.arange(len(values)) / 20, values, 0.0)


# ── One packet ───────────────────────────────────────────────────────────────

def test_empty_subcarriers_are_left_out():
    """The ESP32 stores 0..31, -32..-1: the guard band is in the middle, not at the ends."""
    assert not set(range(27, 38)) & set(USED_SUBCARRIERS)
    assert 0 not in USED_SUBCARRIERS and len(USED_SUBCARRIERS) == 47
    assert {2, 26, 38, 63} <= set(USED_SUBCARRIERS)


def test_receiver_gain_does_not_reach_the_signals():
    rng = np.random.default_rng(0)
    csi = rng.normal(size=N_SUBCARRIERS) + 1j * rng.normal(size=N_SUBCARRIERS)
    quiet, loud = packet_signals(csi, 30.0), packet_signals(csi * 10 ** (6 / 20), 36.0)
    assert np.allclose(quiet, loud)


def test_empty_packet_gives_no_number():
    assert np.isnan(packet_signals(np.zeros(N_SUBCARRIERS))).all()


# ── Breathing ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("gain_error", [0.0, 1.0], ids=["exact gain", "gain 1 dB off"])
@pytest.mark.parametrize("bpm", [10, 14, 20])
def test_breathing_rate_is_recovered(bpm, gain_error):
    found = [f["breathing_rate_bpm"] for f in
             windows(signals(120, bpm, seed=bpm, gain_error=gain_error)).values()]
    assert len(found) == 4
    assert found == pytest.approx([bpm] * 4, abs=1.0)


def test_noisy_node_does_not_spoil_a_good_one():
    fused = _fuse_nodes({
        "good": windows(signals(60, 16, seed=1)),
        "noisy": windows(signals(60, 16, seed=2, snr_db=-10)),
    })
    assert [f["breathing_rate_bpm"] for f in fused.values()] == pytest.approx([16, 16], abs=1.0)


# ── Movement ─────────────────────────────────────────────────────────────────

def test_movement_stands_out_from_still_sleep():
    result = windows(signals(150, 14, movement_events=[40.0, 100.0], movement_duration_seconds=10))
    power = [result[w]["movement_power"] for w in range(5)]
    assert min(power[1], power[3]) > MOVEMENT_THRESHOLD_HIGH
    assert max(power[0], power[2], power[4]) < MOVEMENT_THRESHOLD_LOW


# ── From the database to the database ────────────────────────────────────────

def _store(db, session_id):
    with connect(db) as conn:
        entry = to_unix(parse_ts(conn.execute(
            "SELECT bed_entry FROM sleep_sessions WHERE id = ?", (session_id,)).fetchone()[0]))
        for seed, node in enumerate(["node_1", "node_2"]):
            conn.executemany(
                f"INSERT INTO csi_signals (timestamp, node_id, {', '.join(SIGNAL_NAMES)}) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(from_unix(entry + i / 20).isoformat(), node, *row)
                 for i, row in enumerate(signals(90, 15, seed=seed).tolist())])


def _session(db):
    with connect(db) as conn:
        return conn.execute(
            "INSERT INTO sleep_sessions (bed_entry, bed_exit, duration_hours) "
            "VALUES ('2024-01-15T22:00:00', '2024-01-16T06:00:00', 8)").lastrowid


def test_stored_signals_become_readings(db):
    session_id = _session(db)
    _store(db, session_id)
    assert len(extract_csi_features(session_id, db)) == 3
    with connect(db) as conn:
        rows = conn.execute("SELECT node_id, breathing_rate FROM csi_readings").fetchall()
    assert sorted({r["node_id"] for r in rows}) == ["fused", "node_1", "node_2"]
    assert [r["breathing_rate"] for r in rows] == pytest.approx([15] * 9, abs=1.0)
