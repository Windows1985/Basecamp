"""
Sleep mode state machine daemon — central conductor for Basecamp.

Owns the sleep sessions: decides from the radar when a night starts and ends,
drives the touchscreen, the button and the glow LED, and starts the morning
pipeline. Four states:

  IDLE → BEDTIME_PROMPT → RECORDING → MORNING → (back to IDLE)

A recovery pass on startup handles sessions left mid-flight by a crash or reboot.
"""
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from enum import Enum

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pipeline.attribution import load_factors
from server import notify
from server.config import (
    AUTO_RECORD_MINUTES,
    BEDTIME_PROMPT_TIMEOUT_MINUTES,
    BEDTIME_SNOOZE_MINUTES,
    BEDTIME_WINDOW_END,
    BEDTIME_WINDOW_START,
    BUTTON_PIN,
    DB_PATH,
    HEARTBEAT_STALE_SECONDS,
    MAX_SESSION_HOURS,
    MIN_SLEEP_HOURS,
    MOCK_HARDWARE,
    PRESENCE_ARM_MINUTES,
    ROOT_DIR,
    WAKE_ABSENCE_MINUTES,
    WAKE_EARLIEST_HOUR,
)
from server.daemon import Heartbeat, on_shutdown, setup_logging
from server.db import connect, init_db
from server.glow import GlowLED
from server.screen import AutoWake, BasecampScreen
from server.sessions import absence_started, last_radar, link_evening_log
from server.timeutil import parse_ts, utcnow

try:
    import RPi.GPIO as GPIO
except ImportError:
    GPIO = None

log = setup_logging("sleepmode")

RADAR_FRESH_SECONDS = 30      # older readings say nothing about right now
DROPOUT_SECONDS = 10          # an absence shorter than this is radar noise
ABANDON_MINUTES = 120         # an empty bed this long ends the night at any hour
MORNING_TIMEOUT_MINUTES = 30
LONG_PRESS_IDLE_S = 3.0
LONG_PRESS_RECORDING_S = 5.0
POLL_SECONDS = 0.05           # touch and button; the state machine runs at 1 Hz


class _RealClock:
    """Wall-clock and monotonic time. Injectable for testing."""

    def monotonic(self):
        return time.monotonic()

    def now(self):
        return datetime.now()

    def utcnow(self):
        return utcnow()


class SleepState(Enum):
    IDLE = "IDLE"
    BEDTIME_PROMPT = "BEDTIME_PROMPT"
    RECORDING = "RECORDING"
    MORNING = "MORNING"


class SleepModeDaemon:
    """
    State machine that drives the Basecamp sleep lifecycle.

    Parameters
    ----------
    db_path         : path to the SQLite database
    mock_hardware   : override MOCK_HARDWARE flag (None = use config value)
    clock           : injectable _RealClock-compatible object (for testing)
    mock_auto_yes   : in mock mode, press YES after 10 s in BEDTIME_PROMPT
    mock_auto_exit  : in mock mode, leave the bed after 30 s in RECORDING
    """

    def __init__(self, db_path=DB_PATH, mock_hardware=None, clock=None,
                 mock_auto_yes=True, mock_auto_exit=True):
        self.db_path = db_path
        self.mock_hw = MOCK_HARDWARE if mock_hardware is None else mock_hardware
        self._clock = clock or _RealClock()
        self._mock_auto_yes = mock_auto_yes
        self._mock_auto_exit = mock_auto_exit

        self.state = SleepState.IDLE
        self._entered_state_mono = self._clock.monotonic()
        self._running = True

        # IDLE
        self._presence_start_mono = None     # start of continuous presence
        self._snooze_until_mono = None       # NOT YET was pressed
        # BEDTIME_PROMPT
        self._bedtime_presence_start = None
        self._prompt_mock_done = False
        # RECORDING
        self._session_id = None
        self._bed_entry_mono = None
        self._bed_entry_dt = None            # UTC ISO string
        self._absence_start_mono = None
        self._exit_mock_done = False
        self._radar_silent = False
        # MORNING
        self._bed_exit_dt = None
        self._sleep_duration = 0.0
        self._morning_mock_done = False

        # Morning pipeline: one night at a time, the rest wait
        self._batch_proc = None
        self._batch_session = None
        self._batch_queue = []

        # Hardware, created in setup()
        self._screen = None
        self._wake = None
        self._glow = None
        self._heartbeat = None
        self._button_ready = False
        self._button_down_since = None
        self._button_handled = False
        self._stale_services = set()

    # ------------------------------------------------------------------
    # Setup / teardown
    # ------------------------------------------------------------------

    def setup(self):
        init_db(self.db_path)
        self._screen = BasecampScreen(mock=self.mock_hw, db_path=self.db_path)
        self._wake = AutoWake(self._screen)
        self._glow = GlowLED(mock=self.mock_hw)
        self._setup_button()
        self._heartbeat = Heartbeat("sleepmode", self.db_path)
        self._heartbeat.ready()
        self.recover_unfinished_sessions()
        self._save_state()

    def _setup_button(self):
        if self.mock_hw or GPIO is None:
            return
        try:
            GPIO.setmode(GPIO.BCM)
            GPIO.setup(BUTTON_PIN, GPIO.IN, pull_up_down=GPIO.PUD_UP)
            self._button_ready = True
        except Exception as e:
            log.error(f"Button setup failed: {e}")

    def _cleanup(self):
        for part in (self._glow, self._screen):
            if part:
                part.cleanup()
        if self._button_ready:
            GPIO.cleanup(BUTTON_PIN)

    def stop(self):
        self._running = False

    def _save_state(self):
        try:
            with connect(self.db_path) as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO daemon_state (id, state, updated_at) VALUES (1, ?, ?)",
                    (self.state.value, time.time()),
                )
        except Exception as e:
            log.warning(f"State persist failed: {e}")

    def _transition_to(self, new_state):
        log.info(f"State: {self.state.value} → {new_state.value}")
        self.state = new_state
        self._entered_state_mono = self._clock.monotonic()
        self._save_state()

    # ------------------------------------------------------------------
    # Inputs
    # ------------------------------------------------------------------

    def _presence(self):
        """True or False from the radar, or None if it has not reported lately."""
        now = self._clock.utcnow()
        try:
            with connect(self.db_path) as conn:
                newest = last_radar(
                    conn, (now - timedelta(seconds=RADAR_FRESH_SECONDS)).isoformat())
                if newest is None or newest[1]:
                    return newest and True
                return last_radar(
                    conn, (now - timedelta(seconds=DROPOUT_SECONDS)).isoformat(),
                    present_only=True) is not None
        except Exception as e:
            log.warning(f"Presence query failed: {e}")
            return None

    def _in_bedtime_window(self):
        hour = self._clock.now().hour
        if BEDTIME_WINDOW_START < BEDTIME_WINDOW_END:
            return BEDTIME_WINDOW_START <= hour < BEDTIME_WINDOW_END
        return hour >= BEDTIME_WINDOW_START or hour < BEDTIME_WINDOW_END

    def poll_inputs(self):
        """Handle touch and button. Cheap; called about 20 times a second."""
        self._poll_button()
        action = self._screen.get_pending_action()
        # The prompt's timeout is decided in _tick_bedtime_prompt, which also knows
        # whether somebody is lying in bed
        if action and action != "timeout":
            self._on_action(action)

    def _on_action(self, action):
        if self.state == SleepState.BEDTIME_PROMPT:
            if action == "yes":
                self._start_recording()
            elif action == "not_yet":
                self._on_not_yet_pressed()
        elif self.state == SleepState.MORNING:
            if self._wake.state != AutoWake.AWAKE:     # first tap only lights the screen
                self._light_up()
                self._show_morning()
            elif action == "log":
                self._light_up()
                self._screen.show_details()
            elif action == "dismiss":
                self._dismiss_morning()
        elif self.state == SleepState.IDLE:
            self._light_up()
            self._screen.show_idle()

    def _light_up(self):
        self._wake.tap()
        self._glow.wake()

    def _poll_button(self):
        if not self._button_ready:
            return
        now = self._clock.monotonic()
        if GPIO.input(BUTTON_PIN) == GPIO.LOW:      # active low, pulled up
            if self._button_down_since is None:
                self._button_down_since = now
                self._button_handled = False
            held = now - self._button_down_since
            if not self._button_handled and self._on_button_held(held):
                self._button_handled = True
        elif self._button_down_since is not None:
            held = now - self._button_down_since
            self._button_down_since = None
            if not self._button_handled and 0.03 <= held < LONG_PRESS_IDLE_S:
                self._on_button_short()

    def _on_button_held(self, held):
        """True once the press has done something."""
        if self.state == SleepState.IDLE and held >= LONG_PRESS_IDLE_S:
            log.info("Button: long press → bedtime prompt")
            self._enter_bedtime_prompt()
            return True
        if self.state == SleepState.RECORDING and held >= LONG_PRESS_RECORDING_S:
            log.info("Button: long press → end recording")
            self._end_session(self._clock.utcnow())
            return True
        return False

    def _on_button_short(self):
        if self.state == SleepState.BEDTIME_PROMPT:
            self._start_recording()
        elif self.state == SleepState.MORNING:
            self._on_action("dismiss")
        elif self.state == SleepState.IDLE:
            self._on_action("tap")

    # ------------------------------------------------------------------
    # Main tick
    # ------------------------------------------------------------------

    def tick(self):
        """Process one cycle of the state machine. Called once per second."""
        now_mono = self._clock.monotonic()
        self._heartbeat.beat(self.state.value)
        self.poll_inputs()
        self._poll_batch()

        present = self._presence()
        if self.state == SleepState.IDLE:
            self._tick_idle(present, now_mono)
        elif self.state == SleepState.BEDTIME_PROMPT:
            self._tick_bedtime_prompt(present, now_mono)
        elif self.state == SleepState.RECORDING:
            self._tick_recording(present, now_mono)
        elif self.state == SleepState.MORNING:
            self._tick_morning(now_mono)

        if self.state in (SleepState.IDLE, SleepState.MORNING):
            was_awake = self._wake.state == AutoWake.AWAKE
            self._wake.tick()
            if was_awake and self._wake.state != AutoWake.AWAKE:
                self._glow.off()
        self._screen.tick()

    # ------------------------------------------------------------------
    # STATE: IDLE
    # ------------------------------------------------------------------

    def _tick_idle(self, present, now_mono):
        if self._snooze_until_mono and now_mono < self._snooze_until_mono:
            return
        if present is None:
            return   # a silent radar neither starts nor resets the timer
        if not present or not self._in_bedtime_window():
            self._presence_start_mono = None
        elif self._presence_start_mono is None:
            self._presence_start_mono = now_mono
        elif now_mono - self._presence_start_mono >= PRESENCE_ARM_MINUTES * 60:
            log.info("Sustained presence at bedtime")
            self._enter_bedtime_prompt()

    # ------------------------------------------------------------------
    # STATE: BEDTIME_PROMPT
    # ------------------------------------------------------------------

    def _enter_bedtime_prompt(self):
        self._presence_start_mono = None
        self._bedtime_presence_start = None
        self._prompt_mock_done = False
        self._glow.off()
        self._screen.turn_on()
        self._screen.show_bedtime_prompt()
        self._transition_to(SleepState.BEDTIME_PROMPT)

    def _tick_bedtime_prompt(self, present, now_mono):
        elapsed = now_mono - self._entered_state_mono

        if self.mock_hw and self._mock_auto_yes:
            if elapsed >= 10 and not self._prompt_mock_done:
                self._prompt_mock_done = True
                log.info("[MOCK] Simulating YES press")
                self._screen.simulate_action("yes")
            return

        if present:
            if self._bedtime_presence_start is None:
                self._bedtime_presence_start = now_mono
            elif now_mono - self._bedtime_presence_start >= AUTO_RECORD_MINUTES * 60:
                log.info(f"In bed for {AUTO_RECORD_MINUTES} min without an answer → recording")
                self._start_recording(since_mono=self._bedtime_presence_start)
                return
        elif present is False:
            self._bedtime_presence_start = None

        if (self._bedtime_presence_start is None
                and elapsed >= BEDTIME_PROMPT_TIMEOUT_MINUTES * 60):
            log.info("Prompt timed out with nobody there")
            self._go_idle()

    def _on_not_yet_pressed(self):
        log.info(f"NOT YET — snoozing {BEDTIME_SNOOZE_MINUTES} minutes")
        self._snooze_until_mono = self._clock.monotonic() + BEDTIME_SNOOZE_MINUTES * 60
        self._go_idle()

    def _go_idle(self):
        """Dark screen, no session."""
        self._screen.turn_off()
        self._glow.off()
        self._wake = AutoWake(self._screen)
        self._session_id = None
        self._bed_entry_dt = None
        self._bed_entry_mono = None
        self._absence_start_mono = None
        self._transition_to(SleepState.IDLE)

    # ------------------------------------------------------------------
    # STATE: RECORDING
    # ------------------------------------------------------------------

    def _start_recording(self, since_mono=None):
        """Open a session, back-dated to since_mono if given."""
        now_mono = self._clock.monotonic()
        entry_mono = now_mono if since_mono is None else since_mono
        entry = (self._clock.utcnow() - timedelta(seconds=now_mono - entry_mono)).isoformat()
        try:
            with connect(self.db_path) as conn:
                self._session_id = conn.execute(
                    "INSERT INTO sleep_sessions (bed_entry, status, created_at) "
                    "VALUES (?, 'RECORDING', ?)", (entry, time.time()),
                ).lastrowid
                link_evening_log(conn, self._session_id, entry)
        except Exception as e:
            # Stay in the prompt, so the next tick or tap tries again
            log.error(f"Could not open a session: {e}")
            return
        log.info(f"Recording session {self._session_id} from {entry} UTC")
        self._enter_recording(entry, entry_mono)

    def _enter_recording(self, entry, entry_mono):
        self._bed_entry_dt = entry
        self._bed_entry_mono = entry_mono
        self._absence_start_mono = None
        self._exit_mock_done = False
        self._radar_silent = False
        self._wake.sleep_start()
        self._glow.sleep()
        self._transition_to(SleepState.RECORDING)

    def _tick_recording(self, present, now_mono):
        if (self.mock_hw and self._mock_auto_exit and not self._exit_mock_done
                and now_mono - self._entered_state_mono >= 30):
            self._exit_mock_done = True
            log.info("[MOCK] Simulating bed exit")
            self._end_session(self._clock.utcnow(), force=True)
            return

        if (present is None) != self._radar_silent:
            self._radar_silent = present is None
            log.warning("Radar stopped reporting; hold the button for 5 s to end the night"
                        if self._radar_silent else "Radar is reporting again")

        if now_mono - self._bed_entry_mono >= MAX_SESSION_HOURS * 3600:
            log.warning(f"Session is {MAX_SESSION_HOURS} h old → closing it")
            self._close_from_radar(self._session_id, self._bed_entry_dt)
            return

        if present:
            self._absence_start_mono = None
        elif present is False:
            if self._absence_start_mono is None:
                self._absence_start_mono = now_mono
            if self._bed_left_for_good(now_mono):
                absent = now_mono - self._absence_start_mono
                self._end_session(self._clock.utcnow() - timedelta(seconds=absent))

    def _bed_left_for_good(self, now_mono):
        absent_minutes = (now_mono - self._absence_start_mono) / 60
        slept_hours = (self._absence_start_mono - self._bed_entry_mono) / 3600
        return absent_minutes >= ABANDON_MINUTES or (
            absent_minutes >= WAKE_ABSENCE_MINUTES
            and self._clock.now().hour >= WAKE_EARLIEST_HOUR
            and slept_hours >= MIN_SLEEP_HOURS
        )

    def _close_session(self, session_id, bed_entry, bed_exit, force=False):
        """
        Write the end of a session. Returns True if it is long enough to analyse.

        bed_entry and bed_exit may be ISO strings or datetimes, UTC.
        """
        hours = max(0.0, (parse_ts(bed_exit) - parse_ts(bed_entry)).total_seconds() / 3600)
        keep = force or hours >= MIN_SLEEP_HOURS
        with connect(self.db_path) as conn:
            conn.execute(
                "UPDATE sleep_sessions SET bed_exit=?, duration_hours=?, status=? WHERE id=?",
                (parse_ts(bed_exit).isoformat(), round(hours, 4),
                 "PROCESSING" if keep else "FAILED", session_id),
            )
            link_evening_log(conn, session_id, bed_entry)
        log.info(f"Session {session_id} closed after {hours:.2f}h"
                 + ("" if keep else f"; under {MIN_SLEEP_HOURS}h, not analysed"))
        self._sleep_duration = hours
        return keep

    def _end_session(self, bed_exit, force=False):
        """Close the running session at bed_exit (UTC) and show the morning screen."""
        try:
            keep = self._close_session(self._session_id, self._bed_entry_dt, bed_exit, force)
        except Exception as e:
            log.error(f"Could not close session {self._session_id}, retrying: {e}")
            return
        if not keep:
            self._go_idle()
            return
        self._bed_exit_dt = bed_exit.isoformat()
        self._morning_mock_done = False
        self._queue_batch(self._session_id, first=True)
        self._transition_to(SleepState.MORNING)
        self._glow.set_score(None)
        self._wake.bed_exit()
        self._show_morning()

    # ------------------------------------------------------------------
    # STATE: MORNING
    # ------------------------------------------------------------------

    def _morning_data(self):
        """Everything the morning screen shows, from the database."""
        data = {"score": None, "bed_entry": self._bed_entry_dt, "bed_exit": self._bed_exit_dt,
                "duration_hours": self._sleep_duration}
        if self._batch_running(self._session_id):
            return data
        data["message"] = "No score for this night"
        with connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM latest_scores WHERE session_id=?", (self._session_id,)).fetchone()
            if row:
                positives, negatives = load_factors(conn, self._session_id)
                data.update(
                    score=row["total_score"],
                    architecture_score=row["architecture_score"],
                    continuity_score=row["continuity_score"],
                    breathing_score=row["breathing_score"],
                    environment_score=row["environment_score"],
                    positive_factors=positives, negative_factors=negatives,
                )
        return data

    def _show_morning(self):
        try:
            self._screen.show_morning(self._morning_data())
        except Exception as e:
            log.error(f"Morning screen failed: {e}")

    def _tick_morning(self, now_mono):
        elapsed = now_mono - self._entered_state_mono
        if self.mock_hw and elapsed >= 5 and not self._morning_mock_done:
            self._morning_mock_done = True
            log.info("[MOCK] Simulating morning dismiss")
            self._light_up()
            self._screen.simulate_action("dismiss")
        if elapsed >= MORNING_TIMEOUT_MINUTES * 60:
            self._dismiss_morning()

    def _dismiss_morning(self):
        self._go_idle()

    # ------------------------------------------------------------------
    # Morning pipeline
    # ------------------------------------------------------------------

    def _spawn_batch(self, session_id):
        return subprocess.Popen(
            [sys.executable, os.path.join("pipeline", "batch.py"),
             "--session", str(session_id), "--db", os.path.abspath(self.db_path)],
            cwd=ROOT_DIR,
        )

    def _queue_batch(self, session_id, first=False):
        self._batch_queue.insert(0 if first else len(self._batch_queue), session_id)
        self._poll_batch()

    def _batch_running(self, session_id):
        return session_id in self._batch_queue or (
            self._batch_proc is not None and self._batch_session == session_id)

    def _poll_batch(self):
        """Collect a finished pipeline run and start the next one."""
        if self._batch_proc is not None:
            code = self._batch_proc.poll()
            if code is None:
                return
            self._batch_proc = None
            if code == 0:
                self._on_batch_complete()
            else:
                self._on_batch_failed(code)
        if self._batch_queue:
            self._batch_session = self._batch_queue.pop(0)
            try:
                self._batch_proc = self._spawn_batch(self._batch_session)
                log.info(f"Pipeline started for session {self._batch_session}")
            except Exception as e:
                self._on_batch_failed(e)

    def _on_batch_complete(self):
        """The pipeline stored a result; it sets the session status itself."""
        if self.state != SleepState.MORNING or self._batch_running(self._session_id):
            return
        data = self._morning_data()
        log.info(f"Pipeline complete, score {data['score']}")
        self._glow.set_score(data["score"])
        self._light_up()          # restarts the screen timeout, so there is time to look
        self._screen.show_morning(data)

    def _on_batch_failed(self, reason):
        log.error(f"Pipeline failed for session {self._batch_session}: {reason}")
        try:
            with connect(self.db_path) as conn:
                conn.execute("UPDATE sleep_sessions SET status='FAILED' WHERE id=?",
                             (self._batch_session,))
        except Exception as e:
            log.error(f"Failed to set status=FAILED: {e}")
        notify.push("Basecamp: night not analysed",
                    f"The morning pipeline failed for session {self._batch_session}. "
                    "See logs/ on the Pi.", tags=["warning"])
        if self.state == SleepState.MORNING and self._batch_session == self._session_id:
            self._show_morning()

    # ------------------------------------------------------------------
    # RECOVERY — once, on startup
    # ------------------------------------------------------------------

    def recover_unfinished_sessions(self):
        """
        Deal with sessions a crash or reboot left behind.

        The newest open one is resumed if the sleeper may still be in bed. Any other
        is closed where the radar last saw somebody, and analysed if long enough.
        """
        try:
            with connect(self.db_path) as conn:
                rows = conn.execute(
                    "SELECT id, bed_entry, bed_exit, status FROM sleep_sessions "
                    "WHERE status IN ('RECORDING', 'PROCESSING') ORDER BY id"
                ).fetchall()
        except Exception as e:
            log.error(f"Recovery query failed: {e}")
            return

        for row in rows:
            try:
                if row["bed_exit"]:
                    log.info(f"Recovery: analysing session {row['id']}")
                    self._queue_batch(row["id"])
                elif row["id"] == rows[-1]["id"] and self._still_in_bed(row["bed_entry"]):
                    log.info(f"Recovery: resuming session {row['id']}")
                    age = (self._clock.utcnow() - parse_ts(row["bed_entry"])).total_seconds()
                    self._session_id = row["id"]
                    self._enter_recording(row["bed_entry"], self._clock.monotonic() - age)
                else:
                    self._close_from_radar(row["id"], row["bed_entry"])
            except Exception as e:
                log.error(f"Recovery of session {row['id']} failed: {e}")

    def _still_in_bed(self, bed_entry):
        """Could an open session still be going on, judging by the radar history?"""
        now = self._clock.utcnow()
        if now - parse_ts(bed_entry) >= timedelta(hours=MAX_SESSION_HOURS):
            return False
        with connect(self.db_path) as conn:
            newest = last_radar(conn, bed_entry)
            left = absence_started(conn, bed_entry)
        last_known = left or (parse_ts(newest[0]) if newest else parse_ts(bed_entry))
        limit = WAKE_ABSENCE_MINUTES if left else ABANDON_MINUTES
        return now - last_known < timedelta(minutes=limit)

    def _close_from_radar(self, session_id, bed_entry):
        """Close a session at the moment the radar last saw somebody in it."""
        until = (parse_ts(bed_entry) + timedelta(hours=MAX_SESSION_HOURS)).isoformat()
        with connect(self.db_path) as conn:
            seen = last_radar(conn, bed_entry, until, present_only=True)
        bed_exit = parse_ts(seen[0]) if seen else parse_ts(bed_entry)
        if session_id == self._session_id:
            self._end_session(bed_exit)
        elif self._close_session(session_id, bed_entry, bed_exit):
            self._queue_batch(session_id)

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------

    def check_services(self):
        """Log when another daemon stops reporting, and when it comes back."""
        cutoff = time.time() - HEARTBEAT_STALE_SECONDS
        try:
            with connect(self.db_path) as conn:
                stale = {r["service_name"] for r in conn.execute(
                    "SELECT service_name FROM service_heartbeats WHERE last_heartbeat < ?",
                    (cutoff,))}
        except Exception:
            return
        for name in stale - self._stale_services:
            log.warning(f"Service '{name}' has stopped reporting")
        for name in self._stale_services - stale:
            log.info(f"Service '{name}' is reporting again")
        self._stale_services = stale

    # ------------------------------------------------------------------
    # Main run loop
    # ------------------------------------------------------------------

    def run(self):
        on_shutdown(self.stop)
        self.setup()
        log.info(f"Sleepmode daemon started — state={self.state.value}")

        next_health = time.monotonic() + 60
        while self._running:
            next_tick = time.monotonic() + 1
            try:
                self.tick()
                if time.monotonic() >= next_health:
                    next_health = time.monotonic() + 60
                    self.check_services()
                while self._running and time.monotonic() < next_tick:
                    self.poll_inputs()
                    time.sleep(POLL_SECONDS)
            except Exception as e:
                log.error(f"Tick error: {e}", exc_info=True)
                time.sleep(1)

        self._cleanup()
        log.info("Sleepmode daemon stopped")


if __name__ == "__main__":
    SleepModeDaemon().run()
