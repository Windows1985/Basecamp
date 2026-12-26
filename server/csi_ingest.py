"""
CSI live ingestion daemon -- overnight path.

Receives raw CSI packets from the ESP32 nodes over UDP, reduces each one to four numbers
(pipeline/csi_signal.py), averages those into 20 Hz bins and appends the bins to the
csi_signals table. pipeline/csi.py turns them into breathing and movement in the morning.

In MOCK_HARDWARE mode it generates synthetic CSI with the generator the tests use.

Usage
-----
    python server/csi_ingest.py
    # or via systemd: basecamp-csi.service
"""
import os
import socket
import struct
import sys
import time
from datetime import timedelta
from typing import NamedTuple

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pipeline.csi_signal import (
    N_SUBCARRIERS,
    SIGNAL_NAMES,
    downsample,
    gain_db,
    packet_signals,
)
from pipeline.csi_synthetic import generate_synthetic_csi
from server.config import CSI_UDP_HOST, CSI_UDP_PORT, DB_PATH, MOCK_HARDWARE
from server.daemon import Heartbeat, on_shutdown, setup_logging
from server.db import connect, init_db
from server.timeutil import from_unix, utcnow

logger = setup_logging("csi_ingest")

PACKET_RATE = 100          # expected packets/second per node
DOWNSAMPLE_RATE = 20       # sample rate stored in the database (Hz)
FLUSH_SECONDS = 1.0        # how often finished bins are written
NODE_SILENT_SECONDS = 60   # warn when a node that was sending goes quiet

RATE_SECONDS = 10          # packet rate and signal strength in the heartbeat average over this

# csi_packet_t in firmware/csi_node/main/packet.h: magic, version, node, rssi, AGC gain,
# FFT gain, 3 reserved bytes, sequence number, then imaginary and real part per subcarrier
PACKET = struct.Struct(f"<4sBBbBb3xI{2 * N_SUBCARRIERS}s")
PACKET_MAGIC = b"BCSI"
PACKET_VERSION = 1

MOCK_BREATH_BPM = 14.0
MOCK_NODES = ["node_1", "node_2"]
MOCK_CHUNK_SECONDS = 30

_shutdown = False


# ── Packet parser ─────────────────────────────────────────────────────────────

class CsiPacket(NamedTuple):
    node_id: str
    rssi: int            # dBm
    gain: float          # dB
    sequence: int
    csi: np.ndarray      # complex, [N_SUBCARRIERS]


def parse_csi_packet(raw):
    """Read one datagram from a node. Returns None if it is not one of ours."""
    if len(raw) != PACKET.size:
        return None
    magic, version, node, rssi, agc, fft, sequence, values = PACKET.unpack(raw)
    if magic != PACKET_MAGIC or version != PACKET_VERSION:
        return None
    values = np.frombuffer(values, dtype=np.int8).astype(float)
    return CsiPacket(f"node_{node}", rssi, gain_db(agc, fft), sequence,
                     values[1::2] + 1j * values[0::2])


# ── Binning ───────────────────────────────────────────────────────────────────

class SignalBinner:
    """
    Averages per-packet signals into fixed 1/DOWNSAMPLE_RATE s bins of wall time.

    Binning by arrival time instead of counting packets keeps the signal aligned
    with the clock when packets are lost or a node sends slightly off 100 Hz.
    """

    def __init__(self, rate=DOWNSAMPLE_RATE):
        self._rate = rate
        self._bins = {}   # (node_id, bin index) -> [sum, count]

    def add(self, node_id, when, signals):
        """when: Unix seconds."""
        total = self._bins.setdefault((node_id, int(when * self._rate)), [0.0, 0])
        total[0] = total[0] + signals
        total[1] += 1

    def flush(self, before):
        """Remove and return bins that ended before `before` as database rows."""
        cutoff = int(before * self._rate)
        done = sorted(key for key in self._bins if key[1] < cutoff)
        rows = []
        for node_id, index in done:
            total, count = self._bins.pop((node_id, index))
            rows.append((from_unix(index / self._rate).isoformat(), node_id,
                         *(total / count).tolist()))
        return rows


class LinkStatus:
    """Packets per second, losses and signal strength per node, for /health and the log."""

    def __init__(self):
        self._nodes = {}     # node_id -> [packets, sum of rssi, first and last sequence]
        self._since = time.time()
        self.summary = "no CSI packets"

    def add(self, packet):
        node = self._nodes.setdefault(packet.node_id, [0, 0, packet.sequence, 0])
        node[0] += 1
        node[1] += packet.rssi
        node[3] = packet.sequence

    def update(self, now):
        """Renew the summary once there is enough to average over."""
        elapsed = now - self._since
        if elapsed < RATE_SECONDS:
            return
        self.summary = ", ".join(
            f"{node}: {count / elapsed:.0f}/s"
            f"{f' ({lost:.0%} lost)' if lost >= 0.01 else ''} {rssi / count:.0f} dBm"
            for node, (count, rssi, first, last) in sorted(self._nodes.items())
            for lost in [max(0.0, 1 - count / max(last - first + 1, 1))]
        ) or "no CSI packets"
        self._nodes, self._since = {}, now


def _write_signals(db_path, rows):
    """Insert (timestamp, node_id, *signals) rows into csi_signals."""
    if not rows:
        return
    try:
        with connect(db_path) as conn:
            conn.executemany(
                f"INSERT INTO csi_signals (timestamp, node_id, {', '.join(SIGNAL_NAMES)}) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
    except Exception as exc:
        logger.error("DB write failed, %d samples lost: %s", len(rows), exc)


# ── Real hardware path ────────────────────────────────────────────────────────

def _run_live(db_path, heartbeat):
    """Receive UDP packets from the ESP32 nodes and write their signals to the DB."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    # Room for a few seconds of packets while a database write holds things up
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    sock.bind((CSI_UDP_HOST, CSI_UDP_PORT))
    sock.settimeout(1.0)
    logger.info("Listening on UDP %s:%d", CSI_UDP_HOST, CSI_UDP_PORT)

    binner = SignalBinner()
    link = LinkStatus()
    last_seen = {}     # node_id -> Unix time of its last good packet
    silent = set()
    malformed = 0
    next_flush = time.time() + FLUSH_SECONDS

    try:
        while not _shutdown:
            try:
                raw, addr = sock.recvfrom(4096)
            except socket.timeout:
                raw = None
            except OSError as exc:
                logger.error("Socket error: %s", exc)
                time.sleep(0.5)
                raw = None

            now = time.time()
            if raw:
                packet = parse_csi_packet(raw)
                signals = packet_signals(packet.csi, packet.gain) if packet else None
                if signals is None or not np.isfinite(signals).all():
                    malformed += 1
                    if malformed in (1, 100) or malformed % 10000 == 0:
                        logger.warning("%d unusable packets so far (last from %s, %d bytes)",
                                       malformed, addr[0], len(raw))
                else:
                    node_id = packet.node_id
                    if node_id not in last_seen:
                        logger.info("Receiving from %s at %s", node_id, addr[0])
                    elif node_id in silent:
                        logger.info("%s is sending again", node_id)
                        silent.discard(node_id)
                    last_seen[node_id] = now
                    link.add(packet)
                    binner.add(node_id, now, signals)

            if now >= next_flush:
                next_flush = now + FLUSH_SECONDS
                _write_signals(db_path, binner.flush(now))
                for node_id, seen in last_seen.items():
                    if now - seen > NODE_SILENT_SECONDS and node_id not in silent:
                        logger.warning("No packets from %s for %ds", node_id, NODE_SILENT_SECONDS)
                        silent.add(node_id)
            link.update(now)
            heartbeat.beat(link.summary)
    finally:
        _write_signals(db_path, binner.flush(time.time() + 1))
        sock.close()


# ── Mock hardware path ────────────────────────────────────────────────────────

def _run_mock(db_path, heartbeat=None, run_seconds=None, realtime=True):
    """
    Generate synthetic CSI for mock hardware mode.

    run_seconds: length of signal to generate; None runs until SIGTERM.
    realtime:    False writes everything at once (tests).
    """
    logger.info("MOCK_HARDWARE mode: generating synthetic CSI for %s", MOCK_NODES)
    rng = np.random.default_rng(42)
    start = utcnow()
    elapsed = 0

    while not _shutdown and (run_seconds is None or elapsed < run_seconds):
        rows = []
        chunk_start = start + timedelta(seconds=elapsed)
        for node_id in MOCK_NODES:
            csi, truth = generate_synthetic_csi(
                duration_seconds=MOCK_CHUNK_SECONDS,
                breathing_rate_bpm=MOCK_BREATH_BPM + rng.uniform(-0.5, 0.5),
                packet_rate=PACKET_RATE,
                rng_seed=int(rng.integers(0, 2**32)),
            )
            signals = downsample(packet_signals(csi, truth["gain_db"]),
                                 PACKET_RATE // DOWNSAMPLE_RATE)
            rows += [
                ((chunk_start + timedelta(seconds=i / DOWNSAMPLE_RATE)).isoformat(),
                 node_id, *row)
                for i, row in enumerate(signals.tolist())
            ]
        _write_signals(db_path, rows)
        elapsed += MOCK_CHUNK_SECONDS

        deadline = time.monotonic() + (MOCK_CHUNK_SECONDS if realtime else 0)
        while time.monotonic() < deadline and not _shutdown:
            if heartbeat:
                heartbeat.beat("mock")
            time.sleep(0.5)


# ── Entry point ───────────────────────────────────────────────────────────────

def _stop():
    global _shutdown
    logger.info("Shutting down")
    _shutdown = True


def main(db_path=None, run_seconds=None):
    global _shutdown
    _shutdown = False
    on_shutdown(_stop)

    db_path = db_path or DB_PATH
    init_db(db_path)
    heartbeat = Heartbeat("csi", db_path)   # as in basecamp-csi.service
    heartbeat.ready()
    if MOCK_HARDWARE:
        _run_mock(db_path, heartbeat, run_seconds=run_seconds)
    else:
        _run_live(db_path, heartbeat)
    logger.info("CSI ingest daemon exited.")


if __name__ == "__main__":
    main()
