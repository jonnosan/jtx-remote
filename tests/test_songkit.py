"""songkit: the parts that need no audio libraries: song files, the tempo fit, voice lag, slot fitting.
(The audio steps are checked end to end on real songs: a render must reproduce its earlier output byte for byte.)"""
import pathlib

import pytest

np = pytest.importorskip("numpy")

from jtxremote.songkit import grid, slots, songfile, timing   # noqa: E402

SONGS = pathlib.Path(__file__).parent.parent / "songs"


def test_song_files_load_with_defaults():
    for p in SONGS.glob("*.toml"):
        cfg = songfile.load(p)
        assert cfg["slug"] == p.stem
        assert cfg["source"]["credit"] and cfg["source"]["licence"]
        assert cfg["hits"]["zones"] == 16 and cfg["variants"]
        assert cfg["delay_ticks"] == "auto" or set(cfg["delay_ticks"]) == {"kick", "hat", "clap", "synth", "vocals"}


def test_shared_song_files_have_a_url_and_checksum():
    for p in SONGS.glob("*.toml"):
        cfg = songfile.load(p)
        assert cfg["source"]["url"].startswith("https://") and len(cfg["source"]["sha256"]) == 64


def test_merge_keeps_defaults_and_replaces_tables_wholesale(tmp_path):
    p = tmp_path / "x.toml"
    p.write_text('[source]\ntitle = "X"\n[hits]\nthr = 0.7\n[delay_ticks]\nkick = 1\nhat = 0\nclap = 0\nsynth = 0\nvocals = 0\n')
    cfg = songfile.load(p)
    assert cfg["hits"]["thr"] == 0.7 and cfg["hits"]["zones"] == 16          # merged
    assert cfg["delay_ticks"]["kick"] == 1 and len(cfg["delay_ticks"]) == 5    # replaced
    assert cfg["variants"] == songfile.DEFAULT_VARIANTS


def test_fit_tempo_finds_a_tempo_away_from_the_hint():
    beat = 60 / 124.77
    rng = np.random.default_rng(1)
    k = np.arange(450)
    on = 0.27 + k * beat + rng.normal(0, 0.004, len(k))
    on = np.sort(np.r_[on, on[::7] + beat / 2])           # some off-beat kicks
    b, icpt, sd = grid.fit_tempo(on, 125.0)
    assert abs(60 / b - 124.77) < 0.01
    assert abs(((icpt - 0.27) / beat + 0.5) % 1 - 0.5) < 0.02
    assert sd < 0.006


def test_lag_finds_a_shifted_envelope():
    sr = 1000 * 22
    t = np.arange(int(sr * 8.5)) / sr
    clicks = np.zeros_like(t)
    for x in np.arange(0.1, 8, 0.37):
        i = int(x * sr)
        clicks[i:i + 200] = np.exp(-np.arange(200) / 40)
    late = np.roll(clicks, int(0.012 * sr))
    starts = [0.0, 2.0, 4.0]
    v = timing.lag(clicks, sr, np.r_[np.zeros(int(0.2 * sr)), late], sr, starts, [s + 0.2 for s in starts], 2.0)
    assert abs(v - 0.012) <= 0.001


def test_slots_best_fit_prefers_open_sectors_and_keeps_kept():
    sl = [("a", 1000, {1}), ("b", 1000, {2}), ("c", 3000, {1}), ("k", 5000, {3})]
    placed, short, touched = slots.fit([("x", 2500), ("y", 900)], sl, keep={"k"})
    assert {p[0]: p[2] for p in placed} == {"x": "c", "y": "a"}       # y goes into sector 1, already open
    assert touched == {1} and not short
    placed, short, _ = slots.fit([("z", 6000)], sl)
    assert short == [("z", 6000)]
