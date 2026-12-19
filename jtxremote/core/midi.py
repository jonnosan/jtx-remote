"""The MIDI transport jtx-remote drivers run over.

A **Port** is anything with `send(bytes) -> None` and `recv(timeout: float) -> bytes | None` (one received SysEx
message, or None if none arrives within `timeout`). Drivers take a Port, so you can bring your own — wrap any MIDI
library, a socket, a pipe — and the device sims in the tests are Ports too.

`open_port(name)` and `list_ports()` are a batteries-included backend over python-rtmidi, an optional dependency:
`pip install jtx-remote[rtmidi]`. Without it they raise a clear message, and you can still pass your own Port.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class Port(Protocol):
    def send(self, msg: bytes) -> None: ...
    def recv(self, timeout: float) -> bytes | None: ...


_NO_RTMIDI = ("python-rtmidi is not installed. Install it with `pip install jtx-remote[rtmidi]` (or "
              "`pip install python-rtmidi`), or pass your own Port object to the driver.")


def _rtmidi():
    try:
        import rtmidi
    except ImportError as e:
        raise RuntimeError(_NO_RTMIDI) from e
    return rtmidi


def list_ports() -> list:
    """The names of the available MIDI input ports (rtmidi), then any output port whose name no input has (on
    Windows one socket's input and output can be named differently), marked "(out)". `--port` must match both."""
    rtmidi = _rtmidi()
    mi, mo = rtmidi.MidiIn(), rtmidi.MidiOut()
    try:
        ins = list(mi.get_ports())
        return ins + [f"{p}  (out)" for p in mo.get_ports() if p not in ins]
    finally:
        mi.delete()
        mo.delete()


class RtMidiPort:
    """A Port over python-rtmidi: opens the first in/out port whose name contains `name` (case-insensitive), or an
    exact index; `IN_NAME|OUT_NAME` when the two sides are named differently. SysEx is kept (ignore_types sysex=False). Received SysEx frames are reassembled."""

    def __init__(self, name):
        import time
        self._time = time
        rtmidi = _rtmidi()
        self._in = rtmidi.MidiIn()
        self._out = rtmidi.MidiOut()
        self._in.ignore_types(sysex=False, timing=True, active_sense=True)
        n_in, _, n_out = name.partition("|") if isinstance(name, str) else (name, None, name)
        self._in.open_port(self._match(self._in, n_in))
        self._out.open_port(self._match(self._out, n_out or n_in))
        self._buf = bytearray()

    @staticmethod
    def _match(dev, name):
        ports = dev.get_ports()
        if not ports:
            raise RuntimeError("no MIDI ports found")
        if isinstance(name, int):
            return name
        low = name.lower()
        for i, p in enumerate(ports):
            if low in p.lower():
                return i
        raise RuntimeError(f"no MIDI port matches {name!r}; found: {', '.join(ports)}")

    def send(self, msg: bytes) -> None:
        self._out.send_message(list(msg))

    def recv(self, timeout: float) -> bytes | None:
        end = self._time.monotonic() + timeout
        while True:
            m = self._in.get_message()
            if m is not None:
                return bytes(m[0])
            if self._time.monotonic() >= end:
                return None
            self._time.sleep(0.002)

    def close(self) -> None:
        self._in.close_port(); self._in.delete()
        self._out.close_port(); self._out.delete()


def open_port(name):
    """Open a MIDI port whose name contains `name` (needs the rtmidi extra). `broker:SESSION` opens a session of a
    studio MIDI broker instead, when its client (`studiotools.broker`) is installed: the same send/recv/close."""
    if str(name).startswith("broker:"):
        import os
        os.environ.setdefault("JTX_MIDI_BROKER", "127.0.0.1")
        try:
            from studiotools.broker import RemotePort
        except ImportError as e:
            raise SystemExit(f"{name}: broker ports need the studio's broker client (studiotools); {e}")
        return RemotePort(str(name).split(":", 1)[1], purpose="jtx-remote")
    return RtMidiPort(name)
