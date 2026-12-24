"""jtx-remote Pyramid plugin: the F0 7D codec, the key map, the driver against FakePyramid, the firmware patcher,
and the CLI dispatch."""
import os

import pytest

from jtxremote.core import cli
from jtxremote.devices import pyramid as P
from jtxremote.firmware import pyraos_403_m3 as fw


def no_sleep(monkeypatch):
    monkeypatch.setattr(P.time, "sleep", lambda *a, **k: None)


# ---- codec ---------------------------------------------------------------------------------------------------
def test_septets_most_significant_first():
    assert P.septets(0x7F, 2) == [0x00, 0x7F]
    assert P.septets(0x80, 2) == [0x01, 0x00]
    assert P.septets(1 << 14, 3) == [0x01, 0x00, 0x00]
    assert P.from_septets(P.septets(0x0802C7E8, 5)) == 0x0802C7E8


def test_nibbles_and_frame():
    assert P.nibbles(bytes([0xAB, 0x5C])) == [0xA, 0xB, 0x5, 0xC]
    assert P.decode_bytes(P.nibbles(bytes(range(20)))) == bytes(range(20))
    m = P.frame(P.PEEK, [1, 2])
    assert m[:3] == [0xF0, 0x7D, 0x50] and m[-1] == 0xF7
    assert P.parse(m) == (0x50, [1, 2])
    assert P.parse([0xF0, 0x7E, 0x00, 0xF7]) is None


# ---- key map -------------------------------------------------------------------------------------------------
def test_key_map():
    assert P.KEYS["live"] == (0xF0, 0) and P.KEYS["bpm"] == (0xF7, 0)
    assert P.KEYS["play"] == (0xB4, 0) and P.KEYS["stop"] == (0xB3, 0)
    assert P.KEYS["solo"] == (0x70, 0) and P.KEYS["time"] == (0x74, 0)
    assert P.pad(1) == (0x90, 0) and P.pad(16) == (0x90, 15)
    assert P.encoder_click(5) == (0xD6, 0)        # 0xD5 skipped
    assert P.key_code("pad5") == (0x90, 4) and P.key_code("enc2") == (0xD2, 0)
    assert "live" in P.key_names() and "pad16" in P.key_names()


# ---- driver over the sim -------------------------------------------------------------------------------------
def dev():
    sim = P.FakePyramid()
    return P.Pyramid(sim, reply_timeout=0.3), sim


def test_peek_poke_round_trip_and_pagination():
    d, _ = dev()
    d.poke(0x20001000, bytes(range(40)))
    assert d.peek(0x20001000, 40) == bytes(range(40))   # 16+16+8


def test_poke_splits_long_writes_and_peek_asks_again():
    d, sim = dev()
    sent, send = [], sim.send
    sim.send = lambda m: (sent.append(len(m)), send(m))[1]
    data = bytes(i & 0xFF for i in range(600))
    d.poke(0x20001000, data)
    assert len(sent) == 3 and max(sent) < 750 and d.peek(0x20001000, 600) == data
    lost = [1]
    sim.send = lambda m: lost.pop() if lost else send(m)       # the first request goes missing
    assert d.peek(0x20001000, 16) == data[:16]


def test_ping_and_hw_version():
    d, sim = dev()
    assert d.ping() is True and d.hw_version() == 0x84
    for i in range(len(P.BLOB_SIG)):
        sim.mem.pop(P.BLOB_BASE + i, None)
    assert d.ping() is False


def test_press_injects_and_switches_mode(monkeypatch):
    no_sleep(monkeypatch)
    d, sim = dev()
    d.press("step")
    assert sim.injected == [(0xF1, 0), (0xE1, 0)] and chr(sim.fb[0]) == "S"


def test_chord(monkeypatch):
    no_sleep(monkeypatch)
    d, sim = dev()
    d.chord("seq", "pad3")
    assert sim.injected == [(0xF3, 0), (0x90, 2), (0x80, 2), (0xE3, 0)]


def test_encoder_turns(monkeypatch):
    no_sleep(monkeypatch)
    d, sim = dev()
    d.turn(2, hold="bpm")
    d.turn(-1, encoder=3)
    assert sim.injected == [(0xF7, 0), (0x20, 0), (0x20, 0), (0xE7, 0), (0x13, 0)]
    sim.injected.clear()
    lines = []
    assert cli.main(["pyramid", "turn", "-2", "--encoder", "1"], device=d, out=lines.append) == 0
    assert sim.injected == [(0x11, 0)] * 2 and lines == ["ok"]


def test_read_screen():
    d, _ = dev()
    rows = d.read_screen()
    assert len(rows) == P.H and len(rows[0]) == P.W
    d.poke(P.FRAMEBUFFER, bytes([0x01]))
    assert d.read_screen()[0][0] == 1


def test_capture_keys():
    class Pressing(P.FakePyramid):
        def recv(self, timeout=0):
            if self.flags & P.KEY_DUP and not getattr(self, "_done", False):
                self._done = True
                self.press_physical(0x90, 4)
            return super().recv(timeout)
    d = P.Pyramid(Pressing(), reply_timeout=0.2)
    assert d.capture_keys(0.1) == [(0x90, 4)]


# ---- firmware ------------------------------------------------------------------------------------------------
def test_firmware_constants_and_refusal():
    assert len(fw.BLOB) == 1328 and len(fw.SPLICES) == 8
    assert all(len(exp) == len(new) and len(new) in (4, 8) for _, exp, new in fw.SPLICES)
    with pytest.raises(fw.FirmwareError):
        fw.build_image(b"\x00" * 1000)            # not stock 4.03


@pytest.mark.skipif(not os.environ.get("JTX_PYRAOS_STOCK"),
                    reason="set JTX_PYRAOS_STOCK to a stock PyraOs 4.03 to test the full build")
def test_firmware_reproduces_the_image():
    import hashlib
    with open(os.environ["JTX_PYRAOS_STOCK"], "rb") as f:
        stock = f.read()
    img = fw.build_image(stock)
    assert len(img) == fw.RESULT_LEN
    assert hashlib.sha256(img).hexdigest() == fw.RESULT_SHA256


# ---- CLI -----------------------------------------------------------------------------------------------------
def collect():
    lines = []
    return lines, lambda *a: lines.append(" ".join(str(x) for x in a))


def test_cli_dispatch_against_the_sim():
    d = P.Pyramid(P.FakePyramid(), reply_timeout=0.3)
    lines, out = collect()
    assert cli.main(["pyramid", "ping"], device=d, out=out) == 0
    assert lines == ["answering"]
    lines, out = collect()
    assert cli.main(["pyramid", "peek", "0x0809b000", "4"], device=d, out=out) == 0
    assert lines == ["c0 b2 01 b5"]


def test_cli_keys_and_flash_help_need_no_port():
    d = P.Pyramid(None)
    lines, out = collect()
    assert cli.main(["pyramid", "keys"], device=d, out=out) == 0
    assert "live" in lines[0]
    lines, out = collect()
    assert cli.main(["pyramid", "flash-help"], device=d, out=out) == 0
    assert "SD card" in lines[0]


def test_cli_unknown_verb_and_unsupported():
    _, out = collect()
    assert cli.main(["pyramid", "bogus"], out=out) == 2
