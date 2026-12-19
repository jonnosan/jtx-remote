"""A song file (songs/NAME.toml): everything song-specific for the MP3 -> SR-18 pipeline, with defaults.

[source]  title, credit, licence, url (optional: without one, pass your own copy with --mp3), sha256, bpm_hint
[grid]    optional overrides of what `grid` measures: bpm (the record's), beat0 (s, the first downbeat), bars,
          downbeat (0-3: which beat of the kick fit is beat 1)
[play]    bpm (the SR-18's tempo; default the record's, rounded), lead_bars (a lead-in bar for a pickup)
[drums]   kick = a stock "Sound__sampleid"; hat, clap = "auto" or where to cut them from; groove = true carries the
          record's hat feel (per-16th-in-the-beat timing in ticks, per-hit velocity from loudness); hat_vote = the
          share of a block's strongest hat onset a step needs to count (default 0.5; lower keeps ghost notes);
          groove_timing = false keeps the feel's accents but not its timing (a straight drum machine);
          open_hat = "Sound__sampleid" (a stock open hat) takes, per 4-bar section, the 16th whose averaged hat
          ring (10 ms smoothed) lasts open_ms (default 95), among open_steps (16ths in the beat, default [2, 3, 4]),
          to DRUM pad 4; choke (default true) puts the two hat pads in one assign group; hat_ring = true writes the
          record's closed-hat ring per pattern (hat_ring_ms) for the device's hat-pad decay; hat2 = {from_bar,
          sound = "Sound__sampleid"} plays the closed hats from that bar on a stock sound on DRUM pad 5
[hits]    the BASS line's sampled hits: grouping thresholds, exact_bars, zones per keymap, key0
[vocals]  enabled ("auto": on when the vocal stem carries the song), gate_db, max_seconds
[delay_ticks]  per-voice delay in sequencer ticks (96 per quarter note)
[variants.NAME]  rate (Hz, before the tempo correction), vocals ("all", "repeated" or "none")
"""
import copy
import hashlib
import pathlib

try:
    import tomllib
except ImportError:            # Python < 3.11
    import tomli as tomllib

DEFAULTS = {
    "source": {"title": "", "credit": "", "licence": "", "url": "", "sha256": "", "bpm_hint": 120.0},
    "grid": {"bpm": None, "beat0": None, "bars": None, "downbeat": None},
    "play": {"bpm": None, "lead_bars": 1},
    "drums": {"kick": "TekKik1__ac4f5f64", "hat": "auto", "clap": "auto", "groove": False, "hat_vote": 0.5,
               "open_hat": "", "open_ms": 95, "open_steps": [2, 3, 4], "choke": True, "groove_timing": True,
               "hat_ring": False, "hat2": {}},
    "hits": {"thr": 0.6, "chroma_thr": 0.97, "floor_db": -48.0, "exact_bars": 8, "zones": 16, "pattern_bars": 8,
             "key0": 40},
    "vocals": {"enabled": "auto", "gate_db": -38.0, "max_seconds": 6.0},
    "delay_ticks": "auto",     # or {kick, hat, clap, synth, vocals} in ticks
    "variants": {},
    "demucs": {"model": "htdemucs_ft"},
}
DEFAULT_VARIANTS = {"full": {"rate": 22050, "vocals": "all"}}


def _merge(base, over):
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict) and k not in ("variants", "delay_ticks"):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def load(path) -> dict:
    """The song file merged over the defaults; adds `slug` (the file name) and `path`."""
    path = pathlib.Path(path)
    with open(path, "rb") as f:
        cfg = _merge(copy.deepcopy(DEFAULTS), tomllib.load(f))
    if not cfg["variants"]:
        cfg["variants"] = copy.deepcopy(DEFAULT_VARIANTS)
    cfg["slug"], cfg["path"] = path.stem, str(path)
    return cfg


def work_dir(cfg, root=None) -> pathlib.Path:
    """Where a song's files go: ROOT/<slug>, ROOT defaulting to ./work."""
    return pathlib.Path(root or "work") / cfg["slug"]


def sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def stems_dir(work: pathlib.Path) -> pathlib.Path:
    """The demucs output folder for the song (stems/<model>/<track name>/)."""
    found = sorted(p for p in (work / "stems").glob("*/*") if (p / "drums.wav").exists())
    if not found:
        raise FileNotFoundError(f"no stems under {work/'stems'}: run `fetch` first")
    return found[0]
