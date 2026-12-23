"""sr18_display: the screen's fields, indicators and the panel lights, decoded from made-up bytes and read from the
simulated unit (three peeks). Where they live is read from the firmware; nothing here has been read on a unit."""
import struct

import pytest

from jtxremote.devices import sr18 as S
from jtxremote.devices import sr18_display as D
from jtxremote.devices import sr18_sim as M
from jtxremote.devices import sr18_writer as W


def glass(f0=b"", f1=b"", f2=b"", f3=b"", cursor=0xFF) -> bytes:
    g = bytearray(24)
    g[0:8] = f0.ljust(8, b" ")
    g[9:15] = f1.ljust(6, b" ")
    g[16:18] = f2.ljust(2, b" ")
    g[19:22] = f3.ljust(3, b" ")
    g[23] = cursor
    return bytes(g)


def words(w0, w1, g) -> bytes:
    return struct.pack("<II", w0, w1) + g


def test_addresses_and_read_set():
    assert D.WORDS == 0x42EB58 and D.GLASS == D.WORDS + 8 and D.BLINK == 0x42EB94 and D.LEDS == 0x42ECE8
    assert D.READS == ((0x42EB58, 32), (0x42EB94, 4), (0x42ECE8, 25))
    assert all(n <= S.MON_MAX_PEEK for _, n in D.READS)
    assert sorted(D.PAD_LEDS) == [3, 4, 5, 6, 11, 12, 13, 14, 19, 20, 21, 22]


def test_drums_muted_flash_and_the_pattern_page():
    w0 = 1 << 7 | 1 << 4 | 1 << 6 | 1 << 28 | 1 << 9 | 1 << 13 | 1 << 12    # PATTERN TEMPO PRESET A QUANT SWING DRUMS
    w1 = 0x0D | 0x200                                                           # 1/16, swing OFF
    leds = bytearray(25)
    leds[16] = 1                     # PLAY lit
    leds[18] = 5                     # MUTE blinking
    leds[2] = 1
    for i in D.PAD_LEDS:
        leds[i] = 1
    out = D.decode(words(w0, w1, glass(b"Rock 1", b"", b"00", b"120")), struct.pack("<I", 1 << 12), bytes(leds))
    assert out["field0"] == "Rock 1  " and out["field1"] == "      " and out["field2"] == "00" and out["field3"] == "120"
    assert out["cursor"] is None
    assert out["indicators"] == {"TEMPO": "on", "PRESET": "on", "PATTERN": "on", "QUANTIZE": "on", "DRUMS": "blink",
                                 "SWING": "on", "A": "on"}
    assert out["quantize"] == "1/16" and out["swing"] == "OFF" and out["octave"] is None
    assert out["leds"] == {"TEMPO": "off", "FILL": "off", "A": "on", "REC": "off", "B": "off", "PLAY": "on", "MUTE": "blink"}
    assert out["pads"] == ["on"] * 12


def test_blink_mask_only_counts_lit_bits_virtual_rec_and_odd_values():
    leds = bytearray(25)
    leds[8] = 1
    leds[24] = 5                     # the virtual REC overrides LED 8
    leds[0] = 3                      # a timed pulse reads as lit
    out = D.decode(words(1 << 11 | 1 << 19 | 1 << 20, 0x800 | 0x3F, glass(b"\xc1BC\x01", b"xyz", b"7A", b"-9x", 2)),
                   struct.pack("<I", 0xFFFFFFFF), bytes(leds))
    assert out["indicators"] == {"PERC": "blink", "BASS": "blink", "OCTAVE": "blink"}
    assert out["field0"] == "ABC     " and out["field1"] == "xyz   " and out["field2"] == "7 " and out["field3"] == "-9 "
    assert out["cursor"] == 2 and out["octave"] == "+1" and out["quantize"] == "0x3f" and out["swing"] is None
    assert out["leds"]["REC"] == "blink" and out["leds"]["TEMPO"] == "on"
    with pytest.raises(ValueError):
        D.decode(bytes(31), bytes(4), bytes(25))


def test_read_display_is_three_peeks_on_the_sim():
    sim = M.SimSR18(record=True)
    d = S.SR18(sim)
    sim.ram[D.WORDS:D.WORDS + 32] = words(1 << 24 | 1 << 7, 0, glass(b"BEAT 001", b"", b"12", b"098"))
    sim.ram[D.LEDS + 16] = 5
    at = len(sim.transcript)
    out = W.Panel(d, clock=sim.clock).display()
    sent = [m for way, m in sim.transcript[at:] if way == "in"]
    assert len(sent) == 3
    assert out["indicators"] == {"PATTERN": "on", "PTN_PLAY": "on"} and out["field2"] == "12" and out["leds"]["PLAY"] == "blink"
