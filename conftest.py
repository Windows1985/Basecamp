"""
Points every test at a throwaway directory before any Basecamp module is imported:
no test may touch data/, logs/ or a real phone.
"""
import os
import shutil
import tempfile
from datetime import datetime, timedelta

import pytest

_TMP = tempfile.mkdtemp(prefix="basecamp_tests_")
os.environ.update({
    "BASECAMP_ENV_FILE": os.path.join(_TMP, "none.env"),
    "BASECAMP_DB_PATH": os.path.join(_TMP, "data", "basecamp.db"),
    "BASECAMP_AUDIO_DIR": os.path.join(_TMP, "data", "audio"),
    "BASECAMP_MODEL_DIR": os.path.join(_TMP, "data"),
    "BASECAMP_LOG_DIR": os.path.join(_TMP, "logs"),
    "BASECAMP_MOCK_HARDWARE": "true",
    "BASECAMP_NTFY_ENABLED": "false",
    "SDL_VIDEODRIVER": "dummy",
})


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture
def db(tmp_path):
    """Path of an empty, initialised database."""
    from server.db import init_db
    path = str(tmp_path / "basecamp.db")
    init_db(path)
    return path


@pytest.fixture
def add_night(db):
    """
    add_night(day, hours=7.0, total=None, **row) -> session id.

    Inserts a finished night that began `day` days after 2026-01-01 22:00 UTC, with a
    score if total is given and night_features if features={...} is.
    """
    import json
    from server.db import connect

    def add(day, hours=7.0, total=None, features=None, **scores):
        entry = datetime(2026, 1, 1, 22) + timedelta(days=day)
        with connect(db) as conn:
            session_id = conn.execute(
                "INSERT INTO sleep_sessions (bed_entry, bed_exit, duration_hours, status) "
                "VALUES (?, ?, ?, 'COMPLETE')",
                (entry.isoformat(), (entry + timedelta(hours=hours)).isoformat(), hours),
            ).lastrowid
            if total is not None:
                row = {"architecture_score": 60, "continuity_score": 60,
                       "breathing_score": 60, "environment_score": 60, **scores,
                       "session_id": session_id, "timestamp": entry.isoformat(),
                       "total_score": total}
                conn.execute(
                    f"INSERT INTO recovery_scores ({', '.join(row)}) "
                    f"VALUES ({', '.join('?' * len(row))})", list(row.values()))
            if features is not None:
                conn.execute(
                    "INSERT INTO night_features (session_id, computed_at, features_json) "
                    "VALUES (?, ?, ?)", (session_id, entry.isoformat(), json.dumps(features)))
        return session_id

    return add
