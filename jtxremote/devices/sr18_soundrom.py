"""Decode the SR-18 factory sound ROM (the banked parallel NOR) from a byte reader.

A *reader* is any `read(flash_off, length) -> bytes` over the 32 MB NOR — a live `SR18.read_flash`, or a dump
directory (`DumpReader`). The resource directory (TOC) at flash `0x80000` indexes the factory **samples** (raw
PCM, named by an 8-hex-digit id), **sounds** (multisamples — the named, playable units built from samples),
patterns, songs and the drum-kit / bass **programs**. This decodes the sample/sound/kit hierarchy, each sample's
12-byte header (rate, length, loop) and its 128 KB-sector footprint. **Read-only** — it never writes the device.

Reverse-engineered from the firmware (`tables/tbl.c`); format write-up:
https://github.com/jonnosan/jtx-undocumented-midi-details/blob/main/sr18/sound-rom.md
"""
from __future__ import annotations

import pathlib
import struct
from dataclasses import dataclass

TOC_AT = 0x80000
SECTOR = 0x20000            # 128 KB NOR erase sector = the write granularity (live CFI: 256 x 128 KB = 32 MB)
BANK_BYTES = 0x100000       # 1 MB per bank
NUM_BANKS = 0x20
REC = 16                    # a table record: u32 offset, u32 length, char name[8]
HDR = 12                    # a sample's inline header

# Each table's TOC field is the absolute flash address of that table's self-relative offset word.
SAMPLES, MULTISAMPLES, PATTERNS, SONGS = 0x80084, 0x80054, 0x80064, 0x80094
PROGRAMS = {"aux": 0x80004, "bass": 0x80014, "drum": 0x80034}


@dataclass
class Sample:
    index: int
    id: str                 # the 8-hex-digit name (an internal key, not shown in the SR-18 UI)
    flash: int              # absolute NOR offset of the sample (its 12-byte header, then PCM)
    length: int             # record length = header + PCM bytes
    nsamples: int | None = None    # frame count (header; None until read)
    rate: int | None = None
    channels: int | None = None
    loop: int | None = None        # frame index, or None for no loop

    @property
    def seconds(self) -> float | None:
        return None if not (self.nsamples and self.rate) else self.nsamples / self.rate

    @property
    def sectors(self) -> range:
        return range(self.flash // SECTOR, (self.flash + self.length - 1) // SECTOR + 1)


@dataclass
class Sound:
    index: int
    name: str               # the user-visible name (AmbKik, Kick, …)
    sample_ids: list[str]


class DumpReader:
    """A reader over a directory of `bank_NN.bin` files (a full or partial dump). A bank `dump_rom` has not
    finished is read from its `bank_NN.part` (older dumps named it `bank_NN.bin.part`) as far as it goes; a whole
    `.bin` wins over a `.part` of the same bank."""

    def __init__(self, directory):
        d = pathlib.Path(directory)
        self.banks: dict[int, bytes] = {}
        for f in sorted(d.glob("bank_*.bin")):
            self.banks[int(f.stem.split("_")[1])] = f.read_bytes()
        for f in sorted(d.glob("bank_*.part")):            # bank_NN.part, and the older bank_NN.bin.part
            self.banks.setdefault(int(f.name.split("_")[1].split(".")[0]), f.read_bytes())
        if not self.banks:
            raise FileNotFoundError(f"no bank_NN.bin files in {d}")

    def read(self, off: int, n: int) -> bytes:
        out = bytearray()
        while n > 0:
            b, within = divmod(off, BANK_BYTES)
            if b not in self.banks or within >= len(self.banks[b]):
                raise EOFError(f"flash {off:#x} not in the dump (bank {b})")
            take = min(n, len(self.banks[b]) - within)
            out += self.banks[b][within:within + take]
            off += take
            n -= take
        return bytes(out)


def _name(raw: bytes) -> str:
    return raw.split(b"\x00")[0].decode("latin1", "replace")


class SoundRom:
    """Decode the sound ROM through a `read(off, n) -> bytes` reader. Methods read only what they need, so
    `samples()`/`sounds()` are cheap (the record blocks live in bank 0); `samples(detail=True)` and `sound_map()`
    read more (the per-sample headers and the keymaps)."""

    def __init__(self, read):
        self._read = read

    def _u32(self, off: int) -> int:
        return struct.unpack("<I", self._read(off, 4))[0]

    def _table_base(self, field: int) -> int:
        """A table's base = its TOC field address + the self-relative offset stored there."""
        return field + self._u32(field)

    def _records(self, field: int):
        """Yield (index, offset, length, name) for a table located by its TOC field."""
        base = self._table_base(field)
        count = self._u32(base)
        blob = self._read(base + 4, count * REC)
        for i in range(count):
            off, length = struct.unpack_from("<II", blob, i * REC)
            yield i, off, length, _name(blob[i * REC + 8:i * REC + 16])

    def counts(self) -> dict:
        """How many of each resource the TOC holds."""
        out = {}
        for key, field in (("samples", SAMPLES), ("sounds", MULTISAMPLES),
                           ("patterns", PATTERNS), ("songs", SONGS)):
            out[key] = self._u32(self._table_base(field))
        out["programs"] = sum(self._u32(self._table_base(f)) for f in PROGRAMS.values())
        return out

    def samples(self, detail: bool = False) -> list[Sample]:
        """Every raw sample. With `detail`, also read each 12-byte header (rate / frames / loop) — one small
        read per sample (free on a dump; ~500 peeks live)."""
        base = self._table_base(SAMPLES)
        out = []
        for i, off, length, name in self._records(SAMPLES):
            flash = base + 4 + off + i * REC
            s = Sample(index=i, id=name, flash=flash, length=length)
            if detail:
                h = self._read(flash, HDR)
                s.nsamples, s.rate = struct.unpack_from("<IH", h, 0)
                s.channels = h[6]
                loop = struct.unpack_from("<I", h, 8)[0]
                s.loop = None if loop == 0xFFFFFFFF else loop
            out.append(s)
        return out

    def sounds(self, with_samples: bool = True) -> list[Sound]:
        """Every sound (multisample). With `with_samples`, read each keymap and list the sample ids it uses."""
        sample_ids = {s.id for s in self.samples()} if with_samples else set()
        base = self._table_base(MULTISAMPLES)
        out = []
        for i, off, length, name in self._records(MULTISAMPLES):
            ids: list[str] = []
            if with_samples:
                desc = self._read(base + 4 + off + i * REC, 0x124)
                for z in range(16):                       # up to 16 zones of 18 bytes; zone[0:8] = sample id
                    sid = _name(desc[z * 18:z * 18 + 8])
                    if sid in sample_ids and sid not in ids:
                        ids.append(sid)
            out.append(Sound(index=i, name=name, sample_ids=ids))
        return out

    def keymaps(self) -> dict[str, int]:
        """sound name -> the absolute flash address of its keymap (the 0x124-byte MSAMPTBL descriptor: 16 zones of
        18 bytes, then the sound's own bytes; byte 290 is 0 for a fixed-pitch sound)."""
        base = self._table_base(MULTISAMPLES)
        return {name: base + 4 + off + i * REC for i, off, _, name in self._records(MULTISAMPLES)}

    def kits(self) -> dict[str, list[str]]:
        """program (kit / bass) name -> the sound names on its pads. Keyed `drum:Ambient`, `bass:ElecBas1`, …."""
        out: dict[str, list[str]] = {}
        for kind, field in PROGRAMS.items():
            base = self._table_base(field)
            for i, off, length, pname in self._records(field):
                body = self._read(base + 4 + off + i * REC, 0x1F8)
                npads = body[21]
                sounds: list[str] = []
                for k in range(min(npads, 24)):
                    nm = _name(body[24 + k * 20:24 + k * 20 + 8])
                    if nm and nm not in sounds:
                        sounds.append(nm)
                out[f"{kind}:{pname}"] = sounds
        return out

    def sample_pcm(self, sample: Sample) -> tuple[Sample, bytes]:
        """Read a sample's 12-byte header (filling `sample` in place) and its raw PCM bytes."""
        data = self._read(sample.flash, sample.length)
        nsamples, rate = struct.unpack_from("<IH", data, 0)
        sample.nsamples, sample.rate, sample.channels = nsamples, rate, data[6]
        loop = struct.unpack_from("<I", data, 8)[0]
        sample.loop = None if loop == 0xFFFFFFFF else loop
        pcm = data[HDR:HDR + nsamples * sample.channels * 2]
        return sample, pcm
