"""Plumbing shared by the overnight daemons: logging, systemd watchdog, heartbeats."""
import logging
import logging.handlers
import os
import signal
import threading
import time

from server import config
from server.db import connect

try:
    import sdnotify
except ImportError:
    sdnotify = None

_FORMAT = "%(asctime)s %(levelname)s %(message)s"


def setup_logging(name):
    """Logger writing to logs/<name>.log (rotating) and stderr. Safe to call twice."""
    log = logging.getLogger(name)
    if log.handlers:
        return log
    log.setLevel(logging.INFO)
    handlers = [logging.StreamHandler()]
    try:
        os.makedirs(config.LOG_DIR, exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(
            os.path.join(config.LOG_DIR, f"{name}.log"),
            maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8",
        ))
    except OSError as e:
        logging.getLogger().warning("No log file for %s: %s", name, e)
    for handler in handlers:
        handler.setFormatter(logging.Formatter(_FORMAT))
        log.addHandler(handler)
    return log


def on_shutdown(callback):
    """Call callback() on SIGTERM/SIGINT. No-op outside the main thread (tests)."""
    if threading.current_thread() is not threading.main_thread():
        return
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: callback())


_STEADY_SECONDS = 300   # running this long after a crash counts as recovered


class Heartbeat:
    """
    Tells systemd and the database that a service is alive.

    Call beat() from inside the service's own loop at least every few seconds, never
    from a helper thread: a wedged loop has to stop the beats, or the watchdog is
    pointless.
    """

    def __init__(self, service, db_path=None):
        self.service = service
        self.db_path = db_path or config.DB_PATH
        self._notifier = sdnotify.SystemdNotifier() if sdnotify else None
        self._last_watchdog = None
        self._last_db = None
        self._steady_at = None

    def _notify(self, message):
        if self._notifier:
            try:
                self._notifier.notify(message)
            except Exception:
                pass

    def ready(self):
        self._notify("READY=1")
        self._steady_at = time.monotonic() + _STEADY_SECONDS
        self.beat()

    def beat(self, status="running"):
        now = time.monotonic()
        if (self._last_watchdog is None
                or now - self._last_watchdog >= config.WATCHDOG_INTERVAL_SECONDS):
            self._last_watchdog = now
            self._notify("WATCHDOG=1")
        if (self._last_db is None
                or now - self._last_db >= config.HEARTBEAT_INTERVAL_SECONDS):
            self._last_db = now
            self.record(status)
        if self._steady_at is not None and now >= self._steady_at:
            self._steady_at = None
            from server.crash_notify import notify_recovery
            notify_recovery(f"basecamp-{self.service}")

    def record(self, status="running"):
        try:
            with connect(self.db_path) as conn:
                conn.execute(
                    """INSERT INTO service_heartbeats (service_name, last_heartbeat, status)
                       VALUES (?, ?, ?)
                       ON CONFLICT(service_name) DO UPDATE
                       SET last_heartbeat=excluded.last_heartbeat, status=excluded.status""",
                    (self.service, time.time(), status),
                )
        except Exception as e:
            logging.getLogger(self.service).debug("Heartbeat write failed: %s", e)


def service_alive(service, db_path=None, max_age=None):
    """True if the service recorded a heartbeat recently."""
    max_age = config.HEARTBEAT_STALE_SECONDS if max_age is None else max_age
    try:
        with connect(db_path or config.DB_PATH) as conn:
            row = conn.execute(
                "SELECT last_heartbeat FROM service_heartbeats WHERE service_name=?", (service,)
            ).fetchone()
    except Exception:
        return False
    return bool(row and row["last_heartbeat"] and time.time() - row["last_heartbeat"] <= max_age)
