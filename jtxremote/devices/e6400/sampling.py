"""The E64's own sampling screens, driven remotely: Create Sample (Thresh, Input, ADC Gain, Length), Arm, and the
dialog a take ends in. `e64capture.session` (a synth or drum machine sampled note by note) and `feed` (a bank's sounds
played into the unit) both take their samples with these.

    prep(e64, synth, ...)        # set Create Sample for a run; Normalize off
    set_length(e64, seconds)     # Length, from any screen
    arm(e64, macros)             # Arm, and wait for it to settle
    take_done(e64)               # the take is over (the unit answers again)
    screen_kind(e64)             # "create", "dialog", "other", or None while it is armed or taking
    sample_name(e64, n)          # the kept sample's name, once the unit has processed it

`e64` is a `remote.E64`.
"""
from __future__ import annotations

import time

from .driver import press
from .protocol import (
    K_DEC,
    K_DOWN,
    K_EXIT,
    K_F,
    K_INC,
    K_RIGHT,
    K_SAMPLE_MANAGE,
    K_UP,
    decode_screen,
)
from .protocol import E6400Error as RemoteError


class SamplingError(RemoteError):
    pass


TRIGGER_MARGIN_S = 0.3                # waited past Length, for the threshold trigger's lag
ARM_SETTLE_S = 2.0                    # after Arm, before the note: notes 0.15 s and sometimes 1 s after Arm were missed
                                      # (11 Dec 2026), and an armed E64 that never triggers stops answering SysEx (see prep())

# Driving the E64's sampling screens remotely (EOS 4.62, worked out on the unit 11 Dec 2026; the E6400 write-up,
# "Remote sampling"). Sample Manage (key 89) → New (F3) opens Create Sample with the cursor on Thresh. Its fields:
# down from Thresh: Input, Monitor, ADC Gain; right from Thresh: Source, then down: Length, Trig Key. Values move
# with Dec/Inc (114/115) and stop at their ends, so each is set by stepping to its minimum and then up a known
# count (whatever it was before). A take ends in a dialog (Orig key selected; right → Loop, up → Normalize;
# Dispose F1, Keep F4, Place F6). Arm is F5 on Create Sample.
K_F1, K_F3, K_F5 = K_F[1], K_F[3], K_F[5]
INPUTS = ["left", "right", "both"]                 # Dec order: both → right → left
ADC_MIN, ADC_MAX, ADC_STEP = -18, 30, 2            # dB (manual)
LENGTH_MIN, LENGTH_STEP = 1.0, 0.5                 # seconds: steps seen on the unit; the minimum is 1.0 s (set
                                                   # "1.0" from 0.5 gave 1.49 s takes, 11 Dec 2026)
THRESH_MIN, THRESH_STEP = -60, 3                  # dB: Thresh's bottom and step (seen on the unit 12 Dec 2026)
THRESH_DB = -42                                    # takes start on the hit, not on idle noise (TT-606, 11 Dec 2026);
                                                   # the RAM test put it back to -60, where takes start at Arm

# The soft-key row (screen rows 52-63, x 120-239) of the two screens a take moves between, read on the unit
# 12 Dec 2026: Create Sample (Key F4, Arm F5, Force F6) and the take dialog (Keep F4, Place F6). They differ in 20% of
# these pixels; a screen matches when under 5% differ. **On Create Sample F4 is Key**: it arms on a MIDI note (Trig Key
# C4 = note 72, channel 1) and the E64 then ignores all SysEx until that note comes, so Keep (F4) is only pressed once
# the dialog is seen (12 Dec 2026: an Arm that didn't take, then Keep, left the E64 "Armed on MIDI" all night).
SOFTKEY_ROWS = {
    "create": "400000000440000000044000000004800880000280020000028078000002800900000680020000068040000006800a19100680022ec0068041958c06800c2510068005352006807a5a5206800a3ca00680072520068042521e06800920a0068008a52006804252500680089c40068008a520068041918e06800000400680000000068000000006800000800a800000000a800000000a4ffffffff44ffffffff44ffffffff43ffffffff83ffffffff83ffffffff8",
    "dialog": "400000000400000000004000000004802200000200000000008039000002802400000600000000008025000006802863380600000000008025318c06803094a406000000000080394a52068028f7a406000000000080213a1e068024842406000000000080214a5006802273b80600000000008021358e06800000200600000000008000000006800000200a0000000000800000000a4ffffffff400000000004ffffffff43ffffffff800000000003ffffffff8",
}


EMPTY_SAMPLE = "Empty Sample"          # what the unit names a sample number that holds nothing

def screen_kind(e64) -> str | None:
    """"create" (Create Sample), "dialog" (after a take), "other", or None when the E64 doesn't answer: armed and
    waiting for the threshold, or busy taking."""
    try:
        rows = decode_screen(e64.screen())
    except RemoteError:
        return None
    bits = [b for r in rows[52:64] for b in r[120:240]]
    for kind, hx in SOFTKEY_ROWS.items():
        ref = bin(int(hx, 16))[2:].zfill(len(bits))
        if len(bits) == len(ref) and sum(int(a) != b for a, b in zip(ref, bits)) < 0.05 * len(bits):
            return kind
    return "other"


def arm(e64, macros: dict) -> None:
    """Arm (F5), then wait for it to settle. **Never ask an armed E64 for its screen** (12 Dec 2026: a screen request
    while armed made takes start ~165 ms before the hit, or not end on time); whether the Arm took is checked from
    the screen once the take should be over, before Keep."""
    macros["arm"].run(e64, check="last")
    time.sleep(ARM_SETTLE_S)


def _press(e64, *keys: int, gap: float = 0.3) -> None:
    press(e64, *keys, gap=gap)             # these screens redraw slower than the sequencer's


def _to(e64, value_steps: int, down: int) -> None:
    """Step the current field to its minimum (`down` presses is enough), then up value_steps."""
    _press(e64, *[K_DEC] * down, gap=0.12)
    _press(e64, *[K_INC] * value_steps, gap=0.12)


def create_sample_screen(e64) -> None:
    """Leave whatever screen, then Sample Manage → New (Create Sample), cursor on Thresh."""
    _press(e64, K_EXIT, K_EXIT, K_EXIT, K_SAMPLE_MANAGE, K_F3, gap=0.4)


def input_bars(e64, reads: int = 10) -> tuple[list[float], list[float]]:
    """The Create Sample screen's L and R input bars over `reads` screen reads (each 0-1)."""
    out = ([], [])
    for _ in range(reads):
        try:
            rows = decode_screen(e64.screen())
        except RemoteError:
            continue
        for i, y in enumerate((34, 44)):                     # the bars' middle rows; inside x 66-131
            seg = rows[y][66:132]
            out[i].append(sum(seg) / len(seg))
    return out


def check_quiet(e64, swing: float = 0.15) -> None:
    """Stop before a session if an input bar moves with nothing played (11 Dec 2026: a TT-606 moved to a new spot was
    left running its own pattern, under every take of a pass). Only movement counts: a bar can sit at a steady
    reading with a silent input (seen at 0.33 on R, while a forced take of it was -84 dBFS)."""
    create_sample_screen(e64)
    for name, bar in zip("LR", input_bars(e64)):
        if bar and max(bar) - min(bar) > swing:
            raise SamplingError(f"the E64's {name} input moves with nothing played ({min(bar):.0%}..{max(bar):.0%} of "
                               "the bar): is the instrument running a pattern by itself? Stop it, then run again")


def leave_sampling_screen(e64) -> None:
    """EXIT x3 to the main screen. **Never fetch with Create Sample on screen** (found 11 Dec 2026): its live input
    meters use the voice chip's host port, the same one a sample dump reads RAM through (address at +0x30, words
    from +0x1C, routine 0x10E17C), so meter updates move the read address mid-dump and the data comes back as noise,
    zeros or live input. Headers are right; the stored samples are fine."""
    try:
        e64.open()
        _press(e64, K_EXIT, K_EXIT, K_EXIT, gap=0.4)
        e64.close()
    except RemoteError:
        pass


LENGTH_DOWN = 80                      # Decs that bring Length to its minimum from anywhere (41 s and under)
LENGTH_SLACK = 3                      # extra Decs when the value is known: a lost Inc or Dec doesn't matter


def set_length(e64, length_s: float, from_s: float | None = None) -> None:
    """Create Sample's Length (0.5 s steps), from any screen; leaves Create Sample on screen. It is always stepped
    down to its minimum and up from there (the value can't be read). `from_s` is what this run last set it to: then
    only as many Decs are sent as bring that to the minimum (and a few more), not `LENGTH_DOWN`; and nothing at all
    if it is the same Length (Create Sample is then taken to be on screen already)."""
    steps = round((length_s - LENGTH_MIN) / LENGTH_STEP)
    if from_s is not None and abs(from_s - length_s) < 1e-6:
        return
    down = LENGTH_DOWN if from_s is None else round((from_s - LENGTH_MIN) / LENGTH_STEP) + LENGTH_SLACK
    create_sample_screen(e64)
    _press(e64, K_RIGHT, K_DOWN)                                         # Source, Length
    _to(e64, steps, down)
    create_sample_screen(e64)


def prep(e64, synth=None, channel: int = 1, note: int = 36, input: str = "left", adc_db: int = -6,
         length_s: float = 3.5, normalize_off: bool = True, log=print, thresh_db: int = THRESH_DB) -> None:
    """Set Create Sample for a capture: Input, ADC Gain, Length; then, with a synth to play one test note, take it
    and switch the dialog's Normalize off (it stays off) and Dispose the take. Leaves Create Sample on screen."""
    if input not in INPUTS:
        raise SamplingError(f"input must be one of {INPUTS}")
    if not THRESH_MIN <= thresh_db <= 0 or (thresh_db - THRESH_MIN) % THRESH_STEP:
        raise SamplingError(f"Thresh is {THRESH_MIN}..0 dB in {THRESH_STEP} dB steps")
    if not ADC_MIN <= adc_db <= ADC_MAX or adc_db % ADC_STEP:
        raise SamplingError(f"ADC gain is {ADC_MIN}..{ADC_MAX} dB in {ADC_STEP} dB steps")
    steps = round((length_s - LENGTH_MIN) / LENGTH_STEP)
    if steps < 0 or abs(LENGTH_MIN + steps * LENGTH_STEP - length_s) > 1e-6:
        raise SamplingError(f"Length is {LENGTH_MIN} s and up in {LENGTH_STEP} s steps")
    create_sample_screen(e64)
    _press(e64, K_DOWN)                                                   # Input
    _to(e64, INPUTS.index(input), len(INPUTS))
    _press(e64, K_DOWN, K_DOWN)                                           # Monitor, ADC Gain
    _to(e64, (adc_db - ADC_MIN) // ADC_STEP, (ADC_MAX - ADC_MIN) // ADC_STEP + 1)
    _press(e64, K_UP, K_UP, K_UP)                                         # Thresh
    _to(e64, (thresh_db - THRESH_MIN) // THRESH_STEP, 30)
    _press(e64, K_RIGHT, K_DOWN)                                          # Source, Length
    _to(e64, steps, LENGTH_DOWN)
    log(f"Create Sample: Input {input}, ADC Gain {adc_db:+d} dB, Thresh {thresh_db} dB, Length {length_s} s")
    if normalize_off:
        if synth is None:
            log("Normalize: not changed (it's in the dialog after a take: needs a synth to play a test note)")
        else:
            _press(e64, K_F5, gap=0.8)                                    # Arm
            synth.send(bytes([0x90 | (channel - 1), note, 100]))
            time.sleep(0.1)
            synth.send(bytes([0x80 | (channel - 1), note, 0]))
            time.sleep(length_s + 1.0)
            _press(e64, K_RIGHT, K_UP)                                    # dialog: Orig → Loop → Normalize
            _press(e64, K_DEC, K_DEC, K_DEC, gap=0.12)                    # off is its first value
            _press(e64, K_F1, gap=1.0)                                    # Dispose the test take
            log("Normalize: off (test take disposed)")
    create_sample_screen(e64)


def take_done(e64, wait: float = 6.0) -> bool:
    """True once the E64 answers SysEx again, i.e. the take is over and its dialog is up. An armed E64 that hasn't
    triggered answers nothing (11 Dec 2026)."""
    end = time.monotonic() + wait
    while time.monotonic() < end:
        try:
            e64.sample_name(1)
            return True
        except RemoteError:
            pass
    return False


def sample_name(e64, n: int, tries: int = 5) -> str:
    """The new sample's name, waiting out the E64's processing after Keep (it truncates the take first: a 3.5 s take
    needed more than 2 s on 11 Dec 2026). The unit answers for a sample that isn't there too, with "Empty Sample"
    (measured 14 Dec 2026): that is not a name, so it counts as not there yet."""
    for k in range(tries):
        try:
            name = e64.sample_name(n)
            if name.strip() != EMPTY_SAMPLE:
                return name
        except RemoteError:
            if k == tries - 1:
                raise
        if k == tries - 1:
            raise RemoteError(f"sample {n} isn't on the E64 (it answers \"{EMPTY_SAMPLE}\")")
        time.sleep(1.0)
    raise AssertionError
