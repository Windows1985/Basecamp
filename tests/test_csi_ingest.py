"""UDP ingestion: packet format, binning by wall time, the live socket and mock mode."""
import socket
import threading
import time
from unittest.mock import MagicMock

import numpy as np
import pytest

from server import csi_ingest
from server.csi_ingest import PACKET, LinkStatus, SignalBinner, parse_csi_packet
from server.db import connect


def packet(node=1, sequence=0, rssi=-50, agc=33, fft=-6, csi=None, magic=b"BCSI", version=1):
    if csi is None:
        csi = np.random.default_rng(0).integers(-50, 50, 128)
    return PACKET.pack(magic, version, node, rssi, agc, fft, sequence,
                       np.asarray(csi, dtype=np.int8).tobytes())


# ── Packets ──────────────────────────────────────────────────────────────────

def test_packet_fields():
    parsed = parse_csi_packet(packet(node=2, sequence=7, csi=[4, 3, -2, 1] + [0] * 124))
    assert (parsed.node_id, parsed.sequence, parsed.rssi) == ("node_2", 7, -50)
    assert parsed.gain == 31.5                              # 33 - 6/4
    assert parsed.csi[:3].tolist() == [3 + 4j, 1 - 2j, 0]   # imaginary part comes first


@pytest.mark.parametrize("raw", [
    b"", b"\xff\x00\x13", b"CSI_DATA,1,[1 2 3 4]", packet()[:-1], packet() + b"x",
    packet(magic=b"XCSI"), packet(version=9)])
def test_foreign_datagrams_are_refused(raw):
    assert parse_csi_packet(raw) is None


def test_link_status_reports_rate_losses_and_signal():
    link = LinkStatus()
    assert link.summary == "no CSI packets"
    for sequence in range(0, 1000, 2):              # every second packet lost
        link.add(parse_csi_packet(packet(node=1, sequence=sequence)))
    for sequence in range(1000):
        link.add(parse_csi_packet(packet(node=2, sequence=sequence, rssi=-61)))
    link.update(link._since + 10)
    assert link.summary == "node_1: 50/s (50% lost) -50 dBm, node_2: 100/s -61 dBm"
    link.update(link._since + 10)
    assert link.summary == "no CSI packets"


# ── Binning ──────────────────────────────────────────────────────────────────

def test_lost_packets_do_not_shift_the_signal():
    binner = SignalBinner(rate=20)
    for i in range(100):               # one second at 100 Hz, with 0.4 s missing
        if not 30 <= i < 70:
            binner.add("n", 1000 + i / 100, np.full(5, float(i)))
    rows = binner.flush(before=1001)
    seconds = sorted({round(float(r[0].split(":")[-1]) % 1, 2) for r in rows})
    assert len(rows) == 12
    assert 0.25 in seconds and 0.7 in seconds and 0.5 not in seconds


def test_unfinished_bin_waits_for_the_next_flush():
    binner = SignalBinner(rate=20)
    binner.add("n", 1000.00, np.array([2.0, 10.0]))
    binner.add("n", 1000.02, np.array([4.0, 30.0]))
    binner.add("n", 1000.06, np.array([4.0, 0.0]))
    assert [r[2:] for r in binner.flush(before=1000.05)] == [(3.0, 20.0)]
    assert [r[2:] for r in binner.flush(before=1000.10)] == [(4.0, 0.0)]


# ── Into the database ────────────────────────────────────────────────────────

def test_mock_mode_writes_both_nodes(db):
    """Mock mode crashed with a NameError before it wrote anything."""
    csi_ingest._run_mock(db, run_seconds=csi_ingest.MOCK_CHUNK_SECONDS, realtime=False)
    with connect(db) as conn:
        rows = conn.execute(
            "SELECT node_id, COUNT(shape3) FROM csi_signals GROUP BY node_id").fetchall()
    assert [r[0] for r in rows] == sorted(csi_ingest.MOCK_NODES)
    assert {r[1] for r in rows} == {csi_ingest.MOCK_CHUNK_SECONDS * csi_ingest.DOWNSAMPLE_RATE}


@pytest.mark.parametrize("garbage", [b"", b"\xff\x00\x13", packet(csi=np.zeros(128))],
                         ids=["empty", "short", "no signal"])
def test_packets_arrive_in_the_database(db, monkeypatch, garbage):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setattr(csi_ingest, "CSI_UDP_PORT", port)
    monkeypatch.setattr(csi_ingest, "_shutdown", False)
    receiver = threading.Thread(target=csi_ingest._run_live, args=(db, MagicMock()), daemon=True)
    receiver.start()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as node:
        for i in range(30):
            node.sendto(garbage, ("127.0.0.1", port))
            node.sendto(packet(sequence=i), ("127.0.0.1", port))
            time.sleep(0.01)
    time.sleep(0.3)
    csi_ingest._stop()
    receiver.join(timeout=5)
    assert not receiver.is_alive()
    with connect(db) as conn:
        rows = conn.execute("SELECT * FROM csi_signals").fetchall()
    assert len(rows) >= 3
    assert {r["node_id"] for r in rows} == {"node_1"}
    assert all(r["shape3"] is not None for r in rows)
