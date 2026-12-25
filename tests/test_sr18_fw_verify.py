"""Checking a firmware update landed whole: `sr18_writer.verify_app` (the app's NOR hashed on the unit a 128 KB piece
at a time, read only) and `sr18 firmware-verify`, on the simulator with a V2.07-shaped synthetic update (no Alesis
bytes). The hole is the one seen on a unit on 25 Dec 2026: NOR 0x40000-0x4003F left 0xFF by a skipped block."""
import hashlib
import time

import pytest

from jtxremote.core import cli
from jtxremote.devices import sr18 as S
from jtxremote.devices import sr18_firmware as F
from jtxremote.devices import sr18_sim as M
from jtxremote.devices import sr18_writer as W

from test_sr18_firmware import APP_LEN, v207_shaped_update


@pytest.fixture(scope="module")
def update():
    return v207_shaped_update()


def _flashed(syx, monkeypatch):
    """A sim unit given `syx` through its boot loader (on the sim's clock), then power-cycled into the app."""
    sim = M.SimSR18(record=True)
    monkeypatch.setattr(time, "sleep", sim.clock.sleep)
    sim.power_cycle(hold="REC")
    F.stream_update(sim, syx)
    assert sim.download_state == "ready"
    sim.power_cycle()
    return S.SR18(sim, reply_timeout=0.2), sim


def test_a_whole_update_verifies(update, monkeypatch):
    image, syx = update
    d, sim = _flashed(syx, monkeypatch)
    assert bytes(sim.nor[F.APP_AT:F.APP_AT + APP_LEN]) == image
    assert W.verify_app(d, image) == []
    assert not sim.violations


def test_the_hole_a_skipped_block_leaves_is_found(update, monkeypatch):
    image, syx = update
    d, sim = _flashed(syx, monkeypatch)
    sim.nor[0x40000:0x40040] = b"\xff" * 0x40                     # block 682's tail, as seen on the unit
    bad = W.verify_app(d, image)
    assert [(a, n) for a, n, _, _ in bad] == [(0x40000, 0x20000)]
    a, n, unit, want = bad[0]
    assert unit == W.hash16(bytes(sim.nor[a:a + n])) and want == W.hash16(image[a - F.APP_AT:a - F.APP_AT + n])


def test_the_pieces_are_one_sector_each_within_bank_0(update, monkeypatch):
    image, _ = update
    d = S.SR18(M.SimSR18(), reply_timeout=0.2)
    asked = []
    real = W.nor_hash
    monkeypatch.setattr(W, "nor_hash", lambda dd, s, n=W.SECTOR, stub=W.V1: (asked.append((s, n, stub)),
                                                                             real(dd, s, n, stub=stub))[1])
    bad = W.verify_app(d, image)
    assert asked == [(0x20000, 0x20000, W.V2), (0x40000, 0x20000, W.V2), (0x60000, 0xFFD0, W.V2)]
    assert len(bad) == 3                                          # an empty (0xFF) NOR: every piece differs


def test_refuses_odd_empty_and_past_bank_0_touching_nothing():
    sim = M.SimSR18(record=True)
    d = S.SR18(sim, reply_timeout=0.2)
    for img in (b"", b"\x00" * 3, b"\x00" * (W.BANK - F.APP_AT + 2)):
        with pytest.raises(W.WriteError):
            W.verify_app(d, img)
    assert sim.transcript == []
    assert W.verify_app(d, b"\xff" * (W.BANK - F.APP_AT)) == []   # up to the end of bank 0 is allowed


def test_verify_app_leaves_the_nor_alone(update, monkeypatch):
    image, syx = update
    d, sim = _flashed(syx, monkeypatch)
    before = hashlib.sha256(sim.nor).digest()
    W.verify_app(d, image)
    assert hashlib.sha256(sim.nor).digest() == before


# ---- the CLI ------------------------------------------------------------------------------------------------------
def _cli(d, *argv):
    out = []
    try:
        rc = cli.main(["sr18", *argv], device=d, out=out.append)
    except SystemExit as e:
        return f"exit: {e.code}", out
    return rc, out


@pytest.fixture
def v207_file(update, monkeypatch, tmp_path):
    _, syx = update
    monkeypatch.setattr(F, "V207_SHA256", hashlib.sha256(syx).hexdigest())
    p = tmp_path / "v207.syx"
    p.write_bytes(syx)
    return str(p)


def test_cli_firmware_verify_passes_a_whole_update(update, v207_file, monkeypatch):
    d, sim = _flashed(update[1], monkeypatch)
    rc, out = _cli(d, "firmware-verify", v207_file)
    assert rc == 0 and any("V2.07 verified: all 327632 app bytes" in x for x in out)


def test_cli_firmware_verify_names_the_piece_and_says_resend_the_whole_file(update, v207_file, monkeypatch):
    d, sim = _flashed(update[1], monkeypatch)
    sim.nor[0x40000:0x40040] = b"\xff" * 0x40
    rc, out = _cli(d, "firmware-verify", v207_file)
    assert rc == "exit: firmware not verified"
    assert any("NOR 0x40000+0x20000" in x for x in out)
    assert any("WHOLE update again" in x and "Never a part" in x for x in out)


def test_cli_firmware_verify_refuses_a_file_that_is_not_v207(update, tmp_path):
    p = tmp_path / "other.syx"
    p.write_bytes(update[1])
    d = S.SR18(M.SimSR18(), reply_timeout=0.2)
    rc, _ = _cli(d, "firmware-verify", str(p))
    assert rc.startswith("exit: refused") and "not the V2.07 build" in rc


def test_firmware_send_of_v207_points_at_the_verify(update, v207_file, monkeypatch):
    sim = M.SimSR18()
    monkeypatch.setattr(time, "sleep", sim.clock.sleep)
    sim.power_cycle(hold="REC")
    rc, out = _cli(S.SR18(sim, reply_timeout=0.2), "firmware-send", v207_file)
    assert rc == 0 and sim.download_bytes == APP_LEN
    assert any(f"sr18 firmware-verify {v207_file}" in x for x in out)


def test_cli_firmware_verify_on_a_unit_that_does_not_answer_says_resend(update, v207_file, monkeypatch):
    sim = M.SimSR18()
    sim.power_cycle(hold="REC")                                   # no monitor: as after an update that did not land
    monkeypatch.setattr(W, "MONITOR_WARMUP", 0.0)
    rc, _ = _cli(S.SR18(sim, reply_timeout=0.05), "firmware-verify", v207_file)
    assert rc.startswith("exit: no answer from the V2.07 monitor") and "WHOLE update again" in rc


def test_a_check_that_could_not_run_is_not_called_a_bad_flash(update, monkeypatch):
    """v2's error codes (here E_BUSY: the sample DMA never stopped) are not hashes: the check says it did not run,
    and never advises a resend of a good flash."""
    image, syx = update
    d, sim = _flashed(syx, monkeypatch)
    sim.dma_stuck = True
    with pytest.raises(W.WriteError, match="the check did not run"):
        W.verify_app(d, image)
    sim.dma_stuck = False
    assert W.verify_app(d, image) == []

