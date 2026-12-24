"""Squarp Pyramid (MK1) plugin, over the PyraOS 4.03-M2 firmware.

Capabilities: RemotePanel (press / chord / turn / read-screen / keys / map / watch), Monitor (ping / peek / poke / call),
Firmware (build the 4.03-M2 image from your own stock, and flash help). The protocol is `F0 7D <op> … F7`; key
injection is a CALL of the panel dispatcher, and the screen is read by PEEK-ing the framebuffer. The protocol and
the patch are documented at https://github.com/jonnosan/jtx-undocumented-midi-details (pyramid/).

The Pyramid's own USB port works as the MIDI port (set MISC > USB to ON and restart it): use `--port Pyramid`. MIDI IN
with MIDI A out works too; a reply comes back the way the request went in.

Buttons, pads, chords, encoder clicks and encoder turns all work. SD_DUP isn't exposed (it is a sample of a save, not a
backup). A `FakePyramid` Port is included for tests.
"""

from __future__ import annotations

import time
from typing import ClassVar

from ..core.capabilities import Firmware, Monitor, RemotePanel
from ..core.registry import register
from ..firmware import pyraos_403_m2 as fw

HDR = 0x7D
SET_FLAGS, PEEK, PEEK_DATA, POKE = 0x10, 0x50, 0x51, 0x52
CALL, CALL_RESULT = 0x54, 0x55
KEY_EVENT, FILE_DATA = 0x21, 0x41
KEY_DUP, SD_DUP = 0x01, 0x02

DISPATCH = 0x0802C7E8           # the panel-key dispatcher; CALL it to inject a key
HW_VERSION_FN = 0x080177AC      # returns the hardware-version byte in r0 (a safe CALL)
FRAMEBUFFER = 0x1000C7DC        # 1 KB display framebuffer (128x64, column-major)
BLOB_BASE = 0x0809B000          # PEEK here to confirm the patch is running (ping)
BLOB_SIG = bytes([0xC0, 0xB2, 0x01, 0xB5])
PEEK_CAP = 16
POKE_CAP = 256                  # bytes in one message: a SysEx over about 750 bytes arrived damaged over USB from a Mac
FLAGS = 0x1000F001              # the USB port's flags (MIDI IN has its own, 16 bytes on)
W, H = 128, 64
FB_LEN = W * H // 8             # 1024


# ---- wire codec ---------------------------------------------------------------------------------------------
def septets(value: int, n: int) -> list[int]:
    """`value` as `n` 7-bit bytes, most significant first."""
    return [(value >> (7 * (n - 1 - i))) & 0x7F for i in range(n)]


def from_septets(bs) -> int:
    v = 0
    for b in bs:
        v = (v << 7) | (b & 0x7F)
    return v


def nibbles(data: bytes) -> list[int]:
    """Each byte as two 7-bit bytes, high nibble first."""
    return [x for b in data for x in ((b >> 4) & 0x0F, b & 0x0F)]


def frame(op: int, payload=()) -> list[int]:
    return [0xF0, HDR, op, *payload, 0xF7]


def parse(msg):
    """`(op, payload)` for one of our messages, or None."""
    m = list(msg)
    if len(m) < 4 or m[0] != 0xF0 or m[1] != HDR or m[-1] != 0xF7:
        return None
    return m[2], m[3:-1]


def decode_bytes(payload) -> bytes:
    """A reply/tee payload (nibble pairs, high first) -> bytes."""
    n = len(payload) - (len(payload) % 2)
    return bytes(((payload[i] & 0x0F) << 4) | (payload[i + 1] & 0x0F) for i in range(0, n, 2))


# ---- the key -> code map (captured on the unit) -------------------------------------------------------------
_BUTTONS = {"live": 0, "step": 1, "track": 2, "seq": 3, "fx": 4, "assign": 5, "disp": 6, "bpm": 7}
_TRACK_FN = {"solo": 0, "channel": 1, "zoom": 2, "length": 3, "time": 4}
_TRANSPORT = {"second": 0, "next": 1, "prev": 2, "stop": 3, "play": 4, "record": 5}
KEYS = {**{n: (0xF0 + i, 0) for n, i in _BUTTONS.items()},
        **{n: (0x70 + i, 0) for n, i in _TRACK_FN.items()},
        **{n: (0xB0 + i, 0) for n, i in _TRANSPORT.items()}}


def pad(n: int):
    if not 1 <= n <= 16:
        raise ValueError("pad is 1..16")
    return 0x90, n - 1


def encoder_click(n: int):
    """Encoder n's click (main=0, 1..5). Encoder 5's click is 0xD6 (0xD5 is skipped)."""
    if not 0 <= n <= 5:
        raise ValueError("encoder is 0 (main) .. 5")
    return 0xD0 + (6 if n == 5 else n), 0


def key_code(name: str):
    """(press type, code) for a key name: a name in KEYS, `pad<N>`, or `enc<N>` (encoder click)."""
    if name in KEYS:
        return KEYS[name]
    if name.startswith("pad"):
        return pad(int(name[3:]))
    if name.startswith("enc"):
        return encoder_click(0 if name[3:] in ("", "main") else int(name[3:]))
    raise KeyError(name)


def key_names() -> list[str]:
    return sorted(KEYS) + [f"pad{n}" for n in range(1, 17)] + ["enc" + s for s in ("", "1", "2", "3", "4", "5")]


# ---- the screen ---------------------------------------------------------------------------------------------
def decode_screen(fb) -> list[list[int]]:
    """A 1 KB framebuffer -> H rows of W pixels. Column-major: byte x*8 + (y>>3), bit y&7."""
    return [[(fb[x * 8 + (y >> 3)] >> (y & 7)) & 1 if x * 8 + (y >> 3) < len(fb) else 0
             for x in range(W)] for y in range(H)]


def render_screen(rows) -> str:
    glyph = {(0, 0): " ", (1, 0): "▀", (0, 1): "▄", (1, 1): "█"}
    return "\n".join("".join(glyph[(rows[y][x], rows[y + 1][x])] for x in range(W)).rstrip()
                     for y in range(0, H, 2))


class PyramidError(RuntimeError):
    pass


@register("pyramid")
class Pyramid(RemotePanel, Monitor, Firmware):
    """Squarp Pyramid on PyraOS 4.03-M2, over a Port (`send`/`recv`). Pass `port=None` for firmware-only use."""

    def __init__(self, port=None, reply_timeout: float = 1.0, settle: float = 0.3, tap: float = 0.05):
        self.port = port
        self.reply_timeout = reply_timeout
        self.settle = settle
        self.tap = tap                  # a mode button switches only when let go within about 0.1 s

    # -- transport helpers
    def _send(self, op, payload=()):
        self.port.send(bytes(frame(op, payload)))

    def _await(self, want_op, timeout=None) -> bytes | None:
        end = time.monotonic() + (self.reply_timeout if timeout is None else timeout)
        while (left := end - time.monotonic()) > 0:
            m = self.port.recv(left)
            if m is None:
                continue
            p = parse(m)
            if p is not None and p[0] == want_op:
                return decode_bytes(p[1])
        return None

    def _drain(self):
        while self.port.recv(0) is not None:
            pass

    # -- Monitor
    def peek(self, addr: int, length: int) -> bytes:
        out = bytearray()
        got = 0
        while got < length:
            n = min(PEEK_CAP, length - got)
            for _ in range(2):                  # while notes or clock go out over USB a reply can be lost; ask once more
                self._drain()
                self._send(PEEK, [*septets(addr + got, 5), *septets(n, 2)])
                data = self._await(PEEK_DATA)
                if data is not None:
                    break
            else:
                raise PyramidError(f"no PEEK reply for {addr + got:#010x} (+{n})")
            out += data[:n]
            got += len(data[:n]) or n
        return bytes(out)

    def poke(self, addr: int, data: bytes) -> None:
        data = bytes(data)
        for i in range(0, len(data), POKE_CAP):
            part = data[i:i + POKE_CAP]
            self._send(POKE, [*septets(addr + i, 5), *septets(len(part), 2), *nibbles(part)])

    def call(self, target: int, arg0: int = 0, arg1: int = 0) -> int:
        self._drain()
        self._send(CALL, [*septets(target, 5), *septets(arg0, 5), *septets(arg1, 5)])
        r = self._await(CALL_RESULT)
        if r is None:
            raise PyramidError(f"no CALL reply from {target:#010x}")
        return int.from_bytes(r[:4], "big")

    def set_flags(self, key_dup=False, sd_dup=False):
        self._send(SET_FLAGS, [(KEY_DUP if key_dup else 0) | (SD_DUP if sd_dup else 0)])

    def ping(self) -> bool:
        try:
            return self.peek(BLOB_BASE, len(BLOB_SIG)) == BLOB_SIG
        except PyramidError:
            return False

    def hw_version(self) -> int:
        return self.call(HW_VERSION_FN) & 0xFF

    # -- RemotePanel
    def keys(self) -> list[str]:
        return key_names()

    def _inject(self, press_type, code=0, release=True):
        self.call(DISPATCH, press_type, code)
        if release:
            time.sleep(self.tap)
            self.call(DISPATCH, press_type - 0x10, code)
            time.sleep(self.settle)

    def press(self, key: str) -> None:
        t, c = key_code(key)
        self._inject(t, c, release=True)

    def turn(self, steps: int, encoder: int = 0, hold: str | None = None) -> None:
        """Turn encoder 0 (main) or 1..5 by `steps` detents (negative: the other way), with key `hold` held down."""
        if not 0 <= encoder <= 5:
            raise ValueError("encoder is 0 (main) .. 5")
        if hold:
            t, c = key_code(hold)
            self.call(DISPATCH, t, c)
            time.sleep(self.tap)
        for _ in range(abs(steps)):
            self.call(DISPATCH, (0x20 if steps > 0 else 0x10) + encoder, 0)
            time.sleep(0.02)
        if hold:
            self.call(DISPATCH, t - 0x10, c)
        time.sleep(self.settle)

    def chord(self, modifier: str, key: str) -> None:
        mt, mc = key_code(modifier)
        t, c = key_code(key)
        self.call(DISPATCH, mt, mc)              # modifier press, no release
        time.sleep(self.settle)
        self._inject(t, c, release=True)
        self.call(DISPATCH, mt - 0x10, mc)       # modifier release

    def read_screen(self) -> list[list[int]]:
        return decode_screen(self.peek(FRAMEBUFFER, FB_LEN))

    def screen_text(self, rows) -> str:
        return render_screen(rows)

    def capture_keys(self, seconds: float = 90.0, on_event=None) -> list:
        events = []
        self.set_flags(key_dup=True)
        try:
            end = time.monotonic() + seconds
            while (left := end - time.monotonic()) > 0:
                m = self.port.recv(left)
                p = parse(m) if m is not None else None
                if p is not None and p[0] == KEY_EVENT:
                    b = decode_bytes(p[1])
                    if len(b) >= 2:
                        events.append((b[0], b[1]))
                        if on_event:
                            on_event(b[0], b[1])
        finally:
            self.set_flags()
        return events

    @staticmethod
    def cli_verbs():
        """`pyramid turn STEPS [--encoder N] [--hold KEY]`"""
        def turn(dev, rest, out):
            opt = dict(zip(rest[1::2], rest[2::2]))
            if len(rest) % 2 == 0 or set(opt) - {"--encoder", "--hold"}:
                raise SystemExit("usage: pyramid turn STEPS [--encoder N] [--hold KEY]")
            dev.turn(int(rest[0]), int(opt.get("--encoder", 0)), opt.get("--hold"))
            out("ok")
        return {"turn": (True, turn)}

    # watch_screen is the generic one from RemotePanel (polls this plugin's read_screen)

    # -- Firmware
    def build_image_file(self, stock_path: str, out_path: str) -> int:
        return fw.build_file(stock_path, out_path)

    def flash_help(self) -> str:
        return fw.FLASH_HELP


# ---- a simulated Pyramid (a Port) for tests -----------------------------------------------------------------
class FakePyramid:
    """A fake Port modelling a Pyramid on PyraOS 4.03-M2: answers PEEK/POKE/CALL/SET_FLAGS and tees keys when
    KEY_DUP is on. `press_physical(type, code)` simulates a panel press."""

    MODE_BYTE: ClassVar[dict] = {0xF0: ord("L"), 0xF1: ord("S"), 0xF2: ord("T"), 0xF3: ord("Q"), 0xF4: ord("F")}

    def __init__(self):
        self.mem = {}
        self.flags = 0
        self.fb = bytearray(FB_LEN)
        self.injected = []
        self.mode = 0xF0
        self._out = []
        for i, b in enumerate(BLOB_SIG):
            self.mem[BLOB_BASE + i] = b
        self._render()

    def _peekbyte(self, a):
        if FRAMEBUFFER <= a < FRAMEBUFFER + FB_LEN:
            return self.fb[a - FRAMEBUFFER]
        if a == FLAGS:
            return self.flags
        return self.mem.get(a, 0)

    def _write(self, addr, data):
        for i, b in enumerate(data):
            a = addr + i
            if FRAMEBUFFER <= a < FRAMEBUFFER + FB_LEN:
                self.fb[a - FRAMEBUFFER] = b
            else:
                self.mem[a] = b
            if a == FLAGS:
                self.flags = b

    def _render(self):
        self.fb[0] = self.MODE_BYTE.get(self.mode, 0)

    def _dispatch(self, type_, code):
        self.injected.append((type_, code))
        if type_ in self.MODE_BYTE:
            self.mode = type_
            self._render()
        return 0

    def press_physical(self, type_, code=0):
        self._dispatch(type_, code)
        if self.flags & KEY_DUP:
            self._out.append(bytes(frame(KEY_EVENT, nibbles(bytes([type_, code])))))

    def send(self, msg):
        p = parse(msg)
        if p is None:
            return
        op, pl = p
        if op == SET_FLAGS and pl:
            self.flags = pl[0] & 0x7F
        elif op == PEEK and len(pl) >= 7:
            addr, n = from_septets(pl[0:5]), min(PEEK_CAP, from_septets(pl[5:7]))
            self._out.append(bytes(frame(PEEK_DATA, nibbles(bytes(self._peekbyte(addr + i) for i in range(n))))))
        elif op == POKE and len(pl) >= 7:
            addr, n = from_septets(pl[0:5]), from_septets(pl[5:7])
            self._write(addr, decode_bytes(pl[7:7 + 2 * n]))
        elif op == CALL and len(pl) >= 15:
            target = from_septets(pl[0:5])
            r0 = (0x84 if target == HW_VERSION_FN else
                  self._dispatch(from_septets(pl[5:10]), from_septets(pl[10:15])) if target == DISPATCH else
                  self.mem.get(target, 0))
            self._out.append(bytes(frame(CALL_RESULT, nibbles(r0.to_bytes(4, "big")))))

    def recv(self, timeout=0):
        return self._out.pop(0) if self._out else None
