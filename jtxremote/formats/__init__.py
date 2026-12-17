"""E-mu E4 / Emulator III bank and disk file formats for the E6400 (and its Classic E4 siblings).

Reverse-engineered, documented at https://github.com/jonnosan/jtx-undocumented-midi-details/tree/main/e6400.
Reading or writing these needs no device. `e4b` sample data uses numpy, which is an **optional extra**
(`pip install jtx-remote[samples]`), loaded lazily, so the panel/monitor/firmware CLI keeps zero runtime
dependencies; `emu3`, `e3bank` and `banklib` are pure standard library.

    e4b       `.E4B` bank files (EOS 4.x): read, write, build presets from samples, floppy sets
    emu3      EMU3 disk images (E4 hard disks / SCSIknife SD images): format, list, add or replace banks
    e3bank    Emulator III / EIIIX / ESI-32 library-CD banks: read presets and samples, write WAVs
    banklib   list the presets in a bank source (.E4B or EMU3 image) and resolve `SOURCE#PRESET`
"""

from __future__ import annotations


class FormatError(ValueError):
    """A bank or disk file that can't be read or built: bad input, the wrong format, or no room for it.

    All of this package's errors (`BankError`, `DiskError`, `E3Error`, `LibraryError`) derive from it, so one
    `except FormatError` catches "a bank/disk file jtx-remote couldn't handle". It is a `ValueError`.
    """
