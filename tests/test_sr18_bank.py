"""sr18_bank: a user Drum Set from WAVs over a synthetic sound ROM (no Alesis bytes), its files checked by the
writer's own readers, then installed and restored on the wire-level simulated unit."""
import struct
import wave

import pytest

from jtxremote.devices import sr18 as S
from jtxremote.devices import sr18_bank as K
from jtxremote.devices import sr18_cli as C
from jtxremote.devices import sr18_sim as M
from jtxremote.devices import sr18_soundrom as SR
from jtxremote.devices import sr18_writer as W
from jtxremote.formats import sr18file as f

QUIET = dict(log=lambda *_: None)
ROM_END = 0x100000
# sample id -> (flash, PCM bytes): spread over three sectors so placement has a choice
SAMPLES = {"a0000001": (0xA0000, 600), "a0000002": (0xA1000, 2000), "a0000003": (0xA2000, 5000),
           "a0000004": (0xA4000, 300), "c0000005": (0xC0000, 9000), "c0000006": (0xC4000, 1200),
           "e0000007": (0xE0000, 4000), "e0000008": (0xE2000, 100)}
# sound -> (sample ids, fixed pitch)
SOUNDS = {"Kik1": (["a0000001"], True), "Snr1": (["a0000002", "a0000003"], True), "Hat1": (["a0000004"], True),
          "Tom1": (["c0000005"], True), "Pitch1": (["c0000006"], False), "Perc1": (["e0000007"], True),
          "Bass1": (["e0000008"], False), "Spare1": (["e0000007"], True)}
KITS = {0x80034: [("KitA", ["Kik1", "Snr1", "Hat1"]), ("KitB", ["Tom1", "Perc1", "Pitch1", "Kik1"])],
        0x80014: [("BassA", ["Bass1"])], 0x80004: []}


def build_rom() -> bytes:
    img = bytearray(b"\xff" * ROM_END)

    def put(off, data):
        img[off:off + len(data)] = data

    def table(fld, base, entries):
        """entries [(name, data_at, length)]; each record's offset is relative to its own place in the table."""
        put(fld, struct.pack("<I", base - fld))
        put(base, struct.pack("<I", len(entries)))
        for i, (name, at, length) in enumerate(entries):
            put(base + 4 + 16 * i, struct.pack("<II", at - (base + 4) - 16 * i, length) + name.encode().ljust(8, b"\0"))

    table(SR.SAMPLES, 0x81000, [(sid, at, 12 + n) for sid, (at, n) in SAMPLES.items()])
    for sid, (at, n) in SAMPLES.items():
        put(at, struct.pack("<IHBBI", n // 2, 22050, 1, 2, 0xFFFFFFFF) + bytes((i * 3) & 0xFF for i in range(n)))
    km_at = {}
    for i, (name, (ids, fixed)) in enumerate(SOUNDS.items()):
        km_at[name] = 0x82400 + i * 0x130
        km = bytearray(W.DESC)
        for z, sid in enumerate(ids):
            km[18 * z:18 * z + 8] = sid.encode()
        km[K.FIXED_PITCH_BYTE] = 0 if fixed else 1
        put(km_at[name], bytes(km))
    table(SR.MULTISAMPLES, 0x82000, [(n, km_at[n], W.DESC) for n in SOUNDS])
    for fld, kits in KITS.items():
        base = {0x80034: 0x84000, 0x80014: 0x83400, 0x80004: 0x83300}[fld]
        entries = []
        for i, (name, sounds) in enumerate(kits):
            at = base + 0x100 + i * 0x200
            body = bytearray(0x1F8)
            body[21] = len(sounds)
            for k, s in enumerate(sounds):
                body[24 + 20 * k:32 + 20 * k] = s.encode().ljust(8, b"\0")
            put(at, bytes(body))
            entries.append((name, at, 0x1F8))
        table(fld, base, entries)
    table(SR.PATTERNS, 0x83000, [])
    table(SR.SONGS, 0x83200, [])
    return bytes(img)


@pytest.fixture
def dump(tmp_path):
    d = tmp_path / "dump"
    d.mkdir()
    (d / "bank_00.bin").write_bytes(build_rom())
    return d


def wav(path, frames, rate=22050, ch=1):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes((i * 7 + frames) & 0xFF for i in range(2 * ch * frames)))
    return path


@pytest.fixture
def wavs(tmp_path):
    d = tmp_path / "wavs"
    d.mkdir()
    wav(d / "a_clap.wav", 900)               # 1812 B -> the 2012 B slot (Snr1's first sample)
    wav(d / "b_hat.wav", 100)                # 212 B -> the 312 B slot (Hat1's)
    wav(d / "c_vox.wav", 4000, 44100)        # 8012 B, mono 44.1 kHz -> the 9012 B slot (Tom1's)
    return d


def test_plan_picks_slots_hosts_and_lists_the_changes(dump, wavs):
    plan = K.plan_bank(dump, K.pads_from_dir(wavs), kit=5, name="mykit")
    by = {p.pad: p for p in plan.pads}
    assert (by[1].slot, by[2].slot, by[3].slot) == ("a0000002", "a0000004", "c0000005")
    # hosts: the sound whose sample each pad overwrote, never a pitched one, the filler or the bass sound
    assert (by[1].host, by[2].host, by[3].host) == ("Snr1", "Hat1", "Tom1")
    assert plan.filler == "Kik1" and plan.bass == "Bass1" and plan.name == "MYKIT"
    assert plan.damaged == [] and plan.changed_sounds == ["Hat1", "Snr1", "Tom1"]
    assert plan.changed_kits == ["drum:KitA", "drum:KitB"]
    assert plan.empty_pads == list(range(4, 25))
    assert plan.sectors == [0xA0000, 0xC0000, W.TOC_SECTOR]           # the directory (keymaps) last
    d = plan.as_dict()
    assert d["sectors"] == ["0xa0000", "0xc0000", "0x80000"] and d["minutes"] == [6, 9]


def test_hosts_beyond_the_damaged_sounds_are_the_least_used(dump, tmp_path):
    d = tmp_path / "w"
    d.mkdir()
    for i in range(4):
        wav(d / f"{i}.wav", 50)                   # 112 B each: the four smallest free slots
    plan = K.plan_bank(dump, K.pads_from_dir(d), keep_sounds=["Snr1"])
    hosts = [p.host for p in sorted(plan.pads, key=lambda p: p.pad)]
    assert "Snr1" not in hosts and "Pitch1" not in hosts and "Kik1" not in hosts and "Bass1" not in hosts
    assert len(set(hosts)) == 4
    rest = [h for h in hosts if h not in {"Hat1", "Tom1", "Perc1", "Spare1"} or h in plan.damaged]
    assert not rest
    assert "Spare1" in hosts                       # on no factory kit: the cheapest untouched host


def test_override_and_refusals(dump, wavs, tmp_path):
    plan = K.plan_bank(dump, K.pads_from_dir(wavs), override={2: "e0000007"})
    assert {p.pad: p.slot for p in plan.pads}[2] == "e0000007"
    with pytest.raises(K.BankError, match="does not fit"):
        K.plan_bank(dump, K.pads_from_dir(wavs), override={3: "a0000004"})
    with pytest.raises(K.BankError, match="not a free"):
        K.plan_bank(dump, K.pads_from_dir(wavs), override={1: "a0000001"})          # the filler's sample
    big = tmp_path / "big"
    big.mkdir()
    wav(big / "huge.wav", 20000)
    with pytest.raises(K.BankError, match="no factory slot"):
        K.plan_bank(dump, K.pads_from_dir(big))
    with pytest.raises(K.BankError):
        K.plan_bank(dump, {25: wavs / "b_hat.wav"})


def test_written_files_are_what_install_and_restore_take(dump, wavs, tmp_path):
    out = tmp_path / "out"
    plan = K.build_bank(wavs, dump, out, kit=7, name="PUTJ")
    _, sectors, edits = W.plan_install(dump, out, out / "keymaps_nor.tsv")
    assert [s for s, _ in sectors] == plan.sectors
    assert sum(e[2].startswith("sample") for e in edits) == 3 and sum(e[2].startswith("keymap") for e in edits) == 3
    n, _ = W.restore_image((out / "restore.syx").read_bytes())
    files = f.capture_files((out / "restore.syx").read_bytes())
    assert set(files) == {(f.SETUP, 0), (f.KIT, 7), (f.BASS, 7), (f.PATTERN, 7), (f.SONG, 7)}
    kit = f.decode(f.KIT, files[(f.KIT, 7)])
    assert [p.name for p in kit.pads[:3]] == ["Snr1", "Hat1", "Tom1"] and kit.name == "PUTJ"
    assert all(p.name == "Kik1" and p.level == 0 for p in kit.pads[3:])
    assert f.decode(f.PATTERN, files[(f.PATTERN, 7)]).kit == 7
    assert "REPLACES every user pattern" in (out / "bank.txt").read_text()
    K.write_bank(K.plan_bank(dump, K.pads_from_dir(wavs), kit=7, pattern=False), tmp_path / "min")
    assert set(f.capture_files((tmp_path / "min" / "restore.syx").read_bytes())) == {(f.SETUP, 0), (f.KIT, 7),
                                                                                     (f.BASS, 7)}


def test_installed_and_restored_on_the_sim(dump, wavs, tmp_path, monkeypatch):
    out = tmp_path / "out"
    plan = K.build_bank(wavs, dump, out)
    rom = build_rom()
    sim = M.SimSR18(nor=rom)
    d = S.SR18(sim, reply_timeout=0.2)
    monkeypatch.setattr(W, "time", sim.clock)
    monkeypatch.setattr(W, "NOR_END", ROM_END)
    W.install(d, dump, out, out / "keymaps_nor.tsv", **QUIET, stub=W.V2)
    rom2 = SR.SoundRom(lambda o, n: bytes(sim.nor[o:o + n]))
    by_id = {s.id: s for s in rom2.samples()}
    for p in plan.pads:
        _, pcm = rom2.sample_pcm(by_id[p.slot])
        with wave.open(p.source, "rb") as w:
            assert pcm == w.readframes(w.getnframes())
    sounds = {s.name: s.sample_ids for s in rom2.sounds()}
    assert all(sounds[p.host] == [p.slot] for p in plan.pads)
    assert sounds["Kik1"] == ["a0000001"] and sounds["Bass1"] == ["e0000008"]        # untouched
    W.restore(d, (out / "restore.syx").read_bytes(), **QUIET)
    assert not sim.violations


def test_cli_bank_build(dump, wavs, tmp_path):
    said = []
    C.bank(None, ["build", str(wavs), "--dump", str(dump), "--out", str(tmp_path / "o"), "--kit", "3",
                  "--name", "ab", "--slot", "2=a0000003", "--keep", "Perc1"], said.append)
    assert said[0].startswith("user Drum Set 03 AB: 3 samples")
    assert "a0000003" in (tmp_path / "o" / "slots.tsv").read_text()
    with pytest.raises(SystemExit, match="usage"):
        C.bank(None, ["build", str(wavs)], said.append)
    with pytest.raises(SystemExit, match="not built"):
        C.bank(None, ["build", str(wavs), "--dump", str(dump), "--out", str(tmp_path / "p"), "--keep", "Nope"],
               said.append)


def test_a_stereo_wav_is_refused(dump, tmp_path):
    """The unit plays a sample's data as mono: a stereo file sounded at half pitch, channels mixed (24 Dec 2026)."""
    d = tmp_path / "st"
    d.mkdir()
    wav(d / "a_st.wav", 900, 22050, 2)
    with pytest.raises(K.BankError, match="has 2 channels"):
        K.plan_bank(dump, K.pads_from_dir(d))


def test_install_refuses_a_stereo_sample_in_an_older_build(dump, wavs, tmp_path):
    """A build made before stereo was refused at planning: install itself refuses its stereo sample too."""
    out = tmp_path / "out"
    K.write_bank(K.plan_bank(dump, K.pads_from_dir(wavs)), out)
    rows = (out / "slots.tsv").read_text().splitlines()
    f = rows[1].split("\t")[rows[0].split("\t").index("file")]
    wav(out / f, 450, 22050, 2)   # same bytes as the mono 900 frames: only the channel count differs
    with pytest.raises(W.WriteError, match="2 channels"):
        W.plan_install(dump, out, out / "keymaps_nor.tsv")
