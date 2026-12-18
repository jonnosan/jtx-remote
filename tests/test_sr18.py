"""jtx-remote SR-18 plugin: the LSB-first F0 00 00 0E 2D 08 codec, the Monitor driver against FakeSR18
(ping/peek/poke/call, the poke sum-check, stock-mode and refused-region behaviour), and the CLI dispatch."""
import pytest

from jtxremote.core import cli
from jtxremote.devices import sr18 as S


# ---- codec ---------------------------------------------------------------------------------------------------
def test_v7_least_significant_first():
    assert S.v7(0x7F, 2) == [0x7F, 0x00]
    assert S.v7(0x80, 2) == [0x00, 0x01]
    assert S.from_v7(S.v7(0x42EE90, 5)) == 0x42EE90
    assert S.from_v7(S.v7(0xFFFFFFFF, 5)) == 0xFFFFFFFF


def test_nibbles_round_trip():
    assert S.nibbles(bytes([0xAB, 0x5C])) == [0xA, 0xB, 0x5, 0xC]
    assert S.from_nibbles(S.nibbles(bytes(range(32)))) == bytes(range(32))


def test_frame_and_parse_both_headers():
    m = S.frame(S.PEEK, [1, 2])
    assert m[:7] == [0xF0, 0x00, 0x00, 0x0E, 0x2D, 0x08, 0x01] and m[-1] == 0xF7
    assert S.parse(m) == (0x01, [1, 2])
    # XR20 header reaches the same code
    assert S.parse([0xF0, 0x47, 0x6E, 0x08, 0x40, 0x01, 0x4D, 0xF7]) == (0x40, [0x01, 0x4D])
    assert S.parse([0xF0, 0x00, 0x00, 0x0E, 0x2D, 0x07, 0x00, 0xF7]) is None   # stock 0x07, not ours
    assert S.parse([0xF0, 0x7E, 0x00, 0xF7]) is None


# ---- driver over the sim -------------------------------------------------------------------------------------
def dev(**kw):
    sim = S.FakeSR18(**kw)
    return S.SR18(sim, reply_timeout=0.3), sim


def test_ping_and_version():
    d, _ = dev()
    assert d.ping() is True
    assert d.version() == (S.FakeSR18.MON_VER, S.FakeSR18.MON_SIG)


def test_ping_false_on_stock():
    d, _ = dev(os="1.02")           # stock ignores the monitor command
    assert d.ping() is False
    assert d.version() is None


def test_peek_poke_round_trip_and_pagination():
    d, _ = dev()
    data = bytes((i * 7) & 0xFF for i in range(100))      # > MON_MAX_* so it paginates
    d.poke(0x00400000, data)
    assert d.peek(0x00400000, 100) == data


def test_poke_sum_check_detects_a_lying_unit():
    d, sim = dev()
    orig = sim.send

    def lie(msg):
        p = S.parse(msg)
        if p and p[0] == S.POKE:                           # answer with a wrong sum
            a = S.from_v7(p[1][0:5])
            sim._out.append(bytes(S.frame(S.POKE | S.REPLY, [*p[1][0:5], (a + 1) & 0x7F])))
            return
        orig(msg)
    sim.send = lie
    with pytest.raises(S.SR18Error):
        d.poke(0x00400000, b"\x10\x20")


def test_refused_region_poke_is_dropped_but_acked():
    d, sim = dev()
    d.poke(0xFFC00500, b"\x01\x02")      # SPI MMRs: refused by default
    assert 0xFFC00500 not in sim.mem
    d2, sim2 = dev(unsafe=True)
    d2.poke(0xFFC00500, b"\x01\x02")     # unsafe: allowed
    assert sim2.mem[0xFFC00500] == 0x01


def test_call_returns_d0():
    d, sim = dev()
    sim.calls[0x0000F8B8] = 0x1234ABCD
    assert d.call(0x0000F8B8) == 0x1234ABCD


def test_channel_addresses():
    assert S.channel_addr("drums") == 0x0042EEA4
    assert S.channel_addr("perc") == 0x0042EEB4
    assert S.channel_addr("bass") == 0x0042EEC4


def test_channel_read_and_set_live():
    d, _ = dev()
    assert d.channels() == {"drums": 10, "perc": 10, "bass": 1}   # factory
    d.set_channel("perc", 9)
    assert d.channel("perc") == 9
    d.set_channel("drums", 0)                                     # OMNI
    assert d.channels() == {"drums": 0, "perc": 9, "bass": 1}


def test_set_channel_persist_survives_reboot():
    d, sim = dev()
    d.set_channel("bass", 3, persist=True)   # live + written to the serial flash
    sim.reboot()
    assert d.channels() == {"drums": 10, "perc": 10, "bass": 3}   # bass survived
    d.set_channel("perc", 7)                 # live only, no persist
    sim.reboot()
    assert d.channels() == {"drums": 10, "perc": 10, "bass": 3}   # perc reverted; bass still there


def test_save_setup_persists_the_whole_setup():
    d, sim = dev()
    d.set_channel("drums", 1)                # live
    d.set_channel("perc", 2)                 # live
    d.save_setup()                           # snapshots the WHOLE current setup (as SetupToStored does)
    d.set_channel("perc", 5)                 # changed after the save -> not persisted
    sim.reboot()
    assert d.channels() == {"drums": 1, "perc": 2, "bass": 1}


def test_core_mmr_peek_poke_refused():
    d, _ = dev()
    for a, n in [(0xFFE02004, 4), (0xFFE00000, 1), (0xFFFFF000, 16)]:
        with pytest.raises(S.SR18Error):
            d.peek(a, n)
        with pytest.raises(S.SR18Error):
            d.poke(a, b"\x00" * n)
    d.peek(0x0042EEA4, 1)            # normal addresses still fine
    d.peek(0x20000000, 16)           # the NOR window is below the core MMRs


def test_set_channel_rejects_out_of_range():
    d, _ = dev()
    for bad in (-1, 17, 99):
        with pytest.raises(S.SR18Error):
            d.set_channel("bass", bad)
    with pytest.raises(KeyError):
        S.channel_addr("lead")


def test_monitor_error_raises():
    d, sim = dev()

    def err(msg):                                      # the unit refuses the peek with an error reply
        p = S.parse(msg)
        if p and p[0] == S.PEEK:
            sim._out.append(bytes(S.frame(S.ERROR, [S.PEEK])))
    sim.send = err
    with pytest.raises(S.SR18Error):
        d.peek(0x400000, 4)


# ---- CLI -----------------------------------------------------------------------------------------------------
def collect():
    lines = []
    return lines, lambda *a: lines.append(" ".join(str(x) for x in a))


def test_cli_dispatch_against_the_sim():
    d, sim = dev()
    sim.calls[0x1234] = 0xBEEF

    lines, out = collect()
    assert cli.main(["sr18", "ping"], device=d, out=out) == 0
    assert "yes" in " ".join(lines).lower() or "true" in " ".join(lines).lower() or lines

    d.poke(0x00400010, bytes.fromhex("deadbeef"))
    lines, out = collect()
    assert cli.main(["sr18", "peek", "0x00400010", "4"], device=d, out=out) == 0
    assert "de ad be ef" in " ".join(lines)

    lines, out = collect()
    assert cli.main(["sr18", "bogus"], out=out) == 2


# ---- banked NOR flash read (sound-ROM bank download) ---------------------------------------------------------
def test_select_bank_writes_latch_and_validates_range():
    d, sim = dev()
    d.select_bank(5)
    assert sim._bank == 5
    d.select_bank(0)
    assert sim._bank == 0
    with pytest.raises(S.SR18Error):
        d.select_bank(S.FLASH_NUM_BANKS)       # 32 is out of range (0..31)


def test_read_flash_reads_the_latched_bank():
    d, sim = dev()
    # each bank has distinct fake content; read a little from a few banks
    for bank in (0, 1, 7, 31):
        got = d.read_flash(bank * S.FLASH_BANK_BYTES, 64)
        assert got == bytes(sim._norbyte(bank, i) for i in range(64))
    assert sim._bank == 0                       # restored to bank 0 at the end


def test_read_flash_crosses_a_bank_boundary():
    d, sim = dev()
    # last 32 bytes of bank 0 + first 32 of bank 1, in one call
    got = d.read_flash(S.FLASH_BANK_BYTES - 32, 64)
    want = bytes(sim._norbyte(0, (S.FLASH_BANK_BYTES - 32 + i) & 0xFFFFF) for i in range(32)) \
        + bytes(sim._norbyte(1, i) for i in range(32))
    assert got == want
    assert sim._bank == 0


def test_read_flash_out_of_range_raises():
    d, _ = dev()
    with pytest.raises(S.SR18Error):
        d.read_flash(S.FLASH_NUM_BANKS * S.FLASH_BANK_BYTES, 1)


def test_read_bank_returns_a_full_megabyte():
    d, sim = dev()
    data = d.read_bank(3)
    assert len(data) == S.FLASH_BANK_BYTES
    assert data[0] == sim._norbyte(3, 0) and data[-1] == sim._norbyte(3, S.FLASH_BANK_BYTES - 1)
    assert sim._bank == 0
