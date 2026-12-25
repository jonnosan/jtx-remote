"""Writing an SR-18 on the V2.07 monitor, with nobody at the unit: the sound-ROM sample bank (`install`), the user
data (`restore`), back to the factory sound ROM (`factory_rom`), the check that it is factory with no dump at hand
(`check_factory`, against a known set's sector hashes: `sr18_factory`), and the remote panel (screen, keys,
transport).

All of it runs a small RAM stub of ours (`FLASHWRITE`, 656 bytes, poked to 0x1FD000 and run by the monitor's
`call`; parameters at 0x1FD400). Its ops: 0 erase a 128 KB NOR sector, 3 program a RAM buffer into it, 4 copy a
NOR sector to RAM, 5 hash a range (h = 5381; per LE 16-bit word h = h*33 + w), 6 write the serial flash through
the firmware's own page writer, 7 read it, 8 call a firmware function with two arguments.

- **Sound ROM** (`install`): every changed 128 KB sector is a read-modify-write on the unit: copy it to RAM, check
  the copy's hash is what we expect there, poke only the 48-byte chunks that differ, check the RAM image's hash,
  erase, program, check the NOR's hash. A mismatch before the erase leaves the NOR as it was. The sector holding
  the sound directory goes last. About 1-2 minutes a sector over DIN. Before writing anything, every sound-ROM
  sector that differs from the dump must be explained (this plan, an earlier build named with `was`, or a run of
  either that stopped part-way); otherwise the dump is taken to be another unit's or another ROM's (`ForeignDump`).

**Two stubs.** `FLASHWRITE` (v1, the default; it has written every sector so far) takes NOR offsets relative to
the bank the host latched just before the call. Playing a sample re-latches the bank (the firmware's MDMA0
interrupt writes the latch for each job), so a note between the host's latch poke and the call, or an interrupt
between two pages of op 3, moves an erase or a program to another bank, and bank 0's low sectors hold the boot
loader: with v1 keep the sequencer stopped and every other MIDI source unplugged. `FLASHWRITE_V2` (`stub=V2`) takes
**absolute** NOR offsets: per op (and per 32-byte page) it masks interrupts, waits for MDMA0 to stop, writes the
latch itself, runs the command sequence and puts the latch back to what the app's own mapper believes; it refuses,
touching nothing, any erase, program or copy below the sound ROM (0x80000), past 32 MB or across a 1 MB bank, and
answers a version op so the host can tell it from v1. **V2 is UNTESTED ON A UNIT** (proved only in an instruction
simulator, not yet published), so it runs only when asked for (`stub=V2`, `--stub v2` on the CLI) until it has.
Its op numbers, return codes and refusals are modelled in `sr18_sim`.
- **User data** (`restore`): the restore image written straight into the serial flash (what the SysEx restore
  does, without RESTORE mode at the panel), 0xFF over the rest, read back and hashed. Power-cycle to mount it.
- **Panel**: screen text at 0x42EB30; keys pressed through the app's idle key bytes (`sr18_keys`: a real held
  bit, no writer, no call); transport by direct call of the panel's own routines, so the song runs on the unit's
  tempo with no MIDI clock. `KEYS` names every key of the panel (the data wheel is an encoder, not a key).

RAM: the SDRAM is 2 MB per 4 MB bank, and the upper half of each bank mirrors the lower (read from the code: the
boot loader tests only the lower 2 MB of each, and every buffer and heap stops there; not yet seen on the unit).
So 0x200000 is the app's own code (a store at 0x200210 overwrote a handler the main loop runs and stopped the
monitor, as measured), and 0x300000 is the sequencer's event pool. The staging buffer is therefore the 48 KB gap
between the end of the event pool (0x1F35B8) and 2 MB, which nothing in the firmware uses, and sectors are written
32 KB at a time; the stubs and their params are in the same gap (`GAP`), never in the app's data block (`APP_DATA`;
see FF_PAGE_AT). Never more than 6 pokes without a call between; keep the sequencer stopped and send no notes while
the NOR is written (playing a sample re-latches the bank). Key code 9 (RECORD SETUP) has frozen the unit: refused
(very likely through the stub's old place in APP_DATA; until that is seen on a unit, still refused).
Write-up: https://github.com/jonnosan/jtx-undocumented-midi-details/blob/main/sr18/
"""
from __future__ import annotations

import csv
import pathlib
import struct
import time

from . import sr18_keys as K
from .sr18 import MON_MAX_POKE
from .sr18_soundrom import SECTOR, DumpReader, SoundRom

FLASHWRITE = bytes.fromhex(
    "00e80000e3050de100d44de11f002ca06da000e1000040e1002028501832040c1c18086004083a18106004081418186004085c1820600408"
    "8c1828600408921830600408a31838600408c01840600408c818cf209100cd20370000e3e40020e1aa0000e3cc0020e1550000e3d20020e1"
    "800000e3c40020e1aa0000e3c00020e1550000e3c6008061189700e3e40000e3ea0000e3d4004700ac20370000e3c30020e1aa0000e3ab00"
    "20e1550000e3b1002861189700e3cf00eea00630f867189700e3c900a9ac53321630020c051808941096fa67fb2f4861189700e3bc0000e3"
    "c20000e3ac00470084206ca0a9aceea00561060c7e1800e1000040e1002020501832370000e38f0020e1aa0000e3770020e1550000e37d00"
    "2861189700e39b007860189700e3970053328260020c051808941096fa67fb2f4861189700e38b0000e3910000e37b0047002c51ae53d22f"
    "a9aceea00e4e060c4c1818940896fe67fb2fa9aceea00e4e00e1051540e10000060c0818099482c6288410500850fe67f82fa30501e80000"
    "10006ca0aea0eda082c60d8f0d4f4d4e050c2b1806300c3002e1000142e1000009e1ee0049e10100a66f6100666c00e1000140e100000451"
    "070c02108651fd67e82fa8a069a0eaa009e1ccfe49e10000a66f6100666c092069aca8a0e9a00260a66f6100666cca2f0060a30501e80000"
    "1000670108e1aa0a48e10020009700e3260027011000670108e1540548e10020009700e31c002701100008e1080748e1c0ff0860009708e1"
    "140048e1c0ff0091100008e1040748e1c0ff0860009708e1140048e1c0ff0091100003e1000443e10000fb67030cfe13100001e1ffff41e1"
    "1000189508e1140048e1c0ff03911a9523e1400018549a5410080518f967010c0218f02f10000000"
)
FW_CODE, FW_PARAMS = 0x001FD000, 0x001FD400     # FW_PARAMS is built into both stubs (their `.equ FW_PARAMS`)
# FLASHWRITE v2 (1016 bytes; the same params block and op numbers): absolute NOR offsets, the bank latch written by
# the stub with interrupts masked, refusals below 0x80000 / past 32 MB / across a bank. UNTESTED ON A UNIT. It is
# poked at 0x1FC000, just above the 32 KB staging buffer (v1 can stay loaded beside it). Its last word is V2_SIG.
FLASHWRITE_V2 = bytes.fromhex(
    "00e80000e3050de100d44de11f002ca06da0eea0040c3018186004086d1820600408b01828600408f3183060040803193860040820194060"
    "0408281948600408c11820e17e0004080818086004080a181060040807182d2100e1020040e15746e62000e1050040e1d0bae12000e10200"
    "40e1d0badc2000e1ffff40e101000554000cf51306e1000046e1020000e1000040e1080000e31301000cc910370000e34c01000cfb100530"
    "00e3270100e36b0120e1aa0000e3530120e1550000e3590120e1800000e34b0120e1aa0000e3470120e1550000e34d018061189700e36b01"
    "00e37101303000e35a0100e31a014700060cda10de203556f9600854000cb71300e1000040e1080000e3d900000c8f10a9ac0460060c3318"
    "370000e30e01000cbd10053000e3e90000e32d0120e1aa0000e3150120e1550000e31b012861189700e339017860189700e3350153328260"
    "020c051808941096fa67fb2f4861189700e3290100e32f01045700e3180100e3d8004700006145518653cd2f040c9410982008600654000c"
    "721300e1000040e1080000e39400000c4a10a9ac0e4e370000e3cb00000c7a10053000e3a600060c051818940896fe67fb2f00e3b2004700"
    "782008600654000c5213006000e37700000c2d10370000e3b000000c5f10053000e38b004b320e4e00e1051540e10000060c0818099482c6"
    "288410500850fe67f82f283000e38d00470005301020a9ac0e4e00e1051540e10000060c0818099482c6288410500850fe67f82fa30501e8"
    "000010006ca0aea0eda082c60d8f0d4f4d4e050c361806300c3002e1000142e1000009e1ee0049e10100a66f6100666c00e1000140e10000"
    "0451070c02108651fd67e82fa8a069a0eaa009e1ccfe49e10000a66f6100666c142069aca8a0e9a00260a66f6100666cca2f470000e10400"
    "40e1d0bac42f00e1030040e1d0babf2f0060a30501e800001000850918187550a909151802e1000042e100028a090f1801e1ffff41e10f00"
    "4d54715002e1000042e110008a0903180060100000e1010040e1d0ba100001e1ffff41e10f00485402e1000042e1002051501932a04e404f"
    "08e1000048e1102000972400100008e1a87748e180ff009108e1000048e1102000972400100001e1ffff41e1000008e1280e48e1c0ff4260"
    "00951054000c0518f967010cfa1308601000670108e1aa0a48e10020009700e3260027011000670108e1540548e10020009700e31c002701"
    "100008e1080748e1c0ff0860009708e1140048e1c0ff0091100008e1040748e1c0ff0860009708e1140048e1c0ff0091100003e1000443e1"
    "0000fb67030cfe13100001e1ffff41e11000189508e1140048e1c0ff03911a9523e1400018549a5410080618f967010cf113086010000060"
    "1000000002005746"
)
FW_CODE_V2 = 0x001FC000
V2_SIG = 0x46570002                    # op 0x7E's answer on v2 ("FW" 2); v1 answers its unknown-op 0
E_RANGE, E_ALIGN, E_TIMEOUT, E_BUSY, E_OP = 0xBAD00001, 0xBAD00002, 0xBAD00003, 0xBAD00004, 0xBAD00005
V2_ERRORS = {E_RANGE: "refused: below the sound ROM, past 32 MB or across a bank (nothing touched)",
             E_ALIGN: "refused: misaligned offset or length (nothing touched)",
             E_TIMEOUT: "the flash chip was still busy at the poll limit",
             E_BUSY: "the sample DMA never stopped (nothing touched by this page or sector)",
             E_OP: "not a v2 op (v1's page program and reboot are gone)"}
BUF = 0x001F4000                       # 32 KB staging buffer in the free gap above the event pool (see above)
STAGE = 0x8000                         # bytes staged at a time (a quarter of a sector)
FF_PAGE_AT = 0x001FFF00                # a 256-byte page of 0xFF for filling the user memory; also in the gap
# Everything above is poked into the free gap GAP. Until 23 Dec 2026 v1 and the params sat at 0x425D00 / 0x426000,
# in the app's loaded data block APP_DATA: that block is assert text but also the page code's `switch` jump tables
# (the menu editor's at 0x425D3C, the confirm editor's at 0x425D18, the number editor's at 0x425FF0), so opening a
# menu page (RECORD SETUP, most of SYSTEM SETUP) while v1 was loaded jumped into the stub's bytes and froze the unit
# (read from the code; the hang matched, the fix is untested on a unit). Nothing of ours goes into APP_DATA.
GAP = (0x001F35B8, 0x00200000)         # end of the sequencer's event pool .. 2 MB: nothing in the firmware uses it
APP_DATA = (0x00425270, 0x0042E6E2)    # the app's loaded data block (the V2.07 monitor's own code is in it too)
APP_DATA_MIRROR = (0x00625270, 0x0062E6E2)   # the same bytes seen 2 MB up (the SDRAM mirrors its lower 2 MB)
BANK, WINDOW = 0x100000, 0x20000000
OP_ERASE, OP_PROGRAM_BUF, OP_COPY, OP_HASH, OP_SF_WRITE, OP_SF_READ, OP_CALL, OP_NOP = 0, 3, 4, 5, 6, 7, 8, 0x7F
OP_NOR_HASH, OP_VERSION = 9, 0x7E      # v2 only: hash NOR at an absolute offset; the stub's version
RUN = 6                                # pokes between calls, at most
SOUNDROM_LO, TOC_SECTOR, NOR_END = 0x80000, 0x80000, 0x2000000
DESC = 0x124                           # a sound's keymap (MSAMPTBL descriptor) bytes


class WriteError(RuntimeError):
    pass


class ForeignDump(WriteError):
    """More sound-ROM sectors differ from the dump than this plan, the earlier builds named and stopped runs of them
    explain: the dump may be another unit's or another sound ROM's. `sectors`: the unexplained ones."""

    def __init__(self, msg, sectors):
        super().__init__(msg)
        self.sectors = sectors


class Stub:
    """Which RAM stub a write uses: v1 (bank-relative offsets, the host latches the bank) or v2 (absolute offsets,
    the stub latches the bank itself). `at` is where it is poked and called."""

    def __init__(self, version: int, code: bytes, at: int):
        self.version, self.code, self.at = version, code, at

    def __repr__(self):
        return f"FLASHWRITE v{self.version} at {self.at:#x}"


V1 = Stub(1, FLASHWRITE, FW_CODE)
V2 = Stub(2, FLASHWRITE_V2, FW_CODE_V2)     # UNTESTED ON A UNIT
STUBS = {"v1": V1, "v2": V2}


# ---- the stub --------------------------------------------------------------------------------------------------
def hash16(data: bytes) -> int:
    h = 5381
    for i in range(0, len(data), 2):
        h = (h * 33 + (data[i] | data[i + 1] << 8)) & 0xFFFFFFFF
    return h


def load_writer(d, stub=V1):
    """Poke the stub into RAM. v2 is then asked its version: anything but V2_SIG means it is not running as built,
    and nothing more is done with it."""
    d.poke(stub.at, stub.code)
    if stub is V2 and op(d, OP_VERSION, stub=V2) != V2_SIG:
        raise WriteError("the v2 stub did not answer its version: not used")


def op(d, code, off=0, src=0, n=0, timeout=None, stub=V1):
    """One stub call; its d0."""
    d.poke(FW_PARAMS, struct.pack("<IIII", code, off, src, n))
    if timeout is None:
        return d.call(stub.at)
    old, d.reply_timeout = d.reply_timeout, timeout
    try:
        return d.call(stub.at)
    finally:
        d.reply_timeout = old


def _v2(d, what, code, off=0, src=0, n=0, timeout=None):
    """A v2 NOR op that answers 0 on success: an error code becomes a WriteError."""
    d0 = op(d, code, off, src, n, timeout, stub=V2)
    if d0:
        raise WriteError(f"{what}: {V2_ERRORS.get(d0, f'd0 {d0:#x}')}")


def nor_hash(d, sabs, length=SECTOR, stub=V1):
    """The unit's hash of `length` bytes of NOR at the absolute offset `sabs` (one bank). v1: the host latches the
    bank and hashes the window; v2: the stub does both with interrupts masked."""
    if stub is V2:
        if sabs + length > NOR_END or sabs % BANK + length > BANK or length % 2:
            raise WriteError(f"{sabs:#x}+{length:#x}: not within one bank of the NOR")
        return op(d, OP_NOR_HASH, sabs, n=length, stub=V2)
    d.select_bank(sabs // BANK)
    return op(d, OP_HASH, src=WINDOW + sabs % BANK, n=length)


def ram_hash(d, addr, length, stub=V1):
    return op(d, OP_HASH, src=addr, n=length, stub=stub)


def poke_image(d, addr, data, base=None, stub=V1):
    """Poke `data` at `addr` (only the chunks that differ from `base`, if given), a bare call every RUN pokes."""
    if not (BUF <= addr and addr + len(data) <= GAP[1]):
        raise WriteError(f"{addr:#x}+{len(data)}: outside the staging gap; refused")
    over = lambda lo, n: addr < lo + n and addr + len(data) > lo
    if over(FW_CODE, len(FLASHWRITE)) or over(FW_PARAMS, 16):
        raise WriteError(f"{addr:#x}+{len(data)}: over the v1 stub or the params; refused")
    if stub is V2 and over(FW_CODE_V2, len(FLASHWRITE_V2)):
        raise WriteError(f"{addr:#x}+{len(data)}: over the v2 stub; refused")
    op(d, OP_NOP, stub=stub)
    n = 0
    for i in range(0, len(data), MON_MAX_POKE):
        if base is not None and data[i:i + MON_MAX_POKE] == base[i:i + MON_MAX_POKE]:
            continue
        d.poke(addr + i, data[i:i + MON_MAX_POKE])
        n += 1
        if n % RUN == 0:
            d.call(stub.at)
    return n


def peek_sector(d, sabs, length=SECTOR, stub=V1):
    """Read a sector back over MIDI. v1 latches the bank from the host and peeks the window; v2 has the stub copy
    each 32 KB piece into the staging buffer (op 4) and peeks that, so the host never writes the latch."""
    out = bytearray()
    if stub is V2:
        for o in range(0, length, STAGE):
            k = min(STAGE, length - o)
            _v2(d, f"{sabs + o:#x}: copy", OP_COPY, sabs + o, src=BUF, n=k)
            for p in range(0, k, 480):
                out += d.peek(BUF + p, min(480, k - p))
        return bytes(out)
    d.select_bank(sabs // BANK)
    for off in range(0, length, 480):
        out += d.peek(WINDOW + sabs % BANK + off, min(480, length - off))
    return bytes(out)


def rmw_sector(d, sabs, sect, base, log=print, stub=V1):
    """Rewrite the 128 KB NOR sector at `sabs` from `base` (what is there now) to `sect`, on the unit: check the
    sector hashes as `base` (else nothing is erased), erase it, then 32 KB at a time stage the new bytes in RAM
    (poking only the chunks that differ from what the buffer already holds), check the RAM hash, program, check the
    flash hash; finally check the whole sector. A stop after the erase leaves the sector part-written: run it again
    (the caller then reads back what is there as the new base) or rebuild it from the dump.

    `stub=V2` (UNTESTED ON A UNIT) passes absolute offsets and never writes the latch from the host; its first act on
    a sector, the hash before the erase, goes through the same latch code as the erase, so a stub that latched the
    wrong bank would fail that check and erase nothing."""
    if sabs < SOUNDROM_LO or sabs % SECTOR:
        raise WriteError(f"{sabs:#x}: not a sound-ROM sector; refused")
    t0 = time.monotonic()
    within = sabs % BANK
    h = nor_hash(d, sabs, stub=stub)
    if h != hash16(base):
        why = f" (the stub says: {V2_ERRORS[h]})" if stub is V2 and h in V2_ERRORS else ""
        raise WriteError(f"{sabs:#x}: the sector is not what was expected there. Nothing erased.{why}")
    if stub is V2:
        _v2(d, f"{sabs:#x}: copy", OP_COPY, sabs, src=BUF, n=STAGE)
    else:
        d.select_bank(sabs // BANK)
        op(d, OP_COPY, within, src=BUF, n=STAGE)          # the buffer starts as the sector's first piece
    held, n = base[:STAGE], 0
    if stub is V2:
        _v2(d, f"{sabs:#x}: erase (nothing erased if refused)", OP_ERASE, sabs, timeout=10.0)
    else:
        d.select_bank(sabs // BANK)
        op(d, OP_ERASE, within, timeout=10.0)
    for o in range(0, SECTOR, STAGE):
        piece = sect[o:o + STAGE]
        if piece == b"\xff" * STAGE:                       # an erased piece already reads 0xFF
            continue
        n += poke_image(d, BUF, piece, held, stub=stub)
        held = piece
        if ram_hash(d, BUF, STAGE, stub=stub) != hash16(piece):
            raise WriteError(f"{sabs + o:#x}: the staged piece did not land; the sector is part-written. Run it "
                             f"again.")
        if stub is V2:
            _v2(d, f"{sabs + o:#x}: program; the sector is part-written. Run it again", OP_PROGRAM_BUF, sabs + o,
                src=BUF, n=STAGE, timeout=15.0)
        else:
            d.select_bank(sabs // BANK)
            op(d, OP_PROGRAM_BUF, within + o, src=BUF, n=STAGE, timeout=15.0)
        if nor_hash(d, sabs + o, STAGE, stub=stub) != hash16(piece):
            raise WriteError(f"{sabs + o:#x}: VERIFY FAILED after programming; the sector is part-written. Run it "
                             f"again, or rebuild it from the dump (build-recovery / send-recovery).")
    if nor_hash(d, sabs, stub=stub) != hash16(sect):
        raise WriteError(f"{sabs:#x}: VERIFY FAILED for the whole sector. Run it again, or rebuild it from the dump "
                         f"(build-recovery / send-recovery).")
    log(f"  {sabs:#09x}: {n} chunk(s) poked, programmed, verified ({time.monotonic() - t0:.0f} s)")


# ---- the sample bank -------------------------------------------------------------------------------------------
def sample_blob(wav_path, max_len):
    """The SR-18's 12-byte sample header + 16-bit PCM from a WAV."""
    import wave
    with wave.open(str(wav_path), "rb") as w:
        if w.getsampwidth() != 2:
            raise WriteError(f"{wav_path}: must be 16-bit")
        ch, rate, n = w.getnchannels(), w.getframerate(), w.getnframes()
        pcm = w.readframes(n)
    blob = struct.pack("<IHBBI", n, rate, ch, 2, 0xFFFFFFFF) + pcm
    if len(blob) > max_len:
        raise WriteError(f"{wav_path}: {len(blob)} B is more than its slot's {max_len} B")
    return blob


def _tsv(path):
    return list(csv.DictReader(pathlib.Path(path).read_text().splitlines(), delimiter="\t"))


def plan_install(dump_dir, upload_dir, keymaps):
    """[(sector base, target bytes)], the sound directory's sector last, and the edits, from the dump and a build."""
    reader = DumpReader(dump_dir)
    slots = {s.id: s for s in SoundRom(reader.read).samples()}
    edits = []
    for r in _tsv(pathlib.Path(upload_dir) / "slots.tsv"):
        s = slots.get(r["slot"])
        if s is None:
            raise WriteError(f"slot {r['slot']} ({r['file']}) is not a factory sample")
        blob = sample_blob(pathlib.Path(upload_dir) / r["file"], s.length)
        if blob[6] != 1:  # a stereo sample written this way played at half pitch on a unit (24 Dec 2026)
            raise WriteError(f"{r['file']}: {blob[6]} channels; a stereo sample written this way played at half pitch "
                             f"on a unit, so it is refused")
        if len(blob) != int(r["bytes"]):
            raise WriteError(f"{r['file']}: {len(blob)} B built, slots.tsv says {r['bytes']}")
        edits.append((s.flash, blob, f"sample {r['file']} -> {s.id}"))
    for r in _tsv(keymaps):
        desc = bytes.fromhex(r["descriptor"])
        if len(desc) != DESC:
            raise WriteError(f"keymap {r['sound']}: {len(desc)} B, not {DESC}")
        edits.append((int(r["flash"], 16), desc, f"keymap {r['sound']}"))
    edits.sort()
    for (f1, b1, l1), (f2, _, l2) in zip(edits, edits[1:]):
        if f1 + len(b1) > f2:
            raise WriteError(f"overlap: {l1} runs into {l2}")
    if edits and edits[0][0] < SOUNDROM_LO:
        raise WriteError(f"{edits[0][2]} is below the sound ROM; refused")
    targets = {}
    for flash, blob, _ in edits:
        for sabs in range(flash // SECTOR * SECTOR, flash + len(blob), SECTOR):
            if sabs not in targets:
                targets[sabs] = bytearray(reader.read(sabs, SECTOR))
            lo, hi = max(flash, sabs), min(flash + len(blob), sabs + SECTOR)
            targets[sabs][lo - sabs:hi - sabs] = blob[lo - flash:hi - flash]
    order = sorted(s for s in targets if s != TOC_SECTOR) + ([TOC_SECTOR] if TOC_SECTOR in targets else [])
    return reader, [(s, bytes(targets[s])) for s in order], edits


def known_images(dump_dir, builds) -> dict:
    """hash -> sector image, for every sector of the given earlier builds [(upload_dir, keymaps)]: a sector that
    hashes as one of them needn't be read back over MIDI (~110 s a sector) to be rewritten."""
    out = {}
    for up, km in builds:
        for _, img in plan_install(dump_dir, up, km)[1]:
            out[hash16(img)] = img
    return out


def known_sectors(dump_dir, builds) -> dict:
    """sector base -> [image], for every sector of the given earlier builds: what a run of one of them that stopped
    part-way may have left there (the foreign-dump guard's pieces)."""
    out = {}
    for up, km in builds:
        for sabs, img in plan_install(dump_dir, up, km)[1]:
            out.setdefault(sabs, []).append(img)
    return out


def _base(d, sabs, known, stub=V1):
    return known.get(nor_hash(d, sabs, stub=stub)) or peek_sector(d, sabs, stub=stub)


FF_PIECE = hash16(b"\xff" * STAGE)


def _explained(d, sabs, h, known, wants, stub):
    """Whether the unit's sector at `sabs` (hash `h`, not the dump's) is one we can account for: an earlier build's
    image (`known`), or a run that stopped part-way through writing one of `wants` (each 32 KB piece is then that
    image's piece or erased). Only the piece check costs anything: 4 hashes on the unit."""
    if h in known:
        return True
    ok = [{hash16(w[o:o + STAGE]) for w in wants} | {FF_PIECE} for o in range(0, SECTOR, STAGE)]
    return all(nor_hash(d, sabs + o, STAGE, stub=stub) in ok[o // STAGE] for o in range(0, SECTOR, STAGE))


def _refuse_foreign(unknown, put_back, verb):
    if len(unknown) <= put_back:
        return
    shown = ", ".join(f"{s:#x}" for s in unknown[:16]) + (" ..." if len(unknown) > 16 else "")
    raise ForeignDump(
        f"{len(unknown)} sound-ROM sector(s) differ from the dump and from everything this {verb} knows of: {shown}. "
        f"Nothing written. If the dump is another unit's or another sound ROM's, putting those sectors 'back' from it "
        f"would write its bytes into this unit: use this unit's own dump. If an earlier song left them, name its "
        f"build with --was; if you know they are yours to put back, allow them with --put-back {len(unknown)}.",
        unknown)


def install(d, dump_dir, upload_dir, keymaps, log=print, was=(), stub=V1, put_back=0, allow=()):
    """Write the bank into the sound ROM. Any sector of the sound ROM that differs from both the dump and this
    plan (an earlier song's) is put back to the dump first, so nothing of it is left playing; `was` names the
    earlier builds, so their sectors are recognised by hash instead of read back.

    The foreign-dump guard: before anything is written, every sector that differs from the dump must be
    explained: this plan's image, an earlier build's (`was`), or a stopped run of either (or of the dump). More than
    `put_back` unexplained sectors raise `ForeignDump` listing them, and nothing is written. `allow`: sectors a
    write-ahead journal of this unit records as erased and never verified (a power cut or a failed verify can leave
    a piece that is none of those): they are not counted.

    `stub`: V1 (default) or V2 (absolute offsets; UNTESTED ON A UNIT)."""
    reader, plan, edits = plan_install(dump_dir, upload_dir, keymaps)
    known, earlier = known_images(dump_dir, was), known_sectors(dump_dir, was)
    load_writer(d, stub)
    target = dict(plan)
    t0 = time.monotonic()
    log(f"{sum(e[2].startswith('sample') for e in edits)} samples + {sum(e[2].startswith('keymap') for e in edits)} "
        f"keymaps in {len(plan)} sectors. Checking every sound-ROM sector on the unit ...")
    stale, hashes = [], {}
    for sabs in range(SOUNDROM_LO, NOR_END, SECTOR):
        h = hashes[sabs] = nor_hash(d, sabs, stub=stub)
        if h != hash16(reader.read(sabs, SECTOR)) and (sabs not in target or h != hash16(target[sabs])):
            stale.append(sabs)
    wants = {s: [reader.read(s, SECTOR)] + ([target[s]] if s in target else []) + earlier.get(s, []) for s in stale}
    unknown = [s for s in stale if s not in allow and not _explained(d, s, hashes[s], known, wants[s], stub)]
    _refuse_foreign(unknown, put_back, "install")
    todo = [s for s, img in plan if nor_hash(d, s, stub=stub) != hash16(img)]
    log(f"  {len(todo)} sector(s) to write, {len([s for s in stale if s not in target])} of an earlier song to put "
        f"back ({time.monotonic() - t0:.0f} s)")
    for sabs in [s for s in stale if s not in target and s != TOC_SECTOR]:
        rmw_sector(d, sabs, reader.read(sabs, SECTOR), _base(d, sabs, known, stub), log, stub=stub)
    for k, sabs in enumerate(todo, 1):
        h = nor_hash(d, sabs, stub=stub)
        base = reader.read(sabs, SECTOR) if h == hash16(reader.read(sabs, SECTOR)) else _base(d, sabs, known, stub)
        log(f"[{k}/{len(todo)}] {sabs:#09x}{'  (sound directory)' if sabs == TOC_SECTOR else ''}")
        rmw_sector(d, sabs, target[sabs], base, log, stub=stub)
    if TOC_SECTOR in stale and TOC_SECTOR not in target:
        rmw_sector(d, TOC_SECTOR, reader.read(TOC_SECTOR, SECTOR), _base(d, TOC_SECTOR, known, stub), log, stub=stub)
    if stub is V1:
        d.select_bank(0)
    log(f"done in {time.monotonic() - t0:.0f} s. The unit plays the new samples after a power-cycle.")


def sound_rom_hashes(d, stub=V1, progress=None) -> dict:
    """sector base -> the unit's hash16 of it, for every sound-ROM sector (SOUNDROM_LO up to NOR_END), the stub
    loaded already: what `factory_rom` compares with a dump and `check_factory` with a known factory set.
    `progress(k, n)` after each sector."""
    sectors = range(SOUNDROM_LO, NOR_END, SECTOR)
    hashes = {}
    for k, s in enumerate(sectors, 1):
        hashes[s] = nor_hash(d, s, stub=stub)
        if progress:
            progress(k, len(sectors))
    return hashes


def factory_rom(d, dump_dir, go=False, log=print, was=(), stub=V1, put_back=0, allow=()):
    """Every sound-ROM sector that differs from the dump is put back to it (`was`: as in `install`; otherwise read
    back first). `go=False`: report only. With `go`, more than `put_back` sectors that neither an earlier build
    (`was`) nor a stopped run (of putting back, or of one of those builds) explains raise `ForeignDump` before
    anything is written; `allow` as in `install`."""
    reader = DumpReader(dump_dir)
    known, earlier = known_images(dump_dir, was), known_sectors(dump_dir, was)
    load_writer(d, stub)
    t0 = time.monotonic()
    hashes = sound_rom_hashes(d, stub)
    bad = [s for s, h in hashes.items() if h != hash16(reader.read(s, SECTOR))]
    log(f"{len(bad)} sound-ROM sector(s) differ from the dump ({time.monotonic() - t0:.0f} s)")
    if go:
        unknown = [s for s in bad if s not in allow
                   and not _explained(d, s, hashes[s], known, [reader.read(s, SECTOR)] + earlier.get(s, []), stub)]
        _refuse_foreign(unknown, put_back, "factory-rom")
        for s in [x for x in bad if x != TOC_SECTOR] + [x for x in bad if x == TOC_SECTOR]:
            rmw_sector(d, s, reader.read(s, SECTOR), _base(d, s, known, stub), log, stub=stub)
    if stub is V1:
        d.select_bank(0)
    return bad


def check_factory(d, table=None, stub=V1, log=print, progress=None) -> dict:
    """Is the unit's sound ROM factory? Each sound-ROM sector hashed on the unit (`sound_rom_hashes`, as
    `factory_rom` does) against a known factory set's hashes (`table`: a `sr18_factory.FactorySet`; by default
    SOUNDROM V1.06d, one unit's dump), so no dump is needed. Read only. The check before going back to stock 1.02,
    which has no monitor: after it the sound ROM can no longer be put back.

    Returns {"matches": every sector is the set's, "differ": [sector bases that are not], "unknown": most sectors
    differ, so this is another sound ROM (another version, or another unit's banks), not edits to this one}."""
    from . import sr18_factory as FT
    fs = FT.SOUNDROM_V106D if table is None else table
    sectors = range(SOUNDROM_LO, NOR_END, SECTOR)
    if len(fs.hashes) != len(sectors):
        raise WriteError(f"{fs.name}: {len(fs.hashes)} sector hashes, the sound ROM has {len(sectors)}")
    load_writer(d, stub)
    t0 = time.monotonic()
    hashes = sound_rom_hashes(d, stub, progress)
    want = dict(zip(sectors, fs.hashes))
    differ = [s for s in sectors if hashes[s] != want[s]]
    unknown = 2 * len(differ) > len(sectors)
    first = len(differ)
    if differ and not unknown:
        # Each differing sector is hashed once more before it counts: with v1 a note between the host's latch poke
        # and the hash moves the bank, and a factory unit must not fail on that. It can't make a false match (that
        # takes a hash16 collision with the factory sector).
        differ = [s for s in differ if nor_hash(d, s, stub=stub) != want[s]]
    if stub is V1:
        d.select_bank(0)
    log(f"{len(sectors) - len(differ)} of {len(sectors)} sound-ROM sectors match {fs.name}"
        f"{'; most differ: not this sound ROM' if unknown else ''}"
        f"{f'; {first - len(differ)} matched when hashed again' if first > len(differ) else ''}"
        f" ({time.monotonic() - t0:.0f} s)")
    return {"matches": not differ, "differ": differ, "unknown": unknown}


APP_AT = 0x20000                        # the app's NOR offset (a firmware update's first block loads here)


def verify_app(d, image: bytes, stub=V2) -> list[tuple[int, int, int, int]]:
    """Did a firmware update land whole? Hash the app's NOR on the unit (`nor_hash`, read only) in pieces of one
    128 KB sector each from APP_AT (NOR address = APP_AT + offset in the decoded `image`; V2.07: 0x20000+0x20000,
    0x40000+0x20000, 0x60000+0xFFD0) and compare each with `hash16` of the same image bytes. Returns the pieces
    that differ as (nor_offset, length, unit_hash, image_hash); empty = all landed (about 1.2 s on a unit). A
    mismatch means: send the WHOLE update again, never a part (a block at a sector start erases that sector).
    Refuses, touching nothing, an image that is empty, of odd length or past bank 0."""
    if not image or len(image) % 2:
        raise WriteError(f"app image of {len(image)} bytes: hashed in 16-bit words, so it must be even and not empty")
    if APP_AT + len(image) > BANK:
        raise WriteError(f"app image of {len(image):#x} bytes from {APP_AT:#x} runs past bank 0 ({BANK:#x})")
    load_writer(d, stub)
    bad = []
    try:
        for o in range(0, len(image), SECTOR):
            piece = image[o:o + SECTOR]
            unit, want = nor_hash(d, APP_AT + o, len(piece), stub=stub), hash16(piece)
            # v2 answers an error code in place of a hash (the sample DMA never stopped, a timeout): the check did
            # not run, which is not the same as the firmware not landing (a real hash equal to one of these four
            # values is a 1 in 2**30 chance per piece)
            if stub is V2 and unit in V2_ERRORS and unit != want:
                raise WriteError(f"{APP_AT + o:#x}: the check did not run ({V2_ERRORS[unit]}); nothing is known "
                                 "about the firmware yet: stop the unit, let any sound end, and check again")
            if unit != want:
                bad.append((APP_AT + o, len(piece), unit, want))
    finally:
        if stub is V1:
            d.select_bank(0)
    return bad


# ---- reading the factory sound ROM (the way back) ---------------------------------------------------------------
NUM_BANKS, PIECE_READ = 32, 0x4000
MONITOR_WARMUP = 60.0                   # seconds of pings before giving up on the monitor (a just-opened network
PING_INTERVAL = 3.0                     # MIDI session can take ~30 s to pass data; so can a unit just power-cycled)


def wait_for_monitor(d, warmup: float = MONITOR_WARMUP, interval: float = PING_INTERVAL):
    """Ping until the V2.07 monitor answers or `warmup` seconds pass, `interval` apart: the step after power-on
    (and after a firmware update, to show V2.07 took). Returns the last `ping_state()`: ("ok", (version,
    signature)), or after the warm-up ("error", op) / ("silent", None)."""
    end = time.monotonic() + warmup
    while (state := d.ping_state())[0] != "ok":
        if time.monotonic() > end:
            return state
        time.sleep(interval)
    return state


READ_TRIES = 3                         # reads of one sector (the first and two re-reads) before dump_rom gives up


class DumpError(WriteError):
    pass


def ensure_writer(d):
    """Load the stub unless it is in RAM already (peeked back: a power-cycle mid-run loses it, and calling the stub
    when it is not there crashes the unit)."""
    if d.peek(FW_CODE, len(FLASHWRITE)) != FLASHWRITE:
        load_writer(d)


def _read_sector(d, fh, b, s, n, ref, done, got, t0, log):
    """Peek the `n` bytes at bank-relative `s` of bank `b`, 16 KB at a time (the latch selected before each
    piece), each piece written to `fh` at its offset and flushed as it arrives. Returns the bytes."""
    out = bytearray()
    for off in range(s, s + n, PIECE_READ):
        d.select_bank(b)
        data = d.peek(WINDOW + off, min(PIECE_READ, s + n - off))
        fh.seek(off)
        fh.write(data)
        fh.flush()
        out += data
        got[0] += len(data)
        same = ""
        if ref is not None and (ref / done.name).exists():
            with open(ref / done.name, "rb") as rf:
                rf.seek(off)
                same = ", same as the dump" if rf.read(len(data)) == data else ", DIFFERS from the dump"
        rate = got[0] / max(time.monotonic() - t0, 1e-6)
        log(f"  bank {b:02d}  {off + len(data):#08x} of {BANK:#08x}  ({rate / 1024:.1f} KB/s{same})")
    return bytes(out)


def _sector_ok(d, b, s, data):
    """The unit's hash of the sector (stub op 5 over the bank's window, the latch selected just before) against
    hash16 of the bytes we hold."""
    ensure_writer(d)
    return nor_hash(d, b * BANK + s, len(data)) == hash16(data)


def dump_rom(d, out_dir, banks=range(32), compare=None, log=print):
    """Copy the NOR, 1 MB a bank, into OUT_DIR/bank_NN.bin, read only (the bank latch is the one write; the stub is
    loaded into RAM and run for its hash). About 6 h over DIN. Peek replies carry no checksum, so each 128 KB sector
    is checked on the unit once it is in: the stub's hash of the sector (op 5) must equal hash16 of the bytes
    received, else the sector is read again (READ_TRIES reads in all, then DumpError, the `.part` cut back to the
    sector's start). Resumable: a whole bank file is skipped, a `.part` is carried on from its end (its whole
    sectors are checked on the unit first, the one it stopped in when it is complete). `compare`: a dump already
    made; each 16 KB piece is checked against it as it arrives. When all 32 banks are there, writes SHA256SUMS
    (what `install`, `factory-rom` and `build-recovery` check before they trust the dump)."""
    import hashlib
    out = pathlib.Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    ref = pathlib.Path(compare) if compare else None
    t0, got = time.monotonic(), [0]
    sector = min(SECTOR, BANK)
    try:
        for b in banks:
            done = out / f"bank_{b:02d}.bin"
            if done.exists() and done.stat().st_size == BANK:
                continue
            part = out / f"bank_{b:02d}.part"
            part.touch()
            with open(part, "r+b") as fh:
                have = fh.seek(0, 2)
                for s in range(0, BANK, sector):
                    if s + sector <= have:                         # read by an earlier run: check it on the unit
                        fh.seek(s)
                        data = fh.read(sector)
                    else:                                          # carry on from where the `.part` ends
                        fh.seek(s)
                        data = fh.read(max(0, have - s))
                        data += _read_sector(d, fh, b, s + len(data), sector - len(data), ref, done, got, t0, log)
                    tries = 1
                    while not _sector_ok(d, b, s, data):
                        if tries >= READ_TRIES:
                            fh.truncate(s)
                            raise DumpError(f"bank {b:02d} sector {s:#07x}: the unit's hash still differs from the "
                                            f"bytes received after {READ_TRIES} reads; the .part ends before it. "
                                            f"Run it again.")
                        log(f"  bank {b:02d}  sector {s:#07x}: the unit's hash differs from the bytes received; "
                            f"reading it again")
                        data = _read_sector(d, fh, b, s, sector, ref, done, got, t0, log)
                        tries += 1
                    log(f"  bank {b:02d}  sector {s:#07x} checked on the unit")
            part.rename(done)
            log(f"bank {b:02d} done")
    finally:
        d.select_bank(0)
    files = sorted(out.glob("bank_*.bin"))
    if len(files) == NUM_BANKS:
        (out / "SHA256SUMS").write_text("".join(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n"
                                                for f in files))
        log(f"all {NUM_BANKS} banks copied; SHA256SUMS written")


# ---- user data -------------------------------------------------------------------------------------------------
SF_PAGE, FILL = 256, 0x80000000
FILESYS_PTR = 0x0042EBE0               # -> the filesystem; +4 its block count (64 B blocks)


def restore_image(syx: bytes, fs_blocks: int | None = None) -> tuple[int, bytes]:
    """(blocks, image padded to a 256 B page) from a restore `.syx`, checked as the unit would (`fs_blocks`: the
    unit's filesystem size in 64 B blocks; the 1 MB user memory's by default)."""
    from ..formats import sr18file as F
    msgs, i = [], 0
    while i < len(syx):
        j = syx.find(0xF7, i)
        if j < 0:
            raise WriteError("not an SR-18 restore file (bytes after its last message)")
        msgs.append(syx[i:j + 1])
        i = j + 1
    cmds = [F.command(m) for m in msgs]
    if not cmds or cmds[0] != F.HEADER or cmds[-1] != F.END or any(c != F.DATA for c in cmds[1:-1]):
        raise WriteError("not an SR-18 restore file")
    blocks = F.dump_blocks(msgs)
    if F.end_count(msgs[-1]) != len(blocks):
        raise WriteError("its end message's count is not its packet count")
    bad = F.check_image(blocks, F.FS_BLOCKS if fs_blocks is None else fs_blocks)
    if bad:
        raise WriteError("the unit would free part of it: " + "; ".join(bad[:4]))
    img = b"".join(blocks)
    return len(blocks), img + b"\xff" * (-len(img) % SF_PAGE)


def restore(d, syx: bytes, log=print):
    """Write a restore into the serial flash and check it by read-back; the unit mounts it at the next power-on."""
    nblocks, img = restore_image(syx)
    fs = struct.unpack("<I", d.peek(FILESYS_PTR, 4))[0]
    total = struct.unpack("<I", d.peek(fs + 4, 4))[0] * 64
    if total not in (0x100000, 0x20000) or len(img) > total:
        raise WriteError(f"unexpected user memory size {total:#x}, or the image is too big")
    restore_image(syx, total // 64)        # again against this unit's own filesystem size (a 128 KB unit's)
    load_writer(d)
    t0 = time.monotonic()
    ff = FF_PAGE_AT
    poke_image(d, ff, b"\xff" * SF_PAGE)
    if ram_hash(d, ff, SF_PAGE) != hash16(b"\xff" * SF_PAGE):
        raise WriteError("the 0xFF page did not land. Nothing written.")
    log(f"{nblocks} blocks; writing the user memory {STAGE // 1024} KB at a time ...")
    held = None
    for o in range(0, len(img), STAGE):                    # stage, check, write: STAGE is a whole number of pages
        piece = img[o:o + STAGE]
        poke_image(d, BUF, piece, held)
        held = piece
        if ram_hash(d, BUF, len(piece)) != hash16(piece):
            raise WriteError(f"the piece at {o:#x} did not land in RAM. Run it again.")
        for p in range(0, len(piece), 16 * SF_PAGE):
            op(d, OP_SF_WRITE, o + p, src=BUF + p, n=min(16 * SF_PAGE, len(piece) - p), timeout=60.0)
    for o in range(len(img), total, 256 * SF_PAGE):
        op(d, OP_SF_WRITE, o, src=ff, n=FILL | min(256 * SF_PAGE, total - o), timeout=120.0)
    want = img + b"\xff" * (total - len(img))
    for o in range(0, total, STAGE):
        n = min(STAGE, total - o)
        op(d, OP_SF_READ, o, src=BUF, n=n, timeout=30.0)
        if ram_hash(d, BUF, n) != hash16(want[o:o + n]):
            raise WriteError(f"read-back differs at {o:#x}. Run it again.")
    log(f"written and read back ({time.monotonic() - t0:.0f} s). Power-cycle the unit to load it.")


# ---- the panel -------------------------------------------------------------------------------------------------
BROADCAST, KEY_DOWN, KEY_UP = 0xFFA09A8C, 0x200000, 0x200001
SCREEN, RUNNING, CUR_PLAYER, SONG_MGR = 0x0042EB30, 0x0042EE54, 0x0042EE84, 0x0042EF2C
LOCATE, START, STOP, CONTINUE = 0x000153A0, 0x00015276, 0x0001530E, 0x0001534E
# The key table lives in `sr18_keys` (with the virtual-key layer that presses them); these names are kept here for
# callers of the writer. On a unit 19 (PLAY (PAUSE)) pressed while playing pauses it, and it has started a stopped
# unit (a pattern after a fresh boot, and a stopped song, which it continued); a song from its top is untested.
# TESTED_KEYS are the codes seen to do what their name says on a unit as posted key events (stub op 8, the path
# Panel used before 23 Dec 2026); through the idle bytes only MUTE and DRUM have been tried (`VIRTUAL_TESTED`).
KEYS, KEY_NAMES, REFUSED_KEYS = K.KEYS, K.KEY_NAMES, K.REFUSED_KEYS
TESTED_KEYS = frozenset({2, 10, 17, 18, 19, 24, 25, 41})


class Panel:
    """The remote panel: the screen and run flag (peeks), keys through the idle bytes (`sr18_keys.VirtualKeys`: no
    writer, no call), and the transport routines (`stop`, `cont`, `top`: called through the writer, loaded the first
    time one is used). Since 23 Dec 2026 `press`, `key_down` and `key_up` no longer post key events through the
    writer's op 8 (that path gave no real held bit, so MUTE + DRUM selected the layer instead of muting it); post one
    with `op(d, OP_CALL, BROADCAST, KEY_DOWN, code)` if it is ever needed. `clock` gives `sleep` and `monotonic`."""

    def __init__(self, d, clock=None):
        self.d = d
        self.clock = clock if clock is not None else time
        self.keys = K.VirtualKeys(d, clock=self.clock)
        self.loaded = False

    def call(self, fn, a=0, b=0):
        if not self.loaded:
            load_writer(self.d)
            self.loaded = True
        return op(self.d, OP_CALL, fn, src=a, n=b, timeout=5.0)

    def screen(self) -> str:
        return bytes(c if 32 <= c < 127 else 0x20 for c in self.d.peek(SCREEN, 24)).decode().rstrip()

    def running(self) -> bool:
        return self.d.peek(RUNNING, 1) != b"\x00"

    def display(self) -> dict:
        """The screen's text fields, its indicators and the panel lights (`sr18_display.read_display`: three peeks;
        where they live is read from the firmware, not yet read on a unit)."""
        from . import sr18_display
        return sr18_display.read_display(self.d)

    @staticmethod
    def code_of(key) -> int:
        """A key by name (any case, as in KEYS) or by code, checked: RECORD SETUP (REFUSED_KEYS) and anything that is
        not one of the panel's own codes (1..48) raise WriteError before a byte is sent."""
        try:
            return K.code_of(key)
        except K.KeyRefused as e:
            raise WriteError(str(e)) from None

    def key_down(self, key, repeat=False):
        """The key held (its idle bit cleared) until `key_up`: a real held bit, so MUTE held then DRUM pressed toggles
        the drum mute (seen on a unit). The same refusals as `press`; INC, DEC and the PAGE keys need `repeat=True`."""
        code = self.code_of(key)
        try:
            self.keys.key_down(code, repeat=repeat)
        except K.KeyRefused as e:
            raise WriteError(str(e)) from None

    def key_up(self, key):
        """Letting go of a key held with `key_down` (its idle byte put back from the read)."""
        self.keys.key_up(self.code_of(key))

    def press(self, key):
        """Down, about 30 ms held, up, through the idle bytes."""
        self.keys.press(self.code_of(key))

    def chord(self, *keys):
        """Every key but the last held, the last pressed, the rest let go: `chord("MUTE", "DRUM")`."""
        codes = [self.code_of(k) for k in keys]
        try:
            self.keys.chord(*codes)
        except K.KeyRefused as e:
            raise WriteError(str(e)) from None

    def release_all(self):
        """Every key this panel holds let go."""
        self.keys.release_all()

    def song_mode(self):
        u32 = lambda a: struct.unpack("<I", self.d.peek(a, 4))[0]
        if u32(CUR_PLAYER) != u32(SONG_MGR):
            self.press("SONG")
            self.clock.sleep(0.5)
        if u32(CUR_PLAYER) != u32(SONG_MGR):
            raise WriteError("the SONG key did not select song mode")

    def stop(self):
        self.call(STOP, 0)

    def cont(self):
        self.call(CONTINUE, 0)

    def top(self):
        """From the beginning, on the unit's own tempo."""
        if self.running():
            self.stop()
            self.clock.sleep(0.2)
        self.call(LOCATE, 0, 0)
        self.call(START, 0)
