"""Build the SR-18 V2.07 monitor firmware from YOUR OWN stock 1.02 update file, and send a firmware update to a unit
in Download Ready (the boot loader; hold REC at power-on).

V2.07 is Alesis' app 1.02 with four edits: the monitor (ping / peek / poke / call over SysEx; 512 bytes over
expendable assert strings), the parser accepting command 0x08, the dispatcher hook that reaches it, and the
version string. Alesis' firmware is not ours to ship, so this holds only OUR bytes and a SHA-256 of the stock bytes
each edit replaces: `build_v207` checks the stock file edit by edit, applies them, re-encodes the update messages
that changed (their XOR recomputed) and requires the result to be byte for byte the V2.07 that was flashed and
documented (SHA-256 below). `apply_edits` is that build without the two whole-file checks, for any update file
(tests run it on a synthetic one). Reverse-engineered from the firmware; write-up:
https://github.com/jonnosan/jtx-undocumented-midi-details/blob/main/sr18/

The update file is the loader's format (`sr18_download`): SysEx type 0x03, each message one block of image bytes,
a 4-byte load address, a trailer and an XOR; 7-bit packed MSB first.
"""
from __future__ import annotations

import hashlib

from . import sr18_download as D

STOCK_SHA256 = "01ab6ea6a5001d3afa3959c51eccc6de570aaa6baa3f1110c3422dc606197429"   # ld32-app-1.02.syx (Alesis)
V207_SHA256 = "34f7b0349015a55680b8173fa92b26cb1d0a11cc14e4abb371537890addddb0a"    # stock + EDITS

# (what, image offset, SHA-256 of the stock bytes there, the new bytes as hex)
EDITS = [
    ('dispatcher hook (FUN_d368 -> JUMP.L monitor)', 0xd3b2, "b7b111308e77fae115b21145a6d6e54c7f530f1fc0598f13c0ef4dbb24cff7b6",
     "20e223c1"),
    ('parser: accept command 0x08', 0x13a8a, "b778ff3f6db96c2f9951ad2adb487c9e6fd438a1f3276dc60c1d1f00863ebaa9",
     "4060"),
    ('the V2.07 monitor (512 B over assert strings)', 0x3e338, "274f778b2a54d475dae328ae14f81b3c23030fd018792e095dcd3a9352a1d708",
     "0108061009e1a2d349e1000051004260110809104d3000e30c0009e1a8d349e10000510009e17ad349e10000510000e80400e30509320bac9fe40100070c11180f0c1e18170c40181f0c651800e3880080e17f0000e37c00073000e379006f2000e37e0080e1400000e3720020e1010000e36e0080e14d0000e36a0060204332106c00e3ac00203000e3b700283000e3670080e1410000e35b00043000e37b00053000e389002432050c4918269882c6e68100e34d0082c6e68082c6208100e34700fd67f22f4332106c00e38800203000e39300283024320660050c0c180098204f0198e14fe14e08564043209a8651fd67f42f00e3340080e1420000e32800043000e3480082c6ce8082c6388100e31f0015204332106c00e3610020300c32006001606100203000e31a0080e1430000e30e00043000e32e00012080e1f70000e30600a30501e800001000670109e19c5649e10100610027011000670180e1f000ffe3f5ff80e10000ffe3f1ff80e10000ffe3edff80e10e00ffe3e9ff80e12d00ffe3e5ff80e10800ffe3e1ff270110006701700530302f6082c6ce8082c63881ffe3d5ff3e4eff67070cf71330052701100067017005303082c6ce8082c63881ffe3c5ff3e4e82c6ce8082c63881ffe3beff30052701100000980198394f08560198714f08560198a94f08560198e14f0856100000980198394f08561000"),
    ('version string', 0x42af4, "a413936192432319623a4191f7d118c037d4a16afdc04b9632f6eed9e7931c4b",
     "56322e3037"),
]


TRAILER = D.TRAILER                          # a raw block's bytes after its image data: address 4, pad 5, 0x05, XOR


def identify(syx: bytes) -> str | None:
    """Which firmware file `syx` is, by SHA-256: "stock 1.02", "V2.07", or None. Those two are the only files
    `firmware-send` streams."""
    return {STOCK_SHA256: "stock 1.02", V207_SHA256: "V2.07"}.get(hashlib.sha256(syx).hexdigest())


def decode_message(msg: bytes) -> bytes:
    """One update message -> its raw block (image bytes, address, trailer, XOR), unpacked. Bits left over after the
    last whole byte are dropped."""
    payload = msg[1 + len(D.HEADER):-1]
    acc = nbits = 0
    raw = bytearray()
    for g in payload:
        acc = (acc << 7) | (g & 0x7F)
        nbits += 7
        while nbits >= 8:
            nbits -= 8
            raw.append((acc >> nbits) & 0xFF)
    return bytes(raw)


def encode_message(raw: bytes, length: int) -> bytes:
    """A raw block -> its message, packed MSB first (a short last group zero-filled on the right), which must come
    to the same `length` the original message had."""
    out = bytearray()
    acc = nbits = 0
    for b in raw:
        acc = (acc << 8) | b
        nbits += 8
        while nbits >= 7:
            nbits -= 7
            out.append((acc >> nbits) & 0x7F)
    if nbits:
        out.append((acc << (7 - nbits)) & 0x7F)
    msg = b"\xf0" + D.HEADER + bytes(out) + b"\xf7"
    if len(msg) != length:
        raise ValueError(f"re-encoded message is {len(msg)} bytes, the original {length}")
    return msg


_decode, _encode = decode_message, encode_message      # the names this module used first


def image_spans(raws) -> list[tuple[int, int]]:
    """(image offset, length) of each raw block's image data: the blocks laid end to end in file order (the load
    addresses are not consulted), each block's data being its raw bytes minus the `TRAILER`."""
    spans, off = [], 0
    for r in raws:
        n = len(r) - TRAILER
        spans.append((off, n))
        off += n
    return spans


def block_xor(raw: bytes) -> int:
    """The XOR a raw block ends with: every byte before it, XORed (full 8 bits)."""
    x = 0
    for b in raw[:-1]:
        x ^= b
    return x


def apply_edits(syx: bytes, edits=EDITS) -> bytes:
    """Apply `edits` [(what, image offset, SHA-256 of the bytes it replaces or None, new bytes as hex)] to an update
    file: each edit may span blocks; the stock bytes it replaces are checked against its SHA-256 (unless that is
    None); every block's XOR is recomputed; a block that changed is re-encoded to its original length and every
    other message is kept byte for byte. No whole-file check: `build_v207` adds those."""
    msgs = D.split_messages(syx)
    raws = [bytearray(decode_message(m)) for m in msgs]
    if any(len(r) <= TRAILER for r in raws):
        raise ValueError("short message")
    spans = image_spans(raws)
    for what, at, old_sha, new_hex in edits:
        new = bytes.fromhex(new_hex)
        old = bytearray()
        for k, (s, n) in enumerate(spans):
            lo, hi = max(at, s), min(at + len(new), s + n)
            if lo < hi:
                old += raws[k][lo - s:hi - s]
                raws[k][lo - s:hi - s] = new[lo - at:hi - at]
        if len(old) != len(new):
            raise ValueError(f"{what} at {at:#x}: runs past the end of the image")
        if old_sha is not None and hashlib.sha256(bytes(old)).hexdigest() != old_sha:
            raise ValueError(f"{what} at {at:#x}: the stock bytes there are not the expected ones")
    out = bytearray()
    for m, r in zip(msgs, raws):
        r[-1] = block_xor(r)
        out += m if decode_message(m) == bytes(r) else encode_message(bytes(r), len(m))
    return bytes(out)


def build_v207(stock: bytes) -> bytes:
    """The V2.07 update file from the stock 1.02 one: `apply_edits(stock, EDITS)` between two SHA-256 gates. Raises
    ValueError if the stock file isn't Alesis' 1.02 or an edit site doesn't hold the stock bytes, or if the result
    isn't exactly the documented V2.07."""
    if hashlib.sha256(stock).hexdigest() != STOCK_SHA256:
        raise ValueError("not the stock ld32-app-1.02.syx (SHA-256 differs); use Alesis' own update file")
    out = apply_edits(stock, EDITS)
    if hashlib.sha256(out).hexdigest() != V207_SHA256:
        raise ValueError("the result is not byte for byte the documented V2.07 (SHA-256 differs); not written")
    return out


APP_AT = 0x20000                             # the app's NOR offset: the update's first block loads here
PAGE = 32                                    # the loader programs each block in 32-byte pages from its load address


def block_layout(msgs) -> list[tuple[int, int]]:
    """(load address, image-byte length) of each update message, from its raw block."""
    out = []
    for m in msgs:
        raw = decode_message(m)
        n = len(raw) - TRAILER
        if n <= 0:
            raise ValueError("short message")
        out.append((int.from_bytes(raw[n:n + 4], "little"), n))
    return out


def sector_start_messages(msgs) -> list[int]:
    """Indexes of the messages whose block holds a page at a 128 KB-aligned NOR address: the loader erases that
    sector, synchronously, before programming the page. Pages run every PAGE bytes from the block's load address.
    V2.07 (and stock 1.02): messages 0, 682 and 1365 (0x20000, 0x40000, 0x60000)."""
    return [k for k, (addr, n) in enumerate(block_layout(msgs))
            if any((addr + p) % D.SECTOR == 0 for p in range(0, n, PAGE))]


def update_gaps(msgs, erase_wait: float = D.ERASE_WAIT) -> list[float]:
    """The wait after each message of a firmware update: `D.message_gap` of its length, except `erase_wait` after
    each `sector_start_messages` one. During the erase the loader's 2,047-byte receive ring keeps filling with no
    flow control, so an erase longer than about 0.65-1 s at the line rate drops bytes and the loader hangs at
    'Csum!' (seen on a unit, 25 Dec 2026)."""
    starts = set(sector_start_messages(msgs))
    return [erase_wait if k in starts else D.message_gap(len(m)) for k, m in enumerate(msgs)]


def update_image(syx: bytes) -> bytes:
    """The decoded app image an update file writes: its blocks' image bytes laid end to end, checked to load
    contiguously from APP_AT (so NOR address = APP_AT + image offset). Raises ValueError otherwise."""
    msgs = D.split_messages(syx)
    out = bytearray()
    for k, (m, (addr, n)) in enumerate(zip(msgs, block_layout(msgs))):
        if addr != APP_AT + len(out):
            raise ValueError(f"message {k} loads at {addr:#x}, not {APP_AT + len(out):#x}: "
                             f"not one contiguous app image")
        out += decode_message(m)[:n]
    return bytes(out)


def stream_update(port, syx: bytes, *, erase_wait: float = D.ERASE_WAIT, progress=None) -> int:
    """Send a firmware update `.syx` to a unit in Download Ready, paced by `update_gaps(msgs)`: each message's line
    time at 31250 baud x 1.3, plus 15 ms, and `erase_wait` (4 s) after each message that starts a 128 KB sector (the
    loader erases it with no flow control; without the wait it drops bytes and hangs at 'Csum!'). One-way: the
    loader writes as it goes; a glitch stops it (power-cycle, Download Ready, resend the WHOLE file: a part resend
    would erase a sector at its first sector-start block). `sr18 firmware-verify` checks it landed."""
    import time
    msgs = D.split_messages(syx)
    for k, (m, wait) in enumerate(zip(msgs, update_gaps(msgs, erase_wait))):
        port.send(m)
        time.sleep(wait)
        if progress and (k % 100 == 0 or k == len(msgs) - 1):
            progress(k + 1, len(msgs))
    return len(msgs)
