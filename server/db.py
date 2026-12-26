import os
import sqlite3
from contextlib import contextmanager

_SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")

# Columns added after a table first shipped. CREATE TABLE IF NOT EXISTS leaves an
# existing table alone, so older databases need these. (table, column, definition)
_ADDED_COLUMNS = [
    ("radar_events", "pi_timestamp", "REAL"),
    ("audio_chunks", "pi_timestamp", "REAL"),
    ("csi_variance", "pi_timestamp", "REAL"),
    ("csi_variance", "signal_quality", "REAL"),
    ("csi_readings", "signal_quality", "REAL"),
    ("recovery_scores", "low_confidence_pct", "REAL"),
    ("sensor_readings", "max_lux", "REAL"),
    ("shap_values", "feature_key", "TEXT"),
    ("sleep_sessions", "status", "TEXT DEFAULT 'COMPLETE'"),
    ("sleep_sessions", "created_at", "REAL"),
]


def get_connection(db_path):
    """Return a sqlite3 connection with Row factory enabled."""
    # Six processes share this file. WAL lets readers and one writer overlap, and the
    # timeout makes a second writer wait instead of failing with "database is locked".
    conn = sqlite3.connect(db_path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def connect(db_path):
    """Connection that commits on success, rolls back on error and always closes."""
    conn = get_connection(db_path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db(db_path):
    """Create or upgrade the database at db_path. Idempotent. Returns db_path."""
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    with open(_SCHEMA_PATH, encoding="utf-8") as f:
        schema = f.read()
    conn = get_connection(db_path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        for table, column, definition in _ADDED_COLUMNS:
            columns = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            if columns and column not in columns:
                try:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
                except sqlite3.OperationalError as e:
                    # Another daemon starting at the same moment added it first
                    if "duplicate column" not in str(e):
                        raise
        conn.executescript(schema)
        conn.execute("UPDATE sleep_sessions SET status='COMPLETE' WHERE status IS NULL")
        conn.commit()
    finally:
        conn.close()
    return db_path


def migrate_schema(db_path):
    """Kept for callers of the old two-step setup; init_db now also upgrades."""
    init_db(db_path)


def get_latest_session_id(db_path, finished_only=False):
    """
    Return the id of the most recent sleep session, or None.

    finished_only skips a night that is still being recorded.
    """
    where = "WHERE bed_exit IS NOT NULL" if finished_only else ""
    with connect(db_path) as conn:
        row = conn.execute(
            f"SELECT id FROM sleep_sessions {where} ORDER BY bed_entry DESC LIMIT 1"
        ).fetchone()
        return row["id"] if row else None
