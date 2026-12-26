#!/usr/bin/env python3
"""
Put the CSI firmware and its settings on an ESP32-S3 node. Run it once per node.

    pip install esptool esp-idf-nvs-partition-gen
    python firmware/flash.py --port /dev/ttyUSB0 --node-id 1

The images are prebuilt, so no ESP-IDF is needed. Every node gets the same firmware and
its own node ID. On the Pi the WiFi password comes from basecamp.env.
"""
import argparse
import csv
import io
import ipaddress
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PREBUILT = os.path.join(HERE, "csi_node", "prebuilt")
IMAGES = [("0x0", "bootloader.bin"), ("0x8000", "partition-table.bin"),
          ("0x10000", "csi_node.bin")]

# The settings partition in csi_node's partition table
NVS_ADDRESS = "0x9000"
NVS_SIZE = "0x6000"

# csi_node/main/main.c reads these keys from this namespace at boot. NVS limits key
# names to 15 characters.
NVS_NAMESPACE = "csi_cfg"

ENV_FILE = os.path.join(HERE, "..", "basecamp.env")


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
        sys.exit(f"{command[0]} failed. Not installed? "
                 "pip install esptool esp-idf-nvs-partition-gen\n"
                 "No connection? Hold BOOT, press RESET, release BOOT, and try again.")


def main():
    parser = argparse.ArgumentParser(description="Flash an ESP32-S3 CSI node.")
    parser.add_argument("--port", required=True,
                        help="COM7 (Windows), /dev/ttyUSB0 (Linux), /dev/cu.usbserial-* (Mac)")
    parser.add_argument("--node-id", required=True, type=int, choices=range(1, 10),
                        metavar="1-9", help="a different number for every node")
    parser.add_argument("--ssid", default="Basecamp-Node", help="default: %(default)s")
    parser.add_argument("--password", default=saved_password(),
                        help="default: BASECAMP_AP_PASSWORD from basecamp.env")
    parser.add_argument("--target-ip", type=ipaddress.IPv4Address, default="192.168.4.1",
                        help="the Pi, as the node sees it (default: %(default)s)")
    parser.add_argument("--target-port", type=int, default=5500,
                        help="CSI_UDP_PORT in server/config.py (default: %(default)s)")
    parser.add_argument("--settings-only", action="store_true",
                        help="keep the firmware, change only the settings")
    parser.add_argument("--dry-run", action="store_true",
                        help="build the settings but do not touch the device")
    args = parser.parse_args()

    if not args.password:
        parser.error("no --password given and none found in basecamp.env")
    if not 8 <= len(args.password) <= 63:
        parser.error("a WPA2 password has 8 to 63 characters")
    if not 1 <= len(args.ssid.encode()) <= 32:
        parser.error("a network name has 1 to 32 characters")
    if not 0 < args.target_port < 65536:
        parser.error("--target-port must be between 1 and 65535")

    print(f"Node {args.node_id}: network {args.ssid}, sending to "
          f"{args.target_ip}:{args.target_port}")
    with tempfile.TemporaryDirectory() as tmp:       # holds the password; removed afterwards
        csv_path, bin_path = os.path.join(tmp, "nvs.csv"), os.path.join(tmp, "nvs.bin")
        with open(csv_path, "w", encoding="utf-8", newline="") as f:
            f.write(build_nvs_csv(args.ssid, args.password, args.target_ip,
                                  args.target_port, args.node_id))
        run("esp_idf_nvs_partition_gen", "generate", csv_path, bin_path, NVS_SIZE)
        writes = [NVS_ADDRESS, bin_path]
        if not args.settings_only:
            for address, name in IMAGES:
                writes += [address, os.path.join(PREBUILT, name)]
        if args.dry_run:
            print(f"Built {os.path.getsize(bin_path)} bytes; nothing written (dry run).")
            return
        run("esptool", "--chip", "esp32s3", "--port", args.port, "--baud", "460800",
            "write-flash", *writes)
    print(f"Node {args.node_id} is ready. Power it near the Pi; within a minute the csi line of "
          "http://<pi>:5000/health shows its packets per second and signal.")


if __name__ == "__main__":
    main()
