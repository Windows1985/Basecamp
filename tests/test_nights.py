"""Sleep-mode nights that used to be lost or cut wrongly."""
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest

from server import sleepmode
from server.db import connect
from server.sleepmode import SleepModeDaemon, SleepState

EVENING = datetime(2026, 1, 1, 22, 30)


class Clock:
    def __init__(self, start):
        self.time, self.mono = start, 1000.0

    def monotonic(self):
        return self.mono

    def now(self):
        return self.time

    utcnow = now

    def advance(self, seconds):
        self.time += timedelta(seconds=seconds)
        self.mono += seconds


@pytest.fixture
def house(db, monkeypatch):
    """A daemon plus helpers to let time pass with somebody in bed or not."""
    monkeypatch.setattr(sleepmode, "MOCK_HARDWARE", False)

    class House:
        clock = Clock(EVENING)
        batches = []

        def start(self):
            self.daemon = SleepModeDaemon(db, mock_hardware=True, clock=self.clock,
                                          mock_auto_yes=False, mock_auto_exit=False)
            self.daemon._spawn_batch = self._spawn
            self.daemon.setup()
            return self.daemon

        def _spawn(self, session_id):
            self.batches.append(session_id)
            return MagicMock(poll=lambda: None)

        def radar(self, present):
            with connect(db) as conn:
                conn.execute(
                    "INSERT INTO radar_events (timestamp, event_type, presence) "
                    "VALUES (?, 'reading', ?)", (self.clock.time.isoformat(), int(present)))

        def spend(self, minutes, present, tick=True):
            """present None: the radar is silent."""
            for _ in range(int(minutes * 2)):
                self.clock.advance(30)
                if present is not None:
                    self.radar(present)
                if tick:
                    self.daemon.tick()

        def session(self):
            with connect(db) as conn:
                return conn.execute(
                    "SELECT * FROM sleep_sessions ORDER BY id DESC LIMIT 1").fetchone()

        def go_to_bed(self):
            self.start()
            self.spend(4, True)
            assert self.daemon.state == SleepState.BEDTIME_PROMPT
            self.daemon._screen.simulate_action("yes")
            self.daemon.tick()
            assert self.daemon.state == SleepState.RECORDING

    house = House()
    house.clock, house.batches = Clock(EVENING), []
    return house


def _time(text):
    return datetime.fromisoformat(text)


def test_exit_is_when_the_bed_emptied(house):
    house.go_to_bed()
    house.spend(8 * 60, True)
    left = house.clock.time
    house.spend(60, False)
    assert abs(_time(house.session()["bed_exit"]) - left) <= timedelta(minutes=1)
    assert house.batches == [house.session()["id"]]


def test_unanswered_prompt_counts_from_lying_down(house):
    house.start()
    house.spend(4, True)
    prompt = house.clock.time
    house.spend(45, True)
    assert house.daemon.state == SleepState.RECORDING
    assert _time(house.session()["bed_entry"]) - prompt < timedelta(minutes=1)


def test_silent_radar_does_not_end_the_night(house):
    house.go_to_bed()
    house.spend(5 * 60, True)
    house.spend(3 * 60, None)
    assert house.daemon.state == SleepState.RECORDING


def test_reboot_in_the_night_resumes_the_session(house):
    house.go_to_bed()
    first = house.session()["id"]
    house.spend(3 * 60, True)
    house.clock.advance(120)
    house.start()
    assert house.daemon.state == SleepState.RECORDING
    house.spend(4 * 60, True)
    house.spend(60, False)
    assert house.session()["id"] == first
    assert house.session()["duration_hours"] == pytest.approx(7.05, abs=0.1)


def test_night_that_ended_during_an_outage_is_closed_and_analysed(house):
    house.go_to_bed()
    house.spend(8 * 60, True)
    left = house.clock.time
    house.spend(3 * 60, False, tick=False)
    house.start()
    night = house.session()
    assert abs(_time(night["bed_exit"]) - left) <= timedelta(minutes=1)
    assert house.batches == [night["id"]]


def test_failed_pipeline_is_marked_and_does_not_block_the_next(house, monkeypatch):
    pushed = []
    monkeypatch.setattr(sleepmode.notify, "push", lambda *args, **kwargs: pushed.append(args))
    house.go_to_bed()
    house.spend(8 * 60, True)
    house.spend(60, False)
    house.daemon._batch_proc = MagicMock(poll=lambda: 1)
    house.daemon.tick()
    assert house.session()["status"] == "FAILED"
    assert len(pushed) == 1
    assert house.daemon._batch_proc is None
