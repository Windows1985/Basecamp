"""The ESP32 firmware and the Pi have to agree on the packet, the settings and the images."""
import ctypes
import hashlib
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from server.csi_ingest import PACKET, parse_csi_packet

FIRMWARE = Path(__file__).parent.parent / "firmware"
NODE = FIRMWARE / "csi_node"
sys.path.insert(0, str(FIRMWARE))
import flash  # noqa: E402


@pytest.mark.skipif(not shutil.which("gcc"), reason="needs a C compiler")
def test_python_reads_what_the_firmware_writes(tmp_path):
    source, library = tmp_path / "packet.c", tmp_path / "packet.so"
    source.write_text(
        f'#include "{NODE / "main/packet.h"}"\n'
        "int size(void) { return CSI_PACKET_BYTES; }\n"
        "void fill(void *p, const int8_t *csi) "
        "{ csi_packet_fill(p, 3, 4000000000u, -61, 40, -6, csi); }\n")
    subprocess.run(["gcc", "-Wall", "-Werror", "-shared", "-fPIC", source, "-o", library],
                   check=True)
    firmware = ctypes.CDLL(str(library))
    assert firmware.size() == PACKET.size
    raw = ctypes.create_string_buffer(PACKET.size)
    firmware.fill(raw, bytes(ctypes.c_int8(i - 64).value & 0xFF for i in range(128)))
    packet = parse_csi_packet(raw.raw)
    assert packet[:4] == ("node_3", -61, 38.5, 4000000000)
    assert packet.csi[0] == -63 - 64j and packet.csi[63] == 63 + 62j


def test_firmware_reads_every_setting_that_flash_writes():
    source = (NODE / "main/main.c").read_text()
    rows = flash.build_nvs_csv("s", "p", "192.168.4.1", 5500, 1).splitlines()[2:]
    assert f'nvs_open("{flash.NVS_NAMESPACE}"' in source
    for key, encoding in ((r.split(",")[0], r.split(",")[2]) for r in rows):
        assert f'nvs_get_{encoding.replace("string", "str")}(nvs, "{key}"' in source


def test_settings_land_in_the_settings_partition():
    table = (NODE / "prebuilt/partition-table.bin").read_bytes()
    entries = [struct.unpack_from("<2sBBII16s", table, i) for i in range(0, 96, 32)]
    partitions = {e[5].rstrip(b"\0").decode(): (hex(e[3]), hex(e[4])) for e in entries}
    assert partitions["nvs"] == (flash.NVS_ADDRESS, flash.NVS_SIZE)
    assert partitions["factory"][0] == dict((n, a) for a, n in flash.IMAGES)["csi_node.bin"]


def test_prebuilt_images_match_the_source():
    """After a change to the firmware: firmware/csi_node/build.sh"""
    for line in (NODE / "prebuilt/SOURCE.sha256").read_text().splitlines():
        digest, name = line.split()
        assert hashlib.sha256((NODE / name).read_bytes()).hexdigest() == digest, name
