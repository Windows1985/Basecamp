"""Configuration, time handling, notifications, heartbeats and the database schema."""
import io
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.request
from contextlib import closing
from datetime import datetime

import pytest

from server import config, notify, timeutil
from server.daemon import Heartbeat, service_alive
from server.db import connect, get_latest_session_id, init_db
from server.sessions import link_evening_log, session_for_night

ROOT = os.path.join(os.path.dirname(__file__), "..")


@pytest.fixture
def new_york(monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


# --- Time -------------------------------------------------------------------

def test_utc_and_local(new_york):
    assert timeutil.to_local("2026-01-02T03:30:00") == datetime(2026, 1, 1, 22, 30)
    assert timeutil.to_local("2026-07-02T02:30:00") == datetime(2026, 7, 1, 22, 30)   # DST
    assert timeutil.local_to_utc(datetime(2026, 1, 1, 22, 30)) == datetime(2026, 1, 2, 3, 30)
    assert timeutil.to_api("2026-01-02T03:30:00") == "2026-01-02T03:30:00Z"


@pytest.mark.parametrize("value", ["2026-01-02T03:30:00", "2026-01-02T03:30:00Z",
                                   "2026-01-01T22:30:00-05:00"])
def test_every_stored_format_means_the_same_moment(value):
    assert timeutil.parse_ts(value) == datetime(2026, 1, 2, 3, 30)


def test_night_belongs_to_the_evening_it_began():
    assert timeutil.night_date(datetime(2026, 1, 5, 23, 30)) == "2026-01-05"
    assert timeutil.night_date(datetime(2026, 1, 6, 0, 40)) == "2026-01-05"


def test_evening_log_finds_a_night_that_began_after_midnight(db, new_york):
    with connect(db) as conn:
        conn.execute("INSERT INTO evening_log (timestamp, date) VALUES ('t', '2026-01-05')")
        session_id = conn.execute(            # 00:40 local on the 6th
            "INSERT INTO sleep_sessions (bed_entry) VALUES ('2026-01-06T05:40:00')").lastrowid
        link_evening_log(conn, session_id, "2026-01-06T05:40:00")
        assert conn.execute("SELECT session_id FROM evening_log").fetchone()[0] == session_id
        assert session_for_night(conn, "2026-01-05") == session_id
        assert session_for_night(conn, "2026-01-06") is None


# --- Notifications ----------------------------------------------------------

@pytest.fixture
def sent(monkeypatch):
    """Requests that would have gone to ntfy."""
    requests = []

    def urlopen(request, timeout):
        requests.append(json.loads(request.data))
        response = io.BytesIO()
        response.status = 200
        return response

    monkeypatch.setattr(config, "NTFY_ENABLED", True)
    monkeypatch.setattr(config, "NTFY_TOPIC", "private-topic")
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return requests


def test_title_may_hold_any_character(sent):
    """Titles went out as Latin-1 headers, so a dash or an emoji lost the message."""
    assert notify.push("Recovery — 82 🌙", "Deep sleep ≥ 20 %", priority="high")
    assert sent[0]["title"] == "Recovery — 82 🌙"
    assert (sent[0]["topic"], sent[0]["priority"]) == ("private-topic", 4)


def test_mock_mode_never_reaches_a_phone(sent, monkeypatch):
    monkeypatch.setattr(config, "NTFY_ENABLED", None)
    monkeypatch.setattr(config, "MOCK_HARDWARE", True)
    assert not notify.push("title", "text")
    assert sent == []


# --- Configuration ----------------------------------------------------------

def _config(tmp_path, env_file, **environment):
    path = tmp_path / "basecamp.env"
    path.write_text(env_file)
    code = ("from server import config as c; import json; print(json.dumps("
            "[c.MOCK_HARDWARE, c.NTFY_TOPIC, c.CSI_UDP_PORT, c.DB_PATH]))")
    clean = {k: v for k, v in os.environ.items() if not k.startswith("BASECAMP_")}
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True,
        env={**clean, "BASECAMP_ENV_FILE": str(path), **environment})
    return json.loads(result.stdout), result.stderr


def test_settings_file_and_environment(tmp_path):
    values, _ = _config(
        tmp_path, "# comment\nBASECAMP_MOCK_HARDWARE=false\nBASECAMP_NTFY_TOPIC='from file'\n",
        BASECAMP_NTFY_TOPIC="from environment", BASECAMP_DB_PATH="data/other.db")
    assert values[:2] == [False, "from environment"]
    assert os.path.isabs(values[3]) and values[3].endswith("other.db")


def test_bad_setting_is_reported_and_ignored(tmp_path):
    values, errors = _config(tmp_path, "BASECAMP_CSI_UDP_PORT=many\n")
    assert values[2] == config.CSI_UDP_PORT
    assert "BASECAMP_CSI_UDP_PORT" in errors


# --- Database ---------------------------------------------------------------

def test_init_creates_folder_and_can_run_twice(tmp_path):
    path = str(tmp_path / "new" / "basecamp.db")
    init_db(path)
    init_db(path)
    assert get_latest_session_id(path) is None


def test_connect_rolls_back_on_error(db):
    with pytest.raises(RuntimeError):
        with connect(db) as conn:
            conn.execute("INSERT INTO sleep_sessions (bed_entry) VALUES ('t')")
            raise RuntimeError
    assert get_latest_session_id(db) is None


def test_database_of_the_previous_version_is_upgraded(tmp_path):
    """Tables as they were before this version, holding one night."""
    path = str(tmp_path / "old.db")
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("""
            CREATE TABLE sleep_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT,
                bed_entry TEXT NOT NULL, bed_exit TEXT, duration_hours REAL);
            CREATE TABLE recovery_scores (id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER, timestamp TEXT, architecture_score REAL,
                continuity_score REAL, breathing_score REAL, environment_score REAL,
                total_score REAL);
            CREATE TABLE shap_values (id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER, timestamp TEXT, feature_name TEXT, shap_value REAL);
            INSERT INTO sleep_sessions VALUES (1, '2026-01-01T22:00:00', '2026-01-02T05:00:00', 7);
            INSERT INTO recovery_scores VALUES (1, 1, 't', 1, 1, 1, 1, 60);
            INSERT INTO recovery_scores VALUES (2, 1, 't', 1, 1, 1, 1, 70);
        """)
        conn.commit()
    init_db(path)
    with connect(path) as conn:
        assert conn.execute("SELECT status FROM sleep_sessions").fetchone() is not None
        conn.execute("SELECT feature_key FROM shap_values")
        # A night scored twice counts once
        assert [r["total_score"] for r in conn.execute("SELECT * FROM latest_scores")] == [70]


def test_heartbeat_tells_whether_a_service_is_alive(db):
    assert not service_alive("logger", db)
    Heartbeat("logger", db).record()
    assert service_alive("logger", db)
    with connect(db) as conn:
        conn.execute("UPDATE service_heartbeats SET last_heartbeat = last_heartbeat - 3600")
    assert not service_alive("logger", db)
