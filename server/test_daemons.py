"""
Runs the daemons in mock mode at the same time, as on the Pi, and checks that each
one writes rows and a heartbeat and stops when told to. Run: python server/test_daemons.py
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pytest

import server.audio as audio
import server.logger as sensor_logger
import server.presence as presence
from server.db import connect

RUN_SECONDS = 3
TABLES = {sensor_logger: "sensor_readings", presence: "radar_events", audio: "audio_chunks"}


def test_daemons_write_rows_and_stop(db, monkeypatch):
    monkeypatch.setattr(audio, "AUDIO_CHUNK_SECONDS", 1)
    for module in TABLES:
        monkeypatch.setattr(module, "DB_PATH", db)
        monkeypatch.setattr(module, "MOCK_HARDWARE", True)
        monkeypatch.setattr(module, "_running", True)
        monkeypatch.setattr(module, "on_shutdown", lambda callback: None)   # main thread only

    threads = [threading.Thread(target=module.run, daemon=True) for module in TABLES]
    for thread in threads:
        thread.start()
    time.sleep(RUN_SECONDS)
    for module in TABLES:
        module._stop()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()

    with connect(db) as conn:
        for table in TABLES.values():
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] > 0, table
        services = {r[0] for r in conn.execute("SELECT service_name FROM service_heartbeats")}
    assert services == {"logger", "presence", "audio"}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
