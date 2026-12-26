"""
Single source of truth for Basecamp constants.

Every UPPER_CASE value below can be overridden without editing this file, either
with an environment variable or a line in ``basecamp.env`` at the repo root
(git-ignored; written by pi_setup.sh). Names are prefixed with ``BASECAMP_``:

    BASECAMP_MOCK_HARDWARE=false
    BASECAMP_NTFY_TOPIC=basecamp-3f9a1c...
    BASECAMP_BEDTIME_WINDOW_START=22

Environment variables win over basecamp.env, which wins over the defaults here.
"""
import json as _json
import logging as _logging
import os as _os

ROOT_DIR = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))

# ---------------------------------------------------------------------------
# Paths (relative overrides are resolved against ROOT_DIR)
# ---------------------------------------------------------------------------
DB_PATH = "data/basecamp.db"
AUDIO_DIR = "data/audio"
MODEL_DIR = "data"
LOG_DIR = "logs"
DASHBOARD_DIST = "dashboard/dist"

# ---------------------------------------------------------------------------
# Hardware
# ---------------------------------------------------------------------------
# True generates synthetic data everywhere. pi_setup.sh turns it off on the Pi.
MOCK_HARDWARE = True

# CSI UDP -- must match the target port flashed by firmware/provision.py
CSI_UDP_PORT = 5500
CSI_UDP_HOST = "0.0.0.0"

# LD2410C radar (UART)
RADAR_SERIAL_PORT = "/dev/ttyAMA0"
RADAR_BAUD_RATE = 256000
RADAR_SAMPLE_SECONDS = 1.0   # the radar reports ~10 Hz; store one row per second

# I2C sensors
I2C_BUS = 1
SHT40_ADDR = 0x44
BH1750_ADDR = 0x23
SCD40_ADDR = 0x62
SGP40_ADDR = 0x59
DS3231_ADDR = 0x68   # RTC module; provides offline timekeeping (fake-hwclock must be disabled)
SENSOR_INTERVAL_SECONDS = 30
TEMP_OFFSET_C = 0.0  # subtracted from the SHT40 reading (enclosure self-heating)

# INMP441 microphone (I2S)
AUDIO_SAMPLE_RATE = 16000
AUDIO_CHUNK_SECONDS = 30
SILENCE_THRESHOLD = 0.01
SNORE_THRESHOLD = 0.05
SNORE_FREQ_LOW = 60
SNORE_FREQ_HIGH = 500

# Node power: both ESP32 nodes draw from Pi USB-A ports (no hub).
# Combined peak ~0.8A, within Pi 4's 1.2A USB budget.
NODE2_USB_POWER = True   # Node 2 powered from Pi USB-A via 5m 20AWG cable

# ---------------------------------------------------------------------------
# GPIO (BCM numbering). See hardware/wiring.md for the full pin map.
# In use elsewhere: 2/3 I2C, 14/15 UART, 7-11 SPI0, 18-21 I2S.
# ---------------------------------------------------------------------------
SCREEN_WIDTH = 240
SCREEN_HEIGHT = 320
SCREEN_SPI_PORT = 0
SCREEN_SPI_DEVICE = 0
SCREEN_DC_PIN = 24
SCREEN_RESET_PIN = 25
SCREEN_BACKLIGHT_PIN = 22   # not GPIO 24, which is the SPI DC line
SCREEN_ROTATION = 0         # 0 or 180: which short edge of the portrait screen is up
SCREEN_MOCK_SCALE = 2
SCREEN_IDLE_TIMEOUT_S = 60  # backlight off this long after a tap or a dismissed screen
TOUCH_CS_PIN = 7            # SPI0 CE1
TOUCH_IRQ_PIN = 17
TOUCH_X_MIN = 200
TOUCH_X_MAX = 3800
TOUCH_Y_MIN = 200
TOUCH_Y_MAX = 3800
TOUCH_SWAP_XY = False
TOUCH_INVERT_X = False
TOUCH_INVERT_Y = False
BUTTON_PIN = 26

# Recovery glow LED (RGB common-cathode, via resistors). These were 16/20/21, but
# GPIO 20 is the microphone's I2S data line, 21 the I2S output, and 16 belongs to the
# googlevoicehat-soundcard overlay that drives the microphone.
GLOW_R_PIN = 6    # header pin 31
GLOW_G_PIN = 12   # header pin 32
GLOW_B_PIN = 13   # header pin 33

# Score out of 100. The screen, the dashboard and the LED share these colours.
GLOW_GREEN_THRESHOLD = 70   # >= 70 green
GLOW_AMBER_THRESHOLD = 40   # 40-69 amber, below 40 red

# ---------------------------------------------------------------------------
# Notifications (ntfy). Anyone who knows the topic can read it, so give it an
# unguessable name on a real install.
# ---------------------------------------------------------------------------
NTFY_TOPIC = "basecamp-recovery"
NTFY_SERVER = "https://ntfy.sh"
NTFY_ENABLED = None   # None = on with real hardware, off in mock mode
APP_BASE_URL = ""     # e.g. http://basecamp.local:5000 -- adds a tap-through link

# ---------------------------------------------------------------------------
# Web app
# ---------------------------------------------------------------------------
APP_HOST = "0.0.0.0"
APP_PORT = 5000

# ---------------------------------------------------------------------------
# Sleep mode timing (hours are local time)
# ---------------------------------------------------------------------------
BEDTIME_WINDOW_START = 21
BEDTIME_WINDOW_END = 3      # crosses midnight
PRESENCE_ARM_MINUTES = 2
BEDTIME_PROMPT_TIMEOUT_MINUTES = 5
BEDTIME_SNOOZE_MINUTES = 30
AUTO_RECORD_MINUTES = 15
WAKE_ABSENCE_MINUTES = 15
WAKE_EARLIEST_HOUR = 5
MIN_SLEEP_HOURS = 4
MAX_SESSION_HOURS = 16      # a recording older than this is closed, never resumed

# ---------------------------------------------------------------------------
# Scoring / models
# ---------------------------------------------------------------------------
RECOVERY_WEIGHTS = {
    "architecture": 0.40,
    "continuity": 0.25,
    "breathing": 0.20,
    "environment": 0.15,
}
ANOMALY_MIN_NIGHTS = 60       # Isolation Forest from here on
ANOMALY_MAD_MIN_NIGHTS = 7    # robust z-scores from here on
INSIGHTS_MIN_NIGHTS = 14      # paired nights needed before reporting a correlation

# Sleep stage classifier. Movement is relative to the night's own noise floor.
MOVEMENT_THRESHOLD_LOW = 0.05
MOVEMENT_THRESHOLD_HIGH = 0.30
DEEP_BREATHING_MIN = 10
DEEP_BREATHING_MAX = 15
REGULARITY_THRESHOLD_HIGH = 0.70
REGULARITY_THRESHOLD_LOW = 0.40
DEEP_RUN_MIN_WINDOWS = 4
STAGING_MIN_NIGHTS_ML = 14

# ---------------------------------------------------------------------------
# Retention -- raw signals are large, derived nightly results are kept forever
# ---------------------------------------------------------------------------
AUDIO_RETENTION_DAYS = 7
CSI_RAW_RETENTION_DAYS = 7    # csi_variance: ~1.1 million rows a night; not backed up
RADAR_RETENTION_DAYS = 60
BACKUP_RETENTION = 14

# ---------------------------------------------------------------------------
# Watchdog / health
# ---------------------------------------------------------------------------
WATCHDOG_INTERVAL_SECONDS = 15   # systemd units use WatchdogSec=60
HEARTBEAT_INTERVAL_SECONDS = 60
HEARTBEAT_STALE_SECONDS = 180


# ---------------------------------------------------------------------------
# Overrides
# ---------------------------------------------------------------------------
_PREFIX = "BASECAMP_"
_PATH_KEYS = ("DB_PATH", "AUDIO_DIR", "MODEL_DIR", "LOG_DIR", "DASHBOARD_DIST")


def _read_env_file(path):
    """Parse KEY=VALUE lines; '#' comments, blank lines and quotes are allowed."""
    values = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                    value = value[1:-1]
                values[key.strip()] = value
    except OSError:
        pass
    return values


def _coerce(raw, default):
    """Convert an override string to the type of the default it replaces."""
    if isinstance(default, bool) or default is None:
        lowered = raw.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off"):
            return False
        raise ValueError(f"expected true/false, got {raw!r}")
    if isinstance(default, int):
        return int(raw, 0)
    if isinstance(default, float):
        return float(raw)
    if isinstance(default, dict):
        return _json.loads(raw)
    return raw


def _apply_overrides(namespace, overrides):
    for key, raw in overrides.items():
        name = key[len(_PREFIX):]
        if not key.startswith(_PREFIX) or name not in namespace or not name.isupper():
            continue
        try:
            namespace[name] = _coerce(raw, namespace[name])
        except ValueError as e:
            _logging.getLogger("config").error("Ignoring %s: %s", key, e)


ENV_FILE = _os.environ.get("BASECAMP_ENV_FILE", _os.path.join(ROOT_DIR, "basecamp.env"))
_apply_overrides(globals(), {**_read_env_file(ENV_FILE), **_os.environ})

for _key in _PATH_KEYS:
    globals()[_key] = _os.path.join(ROOT_DIR, globals()[_key])   # no-op for absolute paths
