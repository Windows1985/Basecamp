"""
CSI live ingestion daemon -- overnight path.

Receives raw CSI packets from both ESP32 nodes over UDP, reduces each one to its
cross-subcarrier amplitude variance, averages those into 20 Hz bins and appends
the bins to the csi_variance table. pipeline/csi.py turns them into breathing and
movement in the morning.

In MOCK_HARDWARE mode it generates synthetic CSI with the generator the tests use.

Usage
-----
    python server/csi_ingest.py
    # or via systemd: basecamp-csi.service
"""
import os
import socket
import sys
import time
from datetime import timedelta

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pipeline.csi_synthetic import (
    compute_subcarrier_variance,
    csi_to_variance_signal,
    generate_synthetic_csi,
)
from server.config import CSI_UDP_HOST, CSI_UDP_PORT, DB_PATH, MOCK_HARDWARE
from server.daemon import Heartbeat, on_shutdown, setup_logging
from server.db import connect, init_db
from server.timeutil import from_unix, utcnow

logger = setup_logging("csi_ingest")

PACKET_RATE = 100          # expected packets/second per node
DOWNSAMPLE_RATE = 20       # sample rate stored in the database (Hz)
FLUSH_SECONDS = 1.0        # how often finished bins are written
NODE_SILENT_SECONDS = 60   # warn when a node that was sending goes quiet

N_SUBCARRIERS = 56
MOCK_BREATH_BPM = 14.0
MOCK_NODES = ["node_01", "node_02"]
MOCK_CHUNK_SECONDS = 30

_shutdown = False


# ── Packet parser ─────────────────────────────────────────────────────────────

def _parse_csv_line(line_str):
    """
    Parse an ESP32-CSI-Tool CSV line.

    Format: ...,[imag0,real0,imag1,real1,...], separated by commas or spaces.
    """
    start, end = line_str.find("["), line_str.rfind("]")
    if start == -1 or end == -1:
        raise ValueError("No bracket-delimited CSI field found")
    values = np.array(line_str[start + 1:end].replace(",", " ").split(), dtype=np.int64)
    if len(values) < 2 or len(values) % 2:
        raise ValueError(f"Unexpected value count: {len(values)}")
    return values[1::2] + 1j * values[0::2]


def parse_csi_packet(raw_data, node_hint="unknown"):
    """
    Parse a raw CSI packet (bytes or str) into a complex array [n_subcarriers].

    Returns None if it is malformed.
    """
    text = raw_data.decode("utf-8", errors="replace") if isinstance(raw_data, bytes) else raw_data
    try:
        return _parse_csv_line(text)
    except ValueError as exc:
        logger.debug("Bad packet from %s: %s", node_hint, exc)
        return None


# ── Binning ───────────────────────────────────────────────────────────────────

class VarianceBinner:
    """
    Averages per-packet variance into fixed 1/DOWNSAMPLE_RATE s bins of wall time.

    Binning by arrival time instead of counting packets keeps the signal aligned
    with the clock when packets are lost or a node sends slightly off 100 Hz.
    """

    def __init__(self, rate=DOWNSAMPLE_RATE):
        self._rate = rate
        self._bins = {}   # (node_id, bin index) -> [sum, count]

    def add(self, node_id, when, variance):
        """when: Unix seconds."""
        total = self._bins.setdefault((node_id, int(when * self._rate)), [0.0, 0])
        total[0] += variance
        total[1] += 1

    def flush(self, before):
        """Remove and return bins that ended before `before` as database rows."""
        cutoff = int(before * self._rate)
        done = sorted(key for key in self._bins if key[1] < cutoff)
        rows = []
        for node_id, index in done:
            total, count = self._bins.pop((node_id, index))
            rows.append((from_unix(index / self._rate).isoformat(), node_id, total / count))
        return rows


def _write_variance_batch(db_path, rows):
    """Insert (timestamp, node_id, variance_value) rows into csi_variance."""
    if not rows:
        return
    try:
        with connect(db_path) as conn:
            conn.executemany(
                "INSERT INTO csi_variance (timestamp, node_id, variance_value) VALUES (?, ?, ?)",
                rows,
            )
    except Exception as exc:
        logger.error("DB write failed, %d samples lost: %s", len(rows), exc)


# ── Real hardware path ────────────────────────────────────────────────────────

def _run_live(db_path, heartbeat):
    """Receive UDP packets from the ESP32 nodes and write their variance to the DB."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    # Room for a few seconds of packets while a database write holds things up
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    sock.bind((CSI_UDP_HOST, CSI_UDP_PORT))
    sock.settimeout(1.0)
    logger.info("Listening on UDP %s:%d", CSI_UDP_HOST, CSI_UDP_PORT)

    binner = VarianceBinner()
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
                node_id = f"node_{addr[0].replace('.', '_')}"
                csi = parse_csi_packet(raw, node_hint=node_id)
                if csi is None:
                    malformed += 1
                    if malformed in (1, 100) or malformed % 10000 == 0:
                        logger.warning("%d malformed packets so far (last from %s)",
                                       malformed, node_id)
                else:
                    if node_id not in last_seen:
                        logger.info("Receiving from %s (%d subcarriers)", node_id, len(csi))
                    elif node_id in silent:
                        logger.info("%s is sending again", node_id)
                        silent.discard(node_id)
                    last_seen[node_id] = now
                    binner.add(node_id, now, compute_subcarrier_variance(csi[:N_SUBCARRIERS]))

            if now >= next_flush:
                next_flush = now + FLUSH_SECONDS
                _write_variance_batch(db_path, binner.flush(now))
                for node_id, seen in last_seen.items():
                    if now - seen > NODE_SILENT_SECONDS and node_id not in silent:
                        logger.warning("No packets from %s for %ds", node_id, NODE_SILENT_SECONDS)
                        silent.add(node_id)
            active = len(last_seen) - len(silent)
            heartbeat.beat(f"{active} node(s) sending" if active else "no CSI packets")
    finally:
        _write_variance_batch(db_path, binner.flush(time.time() + 1))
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
            csi, _ = generate_synthetic_csi(
                duration_seconds=MOCK_CHUNK_SECONDS,
                breathing_rate_bpm=MOCK_BREATH_BPM + rng.uniform(-0.5, 0.5),
                packet_rate=PACKET_RATE,
                n_subcarriers=N_SUBCARRIERS,
                rng_seed=int(rng.integers(0, 2**32)),
            )
            variance = csi_to_variance_signal(csi, DOWNSAMPLE_RATE, PACKET_RATE)
            rows += [
                ((chunk_start + timedelta(seconds=i / DOWNSAMPLE_RATE)).isoformat(),
                 node_id, float(v))
                for i, v in enumerate(variance)
            ]
        _write_variance_batch(db_path, rows)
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
