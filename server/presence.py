"""
Presence watcher daemon -- parses the HLK-LD2410C radar stream into radar_events.

server/sleepmode.py owns sleep sessions. When it is not running (no heartbeat),
this daemon falls back to opening and closing sessions itself, so a machine
without the touchscreen service still records nights. Exactly one of the two acts
on any given transition (ADR-013).
"""
import os
import subprocess
import sys
import time
from datetime import timedelta
from enum import Enum

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from server.config import (
    DB_PATH, RADAR_SERIAL_PORT, RADAR_BAUD_RATE, RADAR_SAMPLE_SECONDS,
    MIN_SLEEP_HOURS, MOCK_HARDWARE, WAKE_ABSENCE_MINUTES, WAKE_EARLIEST_HOUR,
    MAX_SESSION_HOURS, ROOT_DIR,
)
from server.daemon import Heartbeat, on_shutdown, service_alive, setup_logging
from server.db import connect, init_db
from server.sessions import link_evening_log
from server.timeutil import parse_ts, to_local, utcnow

try:
    import serial
    _SERIAL_AVAILABLE = True
except ImportError:
    _SERIAL_AVAILABLE = False

log = setup_logging("presence")

# ---------------------------------------------------------------------------
# Protocol constants (LD2410 serial protocol, "reporting data" frames)
#
#   F4 F3 F2 F1 | len lo hi | type | AA | target data ... | 55 | 00 | F8 F7 F6 F5
#
# type is 0x02 for basic reports and 0x01 in engineering mode; both start with
# the same nine bytes of target data.
# ---------------------------------------------------------------------------
FRAME_HEADER = bytes([0xF4, 0xF3, 0xF2, 0xF1])
FRAME_TAIL   = bytes([0xF8, 0xF7, 0xF6, 0xF5])
_MAX_PAYLOAD = 64    # engineering frames are 35 bytes; anything longer is corrupt
_TARGET_BYTES = 9

# Hysteresis, in stored readings
PRESENCE_CONFIRM = 3   # consecutive present readings needed
ABSENT_CONFIRM   = 5   # consecutive absent readings needed
IN_BED_SECONDS   = 300 # 5 minutes continuous presence -> IN_BED
ABANDON_MINUTES  = 120 # away this long before morning: a nap or a false start


class State(Enum):
    ABSENT        = "ABSENT"
    PRESENT       = "PRESENT"
    IN_BED        = "IN_BED"
    POSSIBLE_EXIT = "POSSIBLE_EXIT"


# ---------------------------------------------------------------------------
# Frame parsing
# ---------------------------------------------------------------------------
def _parse_frame(buf):
    """
    Pull the first complete frame out of buf.

    Returns (frame, remainder), where frame is None or
    (target_status, moving_dist, moving_energy, still_dist, still_energy, detect_dist).
    target_status: 0 none, 1 moving, 2 still, 3 both. Distances are in cm.
    """
    while True:
        start = buf.find(FRAME_HEADER)
        if start == -1:
            return None, buf[-(len(FRAME_HEADER) - 1):]   # may hold half a header
        buf = buf[start:]
        if len(buf) < 6:
            return None, buf

        length = buf[4] | (buf[5] << 8)
        if length > _MAX_PAYLOAD:
            buf = buf[len(FRAME_HEADER):]
            continue
        end = 6 + length
        if len(buf) < end + len(FRAME_TAIL):
            return None, buf

        payload = buf[6:end]
        valid = (
            buf[end:end + len(FRAME_TAIL)] == FRAME_TAIL
            and len(payload) >= 2 + _TARGET_BYTES
            and payload[0] in (0x01, 0x02)
            and payload[1] == 0xAA
        )
        if not valid:
            buf = buf[len(FRAME_HEADER):]
            continue

        t = payload[2:2 + _TARGET_BYTES]
        frame = (
            t[0], t[1] | (t[2] << 8), t[3], t[4] | (t[5] << 8), t[6], t[7] | (t[8] << 8),
        )
        return frame, buf[end + len(FRAME_TAIL):]


# ---------------------------------------------------------------------------
# Radar sources
# ---------------------------------------------------------------------------
class MockRadar:
    """Simulates one night: in bed for 7 h with a two-minute bathroom trip at 3 h."""

    def __init__(self):
        self._start = time.monotonic()

    def read(self):
        """Return (present, still_dist, moving_dist)."""
        import random
        time.sleep(0.1)
        elapsed = time.monotonic() - self._start
        present = elapsed < 25200 and not 10800 <= elapsed < 10920
        if not present:
            return False, 0, 0
        return True, 120 + random.randint(0, 10), random.randint(0, 30)

    def close(self):
        pass


class SerialRadar:
    """LD2410C on the UART, reopened with a delay whenever it fails."""

    RETRY_SECONDS = 30

    def __init__(self):
        self._port = None
        self._buf = b""
        self._next_open = 0.0

    def _open(self):
        if time.monotonic() < self._next_open:
            return False
        try:
            if not _SERIAL_AVAILABLE:
                raise RuntimeError("pyserial is not installed")
            self._port = serial.Serial(RADAR_SERIAL_PORT, RADAR_BAUD_RATE, timeout=1)
            self._buf = b""
            log.info(f"Radar open on {RADAR_SERIAL_PORT} @ {RADAR_BAUD_RATE}")
            return True
        except Exception as e:
            log.error(f"Cannot open radar: {e} -- retrying in {self.RETRY_SECONDS}s")
            self._next_open = time.monotonic() + self.RETRY_SECONDS
            return False

    def read(self):
        """Newest reading as (present, still_dist, moving_dist), or None within ~1 s."""
        if self._port is None and not self._open():
            time.sleep(1)
            return None
        try:
            self._buf += self._port.read(max(64, self._port.in_waiting))
        except Exception as e:
            log.error(f"Radar read failed: {e}")
            self.close()
            return None

        latest = None
        while True:
            frame, self._buf = _parse_frame(self._buf)
            if frame is None:
                break
            latest = frame
        if latest is None:
            return None
        status, moving_dist, _, still_dist, _, _ = latest
        return status != 0, still_dist, moving_dist

    def close(self):
        if self._port is not None:
            try:
                self._port.close()
            except Exception:
                pass
        self._port = None


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------
def _write_radar_event(event_type, presence, still_dist, moving_dist, ts=None):
    ts = ts or utcnow().isoformat()
    try:
        with connect(DB_PATH) as conn:
            conn.execute(
                """INSERT INTO radar_events
                   (timestamp, event_type, presence, still_distance, moving_distance, pi_timestamp)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (ts, event_type, int(bool(presence)), still_dist, moving_dist, time.monotonic()),
            )
    except Exception as e:
        log.error(f"DB write radar_event failed: {e}")


def _write_bed_entry(ts):
    """Open a session at ts. Returns its id, or None."""
    try:
        with connect(DB_PATH) as conn:
            session_id = conn.execute(
                "INSERT INTO sleep_sessions (bed_entry, status, created_at) "
                "VALUES (?, 'RECORDING', ?)",
                (ts, time.time()),
            ).lastrowid
            link_evening_log(conn, session_id, ts)
        log.info(f"Bed entry recorded -- session {session_id}")
        return session_id
    except Exception as e:
        log.error(f"DB write bed_entry failed: {e}")
        return None


def _write_bed_exit(session_id, ts):
    """Close session_id at ts. Returns its duration in hours, or None."""
    try:
        with connect(DB_PATH) as conn:
            row = conn.execute(
                "SELECT bed_entry FROM sleep_sessions WHERE id=? AND bed_exit IS NULL",
                (session_id,),
            ).fetchone()
            if row is None:
                log.warning(f"Session {session_id} is not open; bed exit ignored")
                return None
            duration = (parse_ts(ts) - parse_ts(row["bed_entry"])).total_seconds() / 3600.0
            status = "PROCESSING" if duration >= MIN_SLEEP_HOURS else "FAILED"
            conn.execute(
                "UPDATE sleep_sessions SET bed_exit=?, duration_hours=?, status=? WHERE id=?",
                (ts, round(duration, 4), status, session_id),
            )
        log.info(f"Bed exit recorded -- session {session_id}, duration {duration:.2f}h")
        return duration
    except Exception as e:
        log.error(f"DB write bed_exit failed: {e}")
        return None


def _open_session():
    """(id, bed_entry) of a recent session that was never closed, or None."""
    try:
        with connect(DB_PATH) as conn:
            row = conn.execute(
                "SELECT id, bed_entry FROM sleep_sessions "
                "WHERE status='RECORDING' AND bed_exit IS NULL AND bed_entry >= ? "
                "ORDER BY id DESC LIMIT 1",
                ((utcnow() - timedelta(hours=MAX_SESSION_HOURS)).isoformat(),),
            ).fetchone()
        return (row["id"], parse_ts(row["bed_entry"])) if row else None
    except Exception:
        return None


def _trigger_pipeline(session_id):
    subprocess.Popen(
        [sys.executable, os.path.join("pipeline", "batch.py"), "--session", str(session_id)],
        cwd=ROOT_DIR,
    )


# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------
class PresenceTracker:
    """
    Debounces radar readings into bed entry and bed exit.

    Time is passed in with every reading, so a whole night can be replayed in a test.
    """

    def __init__(self, owns_sessions=None, trigger=_trigger_pipeline):
        self.state = State.ABSENT
        self.session_id = None
        self._owns_sessions = owns_sessions or (
            lambda: not service_alive("sleepmode", DB_PATH)
        )
        self._trigger = trigger
        self._present_run = 0
        self._absent_run = 0
        self._entered_at = None     # start of the current presence
        self._left_at = None        # first absent reading of the current absence
        self._last = (0, 0)

    def resume(self):
        """Pick up a session this daemon was tracking before it restarted."""
        found = _open_session() if self._owns_sessions() else None
        if found:
            self.session_id, self._entered_at = found
            self.state = State.IN_BED
            log.info(f"Resumed open session {self.session_id}")

    def update(self, now, present, still_dist=0, moving_dist=0):
        """Feed one reading taken at `now` (naive UTC datetime)."""
        self._last = (still_dist, moving_dist)
        if present:
            self._present_run += 1
            self._absent_run = 0
        else:
            if self._absent_run == 0:
                self._left_at = now
            self._absent_run += 1
            self._present_run = 0

        if self.state == State.ABSENT:
            if self._present_run == 1:
                self._entered_at = now
            if self._present_run >= PRESENCE_CONFIRM:
                self._set(State.PRESENT)

        elif self.state == State.PRESENT:
            if self._absent_run >= ABSENT_CONFIRM:
                self._set(State.ABSENT)
            elif present and (now - self._entered_at).total_seconds() >= IN_BED_SECONDS:
                self._bed_entry()

        elif self.state == State.IN_BED:
            if self._absent_run >= ABSENT_CONFIRM:
                self._set(State.POSSIBLE_EXIT)

        elif self.state == State.POSSIBLE_EXIT:
            if self._present_run >= PRESENCE_CONFIRM:
                self._set(State.IN_BED)
            elif not present:
                self._maybe_exit(now)

    def _set(self, state):
        log.info(f"State {self.state.value} -> {state.value}")
        self.state = state

    def _bed_entry(self):
        ts = self._entered_at.isoformat()
        self._set(State.IN_BED)
        _write_radar_event("bed_entry", True, *self._last, ts=ts)
        if self._owns_sessions():
            self.session_id = _write_bed_entry(ts)

    def _maybe_exit(self, now):
        absent_minutes = (now - self._left_at).total_seconds() / 60.0
        in_bed_hours = (self._left_at - self._entered_at).total_seconds() / 3600.0
        if absent_minutes < WAKE_ABSENCE_MINUTES:
            return
        if in_bed_hours < MIN_SLEEP_HOURS or to_local(now).hour < WAKE_EARLIEST_HOUR:
            if in_bed_hours >= MIN_SLEEP_HOURS or absent_minutes < ABANDON_MINUTES:
                return
        self._bed_exit()

    def _bed_exit(self):
        # The night ended when the bed emptied, not when we became sure of it
        ts = self._left_at.isoformat()
        _write_radar_event("bed_exit", False, *self._last, ts=ts)
        if self.session_id is not None and self._owns_sessions():
            duration = _write_bed_exit(self.session_id, ts)
            if duration is not None and duration >= MIN_SLEEP_HOURS:
                self._trigger(self.session_id)
            elif duration is not None:
                log.info(f"{duration:.2f}h is under {MIN_SLEEP_HOURS}h, pipeline not run")
        self.session_id = None
        self._entered_at = None
        self._present_run = 0
        self._set(State.ABSENT)


# ---------------------------------------------------------------------------
# Main daemon
# ---------------------------------------------------------------------------
_running = True


def _stop():
    global _running
    log.info("Shutting down")
    _running = False


def run():
    on_shutdown(_stop)
    init_db(DB_PATH)

    radar = MockRadar() if MOCK_HARDWARE else SerialRadar()
    log.info(f"Presence watcher started -- {'MOCK' if MOCK_HARDWARE else RADAR_SERIAL_PORT}")

    tracker = PresenceTracker()
    tracker.resume()
    heartbeat = Heartbeat("presence", DB_PATH)
    heartbeat.ready()

    last_present = None
    last_stored = 0.0
    last_reading = time.monotonic()

    while _running:
        reading = radar.read()
        now_mono = time.monotonic()
        silent = now_mono - last_reading > 60
        # Keep the watchdog fed while the radar is quiet: restarting this process
        # does not fix a loose wire. The health page shows the 'no data' status.
        heartbeat.beat("no radar data" if silent else "running")
        if reading is None:
            continue
        last_reading = now_mono

        present, still_dist, moving_dist = reading
        if present == last_present and now_mono - last_stored < RADAR_SAMPLE_SECONDS:
            continue
        last_present, last_stored = present, now_mono

        now = utcnow()
        _write_radar_event("reading", present, still_dist, moving_dist, now.isoformat())
        try:
            tracker.update(now, present, still_dist, moving_dist)
        except Exception as e:
            log.error(f"State machine error: {e}", exc_info=True)

    radar.close()
    log.info("Presence watcher stopped")


if __name__ == "__main__":
    run()
