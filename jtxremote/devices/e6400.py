"""E-mu E6400 (and its Classic E4 siblings) plugin.

Capabilities:
- RemotePanel (stock EOS 4.62): press any front-panel key, read the 240x64 screen, watch the keys pressed on the
  unit (the `map` verb). Uses the stock remote panel, "product" 0x7F (`F0 18 7F dd ss ... F7`).
- Monitor (EOS 4.63): ping / peek / poke / call, via the SysEx monitor `F0 18 21 dd 55 60 <op> ... F7`. Stock 4.62
  ignores it; `ping` says whether 4.63 is running.
- Firmware: build the EOS 4.63 installer image from your own stock 4.62 OS floppy image.

The remote panel is E-mu's "PEPtalk" protocol (product 0x7F); it and the monitor are written up, with prior art
credited, at https://github.com/jonnosan/jtx-undocumented-midi-details/tree/main/e6400 (the panel and editor extras
in midi-undocumented.md, the monitor in eos-4.63.md). A `FakeE64` Port backs the tests. (The `chord` panel verb
isn't offered: the E6400's panel has no meaningful key-combination surface.)
"""

from __future__ import annotations

import time
from collections import deque
from typing import ClassVar

from ..core.capabilities import Firmware, Monitor, RemotePanel
from ..core.registry import register
from ..firmware import eos_4_63 as fw

EMU, EDITOR, PANEL = 0x18, 0x21, 0x7F           # maker; the two "products": the editor protocol, the remote panel


# ---- numbers ------------------------------------------------------------------------------------------------
def u14(v: int) -> list[int]:
    """A 14-bit value as two 7-bit bytes, low first (E-mu's form)."""
    v &= 0x3FFF
    return [v & 0x7F, v >> 7]


def v7(value: int, n: int) -> list[int]:
    """value as n 7-bit bytes, least significant first."""
    return [(value >> (7 * i)) & 0x7F for i in range(n)]


def from7(b) -> int:
    """The value of 7-bit bytes, least significant first."""
    return sum((x & 0x7F) << (7 * i) for i, x in enumerate(b))


def nibbles(data) -> list[int]:
    """Each byte as two 7-bit bytes, high nibble first (the monitor's data form)."""
    return [x for b in data for x in (b >> 4, b & 0x0F)]


def from_nibbles(b) -> bytes:
    return bytes(((b[i] << 4) & 0xF0) | (b[i + 1] & 0x0F) for i in range(0, len(b) - 1, 2))


# ---- universal + editor messages --------------------------------------------------------------------------
IDENTITY_REQUEST = [0xF0, 0x7E, 0x7F, 0x06, 0x01, 0xF7]
E6400_MODEL = (0x01, 0x04, 0x06, 0x05)          # family and member in an E6400's Device Inquiry reply


def identity_reply(m):
    """(software version, (family, family, member, member)) if m is a Device Inquiry reply from E-mu, else None."""
    m = list(m)
    if len(m) >= 15 and m[:2] == [0xF0, 0x7E] and m[3:5] == [0x06, 0x02] and m[5] == EMU:
        return bytes(m[10:14]).decode("ascii", "replace"), tuple(m[6:10])
    return None


def editor(device, *body) -> list[int]:
    """An editor message: `F0 18 21 dd 55 <body> F7`."""
    return [0xF0, EMU, EDITOR, device, 0x55, *body, 0xF7]


def is_editor(m, device, cmd=None) -> bool:
    m = list(m[:6])
    return m[:5] == [0xF0, EMU, EDITOR, device, 0x55] and (cmd is None or m[5:6] == [cmd])


# ---- the remote panel (product 7F): `F0 18 7F device session command ... F7` -------------------------------
PANEL_OPEN, PANEL_CLOSE, PANEL_KEY, PANEL_SCREEN_REPLY, PANEL_SCREEN = 0x10, 0x11, 0x40, 0x50, 0x51


def panel(device, session, *body) -> list[int]:
    return [0xF0, EMU, PANEL, device, session, *body, 0xF7]


def is_panel(m, cmd=None) -> bool:
    return len(m) > 6 and list(m[:3]) == [0xF0, EMU, PANEL] and (cmd is None or m[5] == cmd)


# the E6400's front-panel keys by name (`40` key codes; 0x15-0x50 are keyboard notes; read on the unit)
KEYS = {"preset_manage": 88, "sample_manage": 89, "preset_edit": 90, "sample_edit": 91, "master": 92, "disk": 93,
        "exit": 94, "assign1": 95, "assign2": 96, "assign3": 99, "audition": 101,
        "f1": 98, "f2": 100, "f3": 102, "f4": 104, "f5": 106, "f6": 108, "prev_page": 105, "next_page": 107,
        "enter": 109, "up": 110, "left": 111, "right": 112, "down": 113, "dec": 114, "inc": 115,
        **{str(d): 115 + d for d in range(1, 10)}, "0": 126, "minus": 125, "dot": 127}
KEY_NAMES = {v: k for k, v in KEYS.items()}


def key_code(name) -> int:
    """A key by name (KEYS) or by number."""
    if isinstance(name, int):
        return name
    if name.lower() in KEYS:
        return KEYS[name.lower()]
    try:
        return int(name, 0)
    except ValueError:
        raise KeyError(f"no key {name!r} (names: {', '.join(KEYS)})") from None


def key_names() -> list[str]:
    return sorted(KEYS)


# ---- the screen (240x64) ------------------------------------------------------------------------------------
QUADS = " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"


def decode_screen(s) -> list[list[int]]:
    """A screen reply's body (`01 01`, x, y, w, h as 14-bit pairs, then 7 pixels a byte, MSB first, row by row)
    -> rows of pixels, 1 = dark."""
    s = bytes(s)
    if len(s) < 10 or s[:2] != b"\x01\x01":
        raise E6400Error("not a screen dump")
    _x, _y, w, h = (s[2 + 2 * k] | s[3 + 2 * k] << 7 for k in range(4))
    bits = [(b >> (6 - k)) & 1 for b in s[10:] for k in range(7)]
    if not w or not h or len(bits) < w * h:
        raise E6400Error(f"screen dump too short: {len(bits)} bits for {w}x{h}")
    return [bits[r * w:(r + 1) * w] for r in range(h)]


def encode_screen(rows) -> list[int]:
    """decode_screen()'s inverse (the sim uses it)."""
    h, w = len(rows), len(rows[0])
    bits = [b for r in rows for b in r]
    bits += [0] * (-len(bits) % 7)
    data = [int("".join(map(str, bits[i:i + 7])), 2) for i in range(0, len(bits), 7)]
    out = [1, 1]
    for v in (0, 0, w, h):
        out += u14(v)
    return out + data


def render_screen(rows) -> str:
    """Pixel art for a terminal: 2x2 pixels a character (120x32 for the whole screen)."""
    h, w = len(rows), len(rows[0])

    def px(x, y):
        return rows[y][x] if x < w and y < h else 0
    lines = []
    for y in range(0, h, 2):
        cells = [px(x, y) | px(x + 1, y) << 1 | px(x, y + 1) << 2 | px(x + 1, y + 1) << 3 for x in range(0, w, 2)]
        lines.append("".join(QUADS[c] for c in cells).rstrip())
    top, bot, side = "┌" + "─" * (w // 2) + "┐", "└" + "─" * (w // 2) + "┘", "│"
    return "\n".join([top] + [side + ln for ln in lines] + [bot])


# ---- the 4.63 monitor: `F0 18 21 dd 55 60 op ... F7` (eos-4.63.md, "The monitor") --------------------------
C_MONITOR = 0x60
MON_PING, MON_PEEK, MON_POKE, MON_CALL, MON_ERROR = 0x00, 0x01, 0x02, 0x03, 0x7F
MON_REPLY = 0x40                                # added to an op in its reply
MON_MAX_PEEK, MON_MAX_POKE = 120, 249           # bytes per message (EOS drops SysEx over 509 bytes from the 55)
MON_POKE_FLOOR, MON_TOP = 0x200000, 0x1000000   # no poke below (flash, boot ROM); nothing past 0xFFFFFF
MON_GATES = 0xFFC3E0                            # the gate table in RAM (the boot zeroes it)
MON_RESERVED = 0x18                             # gate table +0x18: the reserved RAM block's base, +0x1C its size


def mon_ping(device):
    return editor(device, C_MONITOR, MON_PING)


def mon_peek(device, addr, n):
    return editor(device, C_MONITOR, MON_PEEK, *v7(addr, 5), *v7(n, 2))


def mon_poke(device, addr, data):
    return editor(device, C_MONITOR, MON_POKE, *v7(addr, 5), *v7(len(data), 2), *nibbles(data))


def mon_call(device, addr, args=()):
    """Call addr as `int f(u8 *msg, int len)`; args (7-bit bytes) follow the address in msg."""
    return editor(device, C_MONITOR, MON_CALL, *v7(addr, 5), *args)


def mon_reply(m, device):
    """A monitor reply as (op, payload): op is the request's op (the reply's less 0x40), or MON_ERROR with payload
    [the refused op]. None if m isn't one."""
    m = list(m)
    if not (is_editor(m, device, C_MONITOR) and len(m) >= 8 and m[-1] == 0xF7 and m[6] >= MON_REPLY):
        return None
    op = m[6]
    return (MON_ERROR if op == MON_ERROR else op - MON_REPLY), m[7:-1]


class E6400Error(RuntimeError):
    pass


@register("e6400")
class E6400(RemotePanel, Monitor, Firmware):
    """An E-mu E6400 over a Port (`send`/`recv`). `device` is the unit's SysEx device ID (Master > MIDI; ours is
    0). The panel verbs need stock EOS 4.62; the monitor verbs need EOS 4.63. Pass `port=None` for firmware-only
    use (`keys`, `flash`, `flash-help`)."""

    def __init__(self, port=None, device: int = 0, session: int = 0, reply_timeout: float = 2.0,
                 key_gap: float = 0.08):
        self.port = port
        self.device = device
        self.session = session
        self.reply_timeout = reply_timeout
        self.key_gap = key_gap
        self._session_open = False

    # -- transport helpers
    def _send(self, msg) -> None:
        self.port.send(bytes(msg))

    def _wait_for(self, match, timeout=None) -> bytes:
        end = time.monotonic() + (self.reply_timeout if timeout is None else timeout)
        while (left := end - time.monotonic()) > 0:
            m = self.port.recv(left)
            if m is not None and match(m):
                return m
        raise E6400Error("no reply from the unit")

    def _drain(self):
        while self.port.recv(0) is not None:
            pass

    # -- Monitor (EOS 4.63)
    def _ask(self, msg, op, timeout=None) -> list[int]:
        self._send(msg)
        m = self._wait_for(lambda m: mon_reply(m, self.device) is not None, timeout)
        got, payload = mon_reply(m, self.device)
        if got == MON_ERROR:
            raise E6400Error(f"the monitor refused op {payload[0] if payload else '?'}")
        if got != op:
            raise E6400Error(f"the monitor answered op {got:#x}, not {op:#x}")
        return payload

    def ping(self) -> bool:
        try:
            self._ask(mon_ping(self.device), MON_PING, timeout=0.5)
            return True
        except E6400Error:
            return False

    def peek(self, addr: int, length: int) -> bytes:
        out = bytearray()
        while len(out) < length:
            k = min(MON_MAX_PEEK, length - len(out))
            a = addr + len(out)
            payload = self._ask(mon_peek(self.device, a, k), MON_PEEK)
            if from7(payload[:5]) != a or from7(payload[5:7]) != k or len(payload) != 7 + 2 * k:
                raise E6400Error(f"peek {a:#x}: the reply doesn't match the request")
            out += from_nibbles(payload[7:])
        return bytes(out)

    def poke(self, addr: int, data: bytes) -> None:
        data = bytes(data)
        if addr < MON_POKE_FLOOR or addr + len(data) > MON_TOP:
            raise E6400Error(f"poke {addr:#x}: outside {MON_POKE_FLOOR:#x}-{MON_TOP - 1:#x}")
        done = 0
        while done < len(data):
            chunk = data[done:done + MON_MAX_POKE]
            a = addr + done
            payload = self._ask(mon_poke(self.device, a, chunk), MON_POKE)
            if from7(payload[:5]) != a or payload[7] != sum(chunk) & 0x7F:
                raise E6400Error(f"poke {a:#x}: the sum read back is {payload[7]:#x}, "
                                 f"not {sum(chunk) & 0x7F:#x}")
            done += len(chunk)

    def call(self, target: int, arg0: int = 0, arg1: int = 0, timeout=None) -> int:
        """Run the code at `target` as `int f(u8 *msg, int len)`; arg0 and arg1 are sent as two 7-bit bytes in the
        message after the address (most monitor routines ignore them). Returns the routine's d0. `timeout` (seconds)
        overrides the default for a routine that works before it replies."""
        return from7(self._ask(mon_call(self.device, target, [arg0 & 0x7F, arg1 & 0x7F]), MON_CALL, timeout))

    # -- RemotePanel (stock EOS 4.62)
    def keys(self) -> list[str]:
        return key_names()

    def open(self) -> None:
        """Open a panel session (needed for screen reads; the unit then also reports its own panel's keys)."""
        self._send(panel(self.device, self.session, PANEL_OPEN))
        self._wait_for(lambda m: is_panel(m) and list(m[5:7]) == [0x7F, 0x11], timeout=5.0)
        self._session_open = True

    def _ensure_open(self) -> None:
        if not self._session_open:
            self.open()

    def close(self) -> None:
        if self._session_open:
            self._send(panel(self.device, self.session, PANEL_CLOSE))
            self._session_open = False

    def press(self, key) -> None:
        """Press and release a front-panel key, by name (`keys`) or code."""
        code = key_code(key)
        for down in (1, 0):
            self._send(panel(self.device, self.session, PANEL_KEY, *u14(code), down))
            time.sleep(self.key_gap)

    def read_screen(self) -> list[list[int]]:
        self._ensure_open()
        self._send(panel(self.device, self.session, PANEL_SCREEN))
        m = self._wait_for(lambda m: is_panel(m, PANEL_SCREEN_REPLY), timeout=5.0)
        return decode_screen(bytes(m)[6:-1])

    def screen_text(self, rows) -> str:
        return render_screen(rows)

    def capture_keys(self, seconds: float = 90.0, on_event=None) -> list:
        """Keys pressed on the unit's own panel within `seconds`, as (code, 1 down / 0 up) pairs (needs a session,
        which this opens). This is the `map` verb: press controls on the unit to read their codes."""
        self._ensure_open()
        events = []
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            m = self.port.recv(left)
            if m is not None and is_panel(m, PANEL_KEY) and len(m) >= 10:
                code, down = m[6] | m[7] << 7, m[8]
                events.append((code, down))
                if on_event:
                    on_event(code, down)
        return events

    def format_event(self, code, down) -> str:
        """The `map` verb's line for a panel key event: the E6400 reports (key code, 1 down / 0 up), not a
        (type, code) pair, so name the code and its direction plainly."""
        return f"key=0x{code:02x} {KEY_NAMES.get(code, code)} {'down' if down else 'up'}"

    # watch_screen is the generic one from RemotePanel (polls this plugin's read_screen)

    # -- Firmware
    def build_image_file(self, stock_path: str, out_path: str) -> int:
        return fw.build_file(stock_path, out_path)

    def flash_help(self) -> str:
        return fw.FLASH_HELP


# ---- a simulated E6400 (a Port) for tests -------------------------------------------------------------------
RAM_BASE, RAM_SIZE = 0xF00000, 0x100000
RESERVED_BASE, RESERVED_SIZE = 0xF7B510, 0x8000
MONITOR_VERSION = 1


class FakeE64:
    """A fake Port modelling an E6400 on EOS 4.63: answers Device Inquiry, the remote panel (open/close/key/screen)
    and the `55 60` monitor (ping/peek/poke/call; RAM 0xF00000-0xFFFFFF only). `press_physical(code, down)` echoes
    a panel key when a session is open (for the `map` verb). `calls[addr] = fn(body, ln) -> d0` registers a CALL
    target. Set `os="4.62"` to model a stock unit that ignores the monitor."""

    SCREEN_W: ClassVar[int] = 240
    SCREEN_H: ClassVar[int] = 64

    def __init__(self, device: int = 0, os: str = "4.63"):
        self.device = device
        self.os = os
        self.session_open = False
        self.ram = bytearray(RAM_SIZE)
        g = MON_GATES - RAM_BASE + MON_RESERVED
        self.ram[g:g + 8] = RESERVED_BASE.to_bytes(4, "big") + RESERVED_SIZE.to_bytes(4, "big")
        self.io: dict[int, int] = {}
        self.calls: dict = {}
        self.screen = [[0] * self.SCREEN_W for _ in range(self.SCREEN_H)]
        self._out: deque = deque()

    # -- memory
    def read(self, addr: int, n: int) -> bytes:
        return bytes(self.ram[a - RAM_BASE] if RAM_BASE <= a < RAM_BASE + RAM_SIZE else self.io.get(a, 0)
                     for a in range(addr, addr + n))

    def write(self, addr: int, data: bytes) -> None:
        for i, b in enumerate(data):
            a = addr + i
            if RAM_BASE <= a < RAM_BASE + RAM_SIZE:
                self.ram[a - RAM_BASE] = b
            else:
                self.io[a] = b

    # -- the port side
    def _reply(self, msg) -> None:
        self._out.append(bytes(msg))

    def recv(self, timeout=0):
        return self._out.popleft() if self._out else None

    def press_physical(self, code: int, down: int = 1) -> None:
        if self.session_open:
            self._reply(panel(self.device, self.session_id, PANEL_KEY, *u14(code), down))

    session_id = 0

    def send(self, msg) -> None:
        m = list(msg)
        if is_editor(m, self.device) or is_editor(m, 0x7F):
            if self.os == "4.63" and len(m) > 5 and m[5] == C_MONITOR:
                for r in self._monitor(m):
                    self._reply(r)
        elif m[:3] == [0xF0, EMU, PANEL] and len(m) > 6:
            self._panel(m)
        elif m[:2] == [0xF0, 0x7E] and len(m) >= 6 and m[2] in (self.device, 0x7F) and m[3:5] == [0x06, 0x01]:
            self._reply([0xF0, 0x7E, self.device, 0x06, 0x02, EMU, *E6400_MODEL, *self.os[:4].encode(), 0xF7])

    # -- the remote panel
    def _panel(self, m) -> None:
        dd, ss, cmd = m[3], m[4], m[5]
        self.session_id = ss
        if cmd == PANEL_OPEN:
            self.session_open = True
            self._reply([0xF0, EMU, PANEL, ss, dd, 0x7F, 0x11, 0x00, 0x08, 0xF7])
        elif cmd == PANEL_CLOSE:
            self.session_open = False
        elif cmd == PANEL_SCREEN and self.session_open:
            self._reply([0xF0, EMU, PANEL, dd, ss, PANEL_SCREEN_REPLY, *encode_screen(self.screen), 0xF7])
        # PANEL_KEY injections get no reply (as on the unit)

    # -- the 4.63 monitor (checked in the order the 4.63 code checks it; ln counts from the 55, F7 included)
    def _monitor(self, m) -> list:
        body, ln = m[4:], len(m) - 4
        op = body[2] if ln > 2 else 0xF7
        if op >= MON_REPLY:
            return []
        head = [0xF0, EMU, EDITOR, self.device, 0x55, C_MONITOR]
        err = [[*head, MON_ERROR, op, 0xF7]]
        if ln < 4:
            return err
        if op == MON_PING:
            return [[*head, op | MON_REPLY, MONITOR_VERSION, *v7(MON_GATES, 5), 0xF7]]
        if ln < 9:
            return err
        addr = from7(body[3:8]) & 0xFFFFFF
        if op == MON_CALL:
            fn = self.calls.get(addr)
            d0 = (fn(body, ln) if fn else 0) & 0xFFFFFFFF
            return [[*head, op | MON_REPLY, *v7(d0, 5), 0xF7]]
        if ln < 11:
            return err
        n = from7(body[8:10])
        if (addr + n - 1) & 0xFFFFFFFF >= MON_TOP:
            return err
        if op == MON_PEEK and n <= MON_MAX_PEEK:
            return [[*head, op | MON_REPLY, *body[3:10], *nibbles(self.read(addr, n)), 0xF7]]
        if op == MON_POKE and addr >= MON_POKE_FLOOR and 2 * n + 11 <= ln:
            self.write(addr, from_nibbles(body[10:10 + 2 * n]))
            return [[*head, op | MON_REPLY, *body[3:10], sum(self.read(addr, n)) & 0x7F, 0xF7]]
        return err
