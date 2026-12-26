"""The hardware self-test: faults must show as faults, with advice."""
import socket
import threading
import time

import numpy as np
import pytest

from server import selftest
from server.csi_ingest import PACKET, PACKET_MAGIC, PACKET_VERSION
from server.sensors import crc8


class FakeBus:
    def __init__(self, *words):
        self._reply = []
        for value in words:
            pair = [value >> 8, value & 0xFF]
            self._reply += pair + [crc8(pair)]

    def write(self, addr, data):
        pass

    def read(self, addr, count):
        return self._reply[:count]


class DeadBus(FakeBus):
    def write(self, addr, data):
        raise OSError(121, "Remote I/O error")


def test_climate():
    assert selftest.check_climate(FakeBus(0x6000, 0x7000)) == "20.6 °C, 49 % humidity"


@pytest.mark.parametrize("check", [selftest.check_climate, selftest.check_light,
                                   selftest.check_voc, selftest.check_co2])
def test_missing_sensor_gives_wiring_advice(check):
    with pytest.raises(selftest.Fault, match="no answer") as fault:
        check(DeadBus())
    assert "pin 3" in fault.value.advice


def test_co2():
    # Any non-zero status means "ready", so the reply works for both commands
    assert selftest.check_co2(FakeBus(612, 0x6000, 0x7000), wait=lambda _: None) == "612 ppm"


def test_clock(tmp_path):
    (tmp_path / "name").write_text("rtc-ds1307 1-0068\n")
    (tmp_path / "since_epoch").write_text(str(int(time.time())))
    assert "agrees" in selftest.check_clock(tmp_path)
    (tmp_path / "since_epoch").write_text("946684800")     # flat battery: year 2000
    with pytest.raises(selftest.Fault, match="off"):
        selftest.check_clock(tmp_path)
    with pytest.raises(selftest.Fault, match="no clock chip"):
        selftest.check_clock(tmp_path / "none")


def test_microphone():
    noise = np.random.default_rng(1).normal(0, 0.001, 16000)
    assert "hears something (-60 dB" in selftest.judge_microphone(noise)
    with pytest.raises(selftest.Fault, match="only silence"):
        selftest.judge_microphone(np.zeros(16000))
    with pytest.raises(selftest.Fault, match="loud"):
        selftest.judge_microphone(noise * 700)


def _send(port, nodes):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for sequence in range(20):
            for node in nodes:
                sock.sendto(PACKET.pack(PACKET_MAGIC, PACKET_VERSION, node, -50, 30, 0, sequence,
                                        bytes(128)), ("127.0.0.1", port))
            time.sleep(0.02)


@pytest.mark.parametrize("nodes, message", [
    ((1, 2), None), ((1,), "node_2 not heard; node_1 is fine"), ((), "node_1 and node_2 not heard"),
])
def test_nodes(nodes, message):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    sender = threading.Thread(target=_send, args=(port, nodes))
    sender.start()
    try:
        if message is None:
            assert selftest.check_nodes(0.6, port) == "node_1, node_2 are sending"
        else:
            with pytest.raises(selftest.Fault) as fault:
                selftest.check_nodes(0.6, port)
            assert str(fault.value) == message
    finally:
        sender.join()


def test_report_counts_faults_and_goes_on(capsys):
    def broken():
        raise selftest.Fault("no data", "Swap the wires.")

    def crashes():
        raise RuntimeError("boom")

    faults = selftest.run(["a", "b", "c"], {"a": broken, "b": crashes, "c": lambda: "fine"})
    out = capsys.readouterr().out
    assert faults == 2
    assert "FAIL a" in out and "-> Swap the wires." in out
    assert "RuntimeError: boom" in out and "ok   c" in out


def test_does_not_interrupt_a_night(db, monkeypatch, capsys):
    from server.db import connect
    from server.timeutil import utcnow
    monkeypatch.setattr(selftest.config, "DB_PATH", db)
    assert not selftest._recording()
    with connect(db) as conn:
        conn.execute("INSERT INTO sleep_sessions (bed_entry) VALUES (?)", (utcnow().isoformat(),))
    assert selftest._recording()
