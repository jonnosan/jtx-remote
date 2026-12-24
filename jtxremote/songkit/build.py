"""Step `build`: a song's SR-18 data from a rendered variant (`render/upload_<variant>/`) and your SR-18's sound-ROM
dump: the serial-flash restore (`restore.syx`: one user pattern and one user Drum Set per song pattern, the song,
the factory setup with SET MODE = PATT and pattern tempo) and the sound-ROM keymap rewrites (`keymaps_nor.tsv`: per
host sound, its 292-byte keymap's flash address, sector and new bytes) that make the uploaded samples playable.
Into WORK/build_<variant>/, with `layout.tsv` and `build.txt`. Files only: nothing is sent.

Hosts are factory sounds whose keymaps are rewritten to point at the uploaded samples: one factory bass sound per
pattern for its BASS keymap (one zone per key, root = key, so unpitched); a hat and a clap sound for the one-shots;
and for each vocal sample a factory drum sound whose keymap byte 290 is 0 (fixed pitch), one full-range zone, on the
pattern's PERC pads. Checked on the unit (December 2026, two songs): user Drum Sets play rewritten factory keymaps,
BASS and PERC, and the vocals play at their own pitch. **Sending the restore replaces every user pattern, song and
Drum Set on the unit.**
"""
from __future__ import annotations

import csv
import json
import pathlib
from collections import Counter
from dataclasses import dataclass, field

from ..devices.sr18_soundrom import MULTISAMPLES, REC, SECTOR, DumpReader, SoundRom
from ..formats import sr18file as f

DESC = 0x124
EMPTY_ZONE = bytes(8) + bytes([0, 99, 0, 127, 0, 127, 0, 0, 0x40, 0])  # as the factory leaves an unused zone
DRUM_GATE = 12                 # ticks a drum or perc hit is held (a 1/32)

# The kit pad DECAY (AMPLDCY 0-99) against the closed-hat ring it gives, measured on the unit 20 Dec 2026
# (set live with the 07 property batch, recorded off the unit's main out; ms to -20 dB above 7 kHz; a closed-hat
# sample whose own ring is ~80 ms; about +-5 ms). Decay 0 gave 50 ms (not monotonic): not used.
DECAY_RING = [(10, 19), (20, 44), (30, 61), (40, 64), (60, 66), (80, 70), (99, 80)]


def hat_decay(ring_ms):
    """The pad decay whose measured ring is nearest ring_ms (99, the sample as it is, for a long ring or none)."""
    if ring_ms is None or ring_ms >= DECAY_RING[-1][1] - 2:
        return 99
    return min(DECAY_RING, key=lambda r: abs(r[1] - ring_ms))[0]


def zone(sid: str, key_lo=0, key_hi=127, root=0x40, level=99) -> bytes:
    z = sid.encode("ascii").ljust(8, b"\0")[:8] + bytes([0, level, 0, 127, key_lo, key_hi, 0, 0, root, 0])
    assert len(z) == 18
    return z


def descriptor(zones: list[bytes], factory: bytes) -> bytes:
    assert len(zones) <= 16
    out = b"".join(zones) + EMPTY_ZONE * (16 - len(zones)) + factory[288:DESC]
    assert len(out) == DESC
    return out


def pad(sound: str, level=99, assign=1, release=None) -> f.Pad:
    extra = () if release is None else (0, release)
    return f.Pad(sound.encode("latin-1").ljust(8, b"\0"), level, 0, 50, 0, 0, assign, 0, 99, 99, *extra)


def normalise(plan, slack=8):
    """Put every event where the unit can play it. A vocal piece (songkit splits a long phrase into pieces, all
    listed on the pattern where the phrase starts) moves to the pattern its absolute time falls in, and its sample
    joins that pattern's PERC pads. A drum or BASS event up to `slack` ticks past its pattern's end is clamped to
    the last tick (songkit's later fix, a78a835); a BASS key means something only in its own pattern's keymap, so
    those can't move. Returns a list of what changed."""
    tpq, pats, said = plan["ticks_per_quarter"], plan["patterns"], []
    starts = [(int(p["first_bar"]) - 1) * 4 * tpq for p in pats]
    ticks = [int(p["bars"]) * 4 * tpq for p in pats]
    moved = [[] for _ in pats]
    for i, p in enumerate(pats):
        keep = []
        for ev in p.get("perc_events", []):
            t = int(ev[0])
            if 0 <= t < ticks[i]:
                keep.append(ev)
                continue
            a = starts[i] + t
            j = next((k for k in range(len(pats)) if starts[k] <= a < starts[k] + ticks[k]), None)
            if j is None:
                raise ValueError(f"pattern {i}: vocal {ev[1]} at {t} falls outside the song")
            moved[j].append([a - starts[j], *ev[1:]])
            said.append(f"vocal {ev[1]}: pattern {i} tick {t} -> pattern {j} tick {a - starts[j]}")
        p["perc_events"] = keep
        for key in ("drum_events", "bass_events"):
            for ev in p.get(key, []):
                if ticks[i] <= ev[0] < ticks[i] + slack:
                    said.append(f"{key[:4]} event: pattern {i} tick {ev[0]} clamped to {ticks[i] - 1}")
                    ev[0] = ticks[i] - 1
                elif not 0 <= ev[0] < ticks[i]:
                    raise ValueError(f"pattern {i}: {key} event at {ev[0]}, outside 0..{ticks[i] - 1}")
    for j, evs in enumerate(moved):
        pats[j]["perc_events"] = sorted(pats[j]["perc_events"] + evs, key=lambda e: e[0])
    for p in pats:
        p["perc_pads"] = sorted({e[1] for e in p["perc_events"]} | set(p.get("perc_pads", [])) & {e[1] for e in p["perc_events"]})
    return said




# ---- the restore image (the parts of a song build this step needs) ----------------------------------------------
@dataclass
class Build:
    """Patterns, songs and user Drum Sets by number. A user Drum Set n is a drum kit file and a bass program file,
    both id n; a pattern plays it when its kit / bass is n."""
    patterns: dict = field(default_factory=dict)
    songs: dict = field(default_factory=dict)
    kits: dict = field(default_factory=dict)
    basses: dict = field(default_factory=dict)
    unmapped: Counter = field(default_factory=Counter)

    def files(self, setup_bytes: bytes) -> dict:
        out = {(f.SETUP, 0): setup_bytes}
        out.update({(f.PATTERN, i): p.file() for i, p in self.patterns.items()})
        out.update({(f.SONG, i): s.file() for i, s in self.songs.items()})
        out.update({(f.KIT, i): k.file() for i, k in self.kits.items()})
        out.update({(f.BASS, i): b.file() for i, b in self.basses.items()})
        return out

    def problems(self) -> list[str]:
        out = [f"pattern {i}: {p}" for i, pt in self.patterns.items() for p in pt.problems()]
        return out + [f"song {i}: {p}" for i, s in self.songs.items() for p in s.problems()]


def factory_setup(changes: dict | None = None) -> tuple[bytes, list[str]]:
    said = f"; changed: {', '.join(f'{k}={v}' for k, v in changes.items())}" if changes else ""
    return f.setup_file(changes), [f"setup: the factory values{said}"]


@dataclass(frozen=True)
class Written:
    path: pathlib.Path | None
    blocks: int
    packets: int
    size: int


def write(build: Build, setup_bytes: bytes, out: pathlib.Path | None) -> Written:
    bad = build.problems()
    blocks = f.allocate(build.files(setup_bytes))
    bad += f.check_image(blocks)
    if bad:
        raise ValueError("the unit would refuse this: " + "; ".join(bad[:8]))
    data = b"".join(f.restore_messages(blocks))
    if out is not None:
        pathlib.Path(out).write_bytes(data)
    return Written(out, len(blocks), len(blocks), len(data))


def summary(build: Build, w: Written) -> list[str]:
    lines = []
    for i, p in sorted(build.patterns.items()):
        counts = [sum(len(p.track(layer, v)) for v in range(4)) for layer in range(3)]
        lines.append(f"  pattern {i:02d} {p.name:<8} {p.bars:>2} bars  drums {counts[0]:>4}  perc {counts[1]:>3}  "
                     f"bass {counts[2]:>4}  {f.blocks_needed(len(p.file()))} blocks")
    for i, s in sorted(build.songs.items()):
        lines.append(f"  song    {i:02d} {s.name:<8} {s.tempo} bpm, {len(s.steps)} steps")
    lines.append(f"  {w.blocks} blocks of {f.FS_BLOCKS} ({100 * w.blocks / f.FS_BLOCKS:.1f}%), {w.packets} packets, "
                 f"{w.size} bytes")
    return lines


DEMO_ID = 99                   # the demo Drum Set and the empty pattern that selects it


def build(upload: pathlib.Path, dump, out: pathlib.Path, song_name: str = "", id0: int = 0,
          demo: bool = False) -> list[str]:
    """Write restore.syx, keymaps_nor.tsv, layout.tsv and build.txt into `out`; return build.txt's lines.
    `demo`: also a Drum Set to play by hand, user pattern / Drum Set 99 (an empty bar that selects it): PERC pads
    1-12 the 12 most-played vocals, DRUM pads 1-12 the 12 most-played BASS hits (each on a fixed-pitch drum host,
    one full-range zone, so it plays at its own pitch), both in the order the song first plays them."""
    upload, out = pathlib.Path(upload), pathlib.Path(out)
    plan = json.loads((upload / "plan.json").read_text())
    fixes = normalise(plan)
    slot = {r["file"]: r["slot"] for r in csv.DictReader((upload / "slots.tsv").read_text().splitlines(), delimiter="\t")}
    keymaps: dict[int, list[dict]] = {}
    for r in csv.DictReader((upload / "keymaps.tsv").read_text().splitlines(), delimiter="\t"):
        keymaps.setdefault(int(r["pattern"]), []).append(r)

    reader = DumpReader(dump)
    rom = SoundRom(reader.read)
    base = rom._table_base(MULTISAMPLES)
    recs = {name: base + 4 + off + i * REC for i, off, _, name in rom._records(MULTISAMPLES)}
    kits = rom.kits()
    kick = plan["kick"].split("__")[0]
    assert kick in recs, kick
    if plan.get("ohat"):
        assert plan["ohat"]["sound"].split("__")[0] in recs, plan["ohat"]

    # host sounds: factory bass sounds for the BASS keymaps, a hat and a clap sound for the one-shots
    pats = plan["patterns"]
    bass_sounds = sorted({s for k, v in kits.items() if k.startswith("bass:") for s in v} - {kick})
    need = sum(1 for i in range(len(pats)) if keymaps.get(i + 1))
    if need > len(bass_sounds):
        raise ValueError(f"{need} BASS keymaps, only {len(bass_sounds)} factory bass sounds to host them")
    drum_sounds = sorted({s for k, v in kits.items() if k.startswith("drum:") for s in v} - {kick})
    hat_host = next(s for s in drum_sounds if "HatCl" in s or "ClHat" in s)
    clap_host = next(s for s in drum_sounds if "Clap" in s)

    nor = []                                      # (sound, flash, new descriptor)
    for host, wav in ((hat_host, "hat.wav"), (clap_host, "clap.wav")):
        if wav in slot:
            nor.append((host, recs[host], descriptor([zone(slot[wav])], reader.read(recs[host], DESC))))

    # PERC: each vocal sample gets its own host, a factory drum sound whose descriptor's byte 290 is 0 (fixed
    # pitch: checked on the unit, the vocals play at their own pitch), rewritten to one full-range zone on the sample, so
    # it plays at its own pitch whatever key the pad sends. A pattern's perc_pads are its PERC pads 1..n.
    vocals = sorted({w for p in plan["patterns"] for w in p.get("perc_pads", [])})
    taken = {kick, hat_host, clap_host}
    fixed = [s_ for s_ in drum_sounds if s_ not in taken and reader.read(recs[s_], DESC)[290] == 0]
    if len(vocals) > len(fixed):
        raise ValueError(f"{len(vocals)} vocal samples, only {len(fixed)} fixed-pitch drum sounds to host them")
    vhost = dict(zip(vocals, fixed))
    for w, host_ in vhost.items():
        nor.append((host_, recs[host_], descriptor([zone(slot[w])], reader.read(recs[host_], DESC))))

    demo_vox, demo_hits, hhost = [], [], {}
    if demo:
        first, uses = {}, {}
        for i, p in enumerate(pats):
            for ev in p.get("perc_events", []):
                first.setdefault(ev[1], (i, int(ev[0])))
                uses[ev[1]] = uses.get(ev[1], 0) + 1
            km = {int(r["key"]): r["sample"] for r in keymaps.get(i + 1, [])}
            for ev in p.get("bass_events", []):
                w = km.get(int(ev[1]))
                if w:
                    first.setdefault(w, (i, int(ev[0])))
                    uses[w] = uses.get(w, 0) + 1
        def top(names):
            return sorted(sorted(names, key=lambda w: -uses[w])[:12], key=lambda w: first[w])
        demo_vox = top([w for w in uses if w in vhost])
        demo_hits = top([w for w in uses if w not in vhost])
        spare = [s_ for s_ in fixed if s_ not in vhost.values()]
        hhost = dict(zip(demo_hits, spare))
        for w, host_ in hhost.items():
            nor.append((host_, recs[host_], descriptor([zone(slot[w])], reader.read(recs[host_], DESC))))

    b = Build()
    hosts = iter(bass_sounds)
    layout = ["pattern\tdrum_set\tfirst_bar\tbars\tbass_host\tzones"]
    tpq = plan["ticks_per_quarter"]
    template = f.Program("", [pad(kick)] * 24)
    for i, p in enumerate(pats):
        n = id0 + i
        bars = int(p["bars"])
        km = keymaps.get(i + 1, [])
        host = next(hosts) if km else bass_sounds[0]
        if km:
            zs = [zone(slot[r["sample"]], int(r["key"]), int(r["key"]), int(r["root"]), int(r["level"])) for r in km]
            nor.append((host, recs[host], descriptor(zs, reader.read(recs[host], DESC))))
        name = f"{(song_name or 'SONG')[:5]}{n:02d}"[:8]
        pt = f.Pattern(name, bars=bars, tempo=int(plan["bpm"]), kit=n, bass=n)
        for t, padn, vel in sorted(map(tuple, p["drum_events"])):
            pt.track(f.DRUMS).append(f.Note(t, padn, max(1, vel), DRUM_GATE))
        pads_ = p.get("perc_pads", [])
        if len(pads_) > 12:
            raise ValueError(f"pattern {i}: {len(pads_)} PERC pads (12 max)")
        for ev in sorted(map(tuple, p["perc_events"]), key=lambda e: e[0]):
            t, w = ev[0], ev[1]                    # songkit: [tick, wav] (vocal triggers, full velocity)
            padn = pads_.index(w) if isinstance(w, str) else int(w)
            vel = int(ev[2]) if len(ev) > 2 else 127
            pt.track(f.PERC).append(f.Note(t, padn, max(1, vel), DRUM_GATE))
        for t, key, vel, ln in sorted(map(tuple, p["bass_events"])):
            pt.track(f.BASSLAYER).append(f.Note(t, key, max(1, vel), max(1, min(ln, pt.ticks - t))))
        b.patterns[n] = pt
        # DRUM pad 4: a stock open hat (songkit open_hat), played as is; with choke, the closed and open hat pads
        # share assign group 1 (2 = GROUP1), so the next hat cuts the open one, as a 909's closed hat does
        oh = plan.get("ohat")
        hat_assign = 2 if oh and oh.get("choke") else 1
        drum = [pad(kick), pad(hat_host, assign=hat_assign), pad(clap_host)]
        drum[1] = f.Pad(**{**drum[1].__dict__, "decay": hat_decay(p.get("hat_ring_ms"))})
        drum += [pad(oh["sound"].split("__")[0], assign=hat_assign)] if oh else [template.pads[3]]
        drum += template.pads[4:12]
        perc = [pad(vhost[w]) for w in pads_] + [pad(kick)] * (12 - len(pads_))   # PERC: the vocal pads
        b.kits[n] = f.Program(name, drum + perc)
        b.basses[n] = f.Program(name, [pad(host, assign=0, release=24)], npads_byte=1, rec=16)
        layout.append(f"{n}\t{n}\t{p['first_bar']}\t{bars}\t{host if km else '-'}\t{len(km)}")
        assert pt.ticks == bars * 4 * tpq
    b.songs[0] = f.Song((song_name or "SONG")[:8], int(plan["bpm"]), [f.Step(id0 + i) for i in range(len(pats))])
    if demo:
        if DEMO_ID in b.patterns:
            raise ValueError(f"the song already uses pattern {DEMO_ID}")
        name = f"{(song_name or 'SONG')[:4]}DEMO"
        hits = [pad(hhost[w]) for w in demo_hits] + [pad(kick)] * (12 - len(demo_hits))
        vox = [pad(vhost[w]) for w in demo_vox] + [pad(kick)] * (12 - len(demo_vox))
        b.kits[DEMO_ID] = f.Program(name, hits + vox)
        b.basses[DEMO_ID] = b.basses[id0]
        b.patterns[DEMO_ID] = f.Pattern(name, bars=1, tempo=int(plan["bpm"]), kit=DEMO_ID, bass=DEMO_ID)
        layout.append(f"{DEMO_ID}\t{DEMO_ID}\t-\t1\t-\t0")
        layout.append("# demo Drum Set 99, DRUM pads: " + " ".join(demo_hits))
        layout.append("# demo Drum Set 99, PERC pads: " + " ".join(demo_vox))

    setup, said = factory_setup({"kit.set_mode": 1, "tempo.mode": 0})
    out.mkdir(parents=True, exist_ok=True)
    w = write(b, setup, out / "restore.syx")

    # read the restore back and check it says what we meant
    back = f.capture_files((out / "restore.syx").read_bytes())
    for n, pt in b.patterns.items():
        q = f.decode(f.PATTERN, back[(f.PATTERN, n)])
        assert [len(q.track(L)) for L in range(3)] == [len(pt.track(L)) for L in range(3)] and q.kit == n
        assert f.decode(f.BASS, back[(f.BASS, n)]).pads[0].name == b.basses[n].pads[0].name
    s = f.decode(f.SONG, back[(f.SONG, 0)])
    assert [x.pattern for x in s.steps] == [id0 + i for i in range(len(pats))]

    sectors = sorted({fl // SECTOR for _, fl, _ in nor} | {(fl + DESC - 1) // SECTOR for _, fl, _ in nor})
    rows = ["sound\tflash\tsector\tdescriptor"] + [f"{s}\t{fl:#x}\t{fl // SECTOR:#x}\t{d.hex()}" for s, fl, d in nor]
    (out / "keymaps_nor.tsv").write_text("\n".join(rows) + "\n")
    (out / "layout.tsv").write_text("\n".join(layout) + "\n")
    lines = [(f"{plan['song']}: {len(b.patterns)} patterns, {len(b.kits)} user Drum Sets "
              f"({id0:02d}-{id0 + len(pats) - 1:02d}), song 00 of {len(s.steps)} steps at {s.tempo} BPM")]
    lines += said + summary(b, w)
    lines.append(f"keymaps: {len(nor)} factory sounds rewritten (hat -> {hat_host}, clap -> {clap_host}, "
                 f"BASS -> {need} bass sounds, PERC vocals -> {len(vhost)} fixed-pitch drum sounds), "
                 f"in {len(sectors)} sound-ROM sector(s) {[hex(x) for x in sectors]}")
    lines.append(f"kick: stock {kick}; the restore replaces every user pattern, song and Drum Set on the unit")
    lines += [f"normalised: {x}" for x in fixes]
    (out / "build.txt").write_text("\n".join(lines) + "\n")
    return lines


def run(cfg, work, dump_dir, variant=None):
    """The `build` step for each variant rendered (or the one named)."""
    names = [variant] if variant else sorted(p.name[len("upload_"):] for p in (pathlib.Path(work) / "render").glob("upload_*"))
    if not names:
        raise SystemExit("no rendered variant: run the render and slots steps first")
    title = cfg.get("source", {}).get("title", "") or "SONG"
    name = cfg.get("play", {}).get("name") or "".join(c for c in title.split()[0].upper() if c.isalnum())[:5] or "SONG"
    for v in names:
        up = pathlib.Path(work) / "render" / f"upload_{v}"
        if not (up / "slots.tsv").exists():
            raise SystemExit(f"{up}: no slots.tsv: run the slots step first")
        lines = build(up, dump_dir, pathlib.Path(work) / f"build_{v}", song_name=name,
                      demo=bool(cfg.get("play", {}).get("demo_kit")))
        print("\n".join(lines))
