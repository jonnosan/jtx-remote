"""E-mu E4 bank files (`.E4B`, EOS 4.x) for the E6400: read, write, and build presets from samples.

Layout from the EOS 4.62 code plus E-mu's own saved banks (see gear/e6400.md, "Bank chunks from the code"):

  'FORM' <u32 size> 'E4B0', then chunks 'tag' <u32 size> <u16 index> <body>, all big-endian, no padding.
  - size = file length - 12 (E-mu's convention; 4.62 walks chunks while offset < size and reads each by its own size).
  - E4Ma: channel map, 32 x 8 bytes {s16 preset (-1 none), u8 volume 0-127, s8 pan, s8 submix (-1 = preset's), 0,0,0}.
  - E4P1: preset (index = preset number 0-999). E3S1: sample (index = sample number, from 1). E4s1: sequence
    (index 0-49) = name[16] + a Standard MIDI File.
  - No TOC1: when one is present 4.62 trusts it and stops walking, so leaving it out is the simple choice.
  - No EMSt (master setup): 4.62 never reads it.

The default preset/voice below is what 4.62 creates for a new preset (0xE5886 / 0xE559C), byte-identical to the
"Untitled Preset" E-mu saved in GRUNGEFX.E4B.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from . import FormatError

if TYPE_CHECKING:
    import numpy as np


def _numpy():
    """numpy, loaded lazily. E4B sample data is int16 PCM and numpy is an optional extra
    (`pip install jtx-remote[samples]`), so the panel/monitor/firmware CLI keeps zero runtime dependencies."""
    try:
        import numpy as np
    except ModuleNotFoundError as e:   # pragma: no cover
        raise FormatError("reading or writing E4B sample data needs numpy; install `jtx-remote[samples]`") from e
    return np


HDR = 0x52                 # preset header
VOICE = 0x11C              # voice element without zones
ZONE = 22
SAMPLE_HDR = 0x5C

# Voice element offsets (from the parameter descriptors, reference/roms/eos-4.62/analysis/sysex-params.tsv).
V_ZONES, V_KEY, V_VEL, V_KIND = 0x02, 0x0C, 0x10, 0x18
V_ASSIGN, V_TRANSPOSE, V_COARSE, V_FINE = 0x19, 0x20, 0x21, 0x22
V_NON_TRANSPOSE, V_VOLUME, V_PAN, V_SUBMIX = 0x24, 0x34, 0x35, 0x36
V_VENV = 0x6C              # amp envelope: 6 x (rate 0-127, level 0-127): attack 1/2, decay 1/2, release 1/2
# Zone offsets
Z_KEY, Z_VEL, Z_SAMPLE, Z_FINE, Z_ROOT, Z_VOLUME, Z_PAN = 0, 4, 8, 10, 12, 13, 14

ASSIGN_GROUPS = (["Poly All", "Poly16 A", "Poly16 B"] + [f"Poly 8 {c}" for c in "ABCD"]
                 + [f"Poly 4 {c}" for c in "ABCD"] + [f"Poly 2 {c}" for c in "ABCD"]
                 + [f"Mono {c}" for c in "ABCDEFGHI"])
# Voice submix codes: 0 Main, 1-3 Sub 1-3. Read from the 4.62 output routing (0xFC2FE, 16 Dec 2026), which takes a
# channel's submix or, when that is negative, the voice's (+0x36), and sends 1-3 to Main when that Sub is disabled.
# Still to see on the unit (Preset Edit -> Submix).
SUBMIX = {"main": 0, "sub1": 1, "sub2": 2, "sub3": 3}

# Sample header flag byte (0x3A): bits 5-6 = channels (01 left/mono, 11 stereo), from the 4.62 writer (0xD8A8C)
# and integrity check (0x1217D6); 0x11 = forward loop on (as mpc2emu writes, hardware-tested on an E4XT).
FLAG_MONO, FLAG_STEREO, FLAG_LOOP = 0x20, 0x60, 0x11


class BankError(FormatError):
    pass


def name16(s: str) -> bytes:
    """16 printable ASCII characters, space-padded (EOS rejects NULs in sample names)."""
    t = "".join(c if 32 <= ord(c) < 127 else "_" for c in s)[:16]
    return t.ljust(16).encode("ascii")


# ---------------------------------------------------------------------------------------------- chunks

@dataclass
class Chunk:
    tag: bytes
    index: int
    body: bytes            # after the u16 index

    def pack(self) -> bytes:
        return self.tag + struct.pack(">IH", len(self.body) + 2, self.index) + self.body


def read_chunks(data: bytes) -> tuple[list[Chunk], int]:
    """All chunks of a bank, as the 4.62 loader walks them, plus the FORM size field."""
    if data[:4] != b"FORM" or data[8:12] != b"E4B0":
        raise BankError("not an E4B0 bank")
    form_size = struct.unpack(">I", data[4:8])[0]
    out, i = [], 12
    while i + 10 <= len(data):
        tag = data[i:i + 4]
        if not all(32 <= c < 127 for c in tag):
            break
        size, index = struct.unpack(">IH", data[i + 4:i + 10])
        out.append(Chunk(tag, index, data[i + 10:i + 8 + size]))
        i += 8 + size
    return out, form_size


def write_chunks(chunks: list[Chunk], form_size: int | None = None) -> bytes:
    body = b"".join(c.pack() for c in chunks)
    total = 12 + len(body)
    return b"FORM" + struct.pack(">I", total - 12 if form_size is None else form_size) + b"E4B0" + body


# ---------------------------------------------------------------------------------------------- samples

@dataclass
class Sample:
    name: str
    data: np.ndarray                     # int16, shape (n,) mono or (n, 2) stereo
    rate: int = 44100
    loop: tuple[int, int] | None = None  # (first frame, last frame), inclusive
    extra: bytes = b""                   # header bytes 0x10-0x13 and 0x3B-0x5B as read (kept for round trips)
    other_flags: int = 0                 # flag bits we don't know (E-mu's samples set 0x08; mpc2emu's don't)
    raw_header: bytes = b""              # as read; reused while the sample is unchanged, so banks round-trip
    _as_read: tuple = ()

    @property
    def frames(self) -> int:
        return len(self.data)

    def _key(self) -> tuple:
        return (self.name, self.rate, self.loop, self.data.shape)

    def pack(self) -> bytes:
        np = _numpy()
        x = np.asarray(self.data, dtype="<i2")
        stereo = x.ndim == 2
        if self.raw_header and self._as_read == self._key():
            return self.raw_header + (x.tobytes() if not stereo else x[:, 0].tobytes() + x[:, 1].tobytes())
        n = len(x)
        if n < 8:
            raise BankError(f"sample {self.name!r}: too short")
        nb = 2 * n
        start = [SAMPLE_HDR, SAMPLE_HDR + nb if stereo else 0]
        end = [SAMPLE_HDR + nb - 2, SAMPLE_HDR + 2 * nb - 2 if stereo else 0]
        ls, le = self.loop if self.loop else (0, n - 1)
        ls, le = max(ls, 2), min(le, n - 3)          # EOS: loop start >= start + 4 bytes, loop end <= end - 4
        loop_s = [SAMPLE_HDR + 2 * ls, SAMPLE_HDR + nb + 2 * ls if stereo else 0]
        loop_e = [SAMPLE_HDR + 2 * le, SAMPLE_HDR + nb + 2 * le if stereo else 0]
        flags = (FLAG_STEREO if stereo else FLAG_MONO) | (FLAG_LOOP if self.loop else 0) | self.other_flags
        pitch = round(768 * math.log2(self.rate / 44100))   # 1/64 semitones; EOS pitches from this, not the rate
        extra = self.extra or bytes(4 + 33)
        h = (name16(self.name) + extra[:4]
             + struct.pack("<8IIhB", start[0], start[1], end[0], end[1], loop_s[0], loop_s[1], loop_e[0], loop_e[1],
                           self.rate, pitch, flags) + extra[4:])
        assert len(h) == SAMPLE_HDR
        pcm = x.tobytes() if not stereo else x[:, 0].tobytes() + x[:, 1].tobytes()
        return h + pcm

    @classmethod
    def unpack(cls, body: bytes) -> Sample:
        h = body[:SAMPLE_HDR]
        name = h[:16].split(b"\0")[0].decode("ascii", "replace").rstrip()
        sl, sr, el, _er, lsl, _lsr, lel, _ler, rate, _pitch, flags = struct.unpack("<8IIhB", h[0x14:0x3B])
        stereo = (flags & 0x60) == 0x60
        n = (el - sl) // 2 + 1
        np = _numpy()
        left = np.frombuffer(body[sl:sl + 2 * n], dtype="<i2")
        data = np.stack([left, np.frombuffer(body[sr:sr + 2 * n], dtype="<i2")], axis=1) if stereo else left
        loop = ((lsl - sl) // 2, (lel - sl) // 2) if flags & 0x01 else None
        s = cls(name, data.copy(), rate, loop, extra=h[0x10:0x14] + h[0x3B:],
                other_flags=flags & ~(0x60 | FLAG_LOOP), raw_header=bytes(h))
        s._as_read = s._key()
        return s


# ---------------------------------------------------------------------------------------------- presets

def default_voice(zones: int = 1) -> bytearray:
    """4.62's new voice (0xE559C), with room for `zones` zones (each 4.62's default zone)."""
    v = bytearray(VOICE)
    for off, val in {0x05: 0x64, 0x0F: 0x7F, 0x13: 0x7F, 0x17: 0x7F, 0x31: 0x80, 0x3A: 0xFF,
                     0x6F: 0x7F, 0x71: 0x7E, 0x73: 0x7F, 0x74: 0x14, 0x78: 0x03, 0x7D: 0x7F, 0x7F: 0x7E,
                     0x81: 0x7F, 0x82: 0x14, 0x86: 0x03, 0x8B: 0x7F, 0x8D: 0x7E, 0x8F: 0x7F, 0x90: 0x14,
                     0x94: 0x03, 0x96: 0x40, 0x9C: 0x01, 0x9E: 0x40,
                     # the default patch cords (source, destination, amount, 0)
                     0xBC: 0x0C, 0xBD: 0x40, 0xBE: 0x1E, 0xC0: 0x10, 0xC1: 0x30, 0xC2: 0x08, 0xC4: 0x60,
                     0xC5: 0x30, 0xC8: 0x11, 0xC9: 0xAA, 0xCA: 0x10, 0xCC: 0x0C, 0xCD: 0x38, 0xD0: 0x50,
                     0xD1: 0x38, 0xD4: 0x08, 0xD5: 0x38, 0xD8: 0x16, 0xD9: 0x08, 0xDA: 0x7F}.items():
        v[off] = val
    v[V_ZONES] = zones
    for _ in range(zones):
        v += default_zone()
    struct.pack_into(">H", v, 0, len(v))
    return v


def default_zone() -> bytearray:
    z = bytearray(ZONE)
    z[3] = z[7] = 0x7F
    z[Z_ROOT] = 0x48
    return z


@dataclass
class Zone:
    sample: int                 # sample number (1-based, as in E3S1 indexes)
    key_lo: int = 0
    key_hi: int = 127
    root: int = 60
    vel_lo: int = 0
    vel_hi: int = 127
    volume: int = 0             # dB, -96..10
    pan: int = 0                # -64..63
    fine: int = 0


@dataclass
class Voice:
    zones: list[Zone]
    volume: int = 0             # dB
    pan: int = 0
    submix: int | None = None   # SUBMIX code; None = 4.62's default
    assign: str = "Poly All"    # ASSIGN_GROUPS; a Mono group makes its keys cut each other off (hi-hat choke)
    transpose: int = 0
    release: int | None = None  # amp envelope release rate 0-127 (None = 4.62's default, 20)
    non_transpose: bool = False

    def pack(self) -> bytes:
        if not self.zones:
            raise BankError("a voice needs at least one zone")
        v = default_voice(len(self.zones))
        v[V_KEY + 0], v[V_KEY + 3] = min(z.key_lo for z in self.zones), max(z.key_hi for z in self.zones)
        # the voice's velocity range must span its zones' (mpc2emu, §5.2), or velocity layers stack
        v[V_VEL + 0], v[V_VEL + 3] = min(z.vel_lo for z in self.zones), max(z.vel_hi for z in self.zones)
        v[V_ASSIGN] = ASSIGN_GROUPS.index(self.assign)
        v[V_TRANSPOSE] = self.transpose & 0xFF
        v[V_NON_TRANSPOSE] = int(self.non_transpose)
        v[V_VOLUME] = self.volume & 0xFF
        v[V_PAN] = self.pan & 0xFF
        if self.submix is not None:
            v[V_SUBMIX] = self.submix
        if self.release is not None:
            v[V_VENV + 8] = self.release
        for i, z in enumerate(self.zones):
            o = VOICE + i * ZONE
            v[o + Z_KEY:o + Z_KEY + 4] = bytes([z.key_lo, 0, 0, z.key_hi])
            v[o + Z_VEL:o + Z_VEL + 4] = bytes([z.vel_lo, 0, 0, z.vel_hi])
            struct.pack_into(">hh", v, o + Z_SAMPLE, z.sample, z.fine)
            v[o + Z_ROOT] = z.root
            v[o + Z_VOLUME] = max(-96, min(10, z.volume)) & 0xFF
            v[o + Z_PAN] = max(-64, min(63, z.pan)) & 0xFF
        return bytes(v)


@dataclass
class Preset:
    name: str
    voices: list[Voice] = field(default_factory=list)
    volume: int = 0             # dB, -96..10
    transpose: int = 0

    def pack(self) -> bytes:
        h = bytearray(HDR)
        h[:16] = name16(self.name)
        struct.pack_into(">HH", h, 0x10, HDR, len(self.voices))
        h[0x18], h[0x19], h[0x1A] = self.transpose & 0xFF, self.volume & 0xFF, 0x78
        h[0x27], h[0x29] = 4, 1
        h[0x32:0x36] = bytes([0x52, 0x23, 0x00, 0x7E])
        h[0x36:0x3A] = b"\xff" * 4
        return bytes(h) + b"".join(v.pack() for v in self.voices)


def preset_info(body: bytes) -> dict:
    """Name and voices/zones of an E4P1 body (enough to list a library bank)."""
    name = body[:16].split(b"\0")[0].decode("ascii", "replace").rstrip()
    first, count = struct.unpack(">HH", body[0x10:0x14])
    voices, o = [], first
    for _ in range(count):
        size, nz = struct.unpack(">H", body[o:o + 2])[0], body[o + V_ZONES]
        zones = [{"keys": (body[z], body[z + 3]), "vels": (body[z + 4], body[z + 7]),
                  "sample": struct.unpack(">h", body[z + Z_SAMPLE:z + Z_SAMPLE + 2])[0], "root": body[z + Z_ROOT]}
                 for z in (o + VOICE + k * ZONE for k in range(nz))]
        voices.append({"kind": "link" if body[o + V_KIND] == 1 else "voice", "zones": zones})
        o += size
    return {"name": name, "voices": voices}


# ---------------------------------------------------------------------------------------------- map and sequences

@dataclass
class Channel:
    preset: int = -1            # -1 = none: the channel only goes out of MIDI OUT
    volume: int = 127
    pan: int = 0
    submix: int = -1            # -1 = the preset's own routing


def pack_map(channels: dict[int, Channel]) -> bytes:
    """E4Ma body for MIDI channels 1-32 (missing ones: no preset)."""
    out = bytearray()
    for ch in range(1, 33):
        c = channels.get(ch, Channel())
        out += struct.pack(">hBbb3x", c.preset, c.volume, c.pan, c.submix)
    return bytes(out)


def sequence_body(name: str, smf: bytes) -> bytes:
    if smf[:4] != b"MThd":
        raise BankError("sequence data must be a Standard MIDI File")
    return name16(name) + smf


# ---------------------------------------------------------------------------------------------- whole banks

@dataclass
class Bank:
    presets: dict[int, Preset | bytes] = field(default_factory=dict)    # number -> preset (or a raw E4P1 body)
    samples: dict[int, Sample | bytes] = field(default_factory=dict)    # number (from 1) -> sample
    channels: dict[int, Channel] = field(default_factory=dict)
    sequences: dict[int, tuple[str, bytes]] = field(default_factory=dict)  # number 0-49 -> (name, SMF)

    def pack(self) -> bytes:
        if not self.presets:
            raise BankError("a bank needs at least one preset")
        if any(not 0 <= n <= 999 for n in self.presets) or any(not 1 <= n <= 999 for n in self.samples):
            raise BankError("preset numbers are 0-999, sample numbers 1-999")
        if any(not 0 <= n <= 49 for n in self.sequences):
            raise BankError("bank sequences are numbered 0-49")
        used = {z.sample for p in self.presets.values() if isinstance(p, Preset) for v in p.voices for z in v.zones}
        if missing := used - set(self.samples):
            raise BankError(f"zones use missing samples {sorted(missing)}")
        chunks = [Chunk(b"E4Ma", 0, pack_map(self.channels))]
        chunks += [Chunk(b"E4P1", n, p if isinstance(p, bytes) else p.pack()) for n, p in sorted(self.presets.items())]
        chunks += [Chunk(b"E3S1", n, s if isinstance(s, bytes) else s.pack()) for n, s in sorted(self.samples.items())]
        # Sequences last, as EOS writes its own banks: an E4s1 body (16 + the SMF) can be odd-length, and on a
        # floppy every sample's data must start at an even offset (BACKLOG E15, `floppy_images`).
        chunks += [Chunk(b"E4s1", n, sequence_body(*s)) for n, s in sorted(self.sequences.items())]
        return write_chunks(chunks)

    @classmethod
    def unpack(cls, data: bytes) -> Bank:
        """A bank's presets (raw bodies), samples, sequences and map; other chunks are skipped."""
        chunks, _ = read_chunks(data)
        b = cls()
        for c in chunks:
            if c.tag == b"E4P1":
                b.presets[c.index] = c.body
            elif c.tag == b"E3S1":
                b.samples[c.index] = Sample.unpack(c.body)
            elif c.tag == b"E4s1":
                b.sequences[c.index] = (c.body[:16].decode("ascii", "replace").rstrip(), c.body[16:])
            elif c.tag == b"E4Ma":
                for ch in range(32):
                    p, vol, pan, sub = struct.unpack(">hBbb", c.body[8 * ch:8 * ch + 5])
                    b.channels[ch + 1] = Channel(p, vol, pan, sub)
        return b


# ---------------------------------------------------------------------------------------------- EOS floppies

FLOPPY_BLOCKS = 2880                      # 1.44 MB: 80 tracks x 2 sides x 18 sectors of 512 bytes
FLOPPY_DATA = (FLOPPY_BLOCKS - 1) * 512   # bank bytes per disk: block 0 is the disk's header
FLOPPY_MAGIC = b"Emulator 4 Fdisk"


def _sample_runs(bank: bytes):
    """(first, n) for each `E3S1`'s PCM: its file offset (from the lowest start offset of the channels it holds,
    normally just after the 0x5C-byte header) and its length in bytes, rounded down to whole words."""
    if bank[:4] != b"FORM" or bank[8:12] not in (b"E4B0", b"E4Br"):
        raise BankError("not an E4B bank")
    i = 12
    while i + 10 <= len(bank):
        size = struct.unpack(">I", bank[i + 4:i + 8])[0]
        end = min(i + 8 + size, len(bank))
        if bank[i:i + 4] == b"E3S1" and size >= 2 + SAMPLE_HDR:
            h = i + 10
            sl, sr = struct.unpack("<II", bank[h + 0x14:h + 0x1C])
            chans = (bank[h + 0x3A] >> 5) & 3
            starts = [v for v, bit in ((sl, 1), (sr, 2)) if chans & bit and v >= SAMPLE_HDR]
            first = h + (min(starts) if starts else SAMPLE_HDR)
            yield first, (end - first) // 2 * 2
        i += 8 + size


def swap_sample_data(bank: bytes) -> bytes:
    """The bank with every `E3S1`'s 16-bit PCM byte-swapped (its own inverse): between disk order (little-endian:
    a SCSI disk, MIDI, `Bank.pack`) and floppy order (big-endian: **both** floppy formats, EOS's own raw EMU
    floppy and a DOS floppy's `.E4B`). Headers and every other chunk stay as they are."""
    out = bytearray(bank)
    for first, n in _sample_runs(bank):
        if n > 0:
            np = _numpy()
            a = np.frombuffer(bank, dtype=np.uint16, count=n // 2, offset=first)
            out[first:first + n] = a.byteswap().tobytes()
    return bytes(out)


def floppy_images(bank: bytes, name: str, kind: bytes = b"E4B0") -> list[bytes]:
    """A bank (disk order, as `Bank.pack` writes it) as EOS-format floppy images (raw 1,474,560-byte images, one
    bank spread over as many disks as it needs; EOS prompts "Insert Disk n of m"). Layout from the 4.62 floppy
    driver (0xBFBE6 header, 0xC01FE writes): block 0 = header {magic[16], name[16], u32 0 (a per-drive value,
    purpose unknown), u32 1, u32 disk number (from 1), u32 disk count, u32 size, type[4], u32 0, u32 blocks, u32 0,
    u32 0, u32 blocks}, big-endian; blocks 1-2879 = the next 1,474,048 bytes of the bank file with **its sample
    PCM big-endian**. Both facts verified on the E6400 17 Dec 2026 (BACKLOG E15, `gear/e6400.md`): EOS writes its
    own floppies big-endian, and its raw-floppy read shifts by a byte the whole sectors of a sample whose data
    starts at an **odd** file offset (0x10DF94 drops address bit 0); even offsets load exact. So a bank with any
    sample at an odd offset is refused (`Bank.pack` puts the odd-length sequences last for this). EOS writes
    stale buffer bytes after the 76-byte header; the reader copies only the header, so ours are zero."""
    odd = [first for first, _ in _sample_runs(bank) if first % 2]
    if odd:
        raise BankError(f"sample data at odd file offsets {odd[:4]}: EOS's floppy load would shift it a byte "
                        "(put E4s1 chunks after the samples)")
    bank = swap_sample_data(bank)
    blocks = (len(bank) + 511) // 512
    disks = max(1, (FLOPPY_BLOCKS + blocks - 2) // (FLOPPY_BLOCKS - 1))
    out = []
    for d in range(disks):
        head = (FLOPPY_MAGIC + name16(name) + struct.pack(">IIII", 0, 1, d + 1, disks)
                + struct.pack(">I", len(bank)) + kind + struct.pack(">IIIII", 0, blocks, 0, 0, blocks))
        assert len(head) == 0x4C
        data = bank[d * FLOPPY_DATA:(d + 1) * FLOPPY_DATA]
        img = head.ljust(512, b"\0") + data
        out.append(img.ljust(FLOPPY_BLOCKS * 512, b"\0"))
    return out


def read_floppies(images: list[bytes]) -> tuple[str, bytes]:
    """The bank name and file from a set of EOS floppy images (any order), the file in disk order: the floppy's
    big-endian sample PCM is swapped back (`floppy_images`; the E6400's own floppies are big-endian too)."""
    heads = {}
    for img in images:
        if img[:16] != FLOPPY_MAGIC:
            raise BankError("not an EOS bank floppy")
        disk, count, size = struct.unpack(">III", img[0x28:0x34])
        heads[disk] = (count, size, img)
    count, size, first = heads[1]
    if sorted(heads) != list(range(1, count + 1)):
        raise BankError(f"have disks {sorted(heads)} of {count}")
    data = b"".join(heads[d][2][512:] for d in range(1, count + 1))[:size]
    return first[0x10:0x20].decode("ascii", "replace").rstrip(), swap_sample_data(data)


# ---------------------------------------------------------------------------------------------- copying presets

def _elements(body: bytes):
    """(offset, size, kind, zones) for each element (voice or link) of an E4P1 body."""
    first, count = struct.unpack(">HH", body[0x10:0x14])
    o = first
    for _ in range(count):
        size = struct.unpack(">H", body[o:o + 2])[0]
        yield o, size, ("link" if body[o + V_KIND] == 1 else "voice"), body[o + V_ZONES]
        o += size


def preset_refs(body: bytes) -> tuple[set[int], set[int]]:
    """(sample numbers its zones use, preset numbers its links play). Sample 0 = none."""
    samples, links = set(), set()
    for o, _size, kind, nz in _elements(body):
        if kind == "link":
            links.add(struct.unpack(">H", body[o + 0x1C:o + 0x1E])[0])
        else:
            for k in range(nz):
                s = struct.unpack(">h", body[o + VOICE + k * ZONE + Z_SAMPLE:o + VOICE + k * ZONE + Z_SAMPLE + 2])[0]
                if s > 0:
                    samples.add(s)
    return samples, links


def remap_preset(body: bytes, samples: dict[int, int], presets: dict[int, int] | None = None,
                 name: str | None = None) -> bytes:
    """A copy of an E4P1 body with its zones' sample numbers and its links' preset numbers renumbered."""
    b = bytearray(body)
    for o, _size, kind, nz in _elements(body):
        if kind == "link":
            if presets:
                old = struct.unpack(">H", b[o + 0x1C:o + 0x1E])[0]
                struct.pack_into(">H", b, o + 0x1C, presets.get(old, old))
        else:
            for k in range(nz):
                z = o + VOICE + k * ZONE + Z_SAMPLE
                old = struct.unpack(">h", b[z:z + 2])[0]
                if old > 0:
                    struct.pack_into(">h", b, z, samples[old])
    if name is not None:
        b[:16] = name16(name)
    return bytes(b)


def extract_preset(bank: bytes, number: int) -> tuple[dict[int, bytes], dict[int, bytes]]:
    """A preset and everything it needs from a bank: {preset number: E4P1 body} (it plus any presets its links
    play, recursively) and {sample number: E3S1 body}, all as stored in the source bank."""
    chunks, _ = read_chunks(bank)
    presets = {c.index: c.body for c in chunks if c.tag in (b"E4P1",)}
    samples = {c.index: c.body for c in chunks if c.tag == b"E3S1"}
    if number not in presets:
        raise BankError(f"no preset {number} in this bank (have {sorted(presets)[:20]}...)")
    want, todo = {}, [number]
    while todo:
        n = todo.pop()
        if n in want:
            continue
        if n not in presets:
            raise BankError(f"preset {number} links to preset {n}, which isn't in the bank")
        want[n] = presets[n]
        todo += sorted(preset_refs(presets[n])[1])
    used = set().union(*(preset_refs(b)[0] for b in want.values()))
    if missing := used - set(samples):
        raise BankError(f"preset {number} uses samples {sorted(missing)} that aren't in the bank")
    return want, {s: samples[s] for s in sorted(used)}
