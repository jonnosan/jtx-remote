"""The E64's 4.63 monitor from the host: which OS it runs, and peek, poke, load, call, gates and dumps (`jtx e64mon`).

4.63 is our patched build of EOS 4.62 (BACKLOG M5; gear/e6400-patch-ideas.md, "4.63 as built"; the message forms are
`studiotools.devices.e6400`'s `mon_*`). On the unit since 17 Dec 2026 (ping, peek, poke, call and the gates measured
there); the simulator answers as the real 4.63 code did in an emulator (tools/tests/e6400-monitor-463.json).

**Fast sample fetch** (`fetch_sample`, `fetcher`): the `sread` routine (`eos.SREAD_CODE`, from
lab/e64patch/stream463.py) is uploaded into the reserved RAM and set as the `55 61` handler; it reads sound memory
through the voice chip's host port and streams it at about 2,600 bytes a second (measured 17 Dec 2026: 6.5x MIDI
Sample Dump), with the data exactly as stored (as Sample Dump's copy is: measured 17 Dec 2026).

Every operation goes through an `E64` (`remote.E64(port, device=...)`); long transfers are split into messages the
unit takes (peek 120 bytes, poke 249: EOS drops SysEx over 509 bytes), and each poke is checked by the 7-bit sum of
the bytes read back that the unit replies with.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from . import protocol as eos
from .driver import E6400 as E64
from .driver import Sampled
from .protocol import E6400Error as RemoteError

IDENTITY_REQUEST = bytes([0xF0, 0x7E, 0x7F, 0x06, 0x01, 0xF7])
PING_TIMEOUT = 0.5               # a stock unit doesn't answer the monitor at all


class MonitorError(RemoteError):
    pass


@dataclass
class Version:
    software: str | None          # the Device Inquiry's 4 characters ("4.62", "4.63"), None if no reply
    model: tuple[int, ...]        # family and member: (01, 04, 06, 05) is an E6400
    monitor: int | None           # the monitor's version, None if it didn't answer (a stock unit)
    gates: int | None             # the gate table's address
    reserved: tuple[int, int] | None    # the RAM block reserved for our code: (base, size)

    @property
    def summary(self) -> str:
        if self.software is None:
            return "no reply to Device Inquiry"
        if self.monitor is None:
            return f"EOS {self.software} (stock)" if self.software == "4.62" else f"EOS {self.software} (no monitor)"
        return f"EOS {self.software} (patched)"


def _ask(e64: E64, msg, op: int, timeout: float | None = None) -> list[int]:
    """Send a monitor request and return its reply's payload; MonitorError if the unit refuses it."""
    e64.send(bytes(msg))
    m = e64.wait_for(lambda m: eos.mon_reply(m, e64.device) is not None, timeout)
    got, payload = eos.mon_reply(m, e64.device)
    if got == eos.MON_ERROR:
        raise MonitorError(f"the monitor refused op {payload[0] if payload else '?'} (55 60 7F)")
    if got != op:
        raise MonitorError(f"the monitor answered op {got:#x}, not {op:#x}")
    return payload


def identity(e64: E64, timeout: float | None = None) -> tuple[str | None, tuple[int, ...]]:
    """The Device Inquiry reply: (software version, (family, family, member, member))."""
    e64.send(IDENTITY_REQUEST)
    try:
        m = e64.wait_for(lambda m: m[:2] == b"\xf0\x7e" and m[3:5] == b"\x06\x02" and len(m) >= 15, timeout)
    except RemoteError:
        return None, ()
    return m[10:14].decode("ascii", "replace"), tuple(m[6:10])


def ping(e64: E64, timeout: float = PING_TIMEOUT) -> tuple[int, int] | None:
    """(monitor version, gate table address), or None if nothing answers (stock EOS)."""
    try:
        payload = _ask(e64, eos.mon_ping(e64.device), eos.MON_PING, timeout)
    except RemoteError:
        return None
    return payload[0], eos.from7(payload[1:6])


def version(e64: E64) -> Version:
    software, model = identity(e64)
    p = ping(e64)
    reserved = None
    if p:
        w = peek(e64, p[1] + eos.MON_RESERVED, 8)
        base, size = int.from_bytes(w[:4], "big"), int.from_bytes(w[4:], "big")
        reserved = (base, size) if size else None
    return Version(software, model, p[0] if p else None, p[1] if p else None, reserved)


def peek(e64: E64, addr: int, n: int, progress=None) -> bytes:
    """n bytes from addr, in messages of up to 120. Peek reads anything: I/O can have side effects, and an
    unmapped address bus-errors (the unit then stops until it is power-cycled)."""
    out = bytearray()
    while len(out) < n:
        k = min(eos.MON_MAX_PEEK, n - len(out))
        a = addr + len(out)
        payload = _ask(e64, eos.mon_peek(e64.device, a, k), eos.MON_PEEK)
        if eos.from7(payload[:5]) != a or eos.from7(payload[5:7]) != k or len(payload) != 7 + 2 * k:
            raise MonitorError(f"peek {a:#x}: the reply doesn't match the request")
        out += eos.from_nibbles(payload[7:])
        if progress:
            progress(len(out), n)
    return bytes(out)


def poke(e64: E64, addr: int, data: bytes, progress=None) -> int:
    """Write data at addr in messages of up to 249 bytes, each checked by the sum the unit reads back; returns the
    number of messages. The unit refuses addresses below 0x200000 (flash, boot ROM) and past 0xFFFFFF."""
    done = msgs = 0
    while done < len(data) or msgs == 0:
        chunk = data[done:done + eos.MON_MAX_POKE]
        a = addr + done
        payload = _ask(e64, eos.mon_poke(e64.device, a, chunk), eos.MON_POKE)
        if eos.from7(payload[:5]) != a or payload[7] != sum(chunk) & 0x7F:
            raise MonitorError(f"poke {a:#x}: the sum read back is {payload[7]:#x}, not {sum(chunk) & 0x7F:#x}")
        done, msgs = done + len(chunk), msgs + 1
        if progress:
            progress(done, len(data))
        if not data:
            break
    return msgs


def call(e64: E64, addr: int, args=(), timeout: float | None = None) -> int:
    """Run the code at addr as `int f(u8 *msg, int len)` (args are 7-bit bytes in msg after the address); its d0."""
    return eos.from7(_ask(e64, eos.mon_call(e64.device, addr, list(args)), eos.MON_CALL, timeout))


def gate_address(name: str) -> int:
    """Where a gate is in RAM (names: ext = 55 61-6F, clock, spp, panel, wheel)."""
    return eos.MON_GATES + eos.MON_GATE[name]


def gate(e64: E64, name: str, target: int | None) -> int:
    """Point a hook's gate at target (None or 0: off) and read it back. Names: `eos.MON_GATE` (ext = 55 61-6F, clock,
    spp, panel, wheel). The poke is atomic against the hooks on the unit (it writes with interrupts masked)."""
    addr = gate_address(name)
    poke(e64, addr, (target or 0).to_bytes(4, "big"))
    return int.from_bytes(peek(e64, addr, 4), "big")


def hexdump(addr: int, data: bytes) -> list[str]:
    """`00FFC3E0  00 00 ... 00  00 ... 00` lines of 16 bytes."""
    out = []
    for i in range(0, len(data), 16):
        row = data[i:i + 16]
        h = " ".join(f"{b:02X}" for b in row[:8]) + ("  " + " ".join(f"{b:02X}" for b in row[8:]) if len(row) > 8 else "")
        out.append(f"{addr + i:08X}  {h}")
    return out


# ---------------------------------------------------------------------------------------------- fast sample fetch

SREAD_WAIT = 3.0                 # seconds without a block before a read counts as lost (a block takes ~0.1 s)


def sread_install(e64: E64) -> None:
    """Make sure the sread routine is in the reserved RAM and gate 0 points at it (uploads it if not)."""
    code = eos.SREAD_CODE
    here = int.from_bytes(peek(e64, gate_address("ext"), 4), "big")
    if here == eos.SREAD_BASE and peek(e64, eos.SREAD_BASE, len(code)) == code:
        return
    gate(e64, "ext", None)                           # off while the code changes under it
    poke(e64, eos.SREAD_BASE, code)
    if peek(e64, eos.SREAD_BASE, len(code)) != code:
        raise MonitorError("the sread routine doesn't read back as uploaded")
    if gate(e64, "ext", eos.SREAD_BASE) != eos.SREAD_BASE:
        raise MonitorError("gate 0 didn't take the sread routine")


def sound_read(e64: E64, addr: int, n: int, progress=None) -> bytes:
    """n bytes of sound memory from byte address addr, by sread (install it first); each request's blocks and sum
    are checked. Leave the Create Sample screen first: its meters use the same host port."""
    out = bytearray()
    while len(out) < n:
        k = min(eos.SREAD_MAX, n - len(out))
        a = addr + len(out)
        e64.send(bytes(eos.sread(e64.device, a, k)))
        blocks: dict[int, bytes] = {}
        total = None
        while total is None:
            m = e64.wait_for(lambda m: eos.sread_reply(m, e64.device) is not None, SREAD_WAIT)
            kind, value = eos.sread_reply(m, e64.device)
            if kind == eos.SREAD_REFUSED:
                raise MonitorError(f"sread refused {k} bytes at {a:#x}")
            if kind == eos.SREAD_DATA:
                blocks[value[0]] = value[1]
            else:
                total = value
        want = (k + eos.SREAD_BLOCK - 1) // eos.SREAD_BLOCK
        if sorted(blocks) != list(range(want)):
            raise MonitorError(f"sread at {a:#x}: blocks {sorted(blocks)} of {want}")
        data = b"".join(blocks[i][:min(eos.SREAD_BLOCK, k - i * eos.SREAD_BLOCK)] for i in range(want))
        if sum(data) & 0xFFFFFFFF != total:
            raise MonitorError(f"sread at {a:#x}: the data doesn't add up to the unit's sum")
        out += data
        if progress:
            progress(len(out), n)
    return bytes(out)


def sample_header(e64: E64, n: int) -> dict | None:
    """Sample n's RAM header as numbers (start, end, loop_start, loop_end, base: [left, right]; rate; flags), or
    None if there is no sample n."""
    if not 0 <= n < 1000:
        raise MonitorError("samples are numbered 0-999")
    ptr = int.from_bytes(peek(e64, eos.SAMPLE_PTRS + 4 * n, 4), "big")
    if not ptr:
        return None
    h = peek(e64, ptr, 0x5C)
    H = eos.SAMPLE_HDR

    def pair(off: int) -> list[int]:
        return [int.from_bytes(h[off:off + 4], "big"), int.from_bytes(h[off + 4:off + 8], "big")]
    return {"name": h[:16].decode("latin-1").rstrip(), "start": pair(H["start"]), "end": pair(H["end"]),
            "loop_start": pair(H["loop_start"]), "loop_end": pair(H["loop_end"]), "base": pair(H["base"]),
            "rate": int.from_bytes(h[H["rate"]:H["rate"] + 4], "big"), "flags": h[H["flags"]]}


def fetch_sample(e64: E64, n: int, channel: int = 0, progress=None) -> Sampled:
    """Sample n's channel (0 = left/mono, as MIDI Sample Dump sends) by sread, exactly as stored: rate from the
    header, loop (frames from the start) if it has one. Installs sread if needed."""
    h = sample_header(e64, n)
    if h is None:
        raise MonitorError(f"no sample {n}")
    sread_install(e64)
    start, end = h["start"][channel], h["end"][channel]
    data = sound_read(e64, h["base"][channel] + start, end - start + 2, progress)
    words = np.frombuffer(data, dtype=">i2").astype(np.int16)
    loop = None
    if h["flags"] & 0xC0:                            # as the Sample Dump sender reads it (0x120CD4)
        loop = ((h["loop_start"][channel] - start) // 2, (h["loop_end"][channel] - start) // 2)
    return Sampled(n, h["rate"], len(words), words, loop)


def fetcher(e64: E64, log=print):
    """The fastest way this unit has to fetch a sample: `fetch_sample` on 4.63, else MIDI Sample Dump (`E64.dump`).
    Returns fn(n) -> Sampled."""
    try:
        v = version(e64)
    except RemoteError:
        v = None
    if v is not None and v.monitor is not None:
        sread_install(e64)
        log(f"E6400 {v.software}: fast fetch (sread at {eos.SREAD_BASE:#x}, about 1,300 frames/s)")
        return lambda n: fetch_sample(e64, n)
    log("E6400: MIDI Sample Dump (about 200 frames/s)")
    return e64.dump


def set_rate(e64: E64, n: int, rate: int) -> None:
    """Write sample n's rate (Hz) into its RAM header: a Sample Dump upload stores 44,100 as 44,099 (its period is
    whole nanoseconds; measured 17 Dec 2026)."""
    ptr = int.from_bytes(peek(e64, eos.SAMPLE_PTRS + 4 * n, 4), "big")
    if not ptr:
        raise MonitorError(f"no sample {n}")
    poke(e64, ptr + eos.SAMPLE_HDR["rate"], rate.to_bytes(4, "big"))

