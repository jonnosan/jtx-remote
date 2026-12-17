"""E-mu Orbit 9090 (V2) plugin: its stock front panel over MIDI.

The Orbit answers the Proteus SoundEngine front-panel SysEx (undocumented for the Orbit; written up at
https://github.com/jonnosan/jtx-undocumented-midi-details, orbit-9090/):

    F0 18 0A dd 17 F7        request the screen -> F0 18 0A dd 18 <32 chars> <cursor> <leds> F7
    F0 18 0A dd 19 0s F7     press a switch: 0 Master, 1 Edit, 2 Enter, 3 wheel-1, 4 Cursor, 5 wheel+1

So it has the RemotePanel capability: `press` a switch and `read-screen` (a 2x16 character display with a cursor
and LED states). It has no screen-event tee, so `map` isn't offered; the data wheel is the `down`/`up` switches.
A `FakeOrbit` Port backs the tests.
"""

from __future__ import annotations

import time
from typing import ClassVar

from ..core.capabilities import RemotePanel
from ..core.registry import register

EMU, ORBIT = 0x18, 0x0A
SCREEN_REQUEST, SCREEN_REPLY, SWITCH = 0x17, 0x18, 0x19
# the six panel switches, by name (the data wheel is down/-1 and up/+1)
SWITCHES = {"master": 0, "edit": 1, "enter": 2, "down": 3, "cursor": 4, "up": 5}


def screen_request(device: int = 0) -> list:
    return [0xF0, EMU, ORBIT, device, SCREEN_REQUEST, 0xF7]


def switch_press(switch: int, device: int = 0) -> list:
    if not 0 <= switch <= 5:
        raise ValueError(f"switch must be 0-5, not {switch}")
    return [0xF0, EMU, ORBIT, device, SWITCH, switch, 0xF7]


def parse_screen(msg, device: int = 0):
    """A screen reply -> dict(lines=[16, 16 chars], cursor=0..31 or None, leds=...), else None. Characters 0-7 are
    the Orbit's custom LCD glyphs and come back as control codes."""
    m = list(msg)
    if len(m) < 39 or m[:5] != [0xF0, EMU, ORBIT, device, SCREEN_REPLY] or m[-1] != 0xF7:
        return None
    text = "".join(chr(b & 0x7F) for b in m[5:37])
    leds = m[38] if len(m) > 39 else 0
    return {
        "lines": [text[:16], text[16:]],
        "cursor": m[37] if m[37] < 32 else None,
        "leds": {"master": bool(leds & 1), "edit": bool(leds & 2),
                 "enter": ("off", "on", "flash", "flash")[(leds >> 2) & 3]},
    }


class OrbitError(RuntimeError):
    pass


@register("orbit9090")
class Orbit9090(RemotePanel):
    """An E-mu Orbit 9090 over a Port (`send`/`recv`). `device` is its SysEx device id (ours is 0)."""

    def __init__(self, port=None, device: int = 0, reply_timeout: float = 0.5):
        self.port = port
        self.device = device
        self.reply_timeout = reply_timeout

    def _drain(self):
        while self.port.recv(0) is not None:
            pass

    def keys(self) -> list[str]:
        return list(SWITCHES)

    def press(self, key) -> None:
        sw = SWITCHES.get(key) if isinstance(key, str) else key
        if sw is None:
            try:
                sw = int(key)
            except (TypeError, ValueError):
                raise KeyError(key) from None
        self.port.send(bytes(switch_press(sw, self.device)))

    def read_screen(self):
        self._drain()
        self.port.send(bytes(screen_request(self.device)))
        end = time.monotonic() + self.reply_timeout
        while (left := end - time.monotonic()) > 0:
            m = self.port.recv(left)
            if m is None:
                continue
            s = parse_screen(m, self.device)
            if s is not None:
                return s
        raise OrbitError("no screen reply (is the Orbit's MIDI OUT routed back to this port?)")

    def screen_text(self, screen) -> str:
        if not screen:
            return "(no screen)"
        box = ["+" + "-" * 16 + "+"]
        for line in screen["lines"]:
            box.append("|" + "".join(c if c >= " " else "#" for c in line) + "|")
        box.append("+" + "-" * 16 + "+")
        cur = "none" if screen["cursor"] is None else screen["cursor"]
        leds = screen["leds"]
        box.append(f"cursor {cur}  LEDs: master {leds['master']}, edit {leds['edit']}, enter {leds['enter']}")
        return "\n".join(box)


# ---- a simulated Orbit (a Port) for tests -------------------------------------------------------------------
class FakeOrbit:
    """A fake Port modelling an Orbit's front panel: three edit screens with fields; Cursor steps the field, the
    wheel (down/up) changes the value, or the screen when the cursor is on the title; Master/Edit set the mode."""

    SCREENS: ClassVar[list] = [
        ("FILTER      pri ", "Fc:{0:3d}   Q:{1:2d}  ", [0, 19, 26], [127, 4], [(0, 127), (0, 15)]),
        ("VOLUME          ", "pri:{0:3d} sec:{1:3d}", [0, 20, 28], [100, 90], [(0, 127), (0, 127)]),
        ("LFO1  RT DLY VAR", "    {0:3d} {1:3d} {2:3d}", [0, 20, 24, 28], [40, 0, 0], [(0, 127)] * 3),
    ]

    def __init__(self, device: int = 0):
        self.device = device
        self.page, self.field = 0, 0
        self.values = [list(s[3]) for s in self.SCREENS]
        self.mode = "edit"
        self._out = []

    def _apply(self, switch):
        fields = self.SCREENS[self.page][2]
        if switch == SWITCHES["cursor"]:
            self.field = (self.field + 1) % len(fields)
        elif switch in (SWITCHES["down"], SWITCHES["up"]):
            step = 1 if switch == SWITCHES["up"] else -1
            if self.field == 0:
                self.page = (self.page + step) % len(self.SCREENS)
                self.field = 0
            else:
                lo, hi = self.SCREENS[self.page][4][self.field - 1]
                v = self.values[self.page]
                v[self.field - 1] = max(lo, min(hi, v[self.field - 1] + step))
        elif switch == SWITCHES["master"]:
            self.mode = "master"
        elif switch == SWITCHES["edit"]:
            self.mode = "edit"

    def _reply(self):
        title, line2, fields, _, _ = self.SCREENS[self.page]
        text = (title[:16].ljust(16) + line2.format(*self.values[self.page])[:16].ljust(16))
        cursor = fields[self.field]
        leds = (1 if self.mode == "master" else 0) | (2 if self.mode == "edit" else 0)
        return bytes([0xF0, EMU, ORBIT, self.device, SCREEN_REPLY,
                      *[ord(c) & 0x7F for c in text], cursor, leds, 0xF7])

    def send(self, msg):
        m = list(msg)
        if m[:4] != [0xF0, EMU, ORBIT, self.device] or m[-1] != 0xF7:
            return
        if m[4] == SCREEN_REQUEST:
            self._out.append(self._reply())
        elif m[4] == SWITCH and len(m) >= 6:
            self._apply(m[5])

    def recv(self, timeout=0):
        return self._out.pop(0) if self._out else None
