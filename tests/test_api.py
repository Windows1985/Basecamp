"""Flask endpoints for the morning log, the dashboard and the health check."""
from datetime import datetime, timedelta

import pytest

import morning.app as web
from server.daemon import Heartbeat
from server.db import connect
from server.timeutil import local_to_utc


@pytest.fixture
def client(db, monkeypatch, tmp_path):
    monkeypatch.setattr(web, "_DB_PATH", db)
    monkeypatch.setattr(web, "DASHBOARD_DIST", str(tmp_path / "dist"))
    return web.app.test_client()


@pytest.fixture
def last_night(db):
    entry = local_to_utc(datetime.now().replace(hour=22, minute=30) - timedelta(days=1))
    with connect(db) as conn:
        session_id = conn.execute(
            "INSERT INTO sleep_sessions (bed_entry, bed_exit, duration_hours) VALUES (?, ?, 7)",
            (entry.isoformat(), (entry + timedelta(hours=7)).isoformat())).lastrowid
        conn.execute("INSERT INTO recovery_scores (session_id, timestamp, total_score) "
                     "VALUES (?, 't', 71)", (session_id,))
    return session_id


def test_morning_log_belongs_to_last_night(client, last_night):
    response = client.post("/log", json={"recovery": 7, "mood": 6})
    assert response.get_json()["session_id"] == last_night
    entry, = client.get("/history").get_json()
    assert (entry["recovery"], entry["total_score"]) == (7, 71)


def test_second_morning_log_corrects_the_first(client, last_night):
    client.post("/log", json={"recovery": 7, "mood": 6, "notes": "Slept badly"})
    client.post("/log", json={"recovery": 4})
    entry, = client.get("/history").get_json()
    assert (entry["recovery"], entry["mood"], entry["notes"]) == (4, 6, "Slept badly")


@pytest.mark.parametrize("payload", [
    {}, {"notes": "only text"}, {"recovery": 0}, {"recovery": 11}, {"recovery": "good"},
    {"recovery": 5, "date": "2026-13-01"}, ["recovery"],
])
def test_bad_morning_log_is_refused(client, payload):
    assert client.post("/log", json=payload).status_code == 400
    assert client.get("/history").get_json() == []


def test_form_page(client):
    page = client.get("/")
    assert page.status_code == 200 and b"<form" in page.data
    assert b"fonts.googleapis" not in page.data     # works without internet


def test_latest_night(client, last_night):
    night = client.get("/latest").get_json()
    assert (night["session_id"], night["total_score"]) == (last_night, 71)
    assert night["bed_entry"].endswith("Z")         # so browsers do not read it as local
    assert client.get(f"/sessions/{last_night}").get_json() == night
    assert [s["session_id"] for s in client.get("/scores").get_json()] == [last_night]


def test_empty_database(client):
    assert client.get("/latest").status_code == 404
    assert client.get("/sessions/1").status_code == 404
    assert client.get("/scores").get_json() == []
    assert client.get("/insights").get_json()["findings"] == []
    assert client.get("/health").status_code == 200


def test_health_notices_a_silent_service(client, db):
    Heartbeat("logger", db).record()
    assert client.get("/health").status_code == 200
    with connect(db) as conn:
        conn.execute("UPDATE service_heartbeats SET last_heartbeat = last_heartbeat - 3600")
    response = client.get("/health")
    assert response.status_code == 503
    assert response.get_json()["services"][0]["ok"] is False


def test_dashboard(client, tmp_path):
    assert "not built" in client.get("/dashboard/").get_json()["error"]
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "index.html").write_text("built")
    (tmp_path / "secret").write_text("no")
    assert client.get("/dashboard", follow_redirects=True).data == b"built"
    assert client.get("/dashboard/../secret").status_code == 404
    assert client.get("/dashboard/%2e%2e/secret").status_code == 404


def test_password(client, monkeypatch):
    monkeypatch.setattr(web, "APP_PASSWORD", "s3cret-ü")
    phone = {"environ_base": {"REMOTE_ADDR": "192.168.1.20"}}
    for path in ("/", "/history", "/health", "/dashboard/"):
        response = client.get(path, **phone)
        assert response.status_code == 401, path
        assert response.headers["WWW-Authenticate"].startswith("Basic")
    assert client.post("/log", json={"recovery": 5}, **phone).status_code == 401
    assert client.get("/history", auth=("me", "wrong"), **phone).status_code == 401
    assert client.get("/history", auth=("me", "s3cret-ü"), **phone).status_code == 200
    assert client.get("/history").status_code == 200      # on the Pi itself
