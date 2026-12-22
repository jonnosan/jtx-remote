"""sr18_factory and check_factory: the sound ROM checked against a known factory set's sector hashes with no dump,
and the gate it puts on sending stock 1.02. On the simulator, whose ROM is synthetic, so the tests give the check a
table made from the sim's own image (the embedded SOUNDROM V1.06d table is checked for shape only)."""
import hashlib
import struct
import time

import pytest

from jtxremote.core import cli
from jtxremote.devices import sr18 as S
from jtxremote.devices import sr18_cli as C
from jtxremote.devices import sr18_download as D
from jtxremote.devices import sr18_factory as FT
from jtxremote.devices import sr18_firmware as F
from jtxremote.devices import sr18_sim as M
from jtxremote.devices import sr18_writer as W

END = 0x100000                       # the sound ROM swept: 4 sectors (hashing 252 in Python takes a while)


def _rom(seed=3):
    """A synthetic NOR image up to END: SHA-256 blocks of (seed, counter)."""
    return b"".join(hashlib.sha256(struct.pack("<II", seed, k)).digest() for k in range(END // 32))


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(W, "NOR_END", END)


def _unit(img, **kw):
    sim = M.SimSR18(nor=img, record=True, **kw)
    return S.SR18(sim, reply_timeout=0.2), sim


def test_the_embedded_set_is_soundrom_v106d_from_one_units_dump():
    fs = FT.SOUNDROM_V106D
    assert fs.name == "SOUNDROM V1.06d"
    assert "one unit's dump" in fs.provenance and "untested" in fs.provenance
    assert len(fs.hashes) == (W.NOR_END - W.SOUNDROM_LO) // W.SECTOR == 252
    assert all(0 <= h < 1 << 32 for h in fs.hashes) and len(set(fs.hashes)) == 252
    assert len(fs.sha256) == 64 and int(fs.sha256, 16) >= 0
    ns = {}
    exec(FT.render(fs), ns)                                       # the generator writes exactly this module
    assert (ns["NAME"], ns["PROVENANCE"], ns["SHA256"], ns["HASHES"]) == (fs.name, fs.provenance, fs.sha256, fs.hashes)


def test_the_generator_reads_a_checked_dump(tmp_path, capsys):
    banks = [bytes([b]) * W.BANK for b in range(32)]
    for b, data in enumerate(banks):
        (tmp_path / f"bank_{b:02d}.bin").write_bytes(data)
    assert FT.main([str(tmp_path)]) == 1                          # no SHA256SUMS: refused
    (tmp_path / "SHA256SUMS").write_text("".join(f"{hashlib.sha256(d).hexdigest()}  bank_{b:02d}.bin\n"
                                                 for b, d in enumerate(banks)))
    capsys.readouterr()
    assert FT.main([str(tmp_path)]) == 0
    ns = {}
    exec(capsys.readouterr().out, ns)
    assert ns["SHA256"] == hashlib.sha256(b"".join(banks)).hexdigest()
    assert len(ns["HASHES"]) == 252
    assert ns["HASHES"][0] == W.hash16(bytes([0]) * W.SECTOR)      # 0x80000 is in bank 0
    assert ns["HASHES"][-1] == W.hash16(bytes([31]) * W.SECTOR)


def test_factory_unit_matches_and_nothing_is_written(small):
    img = _rom()
    d, sim = _unit(img)
    fs = FT.table_from_image(img, "sim")
    before = bytes(sim.nor)
    logs = []
    rep = W.check_factory(d, fs, log=logs.append)
    assert rep == {"matches": True, "differ": [], "unknown": False}
    assert bytes(sim.nor) == before and not sim.violations and sim.bank == 0
    assert logs[0].startswith("4 of 4 sound-ROM sectors match sim")


@pytest.mark.parametrize("stub", [W.V1, W.V2])
def test_one_edited_sector_is_listed(small, stub):
    img = _rom()
    d, sim = _unit(img)
    sim.nor[0xA0010] ^= 0xFF
    seen = []
    rep = W.check_factory(d, FT.table_from_image(img, "sim"), stub=stub, log=lambda *_: None,
                          progress=lambda k, n: seen.append((k, n)))
    assert rep == {"matches": False, "differ": [0xA0000], "unknown": False}
    assert seen == [(1, 4), (2, 4), (3, 4), (4, 4)]


def test_a_note_mid_sweep_does_not_fail_a_factory_unit(small):
    """v1: a note between the host's latch poke and the hash moves the bank; the differing sector is hashed again."""
    img = _rom()
    d, sim = _unit(img)
    latch, n = d.select_bank, []

    def select_then_note(bank):
        latch(bank)
        n.append(bank)
        if len(n) == 2:
            sim.relatch(7)                                        # a pad played just then: sector 0xa0000 misread
    d.select_bank = select_then_note
    logs = []
    rep = W.check_factory(d, FT.table_from_image(img, "sim"), log=logs.append)
    assert rep == {"matches": True, "differ": [], "unknown": False} and sim.bank == 0
    assert "1 matched when hashed again" in logs[0]
    sim.nor[0xA0010] ^= 0xFF                                       # a real edit still fails on the second hash
    n.clear()
    rep = W.check_factory(d, FT.table_from_image(img, "sim"), log=logs.append)
    assert rep["differ"] == [0xA0000]


def test_another_sound_rom_is_unknown_not_edits(small):
    d, _ = _unit(_rom(seed=3))
    rep = W.check_factory(d, FT.table_from_image(_rom(seed=5), "sim"), log=lambda *_: None)
    assert not rep["matches"] and rep["unknown"] and len(rep["differ"]) > 2


def test_a_table_of_the_wrong_size_is_refused(small):
    d, sim = _unit(_rom())
    with pytest.raises(W.WriteError, match="252 sector hashes, the sound ROM has 4"):
        W.check_factory(d, FT.SOUNDROM_V106D, log=lambda *_: None)
    assert not sim.transcript                                     # refused before anything was sent


def test_factory_rom_compares_as_before(small, tmp_path):
    """factory_rom's compare now goes through sound_rom_hashes: same sectors, nothing else changed."""
    img = _rom()
    (tmp_path / "bank_00.bin").write_bytes(img)
    d, sim = _unit(img)
    sim.nor[0xC0000] ^= 1
    assert W.factory_rom(d, str(tmp_path), log=lambda *_: None) == [0xC0000]


# ---- the CLI ------------------------------------------------------------------------------------------------------
def _cli(d, *argv):
    out = []
    try:
        rc = cli.main(["sr18", *argv], device=d, out=out.append)
    except SystemExit as e:
        return f"exit: {e.code}", out
    return rc, out


@pytest.fixture
def sim_set(small, monkeypatch):
    """The CLI's default set made the sim's (the embedded one is for a real unit's 252 sectors)."""
    img = _rom()
    monkeypatch.setattr(FT, "SOUNDROM_V106D", FT.table_from_image(img, "SOUNDROM V1.06d (sim)"))
    return img


def test_cli_check_factory(sim_set):
    d, sim = _unit(sim_set)
    rc, out = _cli(d, "check-factory")
    assert rc == 0 and any("the sound ROM is factory: all 4 sectors" in x for x in out)
    sim.nor[0x80002] ^= 1
    rc, out = _cli(d, "check-factory")
    assert rc == "exit: not factory" and any("0x80000" in x and "factory-rom --dump" in x for x in out)


def _stock_file(monkeypatch):
    """A synthetic update file taken for stock 1.02 (its SHA-256 put in STOCK_SHA256; no Alesis bytes)."""
    image = bytes((i * 29) & 0xFF for i in range(4 * D.BLOCK))
    syx = b"".join(D._encode_block(M.APP_AT + k, image[k:k + D.BLOCK]) for k in range(0, len(image), D.BLOCK))
    monkeypatch.setattr(F, "STOCK_SHA256", hashlib.sha256(syx).hexdigest())
    return syx


@pytest.fixture
def stock(sim_set, monkeypatch, tmp_path):
    syx = _stock_file(monkeypatch)
    p = tmp_path / "stock.syx"
    p.write_bytes(syx)
    return str(p)


def _send(sim, d, monkeypatch, path, *flags):
    """firmware-send with the sim's clock; Enter at the Download Ready prompt holds REC through a power-cycle."""
    monkeypatch.setattr(W, "time", sim.clock)
    monkeypatch.setattr(time, "sleep", sim.clock.sleep)
    prompts = []
    monkeypatch.setattr(C, "_wait_for_enter", lambda p: (prompts.append(p), sim.power_cycle(hold="REC")))
    rc, out = _cli(d, "firmware-send", path, *flags)
    return rc, out, prompts


def test_stock_is_sent_after_the_check_passes(stock, sim_set, monkeypatch):
    d, sim = _unit(sim_set)
    rc, out, prompts = _send(sim, d, monkeypatch, stock)
    assert rc == 0 and len(prompts) == 1 and "Download Ready" in prompts[0]
    assert any("the sound ROM is factory" in x for x in out)
    assert sim.mode == "download" and sim.download_bytes == 4 * D.BLOCK


def test_stock_is_refused_over_an_edited_sound_rom_unless_overridden(stock, sim_set, monkeypatch):
    d, sim = _unit(sim_set)
    sim.nor[0xE0000] ^= 1
    rc, out, prompts = _send(sim, d, monkeypatch, stock)
    assert rc == "exit: refused: stock 1.02 not sent, the sound ROM is not factory. --rom-not-factory-ok sends it anyway."
    assert not prompts and sim.mode == "app"
    assert any("1 sound-ROM sector(s) differ" in x and "0xe0000" in x for x in out)
    rc, out, prompts = _send(sim, d, monkeypatch, stock, "--rom-not-factory-ok")
    assert rc == 0 and prompts and sim.download_bytes == 4 * D.BLOCK
    assert any("sending stock 1.02 over sector(s) 0xe0000" in x and "stays in the sound ROM" in x for x in out)


def test_stock_over_an_unknown_sound_rom_says_so(stock, small, monkeypatch):
    monkeypatch.setattr(FT, "SOUNDROM_V106D", FT.table_from_image(_rom(seed=9), "SOUNDROM V1.06d (sim)"))
    d, sim = _unit(_rom())
    rc, out, _ = _send(sim, d, monkeypatch, stock)
    assert rc.startswith("exit: refused") and any("isn't SOUNDROM V1.06d (sim)" in x for x in out)


def test_a_silent_unit_is_refused_unless_overridden(stock, sim_set, monkeypatch):
    d, sim = _unit(sim_set)
    sim.power_cycle(hold="REC")                                   # already in Download Ready: no monitor
    rc, out, prompts = _send(sim, d, monkeypatch, stock)
    assert rc.startswith("exit: refused: the unit doesn't answer as V2.07") and sim.download_bytes == 0
    rc, out, prompts = _send(sim, d, monkeypatch, stock, "--rom-not-factory-ok")
    assert rc == 0 and not prompts and sim.download_bytes == 4 * D.BLOCK
    assert any("the sound ROM was not checked" in x for x in out)


def test_v207_is_sent_with_no_check(sim_set, monkeypatch, tmp_path):
    syx = _stock_file(monkeypatch)
    monkeypatch.setattr(F, "V207_SHA256", F.STOCK_SHA256)
    monkeypatch.setattr(F, "STOCK_SHA256", "0" * 64)
    (tmp_path / "v.syx").write_bytes(syx)
    d, sim = _unit(sim_set)
    sim.power_cycle(hold="REC")
    rc, out, prompts = _send(sim, d, monkeypatch, str(tmp_path / "v.syx"))
    assert rc == 0 and not prompts and sim.download_bytes == 4 * D.BLOCK
    assert not any("sound ROM" in x for x in out)


def test_check_factory_with_the_units_own_dump(small, tmp_path):
    img = _rom(seed=11)
    banks = [img + b"\xff" * (W.BANK - len(img))] + [b"\xff" * W.BANK] * 31
    for b, data in enumerate(banks):
        (tmp_path / f"bank_{b:02d}.bin").write_bytes(data)
    (tmp_path / "SHA256SUMS").write_text("".join(f"{hashlib.sha256(x).hexdigest()}  bank_{b:02d}.bin\n"
                                                 for b, x in enumerate(banks)))
    d, _ = _unit(img)
    rc, out = _cli(d, "check-factory", "--dump", str(tmp_path))
    assert rc == 0 and any("match this unit's own dump" in x for x in out)
