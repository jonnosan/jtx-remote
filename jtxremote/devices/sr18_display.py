"""SR-18 screen indicators and panel lights, read over the V2.07 monitor with three peeks (no writer, no call).

Where the 1.02 app keeps them (read from the firmware off line on 23 Dec 2026; **not yet read on a unit**):

- The display model at 0x42EB30 and a copy of what is on the glass now at 0x42EB60 have the same 48-byte layout
  (`panel\\display.c`): field 0, 8 dot-matrix characters at +0x00 (NUL at +0x08); field 1, 6 characters at +0x09
  (NUL at +0x0F); field 2, the 2-digit 7-segment number at +0x10 (pattern or song number); field 3, the 3-digit
  7-segment number at +0x13 (the tempo when the TEMPO indicator is on, the page number when PAGE is); the cursor in
  field 0 at +0x17 (0xFF: none); then two u32 indicator words at +0x28 (bits 0-31) and +0x2C (bits 32-43).
  The glass copy has the battery warning and the error messages already put over the text, so it is the one to show.
- The blink mask over word 0 is a u32 at 0x42EB94 (inside the overlay block at 0x42EB90). The only segments that
  flash are DRUMS, PERC and BASS: a muted layer's bit is forced on and put in the mask.
- The panel lights: one state byte each at 0x42ECE8 (25 of them; `panel\\panel.c`): 0 off, 1 on, 3 a timed pulse,
  5 blinking (bit 0 the phase). Decoded as: bit 2 set, blinking; else bit 0, lit. LED 24 is a virtual one for REC
  (practice and confirm prompts): LED 8, REC, shows it whenever it is not 0.

The read set (`READS`): the model's two words with the glass text after them (0x42EB58, 32 bytes), the blink mask (4),
the light states (25). The lit-now copies (the glass words at 0x42EB88, the light bitmap at 0x42EBF0) are not read:
at a few reads a second they alias against the blinking; the reader runs its own blink clock from the mask and the
states. The TEMPO light's pulses (10-60 ms a beat) are too short to catch: draw it from the tempo and the run flag.

What each indicator bit is called is inferred from where it sits on the glass and which pages set it (the code that
sets each bit is read); bits 18 and 23 have no known glass text (`EQ_COMP`, `REVERB` are guesses). Bits 3 and 27 are
written together (0x08000008, `ui\\uidrumset.c`) and light DRUMSET EDITED on the DRUM SET and EFFECTS pages once the
current kit is edited (seen on a unit, 25 Dec 2026: with COMP/EQ and REVERB also lit, so bits 18 and 23 are those two
words, which one each still unknown). Which light is which comes from the key codes; LEDs 7, 9, 15, 17 are never
addressed. Whether the SR-18's pads have lights at all is not checked.
"""
from __future__ import annotations

import struct

MODEL = 0x0042EB30          # the display model (what the app has built)
GLASS = 0x0042EB60          # what is on the glass now (overlays put in)
WORDS = MODEL + 0x28        # 0x42EB58: word 0, word 1 of the model, then the glass text
BLINK = 0x0042EB94          # u32 blink mask over word 0
LEDS = 0x0042ECE8           # 25 light state bytes
LED_COUNT = 25

READS = ((WORDS, 32), (BLINK, 4), (LEDS, LED_COUNT))

# word 0, bit -> name (labels inferred; the bits' setters read from the code). Bits 14, 17 (XR20 only) and 31 (a
# flag, no segment) are left out.
WORD0 = {
    0: "RECORD", 1: "SYSTEM", 2: "PAGE", 3: "DRUMSET_EDITED_3", 4: "TEMPO", 5: "SONG", 6: "PRESET", 7: "PATTERN",
    8: "USER", 9: "QUANTIZE", 10: "SETUP", 11: "PERC", 12: "DRUMS", 13: "SWING", 15: "DRUM_SET", 16: "STEP_EDIT",
    18: "EQ_COMP", 19: "BASS", 20: "OCTAVE", 21: "FILL_2", 22: "USER_2", 23: "REVERB", 24: "PTN_PLAY", 25: "B_2",
    26: "A_2", 27: "DRUMSET_EDITED_27", 28: "A", 29: "B", 30: "FILL",
}
# word 1 bits 0-5: the quantize glyph; 6-9: the swing value; 10/11: octave -1/+1 (all read from the code)
QUANTIZE = {0x01: "1/4", 0x11: "1/4T", 0x09: "1/8", 0x19: "1/8T", 0x0D: "1/16", 0x1D: "1/16T", 0x0F: "1/32",
            0x1F: "1/32T", 0x20: "OFF"}
SWING = {0x200: "OFF", 0x080: "54%", 0x040: "58%", 0x100: "62%"}
LED_NAMES = {0: "TEMPO", 1: "FILL", 2: "A", 8: "REC", 10: "B", 16: "PLAY", 18: "MUTE"}
PAD_LEDS = (6, 5, 4, 14, 13, 12, 22, 21, 20, 3, 11, 19)   # pads 1..12 -> light (the app's table at 0x426630)
VIRTUAL_REC = 24
DIGITS = "0123456789-"


def _text(raw: bytes) -> str:
    """Dot-matrix text: bit 7 dropped, printable ASCII kept, anything else (the NUL ends among them) a space."""
    return "".join(chr(c & 0x7F) if 32 <= (c & 0x7F) < 127 else " " for c in raw)


def _digits(raw: bytes) -> str:
    """A 7-segment field shows 0-9 and '-' only; anything else is blank."""
    return "".join(chr(c) if chr(c) in DIGITS else " " for c in raw)


def _mode(v: int) -> str:
    return "blink" if v & 4 else ("on" if v & 1 else "off")


def decode(words_glass: bytes, blink: bytes, leds: bytes) -> dict:
    """The three reads (`READS`, in order) as the screen and the lights: plain values, JSON-ready."""
    if len(words_glass) != 32 or len(blink) != 4 or len(leds) != LED_COUNT:
        raise ValueError("decode needs 32, 4 and 25 bytes")
    w0, w1 = struct.unpack_from("<II", words_glass, 0)
    g = words_glass[8:32]
    mask = struct.unpack("<I", blink)[0] & w0
    st = list(leds)
    if st[VIRTUAL_REC]:
        st[8] = st[VIRTUAL_REC]
    q = w1 & 0x3F
    s = w1 & 0x3C0
    return {
        "field0": _text(g[0:8]),
        "field1": _text(g[9:15]),
        "field2": _digits(g[16:18]),
        "field3": _digits(g[19:22]),
        "cursor": None if g[23] >= 0x80 else g[23],
        "word0": w0,
        "word1": w1,
        "blink": mask,
        "indicators": {name: ("blink" if mask >> bit & 1 else "on") for bit, name in sorted(WORD0.items()) if w0 >> bit & 1},
        "quantize": None if q == 0 else QUANTIZE.get(q, f"0x{q:02x}"),
        "swing": None if s == 0 else SWING.get(s, f"0x{s:03x}"),
        "octave": "+1" if w1 & 0x800 else ("-1" if w1 & 0x400 else None),
        "leds": {name: _mode(st[i]) for i, name in sorted(LED_NAMES.items())},
        "pads": [_mode(st[i]) for i in PAD_LEDS],
    }


def read_display(d) -> dict:
    """Three peeks (`READS`), decoded. `d` is an `SR18` (anything with `peek(addr, n)`)."""
    return decode(*(bytes(d.peek(a, n)) for a, n in READS))
