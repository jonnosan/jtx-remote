"""Emulator III / EIIIX / ESI-32 banks (the banks on E-mu's EIII-format library CDs): read presets and samples, and
write the samples out as WAVs for auditioning.

Layout (all little-endian), as documented by emu3bm (github.com/dagargo/emu3bm, GPL-3; read for the format, no code
taken) and checked against our library CDs (gear/e6400.md):

- 16-byte format tag ("EMULATOR THREE ", "EMULATOR 3X    " or "EMU SI-32 v3   "), 16-byte bank name.
- A table of preset offsets (THREE: at 0x6C, 100 presets; 3X/ESI: at 0x17CA, 256 presets), one more entry than
  presets: preset i exists when entries i and i+1 differ. A preset's file address is a fixed base plus its offset
  (THREE: 0x74A + offset - 0x1A6FE; 3X: 0x2B72 + offset).
- A table of sample offsets (THREE: at 0x204, 99 samples; 3X: at 0x1BD2, 999), zero = empty slot; sample n
  (1-based, as presets name them) is at the sample area's start + offset - 0x400000. The sample area starts one byte
  after the presets' end (the preset table's last entry, mapped like a preset address).
- A sample: a 92-byte header (16-byte name; start/end/loop points as byte offsets from the sample's own start, per
  channel; rate; options: loop 0x01, left 0x20, right 0x40), then 16-bit frames: left channel, then right.
- A preset: 16-byte name, 37 bytes of controls and velocity split points, a note-zone count, 88 bytes mapping keys
  A0-C8 (MIDI 21-108) to note zones (0xFF = none), then the note zones (4 bytes: options, primary and secondary
  zone), then the 48-byte zones (root key from A0, sample number, envelopes, filter, tuning...).
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field

from . import FormatError
from . import _notes as notes
from . import _wav as audio

FORMATS = {b"EMULATOR THREE ": "three", b"EMULATOR 3X    ": "3x", b"EMU SI-32 v3   ": "3x"}
LAYOUT = {
    #        preset table, max presets, preset base, sample table, max samples
    "three": (0x6C, 100, 0x74A - 0x1A6FE, 0x204, 99),
    "3x": (0x17CA, 256, 0x2B72, 0x1BD2, 999),
}
SAMPLE_OFFSET = 0x400000
SAMPLE_HEADER = 92  # including the name
PRESET_HEADER = 16 + 37 + 1 + 88
ZONE_SIZE = 48
KEY0 = 21  # the EIII's key 0 is A0 = MIDI 21
NOTE_NAMES = notes.SHARPS


class E3Error(FormatError):
    pass


def note_name(n: int) -> str:
    return notes.name(n)


def _name(b: bytes) -> str:
    return b.split(b"\0")[0].decode("latin-1").rstrip()


@dataclass
class Sample:
    number: int
    name: str
    rate: int
    channels: int
    loop: bool
    loop_start: int     # frames
    loop_end: int
    frames: bytes       # interleaved 16-bit little-endian

    @property
    def length(self) -> int:
        return len(self.frames) // (2 * self.channels)

    @property
    def seconds(self) -> float:
        return self.length / self.rate


@dataclass
class Zone:
    low: int            # MIDI key range
    high: int
    root: int           # MIDI root key
    sample: int
    tuning: int         # -64..64 = -100..+100 cents
    layer: str          # "pri" or "sec" (the preset's two velocity layers)


@dataclass
class Preset:
    number: int
    name: str
    zones: list[Zone] = field(default_factory=list)

    @property
    def samples(self) -> list[int]:
        return sorted({z.sample for z in self.zones})


@dataclass
class Bank:
    name: str
    format: str
    presets: list[Preset]
    samples: dict[int, Sample]


def is_e3(data: bytes) -> bool:
    return data[:15] in FORMATS


def read(data: bytes) -> Bank:
    kind = FORMATS.get(data[:15])
    if kind is None:
        raise E3Error("not an Emulator III bank")
    ptab, npre, pbase, stab, nsamp = LAYOUT[kind]
    poff = struct.unpack_from(f"<{npre + 1}I", data, ptab)
    soff = struct.unpack_from(f"<{nsamp + 1}I", data, stab)
    sample_area = pbase + poff[npre] + 1

    samples: dict[int, Sample] = {}
    for i in range(nsamp):
        if soff[i] == 0:
            continue
        a = sample_area + soff[i] - SAMPLE_OFFSET
        if not 0 <= a < len(data) - SAMPLE_HEADER:
            raise E3Error(f"sample {i + 1}: address {a:#x} outside the bank")
        name = _name(data[a:a + 16])
        (_hdr, st_l, st_r, end_l, end_r, ls_l, ls_r, le_l, le_r, rate, _prate, opts,
         _dl, _dr) = struct.unpack_from("<9I I H H 2I", data, a + 16)
        stereo = opts & 0x60 == 0x60
        left = bool(opts & 0x20) or not opts & 0x40
        # each channel's data starts at its own offset from the header: usually left at 92 then right, but some
        # banks store the right channel first (Vol. 1's Stereo Strings, Pop Ahs: left at 167348, right at 92)
        start, end, ls, le = (st_l, end_l, ls_l, le_l) if left else (st_r, end_r, ls_r, le_r)
        if start < SAMPLE_HEADER or (stereo and min(st_l, st_r) != SAMPLE_HEADER):
            raise E3Error(f"sample {i + 1} '{name}': unexpected start {start}")
        n = (end + 2 - start) // 2
        chans = [(st_l, end_l), (st_r, end_r)] if stereo else [(start, end)]
        parts = []
        for st, en in chans:
            m = min(n, (en + 2 - st) // 2)
            seg = data[a + st:a + st + 2 * m]
            if len(seg) < 2 * m:
                raise E3Error(f"sample {i + 1} '{name}': runs past the end of the bank")
            parts.append(seg)
        n = min(len(x) // 2 for x in parts)
        if stereo:
            import array
            l_, r_ = array.array("h", parts[0][:2 * n]), array.array("h", parts[1][:2 * n])
            inter = array.array("h", bytes(4 * n))
            inter[0::2], inter[1::2] = l_, r_
            raw = inter.tobytes()
        else:
            raw = parts[0][:2 * n]
        samples[i + 1] = Sample(i + 1, name, rate or 44100, 2 if stereo else 1, bool(opts & 0x01),
                                max(0, (ls - start) // 2), max(0, (le - start) // 2), raw)

    presets: list[Preset] = []
    for p in range(npre):
        if poff[p] == poff[p + 1]:
            continue
        a = pbase + poff[p]
        name = _name(data[a:a + 16])
        nz = data[a + 16 + 37]
        mapping = data[a + 16 + 38:a + 16 + 38 + 88]
        notes = a + PRESET_HEADER
        zones_at = notes + 4 * nz
        pr = Preset(p, name)
        # key -> (layer, zone index), then fold adjacent keys with the same zone into ranges
        runs: dict[tuple[str, int], list[int]] = {}
        for k, m in enumerate(mapping):
            if m == 0xFF or m >= nz:
                continue
            _ol, _om, pri, sec = data[notes + 4 * m:notes + 4 * m + 4]
            for layer, z in (("pri", pri), ("sec", sec)):
                if z != 0xFF:
                    runs.setdefault((layer, z), []).append(k + KEY0)
        for (layer, z), keys in sorted(runs.items(), key=lambda kv: (kv[1][0], kv[0][0])):
            za = zones_at + ZONE_SIZE * z
            root, slsb, smsb = data[za], data[za + 1], data[za + 2]
            tuning = struct.unpack_from("b", data, za + 41)[0]
            pr.zones.append(Zone(min(keys), max(keys), root + KEY0, ((smsb << 8) | slsb) & 0x3FFF, tuning, layer))
        presets.append(pr)
    return Bank(_name(data[16:32]), kind, presets, samples)


def name_root(name: str) -> int | None:
    """The key an E-mu sample's name ends in, as MIDI ("Trumpet F#4" -> 78: E-mu names middle C C3), else None."""
    m = re.search(r"(?<![A-Za-z])([A-G][#b]?-?\d)$", name.strip())
    n = notes.number(m[1], lower=False) if m else None
    return n + 12 if n is not None else None


def wav_bytes(s: Sample, root: int | None = None) -> bytes:
    """A 16-bit WAV with a smpl chunk (root key, and the loop if the sample loops). A sample no preset plays has no
    root of its own: it takes the key its name ends in, else it has no smpl chunk unless it loops (root 60 then;
    E-mu QA 14 Dec 2026, BACKLOG S17)."""
    loop = (s.loop_start, s.loop_end) if s.loop and s.loop_end > s.loop_start else None
    if root is None:
        root = name_root(s.name)
    smpl = audio.smpl_chunk(s.rate, root if root is not None else 60, 0, loop) if root is not None or loop else None
    return audio.wav_bytes(s.frames, s.rate, s.channels, 16, smpl=smpl)


def audition(bank: Bank, max_s: float = 4.0, gap_s: float = 0.4, rate: int = 44100) -> bytes:
    """One stereo WAV playing each sample of the bank in turn (at its own pitch, cut to max_s with a short fade),
    for listening through a bank quickly."""
    import array
    out = array.array("h")
    for n in sorted(bank.samples):
        s = bank.samples[n]
        a = array.array("h", s.frames)
        if s.channels == 1:
            st = array.array("h", bytes(4 * len(a)))
            st[0::2], st[1::2] = a, a
            a = st
        if s.rate != rate:  # nearest-sample resample; good enough to listen to
            frames = len(a) // 2
            m = int(frames * rate / s.rate)
            b = array.array("h", bytes(4 * m))
            for i in range(m):
                j = min(frames - 1, int(i * s.rate / rate))
                b[2 * i], b[2 * i + 1] = a[2 * j], a[2 * j + 1]
            a = b
        cut = min(len(a) // 2, int(max_s * rate))
        fade = min(cut, int(0.05 * rate))
        a = a[:2 * cut]
        for i in range(fade):
            g = i / fade
            k = cut - fade + i
            a[2 * k] = int(a[2 * k] * (1 - g))
            a[2 * k + 1] = int(a[2 * k + 1] * (1 - g))
        out.extend(a)
        out.extend(array.array("h", bytes(4 * int(gap_s * rate))))
    s = Sample(0, bank.name, rate, 2, False, 0, 0, out.tobytes())
    return wav_bytes(s, 60)


def roots(bank: Bank) -> dict[int, int]:
    """Each sample's root key, from the first zone that plays it."""
    r: dict[int, int] = {}
    for p in bank.presets:
        for z in p.zones:
            r.setdefault(z.sample, z.root)
    return r


def safe(name: str) -> str:
    keep = "".join(c if c.isalnum() or c in "+-_.#&" else "_" for c in name.strip())
    while "__" in keep:
        keep = keep.replace("__", "_")
    return keep.strip("_") or "unnamed"
