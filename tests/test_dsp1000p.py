"""jtx-remote DSP1000P plugin: the 48 monitor codec and driver against FakeDSP1000P (the four spaces, paging, the
poke rules, call, the meter stream, status), the CLI wiring, and the 2.0 builder's refusals."""
import hashlib

import pytest

from jtxremote.core import cli
from jtxremote.devices import dsp1000p as D
from jtxremote.firmware import dsp1000p_20 as F


def dev(**kw):
    sim = D.FakeDSP1000P(**kw)
    return D.DSP1000P(sim, reply_timeout=0.3), sim


def test_frame_and_address():
    assert D.frame(D.PEEK, [0, 1, 2, 3, 4])[:8] == bytes([0xF0, 0, 0x20, 0x32, 0x7F, 0x07, 0x48, 0x01])
    assert D.addr3(0x3FF) == [0x7F, 0x07, 0x00] and D.from_addr3(D.addr3(0xFFFF)) == 0xFFFF
    assert D.split(0x300B0) == (D.DSP, 0xB0)
    with pytest.raises(D.DSP1000PError):
        D.split(0x20400)                       # past the 1 KB EEPROM
    with pytest.raises(D.DSP1000PError):
        D.split(0x40000)                       # no space 4


def test_ping_and_stock():
    d, _ = dev()
    assert d.ping() and d.version()["version"] == "2.0"
    d, _ = dev(os="1.0a")                      # stock ignores command 48
    assert not d.ping() and d.version() is None


def test_peek_poke_pages_and_spaces():
    d, sim = dev()
    data = bytes((i * 37) & 0xFF for i in range(150))   # > 64: pages
    d.poke(0x20100, data)
    assert d.peek(0x20100, 150) == data == bytes(sim.mem[D.EEPROM][0x100:0x100 + 150])
    d.poke(0x30010, bytes([0x80, 0x01, 0xFF, 0x7F]))     # one DSP word, high bits included
    assert d.peek(0x30010, 4) == bytes([0x80, 0x01, 0xFF, 0x7F])


def test_poke_rules():
    d, _ = dev()
    with pytest.raises(D.DSP1000PError):
        d.poke(0x10000, b"\x00")              # code is read only
    with pytest.raises(D.DSP1000PError):
        d.poke(0x30002, b"\x00\x00\x00\x00")  # DSP: whole words only


def test_call_returns_a_and_b():
    d, sim = dev()
    assert d.call(0x6A46, 0x81, 0x05) == 0x0581
    assert sim.calls == [0x6A46]


def test_meters_and_status():
    d, sim = dev()
    m = d.meters(0.15)
    assert m and all((l, r) == sim.meter for _, l, r in m) and sim.rate == 0
    s = d.status()
    assert s["bpm"] == 120.0 and s["page_t"] == "sync" and s["sync"] and not s["clock"]
    assert (s["effect"], s["variation"]) == (10, 1)


def test_cli_wiring():
    out = []
    assert cli.main(["dsp1000p", "ping"], out=out.append, device=dev()[0]) == 0
    out.clear()
    assert cli.main(["dsp1000p", "status"], out=out.append, device=dev()[0]) == 0
    assert any(line.startswith("bpm") for line in out)


def test_builder_refuses_other_images(tmp_path):
    with pytest.raises(F.FirmwareError):
        F.build_image(bytes(0x8000))
    with pytest.raises(F.FirmwareError):
        F.build_image(bytes(0x7000))
    with pytest.raises(F.FirmwareError):
        F.build_image(bytes(0x8000) + b"\x01" * 0x8000)   # halves differ


def test_swap_is_its_own_inverse_and_moves_bits_3_4():
    assert F.swap_d3_d4(bytes([0x08, 0x10, 0x18, 0xE7])) == bytes([0x10, 0x08, 0x18, 0xE7])
    x = bytes(range(256))
    assert F.swap_d3_d4(F.swap_d3_d4(x)) == x


def test_patch_runs_stay_in_the_image_and_do_not_overlap():
    end = 0
    for a, h in F.PATCH:
        assert a >= end and a + len(bytes.fromhex(h)) <= F.SIZE
        end = a + len(bytes.fromhex(h))
    assert len(F.RESULT_CHIP_SHA256) == len(hashlib.sha256().hexdigest())
