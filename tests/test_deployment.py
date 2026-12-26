"""Files that only take effect on the Pi: node settings, setup script and services."""
import configparser
import csv
import importlib.util
import io
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
UNITS = sorted((ROOT / "systemd").iterdir())


def _flash():
    spec = importlib.util.spec_from_file_location("flash", ROOT / "firmware/flash.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_password_with_commas_and_quotes_survives():
    text = _flash().build_nvs_csv("Net, 1", 'a,b"c d', "192.168.4.1", 5500, 2)
    values = {row[0]: row[3] for row in csv.reader(io.StringIO(text))}
    assert values["wifi_ssid"] == "Net, 1" and values["wifi_pass"] == 'a,b"c d'
    assert values["node_id"] == "2"


def test_password_is_read_from_the_settings_file(tmp_path):
    path = tmp_path / "basecamp.env"
    path.write_text("BASECAMP_MOCK_HARDWARE=false\nBASECAMP_AP_PASSWORD=secret=1\n")
    assert _flash().saved_password(path) == "secret=1"
    assert _flash().saved_password(tmp_path / "none") is None


@pytest.mark.parametrize("script", [
    "pi_setup.sh", "server/startup.sh", "firmware/csi_node/build.sh"])
def test_shell_scripts_parse(script):
    assert b"\r" not in (ROOT / script).read_bytes()
    subprocess.run(["bash", "-n", ROOT / script], check=True)


def _unit(path):
    parser = configparser.RawConfigParser(strict=False)
    parser.optionxform = str
    parser.read(path)
    return parser


@pytest.mark.parametrize("path", [u for u in UNITS if u.suffix == ".service"], ids=lambda p: p.name)
def test_service_starts_an_existing_script(path):
    command = _unit(path)["Service"]["ExecStart"].split()
    assert command[0] == "/home/pi/basecamp/venv/bin/python3"
    assert (ROOT / command[-1]).is_file()


def test_setup_enables_every_service():
    listed = re.search(r"^SERVICES=\((.*)\)", (ROOT / "pi_setup.sh").read_text(), re.M).group(1)
    shipped = {u.stem.removeprefix("basecamp-") for u in UNITS if u.suffix == ".service"}
    assert set(listed.split()) == shipped - {"backup"}      # started by its timer


def _run_setup_function(tmp_path, call, **env):
    return subprocess.run(
        ["bash", "-c", f'source "{ROOT}/pi_setup.sh"; {call}'], capture_output=True, text=True,
        env={**os.environ, **env}, cwd=tmp_path)


def test_generated_secret_and_settings_reader(tmp_path):
    first, second = (_run_setup_function(tmp_path, "random_string 16") for _ in range(2))
    assert first.returncode == 0 and re.fullmatch(r"[a-z2-9]{16}", first.stdout)
    assert first.stdout != second.stdout
    (tmp_path / "x.env").write_text("BASECAMP_AP_PASSWORD=old\nBASECAMP_AP_PASSWORD=new\n")
    result = _run_setup_function(tmp_path, "ENV_FILE=x.env; env_value BASECAMP_AP_PASSWORD")
    assert result.stdout.strip() == "new"


def test_boot_settings_are_added_once(tmp_path):
    (tmp_path / "config.txt").write_text("dtparam=i2c_arm=on\n")
    line = "append_if_missing dtoverlay=disable-bt config.txt > /dev/null;"
    _run_setup_function(tmp_path, line * 2 + "append_if_missing dtparam=i2c_arm=on config.txt")
    assert (tmp_path / "config.txt").read_text() == "dtparam=i2c_arm=on\ndtoverlay=disable-bt\n"


@pytest.mark.parametrize("carriers, options, allowed", [
    ({"eth0": "1", "wlan0": "1"}, "", True),
    ({"eth0": "0", "wlan0": "1"}, "", False),        # connected over the WiFi that goes away
    ({"wlan0": "1"}, "", False),
    ({"eth0": "0", "wlan0": "1"}, "HOTSPOT=0", True),
    ({"eth0": "0", "wlan0": "1"}, "OFFLINE=1", True),
])
def test_setup_does_not_lock_out_a_wifi_user(tmp_path, carriers, options, allowed):
    for name, carrier in carriers.items():
        (tmp_path / "net" / name).mkdir(parents=True)
        (tmp_path / "net" / name / "carrier").write_text(carrier)
    out = _run_setup_function(
        tmp_path, f"NET_DIR=net; {options or ':'}; (check_network 2>/dev/null) && echo go || true")
    assert out.stdout.strip().endswith("go") == allowed
