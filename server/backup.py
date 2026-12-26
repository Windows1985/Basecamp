"""
Nightly SQLite backup utility.
Snapshots data/basecamp.db to data/backups/basecamp_YYYYMMDD_HHMMSS.db, checks the
copy, and keeps the most recent BACKUP_RETENTION backups.

The raw 20 Hz CSI signal is left out: it is about 95 % of the database, is deleted
after a week anyway, and everything derived from it is included.

Run directly:  python server/backup.py
Import:        from server.backup import run_backup; run_backup()
"""
import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from server import notify
from server.config import BACKUP_RETENTION, DB_PATH
from server.daemon import setup_logging

log = setup_logging("backup")


# Raw CSI is large and only needed until the morning. csi_variance: databases before v5 nodes
_SKIP_ROWS_OF = ("csi_signals", "csi_variance")


def _copy(src: Path, dest: Path) -> None:
    """
    Copy every table, index and view from src to the new database dest.

    The daemons keep writing while this runs, and in WAL mode the newest rows may
    not be in the main file at all, so copying the file is not safe. One read
    transaction gives a consistent snapshot and does not block the writers.
    """
    with closing(sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30,
                                 isolation_level=None)) as source, \
            closing(sqlite3.connect(dest)) as target:
        source.execute("BEGIN")
        objects = source.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL "
            "AND name NOT LIKE 'sqlite_%' ORDER BY type != 'table'").fetchall()
        for kind, name, sql in objects:
            target.execute(sql)
            if kind != "table" or name in _SKIP_ROWS_OF:
                continue
            rows = source.execute(f'SELECT * FROM "{name}"')
            marks = ", ".join("?" * len(rows.description))
            target.executemany(f'INSERT INTO "{name}" VALUES ({marks})', rows)
        target.execute(f"PRAGMA user_version = "
                       f"{source.execute('PRAGMA user_version').fetchone()[0]}")
        target.commit()
        result = target.execute("PRAGMA quick_check").fetchone()[0]
        if result != "ok":
            raise sqlite3.DatabaseError(result)


def _fail(message: str) -> bool:
    log.error(message)
    notify.push("Basecamp backup failed", message, tags=["warning"], priority="high")
    return False


def run_backup(db_path: str | None = None, backup_dir: str | None = None) -> bool:
    """
    Back up the SQLite database.

    db_path    : source database path (defaults to server.config.DB_PATH)
    backup_dir : destination directory (defaults to backups/ next to the database)

    Returns True on success, False on any failure.
    """
    src = Path(db_path or DB_PATH)
    dest_dir = Path(backup_dir) if backup_dir else src.parent / "backups"
    if not src.exists():
        return _fail(f"Source database not found: {src}")

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"basecamp_{datetime.now():%Y%m%d_%H%M%S}.db"
    partial = dest.with_suffix(".partial")
    try:
        partial.unlink(missing_ok=True)   # left over from an interrupted run
        _copy(src, partial)
        partial.replace(dest)
    except (sqlite3.Error, OSError) as e:
        partial.unlink(missing_ok=True)
        return _fail(f"Backup of {src.name} failed: {e}")

    log.info(f"Backup created: {dest} ({dest.stat().st_size / 1024:.1f} KB)")

    for old in sorted(dest_dir.glob("basecamp_*.db"))[:-BACKUP_RETENTION]:
        try:
            old.unlink()
            log.info(f"Deleted old backup: {old.name}")
        except OSError as e:
            log.warning(f"Could not delete old backup {old.name}: {e}")
    return True


if __name__ == "__main__":
    sys.exit(0 if run_backup() else 1)
