"""sr18_sim: the real SR18 driver and the real sr18_writer / sr18_download / sr18_firmware functions, end to end
against the wire-level simulated unit (no Alesis bytes: the sound ROM and the update file are synthetic)."""
import hashlib
import pathlib
import struct
import time
import wave

import pytest

from jtxremote.devices import sr18 as S
from jtxremote.devices import sr18_download as D
from jtxremote.devices import sr18_firmware as F
from jtxremote.devices import sr18_keys as K
from jtxremote.devices import sr18_sim as M
from jtxremote.devices import sr18_soundrom as SR
from jtxremote.devices import sr18_writer as W
from jtxremote.formats import sr18file as f

QUIET = dict(log=lambda *_: None)
S0, S1 = 0x90000, 0xA0100                 # two factory samples: one in the directory's sector, one in the next
S1_FRAMES = 64
KM_AT = 0x82014                           # the one sound's keymap


def _build_rom() -> bytes:
    """A minimal valid sound ROM over two sectors (as test_sr18._build_rom): 2 samples, 1 sound, 1 drum kit."""
    img = bytearray(b"\xff" * 0xC0000)

    def put(off, data):
        img[off:off + len(data)] = data

    def field(addr, base):
        put(addr, struct.pack("<I", base - addr))

    base_s = 0x81000
    field(SR.SAMPLES, base_s)
    put(base_s, struct.pack("<I", 2))
    put(base_s + 4, struct.pack("<II", S0 - (base_s + 4), 20) + b"aaaa0001")
    put(base_s + 20, struct.pack("<II", S1 - (base_s + 20), 12 + 2 * S1_FRAMES) + b"bbbb0002")
    put(S0, struct.pack("<IHBBI", 4, 22050, 1, 2, 0xFFFFFFFF) + bytes(range(8)))
    put(S1, struct.pack("<IHBBI", S1_FRAMES, 22050, 1, 2, 0xFFFFFFFF) + bytes(range(2 * S1_FRAMES)))
    base_m = 0x82000
    field(SR.MULTISAMPLES, base_m)
    put(base_m, struct.pack("<I", 1))
    put(base_m + 4, struct.pack("<II", KM_AT - (base_m + 4), 0x124) + b"TestKik\x00")
    km = bytearray(0x124)
    km[0:8], km[18:26] = b"aaaa0001", b"bbbb0002"
    put(KM_AT, bytes(km))
    field(0x80004, 0x83300); put(0x83300, struct.pack("<I", 0))
    field(0x80014, 0x83400); put(0x83400, struct.pack("<I", 0))
    base_p = 0x84000
    field(0x80034, base_p)
    put(base_p, struct.pack("<I", 1))
    put(base_p + 4, struct.pack("<II", 16, 0x1F8) + b"Kit1\x00\x00\x00\x00")
    body = bytearray(0x1F8)
    body[21] = 1
    body[24:32] = b"TestKik\x00"
    put(base_p + 20, bytes(body))
    field(SR.PATTERNS, 0x83000); put(0x83000, struct.pack("<I", 2))
    field(SR.SONGS, 0x83200); put(0x83200, struct.pack("<I", 1))
    return bytes(img)


def _dump_dir(tmp_path, rom):
    d = tmp_path / "dump"
    d.mkdir()
    (d / "bank_00.bin").write_bytes(rom + b"\xff" * (W.BANK - len(rom)))
    return d


def _wav(path, frames):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(22050)
        w.writeframes(frames)


def _build(tmp_path, name, slot, frames, keymap=None):
    """An upload set (slots.tsv + a WAV) and a keymaps file, as `sr18song build` writes them."""
    up = tmp_path / name
    up.mkdir()
    _wav(up / "x.wav", frames)
    blob = W.sample_blob(up / "x.wav", 1 << 20)
    (up / "slots.tsv").write_text(f"slot\tfile\tbytes\n{slot}\tx.wav\t{len(blob)}\n")
    km = tmp_path / f"{name}_keymaps.tsv"
    rows = "sound\tflash\tdescriptor\n" + (f"TestKik\t{KM_AT:#x}\t{keymap.hex()}\n" if keymap else "")
    km.write_text(rows)
    return up, km, blob


def unit(nor=None, **kw):
    sim = M.SimSR18(nor=nor, **kw)
    return S.SR18(sim, reply_timeout=0.2), sim


@pytest.fixture
def small_nor(monkeypatch):
    """Sweeps of the sound ROM stop after the two sectors the synthetic ROM uses (hashing 252 sectors in Python
    takes a while); the sim still holds the whole 32 MB."""
    monkeypatch.setattr(W, "NOR_END", 0xC0000)


# ---- the monitor --------------------------------------------------------------------------------------------
def test_ping_states_stock_thru_and_duplicate():
    d, _ = unit()
    assert d.ping_state() == ("ok", (M.SimSR18.MON_VER, M.SimSR18.MON_SIG))
    assert unit(os="1.02")[0].ping_state(timeout=0.05) == ("silent", None)
    d, sim = unit(thru=True, duplicate=True)                      # an echoing cable, a doubled reply
    assert d.version() == (M.SimSR18.MON_VER, M.SimSR18.MON_SIG)
    assert d.peek(W.SCREEN, 6) == b"Rock 1"


def test_read_flash_honours_the_latch_across_banks():
    nor = bytes((i * 13) & 0xFF for i in range(2 * W.BANK))
    d, sim = unit(nor)
    assert d.read_flash(W.BANK - 100, 200) == nor[W.BANK - 100:W.BANK + 100]
    assert sim.bank == 0


def test_rules_raise_when_strict():
    d, sim = unit()
    for _ in range(W.RUN):
        d.poke(W.BUF, b"\x01")
    with pytest.raises(M.SimRuleBroken, match="without a call"):
        d.poke(W.BUF, b"\x01")
    d, _ = unit()
    with pytest.raises(M.SimRuleBroken, match="before it was loaded"):
        d.call(W.FW_CODE)
    d, _ = unit()
    W.load_writer(d)
    with pytest.raises(M.SimRuleBroken, match="freezes"):
        W.op(d, W.OP_CALL, W.BROADCAST, W.KEY_DOWN, 9)
    d, sim = unit()
    with pytest.raises(M.SimRuleBroken, match="core MMRs"):
        sim.send(bytes(S.frame(S.PEEK, [*S.v7(0xFFE02004, 5), *S.v7(4, 2)])))     # past the driver's own refusal
    d, _ = unit()
    with pytest.raises(M.SimRuleBroken, match="live app code"):
        d.poke(0x200210, b"\x00")


def test_too_many_pokes_is_recorded_but_not_a_wedge():
    d, sim = unit(strict=False)
    for i in range(W.RUN + 2):
        d.poke(W.BUF + i, bytes([i + 1]))                       # the 7th and 8th still land and are answered
    assert len(sim.violations) == 2 and not sim.wedged
    assert d.peek(W.BUF, W.RUN + 2) == bytes(range(1, W.RUN + 3))


def test_a_wedge_silences_the_unit_until_a_power_cycle():
    d, sim = unit(strict=False)
    with pytest.raises(S.SR18Error, match="no poke reply"):
        d.poke(0x200200, bytes(48))                              # runs into 0x200210
    assert sim.wedged and d.ping_state(timeout=0.05) == ("silent", None)
    sim.power_cycle()
    assert d.ping_state()[0] == "ok"


def test_a_note_relatches_the_bank_under_the_stub():
    """The hazard an absolute-offset stub removes: a note between `select_bank` and the stub's erase moves the erase."""
    nor = bytearray(_build_rom() + b"\xff" * (W.BANK - 0xC0000))
    nor += bytes(range(256)) * (W.BANK // 256)                    # bank 1: something to lose
    d, sim = unit(bytes(nor), note_bank=1)
    W.load_writer(d)
    d.select_bank(0)
    sim.send(bytes([0x99, 36, 100]))                              # someone plays a pad
    W.op(d, W.OP_ERASE, 0xA0000)
    assert sim.nor[W.BANK + 0xA0000:W.BANK + 0xC0000] == b"\xff" * W.SECTOR
    assert sim.nor[0xA0000:0xC0000] == nor[0xA0000:0xC0000]


# ---- sr18_writer end to end ---------------------------------------------------------------------------------
def test_dump_rom_of_one_bank_matches_the_nor(tmp_path, monkeypatch):
    nor = bytes((i * 7 + (i >> 12)) & 0xFF for i in range(2 * W.BANK))
    d, sim = unit(nor)
    monkeypatch.setattr(W, "time", sim.clock)
    said = []
    W.dump_rom(d, tmp_path, banks=[1], log=said.append)
    assert (tmp_path / "bank_01.bin").read_bytes() == nor[W.BANK:]
    assert sim.bank == 0 and not (tmp_path / "SHA256SUMS").exists()
    assert 8 * 60 < sim.clock.t < 20 * 60                         # on the wire: minutes a bank (measured ~11.5)
    assert "bank 01 done" in said


def test_rmw_sector_on_the_sim(tmp_path):
    rom = _build_rom()
    d, sim = unit(rom)
    W.load_writer(d)
    s = 0xA0000
    sect = bytearray(rom[s:s + W.SECTOR])
    sect[0x100:0x200] = bytes(range(256))
    W.rmw_sector(d, s, bytes(sect), rom[s:s + W.SECTOR], **QUIET)
    assert bytes(sim.nor[s:s + W.SECTOR]) == bytes(sect)
    assert bytes(sim.nor[:s]) == rom[:s] and set(sim.nor[s + W.SECTOR:]) == {0xFF}
    allowed = [W.GAP, (S.FLASH_BANK_LATCH, S.FLASH_BANK_LATCH + 2)]
    assert all(any(lo <= a and a + n <= hi for lo, hi in allowed) for a, n in sim.poked)
    assert not sim.violations


def test_install_then_another_song_then_factory_rom(tmp_path, small_nor, monkeypatch):
    rom = _build_rom()
    dump = _dump_dir(tmp_path, rom)
    d, sim = unit(rom)
    monkeypatch.setattr(W, "time", sim.clock)
    up_a, km_a, blob_a = _build(tmp_path, "a", "bbbb0002", bytes(range(255, 127, -1)))    # 64 frames into S1
    W.install(d, dump, up_a, km_a, **QUIET)
    want_a = bytearray(rom)
    want_a[S1:S1 + len(blob_a)] = blob_a
    assert bytes(sim.nor[:len(rom)]) == bytes(want_a)

    keymap = bytearray(rom[KM_AT:KM_AT + W.DESC])
    keymap[8] = 0x7F
    up_b, km_b, blob_b = _build(tmp_path, "b", "aaaa0001", b"\x10\x20" * 4, keymap)       # S0 + the keymap
    monkeypatch.setattr(W, "peek_sector", lambda *a: pytest.fail("read back a sector a known build explains"))
    W.install(d, dump, up_b, km_b, **QUIET, was=[(up_a, km_a)])
    want_b = bytearray(rom)
    want_b[S0:S0 + len(blob_b)] = blob_b
    want_b[KM_AT:KM_AT + W.DESC] = keymap
    assert bytes(sim.nor[:len(rom)]) == bytes(want_b)               # song A's sector is back to the dump

    assert W.factory_rom(d, dump, go=True, **QUIET, was=[(up_b, km_b)]) == [0x80000]
    assert bytes(sim.nor[:len(rom)]) == rom and sim.bank == 0
    assert not sim.violations


def test_restore_writes_the_serial_flash(monkeypatch):
    blocks = f.allocate({(f.SETUP, 0): f.setup_file(None)})
    syx, img = b"".join(f.restore_messages(blocks)), b"".join(blocks)
    d, sim = unit(sf=b"\x11" * M.SF_BYTES)
    monkeypatch.setattr(W, "time", sim.clock)
    W.restore(d, syx, **QUIET)
    assert bytes(sim.sf[:len(img)]) == img and set(sim.sf[len(img):]) == {0xFF}
    assert not sim.violations


def test_panel_on_the_sim(monkeypatch):
    d, sim = unit()
    monkeypatch.setattr(W, "time", sim.clock)
    p = W.Panel(d)
    assert p.screen() == "Rock 1" and not p.running()
    p.song_mode()
    p.top()
    assert p.running() and (W.LOCATE, 0, 0) in sim.fn_calls
    p.stop()
    assert not p.running()


# ---- the boot loader ----------------------------------------------------------------------------------------
def _stream(port, syx, monkeypatch, clock):
    monkeypatch.setattr(time, "sleep", clock.sleep)
    return D.stream_download(port, syx)


def _flash(port, syx, monkeypatch, clock):
    monkeypatch.setattr(time, "sleep", clock.sleep)
    return F.stream_update(port, syx)


def test_recovery_download_rewrites_a_sector(tmp_path, monkeypatch):
    rom = _build_rom()
    broken = bytearray(rom)
    broken[0xA0000:0xC0000] = b"\xff" * W.SECTOR                    # erased, never rewritten
    sim = M.SimSR18(nor=bytes(broken))
    syx = D.build_sector_download(SR.DumpReader(_dump_dir(tmp_path, rom)).read, 0xA0000)
    sim.power_cycle(hold="REC")
    _stream(sim, syx, monkeypatch, sim.clock)
    assert sim.download_state == "ready" and bytes(sim.nor[:len(rom)]) == rom
    assert sim.download_bytes == len(D.split_messages(syx)) * D.BLOCK


def test_a_bad_block_hangs_the_loader(tmp_path):
    rom = _build_rom()
    msgs = D.split_messages(D.build_sector_download(SR.DumpReader(_dump_dir(tmp_path, rom)).read, 0xA0000))
    sim = M.SimSR18()
    sim.power_cycle(hold="REC")
    bad = bytearray(msgs[1])
    bad[20] ^= 0x01
    for m in (msgs[0], bytes(bad), msgs[2]):
        sim.send(m)
    assert sim.download_state == "csum" and sim.download_bytes == D.BLOCK


def test_a_firmware_update_through_the_loader_brings_up_the_monitor(monkeypatch):
    """A synthetic app ("V1.02" at the version string) edited by apply_edits, flashed, power-cycled: it answers."""
    at = M.VERSION_AT - M.APP_AT
    image = bytearray((i * 29) & 0xFF for i in range((at // D.BLOCK + 2) * D.BLOCK))
    image[at:at + 5] = b"V1.02"
    stock = b"".join(D._encode_block(M.APP_AT + k, image[k:k + D.BLOCK]) for k in range(0, len(image), D.BLOCK))
    ours = F.apply_edits(stock, [("version string", at, hashlib.sha256(b"V1.02").hexdigest(), b"V2.07".hex())])
    sim = M.SimSR18(os="auto")
    d = S.SR18(sim, reply_timeout=0.2)
    assert d.ping_state(timeout=0.05) == ("silent", None)
    sim.power_cycle(hold="REC")
    _flash(sim, stock, monkeypatch, sim.clock)
    sim.power_cycle()
    assert d.ping_state(timeout=0.05) == ("silent", None)          # stock: still no monitor
    sim.power_cycle(hold="REC")
    _flash(sim, ours, monkeypatch, sim.clock)
    sim.power_cycle()
    assert d.ping_state()[0] == "ok"
    assert bytes(sim.nor[M.VERSION_AT:M.VERSION_AT + 5]) == b"V2.07" and not sim.violations


def _kinds(transcript):
    """The host's frames as (op, detail): the latch, stub load, params, data pokes told apart by address."""
    out = []
    for way, m in transcript:
        if way != "in":
            continue
        op, pl = S.parse(m)
        a = S.from_v7(pl[0:5])
        if op == S.PEEK:
            out.append("peek-stub" if a >= W.FW_CODE and a < W.FW_CODE + len(W.FLASHWRITE) else "peek-nor")
        elif op == S.POKE:
            out.append({S.FLASH_BANK_LATCH: "latch", W.FW_PARAMS: "params"}.get(a, "load" if W.FW_CODE <= a <
                       W.FW_CODE + len(W.FLASHWRITE) else f"poke {a:#x}"))
        elif op == S.CALL:
            out.append("call")
    return out


def _collapse(kinds):
    out = []
    for k in kinds:
        if out and out[-1][0] == k:
            out[-1][1] += 1
        else:
            out.append([k, 1])
    return [(k, n) for k, n in out]


def test_dump_rom_checks_each_sector_on_the_unit(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "BANK", 2 * W.SECTOR)                  # the first 256 KB of a bank: two sectors
    nor = bytes((i * 7 + (i >> 12)) & 0xFF for i in range(2 * S.FLASH_BANK_BYTES))
    d, sim = unit(nor, record=True)
    monkeypatch.setattr(W, "time", sim.clock)
    W.dump_rom(d, tmp_path, banks=[1], **QUIET)
    assert (tmp_path / "bank_01.bin").read_bytes() == nor[S.FLASH_BANK_BYTES:S.FLASH_BANK_BYTES + 2 * W.SECTOR]
    assert not sim.violations and sim.bank == 0
    per_piece = -(-W.PIECE_READ // S.MON_MAX_PEEK)
    stub = -(-len(W.FLASHWRITE) // S.MON_MAX_PEEK)
    load = -(-len(W.FLASHWRITE) // S.MON_MAX_POKE)
    piece = [("latch", 1), ("peek-nor", per_piece)]
    assert _collapse(_kinds(sim.transcript)) == _collapse(
        [k for k, n in piece * 8 + [("peek-stub", stub), ("load", load), ("latch", 1), ("params", 1), ("call", 1)]
         + piece * 8 + [("peek-stub", stub), ("latch", 1), ("params", 1), ("call", 1), ("latch", 1)]
         for k in [k] * n])


def test_dump_rom_reads_a_garbled_sector_again(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "BANK", 2 * W.SECTOR)
    nor = bytes((i * 7 + (i >> 12)) & 0xFF for i in range(2 * S.FLASH_BANK_BYTES))
    d, sim = unit(nor)
    monkeypatch.setattr(W, "time", sim.clock)
    sim.garble(S.FLASH_BANK_BYTES + W.SECTOR + 0x1234)            # one byte of the second sector, once
    said = []
    W.dump_rom(d, tmp_path, banks=[1], log=said.append)
    assert (tmp_path / "bank_01.bin").read_bytes() == nor[S.FLASH_BANK_BYTES:S.FLASH_BANK_BYTES + 2 * W.SECTOR]
    again = [x for x in said if "reading it again" in x]
    assert len(again) == 1 and "sector 0x20000" in again[0] and not sim.garbles and not sim.violations


def test_dump_rom_gives_up_after_its_tries_and_cuts_the_part_back(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "BANK", 2 * W.SECTOR)
    nor = bytes((i * 7 + (i >> 12)) & 0xFF for i in range(2 * S.FLASH_BANK_BYTES))
    d, sim = unit(nor)
    monkeypatch.setattr(W, "time", sim.clock)
    for _ in range(W.READ_TRIES):
        sim.garble(W.SECTOR + 5)
    with pytest.raises(W.DumpError):
        W.dump_rom(d, tmp_path, banks=[0], **QUIET)
    assert (tmp_path / "bank_00.part").read_bytes() == nor[:W.SECTOR]           # the checked first sector only
    assert sim.bank == 0
    W.dump_rom(d, tmp_path, banks=[0], **QUIET)                                  # run again: it carries on
    assert (tmp_path / "bank_00.bin").read_bytes() == nor[:2 * W.SECTOR]


def test_dump_rom_resume_checks_the_part_and_reloads_the_stub(tmp_path, monkeypatch):
    """A `.part` from an earlier run: its whole sectors are checked on the unit (a bad one read again in place), the
    one it stopped in is carried on from its end; the stub, lost to a power-cycle, is loaded again."""
    monkeypatch.setattr(W, "BANK", 2 * W.SECTOR)
    nor = bytes((i * 7 + (i >> 12)) & 0xFF for i in range(2 * S.FLASH_BANK_BYTES))
    d, sim = unit(nor)
    monkeypatch.setattr(W, "time", sim.clock)
    W.load_writer(d)
    sim.power_cycle()
    bad = bytearray(nor[:W.SECTOR + W.PIECE_READ])
    bad[0x100] ^= 0xFF                                            # a sector an earlier, unchecked run got wrong
    (tmp_path / "bank_00.part").write_bytes(bytes(bad))
    said = []
    W.dump_rom(d, tmp_path, banks=[0], log=said.append)
    assert (tmp_path / "bank_00.bin").read_bytes() == nor[:2 * W.SECTOR]
    assert sum("reading it again" in x for x in said) == 1
    assert not sim.violations


# ---- the v2 stub (absolute offsets; UNTESTED ON A UNIT: these check the host against the stub's own semantics) --
class Noisy:
    """A port where someone plays a pad after every host message: each Note On re-latches the bank (note_bank)."""

    def __init__(self, sim):
        self.sim = sim

    def send(self, msg):
        self.sim.send(msg)
        self.sim.send(bytes([0x99, 36, 100]))

    def recv(self, timeout=0):
        return self.sim.recv(timeout)


def test_v2_answers_its_version_and_v1_does_not():
    d, sim = unit()
    W.load_writer(d, W.V2)
    assert W.op(d, W.OP_VERSION, stub=W.V2) == W.V2_SIG
    W.load_writer(d)
    assert W.op(d, W.OP_VERSION) == 0                                  # v1: its unknown-op no-op


def test_v2_a_note_cannot_move_the_erase():
    """The bank-latch hazard test above, with v2: the erase lands at the absolute offset whatever the note latched."""
    nor = bytearray(_build_rom() + b"\xff" * (W.BANK - 0xC0000))
    nor += bytes(range(256)) * (W.BANK // 256)
    d, sim = unit(bytes(nor), note_bank=1)
    W.load_writer(d, W.V2)
    sim.send(bytes([0x99, 36, 100]))
    assert W.op(d, W.OP_ERASE, 0xA0000, stub=W.V2) == 0
    assert sim.nor[0xA0000:0xC0000] == b"\xff" * W.SECTOR
    assert sim.nor[W.BANK:2 * W.BANK] == nor[W.BANK:] and sim.bank == sim.shadow_bank


def test_v2_refuses_below_the_sound_rom_past_32mb_and_across_banks():
    nor = bytes((i * 11) & 0xFF for i in range(2 * W.BANK))
    d, sim = unit(nor)
    W.load_writer(d, W.V2)
    for code, off, n, want in [(W.OP_ERASE, 0x0, 0, W.E_RANGE), (W.OP_ERASE, 0x60000, 0, W.E_RANGE),
                               (W.OP_ERASE, 0x2000000, 0, W.E_RANGE), (W.OP_ERASE, 0x80010, 0, W.E_ALIGN),
                               (W.OP_PROGRAM_BUF, 0x7FFE0, 64, W.E_RANGE), (W.OP_PROGRAM_BUF, 0xFFFE0, 64, W.E_RANGE),
                               (W.OP_PROGRAM_BUF, 0x80010, 32, W.E_ALIGN), (W.OP_COPY, 0x0, 32, W.E_RANGE),
                               (W.OP_NOR_HASH, 0x1FFFFFE, 4, W.E_RANGE), (1, 0x80000, 16, W.E_OP)]:
        assert W.op(d, code, off, src=W.BUF, n=n, stub=W.V2) == want, (code, hex(off))
    assert bytes(sim.nor[:len(nor)]) == nor
    assert W.op(d, W.OP_NOR_HASH, 0x0, n=64, stub=W.V2) == W.hash16(nor[:64])     # reading bank 0 is allowed
    with pytest.raises(W.WriteError, match="refused"):
        W._v2(d, "erase", W.OP_ERASE, 0x40000)
    sim.dma_stuck = True
    with pytest.raises(W.WriteError, match="DMA"):
        W.rmw_sector(d, 0x80000, bytes(W.SECTOR), nor[0x80000:0xA0000], **QUIET, stub=W.V2)
    assert bytes(sim.nor[:len(nor)]) == nor


def test_v2_rmw_sector_under_notes_never_latches_from_the_host(tmp_path):
    """A sector in bank 1, a note after every host message (each re-latching bank 0): v2 writes exactly the target,
    and the host's frames never touch the latch."""
    nor = bytes((i * 13 + (i >> 9)) & 0xFF for i in range(2 * W.BANK))
    sim = M.SimSR18(nor=nor, note_bank=0, record=True)
    d = S.SR18(Noisy(sim), reply_timeout=0.2)
    W.load_writer(d, W.V2)
    s = W.BANK + 0x40000
    sect = bytearray(nor[s:s + W.SECTOR])
    sect[0x9000:0x9400] = bytes(range(256)) * 4
    W.rmw_sector(d, s, bytes(sect), W.peek_sector(d, s, stub=W.V2), **QUIET, stub=W.V2)
    assert bytes(sim.nor[s:s + W.SECTOR]) == bytes(sect)
    assert bytes(sim.nor[:s]) == nor[:s] and bytes(sim.nor[s + W.SECTOR:2 * W.BANK]) == nor[s + W.SECTOR:]
    assert "latch" not in _kinds([(w, m) for w, m in sim.transcript if m[0] == 0xF0])
    allowed = [W.GAP]
    assert all(any(lo <= a and a + n <= hi for lo, hi in allowed) for a, n in sim.poked)
    assert not sim.violations


def test_v2_install_then_factory_rom_reading_back(tmp_path, small_nor, monkeypatch):
    rom = _build_rom()
    dump = _dump_dir(tmp_path, rom)
    d, sim = unit(rom, note_bank=7)
    monkeypatch.setattr(W, "time", sim.clock)
    up, km, blob = _build(tmp_path, "a", "bbbb0002", bytes(range(255, 127, -1)))
    W.install(d, dump, up, km, **QUIET, stub=W.V2)
    want = bytearray(rom)
    want[S1:S1 + len(blob)] = blob
    assert bytes(sim.nor[:len(rom)]) == bytes(want)
    with pytest.raises(W.ForeignDump):                                  # not named with --was: not explained
        W.factory_rom(d, dump, go=True, **QUIET, stub=W.V2)
    assert W.factory_rom(d, dump, go=True, **QUIET, stub=W.V2, put_back=1) == [0xA0000]   # read back, put back
    assert bytes(sim.nor[:len(rom)]) == rom and not sim.violations


def test_product_setting_sets_the_byte_and_the_reply_header():
    sim = M.SimSR18()
    d = S.SR18(sim)
    assert sim.product == "sr18" and d.identify()["product"] == "Alesis SR-18"
    assert d.last_header == "sr18"
    xr = M.SimSR18(product="xr20", record=True)
    d = S.SR18(xr)
    r = d.identify()
    assert (r["byte"], r["key"], r["header"], r["warning"]) == (1, "xr20", "xr20", None)
    assert xr.transcript[-1][1][:4] == b"\xf0\x47\x6e\x08"
    xr.power_cycle()                        # the app writes the byte again at start-up
    assert xr.ram[S.PRODUCT_BYTE] == 1
    with pytest.raises(ValueError):
        M.SimSR18(product="SR-18")


def test_an_xr20_takes_a_sector_write_and_a_restore(tmp_path, monkeypatch):
    """Writes are allowed on an XR20 (untested on a unit): the same writer, the XR20's reply header."""
    rom = _build_rom()
    sim = M.SimSR18(nor=rom, product="xr20")
    d = S.SR18(sim)
    W.load_writer(d)
    s = 0xA0000
    sect = bytearray(rom[s:s + W.SECTOR])
    sect[0x100:0x200] = bytes(range(256))
    W.rmw_sector(d, s, bytes(sect), rom[s:s + W.SECTOR], **QUIET)
    assert bytes(sim.nor[s:s + W.SECTOR]) == bytes(sect) and d.last_header == "xr20"
    blocks = f.allocate({(f.SETUP, 0): f.setup_file(None)})
    monkeypatch.setattr(W, "time", sim.clock)
    W.restore(d, b"".join(f.restore_messages(blocks)), **QUIET)
    assert bytes(sim.sf[:len(b"".join(blocks))]) == b"".join(blocks)
    assert not sim.violations


def test_panel_keys_on_the_sim(monkeypatch):
    """Panel keys go through the idle bytes (no writer is loaded for them), as the unit takes a finger."""
    d, sim = unit()
    monkeypatch.setattr(W, "time", sim.clock)
    p = W.Panel(d)
    assert p.screen() == "Rock 1" and not p.running()
    p.press("PLAY")
    assert p.running() and p.screen() == M.PLAYING_TEXT
    p.press("PLAY")                                           # PLAY (PAUSE) again: paused
    assert not p.running() and p.screen() == "Rock 1"
    p.press(19)
    assert p.running()
    p.press("STOP")
    assert not p.running() and p.screen() == "Rock 1"
    p.press("STOP")                                           # STOP stays stopped
    assert not p.running()
    p.press(W.KEYS["PAD3"])                                   # recorded, changes nothing here
    sim.settle()
    assert (37, "down") in sim.key_events and (37, "up") in sim.key_events
    assert p.screen() == "Rock 1" and not sim.violations
    assert not p.loaded and not sim.fn_calls                  # no writer, no call
    assert bytes(sim.ram[K.IDLE:K.IDLE + 8]) == bytes([0xFF] * 6 + [M.FOOTSWITCH_AT_BOOT, 0])


def test_panel_key_down_and_up_alone(monkeypatch):
    """key_down holds a key (a real held bit) until key_up; MUTE held, then DRUM pressed, toggles the drum mute. The
    refusals hold for both, before anything is sent."""
    d, sim = unit()
    monkeypatch.setattr(W, "time", sim.clock)
    p = W.Panel(d)
    p.key_down("MUTE")
    assert sim.ram[K.BITMAP + 5] == 0x80 and sim.ram[K.IDLE + 5] == 0x7F
    p.press("DRUM")
    p.key_up(48)
    sim.settle()
    assert sim.ram[K.MUTES] == 1 and sim.ram[K.IDLE + 5] == 0xFF and sim.ram[K.BITMAP + 5] == 0
    p.chord("MUTE", "DRUM")
    sim.settle()
    assert sim.ram[K.MUTES] == 0
    poked = len(sim.poked)
    for fn in (p.key_down, p.key_up, p.press):
        for bad in (9, "RECSET", "recset", 0, 49, 9 + 0x100, -247, 9.0, True, "9", "nokey", "__class__"):
            with pytest.raises(W.WriteError):
                fn(bad)
    with pytest.raises(W.WriteError, match="auto-repeat"):
        p.key_down("INC")
    assert len(sim.poked) == poked and not sim.violations and not sim.fn_calls
    assert W.Panel.code_of("pad1") == 35 and W.Panel.code_of(20) == 20


def test_a_poke_into_the_app_data_block_is_a_host_error():
    """The app's data block holds live switch tables: strict, a poke there raises; otherwise it is recorded, stored
    and answered (the unit only freezes later, when a page whose table was overwritten opens)."""
    d, _ = unit(_build_rom())
    with pytest.raises(M.SimRuleBroken, match="data block"):
        d.poke(0x00425D3C, bytes(4))                         # the menu editor's switch table (the old v1 place)
    sim = M.SimSR18(strict=False)
    d = S.SR18(sim, reply_timeout=0.2)
    d.poke(0x00426000, bytes(16))                            # the old params block
    assert any("data block" in v for v in sim.violations) and not sim.wedged
    assert bytes(sim.ram[0x00426000:0x00426010]) == bytes(16)
    W.load_writer(d)                                         # ours, where they are now, are fine
    assert W.op(d, W.OP_NOP) == 0 and len(sim.violations) == 1
    d.poke(0x00625D3C, bytes(4))                             # the same table through the SDRAM mirror
    assert len(sim.violations) == 2 and "data block" in sim.violations[-1]
    d.poke(W.APP_DATA[1], bytes(4))                          # just past the block (0x42E6E2): not flagged
    d.poke(W.APP_DATA[0] - 4, bytes(4))                      # just before it: not flagged
    assert len(sim.violations) == 2
