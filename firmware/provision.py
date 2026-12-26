#!/usr/bin/env python3
"""
Write node-specific settings to an ESP32-S3's NVS partition without reflashing.

Both nodes run the same firmware; this gives each its own node ID. WiFi password and
target default to what pi_setup.sh wrote to basecamp.env and to the Pi's hotspot.

    python firmware/provision.py --port /dev/ttyUSB0 --node-id 1

Requires: pip install esptool esp-idf-nvs-partition-gen
"""
import argparse
import csv
import io
import ipaddress
import os
import subprocess
import sys
import tempfile

# ESP-IDF's default partition table. Compare with: idf.py partition-table
NVS_ADDRESS = "0x9000"
NVS_SIZE = "0x6000"

# The firmware has to read these keys from this namespace at boot. NVS limits key
# names to 15 characters.
NVS_NAMESPACE = "csi_cfg"

ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "basecamp.env")


def saved_password(path=ENV_FILE):
    """The hotspot password pi_setup.sh generated, if this runs on the Pi."""
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.startswith("BASECAMP_AP_PASSWORD="):
                    return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return None


def build_nvs_csv(ssid, password, target_ip, target_port, node_id):
    """Settings in the CSV format of the NVS partition generator."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")   # quotes commas in a password
    writer.writerows([
        ["key", "type", "encoding", "value"],
        [NVS_NAMESPACE, "namespace", "", ""],
        ["wifi_ssid", "data", "string", ssid],
        ["wifi_pass", "data", "string", password],
        ["udp_ip", "data", "string", target_ip],
        ["udp_port", "data", "u16", target_port],
        ["node_id", "data", "u8", node_id],
    ])
    return out.getvalue()


def run(*command):
    if subprocess.run([sys.executable, "-m", *command]).returncode != 0:
        sys.exit(f"{command[0]} failed. Is it installed? "
                 "pip install esptool esp-idf-nvs-partition-gen")


def main():
    parser = argparse.ArgumentParser(
        description="Give an ESP32-S3 CSI node its ID, WiFi credentials and target.")
    parser.add_argument("--port", required=True,
                        help="COM7 (Windows), /dev/ttyUSB0 (Linux), /dev/cu.usbserial-* (Mac)")
    parser.add_argument("--node-id", required=True, type=int, choices=[1, 2],
                        help="1 = in the enclosure, 2 = other side of the bed")
    parser.add_argument("--ssid", default="Basecamp-Node", help="default: %(default)s")
    parser.add_argument("--password", default=saved_password(),
                        help="default: BASECAMP_AP_PASSWORD from basecamp.env")
    parser.add_argument("--target-ip", type=ipaddress.IPv4Address, default="192.168.4.1",
                        help="the Pi, as the node sees it (default: %(default)s)")
    parser.add_argument("--target-port", type=int, default=5500,
                        help="CSI_UDP_PORT in server/config.py (default: %(default)s)")
    parser.add_argument("--dry-run", action="store_true",
                        help="build the partition but do not write it to the device")
    args = parser.parse_args()

    if not args.password:
        parser.error("no --password given and none found in basecamp.env")
    if not 8 <= len(args.password) <= 63:
        parser.error("a WPA2 password has 8 to 63 characters")
    if not 0 < args.target_port < 65536:
        parser.error("--target-port must be between 1 and 65535")

    print(f"Node {args.node_id}: SSID {args.ssid}, streaming to "
          f"{args.target_ip}:{args.target_port}")
    with tempfile.TemporaryDirectory() as tmp:       # holds the password; removed afterwards
        csv_path, bin_path = os.path.join(tmp, "nvs.csv"), os.path.join(tmp, "nvs.bin")
        with open(csv_path, "w", encoding="utf-8", newline="") as f:
            f.write(build_nvs_csv(args.ssid, args.password, args.target_ip,
                                  args.target_port, args.node_id))
        run("esp_idf_nvs_partition_gen", "generate", csv_path, bin_path, NVS_SIZE)
        if args.dry_run:
            print(f"Built {os.path.getsize(bin_path)} bytes; nothing written (dry run).")
            return
        run("esptool", "--chip", "esp32s3", "--port", args.port, "--baud", "460800",
            "write-flash", NVS_ADDRESS, bin_path)
    print(f"Node {args.node_id} is provisioned. Power-cycle it and check that packets "
          "arrive: http://<pi>:5000/health lists the csi service.")


if __name__ == "__main__":
    main()
