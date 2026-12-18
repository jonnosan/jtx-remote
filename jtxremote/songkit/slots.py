"""Step `slots`: which factory sample each new sample overwrites, and how many flash sectors that rewrites.

A new sample is written over a factory sample in place: same 8-hex name, its record (12-byte header plus PCM) no
longer than the slot's. The factory sample is gone afterwards (keep a dump of the sound ROM). Slots the song
still plays from ROM, such as the stock kick's samples, are kept. Placement is largest first, into the smallest
slot that holds it, preferring a slot in a sector already being rewritten, since each 128 KB sector is one
erase and write.

The slot table comes from the owner's own sound-ROM dump (jtx-remote sr18 ... dump), read with sr18_soundrom.
"""
import csv
import json

from ..devices.sr18_soundrom import DumpReader, SoundRom

SECTOR = 128 * 1024
MIN_PER_SECTOR = (2, 3)     # minutes, the optimised writer's estimate (the unoptimised one takes 20-30)


def factory_slots(dump_dir):
    rom = SoundRom(DumpReader(dump_dir).read)
    sounds = rom.sounds()
    return [(s.id, s.length, set(s.sectors)) for s in rom.samples()], sounds


def _best_fit(need, free):
    """Largest sample first, into the smallest slot that holds it, preferring sectors already being rewritten."""
    free = list(free)
    placed, short, touched = [], [], set()
    for f, b in need:
        fits = [i for i, s in enumerate(free) if s[1] >= b]
        if not fits:
            short.append((f, b))
            continue
        i = min(fits, key=lambda i: (len(free[i][2] - touched), free[i][1]))
        placed.append((f, b, free[i][0], free[i][1]))
        touched |= free[i][2]
        free.pop(i)
    return placed, short, touched


def fit(need, slots, keep=()):
    """need: [(file, bytes)]; slots: [(id, length, sectors)]. Returns (placed [(file, bytes, id, length)], short,
    touched sectors). (Filling the roomiest sectors first, or one sector at a time, rewrote more: 19 Dec 2026.)"""
    free = sorted([s for s in slots if s[0] not in set(keep)], key=lambda s: s[1])
    return _best_fit(sorted(need, key=lambda x: -x[1]), free)


def run(cfg, work, dump_dir, variant=None):
    variant = variant or next(iter(cfg["variants"]))
    up = work / "render" / f"upload_{variant}"
    need = [(r["file"], int(r["bytes"])) for r in csv.DictReader(open(up / "manifest.tsv"), delimiter="\t")]
    slots, sounds = factory_slots(dump_dir)
    kick_sound = json.loads((up / "plan.json").read_text())["kick"].split("__")[0]   # the kick render chose
    keep = {sid for s in sounds if s.name == kick_sound for sid in s.sample_ids}
    placed, short, touched = fit(need, slots, keep)
    rows = ["file\tbytes\tslot\tslot_bytes"] + [f"{f}\t{b}\t{sid}\t{L}" for f, b, sid, L in placed]
    (up / "slots.tsv").write_text("\n".join(rows) + "\n")
    lo, hi = (len(touched) * m for m in MIN_PER_SECTOR)
    print(f"{len(need)} samples, {sum(b for _, b in need)/1e6:.2f} MB: {len(placed)} placed, {len(short)} with no slot big enough; "
          f"{len(touched)} sectors to rewrite (about {lo}-{hi} min with the optimised writer); kept: {sorted(keep)}")
    for f, b in short:
        print(f"  no slot for {f} ({b/1e3:.0f} KB)")
    return placed, short, touched
