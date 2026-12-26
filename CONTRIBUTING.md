# Contributing to Basecamp

Basecamp is a single-person research project and the primary audience for this guide is the author returning to the code after a gap, or anyone reviewing the implementation for educational purposes. External contributions are welcome but this is not a maintained open-source library.

## Hardware requirements

The overnight daemons require a Raspberry Pi 4, two ESP32-S3 nodes, a 24GHz mmWave radar module, an I2S microphone, and four I2C sensors. None of this hardware is needed to develop, test, or extend the pipeline code. The `MOCK_HARDWARE = True` flag in `server/config.py` causes all daemons to generate realistic synthetic data instead of reading from physical sensors.

## Development setup

These steps work on macOS, Linux, and Windows without any hardware attached.

```bash
# Clone the repository
git clone <repo-url>
cd basecamp

# Create and activate a virtual environment
python3 -m venv venv
source venv/bin/activate        # Linux / macOS
# venv\Scripts\activate         # Windows

# Install dependencies (requirements-dev.txt adds pytest, ruff and the notebook libraries)
pip install -r requirements-dev.txt

# Generate synthetic nights, creating the database if needed
python pipeline/simulate.py --nights 30

# Run the morning pipeline against all of them
python pipeline/batch.py --all --no-notify

# Start the web app (port 5000)
python morning/app.py

# Start the React dashboard development server (port 5173, uses the web app's API)
cd dashboard && npm ci && npm run dev
```

Verify the setup is working by checking that `python pipeline/batch.py` completes without errors and prints a recovery score between 0 and 100.

## Running the tests

```bash
# All Python tests (about half a minute), no hardware needed
python -m pytest

# One file
python -m pytest pipeline/test_staging.py -v

# Lint
ruff check .

# Dashboard
cd dashboard && npm run lint && npm test && npm run build
```

The same checks run on GitHub for every pull request and every push to `main` (`.github/workflows/ci.yml`). Tests use temporary databases and never touch `data/`.

## Architecture overview

The overnight daemons write to SQLite while the subject sleeps. When the night ends, `server/sleepmode.py` runs `pipeline/batch.py` as a subprocess. The batch pipeline runs its steps in sequence and continues on per-step failure so a single broken step does not suppress the morning report. The Flask app at `morning/app.py` serves the dashboard and accepts subjective morning ratings.

See `docs/adr/` for the reasoning behind every significant design choice. Reading the ADRs before making a structural change is strongly recommended.

## Architecture decision records

Significant design decisions are documented as ADRs in `docs/adr/`. Each ADR covers context, options considered, the decision made, the reasoning, and consequences. When a change affects a decision that was previously documented, update the relevant ADR or write a new one superseding it. The ADR numbering is sequential.

## Code style

- Python files follow PEP 8 with a 100-character line limit.
- All pipeline step functions take `(session_id: int, db_path: str)` and return a result dict.
- Database connections are always obtained via `server/db.py`: `with connect(db_path) as conn:` commits and closes, `get_connection(db_path)` returns a plain connection for long-lived use. Both set `row_factory = sqlite3.Row`. Do not create connections directly with `sqlite3.connect`.
- Hardware-specific imports (`smbus2`, `pyserial`, `sounddevice`, `RPi.GPIO`) are wrapped in `try/except ImportError` so files import cleanly on non-Pi machines.
- Timestamps in the database are UTC (`server/timeutil.py`); convert to local time only for display.
- A value that was not measured is `None`. Never substitute a typical one.
- `server/config.py` is the single source of truth for thresholds, I2C addresses, pin numbers, and other constants. Do not hardcode sensor addresses or GPIO numbers in module code.

## Data privacy

`basecamp.env` holds the notification topic and hotspot password and is git-ignored too.

The database at `data/basecamp.db` contains personal biometric data. It is excluded from version control via `.gitignore`. Do not commit any file from `data/` unless it is a schema file or a synthetic test fixture.

MESA Sleep dataset files, if used for transfer learning, are subject to a Data Use Agreement. Raw MESA files must not be committed to this repository. Pretrained model weights derived from MESA data may be committed. See `docs/adr/ADR-010-mesa-transfer-learning.md` for the full terms.

## Acknowledgements

Sleep staging transfer learning uses the MESA Sleep dataset from the National Sleep Research Resource. Required acknowledgement: "NSRR R24 HL114473: NHLBI National Sleep Research Resource."
