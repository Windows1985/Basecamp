"""
Minimal I2C drivers for the four environmental sensors.

All of them expect a bare command write followed by a bare read. smbus2's
read_i2c_block_data() writes a register byte (0x00) before reading, which these
chips take as a command -- on the BH1750, 0x00 means "power down". i2c_msg does
exactly what the datasheets ask for.
"""
import time

try:
    import smbus2
except ImportError:
    smbus2 = None

from server.config import BH1750_ADDR, SCD40_ADDR, SGP40_ADDR, SHT40_ADDR


def crc8(data):
    """Sensirion CRC-8 (polynomial 0x31, init 0xFF)."""
    crc = 0xFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x31) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def word(value):
    """16-bit argument with its checksum, as Sensirion commands expect it."""
    pair = [(value >> 8) & 0xFF, value & 0xFF]
    return pair + [crc8(pair)]


def unpack_words(data, sensor):
    """Check and unpack a reply made of [high, low, crc] groups."""
    words = []
    for i in range(0, len(data), 3):
        if crc8(data[i:i + 2]) != data[i + 2]:
            raise OSError(f"{sensor}: CRC mismatch in word {i // 3}")
        words.append((data[i] << 8) | data[i + 1])
    return words


class I2CBus:
    """Raw command/response access to an I2C bus."""

    def __init__(self, bus_number):
        if smbus2 is None:
            raise RuntimeError("smbus2 is not installed")
        self._bus = smbus2.SMBus(bus_number)

    def write(self, addr, data):
        self._bus.i2c_rdwr(smbus2.i2c_msg.write(addr, data))

    def read(self, addr, count):
        message = smbus2.i2c_msg.read(addr, count)
        self._bus.i2c_rdwr(message)
        return list(message)

    def close(self):
        self._bus.close()


class SHT40:
    """Temperature and relative humidity."""

    def __init__(self, bus):
        self._bus = bus

    def read(self):
        self._bus.write(SHT40_ADDR, [0xFD])   # high precision, no heater
        time.sleep(0.01)
        raw_t, raw_h = unpack_words(self._bus.read(SHT40_ADDR, 6), "SHT40")
        temperature = -45.0 + 175.0 * raw_t / 65535.0
        humidity = -6.0 + 125.0 * raw_h / 65535.0
        return round(temperature, 2), round(max(0.0, min(100.0, humidity)), 2)


class BH1750:
    """Ambient light. Runs continuously, so reading never waits for a conversion."""

    def __init__(self, bus):
        self._bus = bus
        self._started = False

    def read(self):
        if not self._started:
            self._bus.write(BH1750_ADDR, [0x10])   # continuous, 1 lx resolution
            time.sleep(0.18)
            self._started = True
        try:
            high, low = self._bus.read(BH1750_ADDR, 2)
        except OSError:
            self._started = False   # it may have lost power; start it again next time
            raise
        return round(((high << 8) | low) / 1.2, 2)


class SCD40:
    """
    CO2. Measures by itself every 5 s once started; read() collects the result.

    Restarting the measurement for every reading, as earlier versions did, throws
    away the sensor's settling time and blocks the caller for at least 5 s.
    """

    def __init__(self, bus):
        self._bus = bus
        self._started = False

    def start(self):
        self.stop()   # a Pi restart does not power-cycle the sensor
        self._bus.write(SCD40_ADDR, [0x21, 0xB1])
        self._started = True

    def stop(self):
        try:
            self._bus.write(SCD40_ADDR, [0x3F, 0x86])
        except OSError:
            pass   # not acknowledged when it was already idle
        time.sleep(0.5)
        self._started = False

    def data_ready(self):
        self._bus.write(SCD40_ADDR, [0xE4, 0xB8])
        time.sleep(0.001)
        status, = unpack_words(self._bus.read(SCD40_ADDR, 3), "SCD40")
        return bool(status & 0x07FF)

    def read(self):
        """(co2_ppm, temperature, humidity), or None if no new sample is ready."""
        if not self._started:
            self.start()
            return None
        if not self.data_ready():
            return None
        self._bus.write(SCD40_ADDR, [0xEC, 0x05])
        time.sleep(0.001)
        co2, raw_t, raw_h = unpack_words(self._bus.read(SCD40_ADDR, 9), "SCD40")
        return co2, -45.0 + 175.0 * raw_t / 65535.0, 100.0 * raw_h / 65535.0

    def force_recalibration(self, target_ppm):
        """Forced recalibration. Returns the applied correction in ppm."""
        self.stop()
        self._bus.write(SCD40_ADDR, [0x36, 0x2F] + word(target_ppm))
        time.sleep(0.4)
        result, = unpack_words(self._bus.read(SCD40_ADDR, 3), "SCD40")
        if result == 0xFFFF:
            raise OSError("SCD40: forced recalibration failed; run it for 3+ minutes first")
        return result - 0x8000


class SGP40:
    """VOC sensor. Returns raw ticks; the gas index algorithm turns those into an index."""

    def __init__(self, bus):
        self._bus = bus

    @staticmethod
    def command(humidity=50.0, temperature=25.0):
        """measure_raw_signal. Humidity goes first, then temperature."""
        rh_ticks = int(round(max(0.0, min(100.0, humidity)) * 65535 / 100))
        t_ticks = int(round((max(-45.0, min(130.0, temperature)) + 45) * 65535 / 175))
        return [0x26, 0x0F] + word(rh_ticks) + word(t_ticks)

    def read(self, humidity=50.0, temperature=25.0):
        self._bus.write(SGP40_ADDR, self.command(humidity, temperature))
        time.sleep(0.03)
        raw, = unpack_words(self._bus.read(SGP40_ADDR, 3), "SGP40")
        return raw
