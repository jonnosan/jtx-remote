"""Alesis SR18 backup files: the whole-memory SysEx dump and restore, its flash blocks and the five file types in
them (setup, pattern, song, drum kit, bass program). Encoders and decoders, block allocation, the mount's validity
rules, packet packing and checksums, and the 04 / 05 / 06 restore messages. Files and bytes only: nothing here opens
a MIDI port. Sending one needs RESTORE mode at the panel, or `jtx-remote sr18 restore` (the monitor writes the serial flash).

Mapped from firmware V1.02 in December 2026 by reading the firmware and proven byte for byte on a unit's own dump;
restores built with it have been applied to the unit. Write-up:
https://github.com/jonnosan/jtx-undocumented-midi-details/blob/main/sr18/

The layers, outermost first:

- **Messages**: a dump or restore is `04` (header), one `05` per flash block, `06` (end). `F0 00 00 0E 2D <cmd> ... F7`.
- **Packets** (`05`): 70 bytes, K1-packed into 80 (byte 0 of each group of 8 carries the high bits of the next
  seven, most significant first). Bytes 0-1: the packet's number, u16 LE, which the restore requires to run 0, 1,
  2... (runtime 0xD59C compares it with its own count); byte 2: the checksum (all 70 bytes sum to 0xFF); byte 3:
  zero; bytes 4-5: the flash block it came from (the restore does not read them: it writes packet n to flash block
  n, runtime 0xD7CA); bytes 6-69: the 64-byte block. `06` carries the packet count, a K1-packed u16 (0xD77C).
- **Blocks**: a 4-byte LE header word (`Type` bits 0-3, `Id` 4-10, `Sequence` 11-22, `NBytes` 23-28, bits 29-30
  zero, bit 31 carried) then up to 60 bytes of one file. The mount frees a block that breaks a rule and a file whose
  blocks don't run 0, 1, 2... full but the last, or whose bytes don't sum to 0xFF (`check_image`).
- **Files**: each ends in its checksum, ~sum of the bytes before it. Type 1 setup (id 0), 2 pattern (user 00-99),
  3 song (00-99), 4 drum kit and 5 bass program (a user Drum Set 00-99).
"""

from __future__ import annotations

from dataclasses import dataclass, field

# ---- constants ---------------------------------------------------------------------------------------------------
SYSEX_HEAD = bytes([0xF0, 0x00, 0x00, 0x0E, 0x2D])     # Alesis 00 00 0E, product 2D (the SR-18)
HEADER, DATA, END = 0x04, 0x05, 0x06
# The 04 header our unit sends (firmware V1.02): two NUL-terminated version strings. The restore's handler (runtime
# 0xD716) reads none of it, only that it came; we send the unit's own bytes. No serial number in it.
HEADER_PAYLOAD = bytes.fromhex("56312e303200 56312e3036640a00".replace(" ", ""))
PACKET = 70                         # unpacked bytes in a 05 packet
BLOCK = 64                          # a flash block
BLOCK_DATA = 60                     # file bytes per block (FILESYS_BLOCK_DATA_SIZE)
FREE = 0xF                          # block type of a free block
SETUP, PATTERN, SONG, KIT, BASS = 1, 2, 3, 4, 5
TYPE_NAMES = {SETUP: "setup", PATTERN: "pattern", SONG: "song", KIT: "drum kit", BASS: "bass program"}
NFILE_TYPE, NFILE_ID = 6, 100
# The filesystem is the whole serial flash in 64-byte blocks (file.c sets its block count to the capacity / 64,
# runtime 0x2128). sflash.c knows two parts: 1 MB (JEDEC 0x148020) and 128 KB (0x118020). Ours is taken to be the
# 1 MB one (inferred: the manual's "about 150,000 notes" fits 16,384 blocks, not 2,048); unread on the unit.
FS_BLOCKS = 16384
FS_BLOCKS_SMALL = 2048
TICKS_PER_QUARTER = 96
MAX_PATTERN_TICKS = 12288           # pattern.c (0x75F0): beats * 384 * bars / unit, at most this
MAX_SONG_STEPS = 254                # the manual's limit (not read from code)
TOP_BIT = 1 << 31                   # H6: erased flash's 1, carried by the firmware; every block we have has it set


class SR18FileError(ValueError):
    pass


# ---- messages and packets ----------------------------------------------------------------------------------------
def split_messages(blob: bytes) -> list[bytes]:
    """A SysEx blob -> the whole F0..F7 messages in it, in order."""
    out, cur = [], bytearray()
    for b in blob:
        if b == 0xF0 and cur:
            out.append(bytes(cur))
            cur = bytearray()
        cur.append(b)
        if b == 0xF7:
            out.append(bytes(cur))
            cur = bytearray()
    if cur:
        out.append(bytes(cur))
    return out


def command(msg: bytes) -> int | None:
    return msg[5] if len(msg) > 5 and msg[:5] == SYSEX_HEAD else None


def payload(msg: bytes) -> bytes:
    """A message's bytes after its 6-byte head, without the trailing F7."""
    return msg[6:-1] if msg and msg[-1] == 0xF7 else msg[6:]


def split_dumps(msgs: list[bytes]) -> list[list[bytes]]:
    """Group messages into dumps: each starts at 04 and ends at its 06."""
    dumps, cur = [], None
    for m in msgs:
        c = command(m)
        if c == HEADER:
            if cur:
                dumps.append(cur)
            cur = [m]
        elif cur is not None:
            cur.append(m)
            if c == END:
                dumps.append(cur)
                cur = None
    if cur:
        dumps.append(cur)
    return dumps


def unpack_k1(packed: bytes) -> bytes:
    """K1: byte 0 of each group of 8 holds the high bits of the next seven, most significant first."""
    out = bytearray()
    for i in range(0, len(packed), 8):
        g = packed[i:i + 8]
        for j, b in enumerate(g[1:]):
            out.append((b & 0x7F) | (((g[0] >> (6 - j)) & 1) << 7))
    return bytes(out)


def pack_k1(data: bytes) -> bytes:
    """The inverse of unpack_k1."""
    out = bytearray()
    for i in range(0, len(data), 7):
        g = data[i:i + 7]
        out.append(sum(((b >> 7) & 1) << (6 - j) for j, b in enumerate(g)))
        out += bytes(b & 0x7F for b in g)
    return bytes(out)


def packet(seq: int, block_index: int, block64: bytes) -> bytes:
    """A 70-byte packet: number (u16), checksum, zero, block index (u16), the block; all 70 sum to 0xFF."""
    if len(block64) != BLOCK:
        raise SR18FileError(f"a block is {BLOCK} bytes, got {len(block64)}")
    data = bytearray(PACKET)
    data[0:2] = seq.to_bytes(2, "little")
    data[4:6] = block_index.to_bytes(2, "little")
    data[6:] = block64
    data[2] = (0xFF - sum(data)) & 0xFF
    return bytes(data)


def packet_ok(data: bytes) -> bool:
    return len(data) == PACKET and sum(data) & 0xFF == 0xFF


def message(cmd: int, body: bytes) -> bytes:
    return SYSEX_HEAD + bytes([cmd]) + body + b"\xf7"


def restore_messages(blocks: list[bytes]) -> list[bytes]:
    """The restore: 04, one 05 per block (packet n carries block n, which is where the unit writes it), 06 with the
    count. Same form as the unit's own dump."""
    out = [message(HEADER, HEADER_PAYLOAD)]
    out += [message(DATA, pack_k1(packet(i, i, b))) for i, b in enumerate(blocks)]
    out.append(message(END, pack_k1(len(blocks).to_bytes(2, "little"))))
    return out


def dump_blocks(dump: list[bytes]) -> list[bytes]:
    """A dump's 64-byte blocks, in packet order, each packet's checksum checked."""
    out = []
    for m in dump:
        if command(m) == DATA:
            d = unpack_k1(payload(m))
            if not packet_ok(d):
                raise SR18FileError(f"packet {len(out)}: checksum wrong")
            out.append(d[6:])
    return out


def end_count(msg: bytes) -> int:
    """The block count a 06 message carries."""
    return int.from_bytes(unpack_k1(payload(msg))[:2], "little")


# ---- blocks and files --------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class BlockHeader:
    type: int
    id: int
    seq: int
    nbytes: int
    reserved: int = 0       # bits 29-30: must be 0
    top: int = 1            # bit 31

    @classmethod
    def read(cls, block: bytes) -> BlockHeader:
        w = int.from_bytes(block[:4], "little")
        return cls(w & 0xF, (w >> 4) & 0x7F, (w >> 11) & 0xFFF, (w >> 23) & 0x3F, (w >> 29) & 3, w >> 31)

    def word(self) -> bytes:
        w = self.type | self.id << 4 | self.seq << 11 | self.nbytes << 23 | self.reserved << 29 | self.top << 31
        return w.to_bytes(4, "little")

    def problems(self, fs_blocks: int = FS_BLOCKS) -> list[str]:
        """What the mount's block check (runtime 0x2050) would free this block for."""
        out = []
        if self.type >= NFILE_TYPE:
            out.append(f"type {self.type}")
        if self.id >= NFILE_ID:
            out.append(f"id {self.id}")
        if self.nbytes > BLOCK_DATA:
            out.append(f"nbytes {self.nbytes}")
        if self.seq >= fs_blocks:
            out.append(f"sequence {self.seq}")
        if self.reserved:
            out.append("bits 29-30 set")
        return out


def checksum(body: bytes) -> int:
    return (~sum(body)) & 0xFF


def with_checksum(body: bytes) -> bytes:
    return bytes(body) + bytes([checksum(body)])


def checksum_ok(f: bytes) -> bool:
    return len(f) > 0 and sum(f) & 0xFF == 0xFF


def allocate(files: dict[tuple[int, int], bytes]) -> list[bytes]:
    """Whole files (checksum included) keyed (type, id) -> 64-byte blocks, file after file in key order, none
    shared; a last block's unused bytes are erased flash (0xFF)."""
    out = []
    for (ftype, fid), f in sorted(files.items()):
        if not 1 <= ftype < NFILE_TYPE or not 0 <= fid < NFILE_ID:
            raise SR18FileError(f"file type {ftype} id {fid} out of range")
        if not checksum_ok(f):
            raise SR18FileError(f"{TYPE_NAMES[ftype]} {fid}: its bytes don't sum to 0xFF (checksum missing?)")
        for seq, i in enumerate(range(0, len(f), BLOCK_DATA)):
            part = f[i:i + BLOCK_DATA]
            out.append((BlockHeader(ftype, fid, seq, len(part)).word() + part).ljust(BLOCK, b"\xff"))
    return out


def blocks_needed(size: int) -> int:
    return -(-size // BLOCK_DATA)


def read_files(blocks: list[bytes]) -> dict[tuple[int, int], bytes]:
    """{(type, id): file bytes} from blocks in any order (free blocks skipped); a chain with a gap is refused."""
    chains: dict[tuple[int, int], list] = {}
    for b in blocks:
        h = BlockHeader.read(b)
        if h.type == FREE:
            continue
        chains.setdefault((h.type, h.id), []).append((h.seq, b[4:4 + h.nbytes]))
    out = {}
    for key, ch in chains.items():
        ch.sort(key=lambda c: c[0])
        if [s for s, _ in ch] != list(range(len(ch))):
            raise SR18FileError(f"file {key}: sequence numbers {[s for s, _ in ch]} are not 0..n-1")
        out[key] = b"".join(d for _, d in ch)
    return out


def check_image(blocks: list[bytes], fs_blocks: int = FS_BLOCKS) -> list[str]:
    """Everything the mount would free in these blocks, as text; [] when it would keep them all."""
    out = []
    if len(blocks) > fs_blocks:
        out.append(f"{len(blocks)} blocks, the filesystem holds {fs_blocks}")
    chains: dict[tuple[int, int], list] = {}
    for n, b in enumerate(blocks):
        if len(b) != BLOCK:
            out.append(f"block {n}: {len(b)} bytes")
            continue
        h = BlockHeader.read(b)
        if h.type == FREE:
            continue
        out += [f"block {n}: {p}" for p in h.problems(fs_blocks)]
        chains.setdefault((h.type, h.id), []).append(h)
    for (t, i), hs in chains.items():
        hs.sort(key=lambda h: h.seq)
        if [h.seq for h in hs] != list(range(len(hs))):
            out.append(f"type {t} id {i}: sequence {[h.seq for h in hs]}")
        if any(h.nbytes != BLOCK_DATA for h in hs[:-1]):
            out.append(f"type {t} id {i}: a block before the last is not full")
    try:
        for (t, i), f in read_files(blocks).items():
            if not checksum_ok(f):
                out.append(f"type {t} id {i}: bytes don't sum to 0xFF")
    except SR18FileError as e:
        out.append(str(e))
    return out


def capture_files(blob: bytes) -> dict[tuple[int, int], bytes]:
    """The files of the last dump in a capture that holds any (a dump of a unit with nothing saved holds none)."""
    for dump in reversed(split_dumps(split_messages(blob))):
        fs = read_files(dump_blocks(dump))
        if fs:
            return fs
    raise SR18FileError("no dump in this capture holds any file (nothing was saved on the unit)")


# ---- the setup (type 1, id 0): setupfile.c --------------------------------------------------------------------
SETUP_LEN = 128
LAYERS = ("drums", "perc", "bass")
# stored offset -> name (the setup's fields, read from the firmware's save/load code).
SETUP_FIELDS = {0x00: "format", 0x01: "midi.clock_in", 0x02: "midi.clock_out", 0x03: "midi.thru",
                0x04: "midi.pgm_change", 0x49: "record.quantize", 0x4A: "record.swing", 0x4B: "record.click",
                0x4C: "record.click_vol", 0x4D: "record.velocity", 0x4E: "record.gate", 0x53: "panel.backlight",
                0x54: "panel.leds", 0x55: "battery.low_warning", 0x56: "tempo.mode", 0x57: "kit.set_mode"}
for _b, _name in enumerate(LAYERS):
    _o = 0x09 + 20 * _b
    SETUP_FIELDS.update({_o: f"{_name}.channel", _o + 1: f"{_name}.in", _o + 2: f"{_name}.out",
                         _o + 3: f"{_name}.note_map"})
    SETUP_FIELDS.update({_o + 8 + p: f"{_name}.pad{p + 1}_note" for p in range(12)})
for _p in range(12):
    SETUP_FIELDS[0x68 + 2 * _p] = f"pattern_play.pad{_p + 1}"
    SETUP_FIELDS[0x69 + 2 * _p] = f"pattern_play.pad{_p + 1}_flags"
SETUP_OFFSET = {v: k for k, v in SETUP_FIELDS.items()}
DRUM_PAD_NOTES = (36, 38, 37, 42, 44, 46, 48, 47, 41, 49, 51, 53)    # factory drums pad map (pads 1-12)
PERC_PAD_NOTES = (60, 61, 63, 64, 62, 75, 67, 68, 65, 66, 69, 80)    # factory perc pad map
# What SetupDefaults (runtime 0xF4EE) writes: every value equals the factory-reset unit's dump (15 Dec 2026), but for
# the three OUTs, which Jonno had turned on before that save. LO BATT 70 is not set by SetupDefaults.
FACTORY = {"format": 1, "midi.clock_in": 0, "midi.clock_out": 0, "midi.thru": 0, "midi.pgm_change": 0,
           "drums.channel": 10, "perc.channel": 10, "bass.channel": 1, "drums.in": 1, "perc.in": 1, "bass.in": 1,
           "drums.out": 0, "perc.out": 0, "bass.out": 0, "record.quantize": 5, "record.swing": 0, "record.click": 1,
           "record.click_vol": 70, "record.velocity": 1, "record.gate": 80, "panel.backlight": 10, "panel.leds": 1,
           "battery.low_warning": 70, "tempo.mode": 0, "kit.set_mode": 1}
FACTORY.update({f"drums.pad{p + 1}_note": n for p, n in enumerate(DRUM_PAD_NOTES)})
FACTORY.update({f"perc.pad{p + 1}_note": n for p, n in enumerate(PERC_PAD_NOTES)})
FACTORY.update({f"pattern_play.pad{p + 1}": p for p in range(12)})
FACTORY.update({f"pattern_play.pad{p + 1}_flags": 1 for p in range(12)})    # pad k -> preset pattern k, part A


def setup_file(values: dict[str, int] | None = None) -> bytes:
    """The setup file (129 bytes, checksum included): FACTORY, then `values` over it by field name."""
    v = {**FACTORY, **(values or {})}
    body = bytearray(SETUP_LEN)
    for name, x in v.items():
        if name not in SETUP_OFFSET:
            raise SR18FileError(f"unknown setup field {name}")
        body[SETUP_OFFSET[name]] = x
    return with_checksum(body)


def read_setup(f: bytes) -> dict[str, int]:
    if len(f) != SETUP_LEN + 1 or f[0] != 1:
        raise SR18FileError("not a setup file (129 bytes, format 1)")
    return {name: f[o] for o, name in SETUP_FIELDS.items()}


# ---- patterns (type 2): pattfile.c, write 0x83B2, read 0x7F7C -------------------------------------------------
VARIANTS = ("A", "A fill", "B", "B fill")       # pattcursor.c (0x7364): v = fill + 2 * part B
DRUMS, PERC, BASSLAYER = 0, 1, 2                # track = 4 * layer + variant


@dataclass(frozen=True)
class Note:
    t: int                  # ticks from the pattern's start, 96 per quarter
    pad: int                # drums and perc: pad index 0-11; bass: a MIDI note
    vel: int                # 1-127
    length: int             # ticks


@dataclass(frozen=True)
class Bend:                 # the bass track only
    t: int
    value: int              # signed 16-bit


@dataclass(frozen=True)
class Note0:                # a note with no length: read by V1.02, never written
    t: int
    pad: int
    vel: int


def preset(n: int) -> int:
    """A P6 program reference to preset number n (bit 15 set)."""
    return 0x8000 | n


@dataclass
class Pattern:
    name: str = ""
    beats: int = 4                       # beats per bar
    unit: int = 4                        # beat unit: 4, 8 or 16
    bars: int = 2
    tempo: int = 120
    kit: int = preset(0)                 # bit 15 = preset, bits 0-14 = number
    bass: int = preset(0)
    transpose: int = 0                   # signed, -12..+12
    tracks: list = field(default_factory=lambda: [[] for _ in range(12)])
    reserved: bytes = bytes(15)          # bytes 6-9 and 23-33, zero as the unit writes them

    @property
    def ticks(self) -> int:
        return self.beats * TICKS_PER_QUARTER * 4 * self.bars // self.unit

    def track(self, layer: int, variant: int = 0) -> list:
        return self.tracks[4 * layer + variant]

    def problems(self) -> list[str]:
        """What the unit asserts or refuses: length, events inside it in time order, velocities, tags."""
        out = []
        if self.unit not in (4, 8, 16) or not 1 <= self.ticks <= MAX_PATTERN_TICKS:
            out.append(f"length {self.ticks} ticks ({self.beats}/{self.unit} x {self.bars})")
        if len(self.name.encode("latin-1")) > 8:
            out.append(f"name {self.name!r} longer than 8")
        for i, ev in enumerate(self.tracks):
            where = f"{LAYERS[i // 4]} {VARIANTS[i % 4]}"
            if [e.t for e in ev] != sorted(e.t for e in ev):
                out.append(f"{where}: events out of time order")
            for e in ev:
                if not 0 <= e.t < self.ticks:
                    out.append(f"{where}: event at {e.t}, outside 0..{self.ticks - 1}")
                if isinstance(e, Bend) and i // 4 != BASSLAYER:
                    out.append(f"{where}: a bend off the bass track")
                if isinstance(e, (Note, Note0)) and not 1 <= e.vel <= 127:
                    out.append(f"{where}: velocity {e.vel}")
                if isinstance(e, (Note, Note0)) and i // 4 != BASSLAYER and not 0 <= e.pad < 12:
                    out.append(f"{where}: pad {e.pad}")
                if isinstance(e, Note) and not 1 <= e.length <= 0xFFFF:
                    out.append(f"{where}: length {e.length}")
        return out

    def file(self) -> bytes:
        """The pattern file, checksum included."""
        out = bytearray([1, self.beats, self.unit, self.bars])
        out += self.tempo.to_bytes(2, "little") + self.reserved[:4] + self.name.encode("latin-1").ljust(8, b"\0")
        out += self.kit.to_bytes(2, "little") + self.bass.to_bytes(2, "little")
        out += bytes([self.transpose & 0xFF]) + self.reserved[4:]
        for ev in self.tracks:
            out += len(ev).to_bytes(2, "little")
            for e in ev:
                if isinstance(e, Note):
                    out += (e.t << 2 | 1).to_bytes(2, "little") + bytes([e.pad, e.vel]) + e.length.to_bytes(2, "little")
                elif isinstance(e, Bend):
                    out += (e.t << 2 | 2).to_bytes(2, "little") + (e.value & 0xFFFF).to_bytes(2, "little")
                else:
                    out += (e.t << 2).to_bytes(2, "little") + bytes([e.pad, e.vel])
        return with_checksum(out)

    @classmethod
    def read(cls, f: bytes) -> Pattern:
        if f[0] != 1:
            raise SR18FileError(f"pattern format {f[0]}: the reader takes only 1")
        p = cls(_text(f[10:18]), f[1], f[2], f[3], _u16(f, 4), _u16(f, 18), _u16(f, 20), _s8(f[22]),
                [], bytes(f[6:10]) + bytes(f[23:34]))
        pos = 34
        for _ in range(12):
            n, pos = _u16(f, pos), pos + 2
            ev: list = []
            for _ in range(n):
                w = _u16(f, pos)
                tag, t = w & 3, w >> 2
                if tag == 1:
                    ev.append(Note(t, f[pos + 2], f[pos + 3], _u16(f, pos + 4)))
                    pos += 6
                elif tag == 2:
                    ev.append(Bend(t, _s16(_u16(f, pos + 2))))
                    pos += 4
                elif tag == 0:
                    ev.append(Note0(t, f[pos + 2], f[pos + 3]))
                    pos += 4
                else:
                    raise SR18FileError(f"event tag 3 at byte {pos}: the firmware rejects the file")
            p.tracks.append(ev)
        if pos != len(f) - 1:
            raise SR18FileError(f"pattern ends at byte {pos}, the file has {len(f) - 1} before its checksum")
        return p


# ---- songs (type 3): songfile.c, write 0x11042, read 0x112B0 --------------------------------------------------
@dataclass(frozen=True)
class Step:
    pattern: int                # 0-99 user, 0-124 preset
    b: bool = False             # part B (else A)
    preset: bool = False        # a preset pattern (else user)
    fill: int = 0               # ticks from the step's start where its fill begins; 0 = no fill (G1)


@dataclass(frozen=True)
class TempoChange:
    step: int                   # the step index
    beat: int                   # the beat within that step
    bpm: int                    # 30-300 (bits 0-8 of its word)
    high: int = 0               # bits 9-15 of the word, zero as written


@dataclass
class Song:
    name: str = ""
    tempo: int = 120            # BPM, one byte (a song above 255 would not survive a save)
    steps: list = field(default_factory=list)
    tempos: list = field(default_factory=list)
    reserved: bytes = bytes(13)

    def problems(self) -> list[str]:
        out = []
        if not 30 <= self.tempo <= 255:
            out.append(f"tempo {self.tempo}")
        if len(self.steps) > MAX_SONG_STEPS:
            out.append(f"{len(self.steps)} steps, at most {MAX_SONG_STEPS}")
        for s in self.steps:
            if not 0 <= s.pattern <= (124 if s.preset else 99) or not 0 <= s.fill < 1 << 14:
                out.append(f"step {s}")
        for c in self.tempos:
            if not 30 <= c.bpm <= 300 or not 0 <= c.step < len(self.steps) or not 0 <= c.beat <= 255:
                out.append(f"tempo change {c}")
        return out

    def file(self) -> bytes:
        out = bytearray([1]) + self.name.encode("latin-1").ljust(8, b"\0") + bytes([self.tempo]) + self.reserved
        out += len(self.steps).to_bytes(2, "little")
        for s in self.steps:
            out += (s.fill | int(s.b) << 14 | int(s.preset) << 15).to_bytes(2, "little") + bytes([s.pattern])
        out += len(self.tempos).to_bytes(2, "little")
        for c in self.tempos:
            out += bytes([c.step, c.beat]) + (c.bpm | c.high << 9).to_bytes(2, "little")
        return with_checksum(out)

    @classmethod
    def read(cls, f: bytes) -> Song:
        s = cls(_text(f[1:9]), f[9], [], [], bytes(f[10:23]))
        n, pos = _u16(f, 23), 25
        for _ in range(n):
            w = _u16(f, pos)
            s.steps.append(Step(f[pos + 2], bool(w >> 14 & 1), bool(w >> 15), w & 0x3FFF))
            pos += 3
        n, pos = _u16(f, pos), pos + 2
        for _ in range(n):
            w = _u16(f, pos + 2)
            s.tempos.append(TempoChange(f[pos], f[pos + 1], w & 0x1FF, w >> 9))
            pos += 4
        if pos != len(f) - 1:
            raise SR18FileError(f"song ends at byte {pos}, the file has {len(f) - 1} before its checksum")
        return s


# ---- drum kits (type 4) and bass programs (type 5): programfile.c, write 0xACF4, read 0xAF6A -----------------
@dataclass(frozen=True)
class Pad:
    sound: bytes                # 8 bytes, the sound's name (PROGRAM_SOUND)
    level: int                  # 0-99
    aux: int                    # output: 0 Main, 1 Aux
    pan: int                    # 0-100, 50 centre
    eq: int                     # EQ/comp on
    fx: int                     # reverb send 0-99
    assign: int                 # 0 SINGLE, 1 MULTI, 2-9 GROUP1-8
    tune: int                   # signed semitones
    filter: int
    decay: int
    attack: int | None = None   # bass programs only
    release: int | None = None

    @property
    def name(self) -> str:
        return _text(self.sound)


@dataclass
class Program:
    """A user Drum Set's drum kit (24 pads x 14 bytes: 12 drums then 12 perc) or bass program (1 pad x 16)."""
    name: str
    pads: list
    format: int = 3
    b1: int = 0
    npads_byte: int = 24
    rec: int = 14
    eq: int = 0                 # EQ/compressor preset, 0 off
    reverb: int = 0             # reverb type, 0 off
    level_a: int = 99
    level_b: int = 99

    def file(self) -> bytes:
        out = bytearray([self.format, self.b1, self.npads_byte, self.rec, self.eq, self.reverb, self.level_a,
                         self.level_b]) + self.name.encode("latin-1").ljust(8, b"\0")
        for p in self.pads:
            w = p.fx | p.assign << 7 | (p.tune & 0x1F) << 11
            out += p.sound + bytes([p.level | p.aux << 7, p.pan | p.eq << 7]) + w.to_bytes(2, "little")
            out += bytes([p.filter, p.decay])
            if self.rec == 16:
                out += bytes([p.attack, p.release])
        return with_checksum(out)

    @classmethod
    def read(cls, f: bytes) -> Program:
        n, rec = f[2] & 0x3F, f[3]
        pads, pos = [], 16
        for _ in range(n):
            r = f[pos:pos + rec]
            w = _u16(r, 10)
            tune = w >> 11
            pads.append(Pad(bytes(r[0:8]), r[8] & 0x7F, r[8] >> 7, r[9] & 0x7F, r[9] >> 7, w & 0x7F, w >> 7 & 0xF,
                            tune - 32 if tune & 0x10 else tune, r[12], r[13],
                            *((r[14], r[15]) if rec == 16 else ())))
            pos += rec
        if pos != len(f) - 1:
            raise SR18FileError(f"program ends at byte {pos}, the file has {len(f) - 1} before its checksum")
        return cls(_text(f[8:16]), pads, f[0], f[1], f[2], rec, f[4], f[5], f[6], f[7])


def decode(ftype: int, f: bytes):
    """A file by its type: a setup dict, Pattern, Song or Program."""
    return {SETUP: read_setup, PATTERN: Pattern.read, SONG: Song.read, KIT: Program.read, BASS: Program.read}[ftype](f)


def encode(ftype: int, obj) -> bytes:
    """The inverse of decode."""
    return setup_file(obj) if ftype == SETUP else obj.file()


# ---- small helpers -----------------------------------------------------------------------------------------------
def _u16(b, o: int) -> int:
    return b[o] | b[o + 1] << 8


def _s8(v: int) -> int:
    return v - 256 if v > 127 else v


def _s16(v: int) -> int:
    return v - 65536 if v > 32767 else v


def _text(b) -> str:
    return bytes(b).split(b"\0")[0].decode("latin-1")
