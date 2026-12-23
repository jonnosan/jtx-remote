"""A user Drum Set from your own samples (`sr18 bank build`): up to 24 pad WAVs -> factory sample slots -> one host
factory sound per pad, its keymap re-pointed at the pad's sample -> one user Drum Set whose pads play those hosts ->
the files `sr18 install` and `sr18 restore` take. Files only: nothing is sent. Standard library only (no numpy).

The steps, with what they decide:

1. **Slots.** Each WAV becomes the SR-18's sample record (`sr18_writer.sample_blob`: 16-bit PCM, its own rate and
   channel count) and overwrites a factory sample in place, picked by `songkit.slots.fit` (largest first, into the
   smallest slot that holds it, preferring a 128 KB sector already being rewritten). `override` pins a WAV to a
   slot; the samples of `keep_sounds`, of the filler and of the bass sound are never overwritten.
2. **Hosts.** A pad plays a factory *sound* (a named keymap of up to 16 zones over samples), so each pad gets a host
   sound whose 292-byte keymap is rewritten to one full-range zone on its sample, root 64, as songkit's vocals are:
   the host must be fixed pitch (keymap byte 290 = 0), so the sample plays at its own pitch whatever note the pad
   sends (checked on the unit for songkit's vocal hosts, December 2026). The hosts are chosen to change as little
   of the factory set as possible: first the sounds that play the slot this pad overwrote (they are changed anyway:
   their old keymap would now play the new sample at its old zone's pitch and range), then any other sound an
   overwritten slot already changed, and only then an untouched fixed-pitch sound, the one fewest factory kits use.
   (On a 1.02 sound ROM, 585 of the 634 sounds are fixed pitch and all but one are on some factory kit, so the
   first two kinds matter.)
3. **The Drum Set.** One user Drum Set (`kit`, 0-99): pads 1-12 are the DRUMS layer and 13-24 PERC (the drum-kit
   file's 24 pads in that order), each pad its host at level 99; an empty pad plays the filler (an untouched
   factory sound) at level 0, so it is silent. A user Drum Set is a drum-kit file and a bass-program file with the
   same number (as songkit writes them): the bass program is one untouched factory bass sound.
4. **The restore image** (`restore.syx`, for `sr18 restore`): the factory setup, the Drum Set's two files and, by
   default, a 1-bar empty user pattern `kit` that plays it and a one-step song `kit` of that pattern, so choosing
   the pattern (or the song) selects the kit. This is the shape every restore applied to a unit had (setup,
   patterns, a song, Drum Sets). `minimal=True` writes only the setup and the Drum Set (tried on a unit, 24 Dec
   2026: after a power-cycle the user Drum Set is there and its pads play as with the full image). Either way **the restore replaces every user pattern, song and Drum Set**.

What changes in the factory set: every host (its keymap now names one new sample) and every sound whose keymap
names an overwritten slot (it plays the new sample through its old zones), and every factory kit that uses any
of them. `BankPlan` lists them; `write_bank` writes them to `bank.txt` and `bank.json`.

Tried on a unit (24 Dec 2026): a mono WAV at 11025 Hz plays at its own pitch (the header carries the rate; the
factory samples are 22050 Hz mono); a **stereo** WAV written this way does not: it played at half pitch with both
channels mixed, so `plan_bank` refuses one. (The factory ROM holds 96 stereo samples, so something this builder
does not set marks a sample as stereo: not yet known.) A Drum Set's empty pads at level 0 are silent, and the
minimal image (no pattern or song) selects its Drum Set as the full one does. Write-up:
https://github.com/jonnosan/jtx-undocumented-midi-details/blob/main/sr18/
"""
from __future__ import annotations

import csv
import json
import pathlib
import shutil
import wave
from dataclasses import asdict, dataclass, field

from ..formats import sr18file as f
from ..songkit import build as B
from ..songkit.slots import MIN_PER_SECTOR, fit
from .sr18_soundrom import SECTOR, DumpReader, SoundRom
from .sr18_writer import DESC, TOC_SECTOR, WriteError, sample_blob

PADS = 24                       # 12 DRUMS + 12 PERC
FIXED_PITCH_BYTE = 290          # keymap byte: 0 = fixed pitch (the sample plays at its own pitch)


class BankError(WriteError):
    pass


@dataclass
class PadPlan:
    pad: int                    # 1-24 (1-12 DRUMS, 13-24 PERC)
    source: str                 # the WAV as given
    file: str                   # its copy in the output folder (slots.tsv's `file`)
    bytes: int                  # the sample record: 12-byte header + PCM
    rate: int
    channels: int
    frames: int
    slot: str = ""              # the factory sample it overwrites
    slot_bytes: int = 0
    host: str = ""              # the factory sound re-pointed at it


@dataclass
class BankPlan:
    kit: int                    # the user Drum Set number (and pattern and song number)
    name: str                   # its name, 8 characters at most
    pads: list = field(default_factory=list)            # [PadPlan]
    empty_pads: list = field(default_factory=list)      # pad numbers with no WAV (silent)
    filler: str = ""            # the untouched factory sound on the empty pads, at level 0
    bass: str = ""              # the untouched factory sound on the Drum Set's bass program
    keymaps: list = field(default_factory=list)         # [(sound, flash, descriptor hex)], one per host
    sectors: list = field(default_factory=list)         # every sound-ROM sector written (samples and keymaps)
    hosts: list = field(default_factory=list)           # sounds re-pointed at a new sample
    damaged: list = field(default_factory=list)         # sounds not re-pointed whose keymap names an overwritten slot
    changed_kits: list = field(default_factory=list)    # factory programs ("drum:Name", "bass:Name") using either
    pattern: bool = True        # the restore also has pattern `kit` and song `kit` that select the Drum Set

    @property
    def changed_sounds(self) -> list:
        return sorted(set(self.hosts) | set(self.damaged))

    @property
    def minutes(self) -> tuple:
        return tuple(len(self.sectors) * m for m in MIN_PER_SECTOR)

    def as_dict(self) -> dict:
        d = asdict(self)
        d.update(changed_sounds=self.changed_sounds, minutes=list(self.minutes),
                 sectors=[f"{s:#x}" for s in self.sectors],
                 keymaps=[{"sound": s, "flash": f"{a:#x}", "descriptor": h} for s, a, h in self.keymaps])
        return d


def pads_from_dir(d) -> dict:
    """{pad: WAV path} from a folder: its `pads.tsv` (columns pad, file) if there is one, else its *.wav sorted by
    name onto pads 1, 2, ..."""
    d = pathlib.Path(d)
    if (d / "pads.tsv").is_file():
        rows = csv.DictReader((d / "pads.tsv").read_text().splitlines(), delimiter="\t")
        return {int(r["pad"]): d / r["file"] for r in rows}
    wavs = sorted(p for p in d.iterdir() if p.suffix.lower() == ".wav")
    if len(wavs) > PADS:
        raise BankError(f"{d}: {len(wavs)} WAVs, a Drum Set has {PADS} pads (name them in pads.tsv)")
    return {i + 1: p for i, p in enumerate(wavs)}


def _wav_info(path):
    with wave.open(str(path), "rb") as w:
        return w.getframerate(), w.getnchannels(), w.getnframes()


def _first_unchanged(names, sound_samples):
    return next((n for n in names if n in sound_samples), "")


def plan_bank(dump_dir, pads: dict, kit: int = 0, name: str = "BANK", keep_sounds=(), override=None,
              pattern: bool = True) -> BankPlan:
    """The plan for a Drum Set from `pads` ({pad 1-24: WAV path}) over the factory sound ROM in `dump_dir`.
    `override`: {pad: sample id} pins a pad's slot. `keep_sounds`: factory sounds left untouched (neither their
    samples overwritten nor re-pointed). Raises BankError when a WAV can't be placed or no host is left."""
    if not pads:
        raise BankError("no WAVs: give at least one pad")
    if not all(isinstance(p, int) and 1 <= p <= PADS for p in pads):
        raise BankError(f"pads are numbered 1-{PADS}: {sorted(pads)}")
    if not 0 <= kit <= 99:
        raise BankError(f"user Drum Set {kit}: 0-99")
    name = name.upper()[:8]
    if not name or not name.isascii():
        raise BankError("the Drum Set's name is 1-8 ASCII characters")
    override = {int(k): v for k, v in (override or {}).items()}

    reader = DumpReader(dump_dir)
    rom = SoundRom(reader.read)
    samples = {s.id: s for s in rom.samples()}
    sounds = {s.name: s.sample_ids for s in rom.sounds(with_samples=True)}
    keymap_at = rom.keymaps()
    kits = rom.kits()
    uses = {}
    for k, names in kits.items():
        for n in names:
            uses.setdefault(n, []).append(k)

    # untouched sounds the Drum Set itself plays: the filler for empty pads and the bass program's sound
    drum_kits = [v for k, v in kits.items() if k.startswith("drum:")]
    bass_kits = [v for k, v in kits.items() if k.startswith("bass:")]
    free_names = [n for n in sounds if n not in set(keep_sounds)]
    filler = _first_unchanged([n for v in drum_kits for n in v] + free_names, sounds)
    bass = _first_unchanged([n for v in bass_kits for n in v], sounds) or filler
    if not filler:
        raise BankError("the sound ROM has no sounds")
    keep_sounds = set(keep_sounds) | {filler, bass}
    for s in keep_sounds:
        if s not in sounds:
            raise BankError(f"keep: no factory sound {s!r}")
    keep = {sid for s in keep_sounds for sid in sounds[s]}

    plan = BankPlan(kit, name, filler=filler, bass=bass, pattern=pattern)
    for pad, src in sorted(pads.items()):
        src = pathlib.Path(src)
        blob = sample_blob(src, 1 << 30)
        rate, ch, frames = _wav_info(src)
        if ch != 1:
            raise BankError(f"pad {pad}: {src.name} has {ch} channels. A stereo file written this way played at half pitch "
                            f"with its channels mixed (tried on a unit, 24 Dec 2026): make it mono first")
        plan.pads.append(PadPlan(pad, str(src), f"{pad:02d}_{src.name}", len(blob), rate, ch, frames))
    plan.empty_pads = [p for p in range(1, PADS + 1) if p not in pads]

    # 1. slots: the pinned ones, then best fit for the rest
    by_file = {p.file: p for p in plan.pads}
    taken = set()
    for pad, sid in override.items():
        p = next((x for x in plan.pads if x.pad == pad), None)
        if p is None:
            raise BankError(f"slot for pad {pad}: that pad has no WAV")
        s = samples.get(sid)
        if s is None or sid in keep or sid in taken:
            raise BankError(f"pad {pad}: {sid} is not a free factory sample")
        if s.length < p.bytes:
            raise BankError(f"pad {pad}: {p.bytes} B does not fit {sid}'s {s.length} B")
        p.slot, p.slot_bytes = sid, s.length
        taken.add(sid)
    free = [(s.id, s.length, set(s.sectors)) for s in samples.values() if s.id not in keep | taken]
    placed, short, _ = fit([(p.file, p.bytes) for p in plan.pads if not p.slot], free)
    if short:
        raise BankError("no factory slot big enough for " + ", ".join(f"{fn} ({b} B)" for fn, b in short))
    for fn, _, sid, length in placed:
        by_file[fn].slot, by_file[fn].slot_bytes = sid, length

    # 2. hosts: fixed-pitch sounds, the ones the overwritten slots change anyway first
    over = {p.slot for p in plan.pads}
    damaged = {n for n, ids in sounds.items() if over & set(ids)}
    fixed = {n for n in sounds if n not in keep_sounds and reader.read(keymap_at[n], DESC)[FIXED_PITCH_BYTE] == 0}
    hosts: dict = {}
    for p in sorted(plan.pads, key=lambda x: x.pad):
        own = sorted(n for n in fixed - set(hosts.values()) if p.slot in sounds[n])
        other = sorted(n for n in fixed & damaged - set(hosts.values()))
        rest = sorted(fixed - damaged - set(hosts.values()), key=lambda n: (len(uses.get(n, [])), n))
        pick = (own or other or rest or [None])[0]
        if pick is None:
            raise BankError(f"pad {p.pad}: no fixed-pitch factory sound left to host it")
        hosts[p.pad] = p.host = pick
        desc = B.descriptor([B.zone(p.slot)], reader.read(keymap_at[pick], DESC))
        plan.keymaps.append((pick, keymap_at[pick], desc.hex()))
    plan.hosts = sorted(hosts.values())
    plan.damaged = sorted(damaged - set(plan.hosts))
    changed = set(plan.hosts) | damaged
    plan.changed_kits = sorted(k for k, names in kits.items() if changed & set(names))

    secs = {b * SECTOR for p in plan.pads for b in samples[p.slot].sectors}
    secs |= {a // SECTOR * SECTOR for _, a, _ in plan.keymaps} | {(a + DESC - 1) // SECTOR * SECTOR
                                                                  for _, a, _ in plan.keymaps}
    plan.sectors = sorted(s for s in secs if s != TOC_SECTOR) + ([TOC_SECTOR] if TOC_SECTOR in secs else [])
    return plan


def drum_set(plan: BankPlan) -> B.Build:
    """The user-memory files: Drum Set `kit` (its drum kit and bass program), and unless the plan is minimal, an
    empty 1-bar pattern and a one-step song, both numbered `kit`, that select it."""
    host = {p.pad: p.host for p in plan.pads}
    pads = [B.pad(host[k]) if k in host else B.pad(plan.filler, level=0) for k in range(1, PADS + 1)]
    b = B.Build()
    b.kits[plan.kit] = f.Program(plan.name, pads)
    b.basses[plan.kit] = f.Program(plan.name, [B.pad(plan.bass, assign=0, release=24)], npads_byte=1, rec=16)
    if plan.pattern:
        b.patterns[plan.kit] = f.Pattern(plan.name, bars=1, tempo=120, kit=plan.kit, bass=plan.kit)
        b.songs[plan.kit] = f.Song(plan.name, 120, [f.Step(plan.kit)])
    return b


def write_bank(plan: BankPlan, out) -> list:
    """Into `out`: the WAVs (renamed NN_name.wav), slots.tsv and keymaps_nor.tsv (what `sr18 install OUT --dump D`
    reads), restore.syx (`sr18 restore`), bank.json (the plan as data) and bank.txt (the summary it returns)."""
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for p in plan.pads:
        shutil.copyfile(p.source, out / p.file)
    rows = ["file\tbytes\tslot\tslot_bytes\tpad\thost"]
    rows += [f"{p.file}\t{p.bytes}\t{p.slot}\t{p.slot_bytes}\t{p.pad}\t{p.host}" for p in plan.pads]
    (out / "slots.tsv").write_text("\n".join(rows) + "\n")
    rows = ["sound\tflash\tsector\tdescriptor"]
    rows += [f"{s}\t{a:#x}\t{a // SECTOR:#x}\t{h}" for s, a, h in plan.keymaps]
    (out / "keymaps_nor.tsv").write_text("\n".join(rows) + "\n")
    w = B.write(drum_set(plan), f.setup_file(None), out / "restore.syx")
    back = f.capture_files((out / "restore.syx").read_bytes())
    kit = f.decode(f.KIT, back[(f.KIT, plan.kit)])
    assert [p.name for p in kit.pads] == [p.name for p in drum_set(plan).kits[plan.kit].pads]
    (out / "bank.json").write_text(json.dumps({**plan.as_dict(), "restore": {"blocks": w.blocks, "bytes": w.size}},
                                              indent=1) + "\n")
    lo, hi = plan.minutes
    lines = [f"user Drum Set {plan.kit:02d} {plan.name}: {len(plan.pads)} samples, "
             f"{sum(p.bytes for p in plan.pads) / 1e6:.2f} MB -> {len(plan.pads)} factory slots; "
             f"{len(plan.sectors)} sound-ROM sectors to write (about {lo}-{hi} min)"]
    for p in sorted(plan.pads, key=lambda x: x.pad):
        lines.append(f"  pad {p.pad:2d} {'DRUM' if p.pad <= 12 else 'PERC'} {p.file:<28} {p.bytes:>8} B "
                     f"{p.rate} Hz {p.channels}ch -> slot {p.slot} ({p.slot_bytes} B), host {p.host}")
    if plan.empty_pads:
        lines.append(f"  empty pads (silent, {plan.filler} at level 0): {plan.empty_pads}")
    lines.append(f"  sectors: {' '.join(f'{s:#x}' for s in plan.sectors)} (the sound directory last)")
    lines.append(f"changes to the factory set (gone until the ROM is restored): {len(plan.changed_sounds)} sounds "
                 f"({len(plan.hosts)} re-pointed, {len(plan.damaged)} playing a new sample through their old "
                 f"keymap), {len(plan.changed_kits)} factory programs")
    lines.append(f"  sounds: {', '.join(plan.changed_sounds)}")
    lines.append(f"  programs: {', '.join(plan.changed_kits)}")
    shape = "pattern and song %02d select it" % plan.kit if plan.pattern else "minimal: setup and Drum Set only"
    lines.append(f"restore.syx: {w.blocks} blocks ({shape}); it REPLACES every user pattern, song and Drum Set")
    lines.append(f"then: sr18 install {out} --dump DUMP --go; sr18 restore {out / 'restore.syx'} --go; power-cycle")
    (out / "bank.txt").write_text("\n".join(lines) + "\n")
    return lines


def build_bank(wavs, dump_dir, out, **kw) -> BankPlan:
    """`plan_bank` over a folder of WAVs (`pads_from_dir`) or a {pad: path} dict, then `write_bank` into `out`."""
    pads = wavs if isinstance(wavs, dict) else pads_from_dir(wavs)
    plan = plan_bank(dump_dir, pads, **kw)
    write_bank(plan, out)
    return plan
