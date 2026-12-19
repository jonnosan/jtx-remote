"""Behringer DSP1000P (Virtualizer Pro) plugin, over our firmware 2.0.

Firmware 2.0 is stock REV 1.0a plus a SysEx **monitor** and tempo sync (and more; see `firmware.dsp1000p_20` and
the write-up). The stock program has no read or write command for memory; 2.0 adds one under command `48`, which
stock ignores, so `ping()` says whether 2.0 is running.

    request  F0 00 20 32 dd 07 48 op args... F7      (any dd)
    reply    F0 00 20 32 ch 07 08 op|40 ...  F7      (ch = the unit's MIDI channel - 1; op 7F = refused)

Ops: 00 ping, 01 peek, 02 poke, 03 call, 04 meter stream. Addresses on the wire are 16 bits as three 7-bit bytes,
least significant first; peek data comes back as nibble pairs (high first); poke data is a high-bits byte (bit i =
bit 7 of data byte i) and then up to four 7-bit bytes.

The unit has four address spaces. The generic Monitor verbs take one flat address, `space << 16 | address`:

    0x00000-0x000FF  IRAM (the 8051's 256 bytes)
    0x10000-0x17FFF  code (the EPROM, as the CPU sees it; read only)
    0x20000-0x203FF  the EEPROM (presets and settings)
    0x30000-0x303FF  the DSP's coefficients, a byte address = 4 x word + byte, most significant byte first;
                     a poke there must be one whole word (address a multiple of 4, 4 bytes)

So `peek 0x300B0 4` reads DSP word 0x2C. The unit answers SysEx only while its MIDI channel is a number: channel
"-" silences all of it, stock replies included.

A `FakeDSP1000P` Port is included for tests.
"""

from __future__ import annotations

import time

from ..core.capabilities import Firmware, Monitor
from ..core.registry import register
from ..firmware import dsp1000p_20 as fw

HEAD = (0xF0, 0x00, 0x20, 0x32)
MODEL = 0x07
MON_CMD, REPLY_CMD = 0x48, 0x08
METER_CMD = 0x04                        # the stock meter reply (also what the 2.0 stream sends)
PING, PEEK, POKE, CALL, STREAM = 0x00, 0x01, 0x02, 0x03, 0x04
REFUSED = 0x7F
IRAM, CODE, EEPROM, DSP = 0, 1, 2, 3
SPACE_SIZE = {IRAM: 0x100, CODE: 0x8000, EEPROM: 0x400, DSP: 0x400}
PEEK_MAX = 64
POKE_MAX = 4
PING_TIMEOUT = 0.5

# 2.0's state in IRAM (from its source; see the write-up)
TVAL = 0xF5                             # MIDI-menu page t: 0 off, 1 sync, 2 half time, 3 double time
APP = 0xF8                              # the beat in use, 32 us units (lo, hi): 15625 = 120 BPM
FLAG_TIMER2, FLAG_SYNC, FLAG_CLOCK = 0x01, 0x02, 0x04
# stock state in IRAM
EFFECT = 0xB4                           # effect number 1-99 (as the display shows it)
VARIATION = 0xB5


class DSP1000PError(RuntimeError):
    pass


def addr3(a: int) -> list[int]:
    if not 0 <= a <= 0xFFFF:
        raise ValueError(f"address {a:#x} is not 16 bits")
    return [a & 0x7F, (a >> 7) & 0x7F, a >> 14]


def from_addr3(b) -> int:
    return b[0] | b[1] << 7 | b[2] << 14


def split(addr: int) -> tuple[int, int]:
    """A flat address (`space << 16 | address`) as (space, address), checked against the space's size."""
    space, a = addr >> 16, addr & 0xFFFF
    if space not in SPACE_SIZE or a >= SPACE_SIZE[space]:
        raise DSP1000PError(f"{addr:#x} is outside the four spaces (IRAM 0x0xxxx, code 0x1xxxx, EEPROM 0x2xxxx, "
                            f"DSP 0x3xxxx)")
    return space, a


def frame(op: int, args=(), dev: int = 0x7F) -> bytes:
    return bytes([*HEAD, dev, MODEL, MON_CMD, op, *args, 0xF7])


def parse(msg):
    """(op, payload) for a monitor reply, ("meter", (L, R)) for a meter frame, else None."""
    m = bytes(msg)
    if len(m) < 8 or m[:4] != bytes(HEAD) or m[-1] != 0xF7 or m[5] != MODEL:
        return None
    if m[6] == REPLY_CMD:
        return m[7], list(m[8:-1])
    if m[6] == METER_CMD and len(m) == 16:
        bits = 0
        for b in m[7:15]:
            bits = bits << 7 | b
        raw = bits.to_bytes(7, "big")
        return "meter", (raw[0] << 8 | raw[1], raw[2] << 8 | raw[3])
    return None


def bpm(app: int) -> float:
    """Tempo from 2.0's beat length (32 us units)."""
    return 60.0 / (app * 32e-6) if app else 0.0


@register("dsp1000p")
class DSP1000P(Monitor, Firmware):
    """A DSP1000P on firmware 2.0, over a Port (`send`/`recv`). Pass `port=None` for firmware-only use."""

    def __init__(self, port=None, reply_timeout: float = 1.0):
        self.port = port
        self.reply_timeout = reply_timeout

    # -- transport
    def _drain(self, most: int = 256):
        """Drop what is queued (bounded: a running meter stream never empties the queue for long)."""
        for _ in range(most):
            if self.port.recv(0) is None:
                return

    def _ask(self, op, args=(), timeout=None):
        self._drain()
        self.port.send(frame(op, args))
        end = time.monotonic() + (self.reply_timeout if timeout is None else timeout)
        while (left := end - time.monotonic()) > 0:
            p = parse(self.port.recv(left) or b"")
            if p is None or p[0] == "meter":
                continue
            if p[0] == REFUSED:
                raise DSP1000PError(f"the monitor refused op {op:#x}")
            if p[0] == op | 0x40:
                return p[1]
        return None

    # -- Monitor
    def ping(self) -> bool:
        """Is firmware 2.0 answering? (Stock ignores command 48.)"""
        return self.version() is not None

    def version(self, timeout: float = PING_TIMEOUT):
        """{'version': '2.0', 'flags': n} from the ping reply, or None. Flags: 1 Timer2 counts, 2 sync on,
        4 a MIDI clock is running."""
        try:
            p = self._ask(PING, timeout=timeout)
        except DSP1000PError:
            return None
        if not p or len(p) < 4:
            return None
        major, minor, build, flags = p[:4]
        return {"version": f"{major}.{minor}" + (f".{build}" if build else ""), "flags": flags}

    def peek(self, addr: int, length: int) -> bytes:
        space, a = split(addr)
        if a + length > SPACE_SIZE[space]:
            raise DSP1000PError("peek runs past the end of its space")
        out = bytearray()
        while len(out) < length:
            n = min(PEEK_MAX, length - len(out))
            at = a + len(out)
            p = self._ask(PEEK, [space, *addr3(at), n])
            if p is None:
                raise DSP1000PError(f"no peek reply for {space}:{at:#x}")
            if p[0] != space or from_addr3(p[1:4]) != at or p[4] != n:
                raise DSP1000PError(f"peek {space}:{at:#x}: the reply echoes a different request")
            nib = p[5:]
            out += bytes((nib[2 * k] << 4) | nib[2 * k + 1] for k in range(n))
        return bytes(out)

    def poke(self, addr: int, data: bytes) -> None:
        space, a = split(addr)
        data = bytes(data)
        if space == CODE:
            raise DSP1000PError("code (the EPROM) is read only")
        if space == DSP and (a % 4 or len(data) % 4):
            raise DSP1000PError("a DSP poke is whole words: address and length multiples of 4")
        for i in range(0, len(data), POKE_MAX):
            chunk = data[i:i + POKE_MAX]
            hi = sum(((b >> 7) & 1) << k for k, b in enumerate(chunk))
            p = self._ask(POKE, [space, *addr3(a + i), hi, *(b & 0x7F for b in chunk)])
            if p is None:
                raise DSP1000PError(f"no poke reply for {space}:{a + i:#x}")
            if p[4] != sum(chunk) & 0x7F:
                raise DSP1000PError(f"poke {space}:{a + i:#x}: the unit read back other bytes")

    def call(self, target: int, arg0: int = 0, arg1: int = 0) -> int:
        """Run the code routine at `target` with A = arg0, B = arg1; returns A | B << 8 after it."""
        space, a = split(target if target >= 0x10000 else CODE << 16 | target)
        if space != CODE:
            raise DSP1000PError("call takes a code address")
        hi = (arg0 >> 7) & 1 | ((arg1 >> 7) & 1) << 1
        p = self._ask(CALL, [*addr3(a), hi, arg0 & 0x7F, arg1 & 0x7F])
        if p is None:
            raise DSP1000PError(f"no call reply from {a:#x}")
        return (p[1] | (p[0] & 1) << 7) | (p[2] | ((p[0] >> 1) & 1) << 7) << 8

    # -- the meter stream and the state 2.0 keeps
    def stream(self, rate: int) -> int:
        """Meter frames every 32 / 64 / 128 ms (rate 1 / 2 / 3), or off (0); returns the rate set."""
        if not 0 <= rate <= 3:
            raise DSP1000PError("rate is 0 (off) to 3")
        p = self._ask(STREAM, [rate])
        if p is None:
            raise DSP1000PError("no stream reply")
        return p[0]

    def meters(self, seconds: float, rate: int = 1) -> list[tuple[float, int, int]]:
        """(time, L, R) for each meter frame over `seconds`; L and R are the meters' top 16 bits."""
        self.stream(rate)
        out, t0 = [], time.monotonic()
        try:
            while (left := t0 + seconds - time.monotonic()) > 0:
                p = parse(self.port.recv(left) or b"")
                if p and p[0] == "meter":
                    out.append((round(time.monotonic() - t0, 3), *p[1]))
        finally:
            self.stream(0)
        return out

    def status(self) -> dict:
        """Version, flags, tempo, sync page and effect, read from the unit."""
        v = self.version()
        if v is None:
            raise DSP1000PError("no answer: is it on firmware 2.0, and its MIDI channel a number (not '-')?")
        app = int.from_bytes(self.peek(IRAM << 16 | APP, 2), "little")
        t = self.peek(TVAL, 1)[0]
        eff, var = self.peek(EFFECT, 2)
        return {**v, "timer2": bool(v["flags"] & FLAG_TIMER2), "sync": bool(v["flags"] & FLAG_SYNC),
                "clock": bool(v["flags"] & FLAG_CLOCK), "bpm": round(bpm(app), 2),
                "page_t": {0: "off", 1: "sync", 2: "half", 3: "double"}.get(t, t), "effect": eff,
                "variation": var}

    @classmethod
    def cli_verbs(cls):
        def status(dev, rest, out):
            for k, v in dev.status().items():
                out(f"{k:10} {v}")

        def meters(dev, rest, out):
            secs = float(rest[0]) if rest else 5.0
            for t, l, r in dev.meters(secs):
                out(f"{t:7.3f}  L {l:5d}  R {r:5d}")

        def flash(dev, rest, out):
            if len(rest) < 2:
                out("usage: dsp1000p flash STOCK.bin OUT.bin [--27c512]")
                return
            n = fw.build_file(rest[0], rest[1], double="--27c512" in rest)
            out(f"{rest[1]}: {n} bytes\n{fw.FLASH_HELP}")

        return {"status": (True, status), "meters": (True, meters), "flash": (False, flash)}

    # -- Firmware
    def build_image_file(self, stock_path: str, out_path: str) -> int:
        return fw.build_file(stock_path, out_path)

    def flash_help(self) -> str:
        return fw.FLASH_HELP


# ---- a simulated unit (a Port) for tests ------------------------------------------------------------------------
class FakeDSP1000P:
    """A Port modelling a DSP1000P on 2.0 (or stock, `os="1.0a"`): answers ping / peek / poke / call / stream,
    refuses a code poke, and sends a meter frame per `recv` while streaming."""

    def __init__(self, os: str = "2.0", channel: int = 1):
        self.os, self.channel = os, channel
        self.mem = {IRAM: bytearray(0x100), CODE: bytearray(0x8000), EEPROM: bytearray(0x400),
                    DSP: bytearray(0x400)}
        self.mem[IRAM][APP:APP + 2] = (15625).to_bytes(2, "little")
        self.mem[IRAM][TVAL] = 1
        self.mem[IRAM][EFFECT:EFFECT + 2] = bytes([10, 1])
        self.rate, self.flags, self.calls, self._out = 0, FLAG_TIMER2 | FLAG_SYNC, [], []
        self.meter = (0x1234, 0x0567)

    def _reply(self, payload):
        self._out.append(bytes([*HEAD, self.channel - 1, MODEL, REPLY_CMD, *payload, 0xF7]))

    def send(self, msg):
        m = bytes(msg)
        if self.os != "2.0" or self.channel is None or len(m) < 9 or m[:4] != bytes(HEAD) or m[5:7] != bytes(
                [MODEL, MON_CMD]):
            return
        op, a = m[7], list(m[8:-1])
        if op == PING:
            self._reply([0x40, 2, 0, 0, self.flags])
        elif op == PEEK:
            sp, at, n = a[0], from_addr3(a[1:4]), a[4]
            data = self.mem[sp][at:at + n]
            self._reply([0x41, *a[:5], *[x for b in data for x in (b >> 4, b & 15)]])
        elif op == POKE:
            sp, at, hi, d = a[0], from_addr3(a[1:4]), a[4], a[5:]
            if sp == CODE:
                self._reply([REFUSED, POKE])
                return
            data = bytes(b | ((hi >> k) & 1) << 7 for k, b in enumerate(d))
            self.mem[sp][at:at + len(data)] = data
            self._reply([0x42, *a[:4], sum(self.mem[sp][at:at + len(data)]) & 0x7F])
        elif op == CALL:
            self.calls.append(from_addr3(a[0:3]))
            self._reply([0x43, a[3], a[4], a[5]])
        elif op == STREAM:
            self.rate = a[0]
            self._reply([0x44, self.rate])

    def _meter_frame(self):
        raw = bytes([self.meter[0] >> 8, self.meter[0] & 255, self.meter[1] >> 8, self.meter[1] & 255, 0, 0, 0])
        bits = int.from_bytes(raw, "big")
        body = [(bits >> (7 * (7 - i))) & 0x7F for i in range(8)]
        return bytes([*HEAD, self.channel - 1, MODEL, METER_CMD, *body, 0xF7])

    def recv(self, timeout=0):
        if self._out:
            return self._out.pop(0)
        if self.rate and timeout > 0:
            time.sleep(min(timeout, 0.032))
            return self._meter_frame()
        return None
