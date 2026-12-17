"""The E64 sequencer's setup pages over the remote panel: Sequence Clock (where the cursor is, what the tempo reads,
setting the tempo), Sequence Input (Quantize Input) and the Loop Region dialog. BACKLOG E1; read on the unit
14 Dec 2026. The Loop Region part (BACKLOG E11) is written from one screen of the dialog and is untested on the unit.

The page (Master > Sequencer F5 > Setup F3 > Clock F2) has five fields:

    Clock Source : Internal      Tempo Cntrl : Tempo Track | Screen Value
                                 Tempo       : 20-240        (greyed, and skipped by the cursor, on Tempo Track)
    MIDI Clock Out : Off         Meter       : 4 / 4         (the same)

After power-on it opens with the cursor on **Clock Source**, and after that wherever the cursor was left, so an Inc
or Dec sent blind changes whatever is there (the clock source, on 13 Dec 2026). Tempo Cntrl is a two-value list, not
a toggle: **Dec gives Screen Value, Inc gives Tempo Track**. So nothing here presses Inc or Dec before it has read
the screen and found the cursor on the field it means.

The cursor keys, as seen: Right steps through the fields in reading order (Clock Source, Tempo Cntrl, Tempo, MIDI
Clock Out, Meter); Up and Down move within the right-hand column, and Down from MIDI Clock Out lands on Tempo Cntrl.
"""
from __future__ import annotations

import hashlib
import time
from typing import NamedTuple

from .protocol import (
    K_DEC,
    K_DOWN,
    K_EXIT,
    K_F,
    K_INC,
    K_MASTER,
    K_RIGHT,
    K_UP,
    decode_screen,
)
from .protocol import E6400Error as RemoteError

TEMPO_RANGE = (20, 240)                 # the field stops at both (tried on the unit)
# value fields, as (x0, y0, x1, y1) on the 240 x 64 screen; the cursor shows as the field inverted
FIELDS = {"source": (73, 25, 107, 35), "cntrl": (168, 25, 229, 35), "tempo": (168, 36, 229, 46),
          "clockout": (73, 47, 107, 57)}
# from each field, the key that leads towards Tempo Cntrl (from anywhere else, e.g. Meter: Up)
TOWARDS_CNTRL = {"source": K_RIGHT, "clockout": K_DOWN, "tempo": K_UP}
# the digits of the screen's font over rows 37-43, each column a number (bit 0 = the top row)
DIGITS = {(62, 65, 65, 62): 0, (2, 127): 1, (98, 81, 73, 70): 2, (34, 65, 73, 54): 3, (24, 20, 18, 127): 4,
          (39, 69, 69, 57): 5, (62, 69, 69, 56): 6, (1, 113, 13, 3): 7, (54, 73, 73, 54): 8, (14, 81, 81, 62): 9}
PAGE_KEYS = (K_EXIT, K_EXIT, K_EXIT, K_MASTER, K_F[5], K_F[3], K_F[2])


class SeqClockError(RemoteError):
    pass


SCREEN_WAIT_S = 8.0     # a screen request is answered only once the keys before it are drawn: 0.74 s for the reply
                        # itself, up to 5.6 s after the seven keys that open a page (measured 14 Dec 2026)


def read_screen(e) -> list[list[int]]:
    """The screen as it is now, as rows of 0/1. The unit answers a screen request only when it has drawn the keys
    sent before it, so a reply can take seconds; one that outlasts the wait is then taken for the next request's,
    and every read after it is one key behind (14 Dec 2026: that put an Inc on MIDI Clock Out). So: wait long enough
    for the reply, empty the port before asking, and read until two reads in a row agree."""
    patient = hasattr(e, "timeout")
    was = e.timeout if patient else None
    if patient:
        e.timeout = max(was, SCREEN_WAIT_S)
    try:
        last = None
        for _ in range(8):
            time.sleep(0.3)
            while e.port.recv(0.05) is not None:
                pass
            try:
                rows = decode_screen(e.screen())
            except RemoteError:
                last = None
                continue
            if rows == last:
                return rows
            last = rows
        raise SeqClockError("the E64's screen didn't settle (or it isn't answering)")
    finally:
        if patient:
            e.timeout = was


def _fill(rows, box) -> float:
    x0, y0, x1, y1 = box
    return sum(rows[y][x] for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)) / ((x1 - x0 + 1) * (y1 - y0 + 1))


def cursor(rows) -> str | None:
    """Which field the cursor is on ("source", "cntrl", "tempo", "clockout"), or None if on none of these (Meter)."""
    on = [name for name, box in FIELDS.items() if _fill(rows, box) > 0.6]
    return on[0] if len(on) == 1 else None


def tempo(rows) -> int | None:
    """The number in the Tempo field, with or without the cursor on it; None if it can't be read (greyed out on
    Tempo Track, or not this page)."""
    x0, _, x1, _ = FIELDS["tempo"]
    lit = _fill(rows, FIELDS["tempo"]) > 0.6
    cols = [sum((rows[y][x] ^ lit) << (y - 37) for y in range(37, 44)) for x in range(x0, x1 + 1)]
    digits, run = [], []
    for c in cols + [0]:
        if c:
            run.append(c)
        elif run:
            digits.append(DIGITS.get(tuple(run)))
            run = []
    if not digits or None in digits or len(digits) > 3:
        return None
    return int("".join(map(str, digits)))


def left_column(rows) -> list[list[int]]:
    """Clock Source and MIDI Clock Out as shown, whether or not the cursor is on one: to see that neither changed."""
    out = []
    for name in ("source", "clockout"):
        x0, y0, x1, y1 = FIELDS[name]
        lit = _fill(rows, FIELDS[name]) > 0.6
        out += [[rows[y][x] ^ lit for x in range(x0, x1 + 1)] for y in range(y0 + 1, y1)]
    return out


def _press(e, key: int) -> list[list[int]]:
    e.key(key)
    return read_screen(e)


def is_page(rows) -> bool:
    """Is this Sequence Clock? Its two field labels' colons are where they should be, and the title rows aren't a
    list or a menu (rows 20-24 are blank between the title and the fields)."""
    return (not any(rows[y][x] for y in range(20, 24) for x in range(20, 220))
            and any(rows[y][x] for y in range(27, 34) for x in range(70, 74))
            and any(rows[y][x] for y in range(27, 34) for x in range(164, 168)))


def open_page(e) -> list[list[int]]:
    """Go to Sequence Clock (wherever the unit is) and read it."""
    for k in PAGE_KEYS:
        e.key(k)
        time.sleep(0.25)
    rows = read_screen(e)
    if not is_page(rows):
        raise SeqClockError("the E64 isn't showing Sequence Clock: nothing changed")
    return rows


def to_cntrl(e, rows) -> list[list[int]]:
    """Move the cursor to Tempo Cntrl with cursor keys only, reading the screen after each."""
    for _ in range(6):
        at = cursor(rows)
        if at == "cntrl":
            return rows
        rows = _press(e, TOWARDS_CNTRL.get(at, K_UP))
    raise SeqClockError("couldn't bring the cursor to Tempo Cntrl: nothing changed")


def set_tempo(e, bpm: int, log=print) -> int:
    """Tempo Cntrl to Screen Value and Tempo to bpm, each step read back from the screen. Returns the tempo the
    screen shows at the end (bpm). Leaves Clock Source and MIDI Clock Out as they were."""
    lo, hi = TEMPO_RANGE
    if not lo <= bpm <= hi:
        raise SeqClockError(f"tempo {bpm}: the E64 takes {lo}-{hi}")
    rows = open_page(e)
    before = left_column(rows)
    try:
        rows = to_cntrl(e, rows)
        rows = _press(e, K_DEC)                          # Screen Value (stays there if it already was)
        rows = _press(e, K_DOWN)
        if cursor(rows) != "tempo":
            raise SeqClockError("Tempo can't be selected: Tempo Cntrl didn't go to Screen Value")
        for _ in range(4):
            now = tempo(rows)
            if now is None:
                raise SeqClockError("can't read the Tempo field")
            if now == bpm:
                break
            for _ in range(abs(bpm - now)):
                e.key(K_INC if bpm > now else K_DEC)
            rows = read_screen(e)
            if cursor(rows) != "tempo":
                raise SeqClockError("the cursor left Tempo while stepping")
        else:
            raise SeqClockError(f"Tempo reads {now} after stepping to {bpm}")
        if left_column(rows) != before:
            raise SeqClockError("Clock Source or MIDI Clock Out changed while setting the tempo: look at the E64's "
                                "Sequence Clock page and put them back (Internal, Off)")
    finally:
        e.key(K_EXIT)
        time.sleep(0.25)
        e.key(K_EXIT)
    log(f"sequencer: Tempo Cntrl Screen Value, Tempo {bpm} (read back)")
    return bpm


def tempo_report(port: str, device: int, bpm: int, opener=None, log=lambda s: None) -> dict:
    """`set_tempo` as one answer, for a command or the phone: {"ok", "tempo" (read back; None if not set),
    "summary"}. A unit that doesn't answer, or a tempo out of range, changes nothing."""
    from . import driver as rem
    try:                                         # no such port is a SystemExit from studiotools.applemidi (hub off)
        e = rem.E64((opener or rem.open_port)(port), device=device, timeout=2.0)
        e.open()
    except (RemoteError, OSError, SystemExit):
        return {"ok": False, "tempo": None,
                "summary": f"the E64 isn't answering on {port} (off, or its MIDI hub is off). Nothing was changed."}
    try:
        got = set_tempo(e, bpm, log)
    except (SeqClockError, RemoteError) as x:
        return {"ok": False, "tempo": None, "summary": str(x)}
    finally:
        try:
            e.close()
        except RemoteError:
            pass
    return {"ok": True, "tempo": got, "summary": f"Tempo {got} (Tempo Cntrl Screen Value), read back from the E64's screen"}


# ---------------------------------------------------------------- Sequence Input (Setup F3 > Input F3)
#     Quantize Input : Yes | No     (Yes after power-on: recorded notes are moved to the grid)
#     Amt            : 1/16
#     Swing          : 50%
INPUT_KEYS = (K_EXIT, K_EXIT, K_EXIT, K_MASTER, K_F[5], K_F[3], K_F[3])
INPUT_FIELDS = {"quantize": (78, 25, 129, 35), "amt": (78, 36, 129, 46), "swing": (78, 47, 129, 57)}
NO = ((127, 3, 12, 48, 127), (56, 68, 68, 56))            # "No" in the screen's font, rows 26-33
YES = ((3, 12, 112, 12, 3), (56, 84, 84, 88), (72, 84, 84, 36))
AMT_16 = ((2, 127), (120, 7), (2, 127), (62, 69, 69, 56))  # "1/16"


def _word(rows, box) -> tuple:
    x0, y0, x1, _ = box
    lit = _fill(rows, box) > 0.6
    cols = [sum((rows[y][x] ^ lit) << (y - (y0 + 1)) for y in range(y0 + 1, y0 + 9)) for x in range(x0, x1 + 1)]
    out, run = [], []
    for c in cols + [0]:
        if c:
            run.append(c)
        elif run:
            out.append(tuple(run))
            run = []
    return tuple(out)


def quantize(rows) -> bool | None:
    """Quantize Input as the Sequence Input page shows it: True (Yes), False (No), None if it reads as neither."""
    return {YES: True, NO: False}.get(_word(rows, INPUT_FIELDS["quantize"]))


def amt_16(rows) -> bool:
    """Does Amt read 1/16 (as it does after power-on)?"""
    return _word(rows, INPUT_FIELDS["amt"]) == AMT_16


def quantize_input(e, on: bool, log=print) -> None:
    """Quantize Input to Yes (recorded notes go to the grid: Amt must read 1/16, and is only read, never changed) or
    No (a recorded song keeps its timing). Inc or Dec is pressed only with the cursor on the field."""
    for k in INPUT_KEYS:
        e.key(k)
        time.sleep(0.25)
    try:
        rows = read_screen(e)
        if quantize(rows) is None:
            raise SeqClockError("the E64 isn't showing Sequence Input: nothing changed")
        if on and not amt_16(rows):
            raise SeqClockError("Sequence Input's Amt isn't 1/16: set it on the E64 (Master, Sequencer, Setup, "
                                "Input); nothing changed")
        for _ in range(3):
            if _fill(rows, INPUT_FIELDS["quantize"]) > 0.6:
                break
            rows = _press(e, K_UP)
        else:
            raise SeqClockError("couldn't bring the cursor to Quantize Input: nothing changed")
        if quantize(rows) is not on:
            rows = _press(e, K_INC if on else K_DEC)
        if quantize(rows) is not on:
            raise SeqClockError(f"Quantize Input didn't go to {'Yes' if on else 'No'}")
    finally:
        e.key(K_EXIT)
        time.sleep(0.25)
        e.key(K_EXIT)
    log(f"sequencer: Quantize Input {'Yes, Amt 1/16' if on else 'No'} (read back)")


def quantize_off(e, log=print) -> None:
    quantize_input(e, False, log)


# ---------------------------------------------------------------- Loop Region (Setup F3 > Loop F5), a dialog
#     Loop Region : Off | On                       soft keys: Cancel F1, AllTime F3, Set F6
#     Start Time  : 0001:01:0000    (bar : beat : tick)
#     End Time    : 0001:01:0000
# UNTESTED ON THE UNIT (BACKLOG E11). Known from the unit: the one screen of 14 Dec 2026 (Off, the cursor on Loop
# Region, both times 0001:01:0000) and, from 11 Dec, that Inc on Loop Region gives On, that two Downs from there reach
# End Time's bar, that Inc and Dec step it and that F6 sets it. Not known: what "On" looks like (anything that isn't
# "Off" is read as On), how the cursor shows on a time (taken to be the same inverted box, over one of the three
# numbers), and what Right does (taken to step to the next number). So the cursor is found by its inverted box
# wherever that is, each time is read as digits, every key is followed by a read, and anything that doesn't read as
# expected ends in Cancel (F1), which leaves the loop as it was.
LOOP_KEYS = (K_EXIT, K_EXIT, K_EXIT, K_MASTER, K_F[5], K_F[3], K_F[5])
LOOP_ROWS = {"region": 15, "start": 26, "end": 37}      # the top row of each field: 11 rows, text from the second
LOOP_X = (62, 140)                                      # where the values are
LOOP_MARK = "00f7b19042621fa2"                          # the dialog's title and soft keys (rows 5-14, 51-63 from x 60)
OFF = ((28, 34, 65, 65, 34, 28), (126, 5), (126, 5))    # "Off" in the screen's font
COLON = (68,)
LOOP_ORDER = ["region", "start", "end"]
MAX_STEPS = 400                                         # Inc or Dec presses in one go


class Loop(NamedTuple):
    on: bool
    start: tuple[int, int, int] | None       # bar, beat, tick; None if it doesn't read as three numbers
    end: tuple[int, int, int] | None
    cursor: tuple[str, int] | None           # ("region", 0), or ("start" | "end", 0 bar | 1 beat | 2 tick); None unknown


def is_loop(rows) -> bool:
    bits = "".join(str(b) for y in (*range(5, 15), *range(51, 64)) for b in rows[y][60:])
    return hashlib.sha1(bits.encode()).hexdigest()[:16] == LOOP_MARK


def _loop_field(rows, y0):
    """One field of the dialog: its glyphs as (first x, last x, columns) with the cursor's box taken off, and the
    box as (first x, last x) or None. The box is the columns lit in both the field's top and bottom rows, which text
    never reaches."""
    x0, x1 = LOOP_X
    box = [x for x in range(x0, x1 + 1) if rows[y0][x] and rows[y0 + 10][x]]
    if box and box[-1] - box[0] + 1 != len(box):
        raise SeqClockError("the Loop Region dialog doesn't read as expected (more than one cursor in a field)")
    lit = set(box)
    cols = [sum((rows[y][x] ^ (x in lit)) << (y - y0 - 1) for y in range(y0 + 1, y0 + 9)) for x in range(x0, x1 + 1)]
    glyphs, run = [], []
    for x, c in enumerate(cols + [0], x0):
        if c:
            run.append(c)
        elif run:
            glyphs.append((x - len(run), x - 1, tuple(run)))
            run = []
    return glyphs, (box[0], box[-1]) if box else None


def loop(rows) -> Loop:
    """The Loop Region dialog as shown: on or off, the two times, where the cursor is."""
    cursors, times = [], {}
    glyphs, box = _loop_field(rows, LOOP_ROWS["region"])
    if not glyphs:
        raise SeqClockError("the Loop Region dialog doesn't read as expected (no On or Off)")
    on = tuple(g for _, _, g in glyphs) != OFF
    if box:
        cursors.append(("region", 0))
    for name in ("start", "end"):
        glyphs, box = _loop_field(rows, LOOP_ROWS[name])
        groups = [[]]
        for g in glyphs:
            if g[2] == COLON:
                groups.append([])
            else:
                groups[-1].append(g)
        ok = len(groups) == 3 and all(grp and all(g[2] in DIGITS for g in grp) for grp in groups)
        times[name] = tuple(int("".join(str(DIGITS[g[2]]) for g in grp)) for grp in groups) if ok else None
        if box:
            over = [i for i, grp in enumerate(groups) if grp and grp[0][0] <= box[1] and box[0] <= grp[-1][1]]
            cursors.append((name, over[0]) if ok and len(over) == 1 else None)
    return Loop(on, times["start"], times["end"], cursors[0] if len(cursors) == 1 else None)


def _loop_to(e, rows, target: tuple[str, int]):
    """Bring the cursor to a field with cursor keys, reading after each: Up and Down between the three rows, Right
    along a time's numbers (no Left key's code is known: from further right, Up or Down and back)."""
    for _ in range(12):
        at = loop(rows).cursor
        if at is None:
            raise SeqClockError("can't find the cursor in the Loop Region dialog")
        if at == target:
            return rows
        a, t = LOOP_ORDER.index(at[0]), LOOP_ORDER.index(target[0])
        if a != t:
            key = K_DOWN if a < t else K_UP
        elif at[1] < target[1]:
            key = K_RIGHT
        else:
            key = K_UP
        rows = _press(e, key)
    raise SeqClockError(f"couldn't bring the cursor to {target[0]} in the Loop Region dialog")


def _loop_number(e, rows, name: str, i: int, want: int):
    """One number of a time (i: 0 bar, 1 beat, 2 tick) stepped to `want` and read back; untouched if it is there."""
    what = f"{'Start' if name == 'start' else 'End'} Time's {('bar', 'beat', 'tick')[i]}"
    for _ in range(4):
        time_ = getattr(loop(rows), name)
        if time_ is None:
            raise SeqClockError(f"can't read {what} in the Loop Region dialog")
        if time_[i] == want:
            return rows
        rows = _loop_to(e, rows, (name, i))
        d = want - time_[i]
        if abs(d) > MAX_STEPS:
            raise SeqClockError(f"{what} reads {time_[i]}: too far from {want} to step; set it on the E64")
        for _ in range(abs(d)):
            e.key(K_INC if d > 0 else K_DEC)
        rows = read_screen(e)
        if not is_loop(rows) or loop(rows).cursor != (name, i):
            raise SeqClockError(f"the cursor left {what} while stepping")
    raise SeqClockError(f"{what} reads {time_[i]} after stepping to {want}")


def set_loop(e, bars: int, log=print) -> None:
    """Loop Region On, from bar 1 to bar 1 + bars (0001:01:0000 to the same in that bar), then Set. Every Inc and Dec
    goes to a field the screen shows the cursor on; if anything reads wrong, Cancel, and the loop is as it was. Ends
    on the sequencer's page (where Set leaves it). Untested on the unit."""
    if bars < 1:
        raise SeqClockError(f"a loop of {bars} bars")
    want = {"start": (1, 1, 0), "end": (1 + bars, 1, 0)}
    for k in LOOP_KEYS:
        e.key(k)
        time.sleep(0.25)
    rows = read_screen(e)
    if not is_loop(rows):
        e.key(K_EXIT)
        time.sleep(0.25)
        e.key(K_EXIT)
        raise SeqClockError("the E64 isn't showing the Loop Region dialog: nothing changed")
    try:
        rows = _loop_to(e, rows, ("region", 0))
        if not loop(rows).on:
            rows = _press(e, K_INC)
            if not is_loop(rows) or not loop(rows).on:
                raise SeqClockError("Loop Region didn't go to On")
        for name in ("start", "end"):
            for i in range(3):
                rows = _loop_number(e, rows, name, i, want[name][i])
        now = loop(rows)
        if not now.on or (now.start, now.end) != (want["start"], want["end"]):
            raise SeqClockError(f"the Loop Region dialog reads {now} after setting it")
    except SeqClockError as err:
        e.key(K_F[1])                                    # Cancel
        time.sleep(0.25)
        raise SeqClockError(f"{err} (cancelled: the loop is as it was)") from None
    e.key(K_F[6])                                        # Set
    if is_loop(read_screen(e)):
        raise SeqClockError("Set (F6) didn't close the Loop Region dialog")
    log(f"sequencer: Loop Region On, bar 1 to bar {1 + bars} (read back, then Set)")
