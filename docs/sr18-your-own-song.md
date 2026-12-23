# Your own song on an Alesis SR-18, step by step

This takes an MP3 you have and turns it into a song the SR-18 plays on its own: patterns and a song arranged from
the record, the record's hits and vocal phrases cut as new samples and written into the unit's sound ROM, and the
whole thing driven over MIDI. Each part plays on its own SR-18 line (DRUM, BASS, PERC), so you can mute it live.

It needs the unofficial **V2.07** firmware, which adds a SysEx monitor to Alesis' last release. What V2.07 is and
how it works is in
[jtx-undocumented-midi-details: SR-18 V2.07](https://github.com/jonnosan/jtx-undocumented-midi-details/blob/main/sr18/firmware-v2.07.md).

> **Read this first.** Flashing firmware and writing the sound ROM can leave a unit that won't start until it is
> recovered. Everything below checks itself as it goes, and each step has a way back (at the end), but do it on a
> unit you can afford to have out of action for an evening. New samples **overwrite factory ones**; the copy you
> make in step 4 is what puts them back.

## What you need

| ID | Item |
|---|---|
| N1 | An SR-18 (or an Akai XR20: same board; detected by `sr18 identify`, writes allowed, untested) |
| N2 | A MIDI interface, connected both ways: its OUT to the SR-18's MIDI IN and the SR-18's MIDI OUT to its IN |
| N3 | Alesis' firmware update file `ld32-app-1.02.syx` (407,845 bytes). Alesis distributed it behind a download form; owners' groups have copies |
| N4 | Python 3.9 or later, and git (the song tools' PyTorch can lag the newest Python release) |
| N5 | An MP3 of the song |
| N6 | Time: about 6 hours (unattended) for the one-off copy of the sound ROM, then about an hour or two per song to write it |

## 1. Install jtx-remote

It isn't on PyPI; install it from GitHub, with the MIDI backend and the song tools:

```sh
python3 -m venv sr18 && . sr18/bin/activate          # Windows: py -m venv sr18, then sr18\Scripts\activate
pip install "jtx-remote[rtmidi,songkit] @ git+https://github.com/jonnosan/jtx-remote"
```

The song tools use demucs to split the record into stems, which pulls in PyTorch: a large download.

## 2. Find your MIDI port

```sh
jtx-remote --list-ports
```

`--port` takes any part of a name. If your interface names its input and output differently (Windows often does:
`MIDIIN2 (…)` and `MIDIOUT2 (…)`), give both as `"IN_PART|OUT_PART"`. The examples below use `--port "MIDI"`.

## 3. Put V2.07 on the unit

```sh
jtx-remote sr18 firmware-build ld32-app-1.02.syx v207.syx
```

This refuses any file that isn't Alesis' 1.02, and refuses to write a result that isn't byte for byte the
documented V2.07.

1. Hold **REC** while you switch the SR-18 on, until the screen reads `Download Ready`.
2. Send the firmware (about 4 minutes; don't touch the unit or the cable):
   ```sh
   jtx-remote --port "MIDI" sr18 firmware-send v207.syx
   ```
3. Switch the unit off and on. Check the monitor answers:
   ```sh
   jtx-remote --port "MIDI" sr18 ping            # "answering"
   ```

The unit works as before; SYSTEM SETUP's version page now reads `V2.07`.

## 4. Copy the factory sound ROM (once per unit)

```sh
jtx-remote --port "MIDI" sr18 dump-rom my-sr18-dump/
```

This reads all 32 MB, one 1 MB bank at a time, and only reads the NOR (it loads a small helper into the unit's RAM,
gone at the next power-off). It takes about 6 hours over DIN. MIDI replies carry no checksum, so after each 128 KB
sector the unit hashes that sector itself and the hash is compared with the bytes received; a sector that differs
is read again (three reads, then it stops and says so; run it again). Stop it whenever you like: run the same command
again and it carries on, checking the part it had already read first. When all 32 banks are in it writes `SHA256SUMS`, and the
commands that write the sound ROM refuse to run without a complete, checked copy. **Keep this folder**: it is your
unit's factory sound ROM, and the song tools also take the stock sounds they need from it. (It is Alesis' content:
for your own use, not to share.)

## 5. Describe your song

A song file is a small TOML file. The least it needs is a title; everything else has a default:

```toml
# songs/my-song.toml
[source]
title = "My Song"
bpm_hint = 120          # roughly; the grid step measures it
```

To make sure later runs use the same recording, add its `sha256` (`shasum -a 256 my-song.mp3`; on Windows
`certutil -hashfile my-song.mp3 SHA256`). For a record you
may share, add `credit`, `licence` and `url`; with a `url`, `fetch` downloads it. All the options, with what each
does, are at the top of
[`jtxremote/songkit/songfile.py`](../jtxremote/songkit/songfile.py); a complete example is
[`songs/deck-the-halls.toml`](../songs/deck-the-halls.toml). Two you may want:

```toml
[play]
demo_kit = true         # also user pattern 99: the vocals and the main hits on pads, to play by hand

[variants.full]
rate = 22050            # sample rate of the new samples: lower fits more in fewer sectors
vocals = "all"          # "all", "repeated" (only phrases that recur) or "none"
```

## 6. Build it

```sh
sr18song all songs/my-song.toml --mp3 my-song.mp3 --dump my-sr18-dump/
```

It runs these steps in order (each can also be run on its own: `sr18song STEP …`), into `work/my-song/`:

| ID | Step | What it does |
|---|---|---|
| B1 | `fetch` | takes the MP3 (or downloads it), checks it, splits it into stems with demucs |
| B2 | `grid` | measures tempo, first downbeat and bar count from the kick |
| B3 | `stock` | copies the stock sounds the song uses out of your dump |
| B4 | `render` | transcribes the drums and cuts the hits and vocals; writes `render/demo_full.wav`, a simulation of the SR-18 playing the song |
| B5 | `qa` | scores the simulation against the record, bar by bar |
| B6 | `slots` | picks the factory samples the new ones overwrite, and says how many 128 KB sectors that rewrites |
| B7 | `build` | writes `work/my-song/build_full/`: the restore file and the keymap changes |

**Listen to `work/my-song/render/demo_full.wav` before going further.** It is what the unit will play. If a
measurement is off (tempo, downbeat), pin it in the song file under `[grid]` and run from `grid` again.

## 7. Write it to the unit

Stop the SR-18's sequencer, don't play it while this runs, and unplug any other MIDI source from its MIDI IN:
playing a sample moves the flash bank the writer is using, and a note at the wrong moment could send an erase to
the wrong place. (`--stub v2` is a writer that sets the bank itself, so a note can't move it; it is new and
**not yet tried on a unit**, so it is off unless you ask for it.)

```sh
# the plan only (nothing sent):
jtx-remote sr18 install work/my-song/build_full --dump my-sr18-dump/
# write the samples and keymaps into the sound ROM (about 1-2 minutes per sector):
jtx-remote --port "MIDI" sr18 install work/my-song/build_full --dump my-sr18-dump/ --go
# write the patterns, Drum Sets and song into the user memory:
jtx-remote --port "MIDI" sr18 restore work/my-song/build_full/restore.syx --go
```

`restore` **replaces every user pattern, song and Drum Set** on the unit (factory patterns are untouched). Then
switch the unit off and on, so it loads both.

Each sound-ROM sector is checked on the unit before it is erased and again after it is written. If `install` stops
part-way (a cable knocked, the computer asleep), run the same command again: it checks every sector and carries on.

Before it writes anything, `install` checks that every sound-ROM sector that differs from your dump is accounted
for: this song's, an earlier song's you name with `--was`, or one a stopped run left half-written. If more differ,
the dump is probably another unit's or another sound ROM's, and "putting back" sectors from it would write its
bytes into your unit: it stops and lists them, and writes nothing.

## 8. Play it

```sh
jtx-remote --port "MIDI" sr18 play           # song mode, from the top, on the unit's own tempo
jtx-remote --port "MIDI" sr18 stop
jtx-remote --port "MIDI" sr18 screen         # what the display shows
jtx-remote --port "MIDI" sr18 press PAD1     # any panel key by name or code
jtx-remote --port "MIDI" sr18 chord MUTE DRUM   # MUTE held, DRUM pressed: the drum layer muted (again: unmuted)
jtx-remote --port "MIDI" sr18 release-keys   # only if a run was killed with a key held (see below)
```

`press` and `chord` press keys the way a finger does. The app reads a key as pressed when its raw row bit differs
from an "idle" reference byte that it writes once, at power-on, at 0x42EF3C (one byte per row of eight keys). The
tool clears the key's bit in that byte, waits, and puts the byte back. The firmware's own debounce then makes the
real key-down, the real "held" bit and, 30 ms after the byte goes back, the real key-up. Nothing else is written:
no writer is loaded, nothing is called. Keys sent as events (the way before 23 Dec 2026) had no held bit, so MUTE
held while DRUM was pressed selected the drum layer instead of muting it.

On a unit, through this path: MUTE held (its held bit was set) and MUTE + DRUM (the drum mute toggled), with every
byte put back afterwards. Every other key is untested this way. As key events, SONG, DRUMSET, EFFECTS, ERASE,
SAVE, SYSSET and REC were tried on a unit, and so was PLAY (the PLAY (PAUSE) key, code 19): it pauses a playing unit
and has started a stopped one (a pattern, and a stopped song, which it continued; a song from its top is untested).
STOP (20) tests no held bit, so it is safe. A few keys act differently when another is held:

| ID | Held | Pressed | What it does |
|---|---|---|---|
| K1 | MUTE | DRUM, PERC or BASS | toggles that layer's mute (MUTE alone does nothing) |
| K2 | TAP | INC / DEC, the PAGE keys, or the dial | edits the tempo (seen on a unit) |
| K3 | (none) | REC, or PLAY on the Pattern Play page | acts only while the key's own held bit is set: a key pressed through the idle bytes has it, a key event does not |

The rules the tool keeps (`sr18_keys`):

- it reads the 8 idle bytes before the first key goes down and puts each byte back to what it read;
- it refuses if a key row does not read FF: a key looks held by an earlier run (the unit then treats it as held
  until it is restarted, and a real press of it reads as a release). `sr18 release-keys` writes the boot value FF
  back to those rows;
- it waits 20 ms after a key goes down and 50 ms after it is let go before the next change;
- every path lets go of every key it holds, errors included: a key counts as held from just before its byte goes
  out until putting it back has been answered, so a lost reply leaves it counted and the next let-go puts it back;
- INC, DEC and the two PAGE keys repeat when held about half a second, so `press` holds them at most 300 ms unless
  asked (`repeat=True`), and they can't be the held keys of a chord. While one is down nothing waits long on a reply:
  its pokes use a 150 ms reply timeout and `press` doesn't read the held bitmap for it;
- RECSET (RECORD SETUP, code 9) is refused: it froze the unit twice. The likely cause is that the writer then sat
  over the tables RECORD SETUP's first page jumps through (read from the code). The writer has moved since, but the
  key stays refused until it has been tried on a unit.

`sr18 play` and `sr18 stop` don't use the PLAY or STOP key: they call the unit's own transport routines (`sr18 play`
presses SONG first when the unit is not in song mode).

In Python: `SR18.virtual_keys()` gives the layer (`press`, `chord`, `key_down` / `key_up`, `holding(...)`); use it
in a `with` block so nothing stays held. `Panel.press`, `Panel.key_down`, `Panel.key_up` and `Panel.chord` go
through it.

Or at the panel: the song is user song 00, and each of its patterns is a user pattern with its own Drum Set. With
`demo_kit`, select user pattern 99 and play the PERC pads for the vocals and the DRUM pads for the hits; each pad
plays its whole sample, however briefly you hit it (pads are one-shot unless their DECAY is 0, read from the
firmware).

## Another song later

Build it the same way and run `install` again, naming the earlier build with `--was work/old-song/build_full`: any
sector the earlier song changed that the new one doesn't is put back to the factory dump first, so nothing of the
old song is left playing inside factory sounds. Without `--was`, those sectors are ones `install` can't account
for, so it stops and lists them; `--put-back N` lets it put back that many anyway (each read back over MIDI first).

## Back to stock

```sh
jtx-remote --port "MIDI" sr18 factory-rom --dump my-sr18-dump/ --was work/my-song/build_full --go
```

`factory-rom` puts every sector that differs from the dump back to it. As `install` does, it first checks those
sectors are ones it can account for (`--was` each build you installed); without `--was` it lists them and stops,
and `--put-back N` accepts that many.

Then, with the unit switched on normally (still V2.07), send Alesis' own file:

```sh
jtx-remote --port "MIDI" sr18 firmware-send ld32-app-1.02.syx
```

It first checks the sound ROM is factory (`sr18 check-factory`: every sector hashed on the unit against the
SOUNDROM V1.06d hashes kept in the code, from one unit's dump; other versions untested, `--dump my-sr18-dump/` compares
with your own dump instead), because stock 1.02 has no monitor and the sound ROM can't be put back after it. Only then
does it ask you to hold REC at power-on for `Download Ready` and press Enter. `--rom-not-factory-ok` skips the
refusal and prints what stays.

For factory user data as well, switch on holding **SAVE/COPY + ERASE** (the SR-18's factory reset).

## If something goes wrong

| ID | What you see | What to do |
|---|---|---|
| W1 | `firmware-send` stops, or the unit shows `download csum!` | `Download Ready` again (hold REC at power-on) and resend. The boot loader is never written, so this always works |
| W2 | `ping` says "no answer" | check both MIDI cables and the port name; the unit must be on V2.07 (SYSTEM SETUP version page) |
| W3 | `install` stops part-way | run it again; it carries on |
| W3a | `install` or `factory-rom` says sectors differ that it can't account for | name every build you installed with `--was`; if the list is long (most of the 252 sectors), the dump isn't this unit's: use this unit's own |
| W3b | `install` says the safety copy isn't finished | `dump-rom` was stopped before all 32 banks were in: run the same `dump-rom` command again and it carries on; `install` accepts the folder once it has written `SHA256SUMS` |
| W4 | the unit shows an error and stops at power-on after a sound-ROM write | `install` prints each sector's address as it writes it: `jtx-remote sr18 build-recovery my-sr18-dump/ ADDRESS recover.syx` rebuilds the 128 KB sector at that address from your dump; send it in `Download Ready` with `jtx-remote --port "MIDI" sr18 send-recovery recover.syx` |
| W5 | the unit freezes (buttons dead) | switch it off and on |
