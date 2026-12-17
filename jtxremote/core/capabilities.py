"""The capabilities a device plugin can expose. jtx-remote's niche is three of them — remote panels, remote
monitors, and custom firmware — not documented-SysEx parameter/preset editing (other toolkits cover that).

A plugin inherits the capability base classes it supports and implements their verbs; the CLI offers a verb only
for a device whose class is an instance of that capability. Each verb maps to a method of the same name
(`read-screen` -> `read_screen`).
"""

from __future__ import annotations

import time


class RemotePanel:
    """Drive the front panel over MIDI: press controls, read the screen, hold chords.

    A device's "screen" is whatever `read_screen` returns (a pixel grid, a character display with a cursor, …);
    `screen_text` renders that same object for a terminal, so the CLI stays device-agnostic. Devices implement the
    verbs they have; the rest keep the `NotImplementedError` below and the CLI reports them as unsupported.
    """

    def keys(self) -> list[str]:
        """The names of the controls that can be pressed."""
        raise NotImplementedError

    def press(self, key: str) -> None:
        """Tap a named control."""
        raise NotImplementedError

    def chord(self, modifier: str, key: str) -> None:
        """Hold `modifier`, tap `key`, release `modifier`."""
        raise NotImplementedError

    def read_screen(self):
        """The display, in whatever form this device uses (pixels, text + cursor, …)."""
        raise NotImplementedError

    def screen_text(self, screen) -> str:
        """Render a `read_screen` result for a terminal."""
        raise NotImplementedError

    def capture_keys(self, seconds: float, on_event=None) -> list:
        """Mirror panel events for `seconds` and return the pairs seen (the 'map' verb). The pair is usually
        `(type, code)`; a device whose events have another shape documents its own and overrides `format_event`."""
        raise NotImplementedError

    def format_event(self, a, b) -> str:
        """One line for a `capture_keys` event, for the 'map' verb's display. The default reads the pair as
        (type, code); a device with a different event shape overrides this."""
        return f"type=0x{a:02x} code=0x{b:02x} ({b})"

    def watch_screen(self, seconds: float, interval: float = 0.3, on_screen=None):
        """Read the screen every `interval`s for `seconds`, calling `on_screen(screen)` on each change. Generic:
        it uses this device's own `read_screen`."""
        last = None
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            screen = self.read_screen()
            if screen != last:
                last = screen
                if on_screen:
                    on_screen(screen)
            time.sleep(interval)
        return last


class Monitor:
    """Read and run a unit's memory over MIDI (usually via a custom firmware)."""

    def ping(self) -> bool:
        """Is the monitor answering?"""
        raise NotImplementedError

    def peek(self, addr: int, length: int) -> bytes:
        raise NotImplementedError

    def poke(self, addr: int, data: bytes) -> None:
        raise NotImplementedError

    def call(self, target: int, arg0: int = 0, arg1: int = 0) -> int:
        raise NotImplementedError


class Firmware:
    """Build and flash a custom firmware image from the owner's own stock image."""

    def build_image_file(self, stock_path: str, out_path: str) -> int:
        """Write the custom image for a stock image; return its length."""
        raise NotImplementedError

    def flash_help(self) -> str:
        """How to flash and revert it."""
        raise NotImplementedError
