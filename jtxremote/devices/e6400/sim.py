"""A simulated E6400 (a Port) for tests: answers Device Inquiry, the remote panel (open/close/key/screen) and the
EOS 4.63 `55 60` monitor (ping/peek/poke/call; RAM 0xF00000-0xFFFFFF only). `press_physical(code, down)` echoes a
panel key when a session is open (for the `map`/capture_keys path). `calls[addr] = fn(body, ln) -> d0` registers a
CALL target. Set `os="4.62"` to model a stock unit that ignores the monitor."""

from __future__ import annotations

from collections import deque
from typing import ClassVar

from .protocol import (
    C_MONITOR,
    DRAW_ERASE,
    DRAW_FILL,
    DRAW_PEN,
    E6400_MODEL,
    EDITOR,
    EMU,
    GFX,
    GFX_BITMAP16,
    GFX_BITMAP32,
    GFX_RECT,
    GFX_STRING,
    LIVE_CANVAS,
    MON_CALL,
    MON_ERROR,
    MON_GATES,
    MON_MAX_PEEK,
    MON_PEEK,
    MON_PING,
    MON_POKE,
    MON_POKE_FLOOR,
    MON_REPLY,
    MON_RESERVED,
    MON_TOP,
    PANEL,
    PANEL_CLOSE,
    PANEL_KEY,
    PANEL_OPEN,
    PANEL_SCREEN,
    PANEL_SCREEN_REPLY,
    encode_screen,
    from7,
    from_nibbles,
    is_editor,
    nibbles,
    panel,
    u14,
    v7,
)

RAM_BASE, RAM_SIZE = 0xF00000, 0x100000
RESERVED_BASE, RESERVED_SIZE = 0xF7B510, 0x8000
MONITOR_VERSION = 1


class FakeE64:
    """A fake Port modelling an E6400 on EOS 4.63 (or stock 4.62 with `os="4.62"`)."""

    SCREEN_W: ClassVar[int] = 240
    SCREEN_H: ClassVar[int] = 64

    def __init__(self, device: int = 0, os: str = "4.63"):
        self.device = device
        self.os = os
        self.session_open = False
        self.ram = bytearray(RAM_SIZE)
        g = MON_GATES - RAM_BASE + MON_RESERVED
        self.ram[g:g + 8] = RESERVED_BASE.to_bytes(4, "big") + RESERVED_SIZE.to_bytes(4, "big")
        self.io: dict = {}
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
        elif cmd == GFX:
            self._graphics(m)                  # draws into self.screen; no reply (as on the unit)
        # PANEL_KEY injections get no reply (as on the unit)

    # -- the 0x30 graphics command: render onto the framebuffer (canvas 1 only, like the unit). Rectangles are
    # exact; the string is a stand-in glyph block (enough to confirm a draw landed), and the bitmap unpacks the
    # inline bits. Other canvases change nothing (only canvas 1 is live).
    def _graphics(self, m) -> None:
        rest = m[6:-1]
        words = [rest[i] | (rest[i + 1] << 7 if i + 1 < len(rest) else 0) for i in range(0, len(rest), 2)]
        if not words:
            return
        sub, args = words[0], words[1:]
        if sub == GFX_RECT and len(args) >= 6:
            canvas, mode, x0, y0, x1, y1 = args[:6]
            if canvas == LIVE_CANVAS:
                self._rect(mode, x0, y0, x1, y1)
        elif sub == GFX_STRING and len(args) >= 3:
            canvas, x, y = args[:3]
            text = args[3:]
            while text and text[-1] == 0:
                text = text[:-1]
            if canvas == LIVE_CANVAS and text:
                self._rect(DRAW_FILL, x, y, x + 6 * len(text) - 1, y + 7)   # a glyph-sized block per character
        elif sub in (GFX_BITMAP16, GFX_BITMAP32) and len(args) >= 4:
            canvas, x, y, index = args[:4]
            side = 16 if sub == GFX_BITMAP16 else 32
            if canvas == LIVE_CANVAS and index == 0:
                self._blit(x, y, side, args[4:])
        # GFX_LOCK (0x10) / GFX_NEW_CANVAS (0x11): no visible effect in the model

    def _rect(self, mode, x0, y0, x1, y1) -> None:
        x0, x1 = sorted((x0, x1))
        y0, y1 = sorted((y0, y1))
        val = 0 if mode == DRAW_ERASE else 1
        for yy in range(max(0, y0), min(self.SCREEN_H, y1 + 1)):
            for xx in range(max(0, x0), min(self.SCREEN_W, x1 + 1)):
                if mode == DRAW_PEN and not (xx in (x0, x1) or yy in (y0, y1)):
                    continue                                   # outline: border pixels only
                self.screen[yy][xx] = val

    def _blit(self, x, y, side, data) -> None:
        for bit in range(side * side):
            byte = data[bit // 8] if bit // 8 < len(data) else 0
            yy, xx = y + bit // side, x + bit % side
            if 0 <= yy < self.SCREEN_H and 0 <= xx < self.SCREEN_W:
                self.screen[yy][xx] = (byte >> (7 - bit % 8)) & 1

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
