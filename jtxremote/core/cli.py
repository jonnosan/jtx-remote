"""`jtx-remote` — one CLI for every device plugin.

    jtx-remote --list-ports
    jtx-remote [--port NAME] <device> <verb> [args]

Verbs are offered per device by capability (RemotePanel / Monitor / Firmware):

    <device> keys                      list the controls you can press         (panel)
    <device> press KEY                 tap a control                           (panel, port)
    <device> chord MOD KEY             hold MOD, tap KEY                        (panel, port)
    <device> read-screen               print the screen once                   (panel, port)
    <device> map [--seconds S]         mirror panel events as you press them    (panel, port)
    <device> watch [--seconds S]       print the screen whenever it changes     (panel, port)
    <device> ping                      is the monitor answering?               (monitor, port)
    <device> peek ADDR N               read N bytes at ADDR                     (monitor, port)
    <device> poke ADDR HEXBYTES        write bytes at ADDR                      (monitor, port)
    <device> call TARGET [A0] [A1]     run a routine, print r0                  (monitor, port)
    <device> flash STOCK [OUT]         build the custom image from your stock   (firmware)
    <device> flash-help                how to flash and revert                  (firmware)

Some devices add their own verbs. The SR-18's read the factory sound ROM (all read-only, need a port):

    sr18 catalogue [--sounds|--samples|--kits] [--usage] [--detail] [--tsv F]   list the sound ROM
    sr18 get-sample ID OUT.wav         save a factory sample as a WAV
    sr18 get-sound NAME OUT_DIR/       save a sound's sample(s) as WAVs
    sr18 build-recovery DUMP ADDR OUT.syx   build a boot-loader download to rebuild a 128 KB sound-ROM sector
    sr18 send-recovery RECOVERY.syx    stream a recovery download to a unit held in "Download Ready" (hold REC)
    sr18 firmware-build STOCK.syx OUT.syx   the V2.07 monitor firmware from your own stock 1.02 update (offline)
    sr18 firmware-send FILE.syx        send stock 1.02 or V2.07 to a unit in "Download Ready" (hold REC)
    sr18 firmware-verify V207.syx      check every app byte of V2.07 landed (unit running it; read only)
    sr18 identify                      SR-18 or Akai XR20 (the app's product byte) and the header it answered with

On V2.07 the SR-18 also takes a song from `sr18song build` and plays it, with nobody at the unit (port):

    sr18 dump-rom DIR [--compare DUMP] copy the factory sound ROM first (resumable, ~6 h, each sector hashed on the unit): the way back
    sr18 install BUILD_DIR --dump DIR [--go]   the song's samples and keymaps into the sound ROM
    sr18 restore RESTORE.syx [--go]    the song's patterns, Drum Sets and song into the user memory
    sr18 factory-rom --dump DIR [--was BUILD_DIR] [--go]   compare the sound ROM with the dump; --go puts it
                                       back (--was: a song's build, so its sectors needn't be read back first)
    sr18 play [--pattern] | stop       the song (or pattern) from the top, on the unit's tempo
    sr18 screen | press KEY            read the screen; press SONG, STOP, DRUMSET, ...

The E6400 adds `draw`, which paints the live 240x64 LCD over PEPtalk's 0x30 graphics command (transient; the next
screen repaint clears it). It needs a port:

    e6400 draw rect X0 Y0 X1 Y1 [--outline]   a filled (or outlined) rectangle
    e6400 draw text X Y WORDS...              a string in the default font
    e6400 draw bitmap X Y HEX                 an inline 16x16 (64 hex) or 32x32 (256 hex) bitmap
    e6400 draw clear                          erase the LCD
"""

import argparse
import sys

from ..devices import dsp1000p as _dsp1000p  # noqa: F401  (registers the plugin)
from ..devices import e6400 as _e6400  # noqa: F401  (registers the plugin)
from ..devices import orbit9090 as _orbit9090  # noqa: F401  (registers the plugin)
from ..devices import pyramid as _pyramid  # noqa: F401  (registers the plugin)
from ..devices import sr18 as _sr18  # noqa: F401  (registers the plugin)
from . import midi, registry
from .capabilities import Firmware, Monitor, RemotePanel


def _verbs():
    """verb -> (capability, needs_port, handler(dev, rest, out))."""
    def ping(dev, rest, out):
        out("answering" if dev.ping() else "no answer")

    def peek(dev, rest, out):
        addr, n = int(rest[0], 0), int(rest[1], 0)
        out(" ".join(f"{b:02x}" for b in dev.peek(addr, n)))

    def poke(dev, rest, out):
        dev.poke(int(rest[0], 0), bytes.fromhex(rest[1]))
        out("ok")

    def call(dev, rest, out):
        args = [int(x, 0) for x in rest[1:3]]
        out(f"{dev.call(int(rest[0], 0), *args):#010x}")

    def keys(dev, rest, out):
        out(" ".join(dev.keys()))

    def press(dev, rest, out):
        dev.press(rest[0]); out("ok")

    def chord(dev, rest, out):
        dev.chord(rest[0], rest[1]); out("ok")

    def read_screen(dev, rest, out):
        out(dev.screen_text(dev.read_screen()))

    def do_map(dev, rest, out):
        secs = _seconds(rest, 90.0)
        dev.capture_keys(secs, on_event=lambda a, b: out(dev.format_event(a, b)))

    def watch(dev, rest, out):
        secs = _seconds(rest, 10.0)
        dev.watch_screen(secs, on_screen=lambda rows: out(dev.screen_text(rows) + "\n--"))

    def flash(dev, rest, out):
        stock = rest[0]
        outp = rest[1] if len(rest) > 1 else "custom-firmware.bin"
        n = dev.build_image_file(stock, outp)
        out(f"{outp}: {n} bytes\n{dev.flash_help()}")

    def flash_help(dev, rest, out):
        out(dev.flash_help())

    return {
        "ping": (Monitor, True, ping),
        "peek": (Monitor, True, peek),
        "poke": (Monitor, True, poke),
        "call": (Monitor, True, call),
        "keys": (RemotePanel, False, keys),
        "press": (RemotePanel, True, press),
        "chord": (RemotePanel, True, chord),
        "read-screen": (RemotePanel, True, read_screen),
        "map": (RemotePanel, True, do_map),
        "watch": (RemotePanel, True, watch),
        "flash": (Firmware, False, flash),
        "flash-help": (Firmware, False, flash_help),
    }


def _seconds(rest, default):
    for i, a in enumerate(rest):
        if a == "--seconds" and i + 1 < len(rest):
            return float(rest[i + 1])
    return default


def main(argv=None, device=None, out=print) -> int:
    verbs = _verbs()
    ap = argparse.ArgumentParser(prog="jtx-remote", add_help=True,
                                 description="One remote-control CLI for the devices we have patched or mapped.")
    ap.add_argument("--port", help="a MIDI port name (substring match); needs the rtmidi extra")
    ap.add_argument("--list-ports", action="store_true", help="list MIDI input ports and exit")
    ap.add_argument("device", nargs="?", help=f"one of: {', '.join(registry.names())}")
    ap.add_argument("verb", nargs="?", help="a verb (see --help)")
    ap.add_argument("rest", nargs=argparse.REMAINDER, help="verb arguments")
    a = ap.parse_args(argv)

    if a.list_ports:
        for p in midi.list_ports():
            out(p)
        return 0
    if not a.device or not a.verb:
        ap.print_help()
        return 2
    cls = registry.get(a.device) if device is None else type(device)
    if cls is None:
        out(f"unknown device {a.device!r}; known: {', '.join(registry.names())}")
        return 2

    # A device may add its own verbs (e.g. `sr18 catalogue`) via cli_verbs(); they carry no capability gate.
    for name, (nport, hnd) in (cls.cli_verbs() if hasattr(cls, "cli_verbs") else {}).items():
        verbs[name] = (None, nport, hnd)

    if a.verb not in verbs:
        out(f"unknown verb {a.verb!r}; see --help")
        return 2
    capability, needs_port, handler = verbs[a.verb]
    if capability is not None and not issubclass(cls, capability):
        out(f"{a.device} does not support {a.verb} ({capability.__name__})")
        return 2

    port = None
    if device is not None:
        dev = device
    elif needs_port or (a.port and needs_port is None):
        if not a.port:
            out(f"{a.verb} needs a MIDI port: pass --port NAME (jtx-remote --list-ports to see them)")
            return 2
        port = midi.open_port(a.port)
        dev = cls(port)
    else:
        dev = cls(None)
    try:
        handler(dev, a.rest, out)
        return 0
    except NotImplementedError:
        out(f"{a.device} does not support {a.verb}")
        return 2
    finally:
        close = getattr(dev, "close", None)       # e.g. end a panel session the verb opened
        if callable(close):
            close()
        if port is not None and hasattr(port, "close"):
            port.close()


if __name__ == "__main__":
    sys.exit(main())
