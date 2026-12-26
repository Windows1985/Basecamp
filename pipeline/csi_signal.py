"""
From one CSI packet to the few numbers worth storing. Shared by the live daemon, the
synthetic generator and the tests.

The receiver turns its gain up and down between packets, which scales every subcarrier by the
same factor. On recordings from real ESP32-S3 boards that moves the raw amplitude by 5-35 %,
far more than a breath does. So nothing here depends on the raw amplitude:

  level      mean amplitude in dB with the reported gain taken off. The strongest breathing
             signal as long as the reported gain is exact.
  shape 1-3  the slowest three cosine components of amplitude / mean across the band. Needs no
             gain at all. A chest reflection changes the band smoothly, noise does not.

pipeline/csi.py takes breathing from whichever shows it more clearly and movement from shape.
"""
import numpy as np

N_SUBCARRIERS = 64          # as the ESP32 stores them: 0..31, then -32..-1
SIGNAL_NAMES = ("level", "shape1", "shape2", "shape3")

# In the legacy training field, -26..26 without 0 carry a signal. The hardware may spoil the
# first two stored values, and 7 and 21 (either side) are pilots.
_UNUSED = {-21, -7, 0, 1, 7, 21}
USED_SUBCARRIERS = np.array([k % N_SUBCARRIERS for k in range(-26, 27) if k not in _UNUSED])

_n = len(USED_SUBCARRIERS)
_COSINES = np.sqrt(2 / _n) * np.cos(
    np.pi * np.outer(np.arange(1, 4), np.arange(_n) + 0.5) / _n)


def gain_db(agc_gain, fft_gain):
    """
    Receiver gain in dB from the two values in the packet.

    1 dB per AGC step and 1/4 dB per FFT step is how Espressif's gain compensation reads them;
    Espressif does not document it. If it were wrong, level would be noisy and shape would win.
    """
    return agc_gain + fft_gain / 4.0


def packet_signals(csi, gain=0.0):
    """
    Reduce CSI of shape (..., 64) to signals of shape (..., 4), in SIGNAL_NAMES order.

    gain: receiver gain in dB, one value or one per packet. Packets without any signal
    give NaN.
    """
    amplitude = np.abs(np.asarray(csi)[..., USED_SUBCARRIERS])
    mean = amplitude.mean(axis=-1)
    mean = np.where(mean > 0, mean, np.nan)
    relative = amplitude / mean[..., None]
    return np.concatenate([
        (20 * np.log10(mean) - gain)[..., None],
        relative @ _COSINES.T,
    ], axis=-1)


def downsample(signals, factor):
    """Average consecutive packets: (n, 4) -> (n // factor, 4)."""
    n = len(signals) // factor
    return signals[:n * factor].reshape(n, factor, -1).mean(axis=1)
