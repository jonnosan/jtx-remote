"""E-mu E6400 (and its Classic E4 siblings) plugin.

Capabilities:
- RemotePanel (stock EOS 4.62): press any front-panel key, read the 240x64 screen, watch the keys pressed on the
  unit (the `map` verb). Uses E-mu's "PEPtalk" remote panel, product 0x7F.
- Monitor (EOS 4.63): ping / peek / poke / call, via the `55 60` SysEx monitor. Stock 4.62 ignores it; `ping` says
  whether 4.63 is running.
- Firmware: build the EOS 4.63 installer image from your own stock 4.62 OS floppy image.

The driver also carries the editor-parameter SysEx (select/set/get) and MIDI Sample Dump — the reverse-engineered
protocol, not a GUI patch editor. Protocol tables + screen codec are in `protocol.py`; the driver in `driver.py`;
a `FakeE64` test Port in `sim.py`. Written up, with prior art credited, at
https://github.com/jonnosan/jtx-undocumented-midi-details/tree/main/e6400. (`chord` isn't offered: the panel has
no meaningful key-combination surface.)
"""

import time  # noqa: F401  (tests patch e6400.time.sleep; driver.py shares the stdlib time module)

from .driver import (
    DEFAULT_MACROS,
    E6400,
    Macro,
    Sampled,
    learn,
    load_macros,
    press,
    save_macros,
)
from .protocol import *  # the one-file plugin exposed the whole protocol as e6400.*; keep that surface
from .sim import FakeE64

# The protocol.* names come in via the star above (used as e6400.decode_screen, e6400.KEYS, …); these are the
# driver/sim re-exports, listed so they count as exported rather than unused imports.
__all__ = [
    "DEFAULT_MACROS", "E6400", "FakeE64", "Macro", "Sampled", "learn", "load_macros", "press", "save_macros",
]
