# jtx-remote

One command-line tool to **drive and inspect MIDI gear over its remote panel, its memory monitor, or a custom
firmware** — for devices that have one but no first-class way to reach it from a computer. It is a thin, uniform
front end; the protocols it speaks are written up in
[jtx-undocumented-midi-details](https://github.com/jonnosan/jtx-undocumented-midi-details).

Its niche is **remote panels, remote monitors and custom firmware**. It is deliberately *not* a patch/preset
editor — plenty of device-specific and generic editors already cover documented SysEx, CC and NRPN.

## What it can do

A plugin per device declares which of three capabilities the unit exposes:

| Capability | Verbs | Means |
|---|---|---|
| **RemotePanel** | `keys`, `press`, `chord`, `read-screen`, `map`, `watch` | press controls and read the screen over MIDI |
| **Monitor** | `ping`, `peek`, `poke`, `call` | read and run the unit's memory over MIDI |
| **Firmware** | `flash`, `flash-help` | build a custom firmware image from *your own* stock image, and flash it |

## Devices

| Device | RemotePanel | Monitor | Firmware | Notes |
|---|---|---|---|---|
| `pyramid` | ✓ | ✓ | ✓ | Squarp Pyramid (MK1), via the **PyraOS 4.03-M1** patch. Encoder *turns* can't be injected; the SD-write tee isn't exposed |
| `orbit9090` | ✓ | | | E-mu Orbit 9090 (V2), its **stock** front panel (6 switches + a 2×16 character screen with a cursor and LEDs). No `map` (it has no screen-event tee); the data wheel is the `down`/`up` keys |

More to come. The sibling project [e6400-remote](https://github.com/jonnosan/e6400-remote) covers the E-mu E6400
as a standalone tool for now.

## Install

```
pip install jtx-remote            # the CLI and the device plugins
pip install jtx-remote[rtmidi]    # add a batteries-included MIDI backend (python-rtmidi)
```

Without the `rtmidi` extra, bring your own port: any object with `send(bytes)` and `recv(timeout) -> bytes | None`
works, so you can wrap any MIDI library, a socket or a pipe.

## Use

```
jtx-remote --list-ports

# Squarp Pyramid on PyraOS 4.03-M1 (needs the patch flashed — see Firmware below)
jtx-remote --port "Pyramid" pyramid ping
jtx-remote --port "Pyramid" pyramid press live
jtx-remote --port "Pyramid" pyramid chord seq pad3
jtx-remote --port "Pyramid" pyramid read-screen
jtx-remote --port "Pyramid" pyramid peek 0x0809b000 16
jtx-remote --port "Pyramid" pyramid map --seconds 60      # press controls; prints each code

# E-mu Orbit 9090 (stock firmware)
jtx-remote --port "Orbit" orbit9090 read-screen
jtx-remote --port "Orbit" orbit9090 press cursor
jtx-remote --port "Orbit" orbit9090 keys

# build the custom firmware from your own stock image (no MIDI needed)
jtx-remote pyramid flash PyraOs.bin PyraOs-4.03-M1.bin
jtx-remote pyramid flash-help
```

`keys` lists the control names you can `press` (`live`, `play`, `pad5`, `enc2`, …).

## Firmware, honestly

`flash` only ever **builds** an image on your computer from your own stock image — it checks the stock by SHA-256,
applies our delta, and checks the result. It does not touch the device; you flash it yourself the normal way, and
your stock image is always your way back. No manufacturer firmware is distributed here.

## Status

Early (0.1). The wire protocols are proven on real hardware (see the notes repo); the CLI and the plugins are
tested against in-repo device simulators. The optional rtmidi backend is thin and untested in CI — report issues.

## License

MIT. Use at your own risk, especially the `poke`/`call`/`flash` paths.
