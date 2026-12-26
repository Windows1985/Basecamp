# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this project is

Basecamp is a passive overnight sleep monitoring system running on a Raspberry Pi 4. Five overnight daemons collect raw sensor data continuously; at bed-exit a morning batch pipeline runs feature extraction, recovery scoring, anomaly detection, and pushes a push notification via ntfy.sh. A Flask API and React dashboard visualise results.

## Development commands

```bash
# Install everything, including pytest, ruff and the notebook libraries
pip install -r requirements-dev.txt        # runtime only: requirements.txt; Pi: requirements-pi.txt

# Generate synthetic nights (creates data/basecamp.db if needed)
python pipeline/simulate.py --nights 30

# Run the morning pipeline: latest session, one session, or every session
python pipeline/batch.py
python pipeline/batch.py --session 3 --db data/basecamp.db
python pipeline/batch.py --all --no-notify

# Tests and lint (CI runs the same, see .github/workflows/ci.yml)
python -m pytest
python -m pytest pipeline/test_staging.py -v
ruff check .

# Web app: log form, API and built dashboard (port 5000)
python morning/app.py

# Dashboard dev server (port 5173, proxies the API to port 5000)
cd dashboard && npm ci && npm run dev
cd dashboard && npm run lint && npm test && npm run build
```

## Hardware mock mode

`server/config.py` contains `MOCK_HARDWARE = True`. All daemons check this flag and generate realistic synthetic data when it is `True`. On the Pi, `pi_setup.sh` turns it off through `basecamp.env`. With real hardware nothing may write synthetic data: a failed sensor gives `None`. Hardware-specific imports (`smbus2`, `pyserial`, `sounddevice`, etc.) are wrapped in `try/except` so every file imports cleanly on Windows/Mac even without the libraries installed.

## Architecture

### Data flow

```
[Hardware] → [Overnight daemons] → [SQLite DB] → [Morning pipeline] → [ntfy + Dashboard]
```

1. `server/logger.py`: every 30 s reads SHT40/BH1750/SCD40/SGP40 (drivers in `server/sensors.py`) into `sensor_readings`
2. `server/presence.py`: parses LD2410C radar frames into `radar_events`, one row a second. Handles sessions only when sleepmode has no recent heartbeat
3. `server/audio.py`: records 30 s chunks from the INMP441, classifies them as silence/ambient/snore, saves Opus files, writes `audio_chunks`
4. `server/csi_ingest.py`: receives CSI over UDP from the two ESP32-S3 nodes and writes 20 Hz `csi_signals` (gain-independent, ADR-015); `pipeline/csi.py` turns that into 30 s `csi_readings` in the morning
5. `server/sleepmode.py`: state machine that owns `sleep_sessions`, the touchscreen (`server/screen.py`) and the glow LED, and spawns `pipeline/batch.py` when the night ends
6. `pipeline/batch.py`: morning orchestrator: backup, calibration, CSI and features, staging, score, trends and attribution, anomaly, report, then retraining and pruning
7. `morning/app.py`: Flask API, log form and built dashboard

Shared helpers: `server/timeutil.py` (UTC storage, local display, `night_date`), `server/notify.py` (ntfy), `server/daemon.py` (logging, shutdown, heartbeat and watchdog), `server/sessions.py` (session queries).

### Database

All tables live in `data/basecamp.db` (SQLite). Schema DDL is in `server/schema.sql`. Always connect through `server/db.py`: `with connect(db_path) as conn:` commits and closes, `get_connection(db_path)` is for long-lived connections. Both set `row_factory = sqlite3.Row`. Initialise with `init_db(DB_PATH)`. Tables: `sensor_readings`, `csi_readings`, `radar_events`, `audio_chunks`, `sleep_sessions`, `morning_log`, `evening_log`, `recovery_scores`, `shap_values`, `csi_signals`, `sleep_stages`, `night_features`, `feature_trends`, `personal_thresholds`, `service_heartbeats`, `daemon_state`, `daemon_failures`. Read scores through the view `latest_scores`, because a re-processed night can have several rows.

Timestamps are naive UTC ISO strings. A value that was not measured is NULL, never a typical value.

### Pipeline internals

Each step is a standalone importable function that takes `(session_id, db_path)`:

| Module | Entry point | Output |
|--------|-------------|--------|
| `pipeline/features.py` | `extract_features()` | dict of 20+ metrics |
| `pipeline/score.py` | `calculate_recovery_score()` | dict with 4 subscores + total (0-100) |
| `pipeline/attribution.py` | `generate_attribution()` | (positives list, negatives list) |
| `pipeline/staging.py` | `classify_session()` | stage metrics, rows in `sleep_stages` |
| `pipeline/trends.py` | `compute_trends()` | rows in `feature_trends`; takes today's features too |
| `pipeline/anomaly.py` | `detect_anomaly()` | (bool, description) |
| `pipeline/calibrate.py` | personal thresholds | rows in `personal_thresholds`, from 7 nights |
| `pipeline/insights.py` | `compute_insights(db_path)` | habit and night correlations, from 14 nights |
| `pipeline/report.py` | `generate_report()` | formatted string, also POSTs to ntfy |

`batch.py` runs all steps in order and continues on per-step failure, collecting errors in a summary dict — never abort the whole pipeline for a single step.

### Recovery scoring weights

Architecture 40 % · Continuity 25 % · Breathing 20 % · Environment 15 % — all weights live in `RECOVERY_WEIGHTS` in `server/config.py`. Unmeasured parts are left out and the rest is re-weighted; below half of the weight the total is `None`.

### Anomaly detection

Robust z-scores against earlier nights from 7 nights on, plus a scikit-learn `IsolationForest` from 60. It is fitted on demand; there is no model file. The night being judged is never in its own baseline.

### Flask API endpoints

`GET /`: morning and evening log form  
`POST /log`: morning ratings (recovery/energy/clarity/mood 1-10 + notes)  
`POST /log/evening`, `GET /log/evening`, `/log/evening/<date>`, `/log/evening/history`: evening log  
`GET /history`: last 30 days of logs + scores  
`GET /latest`, `GET /sessions/<id>`: one night: scores, factors, stages, time series  
`GET /scores`: all scored sessions for the trends view  
`GET /insights`: correlations  
`GET /health`: service heartbeats, disk space  
`GET /dashboard/`: the built dashboard  

HTTP basic auth with `APP_PASSWORD` when it is set (`pi_setup.sh` generates one; the Pi itself is exempt). No HTTPS and no CORS: trusted home network only.

### Notifications

All pushes go through `server/notify.py` to `NTFY_TOPIC` on `NTFY_SERVER`. Off in mock mode unless `NTFY_ENABLED` is set. `pi_setup.sh` generates an unguessable topic.

## Key config values (`server/config.py`)

Every constant can be overridden with a `BASECAMP_<NAME>` environment variable or a line in `basecamp.env` at the repo root (git-ignored).

`DB_PATH`, `I2C_BUS`, sensor I2C addresses, `RADAR_SERIAL_PORT` / `RADAR_BAUD_RATE`, `AUDIO_SAMPLE_RATE` / `AUDIO_CHUNK_SECONDS`, `SILENCE_THRESHOLD`, `SNORE_THRESHOLD`, `SNORE_FREQ_LOW/HIGH`, `MIN_SLEEP_HOURS`, `MOCK_HARDWARE`.

## Running on the Pi

```bash
# Install and configure everything (needs ethernet: WiFi becomes the ESP32 hotspot)
sudo bash pi_setup.sh                 # --no-hotspot leaves WiFi alone, --offline skips the cable check

# Check every wired part and say what to do about each fault
venv/bin/python3 server/selftest.py

# Flash an ESP32 node (prebuilt firmware)
python firmware/flash.py --port PORT --node-id 1

# Services installed from systemd/
systemctl status 'basecamp-*'

# Or run all six services in the foreground (Ctrl-C stops them)
bash server/startup.sh
```

Logs rotate into `logs/` (`.gitkeep` keeps the directory tracked). Audio files are saved under `data/audio/`.

## Simulating a full session (no hardware)

```bash
python pipeline/simulate.py --nights 30
python pipeline/batch.py --all --no-notify
(cd dashboard && npm ci && npm run build)
python morning/app.py                # http://localhost:5000/dashboard/
```

## Conventions

- Design decisions are recorded in `docs/adr/`; ADR-013 (data integrity) and ADR-014 (analysis rules) cover the software. Update them when a decision changes.
- Tests live next to the code (`server/test_*.py`, `pipeline/test_*.py`); tests that span modules are in `tests/`. Fixtures are in `conftest.py`.
- The enclosure (ADR-016) is drawn in 3D Builds. `hardware/enclosure/source/` is a copy of its text files, `print/` and `step/` are exports: change the model first, then export again.
- `data/` holds personal biometric data. Never commit anything from it.
