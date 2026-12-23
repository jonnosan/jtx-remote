"""sr18_writer against a fake unit that runs the RAM stub's ops in Python (NOR, RAM, serial flash, bank latch),
and checks the rules found on the unit: the stub is loaded before it is called, never more than RUN pokes
without a call, and nothing written below the sound ROM."""
import struct

import pytest

from jtxremote.devices import sr18_keys as K
from jtxremote.devices import sr18_writer as W
from jtxremote.formats import sr18file as f

SECTOR = W.SECTOR
NOR_SIZE = W.SOUNDROM_LO + 3 * SECTOR


class Fake:
    def __init__(self, nor=None):
        self.reply_timeout = 1.0
        self.ram = bytearray(0x500000)
        self.nor = bytearray(nor) if nor is not None else bytearray(b"\xff" * NOR_SIZE)
        self.sf = bytearray(b"\x11" * 0x100000)
        self.bank = 0
        self.run = 0
        self.fn_calls = []
        self.poked = []
        self.ram[W.FILESYS_PTR:W.FILESYS_PTR + 4] = struct.pack("<I", 0x430000)
        self.ram[0x430004:0x430008] = struct.pack("<I", 0x100000 // 64)
        self.ram[W.CUR_PLAYER:W.CUR_PLAYER + 4] = struct.pack("<I", 1)
        self.ram[W.SONG_MGR:W.SONG_MGR + 4] = struct.pack("<I", 2)
        self.ram[W.SCREEN:W.SCREEN + 6] = b"Rock 1"
        self.ram[K.IDLE:K.IDLE + 8] = bytes([0xFF] * 6 + [0, 0])

    def version(self):
        return (7, 1)

    def select_bank(self, b):
        self.poke(0x20100000 - 0x100000 + 0x0FFFF0, b"")    # counts as a poke, like the latch write
        self.bank = b

    def _mem(self, addr, n):
        if addr >= W.WINDOW:
            o = self.bank * W.BANK + addr - W.WINDOW
            return self.nor, o
        return self.ram, addr

    def peek(self, addr, n):
        m, o = self._mem(addr, n)
        return bytes(m[o:o + n])

    def poke(self, addr, data):
        if data:
            self.poked.append((addr, len(data)))
        if K.IDLE <= addr < K.IDLE + K.ROWS:            # a key through the idle bytes: its held bit, SONG's mode
            row = addr - K.IDLE
            self.ram[addr] = data[0]
            self.ram[K.BITMAP + row] = ~data[0] & 0xFF
            if row == 0 and not data[0] & 0x02:
                self.ram[W.CUR_PLAYER:W.CUR_PLAYER + 4] = self.ram[W.SONG_MGR:W.SONG_MGR + 4]
            return
        self.run += 1
        assert self.run <= W.RUN, "more than RUN pokes without a call"
        if data:
            self.ram[addr:addr + len(data)] = data

    def call(self, target):
        self.run = 0
        assert target == W.FW_CODE and self.ram[W.FW_CODE:W.FW_CODE + len(W.FLASHWRITE)] == W.FLASHWRITE
        code, off, src, n = struct.unpack("<IIII", self.ram[W.FW_PARAMS:W.FW_PARAMS + 16])
        base = self.bank * W.BANK + off
        if code in (W.OP_ERASE, W.OP_PROGRAM_BUF, W.OP_COPY):
            assert base >= W.SOUNDROM_LO
        if code == W.OP_ERASE:
            self.nor[base:base + SECTOR] = b"\xff" * SECTOR
        elif code == W.OP_PROGRAM_BUF:
            self.nor[base:base + n] = bytes(a & b for a, b in zip(self.nor[base:base + n], self.ram[src:src + n]))
        elif code == W.OP_COPY:
            self.ram[src:src + n] = self.nor[base:base + n]
        elif code == W.OP_HASH:
            return W.hash16(self.peek(src, n))
        elif code == W.OP_SF_WRITE:
            if n & W.FILL:
                n &= ~W.FILL
                self.sf[off:off + n] = bytes(self.ram[src:src + W.SF_PAGE]) * (n // W.SF_PAGE)
            else:
                self.sf[off:off + n] = self.ram[src:src + n]
        elif code == W.OP_SF_READ:
            self.ram[src:src + n] = self.sf[off:off + n]
        elif code == W.OP_CALL:
            self.fn_calls.append((off, src, n))
            if off == W.START:
                self.ram[W.RUNNING] = 1
            elif off == W.STOP:
                self.ram[W.RUNNING] = 0
            elif off == W.BROADCAST and src == W.KEY_DOWN and n == W.KEYS["SONG"]:
                self.ram[W.CUR_PLAYER:W.CUR_PLAYER + 4] = self.ram[W.SONG_MGR:W.SONG_MGR + 4]
        return 0


def _dump():
    d = bytearray(b"\xff" * NOR_SIZE)
    for i in range(W.SOUNDROM_LO, NOR_SIZE, 97):
        d[i] = i & 0xFF
    return bytes(d)


class Reader:
    def __init__(self, data):
        self.data = data

    def read(self, off, n):
        return self.data[off:off + n]


def test_rmw_sector_writes_only_and_exactly_the_target():
    dump = _dump()
    u = Fake(dump)
    W.load_writer(u)
    s = W.SOUNDROM_LO + SECTOR
    sect = bytearray(dump[s:s + SECTOR])
    sect[1000:1100] = bytes(range(100))
    W.rmw_sector(u, s, bytes(sect), dump[s:s + SECTOR], log=lambda *_: None)
    assert bytes(u.nor[s:s + SECTOR]) == bytes(sect)
    assert u.nor[:s] == dump[:s] and u.nor[s + SECTOR:] == dump[s + SECTOR:]


def test_rmw_refuses_a_wrong_base_and_erases_nothing():
    dump = _dump()
    u = Fake(dump)
    W.load_writer(u)
    s = W.SOUNDROM_LO
    with pytest.raises(W.WriteError, match="Nothing erased"):
        W.rmw_sector(u, s, bytes(SECTOR), bytes(SECTOR), log=lambda *_: None)
    assert bytes(u.nor) == dump


def test_rmw_refuses_below_the_sound_rom():
    with pytest.raises(W.WriteError, match="refused"):
        W.rmw_sector(Fake(), 0x60000, bytes(SECTOR), bytes(SECTOR))


def test_install_writes_the_plan_and_puts_an_earlier_song_back(monkeypatch):
    dump = _dump()
    live = bytearray(dump)
    old = W.SOUNDROM_LO + 2 * SECTOR
    live[old + 5] ^= 0xFF                               # an earlier song's sector
    new = W.SOUNDROM_LO + SECTOR
    target = bytearray(dump[new:new + SECTOR])
    target[7] ^= 0xFF
    toc = bytearray(dump[W.TOC_SECTOR:W.TOC_SECTOR + SECTOR])
    toc[9] ^= 0xFF
    plan = [(new, bytes(target)), (W.TOC_SECTOR, bytes(toc))]
    monkeypatch.setattr(W, "plan_install", lambda *a: (Reader(dump), plan, [(0, b"", "sample x")]))
    monkeypatch.setattr(W, "NOR_END", NOR_SIZE)
    u = Fake(live)
    with pytest.raises(W.ForeignDump) as e:                # the earlier song's sector is not explained ...
        W.install(u, "dump", "up", "km", log=lambda *_: None)
    assert e.value.sectors == [old] and bytes(u.nor) == bytes(live)
    W.install(u, "dump", "up", "km", log=lambda *_: None, put_back=1)    # ... until it is allowed
    want = bytearray(dump)
    want[new:new + SECTOR] = target
    want[W.TOC_SECTOR:W.TOC_SECTOR + SECTOR] = toc
    assert bytes(u.nor) == bytes(want)


def test_factory_rom_puts_everything_back(monkeypatch):
    dump = _dump()
    live = bytearray(dump)
    live[W.SOUNDROM_LO + 3] ^= 1
    live[W.SOUNDROM_LO + 2 * SECTOR + 3] ^= 1
    monkeypatch.setattr(W, "DumpReader", lambda _: Reader(dump))
    monkeypatch.setattr(W, "NOR_END", NOR_SIZE)
    u = Fake(live)
    assert len(W.factory_rom(u, "dump", go=False, log=lambda *_: None)) == 2
    assert bytes(u.nor) == bytes(live)
    with pytest.raises(W.ForeignDump):
        W.factory_rom(u, "dump", go=True, log=lambda *_: None)
    assert bytes(u.nor) == bytes(live)
    W.factory_rom(u, "dump", go=True, log=lambda *_: None, put_back=2)
    assert bytes(u.nor) == dump


def test_a_foreign_dump_is_refused_and_a_stopped_run_is_not(monkeypatch):
    """A dump of another sound ROM differs in most sectors: refused, every one listed, nothing written. A sector
    a stopped run left part-written (pieces of the target, the rest erased) is explained and finished."""
    dump = _dump()
    foreign = bytearray(dump)
    for s in range(W.SOUNDROM_LO, NOR_SIZE, SECTOR):
        foreign[s + 1] ^= 0x40
    monkeypatch.setattr(W, "DumpReader", lambda _: Reader(bytes(foreign)))
    monkeypatch.setattr(W, "NOR_END", NOR_SIZE)
    u = Fake(dump)
    with pytest.raises(W.ForeignDump) as e:
        W.factory_rom(u, "dump", go=True, log=lambda *_: None)
    assert e.value.sectors == list(range(W.SOUNDROM_LO, NOR_SIZE, SECTOR)) and bytes(u.nor) == dump

    new = W.SOUNDROM_LO + SECTOR
    target = bytearray(dump[new:new + SECTOR])
    target[W.STAGE + 3] ^= 0xFF
    live = bytearray(dump)
    live[new:new + SECTOR] = b"\xff" * SECTOR
    live[new:new + W.STAGE] = target[:W.STAGE]                    # stopped after its first piece
    monkeypatch.setattr(W, "plan_install", lambda *a: (Reader(dump), [(new, bytes(target))], [(0, b"", "sample")]))
    u = Fake(live)
    W.install(u, "dump", "up", "km", log=lambda *_: None)
    assert bytes(u.nor[new:new + SECTOR]) == bytes(target)


def test_a_journalled_part_written_sector_is_allowed_and_a_stopped_earlier_build_is_explained(monkeypatch):
    """A piece a power cut or a failed verify left as neither the target's nor erased is foreign to the piece check:
    `allow` (the journal's part-written sectors) lets the run carry on there, and only there. A stopped run of an
    earlier build named with `was` is explained by that build's pieces, in install and factory_rom alike."""
    dump = _dump()
    new = W.SOUNDROM_LO + SECTOR
    target = bytearray(dump[new:new + SECTOR])
    target[3] ^= 0xFF
    target[W.STAGE + 3] ^= 0xFF
    live = bytearray(dump)
    live[new:new + SECTOR] = b"\xff" * SECTOR
    live[new:new + W.STAGE] = target[:W.STAGE]
    live[new + W.STAGE + 10] = 0x00                             # a piece half-programmed
    monkeypatch.setattr(W, "plan_install", lambda *a: (Reader(dump), [(new, bytes(target))], [(0, b"", "sample")]))
    monkeypatch.setattr(W, "NOR_END", NOR_SIZE)
    u = Fake(live)
    with pytest.raises(W.ForeignDump) as e:
        W.install(u, "dump", "up", "km", log=lambda *_: None)
    assert e.value.sectors == [new] and bytes(u.nor) == bytes(live)
    with pytest.raises(W.ForeignDump):
        W.install(u, "dump", "up", "km", log=lambda *_: None, allow=[new + SECTOR])
    W.install(u, "dump", "up", "km", log=lambda *_: None, allow=[new])
    assert bytes(u.nor[new:new + SECTOR]) == bytes(target)

    # an earlier build (plan_install of it gives `target` at `new`), stopped after its first piece
    live = bytearray(dump)
    live[new:new + SECTOR] = b"\xff" * SECTOR
    live[new:new + W.STAGE] = target[:W.STAGE]
    monkeypatch.setattr(W, "DumpReader", lambda _: Reader(dump))
    u = Fake(live)
    with pytest.raises(W.ForeignDump):                          # without `was`: its first piece is unexplained
        W.factory_rom(u, "dump", go=True, log=lambda *_: None)
    W.factory_rom(u, "dump", go=True, log=lambda *_: None, was=[("earlier", "km")])
    assert bytes(u.nor) == dump


def test_restore_checks_the_image_against_the_units_own_filesystem_size():
    blocks = f.allocate({(f.SETUP, 0): f.setup_file(None)})
    syx = b"".join(f.restore_messages(blocks))
    assert W.restore_image(syx)[0] == len(blocks)
    assert W.restore_image(syx, 2048)[0] == len(blocks)
    with pytest.raises(W.WriteError, match="bytes after its last message"):
        W.restore_image(syx + b"\x00\x01")
    with pytest.raises(W.WriteError, match="not an SR-18 restore file"):
        W.restore_image(b"")


def _restore_syx():
    blocks = f.allocate({(f.SETUP, 0): f.setup_file(None)})
    return b"".join(f.restore_messages(blocks)), b"".join(blocks)


def test_restore_writes_the_image_and_ff_after():
    syx, img = _restore_syx()
    u = Fake()
    W.restore(u, syx, log=lambda *_: None)
    assert bytes(u.sf[:len(img)]) == img
    assert set(u.sf[len(img):]) == {0xFF}


def test_restore_refuses_a_non_restore():
    with pytest.raises(W.WriteError):
        W.restore_image(bytes([0xF0, 0, 0, 0x0E, 0x2D, 0x03, 0, 0xF7]))


def test_panel_song_mode_play_stop_and_refused_key():
    u = Fake()
    p = W.Panel(u)
    assert p.screen() == "Rock 1" and not p.running()
    p.song_mode()
    p.top()
    assert p.running()
    assert (W.LOCATE, 0, 0) in u.fn_calls
    p.stop()
    assert not p.running()
    with pytest.raises(W.WriteError, match="frozen"):
        p.press(9)


def test_factory_rom_uses_a_known_build_instead_of_reading_back(monkeypatch):
    dump = _dump()
    s = W.SOUNDROM_LO + SECTOR
    img = bytearray(dump[s:s + SECTOR])
    img[11] ^= 0xFF
    live = bytearray(dump)
    live[s:s + SECTOR] = img
    monkeypatch.setattr(W, "DumpReader", lambda _: Reader(dump))
    monkeypatch.setattr(W, "NOR_END", NOR_SIZE)
    monkeypatch.setattr(W, "plan_install", lambda *a: (Reader(dump), [(s, bytes(img))], []))
    monkeypatch.setattr(W, "peek_sector", lambda *a: pytest.fail("read back a known sector"))
    u = Fake(live)
    W.factory_rom(u, "dump", go=True, log=lambda *_: None, was=[("up", "km")])
    assert bytes(u.nor) == dump


def test_dump_rom_resumes_compares_and_writes_sums(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "BANK", 0x8000)
    monkeypatch.setattr(W, "NUM_BANKS", 2)
    nor = bytes((i * 7) & 0xFF for i in range(0x10000))
    u = Fake(nor)
    u.nor = bytearray(nor)
    monkeypatch.setattr(u, "_mem", lambda addr, n: (u.nor, u.bank * 0x8000 + addr - W.WINDOW))
    ref = tmp_path / "ref"
    ref.mkdir()
    (ref / "bank_00.bin").write_bytes(nor[:0x8000])
    out = tmp_path / "dump"
    out.mkdir()
    (out / "bank_00.part").write_bytes(nor[:0x4000])         # a stopped run
    said = []
    W.dump_rom(u, out, range(2), compare=ref, log=said.append)
    assert (out / "bank_00.bin").read_bytes() == nor[:0x8000]
    assert (out / "bank_01.bin").read_bytes() == nor[0x8000:]
    assert (out / "SHA256SUMS").exists()
    assert any("same as the dump" in x for x in said) and not any("DIFFERS" in x for x in said)


def test_writes_stage_only_in_the_free_gap(monkeypatch):
    """The SDRAM above 2 MB mirrors the app (0x200000 = its code, 0x300000 = the event pool): every data poke must
    land in the gap between the event pool's end (0x1F35B8) and 2 MB (the stub and its params are there too)."""
    dump = _dump()
    u = Fake(dump)
    W.load_writer(u)
    s = W.SOUNDROM_LO + SECTOR
    sect = bytes(b ^ 0x5A for b in dump[s:s + SECTOR])          # every byte changes
    W.rmw_sector(u, s, sect, dump[s:s + SECTOR], log=lambda *_: None)
    assert bytes(u.nor[s:s + SECTOR]) == sect
    syx, _ = _restore_syx()
    W.restore(u, syx, log=lambda *_: None)
    for a, n in u.poked:
        assert W.GAP[0] <= a and a + n <= W.GAP[1], hex(a)


def test_the_v2_stub_blob_and_where_it_lives():
    """v2 is poked above the staging buffer, below the 0xFF page, and carries its signature as its last word."""
    assert len(W.FLASHWRITE_V2) == 1016 and W.FLASHWRITE_V2[-4:] == struct.pack("<I", W.V2_SIG)
    assert W.BUF + W.STAGE <= W.FW_CODE_V2 and W.FW_CODE_V2 + len(W.FLASHWRITE_V2) <= W.FF_PAGE_AT
    with pytest.raises(W.WriteError, match="over the v2 stub"):
        W.poke_image(Fake(), W.FW_CODE_V2 - 16, bytes(32), stub=W.V2)


def test_nothing_of_ours_in_the_app_data_block():
    """The stubs, their params, the staging buffer and the 0xFF page are all in the free gap, none overlapping
    another, and none in the app's data block (its switch tables froze the unit when v1 and the params sat there)."""
    regions = {"v1": (W.FW_CODE, len(W.FLASHWRITE)), "params": (W.FW_PARAMS, 16),
               "v2": (W.FW_CODE_V2, len(W.FLASHWRITE_V2)), "buf": (W.BUF, W.STAGE), "ff": (W.FF_PAGE_AT, W.SF_PAGE)}
    spans = {k: (a, a + n) for k, (a, n) in regions.items()}
    for k, (lo, hi) in spans.items():
        assert W.GAP[0] <= lo and hi <= W.GAP[1], k
        assert hi <= W.APP_DATA[0] or lo >= W.APP_DATA[1], k
        for k2, (lo2, hi2) in spans.items():
            assert k == k2 or hi <= lo2 or hi2 <= lo, (k, k2)


def test_both_stubs_load_the_params_address_the_host_pokes():
    """Each stub's P5 (its params pointer) is built in as `P5.L = lo; P5.H = hi` right after its prologue: it must
    be FW_PARAMS, or every op would read its arguments from somewhere else."""
    want = bytes.fromhex("0de1") + struct.pack("<H", W.FW_PARAMS & 0xFFFF) + bytes.fromhex("4de1") + \
        struct.pack("<H", W.FW_PARAMS >> 16)
    for code in (W.FLASHWRITE, W.FLASHWRITE_V2):
        assert code[6:14] == want
        assert code.count(bytes.fromhex("0de1")) == 1          # the only P5.L = imm16 in the stub


def test_poke_image_keeps_off_the_v1_stub_and_the_params():
    W.load_writer(Fake(_dump()))
    for addr in (W.FW_CODE + 0x100, W.FW_PARAMS - 8):
        with pytest.raises(W.WriteError, match="over the v1 stub or the params"):
            W.poke_image(Fake(), addr, bytes(32))


def test_cli_write_options():
    from jtxremote.devices import sr18_cli as C
    assert C._write_opts({}) == (W.V1, 0)
    assert C._write_opts({"--stub": "V2", "--put-back": "3"}) == (W.V2, 3)
    with pytest.raises(SystemExit):
        C._write_opts({"--stub": "v3"})


def test_the_key_table():
    assert len(W.KEYS) == 48 and sorted(W.KEYS.values()) == list(range(1, 49))   # one name per code, 1..48
    assert {k: W.KEYS[k] for k in ("SONG", "DRUMSET", "EFFECTS", "ERASE", "STOP", "PLAY", "SAVE", "SYSSET", "REC")} == \
        {"SONG": 2, "DRUMSET": 10, "EFFECTS": 17, "ERASE": 18, "PLAY": 19, "STOP": 20, "SAVE": 24, "SYSSET": 25,
         "REC": 41}
    assert W.KEYS["PAD1"] == 35 and W.KEYS["PAD7"] == 27 and W.KEYS["NUM0"] == 15 and W.KEYS["MUTE"] == 48
    assert W.KEY_NAMES[19] == "PLAY" and W.TESTED_KEYS <= set(W.KEYS.values()) and 20 not in W.TESTED_KEYS
    assert W.REFUSED_KEYS == {9} and W.KEYS["RECSET"] == 9
    p = W.Panel(Fake())
    with pytest.raises(W.WriteError, match="frozen"):
        p.press("recset")
    for bad in (0, 49, 50, 9 + 0x100, -247, 2**32 + 9, 9.0, True, "9", "nokey", "__class__"):
        with pytest.raises(W.WriteError):
            p.press(bad)
    assert not [c for c in p.d.fn_calls if c[0] == W.BROADCAST] and not p.d.poked     # nothing was sent
