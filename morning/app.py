"""
Basecamp web app: the morning and evening log form, the JSON API and, once built,
the dashboard at /dashboard/.

With APP_PASSWORD set, every device but the Pi itself has to give it (HTTP basic auth).
There is no HTTPS, so keep it on a home network and never forward the port.
"""
import hmac
import json
import os
import re
import shutil
import sys
import time
from datetime import date as Date
from datetime import datetime, timedelta

from flask import Flask, jsonify, redirect, render_template, request, send_from_directory
from werkzeug.exceptions import HTTPException

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pipeline.attribution import load_factors
from pipeline.csi import load_csi_windows
from pipeline.insights import compute_insights
from pipeline.trends import load_persistent_factors
from server.config import (
    APP_HOST,
    APP_PASSWORD,
    APP_PORT,
    DASHBOARD_DIST,
    DB_PATH,
    HEARTBEAT_STALE_SECONDS,
    MOCK_HARDWARE,
)
from server.daemon import setup_logging
from server.db import connect, init_db
from server.sessions import session_for_night
from server.timeutil import from_unix, night_date, to_api, to_local, utc_iso, utcnow

log = setup_logging("web")

app = Flask(__name__, template_folder="templates", static_folder=None)
app.json.sort_keys = False
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024

_DB_PATH = DB_PATH          # tests point this at a temporary database
_initialised = set()

RATINGS = ("recovery", "energy", "clarity", "mood")
SCORE_FIELDS = ("total_score", "architecture_score", "continuity_score",
                "breathing_score", "environment_score")
# The features worth showing next to the score
SUMMARY_FEATURES = (
    "total_sleep_duration_hours", "sleep_efficiency", "deep_sleep_proportion",
    "rem_proportion", "sleep_onset_latency_minutes", "awakening_count",
    "mean_breathing_rate", "apnea_count", "snoring_duration_minutes",
    "peak_co2", "mean_temperature",
)
MAX_NOTES = 2000


class BadInput(ValueError):
    """The request holds a value that cannot be stored; the message says which."""


@app.before_request
def _require_password():
    if not APP_PASSWORD or request.remote_addr in ("127.0.0.1", "::1"):
        return None
    given = request.authorization.password if request.authorization else None
    if given and hmac.compare_digest(given.encode(), APP_PASSWORD.encode()):
        return None
    return jsonify({"error": "Password required"}), 401, {
        "WWW-Authenticate": 'Basic realm="Basecamp", charset="UTF-8"'}


@app.before_request
def _ensure_db():
    if _DB_PATH not in _initialised:
        init_db(_DB_PATH)
        _initialised.add(_DB_PATH)


@app.errorhandler(BadInput)
def _bad_input(e):
    return jsonify({"success": False, "status": "error", "error": str(e)}), 400


@app.errorhandler(Exception)
def _any_error(e):
    if isinstance(e, HTTPException):
        return jsonify({"error": e.description}), e.code
    log.exception("Request to %s failed", request.path)
    return jsonify({"error": "Internal error; see logs/web.log"}), 500


# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------

def _payload():
    data = request.get_json(silent=True)
    if data is None:
        data = request.form.to_dict()
    if not isinstance(data, dict):
        raise BadInput("Expected a JSON object")
    return data


def _integer(name, value, low, high):
    if value is None or value == "":
        return None
    try:
        number = int(str(value))
    except ValueError:
        raise BadInput(f"{name} must be a whole number") from None
    if not low <= number <= high:
        raise BadInput(f"{name} must be between {low} and {high}")
    return number


def _clock_time(name, value):
    if value is None or value == "":
        return None
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(value)):
        raise BadInput(f"{name} must be a time like 21:30")
    return str(value)


def _iso_date(value):
    try:
        return Date.fromisoformat(str(value).strip()).isoformat()
    except ValueError:
        raise BadInput("date must look like 2026-06-09") from None


def _notes(value):
    return str(value or "").strip()[:MAX_NOTES] or None


def _upsert(conn, table, row_id, values):
    """Update the given row, or insert one if row_id is None. Returns the id."""
    columns = list(values)
    if row_id is None:
        marks = ", ".join("?" * len(columns))
        return conn.execute(
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({marks})",
            list(values.values()),
        ).lastrowid
    conn.execute(
        f"UPDATE {table} SET {', '.join(c + ' = ?' for c in columns)} WHERE id = ?",
        [*values.values(), row_id],
    )
    return row_id


# ---------------------------------------------------------------------------
# Morning log
# ---------------------------------------------------------------------------

@app.get("/")
def index():
    return render_template("log.html")


@app.post("/log")
def log_morning():
    """
    Store how the night felt. Logging the same night again corrects the first entry.

    The night defaults to last night; pass "date" (the evening it began) for another.
    """
    data = _payload()
    values = {name: _integer(name, data[name], 1, 10) for name in RATINGS if name in data}
    if all(v is None for v in values.values()):
        raise BadInput(f"At least one of {', '.join(RATINGS)} is required")
    if "notes" in data:
        values["notes"] = _notes(data["notes"])
    night = (_iso_date(data["date"]) if data.get("date")
             else (datetime.now().date() - timedelta(days=1)).isoformat())

    with connect(_DB_PATH) as conn:
        session_id = session_for_night(conn, night)
        existing = conn.execute(
            "SELECT id FROM morning_log WHERE session_id = ? ORDER BY id DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        _upsert(conn, "morning_log", existing and existing["id"],
                {**values, "timestamp": utc_iso(), "session_id": session_id})
    return jsonify({"status": "ok", "session_id": session_id, "date": night})


@app.get("/history")
def history():
    """The last 30 days of morning logs, newest first, with that night's score."""
    with connect(_DB_PATH) as conn:
        rows = conn.execute(
            f"""
            SELECT ml.id, ml.timestamp, ml.session_id,
                   ml.recovery, ml.energy, ml.clarity, ml.mood, ml.notes,
                   {", ".join("rs." + f for f in SCORE_FIELDS)},
                   ss.bed_entry, ss.bed_exit, ss.duration_hours
            FROM morning_log ml
            LEFT JOIN latest_scores rs ON rs.session_id = ml.session_id
            LEFT JOIN sleep_sessions ss ON ss.id = ml.session_id
            WHERE ml.timestamp >= ?
            ORDER BY ml.timestamp DESC
            """,
            ((utcnow() - timedelta(days=30)).isoformat(),),
        ).fetchall()
    return jsonify([_with_api_times(r) for r in rows])


# ---------------------------------------------------------------------------
# Evening log
# ---------------------------------------------------------------------------

@app.post("/log/evening")
def log_evening():
    """Store the habits of one evening. Fields that are not sent keep their value."""
    data = _payload()
    if not data.get("date"):
        raise BadInput("date is required")
    day = _iso_date(data["date"])

    parsers = {
        "caffeine_last_dose": _clock_time,
        "screen_off_time": _clock_time,
        "exercise": lambda n, v: _integer(n, int(v) if isinstance(v, bool) else v, 0, 1),
        "exercise_intensity": lambda n, v: _integer(n, v, 1, 10),
        "stress": lambda n, v: _integer(n, v, 1, 10),
        "notes": lambda n, v: _notes(v),
    }
    values = {name: parse(name, data[name]) for name, parse in parsers.items() if name in data}

    with connect(_DB_PATH) as conn:
        existing = conn.execute("SELECT id FROM evening_log WHERE date = ?", (day,)).fetchone()
        row_id = _upsert(conn, "evening_log", existing and existing["id"],
                         {**values, "date": day, "timestamp": utc_iso(),
                          "session_id": session_for_night(conn, day)})
    return jsonify({"success": True, "id": row_id})


def _evening_row(where="", params=()):
    with connect(_DB_PATH) as conn:
        row = conn.execute(
            f"SELECT * FROM evening_log {where} ORDER BY date DESC LIMIT 1", params).fetchone()
    if row is None:
        return jsonify({"error": "No evening log entry"}), 404
    return jsonify(_with_api_times(row))


@app.get("/log/evening")
def log_evening_latest():
    return _evening_row()


@app.get("/log/evening/<date>")
def log_evening_by_date(date):
    return _evening_row("WHERE date = ?", (date,))


@app.get("/log/evening/history")
def log_evening_history():
    with connect(_DB_PATH) as conn:
        rows = conn.execute("SELECT * FROM evening_log ORDER BY date DESC").fetchall()
    return jsonify([_with_api_times(r) for r in rows])


# ---------------------------------------------------------------------------
# Nights
# ---------------------------------------------------------------------------

def _with_api_times(row):
    """Row -> dict, with its UTC timestamps marked as such for the browser."""
    data = dict(row)
    for key in ("timestamp", "bed_entry", "bed_exit"):
        if key in data:
            data[key] = to_api(data[key])
    if data.get("bed_entry"):
        data["date"] = night_date(to_local(data["bed_entry"]))
    return data


def _stage_runs(conn, session_id):
    """Consecutive windows of the same stage merged into {stage, start, end}."""
    rows = conn.execute(
        "SELECT window_start, window_end, stage, probable_rem FROM sleep_stages "
        "WHERE session_id = ? ORDER BY window_start", (session_id,),
    ).fetchall()
    runs = []
    for row in rows:
        stage = row["stage"]
        if stage == "LIGHT_REM":
            stage = "REM" if row["probable_rem"] else "LIGHT"
        if runs and runs[-1]["stage"] == stage and row["window_start"] - runs[-1]["end"] < 60:
            runs[-1]["end"] = row["window_end"]
        else:
            runs.append({"stage": stage, "start": row["window_start"], "end": row["window_end"]})
    return [{"stage": r["stage"], "start": to_api(from_unix(r["start"])),
             "end": to_api(from_unix(r["end"]))} for r in runs]


def _night(session_id):
    """Everything the dashboard shows about one scored night, or None."""
    with connect(_DB_PATH) as conn:
        row = conn.execute(
            f"""
            SELECT ss.id AS session_id, ss.status, ss.bed_entry, ss.bed_exit,
                   ss.duration_hours, rs.low_confidence_pct,
                   {", ".join("rs." + f for f in SCORE_FIELDS)}, nf.features_json
            FROM sleep_sessions ss
            JOIN latest_scores rs ON rs.session_id = ss.id
            LEFT JOIN night_features nf ON nf.session_id = ss.id
            WHERE ss.id = ?
            """, (session_id,),
        ).fetchone()
        if row is None:
            return None
        positives, negatives = load_factors(conn, session_id)
        persistent = load_persistent_factors(conn, session_id)
        window = (row["bed_entry"], row["bed_exit"])
        sensors = conn.execute(
            "SELECT timestamp, temperature, humidity, co2_ppm, voc_index, light_lux "
            "FROM sensor_readings WHERE timestamp >= ? AND timestamp <= ? ORDER BY timestamp",
            window,
        ).fetchall()
        csi = load_csi_windows(conn, *window)
        stages = _stage_runs(conn, session_id)

    night = _with_api_times(row)
    features = json.loads(night.pop("features_json") or "{}")
    return {
        **night,
        "features": {k: features.get(k) for k in SUMMARY_FEATURES},
        "positives": positives,
        "negatives": negatives,
        "persistent_factors": persistent,
        "stages": stages,
        "sensors": [_with_api_times(r) for r in sensors],
        "csi": [_with_api_times(r) for r in csi],
    }


@app.get("/latest")
def latest():
    """The most recent scored night."""
    with connect(_DB_PATH) as conn:
        row = conn.execute(
            "SELECT ss.id FROM sleep_sessions ss JOIN latest_scores rs ON rs.session_id = ss.id "
            "WHERE ss.bed_exit IS NOT NULL ORDER BY ss.bed_entry DESC LIMIT 1").fetchone()
    if row is None:
        return jsonify({"error": "No scores available yet"}), 404
    return jsonify(_night(row["id"]))


@app.get("/sessions/<int:session_id>")
def session_detail(session_id):
    """The same as /latest for any night."""
    night = _night(session_id)
    if night is None:
        return jsonify({"error": "No such scored night"}), 404
    return jsonify(night)


@app.get("/scores")
def scores():
    """Every scored night, oldest first."""
    with connect(_DB_PATH) as conn:
        rows = conn.execute(
            f"""
            SELECT ss.id AS session_id, ss.bed_entry, ss.bed_exit, ss.duration_hours,
                   {", ".join("rs." + f for f in SCORE_FIELDS)}, rs.timestamp
            FROM latest_scores rs
            JOIN sleep_sessions ss ON ss.id = rs.session_id
            WHERE ss.bed_exit IS NOT NULL
            ORDER BY ss.bed_entry
            """
        ).fetchall()
    return jsonify([_with_api_times(r) for r in rows])


@app.get("/insights")
def insights():
    """Which habits and conditions go together with better or worse nights."""
    return jsonify(compute_insights(_DB_PATH))


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

@app.get("/health")
def health():
    """
    Is everything recording? Answers 503 when a service that has run before is silent.

    `state` is what sleepmode is doing; `last_night` how the newest session ended.
    """
    now = time.time()
    with connect(_DB_PATH) as conn:
        beats = conn.execute(
            "SELECT service_name, last_heartbeat, status FROM service_heartbeats "
            "ORDER BY service_name").fetchall()
        state = conn.execute("SELECT state FROM daemon_state WHERE id = 1").fetchone()
        reading = conn.execute(
            "SELECT * FROM sensor_readings ORDER BY timestamp DESC LIMIT 1").fetchone()
        session = conn.execute(
            "SELECT id AS session_id, bed_entry, bed_exit, status FROM sleep_sessions "
            "ORDER BY bed_entry DESC LIMIT 1").fetchone()

    services = [
        {"name": b["service_name"], "status": b["status"],
         "seconds_since_heartbeat": round(now - (b["last_heartbeat"] or 0)),
         "ok": now - (b["last_heartbeat"] or 0) < HEARTBEAT_STALE_SECONDS}
        for b in beats
    ]
    ok = all(s["ok"] for s in services)
    disk = shutil.disk_usage(os.path.dirname(os.path.abspath(_DB_PATH)))
    return jsonify({
        "ok": ok,
        "mock_hardware": MOCK_HARDWARE,
        "state": state["state"] if state else None,
        "services": services,
        "last_sensor_reading": to_api(reading["timestamp"]) if reading else None,
        "last_night": _with_api_times(session) if session else None,
        "disk_free_gb": round(disk.free / 1e9, 1),
    }), 200 if ok else 503


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@app.get("/dashboard")
def dashboard_redirect():
    return redirect("dashboard/")


@app.get("/dashboard/")
@app.get("/dashboard/<path:path>")
def dashboard(path="index.html"):
    if not os.path.isfile(os.path.join(DASHBOARD_DIST, "index.html")):
        return jsonify({"error": "The dashboard is not built. Run: "
                                 "cd dashboard && npm ci && npm run build"}), 404
    return send_from_directory(DASHBOARD_DIST, path)


def main():
    init_db(_DB_PATH)
    try:
        from waitress import serve
    except ImportError:
        app.run(host=APP_HOST, port=APP_PORT)
        return
    log.info("Serving on http://%s:%s", APP_HOST, APP_PORT)
    serve(app, host=APP_HOST, port=APP_PORT, threads=4)


if __name__ == "__main__":
    main()
