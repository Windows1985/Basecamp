"""LD2410C frame parsing and the bed entry/exit state machine."""
from datetime import datetime, timedelta

import pytest

import server.presence as presence
from server.db import connect
from server.presence import PresenceTracker, State, _parse_frame

T0 = datetime(2026, 1, 1, 22)


def frame(status, moving=0, still=0, engineering=False):
    target = bytes([status]) + moving.to_bytes(2, "little") + b"\x32" \
        + still.to_bytes(2, "little") + b"\x3c" + max(moving, still).to_bytes(2, "little")
    extra = bytes(range(22)) if engineering else b""
    payload = bytes([1 if engineering else 2, 0xAA]) + target + extra + b"\x55\x00"
    return (presence.FRAME_HEADER + len(payload).to_bytes(2, "little") + payload
            + presence.FRAME_TAIL)


def test_frame_without_target_means_absent():
    """The status byte was read at the wrong offset, so an empty bed looked occupied."""
    parsed, rest = _parse_frame(frame(0))
    assert parsed[0] == 0 and rest == b""


@pytest.mark.parametrize("engineering", [False, True])
def test_distances(engineering):
    parsed, _ = _parse_frame(frame(3, moving=300, still=120, engineering=engineering))
    assert (parsed[0], parsed[1], parsed[3]) == (3, 300, 120)


def test_frame_split_over_two_reads():
    data = frame(2, still=120)
    parsed, rest = _parse_frame(data[:9])
    assert parsed is None
    assert _parse_frame(rest + data[9:])[0][3] == 120


def test_garbage_and_corrupt_frames_are_skipped():
    corrupt = bytearray(frame(1))
    corrupt[-1] ^= 0xFF
    too_long = presence.FRAME_HEADER + b"\xff\xff"
    data = b"\x00\x13" + bytes(corrupt) + too_long + frame(2, still=77)
    assert _parse_frame(data)[0][3] == 77


@pytest.fixture
def replay(db, monkeypatch):
    """replay([(minutes, present), ...]) feeds a reading every 10 s; returns the tracker."""
    monkeypatch.setattr(presence, "DB_PATH", db)
    monkeypatch.setattr(presence, "to_local", lambda dt: dt)      # tests think in one zone
    started = []

    def run(phases, owns=True):
        tracker = PresenceTracker(owns_sessions=lambda: owns, trigger=started.append)
        now = T0
        for minutes, present in phases:
            for _ in range(int(minutes * 6)):
                tracker.update(now, present)
                now += timedelta(seconds=10)
        tracker.started = started
        return tracker
    return run


def _sessions(db):
    with connect(db) as conn:
        return conn.execute("SELECT * FROM sleep_sessions").fetchall()


def test_night_is_recorded_from_first_presence_to_last(db, replay):
    tracker = replay([(8 * 60, True), (90, False)])
    night, = _sessions(db)
    assert night["bed_entry"] == T0.isoformat()
    # The end is when the bed emptied, not when the absence had lasted long enough
    assert night["bed_exit"] == (T0 + timedelta(hours=8)).isoformat()
    assert tracker.started == [night["id"]]
    assert tracker.state == State.ABSENT


def test_bathroom_trip_does_not_split_the_night(db, replay):
    replay([(3 * 60, True), (5, False), (5 * 60, True), (90, False)])
    night, = _sessions(db)
    assert night["duration_hours"] == pytest.approx(8 + 5 / 60, abs=0.01)


def test_sitting_on_the_bed_briefly_is_no_session(db, replay):
    replay([(3, True), (30, False)])
    assert _sessions(db) == []


def test_sleepmode_owns_the_sessions_when_it_runs(db, replay):
    """Both daemons used to open a session for the same night."""
    tracker = replay([(8 * 60, True), (90, False)], owns=False)
    assert _sessions(db) == [] and tracker.started == []
    with connect(db) as conn:
        events = [r[0] for r in conn.execute("SELECT event_type FROM radar_events ORDER BY id")]
    assert events == ["bed_entry", "bed_exit"]
