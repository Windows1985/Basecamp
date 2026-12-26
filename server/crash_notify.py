"""
server/crash_notify.py

Crash notifications for the Basecamp daemons, standard library only so it still
works when the virtualenv is broken. Failure counts are kept per night in SQLite,
so a daemon stuck in a crash loop does not ring the phone every ten seconds.

systemd runs it from ExecStopPost in every daemon unit:

    python server/crash_notify.py basecamp-logger.service
"""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from server import notify
from server.config import DB_PATH
from server.timeutil import night_date, utc_iso

# Push on these failure counts, then on every 50th
_NOTIFY_ON = (1, 3, 10)

_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS daemon_failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    daemon_name TEXT NOT NULL,
    date TEXT NOT NULL,
    failure_count INTEGER NOT NULL DEFAULT 0,
    last_notified_at TEXT,
    UNIQUE(daemon_name, date)
)
"""


def _ensure_table(conn):
    conn.execute(_CREATE_TABLE_SQL)
    conn.commit()


def _get_failure_count(daemon_name):
    """Failures of daemon_name tonight. A night runs noon to noon."""
    try:
        conn = sqlite3.connect(DB_PATH, timeout=10)
        try:
            _ensure_table(conn)
            row = conn.execute(
                "SELECT failure_count FROM daemon_failures WHERE daemon_name=? AND date=?",
                (daemon_name, night_date()),
            ).fetchone()
            return row[0] if row else 0
        finally:
            conn.close()
    except sqlite3.Error:
        return 0


def _record_failure(daemon_name):
    """Count one more failure tonight. A broken database must not block the message."""
    try:
        conn = sqlite3.connect(DB_PATH, timeout=10)
        try:
            _ensure_table(conn)
            conn.execute(
                """INSERT INTO daemon_failures
                       (daemon_name, date, failure_count, last_notified_at)
                   VALUES (?, ?, 1, ?)
                   ON CONFLICT(daemon_name, date) DO UPDATE SET
                       failure_count = failure_count + 1,
                       last_notified_at = excluded.last_notified_at""",
                (daemon_name, night_date(), utc_iso()),
            )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass


def should_push(failure_count):
    return failure_count in _NOTIFY_ON or failure_count % 50 == 0


def notify_crash(daemon_name, failure_count, last_error=None):
    """
    Record a daemon crash and push a notification for it.

    High priority from the third failure of the night on. Returns True if the
    push went out. Never raises.
    """
    _record_failure(daemon_name)
    repeated = failure_count >= 3
    body = f"{daemon_name} has failed {failure_count} time(s) tonight."
    if last_error:
        body += f"\n{last_error[:200]}"
    return notify.push(
        f"Basecamp: {daemon_name} crashed", body,
        tags=["rotating_light" if repeated else "warning"],
        priority="high" if repeated else "default",
    )


def notify_recovery(daemon_name):
    """
    Push a low-priority message that daemon_name is running again.

    Returns False without sending if it had no failures tonight. Never raises.
    """
    count = _get_failure_count(daemon_name)
    if count <= 0:
        return False
    return notify.push(
        f"Basecamp: {daemon_name} recovered",
        f"{daemon_name} is running again after {count} failure(s) tonight.",
        tags=["white_check_mark"], priority="low",
    )


def main(argv):
    daemon_name = (argv[1] if len(argv) > 1 else "unknown").replace(".service", "")
    # systemd sets SERVICE_RESULT for ExecStopPost; a normal stop is not a crash
    result = os.environ.get("SERVICE_RESULT", "")
    if result == "success":
        return 0
    failure_count = _get_failure_count(daemon_name) + 1
    if should_push(failure_count):
        notify_crash(daemon_name, failure_count, f"Reason: {result}" if result else None)
    else:
        _record_failure(daemon_name)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
