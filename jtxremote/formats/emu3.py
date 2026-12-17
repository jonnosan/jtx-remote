"""E-mu's EMU3 disk filesystem (E4 hard disks, SD-card images for the SCSIknife): format an image the way EOS 4.62
does, list it, and add or replace banks in place.

From the 4.62 code (format 0x26F4E, writers 0x2887E/0x28AA2/0x28B7C/0x28CCE/0x28E1C, checksum 0x285C2); the
geometry it computes matches mpc2emu's EOS 4.7-formatted 1 GB reference exactly. All on-disk numbers are
little-endian, 512-byte blocks:

  block 0      superblock: 'EMU3', u32 last block, u32 root start, u32 root blocks, u32 dir-content start,
               u32 dir-content blocks, u32 cluster-table start (2), u32 cluster-table blocks, u32 data start,
               u32 clusters, u8 cluster size code (cluster = 2^(15+n) bytes), u8 1, then 4.62's generic drive
               parameters (00 00 00 08, 0, 01 0D 00 00), checksum at 0x1FE (sum of the 255 u16 before it)
  block 1      u32 next free dir-content block
  cluster table  u16 per cluster: 0x8000 entry 0 and past the end, 0 free, next cluster, 0x7FFF last
  root         32-byte folder entries: name[16], 0, 0x40, u16 dir-content blocks[7] (-1 unused)
  dir content  32-byte bank entries: name[16], 0, bank number, u16 first cluster, clusters, blocks in the last
               cluster, bytes in the last block, type 0x81, 00 'E4B0'. Unused blocks are filled with 0x42.
  data         cluster n (from 1) at data start + (n - 1) x cluster blocks
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

from . import FormatError

BLOCK = 512
LAST = 0x7FFF
RESERVED = 0x8000
TYPE_BANK = 0x81
USED_TYPES = (0x80, 0x81, 0x83)


class DiskError(FormatError):
    pass


@dataclass
class Geometry:
    last_block: int
    root: int
    root_blocks: int
    dircon: int
    dircon_blocks: int
    fat: int
    fat_blocks: int
    data: int
    clusters: int
    cse: int

    @property
    def cluster_blocks(self) -> int:
        return 1 << (self.cse + 6)

    @property
    def cluster_bytes(self) -> int:
        return self.cluster_blocks * BLOCK


def geometry(total_blocks: int) -> Geometry:
    """4.62's format arithmetic (0x26F4E) for a disk of total_blocks (EOS works from the last block number)."""
    c = total_blocks - 1
    folders = min(0x70, max(0x10, (c // 2048 // 10 + 15) & ~15))
    root_blocks = folders >> 4
    cse = 1
    while (0x80 << (cse - 1)) * 0x700 < c:
        cse += 1
    cb = 2 << (cse - 1 + 6)
    clusters, rem = divmod(c, cb)
    rem -= root_blocks + 9
    if rem < 0:
        clusters -= 1
        rem += cb
    dircon_blocks = folders + int((clusters - folders) / 16) + 1      # C division (truncates)
    if rem + 8 - (clusters + 1) // 256 < dircon_blocks:
        clusters -= 1
    fat_blocks = clusters // 256 + 1
    root = 2 + fat_blocks
    dircon = root + root_blocks
    return Geometry(c, root, root_blocks, dircon, dircon_blocks, 2, fat_blocks, dircon + dircon_blocks, clusters, cse)


def name16(s: str) -> bytes:
    t = "".join(ch if 32 <= ord(ch) < 127 else "_" for ch in s)[:16]
    return t.ljust(16).encode("ascii")


def superblock(g: Geometry) -> bytes:
    b = bytearray(BLOCK)
    b[:4] = b"EMU3"
    struct.pack_into("<10I", b, 4, g.last_block, g.root, g.root_blocks, g.dircon, g.dircon_blocks, g.fat,
                     g.fat_blocks, g.data, g.clusters, 0)
    b[0x28], b[0x29] = g.cse, 1
    b[0x2A:0x36] = bytes([0, 0, 0, 8, 0, 0, 0, 0, 1, 0x0D, 0, 0])
    struct.pack_into("<H", b, 0x1FE, sum(struct.unpack("<255H", b[:0x1FE])) & 0xFFFF)
    return bytes(b)


@dataclass
class Entry:
    name: str
    number: int
    cluster: int
    clusters: int
    size: int
    block: int          # dir-content block it lives in
    slot: int


@dataclass
class Folder:
    name: str
    index: int          # root entry position
    blocks: list[int]   # dir-content blocks


class Disk:
    """An EMU3 image file, edited in place (only metadata and the bank's own clusters are written)."""

    def __init__(self, path: Path, readonly: bool = False):
        self.path = Path(path)
        self.f = open(self.path, "rb" if readonly else "r+b")  # noqa: SIM115  (closed in close())
        sb = self.read(0)
        try:
            if sb[:4] != b"EMU3":
                raise DiskError(f"{path}: not an EMU3 disk image")
            if struct.unpack("<H", sb[0x1FE:0x200])[0] != sum(struct.unpack("<255H", sb[:0x1FE])) & 0xFFFF:
                raise DiskError(f"{path}: bad superblock checksum")
        except DiskError:
            self.f.close()                  # not ours to keep open
            raise
        f = struct.unpack("<9I", sb[4:0x28])
        self.g = Geometry(f[0], f[1], f[2], f[3], f[4], f[5], f[6], f[7], f[8], sb[0x28])

    # -- blocks
    def read(self, block: int, n: int = 1) -> bytes:
        self.f.seek(block * BLOCK)
        return self.f.read(n * BLOCK).ljust(n * BLOCK, b"\0")

    def write(self, block: int, data: bytes) -> None:
        self.f.seek(block * BLOCK)
        self.f.write(data)

    def close(self) -> None:
        self.f.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- tables
    def fat(self) -> list[int]:
        return list(struct.unpack(f"<{self.g.fat_blocks * 256}H", self.read(self.g.fat, self.g.fat_blocks)))

    def write_fat(self, fat: list[int]) -> None:
        self.write(self.g.fat, struct.pack(f"<{len(fat)}H", *fat))

    def folders(self) -> list[Folder]:
        raw = self.read(self.g.root, self.g.root_blocks)
        out = []
        for i in range(len(raw) // 32):
            e = raw[32 * i:32 * i + 32]
            if e[0x11] in (0x40, 0x80) and e[0]:
                blocks = [b for b in struct.unpack("<7h", e[0x12:0x20]) if b >= 0]
                out.append(Folder(e[:16].split(b"\0")[0].decode("ascii", "replace").rstrip(), i, blocks))
        return out

    def banks(self, folder: Folder) -> list[Entry]:
        out = []
        for blk in folder.blocks:
            raw = self.read(blk)
            for s in range(16):
                e = raw[32 * s:32 * s + 32]
                if e[0x1A] in USED_TYPES:
                    cl, n, blks, brem = struct.unpack("<4H", e[0x12:0x1A])
                    size = (n - 1) * self.g.cluster_bytes + (blks - 1) * BLOCK + brem if n else 0
                    out.append(Entry(e[:16].decode("ascii", "replace").rstrip(), e[0x11], cl, n, size, blk, s))
        return sorted(out, key=lambda e: e.number)

    def read_bank(self, e: Entry) -> bytes:
        fat, cl, out = self.fat(), e.cluster, bytearray()
        while 0 < cl < LAST and len(out) < e.size:
            out += self.read(self.g.data + (cl - 1) * self.g.cluster_blocks, self.g.cluster_blocks)
            cl = fat[cl]
        return bytes(out[:e.size])

    # -- changes
    def _free_chain(self, fat: list[int], cl: int) -> None:
        while 0 < cl < LAST:
            nxt = fat[cl]
            fat[cl] = 0
            cl = nxt

    def _alloc(self, fat: list[int], n: int) -> list[int]:
        """n clusters, contiguous if there's a run (first fit), else any free ones."""
        free = [c for c in range(1, self.g.clusters + 1) if fat[c] == 0]
        if len(free) < n:
            raise DiskError(f"disk full: need {n} clusters, {len(free)} free")
        for i in range(len(free) - n + 1):
            if free[i + n - 1] - free[i] == n - 1:
                return free[i:i + n]
        return free[:n]

    def add_bank(self, folder: Folder, number: int, name: str, data: bytes) -> Entry:
        """Write a bank as `number` (0-99) in a folder, replacing any bank with that number."""
        if not 0 <= number <= 99:
            raise DiskError("bank numbers are 0-99")
        if data[:4] != b"FORM" or data[8:12] != b"E4B0":
            raise DiskError("not an E4 bank")
        fat = self.fat()
        old = [e for e in self.banks(folder) if e.number == number]
        for e in old:
            self._free_chain(fat, e.cluster)
        cb = self.g.cluster_bytes
        n = max(1, -(-len(data) // cb))
        chain = self._alloc(fat, n)
        for a, b in zip(chain, chain[1:] + [LAST]):
            fat[a] = b
        for i, c in enumerate(chain):
            part = data[i * cb:(i + 1) * cb]
            self.write(self.g.data + (c - 1) * self.g.cluster_blocks, part.ljust(-(-len(part) // BLOCK) * BLOCK, b"\0"))
        last = len(data) - (n - 1) * cb
        blks = -(-last // BLOCK)
        brem = last - (blks - 1) * BLOCK                  # 1..512, never 0 (mpc2emu's hard-won lesson)
        entry = (name16(name) + bytes([0, number]) + struct.pack("<4H", chain[0], n, blks, brem)
                 + bytes([TYPE_BANK, 0]) + b"E4B0")
        if old:
            blk, slot = old[0].block, old[0].slot
        else:
            blk, slot = self._free_slot(folder)
        raw = bytearray(self.read(blk))
        raw[32 * slot:32 * slot + 32] = entry
        self.write(blk, bytes(raw))
        self.write_fat(fat)
        self.f.flush()
        return Entry(name, number, chain[0], n, len(data), blk, slot)

    def _free_slot(self, folder: Folder) -> tuple[int, int]:
        for blk in folder.blocks:
            raw = self.read(blk)
            for s in range(16):
                if raw[32 * s + 0x1A] not in USED_TYPES:
                    return blk, s
        if len(folder.blocks) >= 7:
            raise DiskError(f"folder {folder.name!r} is full")
        nxt = struct.unpack("<I", self.read(1)[:4])[0]
        if nxt >= self.g.dircon + self.g.dircon_blocks:
            raise DiskError("no free directory blocks")
        folder.blocks.append(nxt)
        root = bytearray(self.read(self.g.root, self.g.root_blocks))
        o = 32 * folder.index
        struct.pack_into("<7h", root, o + 0x12, *(folder.blocks + [-1] * (7 - len(folder.blocks))))
        self.write(self.g.root, bytes(root))
        self.write(1, struct.pack("<I", nxt + 1).ljust(BLOCK, b"\0"))
        return nxt, 0

    def add_folder(self, name: str) -> Folder:
        """A new, empty folder (untested on the unit: entries like 4.62's own Default Folder)."""
        root = bytearray(self.read(self.g.root, self.g.root_blocks))
        used = {f.index for f in self.folders()}
        i = next((k for k in range(len(root) // 32) if k not in used), None)
        if i is None:
            raise DiskError("no room for another folder")
        root[32 * i:32 * i + 32] = name16(name) + bytes([0, 0x40]) + struct.pack("<7h", *[-1] * 7)
        self.write(self.g.root, bytes(root))
        self.f.flush()
        return Folder(name, i, [])

    def free_bytes(self) -> int:
        return sum(1 for c in self.fat()[1:self.g.clusters + 1] if c == 0) * self.g.cluster_bytes


def format_image(path: Path, size_bytes: int) -> Geometry:
    """A new image formatted as 4.62 formats a disk of that size (sparse: only the metadata is written)."""
    total = size_bytes // BLOCK
    g = geometry(total)
    with open(path, "wb") as f:
        f.truncate(total * BLOCK)
        f.seek(0)
        f.write(superblock(g))
        f.write(struct.pack("<I", g.dircon).ljust(BLOCK, b"\0"))
        fat = [0] * (g.fat_blocks * 256)
        fat[0] = RESERVED
        for i in range(g.clusters + 1, len(fat)):
            fat[i] = RESERVED
        f.seek(g.fat * BLOCK)
        f.write(struct.pack(f"<{len(fat)}H", *fat))
        root = bytearray(g.root_blocks * BLOCK)
        root[:16] = b"Default Folder".ljust(16, b"\0")
        root[0x11] = 0x40
        struct.pack_into("<7h", root, 0x12, *[-1] * 7)
        f.seek(g.root * BLOCK)
        f.write(bytes(root))
        f.seek(g.dircon * BLOCK)
        f.write(b"\x42" * (g.dircon_blocks * BLOCK))
    return g


def parse_size(s: str) -> int:
    s = s.strip().upper()
    mult = {"K": 1 << 10, "M": 1 << 20, "G": 1 << 30}.get(s[-1:], 1)
    return int(float(s.rstrip("KMGB") if mult > 1 else s) * mult)
