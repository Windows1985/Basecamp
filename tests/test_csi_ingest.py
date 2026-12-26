"""UDP ingestion: binning by wall time, the live socket and mock mode."""
import socket
import threading
import time
from unittest.mock import MagicMock

import numpy as np
import pytest

from server import csi_ingest
from server.csi_ingest import VarianceBinner
from server.db import connect


def test_lost_packets_do_not_shift_the_signal():
    binner = VarianceBinner(rate=20)
    for i in range(100):               # one second at 100 Hz, with 0.4 s missing
        if not 30 <= i < 70:
            binner.add("n", 1000 + i / 100, float(i))
    rows = binner.flush(before=1001)
    seconds = sorted({round(float(r[0].split(":")[-1]) % 1, 2) for r in rows})
    assert len(rows) == 12
    assert 0.25 in seconds and 0.7 in seconds and 0.5 not in seconds


def test_unfinished_bin_waits_for_the_next_flush():
    binner = VarianceBinner(rate=20)
    binner.add("n", 1000.00, 2.0)
    binner.add("n", 1000.06, 4.0)
    assert [r[2] for r in binner.flush(before=1000.05)] == [2.0]
    assert [r[2] for r in binner.flush(before=1000.10)] == [4.0]


def test_mock_mode_writes_both_nodes(db):
    """Mock mode crashed with a NameError before it wrote anything."""
    csi_ingest._run_mock(db, run_seconds=csi_ingest.MOCK_CHUNK_SECONDS, realtime=False)
    with connect(db) as conn:
        rows = conn.execute(
            "SELECT node_id, COUNT(*) FROM csi_variance GROUP BY node_id").fetchall()
    assert [r[0] for r in rows] == sorted(csi_ingest.MOCK_NODES)
    assert {r[1] for r in rows} == {csi_ingest.MOCK_CHUNK_SECONDS * csi_ingest.DOWNSAMPLE_RATE}


@pytest.mark.parametrize("garbage", [b"", b"\xff\x00\x13", b"CSI,[1 2 3]"])
def test_packets_arrive_in_the_database(db, monkeypatch, garbage):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setattr(csi_ingest, "CSI_UDP_PORT", port)
    monkeypatch.setattr(csi_ingest, "_shutdown", False)
    receiver = threading.Thread(target=csi_ingest._run_live, args=(db, MagicMock()), daemon=True)
    receiver.start()

    values = np.random.default_rng(0).integers(-50, 50, 128)
    packet = f"CSI_DATA,1,[{' '.join(map(str, values))}]".encode()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as node:
        for _ in range(30):
            node.sendto(garbage, ("127.0.0.1", port))
            node.sendto(packet, ("127.0.0.1", port))
            time.sleep(0.01)
    time.sleep(0.3)
    csi_ingest._stop()
    receiver.join(timeout=5)
    assert not receiver.is_alive()
    with connect(db) as conn:
        rows = conn.execute("SELECT node_id, variance_value FROM csi_variance").fetchall()
    assert len(rows) >= 3
    assert all(r["variance_value"] > 0 for r in rows)
