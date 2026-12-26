#!/usr/bin/env python3
"""
SCD40 CO2 sensor forced-recalibration tool.

Place the sensor near an open window or outdoors, stop the logger, then run:
    sudo systemctl stop basecamp-logger
    python3 server/calibrate_scd40.py
    sudo systemctl start basecamp-logger

The script takes 6 readings over ~3 minutes, then performs forced recalibration
(FRC) if their mean is within TOLERANCE ppm of outdoor air. If it is not, the
sensor is likely indoors or a counterfeit chip, and nothing is changed.

    python3 server/calibrate_scd40.py --dry-run   # simulate, no I2C calls
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from server.config import I2C_BUS, SCD40_ADDR

ATMOSPHERIC_CO2 = 425       # ppm, global average (2025)
TOLERANCE = 100             # ppm, acceptable deviation for a safe calibration
N_READINGS = 6
INTERVAL_S = 30             # seconds between readings
READ_TIMEOUT_S = 15         # a new sample arrives every 5 s
SIMULATED_READINGS = [424, 427, 421, 429, 423, 426]


def in_range(mean):
    return abs(mean - ATMOSPHERIC_CO2) <= TOLERANCE


def _next_reading(sensor):
    """Wait for the next sample and return (co2, temperature, humidity)."""
    deadline = time.monotonic() + READ_TIMEOUT_S
    while time.monotonic() < deadline:
        reading = sensor.read()
        if reading:
            return reading
        time.sleep(0.5)
    raise OSError("SCD40 delivered no reading; check the wiring")


def calibrate_real():
    """Returns the process exit code."""
    from server.sensors import SCD40, I2CBus

    print(f"Initialising SCD40 on I2C bus {I2C_BUS} (addr 0x{SCD40_ADDR:02X})...")
    sensor = SCD40(I2CBus(I2C_BUS))
    sensor.start()
    try:
        print(f"Taking {N_READINGS} readings at {INTERVAL_S}s intervals.\n")
        readings = []
        for i in range(1, N_READINGS + 1):
            time.sleep(INTERVAL_S)
            sensor.read()   # drop the sample that has been waiting
            co2, temperature, humidity = _next_reading(sensor)
            print(f"  Reading {i}/{N_READINGS}: {co2} ppm  "
                  f"({temperature:.1f}°C  {humidity:.0f}% RH)")
            readings.append(co2)

        mean = sum(readings) / len(readings)
        print(f"\nMean CO2: {mean:.0f} ppm (accepted: {ATMOSPHERIC_CO2} ± {TOLERANCE})")
        if not in_range(mean):
            print("\nNot calibrating. Either the sensor is measuring indoor air, or it is a "
                  "counterfeit\nchip with a drifted reference. Take it outdoors and retry.")
            return 1

        print(f"Running forced recalibration at {ATMOSPHERIC_CO2} ppm...")
        correction = sensor.force_recalibration(ATMOSPHERIC_CO2)
        print(f"Correction applied: {correction:+d} ppm")
        print("\nDone. Start the logger again: sudo systemctl start basecamp-logger")
        return 0
    finally:
        sensor.stop()


def calibrate_dry_run():
    from server.sensors import word

    print("=== DRY RUN, no I2C calls ===\n")
    for i, co2 in enumerate(SIMULATED_READINGS, 1):
        print(f"  Reading {i}/{N_READINGS}: {co2} ppm  (simulated)")
    mean = sum(SIMULATED_READINGS) / len(SIMULATED_READINGS)
    print(f"\nMean CO2: {mean:.0f} ppm: {'PASS' if in_range(mean) else 'FAIL'}")
    command = " ".join(f"0x{b:02X}" for b in [0x36, 0x2F] + word(ATMOSPHERIC_CO2))
    print(f"Would send forced recalibration: {command}")
    return 0


def main():
    parser = argparse.ArgumentParser(
        description=f"Calibrate the SCD40 against outdoor air ({ATMOSPHERIC_CO2} ppm).")
    parser.add_argument("--dry-run", action="store_true",
                        help="show what would happen without touching the sensor")
    args = parser.parse_args()
    try:
        return calibrate_dry_run() if args.dry_run else calibrate_real()
    except (ImportError, OSError) as e:
        print(f"ERROR: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
