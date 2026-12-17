"""Logged front-panel navigation of the E64 (Jonno, 17 Dec 2026: every menu navigation Claude drives is logged, so a
full EOS menu map builds up over time and scripts can rely on it).

`PanelLog(e64, root)` wraps an `E64`: `screen()` reads the screen, `press("disk", "f1")` presses keys by name
(`studiotools.devices.e6400.KEYS`) and logs one record to `root/navlog.jsonl`:

    {"t": ISO time, "os": "4.63", "keys": ["disk", "f1"], "codes": [93, 98], "settle": 1.5,
     "before": SCREEN_ID, "after": SCREEN_ID, "busy": false, "note": "..."}

A screen is kept once under `root/screens/SCREEN_ID.bits` (its 240 x 64 pixels as 1920 bytes, 8 to a byte, MSB first)
and `.png`; SCREEN_ID is the first 16 hex digits of the bits' sha256. `"busy": true` means the unit didn't send a
screen after the keys (it was busy: a disk operation), and "after" is the next screen it did send. Reading the text
off the screens is a separate step (the EOS fonts), so a record names screens, not words.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import time
from pathlib import Path

from . import protocol as eos
from .driver import E6400 as E64
from .protocol import E6400Error as RemoteError
from .protocol import decode_screen, screen_png


class PanelLog:
    def __init__(self, e64: E64, root: Path, os: str | None = None):
        self.e64, self.root, self.os = e64, Path(root), os
        (self.root / "screens").mkdir(parents=True, exist_ok=True)
        self.last: str | None = None

    def _keep(self, rows: list[list[int]]) -> str:
        bits = bytes(int("".join(map(str, rows[r][c:c + 8])).ljust(8, "0"), 2)
                     for r in range(len(rows)) for c in range(0, len(rows[0]), 8))
        sid = hashlib.sha256(bits).hexdigest()[:16]
        p = self.root / "screens" / f"{sid}.bits"
        if not p.exists():
            p.write_bytes(bits)
            (self.root / "screens" / f"{sid}.png").write_bytes(screen_png(rows))
        return sid

    def screen(self, tries: int = 1, wait: float = 15.0) -> str:
        """Read and keep the screen; its id. Retries (waiting `wait` s) while the unit is busy."""
        for k in range(tries):
            try:
                self.e64.close()                         # a session a failed run left open (seen 17 Dec 2026)
                time.sleep(0.3)
                self.e64.open()
                rows = decode_screen(self.e64.screen())
                self.e64.close()
                self.last = self._keep(rows)
                return self.last
            except RemoteError:
                if k == tries - 1:
                    raise
                time.sleep(wait)
        raise RemoteError("no screen")

    def press(self, *keys: str, settle: float = 1.5, note: str = "", busy_tries: int = 20) -> str:
        """Press keys by name, read the screen after `settle` s, log the step; the new screen's id."""
        codes = [eos.KEYS[k] for k in keys]
        before = self.last or self.screen()
        self.e64.close()
        time.sleep(0.3)
        self.e64.open()
        for c in codes:
            self.e64.key(c)
            time.sleep(0.6)
        time.sleep(settle)
        busy = False
        try:
            rows = decode_screen(self.e64.screen())
            self.e64.close()
            after = self.last = self._keep(rows)
        except RemoteError:
            busy = True
            after = self.screen(tries=busy_tries)
        now = datetime.datetime.now().isoformat(timespec="seconds")  # noqa: DTZ005  (local wall-clock, nav log)
        rec = {"t": now, "os": self.os, "keys": list(keys),
               "codes": codes, "settle": settle, "before": before, "after": after, "busy": busy, "note": note}
        with open(self.root / "navlog.jsonl", "a") as f:
            f.write(json.dumps(rec) + "\n")
        return after
