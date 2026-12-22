"""The E6400 driver: one class over a Port that is at once the full driver — remote-panel session, screen,
editor-parameter set/get/select, MIDI Sample Dump, the EOS 4.63 monitor, learned macros — and the RemotePanel +
Monitor + Firmware capability surface the CLI drives.

It takes a Port (`send(bytes)` / `recv(timeout) -> bytes | None`) and an optional `recovery` hook (`heard()` and
`timed_out() -> str`, called around each receive) for a transport that can stall and be recovered. The studio's
network transport and its mio4 watchdog live in the consuming application, not here, so jtx-remote keeps its
BYO-port design and zero runtime dependencies. MIDI Sample Dump uses numpy, the optional `samples` extra, loaded
lazily; the panel/monitor/firmware verbs the CLI uses need none.

Protocol (message forms, ids, screen codec, the monitor, `KEYS`) is in `protocol.py`; a `FakeE64` Port (`sim.py`)
backs the tests. The remote panel is E-mu's "PEPtalk"; it, the editor extras and the monitor are documented, with
prior art credited, at https://github.com/jonnosan/jtx-undocumented-midi-details/tree/main/e6400.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ...core.capabilities import Firmware, Monitor, RemotePanel
from ...core.registry import register
from ...firmware import eos_4_63 as fw
from . import protocol as p

if TYPE_CHECKING:
    import numpy as np

E6400Error = p.E6400Error  # the driver's error (defined in protocol so the codec can raise it too)

DUMP_FIRST_S, DUMP_FRAMES_PER_S = 3.6, 190.0    # a dump's first packet after its header, and its pace (measured)
SCREEN_TOLERANCE = 0.03      # share of screen bytes allowed to differ from a learned macro's screen


def _numpy():
    """numpy, loaded lazily. MIDI Sample Dump moves int16 PCM; numpy is the optional `samples` extra
    (`pip install jtx-remote[samples]`), so the panel/monitor/firmware verbs keep zero runtime dependencies."""
    try:
        import numpy as np
    except ModuleNotFoundError as e:   # pragma: no cover
        raise E6400Error("MIDI Sample Dump needs numpy; install `jtx-remote[samples]`") from e
    return np


@dataclass
class Sampled:
    number: int
    rate: int
    frames: int               # the sample's full length, from the dump header
    data: np.ndarray          # int16, as much as was fetched
    loop: tuple | None = None


@register("e6400")
class E6400(RemotePanel, Monitor, Firmware):
    """An E-mu E6400 (and its Classic E4 siblings) over a Port. `device` is the unit's SysEx device ID
    (Master > MIDI; ours is 0). Panel + editor verbs need stock EOS 4.62; the monitor verbs need EOS 4.63. Pass
    `port=None` for firmware-only use (`keys`, `flash`, `flash-help`)."""

    def __init__(self, port=None, device: int = 0, session: int = 0, timeout: float = 2.0, key_gap: float = 0.08,
                 quiet_gap: float = 4.0, recovery=None):
        self.port = port
        self.device = device
        self.session = session          # the byte the unit echoes in panel replies
        self.timeout = timeout
        self.key_gap = key_gap          # seconds between a key's press, release and the next key
        self.quiet_gap = quiet_gap      # silence that counts as "the unit has stopped sending"
        self.recovery = recovery        # optional transport-recovery hook: .heard() / .timed_out() -> str
        self.log: list = []
        self.dump_until = 0.0           # when a dump the unit last began will have ended (it can't be stopped)
        self._session_open = False

    # ---- plumbing -------------------------------------------------------------------------------------------
    def send(self, msg) -> None:
        msg = bytes(msg)
        self.log.append(msg)
        self.port.send(msg)

    def wait_for(self, match, timeout=None) -> bytes:
        end, heard = time.monotonic() + (self.timeout if timeout is None else timeout), False
        while time.monotonic() < end:
            m = self.port.recv(max(0.0, end - time.monotonic()))
            heard = heard or m is not None
            if m is not None and match(m):
                if self.recovery:
                    self.recovery.heard()
                return m
        note = ""
        if self.recovery and heard:
            self.recovery.heard()
        elif self.recovery:
            note = self.recovery.timed_out()
        raise E6400Error("no reply from the E6400" + note)

    def editor(self, *body) -> bytes:
        return bytes(p.editor(self.device, *body))

    def panel_msg(self, *body) -> bytes:
        return bytes(p.panel(self.device, self.session, *body))

    def _drain(self) -> None:
        while self.port.recv(0) is not None:
            pass

    # ---- Monitor (EOS 4.63) ---------------------------------------------------------------------------------
    def _ask(self, msg, op, timeout=None) -> list:
        self.send(msg)
        m = self.wait_for(lambda m: p.mon_reply(m, self.device) is not None, timeout)
        got, payload = p.mon_reply(m, self.device)
        if got == p.MON_ERROR:
            raise E6400Error(f"the monitor refused op {payload[0] if payload else '?'}")
        if got != op:
            raise E6400Error(f"the monitor answered op {got:#x}, not {op:#x}")
        return payload

    def ping(self) -> bool:
        try:
            self._ask(p.mon_ping(self.device), p.MON_PING, timeout=0.5)
            return True
        except E6400Error:
            return False

    def peek(self, addr: int, length: int) -> bytes:
        out = bytearray()
        while len(out) < length:
            k = min(p.MON_MAX_PEEK, length - len(out))
            a = addr + len(out)
            payload = self._ask(p.mon_peek(self.device, a, k), p.MON_PEEK)
            if p.from7(payload[:5]) != a or p.from7(payload[5:7]) != k or len(payload) != 7 + 2 * k:
                raise E6400Error(f"peek {a:#x}: the reply doesn't match the request")
            out += p.from_nibbles(payload[7:])
        return bytes(out)

    def poke(self, addr: int, data: bytes) -> None:
        data = bytes(data)
        if addr < p.MON_POKE_FLOOR or addr + len(data) > p.MON_TOP:
            raise E6400Error(f"poke {addr:#x}: outside {p.MON_POKE_FLOOR:#x}-{p.MON_TOP - 1:#x}")
        done = 0
        while done < len(data):
            chunk = data[done:done + p.MON_MAX_POKE]
            a = addr + done
            payload = self._ask(p.mon_poke(self.device, a, chunk), p.MON_POKE)
            if p.from7(payload[:5]) != a or payload[7] != sum(chunk) & 0x7F:
                raise E6400Error(f"poke {a:#x}: the sum read back is {payload[7]:#x}, not {sum(chunk) & 0x7F:#x}")
            done += len(chunk)

    def call(self, target: int, arg0: int = 0, arg1: int = 0, timeout=None) -> int:
        """Run the code at `target` as `int f(u8 *msg, int len)`; arg0/arg1 are two 7-bit bytes after the address
        (most routines ignore them). Returns the routine's d0. `timeout` overrides the default for a slow routine."""
        return p.from7(self._ask(p.mon_call(self.device, target, [arg0 & 0x7F, arg1 & 0x7F]), p.MON_CALL, timeout))

    # ---- RemotePanel (stock EOS 4.62) -----------------------------------------------------------------------
    def keys(self) -> list:
        return p.key_names()

    def open(self) -> None:
        """Open a panel session (needed for screen reads; the unit then also reports its own panel's keys)."""
        self.send(self.panel_msg(p.PANEL_OPEN))
        self.wait_for(lambda m: p.is_panel(m) and list(m[5:7]) == [0x7F, 0x11], timeout=5.0)
        self._session_open = True

    def _ensure_open(self) -> None:
        if not self._session_open:
            self.open()

    def close(self) -> None:
        if self._session_open:
            self.send(self.panel_msg(p.PANEL_CLOSE))
            self._session_open = False

    def key(self, code: int) -> None:
        """Press and release a front-panel key by raw code (press() resolves a name first)."""
        for down in (1, 0):
            self.send(self.panel_msg(p.PANEL_KEY, *p.u14(code), down))
            time.sleep(self.key_gap)

    def press(self, key) -> None:
        """Press and release a front-panel key, by name (`keys`) or code."""
        self.key(p.key_code(key))

    def screen(self) -> bytes:
        """The screen as the unit sends it (a `50` reply body); decode_screen() reads it. Assumes a session is
        open (read_screen() opens one and decodes)."""
        self.send(self.panel_msg(p.PANEL_SCREEN))
        m = self.wait_for(lambda m: p.is_panel(m, p.PANEL_SCREEN_REPLY))
        return bytes(m[6:-1])

    def read_screen(self) -> list:
        self._ensure_open()
        return p.decode_screen(self.screen())

    def screen_text(self, rows) -> str:
        return p.render_screen(rows)

    def mirrored_keys(self, timeout: float) -> list:
        """Key events the unit reports from its own panel (code, 1 down / 0 up), within timeout (no auto-open)."""
        out, end = [], time.monotonic() + timeout
        while time.monotonic() < end:
            m = self.port.recv(max(0.0, end - time.monotonic()))
            if m is not None and p.is_panel(m, p.PANEL_KEY) and len(m) >= 10:
                out.append((m[6] | m[7] << 7, m[8]))
        return out

    def capture_keys(self, seconds: float = 90.0, on_event=None) -> list:
        """The `map` verb: keys pressed on the unit's own panel within `seconds`, as (code, 1 down / 0 up) pairs
        (opens a session)."""
        self._ensure_open()
        events = []
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            m = self.port.recv(left)
            if m is not None and p.is_panel(m, p.PANEL_KEY) and len(m) >= 10:
                code, down = m[6] | m[7] << 7, m[8]
                events.append((code, down))
                if on_event:
                    on_event(code, down)
        return events

    def format_event(self, code, down) -> str:
        return f"key=0x{code:02x} {p.KEY_NAMES.get(code, code)} {'down' if down else 'up'}"

    # ---- draw to the LCD (PEPtalk graphics command 0x30) ----------------------------------------------------
    def _gfx(self, body, lock: bool) -> None:
        """Send one 0x30 graphics body (opening a panel session first), optionally bracketed by a screen
        lock/unlock. A draw is transient screen state: it stays until the OS repaints the LCD (a mode change, or
        `press('master')`). Only canvas 1 (the live LCD) is shown."""
        self._ensure_open()
        if lock:
            self.send(self.panel_msg(*p.gfx_lock(p.LIVE_CANVAS, True)))
        self.send(self.panel_msg(*body))
        if lock:
            self.send(self.panel_msg(*p.gfx_lock(p.LIVE_CANVAS, False)))

    def draw_rect(self, x0, y0, x1, y1, fill: bool = True, canvas: int = p.LIVE_CANVAS, lock: bool = False) -> None:
        """Draw a filled (fill=True) or outlined rectangle from (x0,y0) to (x1,y1). The LCD is 240x64."""
        self._gfx(p.gfx_rect(canvas, p.DRAW_FILL if fill else p.DRAW_PEN, x0, y0, x1, y1), lock)

    def draw_text(self, x, y, text, canvas: int = p.LIVE_CANVAS, lock: bool = False) -> None:
        """Draw `text` at (x,y) in the default font (setting a font first can blank it, so this leaves it alone)."""
        self._gfx(p.gfx_string(canvas, x, y, text), lock)

    def draw_bitmap(self, x, y, data, canvas: int = p.LIVE_CANVAS, lock: bool = False) -> None:
        """Draw an inline 16x16 (32 bytes) or 32x32 (128 bytes) 1-bpp bitmap at (x,y)."""
        self._gfx(p.gfx_bitmap(canvas, x, y, bytes(data)), lock)

    def clear_screen(self, canvas: int = p.LIVE_CANVAS, lock: bool = False) -> None:
        """Erase the whole LCD (fill it with the background pattern)."""
        self._gfx(p.gfx_rect(canvas, p.DRAW_ERASE, 0, 0, p.SCREEN_W - 1, p.SCREEN_H - 1), lock)

    @classmethod
    def cli_verbs(cls):
        """The E6400-specific `jtx-remote` verbs (`draw`); see `draw_cli`."""
        from .draw_cli import verbs
        return verbs()

    # ---- editor protocol (product 0x21) ---------------------------------------------------------------------
    def set(self, pid: int, value: int) -> None:
        self.send(bytes(p.param_set(self.device, pid, value)))

    def set_checked(self, pid: int, value: int, tries: int = 3) -> None:
        """set() then read it back (which also paces the stream: the unit drops SysEx that doesn't fit its 1 KB
        queue, and back-to-back sets lost most of a preset). Retries, then raises."""
        got = None
        for _ in range(tries):
            self.set(pid, value)
            try:
                got = self.get(pid)
            except E6400Error:
                continue
            if got == value:
                return
        raise E6400Error(f"parameter {pid}: set {value}, reads back {got}")

    def get(self, pid: int) -> int:
        self.send(bytes(p.param_request(self.device, pid)))
        return p.param_value(self.wait_for(lambda m: p.param_value(m, self.device, pid) is not None),
                             self.device, pid)

    def select(self, preset: int, voice: int | None = None, zone: int | None = None) -> None:
        self.set(p.P_PRESET, preset)
        if voice is not None:
            self.set(p.P_VOICE, voice)
        if zone is not None:
            self.set(p.P_ZONE, zone)

    def sample_name(self, n: int) -> str:
        self.send(self.editor(p.C_SAMPLE_NAME + 1, *p.u14(n)))
        m = self.wait_for(lambda m: p.is_editor(m, self.device, p.C_SAMPLE_NAME) and (m[6] | m[7] << 7) == n)
        return m[8:-1].decode("ascii", "replace").rstrip()

    def new_voice(self, preset: int) -> None:
        """Add a voice to the preset (editor `20`); it's then the last voice."""
        self.send(self.editor(p.C_NEW_VOICE, *p.u14(preset)))

    # ---- MIDI Sample Dump (universal 7E) ---------------------------------------------------------------------
    def send_sample(self, n: int, data, rate: int = 44100, loop: tuple | None = None) -> float:
        """Send 16-bit mono `data` to the unit as sample n (MIDI Sample Dump, handshaked). Returns the seconds
        taken (~50 s per second of 44.1 kHz audio). The unit stores a received sample one word late, so the data
        goes one word early with two words of padding (frames 0 and 1 land as 0, the sample is 2 frames longer).
        Loop points are stored as sent. The rate goes as a whole-ns period (44,100 Hz stores as 44,099; 4.63's
        monitor can fix it). The sample still has to be put in a preset (new_voice + set(38, n)) before it plays."""
        np = _numpy()
        d = self.device
        early = np.concatenate([np.asarray(data, dtype=np.int32)[1:], np.zeros(3, np.int32)])
        words = (early + 0x8000).astype(np.uint32)

        def b21(v):
            return [v & 0x7F, (v >> 7) & 0x7F, (v >> 14) & 0x7F]
        ls, le = loop if loop else (0, 0)
        t0 = time.monotonic()
        header = bytes([0xF0, 0x7E, d, 0x01, *p.u14(n), 16, *b21(round(1e9 / rate)), *b21(len(words)),
                        *b21(ls), *b21(le), 0x00 if loop else 0x7F, 0xF7])
        for tries in range(3):
            self.send(header)
            try:
                self._dump_ack("header")
                break
            except E6400Error as x:
                if "CANCEL" in str(x) or tries == 2:
                    raise
        body = []
        for v in words:
            body += [(int(v) >> 9) & 0x7F, (int(v) >> 2) & 0x7F, (int(v) & 3) << 5]
        body += [0] * (-len(body) % 120)
        for k in range(0, len(body), 120):
            kk = (k // 120) & 0x7F
            chunk = body[k:k + 120]
            cs = 0x7E ^ d ^ 0x02 ^ kk
            for b in chunk:
                cs ^= b
            msg = bytes([0xF0, 0x7E, d, 0x02, kk, *chunk, cs & 0x7F, 0xF7])
            for _ in range(5):
                self.send(msg)
                try:
                    if self._dump_ack(f"packet {k // 120}", nak_ok=True):
                        break
                except E6400Error as x:
                    if "CANCEL" in str(x):
                        raise                         # no answer at all: the packet was lost, send it again
            else:
                raise E6400Error(f"sample {n}: packet {k // 120} refused 5 times")
        return time.monotonic() - t0

    def _dump_ack(self, what: str, nak_ok: bool = False) -> bool:
        """Wait for the unit's handshake: True on ACK, False on NAK (if nak_ok); WAIT extends the wait."""
        kinds = {0x7C: "WAIT", 0x7D: "CANCEL", 0x7E: "NAK", 0x7F: "ACK"}
        m = self.wait_for(lambda m: m[:2] == bytes([0xF0, 0x7E]) and len(m) >= 6 and m[3] in kinds, self.timeout)
        while m[3] == 0x7C:
            m = self.wait_for(lambda m: m[:2] == bytes([0xF0, 0x7E]) and len(m) >= 6 and m[3] in (0x7D, 0x7E, 0x7F),
                              4 * self.timeout)
        if m[3] == 0x7F:
            return True
        if m[3] == 0x7E and nak_ok:
            return False
        raise E6400Error(f"sample dump {what}: {kinds[m[3]]}")

    def quiet(self, gap: float | None = None, limit: float = 900.0) -> None:
        """Wait until nothing has arrived for `gap` seconds (e.g. the rest of a dump the unit is still sending)."""
        gap = self.quiet_gap if gap is None else gap
        limit = max(limit, self.dump_until - time.monotonic() + 30.0)
        end, last = time.monotonic() + limit, time.monotonic()
        while time.monotonic() < end:
            if self.port.recv(0.05) is not None:
                last = time.monotonic()
            elif time.monotonic() - last >= gap:
                return
        raise E6400Error("the E6400 kept sending")

    def dump(self, n: int, max_frames: int | None = None) -> Sampled:
        """Fetch sample n by MIDI Sample Dump. While it sends a dump the unit ignores incoming MIDI: wait for quiet
        first, ACK anyway, and with max_frames let the rest of the dump go by rather than CANCEL. Raises on a
        missing packet (retry the sample)."""
        np = _numpy()
        d = self.device
        self.quiet()
        self.send(bytes([0xF0, 0x7E, d, 0x03, *p.u14(n), 0xF7]))
        h = self.wait_for(lambda m: m[:2] == bytes([0xF0, 0x7E]) and m[3] == 0x01, timeout=8.0)
        bits = h[6]
        period = h[7] | h[8] << 7 | h[9] << 14
        frames = h[10] | h[11] << 7 | h[12] << 14
        ls = h[13] | h[14] << 7 | h[15] << 14
        le = h[16] | h[17] << 7 | h[18] << 14
        loop = None if h[19] == 0x7F else (ls, le)
        self.dump_until = time.monotonic() + DUMP_FIRST_S + frames / DUMP_FRAMES_PER_S
        if bits != 16:
            raise E6400Error(f"sample {n}: {bits}-bit dumps aren't handled")
        rate = round(1e9 / period) if period else 44100
        for std in (44100, 48000, 22050, 24000, 32000):       # the period is whole ns: snap to the real rate
            if abs(rate - std) <= std * 0.001:
                rate = std
        want = frames if max_frames is None else min(frames, max_frames)
        words, k, first = [], -1, True
        self.send(bytes([0xF0, 0x7E, d, 0x7F, 0x00, 0xF7]))            # ACK the header (ignored by the unit)
        while len(words) < want:
            try:
                pkt = self.wait_for(lambda m: m[:2] == bytes([0xF0, 0x7E]) and m[3] == 0x02,
                                    timeout=8.0 if first else 3.0)
            except E6400Error:
                if len(words) >= frames - 40:      # the unit leaves out a last packet that would hold a few words
                    break
                raise
            first = False
            if k >= 0 and pkt[4] != (k + 1) & 0x7F:
                raise E6400Error(f"sample {n}: packet {(k + 1) & 0x7F} lost (got {pkt[4]})")
            k = pkt[4]
            body = pkt[5:125]
            for i in range(0, 120, 3):
                words.append(body[i] << 9 | body[i + 1] << 2 | body[i + 2] >> 5)
            self.send(bytes([0xF0, 0x7E, d, 0x7F, k, 0xF7]))
        if want < frames:
            self.quiet()                                            # it sends the rest regardless
        words += [0x8000] * (want - len(words))     # (silence) for a left-out last packet
        data = (np.array(words[:want], dtype=np.int32) - 0x8000).astype(np.int16)
        return Sampled(n, rate, frames, data, loop)

    # ---- Firmware -------------------------------------------------------------------------------------------
    def build_image_file(self, stock_path: str, out_path: str) -> int:
        return fw.build_file(stock_path, out_path)

    def flash_help(self) -> str:
        return fw.FLASH_HELP


# ---- learned macros (key presses recorded from the unit's own panel, each with the screen it led to) --------
@dataclass
class Macro:
    name: str
    steps: list               # {"key": code, "screen": hex}

    def run(self, e64: E6400, check=True, settle: float = 0.15) -> None:
        """check: True every step's screen, "last" only the last one's (a screen read is ~0.7 s of MIDI)."""
        for i, st in enumerate(self.steps):
            e64.key(st["key"])
            time.sleep(settle)
            want = check is True or (check == "last" and i == len(self.steps) - 1)
            if want and st.get("screen"):
                d = p.screen_diff(e64.screen(), bytes.fromhex(st["screen"]))
                if d > SCREEN_TOLERANCE:
                    raise E6400Error(f"macro {self.name!r} step {i + 1} (key {st['key']}): the screen isn't the "
                                     f"learned one ({d:.0%} differs). Stopped; check the unit.")


def learn(e64: E6400, name: str, done) -> Macro:
    """Record keys pressed on the unit until done() returns True, with a screen snapshot after each key."""
    steps = []
    while not done():
        for code, down in e64.mirrored_keys(0.5):
            if not down:
                time.sleep(0.15)
                steps.append({"key": code, "screen": e64.screen().hex()})
    return Macro(name, steps)


DEFAULT_MACROS = {"arm": Macro("arm", [{"key": 106}]), "keep": Macro("keep", [{"key": 104}])}


def load_macros(path: Path) -> dict:
    if not path.exists():
        return {}
    return {k: Macro(k, v) for k, v in json.loads(path.read_text()).items()}


def save_macros(path: Path, macros: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({k: m.steps for k, m in macros.items()}, indent=1))


def press(e64: E6400, *keys, gap: float = 0.25) -> None:
    """Press panel keys one after another, `gap` seconds apart (the unit drops keys sent faster than it redraws)."""
    for k in keys:
        e64.key(k)
        time.sleep(gap)
