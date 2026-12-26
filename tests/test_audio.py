"""Chunk classification, resampling and snoring pauses."""
from datetime import datetime, timedelta

import numpy as np
import pytest

from server import audio
from server.db import connect

RATE = 16000
T0 = datetime(2026, 1, 1, 23)


def tone(hz, amplitude, seconds=2, rate=RATE):
    return amplitude * np.sin(2 * np.pi * hz * np.arange(rate * seconds) / rate)


def test_classes():
    assert audio._classify(np.zeros(RATE), RATE)[0] == "silence"
    assert audio._classify(tone(150, 0.5), RATE)[0] == "snore"
    assert audio._classify(tone(4000, 0.05), RATE)[0] == "ambient"


def test_dc_offset_of_the_microphone_is_not_sound():
    assert audio._classify(np.full(RATE, 0.3), RATE)[0] == "silence"


def test_resampling_keeps_pitch_and_level():
    recorded = (tone(200, 0.5, rate=48000) * (2**31 - 1)).astype(np.int32)
    out = audio._resample(recorded, 48000, RATE)
    assert out.dtype == np.int32 and len(out) == 2 * RATE
    spectrum = np.abs(np.fft.rfft(out))
    assert np.fft.rfftfreq(len(out), 1 / RATE)[spectrum.argmax()] == pytest.approx(200)
    assert np.abs(out[RATE // 2:-RATE // 2]).max() / 2**31 == pytest.approx(0.5, abs=0.01)


def test_recording_at_full_scale_does_not_wrap_around():
    square = np.sign(tone(100, 1.0, rate=48000)) * (2**31 - 1)
    out = audio._resample(square.astype(np.int32), 48000, RATE)
    assert np.all(out[45:75] > 0)          # middle of the first half wave


def pauses(pattern):
    """Feed (seconds, snoring) phases; returns the start offsets of detected pauses."""
    detector, found, second = audio.SnorePauseDetector(threshold=0.1), [], 0
    for seconds, snoring in pattern:
        for _ in range(seconds):
            start = detector.feed(T0 + timedelta(seconds=second), 0.5 if snoring else 0.0)
            if start:
                found.append((start - T0).total_seconds())
            second += 1
    return found


def test_pause_between_snores_is_flagged():
    assert pauses([(10, True), (20, False), (5, True)]) == [10]


@pytest.mark.parametrize("pattern", [
    [(10, True), (4, False), (10, True)],        # ordinary gap between breaths
    [(10, True), (300, False), (10, True)],      # stopped snoring for a while
    [(30, False), (10, True)],                   # snoring begins
    [(1, True), (20, False), (5, True)],         # a single noise, then snoring
])
def test_other_silence_is_not(pattern):
    assert pauses(pattern) == []


def test_chunk_is_stored_even_when_the_disk_is_full(db, monkeypatch):
    monkeypatch.setattr(audio, "DB_PATH", db)

    def full(*args):
        raise OSError("No space left on device")

    monkeypatch.setattr(audio, "_save_audio", full)
    assert audio._process_chunk(tone(150, 0.5), T0, audio.SnorePauseDetector()) == "snore"
    with connect(db) as conn:
        row = conn.execute("SELECT * FROM audio_chunks").fetchone()
    assert (row["timestamp"], row["tier"], row["file_path"]) == (T0.isoformat(), "snore", None)


def test_apnea_event_is_not_taken_for_a_radar_reading(db, monkeypatch):
    from server.sessions import last_radar
    monkeypatch.setattr(audio, "DB_PATH", db)
    audio._write_possible_apnea(T0.isoformat())
    with connect(db) as conn:
        assert last_radar(conn, "2026-01-01") is None


class FakeSoundDevice:
    """A googlevoicehat card: 48 kHz stereo, microphone in the left channel."""

    def query_devices(self, device=None, kind=None):
        card = {"name": "snd_rpi_googlevoicehat_soundcar", "max_input_channels": 2,
                "default_samplerate": 48000.0}
        output = {"name": "bcm2835 Headphones", "max_input_channels": 0,
                  "default_samplerate": 44100.0}
        return [output, card] if device is None else [output, card][device]

    def rec(self, frames, samplerate, channels, dtype, device):
        assert (samplerate, channels, dtype, device) == (48000, 2, "int32", 1)
        left = (tone(200, 0.5, seconds=frames // 48000, rate=48000) * 2**31).astype(np.int32)
        return np.stack([left, np.zeros_like(left)], axis=1)

    def wait(self):
        pass


def test_records_in_the_cards_own_format(monkeypatch):
    monkeypatch.setattr(audio, "sd", FakeSoundDevice())
    monkeypatch.setattr(audio, "AUDIO_CHUNK_SECONDS", 1)
    monkeypatch.setattr(audio, "_wait", lambda *args: None)
    chunk = audio._record_chunk(None)
    assert chunk.shape == (audio.AUDIO_SAMPLE_RATE,)
    assert audio._classify(chunk, audio.AUDIO_SAMPLE_RATE)[0] == "snore"
