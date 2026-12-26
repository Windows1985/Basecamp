"""
Checks every wired part of a real device and says what to do about each fault.

    venv/bin/python3 server/selftest.py              # everything
    venv/bin/python3 server/selftest.py radar nodes  # only these
    venv/bin/python3 server/selftest.py --list

It stops the Basecamp services while it runs, because they hold the same hardware, and
starts them again afterwards. Never uses synthetic data, whatever MOCK_HARDWARE says.
"""
import argparse
import os
import socket
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from server import config
from server.sensors import BH1750, SCD40, SGP40, SHT40, I2CBus
from server.timeutil import utc_iso, utcnow

SERVICES = [f"basecamp-{name}" for name in ("logger", "presence", "audio", "csi", "sleepmode")]
EXPECTED_NODES = ("node_1", "node_2")


class Fault(Exception):
    """What is wrong, and what to do about it."""

    def __init__(self, problem, advice=""):
        super().__init__(problem)
        self.advice = advice


# ── Checks: each returns a line for the report or raises Fault ────────────────

def check_power():
    out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=5)
    flags = int(out.stdout.split("=")[1], 16)
    if flags & 0x1:
        raise Fault("the supply voltage is too low right now",
                    "Use the official Raspberry Pi supply; power node 2 from its own charger.")
    if flags & 0x10000:
        return "fine now, but the voltage was too low at some point since the start"
    return "supply voltage is fine"


def _read_sensor(read, wiring):
    try:
        return read()
    except OSError as e:
        raise Fault(f"no answer ({e})", wiring) from None


POD_ADVICE = "Check that its cable clicks in at both ends. If all sensors are missing: SDA to " \
             "pin 3, SCL to pin 5, 3.3 V to pin 1, GND to pin 9."


def _between(value, low, high, unit, what):
    if not low <= value <= high:
        raise Fault(f"{what} reads {value:g} {unit}, which cannot be right",
                    "Replace the sensor if this stays.")


def check_climate(bus=None):
    temperature, humidity = _read_sensor(SHT40(bus or I2CBus(config.I2C_BUS)).read, POD_ADVICE)
    _between(temperature, 0, 45, "°C", "it")
    return f"{temperature:.1f} °C, {humidity:.0f} % humidity"


def check_light(bus=None):
    lux = _read_sensor(BH1750(bus or I2CBus(config.I2C_BUS)).read, POD_ADVICE)
    return f"{lux:.0f} lux"


def check_voc(bus=None):
    raw = _read_sensor(SGP40(bus or I2CBus(config.I2C_BUS)).read, POD_ADVICE)
    return f"raw signal {raw}; the index settles within a day"


def check_co2(bus=None, wait=time.sleep):
    sensor = SCD40(bus or I2CBus(config.I2C_BUS))
    _read_sensor(sensor.data_ready, POD_ADVICE)
    sensor.start()
    for _ in range(9):          # the first sample takes 5 s
        wait(1)
        sample = _read_sensor(sensor.read, POD_ADVICE)
        if sample and sample[0]:
            _between(sample[0], 300, 10000, "ppm", "it")
            return f"{sample[0]} ppm"
    raise Fault("it answers, but gives no measurement", "Power the Pi off and on again.")


def check_clock(rtc=Path("/sys/class/rtc/rtc0")):
    try:
        name = (rtc / "name").read_text().strip()
        seconds = int((rtc / "since_epoch").read_text())
    except OSError:
        raise Fault("no clock chip found", "Check the clock board's cable, then reboot: "
                    "its driver only loads at the start.") from None
    difference = abs(seconds - time.time())
    if difference > 5:
        raise Fault(f"{name} is {difference:.0f} s off",
                    "Connect the internet, wait a minute, run: sudo hwclock -w")
    return f"{name} agrees with the system time"


def check_radar(seconds=6):
    from server.presence import SerialRadar
    radar, until = SerialRadar(), time.monotonic() + seconds
    try:
        while time.monotonic() < until:
            reading = radar.read()
            if reading:
                present, still, moving = reading
                return f"sees somebody at {still or moving} cm" if present else "sees nobody"
    finally:
        radar.close()
    raise Fault(f"no data on {config.RADAR_SERIAL_PORT}",
                "Swap the radar's TX and RX wires (TX goes to pin 10), and check that it gets 5 V.")


def check_microphone(seconds=2):
    from server import audio
    if audio.sd is None:
        raise Fault("sounddevice is not installed", "Run pi_setup.sh again.")
    device = audio._find_i2s_device()
    if device is None:
        raise Fault("the sound card is missing", "Is dtoverlay=googlevoicehat-soundcard in "
                    "/boot/firmware/config.txt? Reboot after adding it.")
    info = audio.sd.query_devices(device, "input")
    rate = int(info["default_samplerate"])
    samples = audio.sd.rec(rate * seconds, samplerate=rate, dtype="int32", device=device,
                           channels=min(2, info["max_input_channels"]))
    audio.sd.wait()
    return judge_microphone(audio._to_float(samples[rate // 2:, 0]))


def judge_microphone(samples):
    if np.ptp(samples) == 0:
        raise Fault("only silence, not even noise",
                    "Data goes to pin 38, clock to pin 12, word select to pin 35, and the "
                    "channel select pin (L/R or SEL) to GND.")
    level = 20 * np.log10(np.std(samples))
    if level > -10:
        raise Fault(f"very loud noise ({level:.0f} dB)", "Check the clock wire and GND.")
    return f"hears something ({level:.0f} dB of full scale)"


def check_nodes(seconds=4, port=None):
    from server.csi_ingest import LinkStatus, parse_csi_packet
    status, seen = LinkStatus(), set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((config.CSI_UDP_HOST, port or config.CSI_UDP_PORT))
        sock.settimeout(0.5)
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            try:
                packet = parse_csi_packet(sock.recv(2048))
            except TimeoutError:
                continue
            if packet:
                status.add(packet)
                seen.add(packet.node_id)
    status.update(status._since + max(seconds, 10))
    missing = [node for node in EXPECTED_NODES if node not in seen]
    if missing:
        raise Fault(" and ".join(missing) + " not heard" + (f"; {', '.join(sorted(seen))} is fine"
                                                            if seen else ""),
                    "Is it powered? Its own log says more: see firmware/ESP32_SETUP.md, step 3.")
    return ", ".join(sorted(seen)) + " are sending"


def check_led():
    from server.glow import GlowLED
    led = GlowLED(mock=False)
    if not led._gpio_ready:
        raise Fault("GPIO is not available", "Run pi_setup.sh again.")
    print("     Look at the LED: red, green, blue ...", flush=True)
    for color in ((True, False, False), (False, True, False), (False, False, True)):
        led._set_color(color)
        time.sleep(1)
    led.cleanup()
    return "went through red, green and blue (pins 31, 32, 33)"


def check_screen(seconds=15):
    from server.screen import BasecampScreen
    screen = BasecampScreen(mock=False)
    try:
        if screen._panel is None:
            raise Fault("the display did not start", "See the error above; is SPI enabled?")
        screen.turn_on()
        screen.show_idle()
        print(f"     The clock should be on the screen. Touch it within {seconds} s", flush=True)
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            screen._read_touches()
            if screen._touch_queue:
                return "shows a picture, touched at x={} y={}".format(*screen._touch_queue[0])
            time.sleep(0.02)
        raise Fault("no touch noticed",
                    "No picture: check pins 18, 19, 22, 23, 24 and the backlight on 15. Picture "
                    "but no touch: check T_CS on 26, T_IRQ on 11, T_DO on 21. Upside down: set "
                    "BASECAMP_SCREEN_ROTATION=180.")
    finally:
        screen.cleanup()


CHECKS = {
    "power": check_power, "climate": check_climate, "light": check_light, "voc": check_voc,
    "co2": check_co2, "clock": check_clock, "radar": check_radar, "microphone": check_microphone,
    "nodes": check_nodes, "led": check_led, "screen": check_screen,
}


# ── Running them ──────────────────────────────────────────────────────────────

def run(names, checks=None):
    """Print one line per check. Returns the number of faults."""
    checks, faults = checks or CHECKS, 0
    for name in names:
        try:
            print(f"ok   {name:11} {checks[name]()}", flush=True)
        except Fault as e:
            faults += 1
            print(f"FAIL {name:11} {e}", flush=True)
            if e.advice:
                print(f"     {'':11} -> {e.advice}", flush=True)
        except Exception as e:
            faults += 1
            print(f"FAIL {name:11} {type(e).__name__}: {e}", flush=True)
    return faults


def _systemctl(action, services):
    if services:
        subprocess.run(["sudo", "systemctl", action, *services], check=True)


def _active_services():
    return [service for service in SERVICES if subprocess.run(
        ["systemctl", "is-active", "--quiet", service]).returncode == 0]


def _recording():
    """True while a night is being recorded; the test would cut a hole into it."""
    from server.db import connect
    if not os.path.exists(config.DB_PATH):
        return False
    with connect(config.DB_PATH) as conn:
        row = conn.execute("SELECT 1 FROM sleep_sessions WHERE bed_exit IS NULL "
                           "AND bed_entry > ?", (utc_iso(utcnow() - timedelta(days=1)),))
        return row.fetchone() is not None


def main():
    parser = argparse.ArgumentParser(description="Check the wired hardware")
    parser.add_argument("checks", nargs="*", metavar="CHECK", help=", ".join(CHECKS))
    parser.add_argument("--list", action="store_true", help="print the names of the checks")
    args = parser.parse_args()
    if args.list:
        print("\n".join(CHECKS))
        return 0
    unknown = set(args.checks) - set(CHECKS)
    if unknown:
        parser.error(f"unknown check: {', '.join(sorted(unknown))}")
    if _recording():
        print("A night is being recorded. End it first, or run this in the morning.")
        return 2

    services = _active_services()
    _systemctl("stop", services)
    try:
        faults = run(args.checks or CHECKS)
    finally:
        _systemctl("start", services)
    print("\nEverything works." if not faults else f"\n{faults} to fix.")
    return int(bool(faults))


if __name__ == "__main__":
    sys.exit(main())
