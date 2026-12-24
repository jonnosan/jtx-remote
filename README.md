# jtx-remote

One command-line tool to **drive and inspect MIDI gear over its remote panel, its memory monitor, or a custom
firmware** — for devices that have one but no first-class way to reach it from a computer. It is a thin, uniform
front end; the protocols it speaks are written up in
[jtx-undocumented-midi-details](https://github.com/jonnosan/jtx-undocumented-midi-details).

Its niche is **the undocumented ways into a device** — its remote panel, its memory monitor, its custom
firmware, and (where we've reverse-engineered them) its editor-parameter SysEx and on-disk bank formats. It
is deliberately *not* a general patch/preset editor or librarian GUI — plenty of those already cover
documented SysEx, CC and NRPN; jtx-remote drives the protocols that aren't documented, and leaves the
documented ones to the editors that already do them well.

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
| `pyramid` | ✓ | ✓ | ✓ | Squarp Pyramid (MK1), via the **PyraOS 4.03-M3** patch, over its own USB port or MIDI. The whole panel: keys, pads, chords, encoder turns. The SD-write tee isn't exposed |
| `orbit9090` | ✓ | | | E-mu Orbit 9090 (V2), its **stock** front panel (6 switches + a 2×16 character screen with a cursor and LEDs). No `map` (it has no screen-event tee); the data wheel is the `down`/`up` keys |
| `e6400` | ✓ | ✓ | ✓ | E-mu E6400 and its Classic E4 siblings. Panel (press keys, read the 240×64 screen, `draw` to it, `map` the unit's own key presses) on **stock EOS 4.62** — E-mu's [PEPtalk](https://github.com/jonnosan/jtx-undocumented-midi-details/tree/main/e6400) protocol, prior art credited there; the monitor on **EOS 4.63** (`flash` builds that image from your stock 4.62 floppy). No `chord` (the panel has no key-combination surface) |
| `dsp1000p` | | ✓ | ✓ | Behringer DSP1000P (Virtualizer Pro), via our **firmware 2.0** (an EPROM swap: `flash` builds the image to burn from *your own* REV 1.0a read, D3/D4-exchanged for the board, `--27c512` for a doubled 64 KB image). Monitor over IRAM, code, the EEPROM and the DSP's coefficients (flat addresses `space << 16 \| addr`); `status` (version, tempo, sync page, effect), `meters` (the 2.0 meter stream). 2.0 itself adds tempo sync, synced LFOs, freeze, tap tempo: see the write-up |
| `sr18` | | ✓ | | Alesis SR-18 (and the shared-board Akai XR20), via the **V2.07** monitor firmware (ping/peek/poke/call; built from your own stock update with `sr18 firmware-build`). Adds a remote per-layer MIDI-channel set the stock unit has no path to (`channel`/`set_channel`, `--persist`/`save_setup` writing the serial-flash setup), and **reads the factory sound ROM** — `read_bank`/`read_flash` plus `catalogue`/`get-sample`/`get-sound`, which decode the 32 MB banked NOR into samples, sounds and kits and export a sample as WAV. Built from the firmware image and our own RE. Builds the V2.07 firmware from your stock update and sends it (`firmware-build`/`firmware-send`, and `firmware-verify` to check it landed), writes a song's samples into the sound ROM and its patterns into the user memory (`install`/`restore`), and runs the panel remotely (`screen`, `press`, `chord`, `play`, `stop`; keys are pressed through the app's idle key bytes, so a held key is really held: `sr18 chord MUTE DRUM` mutes the drums): see "Songs for the SR-18" |

More to come. (The E6400 was previously the standalone
[e6400-remote](https://github.com/jonnosan/e6400-remote), now folded in here; that project is frozen.)

## Install

```
pip install "jtx-remote @ git+https://github.com/jonnosan/jtx-remote"           # the CLI and the device plugins (no runtime dependencies)
pip install "jtx-remote[rtmidi] @ git+https://github.com/jonnosan/jtx-remote"   # plus a MIDI backend (python-rtmidi)
pip install "jtx-remote[samples] @ git+https://github.com/jonnosan/jtx-remote"  # plus numpy, to read/write E4B sample PCM
pip install "jtx-remote[songkit] @ git+https://github.com/jonnosan/jtx-remote"  # plus the SR-18 song tools (demucs, librosa)
```

Without the `rtmidi` extra, bring your own port: any object with `send(bytes)` and `recv(timeout) -> bytes | None`
works, so you can wrap any MIDI library, a socket or a pipe.

## Use

```
jtx-remote --list-ports

# Squarp Pyramid on PyraOS 4.03-M3 (needs the patch flashed — see Firmware below)
jtx-remote --port "Pyramid" pyramid ping
jtx-remote --port "Pyramid" pyramid press live
jtx-remote --port "Pyramid" pyramid chord seq pad3
jtx-remote --port "Pyramid" pyramid turn 5 --hold bpm        # main encoder, 5 clicks up, BPM held
jtx-remote --port "Pyramid" pyramid turn -2 --encoder 3
jtx-remote --port "Pyramid" pyramid read-screen
jtx-remote --port "Pyramid" pyramid peek 0x0809b000 16
jtx-remote --port "Pyramid" pyramid map --seconds 60      # press controls; prints each code

# Alesis SR-18 (needs the V2.07 monitor patch — see Firmware) — read the factory sound ROM
# Behringer DSP1000P on firmware 2.0 (build it from your stock EPROM read, burn it, fit it)
jtx-remote dsp1000p flash stock-rev1.0a.bin dsp1000p-2.0.bin       # add --27c512 for a doubled 64 KB image
jtx-remote --port "DSP1000P" dsp1000p status                     # version, tempo, sync page, effect
jtx-remote --port "DSP1000P" dsp1000p peek 0x300B0 4             # DSP coefficient word 0x2C
jtx-remote --port "DSP1000P" dsp1000p meters 5                   # the L/R meters for 5 s

jtx-remote --port "SR-18" sr18 catalogue                      # counts of samples / sounds / kits
jtx-remote --port "SR-18" sr18 catalogue --samples --detail   # every sample: rate, length, loop, 128 KB-sector footprint
jtx-remote --port "SR-18" sr18 catalogue --kits --usage       # each kit's sounds; which sounds use each sample
jtx-remote --port "SR-18" sr18 get-sample 107be6f3 kick.wav   # save one factory sample as a WAV
jtx-remote --port "SR-18" sr18 get-sound AmbKik out/          # save a sound's sample(s) as WAVs

# SR-18 recovery — rebuild one 128 KB sound-ROM sector from a dump over the boot loader's download mode
# (the way back from a sound-ROM sector write that left a sector half-written; the unit then asserts at boot)
jtx-remote sr18 build-recovery DUMP_DIR 0x480000 recover.syx   # offline; needs the whole dump (32 banks, SHA256SUMS checks)
jtx-remote --port "SR-18" sr18 send-recovery recover.syx       # hold REC at power-on first ("Download Ready")

# E-mu Orbit 9090 (stock firmware)
jtx-remote --port "Orbit" orbit9090 read-screen
jtx-remote --port "Orbit" orbit9090 press cursor
jtx-remote --port "Orbit" orbit9090 keys

# E-mu E6400 (panel on stock EOS 4.62; peek/poke/call need EOS 4.63)
jtx-remote --port "E6400" e6400 press master
jtx-remote --port "E6400" e6400 read-screen
jtx-remote --port "E6400" e6400 map --seconds 60          # press keys on the unit; prints each code
jtx-remote --port "E6400" e6400 draw rect 80 20 160 44    # paint the LCD (0x30 graphics; clears on next repaint)
jtx-remote --port "E6400" e6400 draw text 70 28 HELLO
jtx-remote --port "E6400" e6400 ping                      # is EOS 4.63 running?
jtx-remote --port "E6400" e6400 peek 0xf4c5b8 16

# build the custom firmware from your own stock image (no MIDI needed)
jtx-remote pyramid flash PyraOs.bin PyraOs-4.03-M3.bin
jtx-remote e6400 flash eos462update.img eos463.img
jtx-remote pyramid flash-help
```

`keys` lists the control names you can `press` (`live`, `play`, `pad5`, `enc2`, …).

## Firmware, honestly

`flash` only ever **builds** an image on your computer from your own stock image — it checks the stock by SHA-256,
applies our delta, and checks the result. It does not touch the device; you flash it yourself the normal way, and
your stock image is always your way back. No manufacturer firmware is distributed here. The SR-18's `firmware-build` works the
same way, and `firmware-send` sends only that build or Alesis' stock file, to a unit you have put in its boot
loader's download mode (stock only after `check-factory` passes: see "Back to stock 1.02").

## Bank and disk files (a library, not a CLI)

Beyond driving the unit, `jtxremote.formats` reads and writes the E6400's reverse-engineered **file formats** — so
you can build a bank on a computer and load it the normal way, no live device needed. This is a Python library,
not CLI verbs, and not a patch editor: it's the on-disk formats, documented alongside the protocols in the notes
repo.

```python
from jtxremote.formats import e4b, emu3, e3bank, banklib

bank = e4b.Bank.unpack(open("MyBank.E4B", "rb").read())     # read an EOS .E4B bank
imgs = e4b.floppy_images(bank, "My Song")                   # or split it across EOS boot floppies
with emu3.Disk("HD.hda") as d:                              # list / edit an EMU3 hard-disk image
    for folder in d.folders():
        print([e.name for e in d.banks(folder)])
for ref in banklib.banks("library.iso"):                    # list presets in a bank source
    print(ref.name)
```

`emu3`, `e3bank` and `banklib` are pure standard library; `e4b`'s sample PCM uses numpy, the optional `samples`
extra (`pip install jtx-remote[samples]`), so the CLI and the panel/monitor/firmware plugins keep **zero runtime
dependencies**.

## Songs for the SR-18 (`sr18song`)

**Step by step, from a stock unit to your own song playing: [docs/sr18-your-own-song.md](docs/sr18-your-own-song.md).**

`jtxremote.songkit` turns an MP3 into a song for an Alesis SR-18: patterns and a song arranged from what the record
plays, plus a set of new samples to upload with the custom firmware. Each part goes on its own SR-18 line, so
MUTE plus an instrument mutes it live:

| Line | Plays |
|---|---|
| DRUM | a stock kick (matched to the record's), and a hat and a clap cut from the drums |
| BASS | every other hit, melody, chords and bass, as sampled hits: one custom sound per pattern, each sample on its own key (16 zones), played mono |
| PERC | the vocal phrases, one pad each |

```sh
pip install "jtx-remote[rtmidi,songkit] @ git+https://github.com/jonnosan/jtx-remote"
sr18song all songs/deck-the-halls.toml --dump MY_SR18_DUMP/     # fetch, grid, stock, render, qa, slots, build
```

| Step | What it does |
|---|---|
| `fetch` | Downloads the MP3, or takes yours with `--mp3`. Checks its sha256 and splits it with demucs. |
| `grid` | Measures the record's tempo, downbeat and bar count from the kick. |
| `stock` | Copies the stock sounds the song needs out of your own sound-ROM dump. |
| `render` | Transcribes the drums per bar and cuts and groups the hits. Simulates the SR-18 playing the song (`demo_<variant>.wav`). Writes the upload set: samples, `manifest.tsv`, `keymaps.tsv` and `plan.json`. |
| `qa` | Compares the render with the record: per bar, per 16th, and voice timing. |
| `slots` | Picks the factory sample each new one overwrites, and counts the flash sectors that rewrites. |
| `build` | Writes `build_<variant>/`: `restore.syx` (one user pattern and Drum Set per song pattern, and the song) and `keymaps_nor.tsv` (the factory sounds whose keymaps now point at the new samples). |

### Putting it on the unit, from stock

Everything goes over MIDI, with nobody at the unit except to hold REC at one power-on. `--port` is the MIDI
interface the SR-18 is on (`jtx-remote --list-ports`); WORK is the song's work folder (`work/<song>/`).

```sh
# 1. the V2.07 monitor firmware, built from Alesis' own 1.02 update (checked by SHA-256, both ways)
jtx-remote sr18 firmware-build ld32-app-1.02.syx v207.syx
#    hold REC while powering on until "Download Ready", then (about 4 minutes; it waits 4 s after each block that
#    starts a 128 KB sector, while the loader erases it):
jtx-remote --port "MIDI" sr18 firmware-send v207.syx
#    power-cycle; the monitor should answer:
jtx-remote --port "MIDI" sr18 ping
#    check every app byte landed (read only, about 1 s: the NOR hashed on the unit a 128 KB piece at a time against
#    the file). On a mismatch send the WHOLE file again; never a part (a block at a sector start erases the sector):
jtx-remote --port "MIDI" sr18 firmware-verify v207.syx
jtx-remote --port "MIDI" sr18 identify     # Alesis SR-18 or Akai XR20 (the app's product byte), read only

# 2. copy the factory sound ROM first: it is the way back (read only; about 6 hours over DIN; resumable;
#    each 128 KB sector checked against the unit's own hash of it, and read again if they differ)
jtx-remote --port "MIDI" sr18 dump-rom MY_SR18_DUMP/

# 3. the samples and keymaps into the sound ROM (about 1-2 minutes a sector; sequencer stopped)
jtx-remote --port "MIDI" sr18 install WORK/build_all_lines_22k --dump MY_SR18_DUMP/ --go
# 4. the patterns, Drum Sets and song into the user memory (replaces every user pattern, song and Drum Set)
jtx-remote --port "MIDI" sr18 restore WORK/build_all_lines_22k/restore.syx --go
#    power-cycle, so the unit loads both

# 5. play it
jtx-remote --port "MIDI" sr18 play        # song mode, from the top, on the unit's tempo
jtx-remote --port "MIDI" sr18 stop
```

A Drum Set from your own samples, no song needed: up to 24 16-bit WAVs onto the pads (1-12 DRUMS, 13-24 PERC),
each overwriting a factory sample and played through a factory sound whose keymap is re-pointed at it:

```sh
jtx-remote sr18 bank build MY_WAVS/ --dump MY_SR18_DUMP/ --out MY_BANK/ --kit 0 --name MYKIT   # offline: the plan
jtx-remote --port "MIDI" sr18 install MY_BANK/ --dump MY_SR18_DUMP/ --go
jtx-remote --port "MIDI" sr18 restore MY_BANK/restore.syx --go      # replaces every user pattern, song, Drum Set
```

`bank.txt` lists the slots, the 128 KB sectors to write and every factory sound and kit that changes;
`bank.json` is the same plan as data (`jtxremote.devices.sr18_bank`).

`demo_kit = true` under `[play]` in the song file adds user pattern 99, an empty bar whose Drum Set has the 12
most-played vocals on its PERC pads and the 12 most-played other hits on its DRUM pads, to play by hand.

`install` and `factory-rom` refuse to run without a sound-ROM dump of all 32 banks that passes its `SHA256SUMS`.

Without `--go`, `install` and `restore` only check their files and print the plan. `install` puts back to the dump
any sector an earlier song left (name that song's build folder with `--was`), and
`sr18 factory-rom --dump MY_SR18_DUMP/ --go` puts the whole sound ROM back. Each sector is checked on the unit by
hash before it is erased and after it is written. Both first check that every sector that differs from the dump is
accounted for (this build, a `--was` build, or a stopped run of either); otherwise the dump may be another unit's, so
they stop and list the sectors (`--put-back N` accepts N of them; from Python, `allow=` names sectors a write-ahead
journal of this unit saw erased and never verified, which a power cut can leave holding neither image).

The flash writer: `install` and `factory-rom` use the RAM stub that has written every sector so far, which takes
offsets in the flash bank the host latched; playing a sample re-latches the bank, so keep the sequencer stopped
and other MIDI sources unplugged while it runs. `--stub v2` uses a newer stub that takes absolute offsets, latches
the bank itself with interrupts masked, and refuses anything below the sound ROM. **v2 is untested on a unit**
(proved only in an instruction-level simulator), so it is used only when asked for. Both stubs, their parameters and
the staging buffer sit in a stretch of RAM the firmware never uses (`0x1F35B8` up to 2 MB), outside the app's own
data. That data holds the tables the menu pages jump through, so a stub poked there freezes the unit when a menu page
opens (read from the code; the stubs' current place has not yet been tried on a unit).

### Back to stock 1.02

The way back to stock firmware is `firmware-send` with Alesis' own `ld32-app-1.02.syx`. Stock 1.02 has no monitor,
so after it the sound ROM can't be checked or rewritten over MIDI: any sample a bank or song wrote stays there until
the unit runs V2.07 again. So the sound ROM is checked first, with no dump needed:

```sh
jtx-remote --port "MIDI" sr18 check-factory                    # each of the 252 sectors hashed on the unit (V2.07)
jtx-remote --port "MIDI" sr18 firmware-send ld32-app-1.02.syx  # unit switched on normally: checks, then asks for Download Ready
```

`check-factory` compares the unit's hash of each 128 KB sector with a table of the factory hashes kept in the code
(`jtxremote/devices/sr18_factory_v106d.py`: 252 hashes and the SHA-256 of the dump they came from; no ROM bytes). That
table is **SOUNDROM V1.06d, from one unit's dump**; other sound-ROM versions are untested, and banks can differ between
units. If most sectors differ, it reports an unknown sound ROM rather than edits: then compare with your own dump
(`--dump MY_SR18_DUMP/`). Sectors that differ are put back with `sr18 factory-rom --dump MY_SR18_DUMP/ --go`, before
the revert. `firmware-send` sends stock 1.02 only after the check passes (it also takes `--dump`), and refuses a unit
that doesn't answer as V2.07; `--rom-not-factory-ok` sends it anyway and prints what stays in the sound ROM. The
table is made by `python -m jtxremote.devices.sr18_factory DUMP_DIR` from a complete dump.

**XR20: detected; writes allowed, untested.** The Akai XR20 is the same LD32 board, and very likely runs the same
app (not confirmed: Akai's update file has not been compared with Alesis' 1.02). At start-up the app stores one byte
at `0x42EBE4` (0 on an SR-18, 1 on an XR20; read from the firmware, not yet seen on a unit), and `sr18 identify` peeks
it and names the product, with the header the reply carried; a byte and a header that disagree give a warning, not a
refusal (V2.07 as built replies with the SR-18 header on both). Every verb works on an XR20, untested. Its factory
sounds differ, so `check-factory`'s built-in table (an SR-18's SOUNDROM V1.06d) won't match: give it the unit's own
dump (`--dump`). `firmware-build` still needs Alesis' 1.02 by SHA-256; whether the XR20's own update file is the same
is unconfirmed.

Everything song-specific is in the song file (`songs/*.toml`): the source, its licence and credit, and any
measured value you want to pin. The files under `songs/` are free to share. "Deck the Halls B" is Kevin MacLeod's
(incompetech.com), CC BY 4.0, so its cut samples and built data may be shared with the credit. Nothing from the
SR-18's factory ROM is shipped: the stock sounds come from your own unit's dump. demucs shifts its input by a random amount on every run, so two runs split slightly differently and
build slightly different data. Keep the stems you listened to, and share the built files rather than counting on
a rebuild matching them byte for byte. The uploaded samples overwrite factory ones: keep your dump.

## Status

Early (0.1). The wire protocols are proven on real hardware (see the notes repo); the CLI and the plugins are
tested against in-repo device simulators (`jtxremote.devices.sr18_sim` is a wire-level SR-18: the V2.07 monitor, our flash
stub's ops on a 32 MB NOR and the serial flash, and the boot loader's downloads). The optional rtmidi backend is thin and untested in CI — report issues.

## License

MIT. Use at your own risk, especially the `poke`/`call`/`flash` paths.
