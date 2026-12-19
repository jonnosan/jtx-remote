"""Build and stream an SR-18 boot-loader *download* to rewrite one 128 KB sound-ROM sector from a dump — the
recovery path after a sound-ROM sector write goes wrong (a wedged monitor leaves a sector erased-but-not-rewritten,
and the unit then asserts at boot on the blank sample).

The boot loader (hold REC at power-on → "Download Ready") accepts the stock firmware-update `.syx`:

    per block:  192 image bytes  + load-address (u32 LE) + 5 zero pad + 0x05 marker + XOR checksum
    one SysEx per block:  F0 00 00 0E 2D 03  <block packed MSB-first, 7 bits per wire byte>  F7

What the loader does with it (disassembled from the updater, verified on the unit 19 Dec 2026):

* **Bank-aware.** The load address is a physical NOR byte offset; the loader derives the bank from it and sets
  the bank latch, so an address in a sound-ROM bank is written to that bank (not bank 0).
* **128 KB sector erase.** It erases the 128 KB sector whenever a block's address sits on a 128 KB boundary, so
  one block at the sector base erases the whole sector; the rest only program.
* **32-byte page program**, 0xFF-padding a short final page; each block's write length comes from the message.
* **Checksum-gated, and it HANGS on failure** ("download csum!") rather than writing a bad block. So every block
  must be exact, and two framing rules matter in practice:
  - a block larger than the stock 192 image bytes overflows the receive buffer → the loader counts **0k**;
  - a short final block whose 7-bit stream is zero-padded mis-decodes → **csum!**.
  Both are avoided by using only standard **192-byte** blocks.

192 does not divide 128 KB, so the final 192-byte block **overlaps** its neighbour to end exactly on the sector
boundary; the overlap reprograms identical bytes, which is idempotent on NOR. Recovery note (device-agnostic):
https://github.com/jonnosan/jtx-undocumented-midi-details/blob/main/sr18/boot-and-firmware.md

Offline and pure: `build_sector_download` reads a dump and returns `.syx` bytes. `stream_download` sends those
bytes to a unit already in Download Ready, paced to the 31250-baud line. Building touches no device.
"""
from __future__ import annotations

import hashlib
import pathlib
import struct

from .sr18_soundrom import SECTOR

HEADER = bytes([0x00, 0x00, 0x0E, 0x2D, 0x03])   # Alesis SysEx manufacturer id + the LD32 updater's format id
BLOCK = 192                                      # image bytes per block (the stock update's size; do not exceed)
_MIDI_BAUD = 31250


def _pack_bits(data: bytes) -> bytes:
    """MSB-first continuous 7-bit packing (the stock update's `.syx` body). A block is 192+11 = 203 bytes = 29x7,
    so it packs with no leftover bits."""
    out = bytearray()
    acc = nbits = 0
    for b in data:
        acc = (acc << 8) | b
        nbits += 8
        while nbits >= 7:
            nbits -= 7
            out.append((acc >> nbits) & 0x7F)
    if nbits:                                    # BLOCK=192 never leaves leftover bits; guard anyway
        raise ValueError("block does not pack to a whole number of 7-bit bytes")
    return bytes(out)


def _xor(data: bytes) -> int:
    """The block checksum: the full 8-bit XOR of every byte (it is packed into the 7-bit stream like any byte, so
    it is NOT masked to 7 bits — a 7-bit mask produces a wrong checksum and the loader hangs on 'download csum!')."""
    x = 0
    for b in data:
        x ^= b
    return x


def _encode_block(addr: int, data: bytes) -> bytes:
    if len(data) != BLOCK:
        raise ValueError(f"block data must be {BLOCK} bytes, got {len(data)}")
    block = bytearray(data) + struct.pack("<I", addr) + b"\x00\x00\x00\x00\x00" + b"\x05"
    block.append(_xor(block))
    return b"\xf0" + HEADER + _pack_bits(bytes(block)) + b"\xf7"


def _tile(sector_size: int = SECTOR, block: int = BLOCK) -> list[int]:
    """Offsets of standard `block`-byte blocks that cover [0, sector_size) with addresses block-aligned. The
    last block starts at sector_size-block (overlapping its neighbour) so it ends exactly on the boundary."""
    offs = list(range(0, sector_size - block, block))
    if offs[-1] + block != sector_size:          # cover the tail with one overlapping final block
        offs.append(sector_size - block)
    return offs


def build_sector_download(reader, sector_base: int) -> bytes:
    """`.syx` that rewrites the 128 KB sector at `sector_base` (a 128 KB-aligned physical NOR offset) with the
    bytes `reader(off, n)` returns for it. `reader` is any `read(flash_off, length) -> bytes` over the dump
    (`SoundRom`'s reader / `DumpReader`). Pure and offline."""
    if sector_base % SECTOR:
        raise ValueError(f"sector_base {sector_base:#x} is not {SECTOR:#x}-aligned")
    sect = reader(sector_base, SECTOR)
    if len(sect) != SECTOR:
        raise ValueError(f"reader returned {len(sect)} bytes for sector {sector_base:#x}, need {SECTOR}")
    out = bytearray()
    for off in _tile():
        out += _encode_block(sector_base + off, sect[off:off + BLOCK])
    return bytes(out)


def sector_base_of(flash_addr: int) -> int:
    """The 128 KB sector base containing a flash address."""
    return (flash_addr // SECTOR) * SECTOR


def split_messages(syx: bytes) -> list[bytes]:
    """Split a `.syx` into its F0…F7 messages (one per block)."""
    msgs, i = [], 0
    while i < len(syx):
        if syx[i] != 0xF0:
            raise ValueError(f"expected F0 at {i}")
        j = syx.index(0xF7, i)
        msgs.append(syx[i:j + 1])
        i = j + 1
    return msgs


def stream_download(port, syx: bytes, *, erase_wait: float = 4.0, progress=None) -> int:
    """Stream `syx` to a unit in Download Ready via `port.send(bytes)`, paced to the MIDI line so the interface is
    never outrun. The first block erases the 128 KB sector, so we wait `erase_wait` seconds before the rest.
    One-way: the loader sends nothing back and HANGS on any bad block, so a glitch stops it part-way (the sector
    is simply not fully rewritten — safe to power-cycle and re-run). Returns the number of messages sent."""
    import time

    msgs = split_messages(syx)
    port.send(msgs[0])
    time.sleep(erase_wait)
    for k, m in enumerate(msgs[1:], 1):
        port.send(m)
        time.sleep(len(m) * 10 / _MIDI_BAUD * 1.3 + 0.015)   # >= the block's line time, plus a little margin
        if progress and k % 100 == 0:
            progress(k, len(msgs))
    return len(msgs)


def verify_sha256sums(dump_dir) -> tuple[bool, str]:
    """If `dump_dir/SHA256SUMS` exists (standard `sha256␣␣name` lines), hash every listed file and check it.
    Returns (ok, note). (True, "no SHA256SUMS") when the file is absent — the caller decides whether to require
    it. (False, …) names the first bad or missing file."""
    d = pathlib.Path(dump_dir)
    sums = d / "SHA256SUMS"
    if not sums.exists():
        return True, "no SHA256SUMS present (dump integrity not checked)"
    n = 0
    for line in sums.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        want, _, name = line.partition("  ")
        name = name.strip() or want  # tolerate a single-space variant
        f = d / name
        if not f.exists():
            return False, f"SHA256SUMS lists {name} but it is missing"
        got = hashlib.sha256(f.read_bytes()).hexdigest()
        if got != want:
            return False, f"{name} hash mismatch (dump is corrupt or stale)"
        n += 1
    return True, f"SHA256SUMS: {n} file(s) verified"


def decode_block_data(msg: bytes) -> tuple[int, bytes]:
    """Inverse of `_encode_block` for one message → (load_addr, 192 image bytes). For tests/verification."""
    payload = msg[1 + len(HEADER):-1]            # between F0 HEADER … F7
    acc = nbits = 0
    raw = bytearray()
    for g in payload:
        acc = (acc << 7) | (g & 0x7F)
        nbits += 7
        while nbits >= 8:
            nbits -= 8
            raw.append((acc >> nbits) & 0xFF)
    data, addr = bytes(raw[:BLOCK]), struct.unpack("<I", raw[BLOCK:BLOCK + 4])[0]
    return addr, data
