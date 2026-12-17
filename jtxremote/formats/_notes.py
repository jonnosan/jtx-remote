"""The note-name helpers `e3bank` uses (ported from jtx's `notes.py`)."""

from __future__ import annotations

import re

SHARPS = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
FLATS = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}                      # natural name -> pitch class
ACCIDENTAL = {"#": 1, "b": -1, "": 0}


def number(name: str, lower: bool = True) -> int | None:
    """'C4' / 'F#2' / 'Bb-1' -> the MIDI note (C4 = 60); None when it isn't a note name. lower=False refuses
    'c4' (for notations where a lower-case letter means something else)."""
    m = re.fullmatch(r"([A-Ga-g])([#b]?)(-?\d)" if lower else r"([A-G])([#b]?)(-?\d)", (name or "").strip())
    return PC[m[1].upper()] + ACCIDENTAL[m[2]] + 12 * (int(m[3]) + 1) if m else None


def name(midi: int, flats: bool = False) -> str:
    """61 -> 'C#4' (or 'Db4')."""
    return f"{(FLATS if flats else SHARPS)[midi % 12]}{midi // 12 - 1}"
