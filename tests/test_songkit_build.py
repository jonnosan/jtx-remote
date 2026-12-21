"""songkit build: the pure parts (the full build needs a unit's sound-ROM dump; it was checked byte for byte
against the build that is on the unit)."""
from jtxremote.songkit import build as B


def test_hat_decay_nearest_and_long():
    assert B.hat_decay(None) == 99
    assert B.hat_decay(45) == 20
    assert B.hat_decay(60) == 30
    assert B.hat_decay(79) == 99


def test_zone_and_descriptor_sizes():
    z = B.zone("1596ebdf", 40, 40, 40)
    assert len(z) == 18 and z[:8] == b"1596ebdf"
    assert len(B.descriptor([z], bytes(B.DESC))) == B.DESC


def test_normalise_moves_late_vocals_and_clamps_bass():
    plan = {"ticks_per_quarter": 96, "patterns": [
        {"first_bar": 1, "bars": 2, "drum_events": [], "bass_events": [[768, 40, 100, 10]],
         "perc_events": [[800, "v.wav"]], "perc_pads": ["v.wav"]},
        {"first_bar": 3, "bars": 2, "drum_events": [], "bass_events": [], "perc_events": [], "perc_pads": []}]}
    said = B.normalise(plan)
    assert plan["patterns"][0]["bass_events"][0][0] == 767
    assert plan["patterns"][1]["perc_events"] == [[32, "v.wav"]] and plan["patterns"][1]["perc_pads"] == ["v.wav"]
    assert plan["patterns"][0]["perc_pads"] == [] and len(said) == 2


def test_demo_kit_id_is_free_of_the_song_range():
    assert B.DEMO_ID == 99
