"""Alesis SR-18 (and the Akai XR20, same LD32 board/image) plugin, over the 1.02-M1 firmware.

1.02-M1 is a custom build of stock V1.02 that adds a SysEx **monitor** — the stock firmware has no read command of
any kind. This plugin is the host side of it.

Capability now: **Monitor** — ping / peek / poke / call, over `F0 00 00 0E 2D 08 <op> … F7` (the XR20 header
`F0 47 6E 08 …` reaches the same code; replies use the SR-18 header). A stock unit ignores command `0x08`, so
`ping()` says whether 1.02-M1 is running. A `FakeSR18` Port is included for tests.

Staged for later increments (built and proven off line, not yet run on a unit): RemotePanel (key injection by
posting the key message; screen read by peeking the LCD buffer), the remote channel-set helper (poke the Setup
struct + save), the backup trigger, and Firmware.build_image_file (fold the monitor blob + the two edits in, as the
e6400 plugin does for EOS 4.63). `FLASH_HELP` below is the public recovery path.

Numbers on the wire are 7-bit **LSB-first** (addresses 5 bytes, lengths 2); data bytes are nibble pairs, high
nibble first. This file depends only on that wire format. The monitor and the hook will be written up at
https://github.com/jonnosan/jtx-undocumented-midi-details.
"""

from __future__ import annotations

from ..core.capabilities import Monitor
from ..core.registry import register

HDR = (0x00, 0x00, 0x0E, 0x2D)          # Alesis, product 0x2D (SR-18); replies use this
MON_CMD = 0x08                          # the monitor command byte 1.02-M1 adds to the dispatcher
PING, PEEK, POKE, CALL = 0x00, 0x01, 0x02, 0x03
REPLY, ERROR = 0x40, 0x7F               # reply op = request op | 0x40; 0x7F is an error
MON_MAX_PEEK = 48                       # bytes per message; conservative vs the stock buffer, confirm on the unit
MON_MAX_POKE = 48
PING_TIMEOUT = 0.5                      # a stock unit never answers 0x08

# The Setup struct in RAM (.bss). From the serialiser SetupToStored: base + 0x14 + layer*16 is that layer's
# 4-byte header [channel, IN, OUT, NOTEMAP] then 12 pad notes. Reception reads these, so a poke to the channel
# byte takes effect live. (Read from the firmware; no service manual.)
SETUP_BASE = 0x0042EE90
LAYERS = {"drums": 0, "perc": 1, "bass": 2}
_LAYER_STRIDE = 16
_CHANNEL_OFF = 0x14


def channel_addr(layer: str) -> int:
    if layer not in LAYERS:
        raise KeyError(f"layer is one of {sorted(LAYERS)}")
    return SETUP_BASE + _CHANNEL_OFF + LAYERS[layer] * _LAYER_STRIDE

FLASH_HELP = (
    "Flash 1.02-M1 the same way as a stock SR-18 OS update, on the boot loader's path (1.02-M1 does not touch the\n"
    "boot loader, so this still works even if M1 boots wrong):\n"
    "  1. Power on holding REC. The screen shows 'Download Ready' (if it stays blank the hardware needs repair).\n"
    "  2. Send the .syx from a computer (SysEx Librarian on a Mac, MIDI-OX on Windows) over a clean USB-MIDI link\n"
    "     — not a noisy DIN run; the brick reports are corruption mid-transfer, not bad files.\n"
    "  3. To revert, resend stock ld32-app-1.02.syx the same way. If the app won't boot at all, factory-reset with\n"
    "     SAVE/COPY + ERASE held at power-on (this wipes patterns/songs/setup, which live on a separate chip).\n"
    "Use a shelved/spare unit, never one in service: the stock update is documented-unreliable."
)


# ---- wire codec --------------------------------------------------------------------------------------------
def v7(value: int, n: int) -> list[int]:
    """`value` as `n` 7-bit bytes, least significant first."""
    return [(value >> (7 * i)) & 0x7F for i in range(n)]


def from_v7(bs) -> int:
    v = 0
    for i, b in enumerate(bs):
        v |= (b & 0x7F) << (7 * i)
    return v


def nibbles(data: bytes) -> list[int]:
    """Each byte as two 7-bit bytes, high nibble first."""
    return [x for b in data for x in ((b >> 4) & 0x0F, b & 0x0F)]


def from_nibbles(payload) -> bytes:
    """Nibble pairs (high first) back to bytes."""
    n = len(payload) - (len(payload) % 2)
    return bytes(((payload[i] & 0x0F) << 4) | (payload[i + 1] & 0x0F) for i in range(0, n, 2))


def frame(op: int, payload=()) -> list[int]:
    return [0xF0, *HDR, MON_CMD, op, *payload, 0xF7]


def parse(msg):
    """`(op, payload)` for one of our replies/requests, or None. Accepts both the SR-18 and XR20 headers."""
    m = list(msg)
    if len(m) < 8 or m[0] != 0xF0 or m[-1] != 0xF7:
        return None
    if m[1:6] == [0x00, 0x00, 0x0E, 0x2D, MON_CMD]:          # SR-18: F0 00 00 0E 2D 08 <op> …
        return m[6], m[7:-1]
    if m[1:4] == [0x47, 0x6E, MON_CMD]:                      # XR20: F0 47 6E 08 <op> …
        return m[4], m[5:-1]
    return None


class SR18Error(RuntimeError):
    pass


@register("sr18")
class SR18(Monitor):
    """Alesis SR-18 / Akai XR20 on 1.02-M1, over a Port (`send`/`recv`). Pass `port=None` for codec-only use."""

    def __init__(self, port=None, reply_timeout: float = 1.0):
        self.port = port
        self.reply_timeout = reply_timeout

    # -- transport
    def _send(self, op, payload=()):
        self.port.send(bytes(frame(op, payload)))

    def _drain(self):
        while self.port.recv(0) is not None:
            pass

    def _await(self, want_op, timeout=None):
        import time
        end = time.monotonic() + (self.reply_timeout if timeout is None else timeout)
        while (left := end - time.monotonic()) > 0:
            m = self.port.recv(left)
            if m is None:
                continue
            p = parse(m)
            if p is None:
                continue
            if p[0] == ERROR:
                raise SR18Error(f"monitor error for op {want_op - REPLY:#x} (refused op {p[1][0] if p[1] else '?'})")
            if p[0] == want_op:
                return p[1]
        return None

    # -- Monitor
    def ping(self) -> bool:
        """Is the 1.02-M1 monitor answering? (A stock unit ignores 0x08.)"""
        return self.version() is not None

    def version(self, timeout: float = PING_TIMEOUT):
        """(monitor version, signature byte) from the ping reply, or None if nothing answers."""
        self._drain()
        self._send(PING)
        try:
            p = self._await(PING | REPLY, timeout)
        except SR18Error:
            return None
        return (p[0], p[1]) if p and len(p) >= 2 else None

    def peek(self, addr: int, length: int) -> bytes:
        out = bytearray()
        while len(out) < length:
            n = min(MON_MAX_PEEK, length - len(out))
            a = addr + len(out)
            self._drain()
            self._send(PEEK, [*v7(a, 5), *v7(n, 2)])
            p = self._await(PEEK | REPLY)
            if p is None:
                raise SR18Error(f"no peek reply for {a:#010x} (+{n})")
            if from_v7(p[0:5]) != a or from_v7(p[5:7]) != n:
                raise SR18Error(f"peek {a:#010x}: reply echoes a different request")
            out += from_nibbles(p[7:])[:n]
        return bytes(out)

    def poke(self, addr: int, data: bytes) -> None:
        data = bytes(data)
        done = 0
        while done < len(data):
            chunk = data[done:done + MON_MAX_POKE]
            a = addr + done
            self._drain()
            self._send(POKE, [*v7(a, 5), *v7(len(chunk), 2), *nibbles(chunk)])
            p = self._await(POKE | REPLY)
            if p is None:
                raise SR18Error(f"no poke reply for {a:#010x} (+{len(chunk)})")
            if from_v7(p[0:5]) != a:
                raise SR18Error(f"poke {a:#010x}: reply echoes a different address")
            want = sum(chunk) & 0x7F
            if p[5] != want:
                raise SR18Error(f"poke {a:#010x}: unit's sum {p[5]:#x} != {want:#x} (bytes not stored)")
            done += len(chunk)

    def call(self, target: int, arg0: int = 0, arg1: int = 0) -> int:
        """Run the routine at `target`; returns its d0. (1.02-M1 calls it with r0=r1=0; args reserved.)"""
        self._drain()
        self._send(CALL, v7(target, 5))
        p = self._await(CALL | REPLY)
        if p is None:
            raise SR18Error(f"no call reply from {target:#010x}")
        return from_v7(p[0:5])

    # -- the per-layer MIDI channel (the one guest setting with no stock remote path at all)
    def channel(self, layer: str) -> int:
        """The receive channel of `layer` (drums/perc/bass): 0 = OMNI, 1-16."""
        return self.peek(channel_addr(layer), 1)[0]

    def channels(self) -> dict:
        return {name: self.channel(name) for name in LAYERS}

    def set_channel(self, layer: str, ch: int) -> None:
        """Set `layer`'s receive channel (0 = OMNI, 1-16) **live** — it takes effect at once, because reception
        reads the Setup struct in RAM. NOTE: it is not yet persisted, so it reverts on power-cycle; persisting it
        (serialise + write the setup file) is a follow-up that needs the monitor's `call` to pass arguments. Set it
        at the start of a guest session. There is no stock remote path for this at all — the channel is panel-only
        on an unpatched unit."""
        if not 0 <= ch <= 16:
            raise SR18Error("channel is 0 (OMNI) .. 16")
        self.poke(channel_addr(layer), bytes([ch]))

    def flash_help(self) -> str:
        return FLASH_HELP


# ---- a simulated SR-18 on 1.02-M1 (a Port) for tests -------------------------------------------------------
class FakeSR18:
    """A fake Port modelling an SR-18/XR20 on 1.02-M1: answers ping/peek/poke/call over a RAM map. `os="1.02"`
    models a stock unit that ignores the monitor command. `calls[target] = value` sets what a call returns; a
    poke into a refused region (sample flash / serial flash / peripheral MMRs) is dropped unless `unsafe=True`."""

    MON_VER, MON_SIG = 0x01, 0x4D

    def __init__(self, os: str = "1.02-M1", unsafe: bool = False):
        self.os = os
        self.unsafe = unsafe
        self.mem: dict[int, int] = {}
        self.calls: dict[int, int] = {}
        self._out: list[bytes] = []
        for name, factory in (("drums", 10), ("perc", 10), ("bass", 1)):   # factory channels
            self.mem[channel_addr(name)] = factory

    # default-refused poke regions (mirrors the monitor's safety policy; see gear/sr18-patch-m1.md K5)
    @staticmethod
    def _refused(addr: int) -> bool:
        return (0xFFC00000 <= addr <= 0xFFFFFFFF            # peripheral MMRs (SPI, UART, …)
                or 0x20000000 <= addr <= 0x2FFFFFFF)        # the parallel/serial flash windows

    def _reply(self, op, payload=()):
        self._out.append(bytes(frame(op, payload)))

    def send(self, msg):
        p = parse(msg)
        if p is None:
            return
        op, pl = p
        if self.os != "1.02-M1":                 # stock: the parser rejects 0x08, nothing is sent back
            return
        if op == PING:
            self._reply(PING | REPLY, [self.MON_VER, self.MON_SIG])
        elif op == PEEK and len(pl) >= 7:
            a, n = from_v7(pl[0:5]), from_v7(pl[5:7])
            data = bytes(self.mem.get(a + i, 0) for i in range(n))
            self._reply(PEEK | REPLY, [*pl[0:7], *nibbles(data)])
        elif op == POKE and len(pl) >= 7:
            a, n = from_v7(pl[0:5]), from_v7(pl[5:7])
            data = from_nibbles(pl[7:7 + 2 * n])
            if self.unsafe or not any(self._refused(a + i) for i in range(len(data))):
                for i, b in enumerate(data):
                    self.mem[a + i] = b
            self._reply(POKE | REPLY, [*pl[0:5], sum(data) & 0x7F])
        elif op == CALL and len(pl) >= 5:
            a = from_v7(pl[0:5])
            self._reply(CALL | REPLY, v7(self.calls.get(a, 0) & 0xFFFFFFFF, 5))
        else:
            self._reply(ERROR, [op])

    def recv(self, timeout=0):
        return self._out.pop(0) if self._out else None
