"""I2C protocols against a fake bus, and how the logger copes with failing sensors."""
import pytest

from server import sensors
from server.config import BH1750_ADDR, SCD40_ADDR, SGP40_ADDR, SHT40_ADDR
from server.logger import RealSensors


class FakeBus:
    """Answers reads with prepared bytes; sensors in `dead` do not respond."""

    def __init__(self):
        self.written, self.dead = [], set()
        self.replies = {
            SHT40_ADDR: sensors.word(26214) + sensors.word(32768),       # 25.0 C, 56.5 %
            BH1750_ADDR: [0x00, 0x78],                                   # 100 lx
            SGP40_ADDR: sensors.word(30000),
        }
        self.co2 = 800

    def write(self, addr, data):
        if addr in self.dead:
            raise OSError("Remote I/O error")
        self.written.append((addr, list(data)))

    def read(self, addr, count):
        if addr in self.dead:
            raise OSError("Remote I/O error")
        if addr == SCD40_ADDR:
            reply = (sensors.word(0x8001) if count == 3 else
                     sensors.word(self.co2) + sensors.word(26214) + sensors.word(32768))
        else:
            reply = self.replies[addr]
        assert len(reply) == count
        return reply


@pytest.fixture
def bus(monkeypatch):
    monkeypatch.setattr(sensors.time, "sleep", lambda seconds: None)
    return FakeBus()


def test_crc_matches_the_datasheet_example():
    assert sensors.crc8([0xBE, 0xEF]) == 0x92


def test_corrupt_reply_is_an_error():
    with pytest.raises(OSError, match="CRC"):
        sensors.unpack_words([0xBE, 0xEF, 0x00], "SHT40")


def test_readings(bus):
    temperature, humidity = sensors.SHT40(bus).read()
    assert temperature == pytest.approx(25.0, abs=0.01)
    assert humidity == pytest.approx(56.5, abs=0.01)
    assert sensors.BH1750(bus).read() == 100.0
    assert sensors.SGP40(bus).read() == 30000


def test_scd40_measures_continuously(bus):
    scd40 = sensors.SCD40(bus)
    assert scd40.read() is None          # the first call starts it
    assert scd40.read()[0] == 800
    assert scd40.read()[0] == 800
    starts = [d for a, d in bus.written if (a, d) == (SCD40_ADDR, [0x21, 0xB1])]
    assert len(starts) == 1


def test_sgp40_default_compensation_matches_the_datasheet():
    assert sensors.SGP40.command() == [0x26, 0x0F, 0x80, 0x00, 0xA2, 0x66, 0x66, 0x93]


def _collect(source, seconds=30):
    for _ in range(seconds):
        source.sample()
    return source.collect()


def test_logger_row_from_healthy_sensors(bus):
    row = _collect(RealSensors(bus))
    assert row["temperature"] == pytest.approx(25.0, abs=0.01)
    assert (row["co2_ppm"], row["light_lux"], row["max_lux"]) == (800, 100, 100)


def test_dead_sensor_leaves_its_column_empty_and_recovers(bus):
    """A failing sensor used to be replaced by made-up values."""
    source = RealSensors(bus)
    bus.dead = {SCD40_ADDR}
    row = _collect(source)
    assert row["co2_ppm"] is None and row["light_lux"] == 100
    assert "SCD40" in source.status
    bus.dead = set()
    assert _collect(source)["co2_ppm"] == 800
    assert source.status == "running"
