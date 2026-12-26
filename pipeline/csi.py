"""
CSI feature extraction — morning batch path.

Reads the 20 Hz signals written by server/csi_ingest.py from the csi_signals table (what they
mean: pipeline/csi_signal.py), then for every 30-second window extracts:
  - breathing_rate  (BPM) via bandpass FFT, from whichever signal shows breathing best
  - breathing_regularity (0-1, peak / total band power)
  - movement_power  (how much the channel changes faster than breathing, above the
    night's quiet level -- see _movement)

Results are written to csi_readings (one row per window, node_id "node_X" for
individual nodes and "fused" for the quality-weighted multi-node result).

features.py calls extract_csi_features() at the start of extract_features().
Everything downstream reads the result through load_csi_windows().
"""
import logging
import os
import sys
from collections import defaultdict

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pipeline.csi_signal import SIGNAL_NAMES
from server.db import connect
from server.timeutil import from_unix, parse_ts, to_unix

logger = logging.getLogger(__name__)

# ── Filter parameters ──────────────────────────────────────────────────────────
BREATH_LOW_HZ = 0.10   # 6 BPM lower bound
BREATH_HIGH_HZ = 0.50  # 30 BPM upper bound
MOVE_HIGH_HZ = 0.50    # high-pass cutoff for movement
FILTER_ORDER = 4
FS = 20.0              # signal sample rate (Hz)
WINDOW_SECONDS = 30
WINDOW_SAMPLES = int(WINDOW_SECONDS * FS)  # 600
NFFT = 8192            # zero-padded FFT length — gives 0.0024 Hz resolution

# A window needs this share of its samples, with no hole longer than MAX_GAP_SECONDS
MIN_WINDOW_COVERAGE = 0.8
MAX_GAP_SECONDS = 3.0

# Nodes this far from the best node's breathing rate locked onto something else
FUSION_AGREEMENT_BPM = 2.0

# Puts movement on the scale of MOVEMENT_THRESHOLD_LOW/HIGH in server/config.py. In 27 public
# ESP32-S3 recordings (three boards) _movement was 0.02-0.12 with nobody or a still person in
# the room and 0.22-0.66 with somebody moving. Calibration replaces the thresholds after 7 nights.
MOVEMENT_SCALE = 2.5

LOW_CONFIDENCE_THRESHOLD = 0.5   # quality < this → low confidence


# ── Signal quality ─────────────────────────────────────────────────────────────

def compute_signal_quality(signal_window, fs=FS):
    """
    Compute a 0.0–1.0 signal quality score for a 30-second window.

    Uses FFT-based peak-to-noise ratio in the breathing band (0.1–0.5 Hz):
      - peak power / mean noise power of remaining band bins
      - mapped via sigmoid: quality = 1 / (1 + exp(-(ratio - 4.0) / 1.5))
        ratio 4.0 → 0.50, ratio 2.0 → ~0.12, ratio 8.0 → ~0.93

    Returns 0.0 for zero/empty inputs without raising.
    """
    n = len(signal_window)
    if n < 2:
        return 0.0

    arr = np.asarray(signal_window, dtype=float)
    if not np.any(arr):
        return 0.0

    signal = arr - float(np.mean(arr))

    # Hanning window reduces spectral leakage so real breathing peaks remain
    # sharp, while broadband noise energy stays spread across all bins.
    # Zero-padding to NFFT gives ~167 bins in the breathing band (vs ~13 without),
    # making white noise reliably produce lower peak-to-noise ratios on average.
    hann = np.hanning(n)
    signal = signal * hann
    nfft = max(NFFT, 2 * n)
    freqs = np.fft.rfftfreq(nfft, d=1.0 / fs)
    psd = np.abs(np.fft.rfft(signal, n=nfft)) ** 2

    band_mask = (freqs >= BREATH_LOW_HZ) & (freqs <= BREATH_HIGH_HZ)
    if not np.any(band_mask):
        return 0.0

    band_psd = psd[band_mask]
    if not np.any(band_psd):
        return 0.0

    peak_idx = int(np.argmax(band_psd))
    peak_power = float(band_psd[peak_idx])

    # Noise: mean over band excluding peak ± 1 bin
    noise_mask = np.ones(len(band_psd), dtype=bool)
    for i in range(max(0, peak_idx - 1), min(len(band_psd), peak_idx + 2)):
        noise_mask[i] = False

    if not np.any(noise_mask):
        return 0.5  # only one or two bins in band — indeterminate

    noise_mean = float(np.mean(band_psd[noise_mask]))
    if noise_mean <= 0:
        return 1.0

    ratio = peak_power / noise_mean
    quality = 1.0 / (1.0 + np.exp(-(ratio - 4.0) / 1.5))
    return float(np.clip(quality, 0.0, 1.0))


# ── Internal helpers ──────────────────────────────────────────────────────────

def _bandpass_sos(low=BREATH_LOW_HZ, high=BREATH_HIGH_HZ, fs=FS, order=FILTER_ORDER):
    from scipy.signal import butter
    nyq = fs / 2.0
    return butter(order, [low / nyq, high / nyq], btype="bandpass", output="sos")


def _highpass_sos(cutoff=MOVE_HIGH_HZ, fs=FS, order=FILTER_ORDER):
    from scipy.signal import butter
    nyq = fs / 2.0
    return butter(order, cutoff / nyq, btype="highpass", output="sos")


def extract_breathing(signal_window, fs=FS):
    """
    Extract breathing rate and regularity from one window.

    Args:
        signal_window: 1-D float array (ideally WINDOW_SAMPLES long).
        fs: sample rate in Hz.

    Returns:
        dict with keys: breathing_rate_bpm, breathing_regularity, peak_freq_hz.
        Returns None if the window is too short to filter.
    """
    from scipy.signal import sosfiltfilt

    n = len(signal_window)
    if n < max(12, 3 * FILTER_ORDER * 2):
        return None

    signal = signal_window - float(np.mean(signal_window))

    # ── Breathing extraction ──────────────────────────────────────────────────
    bp_sos = _bandpass_sos(fs=fs)
    filtered = sosfiltfilt(bp_sos, signal)

    # Hanning window reduces leakage; zero-padding to NFFT sharpens peak location
    win = np.hanning(n)
    windowed = filtered * win
    nfft = max(NFFT, 2 * n)
    freqs = np.fft.rfftfreq(nfft, d=1.0 / fs)
    fft_mag = np.abs(np.fft.rfft(windowed, n=nfft))

    band_mask = (freqs >= BREATH_LOW_HZ) & (freqs <= BREATH_HIGH_HZ)
    if not np.any(band_mask):
        return None

    band_freqs = freqs[band_mask]
    band_mag = fft_mag[band_mask]

    peak_idx = int(np.argmax(band_mag))
    peak_freq = float(band_freqs[peak_idx])
    breathing_rate_bpm = peak_freq * 60.0

    band_power = float(np.sum(band_mag ** 2))
    peak_power = float(band_mag[peak_idx] ** 2)
    regularity = peak_power / band_power if band_power > 0 else 0.0

    return {
        "breathing_rate_bpm": breathing_rate_bpm,
        "breathing_regularity": regularity,
        "peak_freq_hz": peak_freq,
    }


def _resample_window(t, v, start, window_sec=WINDOW_SECONDS, fs=FS):
    """
    Put one window's samples on an even grid, or return None if too many are missing.

    UDP packets get lost, so counting off 600 samples would let every later window
    drift away from the clock, and from the other node.
    """
    n = int(window_sec * fs)
    if len(t) < MIN_WINDOW_COVERAGE * n:
        return None
    edges = np.concatenate(([start], t, [start + window_sec]))
    if np.max(np.diff(edges)) > MAX_GAP_SECONDS:
        return None
    grid = start + np.arange(n) / fs
    return np.column_stack([np.interp(grid, t, column) for column in v.T])


def _movement(window):
    """RMS of everything faster than breathing in the three shape signals together."""
    from scipy.signal import sosfiltfilt

    shape = window[:, 1:] - window[:, 1:].mean(axis=0)
    fast = sosfiltfilt(_highpass_sos(), shape, axis=0)
    return float(np.sqrt(np.sum(np.mean(fast ** 2, axis=0))))


def _breathing_signals(window):
    """
    Candidate breathing signals from one window of [samples, signals].

    The three shape components see the same breath with different strength and sign. Their
    first principal component within the breathing band is the mix that sees it best.
    """
    from scipy.signal import sosfiltfilt

    shape = window[:, 1:] - window[:, 1:].mean(axis=0)
    in_band = sosfiltfilt(_bandpass_sos(), shape, axis=0)
    mix = np.linalg.svd(in_band, full_matrices=False)[2][0]
    return [window[:, 0], shape @ mix]


def _process_node(t, v, t0):
    """
    Features for one node, keyed by window index since t0 (Unix seconds).

    t: sample times; v: [samples, signals] in the order of csi_signal.SIGNAL_NAMES.

    Windows are anchored to bed entry for every node, so index i means the same
    30 seconds everywhere.
    """
    windows = {}
    index = np.floor((t - t0) / WINDOW_SECONDS).astype(int)
    for w in np.unique(index):
        inside = index == w
        chunk = _resample_window(t[inside], v[inside], t0 + w * WINDOW_SECONDS)
        if chunk is None:
            continue
        best = max(_breathing_signals(chunk), key=compute_signal_quality)
        windows[int(w)] = {
            **extract_breathing(best),
            "movement_power": _movement(chunk),
            "signal_quality": compute_signal_quality(best),
        }
    # What is left in the quietest windows is receiver noise
    quiet = np.percentile([f["movement_power"] for f in windows.values()], 10) if windows else 0
    for features in windows.values():
        features["movement_power"] = MOVEMENT_SCALE * max(0.0, features["movement_power"] - quiet)
    return windows


def _fuse_nodes(node_windows):
    """
    Combine nodes into one result per window.

    node_windows : { node_id -> { window_index -> features } }

    The breathing rate is the quality-weighted mean of the best node and any node
    that agrees with it. Averaging a good 14 BPM with a node stuck on 28 would give
    21, which nobody measured.
    """
    fused = {}
    for w in sorted(set().union(*node_windows.values())):
        nodes = [windows[w] for windows in node_windows.values() if w in windows]
        best = max(nodes, key=lambda f: f["signal_quality"])
        agreeing = [f for f in nodes if abs(
            f["breathing_rate_bpm"] - best["breathing_rate_bpm"]) <= FUSION_AGREEMENT_BPM]
        weights = [f["signal_quality"] + 1e-6 for f in agreeing]

        def average(key, nodes=agreeing, weights=weights):
            return float(np.average([f[key] for f in nodes], weights=weights))

        fused[w] = {
            "breathing_rate_bpm": average("breathing_rate_bpm"),
            "breathing_regularity": average("breathing_regularity"),
            "movement_power": float(np.mean([f["movement_power"] for f in nodes])),
            "signal_quality": best["signal_quality"],
        }
    return fused


# ── Public API ─────────────────────────────────────────────────────────────────

def load_csi_windows(conn, bed_entry, bed_exit):
    """
    One row per 30 s window: timestamp, br, mp, sq (signal quality, may be NULL).

    Uses the fused rows when there are any. Averaging the fused rows together with
    the per-node rows they came from counts every node twice.
    """
    params = (bed_entry, bed_exit)
    has_fused = conn.execute(
        "SELECT 1 FROM csi_readings WHERE timestamp >= ? AND timestamp <= ? "
        "AND node_id = 'fused' LIMIT 1", params,
    ).fetchone()
    return conn.execute(
        f"""
        SELECT timestamp, AVG(breathing_rate) AS br, AVG(movement_power) AS mp,
               AVG(signal_quality) AS sq
        FROM csi_readings
        WHERE timestamp >= ? AND timestamp <= ? {"AND node_id = 'fused'" if has_fused else ""}
        GROUP BY timestamp
        ORDER BY timestamp
        """, params,
    ).fetchall()


def extract_csi_features(session_id, db_path):
    """
    Read the stored 20 Hz signals of a session, extract per-window
    breathing and movement features, and write them to csi_readings.

    If csi_signals holds nothing for the session (simulated nights, or raw data
    already pruned) csi_readings is left as it is.

    Returns:
        list of fused window dicts (empty if no raw data).
    """
    with connect(db_path) as conn:
        session = conn.execute(
            "SELECT bed_entry, bed_exit FROM sleep_sessions WHERE id = ?", (session_id,),
        ).fetchone()
        if session is None:
            raise ValueError(f"Session {session_id} not found")
        entry, exit_ = parse_ts(session["bed_entry"]), parse_ts(session["bed_exit"])
        if exit_ is None:
            raise ValueError(f"Session {session_id} is still being recorded")
        bounds = (entry.isoformat(), exit_.isoformat())
        rows = conn.execute(
            f"SELECT timestamp, node_id, {', '.join(SIGNAL_NAMES)} FROM csi_signals "
            "WHERE timestamp >= ? AND timestamp <= ? ORDER BY timestamp", bounds,
        ).fetchall()

    if not rows:
        logger.debug("No csi_signals data for session %s", session_id)
        return []

    samples = defaultdict(lambda: ([], []))
    for row in rows:
        t, v = samples[str(row["node_id"])]
        t.append(to_unix(row["timestamp"]))
        v.append([row[name] for name in SIGNAL_NAMES])

    t0 = to_unix(entry)
    node_windows = {
        node: _process_node(np.array(t), np.array(v, dtype=float), t0)
        for node, (t, v) in samples.items()
    }
    node_windows = {node: windows for node, windows in node_windows.items() if windows}
    if not node_windows:
        logger.warning("Session %s: no CSI window was complete enough to use", session_id)
        return []
    fused = _fuse_nodes(node_windows)

    def window_time(w):
        return from_unix(t0 + w * WINDOW_SECONDS).isoformat()

    with connect(db_path) as conn:
        conn.execute(
            "DELETE FROM csi_readings WHERE timestamp >= ? AND timestamp <= ?", bounds)
        conn.executemany(
            "INSERT INTO csi_readings "
            "(timestamp, breathing_rate, movement_power, node_id, signal_quality) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (window_time(w), f["breathing_rate_bpm"], f["movement_power"], node,
                 f["signal_quality"])
                for node, windows in {**node_windows, "fused": fused}.items()
                for w, f in windows.items()
            ],
        )

    logger.info("CSI features written: %d fused windows from %d node(s)",
                len(fused), len(node_windows))
    return [{"window_start": window_time(w), **f} for w, f in fused.items()]


def summarise_csi_features(fused_windows):
    """Return summary statistics dict from a list of fused window dicts."""
    if not fused_windows:
        return {}

    bpms = [w["breathing_rate_bpm"] for w in fused_windows]
    moves = [w["movement_power"] for w in fused_windows]
    regs = [w["breathing_regularity"] for w in fused_windows]

    return {
        "mean_breathing_rate_bpm": float(np.mean(bpms)),
        "std_breathing_rate_bpm": float(np.std(bpms)),
        "mean_movement_power": float(np.mean(moves)),
        "mean_breathing_regularity": float(np.mean(regs)),
        "n_windows": len(fused_windows),
    }
