"""studiotools.sr18file: every file type round-trips, blocks pass the mount's rules, packets decode back to the
same blocks. With our dump on disk (local only, reference/), the 12 files in it are rebuilt byte for byte."""
import os
import random
from pathlib import Path

import pytest

from jtxremote.formats import sr18file as f

CAPTURES = Path(os.environ.get("SR18_CAPTURES", "/nonexistent"))   # a unit's own dumps: local only


def a_pattern():
    p = f.Pattern(name="TEST 1", bars=2, tempo=133, kit=f.preset(59), bass=4, transpose=-3)
    p.tracks[0] = [f.Note(0, 0, 127, 12), f.Note(0, 3, 80, 12), f.Note(767, 1, 1, 1)]
    p.tracks[5] = [f.Note(96, 11, 64, 300)]
    p.tracks[8] = [f.Note(0, 28, 100, 72), f.Bend(48, -8192), f.Bend(50, 8191), f.Note(200, 61, 90, 0xFFFF)]
    p.tracks[11] = [f.Note0(10, 40, 33)]
    return p


def a_kit(pads, rec):
    return f.Program("Rock06", [f.Pad(b"DeepKik\0", 87, 1, 0, 1, 49, (i % 10), (i % 25) - 12, 99, 50,
                                      *((3, 24) if rec == 16 else ())) for i in range(pads)],
                     npads_byte=pads, rec=rec, eq=5, reverb=22, level_a=93, level_b=70)


def test_pattern_round_trip():
    p = a_pattern()
    data = p.file()
    assert f.checksum_ok(data) and len(data) == 59 + 6 * 6 + 4 * 2 + 4
    q = f.Pattern.read(data)
    assert q == p and q.file() == data and not q.problems()


def test_pattern_problems_are_what_the_unit_refuses():
    p = a_pattern()
    p.tracks[1] = [f.Note(768, 0, 100, 1)]          # at the pattern's length
    p.tracks[2] = [f.Note(5, 0, 0, 1)]              # velocity 0
    p.tracks[3] = [f.Note(9, 0, 1, 1), f.Note(8, 0, 1, 1)]
    p.tracks[4] = [f.Bend(0, 1)]                    # a bend on perc
    bad = " ".join(p.problems())
    for word in ("outside", "velocity 0", "time order", "bend off"):
        assert word in bad
    assert f.Pattern(bars=33).problems()            # 33 bars of 4/4 > 12,288 ticks
    assert not f.Pattern(bars=32).problems()


def test_song_round_trip():
    s = f.Song("FUNK 1", 96, [f.Step(0), f.Step(0, b=True, fill=1152), f.Step(124, preset=True), f.Step(99, True, False, 1)],
               [f.TempoChange(1, 3, 300), f.TempoChange(3, 0, 30)])
    data = s.file()
    assert len(data) == 28 + 3 * 4 + 4 * 2
    assert f.Song.read(data) == s and not s.problems()
    assert f.Song("X", 96, [f.Step(0)] * 255).problems()


def test_programs_round_trip():
    for pads, rec in ((24, 14), (1, 16)):
        k = a_kit(pads, rec)
        data = k.file()
        assert len(data) == 17 + pads * rec
        assert f.Program.read(data) == k


def test_setup_factory_and_round_trip():
    s = f.setup_file()
    assert len(s) == 129 and f.checksum_ok(s)
    v = f.read_setup(s)
    assert v["drums.channel"] == 10 and v["perc.channel"] == 10 and v["bass.channel"] == 1
    assert [v[f"perc.pad{i}_note"] for i in range(1, 13)] == list(f.PERC_PAD_NOTES)
    assert f.setup_file(v) == s
    assert f.read_setup(f.setup_file({"perc.channel": 9}))["perc.channel"] == 9
    with pytest.raises(f.SR18FileError):
        f.setup_file({"no.such": 1})


def test_decode_encode_every_type():
    files = {(f.SETUP, 0): f.setup_file(), (f.PATTERN, 3): a_pattern().file(), (f.SONG, 3): f.Song("S", 120).file(),
             (f.KIT, 7): a_kit(24, 14).file(), (f.BASS, 7): a_kit(1, 16).file()}
    for (t, _), data in files.items():
        assert f.encode(t, f.decode(t, data)) == data


def big_files():
    p = a_pattern()
    p.bars = 8
    p.tracks[0] = [f.Note(i * 12, i % 12, 100, 12) for i in range(256)]      # 1,500+ bytes: many blocks
    return {(f.SETUP, 0): f.setup_file(), (f.PATTERN, 0): p.file(), (f.PATTERN, 99): a_pattern().file(),
            (f.SONG, 0): f.Song("S", 120, [f.Step(0)] * 30).file(), (f.SONG, 99): f.Song("T", 90).file()}


def test_blocks_pass_the_mount_rules():
    files = big_files()
    blocks = f.allocate(files)
    assert len(blocks) == sum(f.blocks_needed(len(x)) for x in files.values())
    assert f.check_image(blocks) == []
    assert f.read_files(blocks) == files
    by_file = {}
    for b in blocks:
        assert len(b) == 64
        h = f.BlockHeader.read(b)
        assert h.type < 6 and h.id < 100 and h.nbytes <= 60 and h.reserved == 0 and h.top == 1
        by_file.setdefault((h.type, h.id), []).append(h)
    for key, hs in by_file.items():
        assert [h.seq for h in hs] == list(range(len(hs)))
        assert all(h.nbytes == 60 for h in hs[:-1])
        assert sum(files[key]) & 0xFF == 0xFF


def test_check_image_finds_what_the_mount_frees():
    blocks = f.allocate(big_files())
    bad = list(blocks)
    bad[1] = bad[1][:10] + bytes([bad[1][10] ^ 1]) + bad[1][11:]                         # a file's sum broken
    assert any("0xFF" in p for p in f.check_image(bad))
    bad = list(blocks)
    bad[0] = (int.from_bytes(bad[0][:4], "little") | 1 << 29).to_bytes(4, "little") + bad[0][4:]
    assert any("29-30" in p for p in f.check_image(bad))
    bad = list(blocks)
    del bad[4]                                                                           # a gap in a chain
    assert f.check_image(bad)
    with pytest.raises(f.SR18FileError):
        f.allocate({(f.PATTERN, 0): b"\x01\x02"})                                        # no checksum
    with pytest.raises(f.SR18FileError):
        f.allocate({(f.PATTERN, 100): f.with_checksum(b"x")})


def test_k1_round_trip():
    rnd = random.Random(18)
    for n in (2, 7, 70, 71):
        data = bytes(rnd.randrange(256) for _ in range(n))
        packed = f.pack_k1(data)
        assert all(b < 0x80 for b in packed)
        assert f.unpack_k1(packed) == data
    assert f.pack_k1(bytes([0x80, 1])) == bytes([0x40, 0, 1])          # the carrier is most significant first


def test_restore_messages_decode_back_to_the_blocks():
    blocks = f.allocate(big_files()) * 10            # more than 255 packets: the number's high byte is used
    msgs = f.restore_messages(blocks)
    assert f.command(msgs[0]) == f.HEADER and f.payload(msgs[0]) == f.HEADER_PAYLOAD
    assert f.command(msgs[-1]) == f.END and f.end_count(msgs[-1]) == len(blocks)
    assert all(len(m) == 87 and f.command(m) == f.DATA for m in msgs[1:-1])
    assert all(b < 0x80 for m in msgs for b in m[1:-1])
    for n, m in enumerate(msgs[1:-1]):
        d = f.unpack_k1(f.payload(m))
        assert f.packet_ok(d) and int.from_bytes(d[0:2], "little") == n == int.from_bytes(d[4:6], "little")
    blob = b"".join(msgs)
    (dump,) = f.split_dumps(f.split_messages(blob))
    assert f.dump_blocks(dump) == blocks


def test_end_message_matches_the_units():
    assert f.message(f.END, f.pack_k1((81).to_bytes(2, "little"))) == bytes.fromhex("f000000e2d06005100f7")


@pytest.mark.skipif(not (CAPTURES / "sr18-sysex.syx").exists(), reason="our SR18 dump is local only (reference/)")
def test_our_dump_rebuilt_byte_for_byte():
    """The 12 files of the pre-reset dump decode and encode back to the same bytes; its packets repack to the wire."""
    msgs = f.split_messages((CAPTURES / "sr18-sysex.syx").read_bytes())
    (dump,) = f.split_dumps(msgs)
    assert dump[0] == f.message(f.HEADER, f.HEADER_PAYLOAD) and f.end_count(dump[-1]) == 81
    for m in dump[1:-1]:
        assert f.message(f.DATA, f.pack_k1(f.unpack_k1(f.payload(m)))) == m
    blocks = f.dump_blocks(dump)
    assert f.check_image(blocks) == []
    files = f.read_files(blocks)
    assert len(files) == 12
    for (t, _), data in files.items():
        assert f.encode(t, f.decode(t, data)) == data
    again = f.allocate(files)
    assert f.check_image(again) == [] and f.read_files(again) == files


@pytest.mark.skipif(not (CAPTURES / "factory-outs-on" / "sysex.syx").exists(), reason="local only (reference/)")
def test_factory_setup_is_the_reset_units():
    """FACTORY is what the factory-reset unit saved, but for the three OUTs Jonno turned on first."""
    files = f.capture_files((CAPTURES / "factory-outs-on" / "sysex.syx").read_bytes())
    assert f.setup_file({"drums.out": 1, "perc.out": 1, "bass.out": 1}) == files[(f.SETUP, 0)]
