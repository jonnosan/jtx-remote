"""The capabilities a device plugin can expose. jtx-remote's niche is three of them — remote panels, remote
monitors, and custom firmware — not documented-SysEx parameter/preset editing (other toolkits cover that).

A plugin inherits the capability base classes it supports and implements their verbs; the CLI offers a verb only
for a device whose class is an instance of that capability. Each verb maps to a method of the same name
(`read-screen` -> `read_screen`).
"""

from __future__ import annotations


class RemotePanel:
    """Drive the front panel over MIDI: press controls, read the screen, hold chords."""

    def keys(self) -> list[str]:
        """The names of the controls that can be pressed."""
        raise NotImplementedError

    def press(self, key: str) -> None:
        """Tap a named control."""
        raise NotImplementedError

    def chord(self, modifier: str, key: str) -> None:
        """Hold `modifier`, tap `key`, release `modifier`."""
        raise NotImplementedError

    def read_screen(self) -> list[list[int]]:
        """The display as rows of pixels (0/1)."""
        raise NotImplementedError

    def screen_text(self, rows) -> str:
        """`rows` rendered for a terminal."""
        raise NotImplementedError

    def capture_keys(self, seconds: float, on_event=None) -> list:
        """Mirror panel events for `seconds` and return the `(type, code)` pairs seen (the 'map' verb)."""
        raise NotImplementedError

    def watch_screen(self, seconds: float, on_screen=None):
        """Read the screen repeatedly for `seconds`, calling `on_screen(rows)` on each change."""
        raise NotImplementedError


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
