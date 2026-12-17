"""The parts of a WAV file `e3bank` writes when it auditions an Emulator III sample (ported from jtx's `audio.py`;
pure `struct`, no numpy)."""

from __future__ import annotations

import struct


def smpl_chunk(rate: int, root: int = 60, fraction: int = 0, loop: tuple[int, int] | None = None) -> bytes:
    """The body of a WAV `smpl` chunk, which a sampler reads: the root key (the MIDI note the sample plays at its
    own pitch), how far above that key it sounds (a 32-bit fraction of a semitone) and one forward loop as
    (first frame, last frame)."""
    loops = [(0, 0, loop[0], loop[1], 0, 0)] if loop else []
    return (struct.pack("<9I", 0, 0, round(1e9 / rate), root, fraction, 0, 0, len(loops), 0)
            + b"".join(struct.pack("<6I", *lp) for lp in loops))


def wav_bytes(data: bytes, rate: int, channels: int, bits: int, pad: bool = False, smpl: bytes | None = None) -> bytes:
    """Raw PCM with a RIFF header around it (a plain 16-byte fmt chunk). pad: add the pad byte after an odd-length
    data chunk (the RIFF size doesn't count it, as the writers that padded never did). smpl: a `smpl_chunk(...)`,
    which goes between the fmt and the data."""
    width = bits // 8 * channels
    fmt = struct.pack("<HHIIHH", 1, channels, rate, rate * width, width, bits)
    extra = b"smpl" + struct.pack("<I", len(smpl)) + smpl if smpl else b""
    body = b"WAVEfmt " + struct.pack("<I", 16) + fmt + extra + b"data" + struct.pack("<I", len(data)) + data
    return b"RIFF" + struct.pack("<I", len(body)) + body + (b"\0" if pad and len(data) % 2 else b"")
