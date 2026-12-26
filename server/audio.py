"""
Audio chunker daemon -- records from the INMP441 I2S mic in 30-second chunks,
classifies each chunk as silence/ambient/snore, and persists to DB + disk.
"""
import os
import subprocess
import sys
import time
from datetime import timedelta

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from server.config import (
    AUDIO_CHUNK_SECONDS,
    AUDIO_DIR,
    AUDIO_SAMPLE_RATE,
    DB_PATH,
    MOCK_HARDWARE,
    SILENCE_THRESHOLD,
    SNORE_FREQ_HIGH,
    SNORE_FREQ_LOW,
    SNORE_THRESHOLD,
)
from scipy.signal import butter, resample_poly, sosfilt

from server.daemon import Heartbeat, on_shutdown, setup_logging
from server.db import connect, init_db
from server.timeutil import utcnow

try:
    import sounddevice as sd
except (ImportError, OSError):   # OSError: package installed without PortAudio
    sd = None

log = setup_logging("audio")


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------
def _rms(arr):
    return float(np.sqrt(np.mean(np.square(arr))))


def _to_float(arr):
    """Samples as float64 in [-1, 1] with the microphone's DC offset removed."""
    if np.issubdtype(arr.dtype, np.integer):
        arr = arr / float(np.iinfo(arr.dtype).max)
    arr = arr.astype(np.float64)
    return arr - arr.mean() if arr.size else arr


def _snore_band(samples, sample_rate):
    """Bandpass-filter to the snore band."""
    sos = butter(
        4, [SNORE_FREQ_LOW, min(SNORE_FREQ_HIGH, sample_rate / 2.0 * 0.99)],
        btype="band", fs=sample_rate, output="sos",
    )
    return sosfilt(sos, samples)


def _classify(arr, sample_rate):
    """Returns ('silence'|'ambient'|'snore', band_rms)."""
    samples = _to_float(arr)
    if samples.size == 0 or _rms(samples) < SILENCE_THRESHOLD:
        return "silence", 0.0
    band_rms = _rms(_snore_band(samples, sample_rate))
    return ("snore" if band_rms >= SNORE_THRESHOLD else "ambient"), band_rms


def _band_envelope(arr, sample_rate):
    """Snore-band loudness, one value per whole second."""
    band = _snore_band(_to_float(arr), sample_rate)
    seconds = len(band) // sample_rate
    frames = band[:seconds * sample_rate].reshape(seconds, sample_rate)
    return np.sqrt(np.mean(frames ** 2, axis=1))


class SnorePauseDetector:
    """
    Flags snoring that stops for 10-60 s and then starts again.

    That is the audible outline of an obstructive apnea; an ordinary gap between
    snores lasts 2-4 s. It is a prompt to look closer, not a diagnosis. Feed it one
    loudness value per second; it returns the pause's start time when one ends.
    """

    MIN_PAUSE = 10
    MAX_PAUSE = 60
    MIN_SNORES = 3        # snoring seconds needed within LOOKBACK before the pause
    LOOKBACK = 30
    MAX_FEED_GAP = 5      # a longer hole in the recording voids the evidence

    def __init__(self, threshold=SNORE_THRESHOLD):
        self._threshold = threshold
        self._snores = []
        self._last_feed = None

    def feed(self, when, loudness):
        if self._last_feed and (when - self._last_feed).total_seconds() > self.MAX_FEED_GAP:
            self._snores = []
        self._last_feed = when
        if loudness < self._threshold:
            return None

        pause_start = None
        if self._snores:
            last = self._snores[-1]
            pause = (when - last).total_seconds() - 1
            before = [t for t in self._snores
                      if (last - t).total_seconds() <= self.LOOKBACK]
            if (self.MIN_PAUSE <= pause <= self.MAX_PAUSE
                    and len(before) >= self.MIN_SNORES):
                pause_start = last + timedelta(seconds=1)
        self._snores = self._snores[-self.LOOKBACK:] + [when]
        return pause_start


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
def _save_audio(arr, sample_rate, name, tier):
    """Save a chunk as Opus, or .npz when ffmpeg is unavailable. Returns the path."""
    os.makedirs(AUDIO_DIR, exist_ok=True)
    base = os.path.join(AUDIO_DIR, f"{name}_{tier}")
    pcm = np.clip(_to_float(arr), -1.0, 1.0)
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error",
             "-f", "f32le", "-ar", str(sample_rate), "-ac", "1", "-i", "pipe:0",
             "-c:a", "libopus", "-b:a", "96k" if tier == "snore" else "32k",
             f"{base}.opus"],
            input=pcm.astype("<f4").tobytes(),
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=30,
        )
        return f"{base}.opus"
    except (OSError, subprocess.SubprocessError) as e:
        if not isinstance(e, FileNotFoundError):
            log.error(f"ffmpeg encode failed: {e} -- saving npz instead")
        if os.path.exists(f"{base}.opus"):
            os.unlink(f"{base}.opus")
    np.savez_compressed(f"{base}.npz", audio=pcm.astype(np.float32), sample_rate=sample_rate)
    return f"{base}.npz"


def _write_chunk_row(ts, tier, file_path, duration_seconds):
    try:
        with connect(DB_PATH) as conn:
            conn.execute(
                "INSERT INTO audio_chunks (timestamp, tier, duration_seconds, file_path, "
                "pi_timestamp) VALUES (?, ?, ?, ?, ?)",
                (ts, tier, duration_seconds, file_path, time.monotonic()),
            )
    except Exception as e:
        log.error(f"DB write audio_chunk failed: {e}")


def _write_possible_apnea(ts):
    """Stored next to the radar events, with presence NULL: it is not a radar reading."""
    try:
        with connect(DB_PATH) as conn:
            conn.execute(
                "INSERT INTO radar_events (timestamp, event_type) VALUES (?, 'possible_apnea')",
                (ts,),
            )
        log.info(f"Snoring pause at {ts}")
    except Exception as e:
        log.error(f"DB write apnea event failed: {e}")


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------
def _generate_mock_chunk(sample_rate, chunk_seconds):
    n = int(sample_rate * chunk_seconds)
    roll = np.random.random()
    if roll < 0.6:      # silence
        return np.random.normal(0, 1e-6, n)
    if roll < 0.85:     # breathing: broadband noise swelling at 15 breaths a minute
        t = np.arange(n) / sample_rate
        return np.random.normal(0, 0.02, n) * (0.6 + 0.4 * np.sin(2 * np.pi * 0.25 * t))
    return _snore_band(np.random.normal(0, 1.0, n), sample_rate) * 0.5


def _find_i2s_device():
    """Index of the I2S input, or None for the system default."""
    for i, device in enumerate(sd.query_devices()):
        name = device["name"].lower()
        if device["max_input_channels"] > 0 and any(k in name for k in ("i2s", "googlevoice")):
            return i
    return None


def _wait(seconds, heartbeat, status="running"):
    """Sleep in short steps, keeping the watchdog fed and reacting to shutdown."""
    deadline = time.monotonic() + seconds
    while _running and time.monotonic() < deadline:
        heartbeat.beat(status)
        time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))


def _record_chunk(heartbeat):
    """
    Record one chunk from the microphone as a 1-D int32 array at AUDIO_SAMPLE_RATE.

    The I2S driver offers only its native format (48 kHz stereo, with the INMP441 in
    the left slot), so record that and resample here.
    """
    if sd is None:
        raise RuntimeError("sounddevice (or PortAudio) is not installed")
    device = _find_i2s_device()
    info = sd.query_devices(device, "input")
    rate = int(info["default_samplerate"])
    frames = sd.rec(
        rate * AUDIO_CHUNK_SECONDS, samplerate=rate,
        channels=min(2, info["max_input_channels"]), dtype="int32", device=device,
    )
    _wait(AUDIO_CHUNK_SECONDS, heartbeat)
    if not _running:
        sd.stop()
        return None
    sd.wait()
    return _resample(frames[:, 0], rate, AUDIO_SAMPLE_RATE)


def _resample(samples, rate, target):
    if rate == target:
        return samples
    resampled = resample_poly(samples.astype(np.float32), target, rate)   # divides by the gcd
    return np.clip(resampled, -2**31, 2**31 - 256).astype(np.int32)


# ---------------------------------------------------------------------------
# Main daemon
# ---------------------------------------------------------------------------
_running = True
RETRY_SECONDS = 30


def _stop():
    global _running
    log.info("Shutting down")
    _running = False


def _process_chunk(arr, started, pauses):
    """Classify and store one chunk that began at `started` (UTC datetime)."""
    tier, _ = _classify(arr, AUDIO_SAMPLE_RATE)
    file_path = None
    if tier != "silence":
        try:
            file_path = _save_audio(
                arr, AUDIO_SAMPLE_RATE, started.strftime("%Y%m%dT%H%M%S"), tier)
        except OSError as e:
            log.error(f"Audio save failed: {e}")   # disk full; the row still counts
    _write_chunk_row(started.isoformat(), tier, file_path, AUDIO_CHUNK_SECONDS)

    for second, loudness in enumerate(_band_envelope(arr, AUDIO_SAMPLE_RATE)):
        pause = pauses.feed(started + timedelta(seconds=second), loudness)
        if pause:
            _write_possible_apnea(pause.isoformat())
    return tier


def run():
    on_shutdown(_stop)
    init_db(DB_PATH)
    log.info(
        f"Audio chunker started -- {'MOCK' if MOCK_HARDWARE else 'I2S mic'}  "
        f"sr={AUDIO_SAMPLE_RATE}  chunk={AUDIO_CHUNK_SECONDS}s"
    )
    heartbeat = Heartbeat("audio", DB_PATH)
    heartbeat.ready()
    pauses = SnorePauseDetector()
    failing = False

    while _running:
        started = utcnow()
        try:
            if MOCK_HARDWARE:
                arr = _generate_mock_chunk(AUDIO_SAMPLE_RATE, AUDIO_CHUNK_SECONDS)
                _wait(AUDIO_CHUNK_SECONDS, heartbeat)
            else:
                arr = _record_chunk(heartbeat)
        except Exception as e:
            if not failing:
                log.error(f"Audio capture failed: {e} -- retrying every {RETRY_SECONDS}s")
                heartbeat.record("no microphone")
            failing = True
            _wait(RETRY_SECONDS, heartbeat, "no microphone")
            continue
        if failing:
            log.info("Microphone is recording again")
            failing = False
        if arr is None:
            break
        try:
            _process_chunk(arr, started, pauses)
        except Exception as e:
            log.error(f"Chunk processing failed: {e}", exc_info=True)
        heartbeat.beat()

    log.info("Audio chunker stopped")


if __name__ == "__main__":
    run()
