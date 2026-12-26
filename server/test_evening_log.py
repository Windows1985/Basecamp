"""Tests for the evening log endpoints. Run: python server/test_evening_log.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pytest

import morning.app as web
from server.db import connect

ENTRY = {
    "date": "2026-06-09", "stress": 6, "exercise": 1, "exercise_intensity": 3,
    "caffeine_last_dose": "14:30", "screen_off_time": "22:00", "notes": "Felt okay",
}


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr(web, "_DB_PATH", db)
    return web.app.test_client()


def test_entry_is_stored_and_returned(client):
    body = client.post("/log/evening", json=ENTRY).get_json()
    assert body["success"] is True
    stored = client.get("/log/evening/2026-06-09").get_json()
    assert {k: stored[k] for k in ENTRY} == ENTRY


def test_second_post_updates_the_same_row(client, db):
    first = client.post("/log/evening", json=ENTRY).get_json()
    second = client.post("/log/evening", json={
        "date": "2026-06-09", "stress": 8, "notes": "Updated"}).get_json()
    assert second["id"] == first["id"]
    stored = client.get("/log/evening/2026-06-09").get_json()
    assert (stored["stress"], stored["notes"]) == (8, "Updated")
    assert stored["caffeine_last_dose"] == "14:30"      # not sent, so not erased
    with connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM evening_log").fetchone()[0] == 1


def test_latest_and_history(client):
    client.post("/log/evening", json=ENTRY)
    client.post("/log/evening", json={"date": "2026-06-08", "stress": 4})
    assert client.get("/log/evening").get_json()["date"] == "2026-06-09"
    dates = [e["date"] for e in client.get("/log/evening/history").get_json()]
    assert dates == ["2026-06-09", "2026-06-08"]


def test_unknown_date_is_404(client):
    assert client.get("/log/evening/1999-01-01").status_code == 404
    assert client.get("/log/evening").status_code == 404


@pytest.mark.parametrize("payload", [
    {"stress": 5},                                              # no date
    {"date": "yesterday"},
    {"date": "2026-06-09", "stress": 11},
    {"date": "2026-06-09", "stress": "high"},
    {"date": "2026-06-09", "caffeine_last_dose": "25:00"},
    [1, 2],
])
def test_bad_input_is_refused(client, payload):
    response = client.post("/log/evening", json=payload)
    assert response.status_code == 400
    assert response.get_json()["error"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
