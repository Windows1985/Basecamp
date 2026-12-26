"""
Synthetic CSI generator for pipeline validation.

Generates realistic complex CSI matrices with known ground-truth breathing
rates and movement events so that the feature-extraction pipeline can be
verified against known answers before real hardware is available.

A chest that moves with the breath changes neighbouring subcarriers alike and distant ones
differently, because its reflection takes a slightly longer path than the direct signal. So the
modulation depth here varies smoothly across the band. On top of that come noise and the
receiver's gain, which jumps from packet to packet.
"""
import numpy as np

from pipeline.csi_signal import N_SUBCARRIERS, USED_SUBCARRIERS


def generate_synthetic_csi(
    duration_seconds,
    breathing_rate_bpm,
    movement_events=None,
    packet_rate=100,
    snr_db=20,
    movement_duration_seconds=2.0,
    rng_seed=None,
):
    """
    Generate a synthetic complex CSI matrix with embedded breathing and movement.

    Args:
        duration_seconds: Total recording duration.
        breathing_rate_bpm: True breathing rate to embed (ground truth).
        movement_events: List of timestamps (seconds) for movement bursts.
        packet_rate: CSI packets per second from the ESP32 (default 100).
        snr_db: Amplitude SNR relative to the breathing-free baseline.
        movement_duration_seconds: Duration of each movement burst.
        rng_seed: Optional seed for reproducibility.

    Returns:
        csi_matrix : complex ndarray [n_packets, 64], subcarriers in the ESP32's order
        ground_truth : dict with true breathing rate, movement timestamps, gain per packet etc.
    """
    rng = np.random.default_rng(rng_seed)
    movement_events = list(movement_events) if movement_events else []

    n_packets = int(duration_seconds * packet_rate)
    t = np.arange(n_packets) / float(packet_rate)
    f_breath = breathing_rate_bpm / 60.0

    n_used = len(USED_SUBCARRIERS)

    # Per-subcarrier baseline amplitude (realistic gain variation across band)
    A_base = rng.uniform(1.0, 3.0, n_used)

    # Modulation depth: part common to the band, part turning smoothly across it
    position = np.linspace(0.0, 1.0, n_used)
    depth = 0.04 + 0.08 * np.cos(np.pi * position + rng.uniform(0.0, 2.0 * np.pi))

    # Amplitude matrix: [n_packets x used subcarriers]
    amp = A_base[None, :] * (
        1.0 + depth[None, :] * np.sin(2.0 * np.pi * f_breath * t[:, None])
    )

    # Random static carrier phase per subcarrier (represents static multipath)
    carrier_phase = rng.uniform(0.0, 2.0 * np.pi, n_used)
    csi = amp * np.exp(1j * carrier_phase[None, :])

    # Add complex Gaussian noise at the requested SNR
    signal_power = float(np.mean(amp ** 2))
    noise_power = signal_power / (10.0 ** (snr_db / 10.0))
    noise_std = np.sqrt(noise_power / 2.0)
    noise = noise_std * (
        rng.standard_normal((n_packets, n_used))
        + 1j * rng.standard_normal((n_packets, n_used))
    )
    csi = csi + noise

    # Movement events: broadband high-amplitude burst across all subcarriers
    burst_amp = float(np.mean(A_base)) * 5.0
    burst_samples = int(movement_duration_seconds * packet_rate)
    for event_time in movement_events:
        start = int(event_time * packet_rate)
        end = min(n_packets, start + burst_samples)
        if start >= n_packets:
            continue
        burst = burst_amp * (
            rng.standard_normal((end - start, n_used))
            + 1j * rng.standard_normal((end - start, n_used))
        )
        csi[start:end, :] += burst

    # Receiver gain: mostly steady, now and then a few dB up or down
    gain = 30.0 + rng.choice([0, 0, 0, 0, -3, 2], n_packets)
    matrix = np.zeros((n_packets, N_SUBCARRIERS), dtype=complex)
    matrix[:, USED_SUBCARRIERS] = csi * 10.0 ** ((gain[:, None] - 30.0) / 20.0)

    ground_truth = {
        "breathing_rate_bpm": float(breathing_rate_bpm),
        "breathing_rate_hz": float(f_breath),
        "movement_events": movement_events,
        "duration_seconds": int(duration_seconds),
        "packet_rate": int(packet_rate),
        "gain_db": gain,
        "snr_db": float(snr_db),
    }

    return matrix, ground_truth
