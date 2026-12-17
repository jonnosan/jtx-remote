"""Sound library for the E6400: list the presets in bank sources (.E4B files, EMU3 CD/disk images such as ripped
E-mu library CD-ROMs or the SCSIknife's image) and name one to copy into a song bank.

A preset is named as SOURCE#PRESET for a bank file, or SOURCE#FOLDER/BANK#PRESET for a disk image (FOLDER and BANK
are numbers as `jtx e64lib` lists them), e.g. `CD7.iso#0/12#3` or `EuroDRM.E4B#5`.
"""

from __future__ import annotations

import lzma
from dataclasses import dataclass
from pathlib import Path

from . import FormatError, e4b, emu3


class LibraryError(FormatError):
    pass


@dataclass
class BankRef:
    source: Path
    folder: int | None        # disk images: folder index and bank number; bank files: None
    bank: int | None
    name: str
    data: bytes


def read_file(path: Path) -> bytes:
    data = path.read_bytes()
    return lzma.decompress(data) if path.suffix.lower() == ".xz" else data


def banks(source: Path):
    """Every bank in a source (a bank file, a disk image, or a folder of either)."""
    source = Path(source)
    if source.is_dir():
        for p in sorted(source.iterdir()):
            if p.suffix.lower() in (".e4b", ".xz", ".iso", ".hda", ".img"):
                yield from banks(p)
        return
    with open(source, "rb") as f:
        head = f.read(4)
    if head == b"EMU3":
        with emu3.Disk(source, readonly=True) as d:
            for fo in d.folders():
                for e in d.banks(fo):
                    yield BankRef(source, fo.index, e.number, e.name, d.read_bank(e))
    else:
        data = read_file(source)
        if data[:4] != b"FORM":
            raise LibraryError(f"{source}: not a bank or an EMU3 disk image")
        yield BankRef(source, None, None, source.name, data)


def presets(ref: BankRef):
    """(number, name, voices, zones, sample bytes) for each preset in a bank."""
    chunks, _ = e4b.read_chunks(ref.data)
    sizes = {c.index: len(c.body) for c in chunks if c.tag == b"E3S1"}
    for c in chunks:
        if c.tag != b"E4P1":
            continue
        info = e4b.preset_info(c.body)
        used = e4b.preset_refs(c.body)[0]
        yield (c.index, info["name"], len(info["voices"]), sum(len(v["zones"]) for v in info["voices"]),
               sum(sizes.get(s, 0) for s in used))


def resolve(spec: str) -> tuple[bytes, int, str]:
    """SOURCE#PRESET or SOURCE#FOLDER/BANK#PRESET -> (bank data, preset number, a description)."""
    parts = spec.split("#")
    path = Path(parts[0]).expanduser()
    if not path.exists():
        raise LibraryError(f"{path}: not found")
    try:
        if len(parts) == 2:
            refs = list(banks(path))
            if len(refs) != 1 or refs[0].folder is not None:
                raise LibraryError(f"{spec}: {path} holds several banks; say which: SOURCE#FOLDER/BANK#PRESET")
            ref, number = refs[0], int(parts[1])
        elif len(parts) == 3:
            folder, bank = (int(x) for x in parts[1].split("/"))
            match = [r for r in banks(path) if r.folder == folder and r.bank == bank]
            if not match:
                raise LibraryError(f"{spec}: no bank {folder}/{bank} in {path}")
            ref, number = match[0], int(parts[2])
        else:
            raise ValueError
    except ValueError:
        raise LibraryError(f"{spec}: expected SOURCE#PRESET or SOURCE#FOLDER/BANK#PRESET") from None
    return ref.data, number, f"{ref.name} preset {number}"
