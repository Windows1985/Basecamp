"""Tests for server/backup.py. Run: python server/test_backup.py"""
import os
import sqlite3
import sys
from contextlib import closing

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pytest

from server.backup import BACKUP_RETENTION, run_backup
from server.db import get_connection


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "basecamp.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO t VALUES (1)")
        conn.commit()
    return path


def _backups(folder):
    return sorted(folder.glob("basecamp_*.db"))


def test_backup_is_a_readable_copy(source, tmp_path):
    assert run_backup(str(source), str(tmp_path / "copies"))
    copy, = _backups(tmp_path / "copies")
    with closing(sqlite3.connect(copy)) as conn:
        assert conn.execute("SELECT id FROM t").fetchall() == [(1,)]


def test_default_folder_is_next_to_the_database(source):
    assert run_backup(str(source))
    assert len(_backups(source.parent / "backups")) == 1


def test_only_the_newest_backups_are_kept(source, tmp_path):
    folder = tmp_path / "copies"
    folder.mkdir()
    for i in range(BACKUP_RETENTION):
        (folder / f"basecamp_20250101_{i:06d}.db").touch()
    assert run_backup(str(source), str(folder))
    names = [p.name for p in _backups(folder)]
    assert len(names) == BACKUP_RETENTION
    assert "basecamp_20250101_000000.db" not in names
    assert not names[-1].startswith("basecamp_20250101")


def test_missing_source_fails(tmp_path):
    assert not run_backup(str(tmp_path / "none.db"), str(tmp_path / "copies"))
    assert not (tmp_path / "copies").exists()


def test_corrupt_source_leaves_nothing_behind(tmp_path):
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"this is not sqlite")
    assert not run_backup(str(bad), str(tmp_path / "copies"))
    assert list((tmp_path / "copies").iterdir()) == []


def test_rows_still_in_the_wal_are_included_and_raw_csi_is_not(db, tmp_path):
    """A plain file copy misses rows that a running daemon has only in the WAL."""
    with closing(get_connection(db)) as writer:
        writer.execute("INSERT INTO sensor_readings (timestamp, co2_ppm) VALUES ('t', 700)")
        writer.execute("INSERT INTO csi_signals (timestamp, node_id, level, shape1, shape2, "
                       "shape3) VALUES ('t', 'n', 1, 1, 1, 1)")
        writer.commit()
        assert run_backup(db, str(tmp_path / "copies"))
    copy, = _backups(tmp_path / "copies")
    with closing(sqlite3.connect(copy)) as conn:
        assert conn.execute("SELECT co2_ppm FROM sensor_readings").fetchall() == [(700,)]
        assert conn.execute("SELECT COUNT(*) FROM csi_signals").fetchone() == (0,)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
