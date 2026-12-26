"""
Sensor logger daemon -- samples the environmental sensors once a second and
writes one averaged row to sensor_readings every SENSOR_INTERVAL_SECONDS.

A sensor that fails is stored as NULL. Synthetic readings are only ever written
in mock mode, so a wiring fault can't pass for a quiet, healthy bedroom.
"""
import math
import os
import random
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from server.config import (
    DB_PATH, I2C_BUS, MOCK_HARDWARE, SENSOR_INTERVAL_SECONDS, TEMP_OFFSET_C,
)
from server.daemon import Heartbeat, on_shutdown, setup_logging
from server.db import connect, init_db
from server.sensors import BH1750, SCD40, SGP40, SHT40, I2CBus
from server.timeutil import utc_iso

try:
    # Expects exactly one raw sample per second
    from sensirion_gas_index_algorithm.voc_algorithm import VocAlgorithm
except ImportError:
    VocAlgorithm = None

log = setup_logging("logger")

FIELDS = ("temperature", "humidity", "co2_ppm", "voc_index", "light_lux", "max_lux")


def _mean(values, digits=2):
    return round(sum(values) / len(values), digits) if values else None


# ---------------------------------------------------------------------------
# Sensor sources: sample() once a second, collect() once per stored row
# ---------------------------------------------------------------------------
class MockSensors:
    """Plausible bedroom drift: CO2 climbing, one light spike three hours in."""

    def __init__(self):
        self._start = time.monotonic()
        self._temp, self._humidity, self._voc = 20.0, 55.0, 100.0

    def sample(self):
        pass

    def collect(self):
        hours = (time.monotonic() - self._start) / 3600.0
        self._temp = max(19.0, min(21.0, self._temp + random.uniform(-0.05, 0.05)))
        self._humidity = max(45.0, min(60.0, self._humidity + random.uniform(-0.1, 0.1)))
        self._voc = max(80.0, min(120.0, self._voc + random.uniform(-2, 2)))
        # Exhaled CO2 levels off as the room leaks
        co2 = 450.0 + 700.0 * (1 - math.exp(-hours / 3.0)) + random.uniform(-15, 15)
        light = random.uniform(50, 70) if 2.9 <= hours <= 3.1 else random.uniform(0, 0.5)
        return {
            "temperature": round(self._temp, 2),
            "humidity": round(self._humidity, 2),
            "co2_ppm": round(co2, 1),
            "voc_index": round(self._voc, 1),
            "light_lux": round(light, 2),
            "max_lux": round(light * random.uniform(1.0, 1.2), 2),
        }


class RealSensors:
    """The four I2C sensors. Each one fails, and recovers, on its own."""

    CLIMATE_EVERY = 5     # seconds between SHT40 and SCD40 reads
    RECONNECT_EVERY = 30

    def __init__(self, bus=None):
        self._bus = bus
        self._devices = None
        self._voc = VocAlgorithm() if VocAlgorithm else None
        if self._voc is None:
            log.warning("sensirion-gas-index-algorithm not installed; voc_index stays empty")
        self._ticks = 0
        self._climate = (25.0, 50.0)   # latest temperature/RH, for SGP40 compensation
        self._samples = {}
        self._failing = {}

    def _connect(self):
        if self._devices is None:
            bus = self._bus or I2CBus(I2C_BUS)
            self._devices = (SHT40(bus), BH1750(bus), SCD40(bus), SGP40(bus))
        return self._devices

    def _try(self, name, read):
        """Run one read, logging when a sensor starts or stops failing, not every second."""
        try:
            value = read()
        except Exception as e:
            if not self._failing.get(name):
                log.error(f"{name} read failed: {e}")
            self._failing[name] = True
            return None
        if self._failing.pop(name, False):
            log.info(f"{name} is responding again")
        return value

    def _add(self, field, value):
        if value is not None:
            self._samples.setdefault(field, []).append(value)

    def sample(self):
        tick, self._ticks = self._ticks, self._ticks + 1
        if self._devices is None:
            if tick % self.RECONNECT_EVERY:
                return
            if self._try("I2C bus", self._connect) is None:
                return
        sht40, bh1750, scd40, sgp40 = self._devices

        if tick % self.CLIMATE_EVERY == 0:
            climate = self._try("SHT40", sht40.read)
            if climate:
                self._climate = climate
                self._add("temperature", climate[0] - TEMP_OFFSET_C)
                self._add("humidity", climate[1])
            co2 = self._try("SCD40", scd40.read)
            if co2 and co2[0] > 0:
                self._add("co2_ppm", co2[0])

        self._add("light_lux", self._try("BH1750", bh1750.read))
        temperature, humidity = self._climate
        raw = self._try("SGP40", lambda: sgp40.read(humidity, temperature))
        if raw is not None and self._voc is not None:
            index = self._voc.process(raw)
            if index > 0:   # 0 while the algorithm warms up
                self._add("voc_index", index)

    def collect(self):
        samples, self._samples = self._samples, {}
        row = {field: _mean(samples.get(field)) for field in FIELDS if field != "max_lux"}
        lux = samples.get("light_lux")
        row["max_lux"] = round(max(lux), 2) if lux else None
        return row

    @property
    def status(self):
        return "failing: " + ", ".join(sorted(self._failing)) if self._failing else "running"


# ---------------------------------------------------------------------------
# Power supply check (both ESP32 nodes share the Pi's USB supply in v4)
# ---------------------------------------------------------------------------
def _check_undervoltage():
    try:
        value = subprocess.run(
            ["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=3,
        ).stdout.strip()
        if "=" not in value:
            return
        if int(value.split("=")[1], 16) & 0x1:   # bit 0: under-voltage right now
            log.warning(
                f"Pi undervoltage detected ({value}). Both ESP32 nodes share the Pi USB "
                "supply in v4 -- use the official 5V/3A adapter and 20AWG cable for Node 2."
            )
        else:
            log.info(f"Power supply OK ({value})")
    except Exception as e:
        log.debug(f"vcgencmd check skipped: {e}")


# ---------------------------------------------------------------------------
# Daemon
# ---------------------------------------------------------------------------
_running = True


def _stop():
    global _running
    log.info("Shutting down")
    _running = False


def _write_reading(row):
    try:
        with connect(DB_PATH) as conn:
            conn.execute(
                f"INSERT INTO sensor_readings (timestamp, {', '.join(FIELDS)}) "
                f"VALUES (?{', ?' * len(FIELDS)})",
                (utc_iso(), *(row.get(field) for field in FIELDS)),
            )
        return True
    except Exception as e:
        log.error(f"DB write failed, reading dropped: {e}")
        return False


def run():
    on_shutdown(_stop)
    init_db(DB_PATH)

    if MOCK_HARDWARE:
        sensors = MockSensors()
    else:
        _check_undervoltage()
        sensors = RealSensors()
    log.info(f"Sensor logger started -- {'MOCK' if MOCK_HARDWARE else f'I2C bus {I2C_BUS}'}")

    heartbeat = Heartbeat("logger", DB_PATH)
    heartbeat.ready()

    next_tick = time.monotonic()
    next_row = next_tick   # first row straight away in mock mode, after a few samples otherwise
    if not MOCK_HARDWARE:
        next_row += SENSOR_INTERVAL_SECONDS

    while _running:
        sensors.sample()
        now = time.monotonic()
        if now >= next_row:
            next_row = max(next_row + SENSOR_INTERVAL_SECONDS, now)
            row = sensors.collect()
            if any(value is not None for value in row.values()):
                _write_reading(row)
        heartbeat.beat(getattr(sensors, "status", "running"))

        # Absolute schedule: the VOC algorithm needs a steady 1 Hz
        next_tick = max(next_tick + 1.0, time.monotonic())
        while _running and time.monotonic() < next_tick:
            time.sleep(min(0.2, max(0.0, next_tick - time.monotonic())))

    log.info("Sensor logger stopped")


if __name__ == "__main__":
    run()
