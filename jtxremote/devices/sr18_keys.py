"""SR-18 panel keys pressed the way a finger presses them, over the V2.07 monitor's peek and poke alone (no writer
stub, no `call`).

How the app sees a key (read from the 1.02 firmware, and run on a unit through V2.07 on 23 Dec 2026):

- A 1 ms timer interrupt scans the key matrix one row at a time into the **raw rows** `RAW` (0x42EF34, 8 bytes: rows
  0-5 are the 48 keys, active low, byte 6 the footswitch inputs).
- The main loop takes **pressed = raw XOR idle**, where the **idle bytes** `IDLE` (0x42EF3C, 8 bytes) are written
  once, at boot: FF x 6, then the footswitch state at power-on, then 00. Nothing else writes them.
- Its debounce turns that into the **held bitmap** `BITMAP` (0x42EF44, 8 bytes; a released key stays set 30 ms),
  compares it with the **last reported** state `REPORTED` (0x42EF4C, 8 bytes) and sends one key event per pass,
  from the highest changed bit: key-down (0x200000) or key-up (0x200001) with the key's code. Code = bit + 1 =
  row * 8 + column + 1, the numbering `KEYS` uses.

So clearing a key's bit in its idle byte (byte = idle AND NOT (1 << column)) makes the key read as pressed: the
firmware's own debounce gives the real key-down with the held bit already set, and putting the byte back gives the
real key-up, after its 30 ms release hold. Unlike a posted key event, the held bit is real, so a key that tests
whether another is held sees it: MUTE held + DRUM toggles the drum layer's mute (0x42EF00), as on the unit.

Seen on a unit (23 Dec 2026): MUTE's idle bit cleared -> held bitmap byte 5 = 80; DRUM tapped while MUTE was held
-> the drum mute byte 0x42EF00 toggled; every idle byte put back. `VIRTUAL_TESTED` lists those two; every other key
through this path is untested on a unit (PLAY, SONG, DRUMSET, EFFECTS, ERASE, SAVE, SYSSET and REC were seen to
work as posted events, `sr18_writer.TESTED_KEYS`; a press through the idle bytes is what a finger does, so it is not
expected to differ, but it has not been tried).

The rules, all kept here:

- the 8 idle bytes are peeked before the first key goes down, and every byte is put back to what that read said
  (never a hard-coded FF); rows 0-5 that do not read FF refuse (`StuckKey`: an earlier writer left a key held);
- after a flip, at least `FLIP_WAIT` (20 ms; the key-down comes within about 10) before the next change; after a
  restore, at least `RELEASE_WAIT` (50 ms; the key-up comes 30 ms after) before the next;
- several held keys in one row share its byte: each change is computed from the read and the set held now;
- nothing is left flipped: `press`, `chord` and `holding` put every byte back on every path (try/finally), and the
  layer is a context manager whose exit does `release_all`. A byte left flipped is a stuck key until the unit is
  restarted, and a real press of that key then reads as a release;
- RECORD SETUP (9) is refused (it froze the unit, twice, under an older writer; untested since), as is anything that
  is not one of the panel's 48 codes;
- INC (16), DEC (8), PAGE_RIGHT (26) and PAGE_LEFT (34) auto-repeat when held about 400-500 ms: holding one longer
  than `REPEAT_SAFE` (300 ms), or with `key_down`, needs `repeat=True`. While one is down nothing waits on a reply
  longer than `QUICK_REPLY` (its pokes use that reply timeout when the driver has one, and `press` reads no held
  bitmap for it), so a lost reply cannot hold it into its repeat;
- a key is counted as held from just before its flip goes out, and stays counted until a restore of its row has been
  answered: a flip or restore whose reply was lost is put back again by `release_all`, never forgotten;
- only the idle bytes are ever poked: never the held bitmap or the last-reported state (a poke there makes the main
  loop send a spurious key event), never the raw rows.

Keys that do more than a posted event: DRUM / PERC / BASS with MUTE held toggle that layer's mute (MUTE itself has no
key handler); TAP held while INC / DEC or the PAGE keys are pressed edits the tempo (seen by Jonno on the unit); REC,
and PLAY on the Pattern Play page, act only when their own bit is held. STOP (20) tests no held bit: safe.
"""
from __future__ import annotations

import contextlib
import time

from .sr18 import SR18Error

RAW = 0x0042EF34                 # raw key rows, written by the 1 ms scan interrupt (read only)
IDLE = 0x0042EF3C                # idle reference bytes, written once at boot: the only bytes this module pokes
BITMAP = 0x0042EF44              # the debounced held bitmap (read only: a poke there is wiped in one pass)
REPORTED = 0x0042EF4C            # the last reported key state (never poked: a poke sends a spurious event)
KEY_BLOCK = (RAW, 0x0042EF54)    # raw, idle, bitmap, reported
ROWS = 6                         # rows 0-5 hold the 48 keys; byte 6 is the footswitch, byte 7 is 00
IDLE_KEYS = 0xFF                 # what a key row's idle byte reads on a unit with nothing flipped (boot value)
MUTES = 0x0042EF00               # the three layer mute bytes (drum, perc, bass): Setup 0x42EE90 + 0x70
FLIP_WAIT = 0.020                # after a flip, before the next change (>= 10 ms needed)
RELEASE_WAIT = 0.050             # after a restore, before the next change (>= 40 ms needed)
PRESS_HOLD = 0.030               # how long `press` holds a key down
REPEAT_SAFE = 0.300              # an auto-repeat key held longer than this needs repeat=True
REPEATS_AFTER = 0.400            # about when an auto-repeat key starts repeating (400-500 ms on the unit)
QUICK_REPLY = 0.150              # the reply timeout for the pokes of an auto-repeat key (a reply takes ~10 ms)

# The panel's key codes are the firmware's key indices (the boot loader's key-name table, read off line; the app
# numbers them the same way: bit = code - 1). One name per code. Codes 49 (START) and 50 (COUNT) are the footswitch
# inputs, not keys, so they are not here. 19 is PLAY (the PLAY (PAUSE) key) and 20 STOP.
KEYS = {
    "PRESET": 1, "SONG": 2,                                    # SONG: the PATTERN/SONG key
    "NUM1": 3, "NUM2": 4, "NUM3": 5, "NUM4": 6, "NUM5": 7,
    "DEC": 8, "RECSET": 9, "DRUMSET": 10,                      # RECSET: RECORD SETUP, refused (REFUSED_KEYS)
    "NUM6": 11, "NUM7": 12, "NUM8": 13, "NUM9": 14, "NUM0": 15,
    "INC": 16, "EFFECTS": 17, "ERASE": 18, "PLAY": 19, "STOP": 20, "A": 21, "B": 22, "FILL": 23,
    "SAVE": 24, "SYSSET": 25, "PAGE_RIGHT": 26,                # SAVE: SAVE/COPY; SYSSET: SYSTEM SETUP
    "PAD7": 27, "PAD8": 28, "PAD9": 29, "PAD10": 30, "PAD11": 31, "PAD12": 32,
    "STEPEDIT": 33, "PAGE_LEFT": 34,
    "PAD1": 35, "PAD2": 36, "PAD3": 37, "PAD4": 38, "PAD5": 39, "PAD6": 40,
    "REC": 41, "TAP": 42, "DRUM": 43, "PERC": 44, "BASS": 45, "PATPLAY": 46, "ROLL": 47, "MUTE": 48,
}
KEY_NAMES = {v: k for k, v in KEYS.items()}
REFUSED_KEYS = frozenset({9})                                  # RECORD SETUP: froze the unit, twice
AUTO_REPEAT = frozenset({KEYS["INC"], KEYS["DEC"], KEYS["PAGE_RIGHT"], KEYS["PAGE_LEFT"]})
VIRTUAL_TESTED = frozenset({KEYS["MUTE"], KEYS["DRUM"]})       # seen to work through the idle bytes on a unit
LAYER_KEYS = {KEYS["DRUM"]: 0, KEYS["PERC"]: 1, KEYS["BASS"]: 2}


class KeyRefused(SR18Error):
    """A key refused before anything was sent (RECORD SETUP, not a panel code, an auto-repeat hold)."""


class StuckKey(SR18Error):
    """The idle bytes do not read as an untouched unit: a key looks held by an earlier writer. `keys` names them."""

    def __init__(self, msg: str, keys):
        super().__init__(msg)
        self.keys = tuple(keys)


def where(code: int):
    """(row, column) of a key code: bit code-1 of the 48-bit key state."""
    return (code - 1) // 8, (code - 1) % 8


def code_of(key) -> int:
    """A key by name (any case, as in KEYS) or by code, checked: RECORD SETUP (REFUSED_KEYS) and anything that is not
    one of the panel's own codes (1..48) raise before a byte is sent."""
    if isinstance(key, str):
        if key.upper() not in KEYS:
            raise KeyRefused(f"no key {key!r} (the names are in KEYS)")
        code = KEYS[key.upper()]
    else:
        code = key
    if type(code) is int and code in REFUSED_KEYS:
        raise KeyRefused(f"key code {code} has frozen the unit; refused")
    if type(code) is not int or code not in KEY_NAMES:
        raise KeyRefused(f"key code {code!r} is not one of the panel's keys (1..48 in KEYS); refused")
    return code


def held_keys(idle: bytes):
    """The key codes whose idle bit reads cleared in an 8-byte idle read (rows 0-5)."""
    return [r * 8 + c + 1 for r in range(ROWS) for c in range(8) if not idle[r] >> c & 1]


class VirtualKeys:
    """Keys pressed through the idle bytes of `d` (an `SR18`: only `peek` and `poke` are used). `clock` gives
    `sleep` and `monotonic` (the `time` module by default; a test passes the simulator's clock). `verify`: after each
    flip, peek the held bitmap and raise (after putting the byte back) if the unit did not see the key down.

    Use it as a context manager, or call `release_all` in a `finally`: leaving it with a key held is a stuck key."""

    def __init__(self, d, clock=None, verify: bool = True):
        self.d = d
        self.clock = clock if clock is not None else time
        self.verify = verify
        self.idle: bytes | None = None     # the 8 idle bytes as read before the first key went down
        self.held: dict[int, float] = {}   # code -> when its flip went out

    # -- the bytes
    def read_idle(self) -> bytes:
        """Peek the 8 idle bytes (and keep them as the values to restore, when nothing is held). Refuses
        (`StuckKey`) when a key row does not read FF: a key looks held already, by an earlier writer."""
        got = bytes(self.d.peek(IDLE, 8))
        if not self.held:
            stuck = held_keys(got)
            if stuck:
                names = ", ".join(KEY_NAMES.get(c, str(c)) for c in stuck)
                raise StuckKey(f"the idle bytes read {got.hex(' ')}: {names} {'looks' if len(stuck) == 1 else 'look'} held by an earlier writer (the "
                               f"unit treats {'it' if len(stuck) == 1 else 'them'} as held until restarted). Nothing "
                               f"was sent; `clear_stuck()` puts the boot value FF back.", stuck)
            self.idle = got
        return got

    def _row_byte(self, row: int, held) -> int:
        b = self.idle[row]
        for c in held:
            r, col = where(c)
            if r == row:
                b &= ~(1 << col) & 0xFF
        return b

    def _put(self, row: int, held, quick: bool = False) -> None:
        data = bytes([self._row_byte(row, held)])
        if not quick or not hasattr(self.d, "reply_timeout"):
            self.d.poke(IDLE + row, data)
            return
        was = self.d.reply_timeout                 # an auto-repeat key: a lost reply must not hold it into its repeat
        self.d.reply_timeout = min(was, QUICK_REPLY)
        try:
            self.d.poke(IDLE + row, data)
        finally:
            self.d.reply_timeout = was

    # -- keys
    def key_down(self, key, repeat: bool = False, verify: bool | None = None) -> int:
        """Make `key` read as held (its idle bit cleared), then wait `FLIP_WAIT`. Returns its code. An auto-repeat key
        (INC, DEC, the PAGE keys) needs `repeat=True` here, since how long it stays held is up to the caller. `verify`
        (default: the layer's) peeks the held bitmap after the wait."""
        code = code_of(key)
        if code in AUTO_REPEAT and not repeat:
            raise KeyRefused(f"{KEY_NAMES[code]} auto-repeats when held about {REPEATS_AFTER * 1000:.0f} ms: hold it with "
                            f"press(hold=...) up to {REPEAT_SAFE * 1000:.0f} ms, or pass repeat=True")
        if code in self.held:
            return code
        if not self.held:
            self.read_idle()
        row = where(code)[0]
        quick = code in AUTO_REPEAT
        # counted as held before the poke goes out: if the flip lands but its reply is lost, and putting the row back
        # fails too, the key stays counted, so release_all puts it back later (never a byte flipped and forgotten)
        self.held[code] = self.clock.monotonic()
        try:
            self._put(row, self.held, quick)
        except BaseException:
            # the poke may have landed (a lost reply): put the row back as it was, then report the first error
            self.clock.sleep(FLIP_WAIT)
            with contextlib.suppress(Exception):
                self._put(row, set(self.held) - {code}, quick)
                del self.held[code]
            self.clock.sleep(RELEASE_WAIT)
            raise
        self.clock.sleep(FLIP_WAIT)
        if self.verify if verify is None else verify:
            try:
                seen = self.d.peek(BITMAP + row, 1)[0] >> where(code)[1] & 1
            except BaseException:
                with contextlib.suppress(Exception):
                    self.key_up(code)
                raise
            if not seen:
                self.key_up(code)
                raise SR18Error(f"{KEY_NAMES[code]}: the unit's held bitmap did not show the key after "
                                f"{FLIP_WAIT * 1000:.0f} ms (its idle byte was put back)")
        return code

    def key_up(self, key) -> None:
        """Put `key`'s idle bit back (from the read), then wait `RELEASE_WAIT` (the key-up comes 30 ms later). A key
        not held by this layer is left alone. If the poke fails the key stays counted as held (`release_all` tries
        again)."""
        code = code_of(key)
        if code not in self.held:
            return
        rest = set(self.held) - {code}
        self._put(where(code)[0], rest, code in AUTO_REPEAT)
        del self.held[code]
        self.clock.sleep(RELEASE_WAIT)

    def release_all(self) -> None:
        """Put every flipped byte back, one row at a time with `RELEASE_WAIT` after each, last-held first. Every row
        is tried even if one fails; the first error is raised after."""
        first = None
        for code in sorted(self.held, key=self.held.get, reverse=True):
            try:
                self.key_up(code)
            except BaseException as e:       # keep going (even past Ctrl-C): every other row still gets its restore
                first = first or e
        if first is not None:
            raise first

    restore = release_all

    def press(self, key, hold: float = PRESS_HOLD, repeat: bool = False) -> None:
        """Down, hold, up: `hold` seconds held (at least `FLIP_WAIT`). An auto-repeat key held longer than
        `REPEAT_SAFE` needs `repeat=True`. The byte is put back whatever happens."""
        code = code_of(key)
        if code in AUTO_REPEAT and hold > REPEAT_SAFE and not repeat:
            raise KeyRefused(f"{KEY_NAMES[code]} held {hold * 1000:.0f} ms would auto-repeat (from about "
                            f"{REPEATS_AFTER * 1000:.0f} ms): at most {REPEAT_SAFE * 1000:.0f} ms, or repeat=True")
        if code in self.held:
            raise KeyRefused(f"{KEY_NAMES[code]} is held already")
        # an auto-repeat key: no held-bitmap read while it is down (a lost reply would hold it a whole reply timeout)
        try:
            self.key_down(code, repeat=True, verify=False if code in AUTO_REPEAT else None)
            if hold > FLIP_WAIT:
                self.clock.sleep(hold - FLIP_WAIT)
        finally:
            try:
                self.key_up(code)
            except BaseException:
                if code not in self.held:
                    raise
                self.key_up(code)                  # once more at once (the driver has resynced); else release_all

    @contextlib.contextmanager
    def holding(self, *keys, repeat: bool = False):
        """Hold `keys` (in order) for the body; every one of them is let go after, whatever happens."""
        codes = [code_of(k) for k in keys]
        for c in codes:
            if c in AUTO_REPEAT and not repeat:
                raise KeyRefused(f"{KEY_NAMES[c]} auto-repeats when held: pass repeat=True to hold it")
        mine = []
        try:
            for c in codes:
                if c not in self.held:
                    mine.append(c)                 # first: a key_down that fails part-way is let go too
                    self.key_down(c, repeat=True)
            yield self
        finally:
            first = None
            for c in reversed(mine):
                try:
                    self.key_up(c)
                except BaseException as e:
                    first = first or e
            if first is not None:
                raise first

    def chord(self, *keys, hold: float = PRESS_HOLD, repeat: bool = False) -> None:
        """Hold every key but the last, press the last, let go of the rest: `chord("MUTE", "DRUM")` toggles the drum
        layer's mute. The held keys must not auto-repeat (unless `repeat`); the pressed one follows `press`."""
        if len(keys) < 2:
            raise KeyRefused("a chord is two keys or more: the held ones, then the one pressed")
        codes = [code_of(k) for k in keys]
        if len(set(codes)) != len(codes):
            raise KeyRefused("a chord names each key once")
        with self.holding(*codes[:-1], repeat=repeat):
            self.press(codes[-1], hold=hold, repeat=repeat)

    def clear_stuck(self) -> list:
        """For a unit an earlier writer left with a key flipped (`StuckKey`): poke the boot value FF into each key
        row that reads otherwise, with `RELEASE_WAIT` after each. Returns the codes that were held. Only rows 0-5
        (the footswitch byte and byte 7 are never touched)."""
        if self.held:
            raise KeyRefused("keys are held by this layer: release_all() first")
        got = bytes(self.d.peek(IDLE, 8))
        stuck = held_keys(got)
        for r in range(ROWS):
            if got[r] != IDLE_KEYS:
                self.d.poke(IDLE + r, bytes([IDLE_KEYS]))
                self.clock.sleep(RELEASE_WAIT)
        return stuck

    def mutes(self) -> bytes:
        """The three layer mute bytes (drum, perc, bass): one peek."""
        return bytes(self.d.peek(MUTES, 3))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release_all()
        return False
