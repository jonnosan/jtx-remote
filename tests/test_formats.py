"""E-mu bank / disk file formats (`jtxremote.formats`): self-contained round trips.

These build banks, disks and samples in memory, so they need no device and no copyrighted reference banks. (The
studio repo keeps extra tests that round-trip real E-mu banks through the same code.) The `e4b` sample tests need
numpy, the optional `samples` extra; `pytest`/`numpy` come in via the dev extra.
"""

import io
import struct
import wave

import numpy as np
import pytest

from jtxremote.formats import FormatError, banklib, e3bank, e4b, emu3


# --------------------------------------------------------------------------- the error hierarchy
def test_every_format_error_is_a_formaterror():
    for cls in (e4b.BankError, emu3.DiskError, e3bank.E3Error, banklib.LibraryError):
        assert issubclass(cls, FormatError) and issubclass(cls, ValueError)


def test_e4b_sample_without_numpy_gives_a_clear_error(monkeypatch):
    """The optional extra: if numpy isn't installed, the E4B sample path says so, naming `jtx-remote[samples]`."""
    import builtins

    real = builtins.__import__

    def fake(name, *a, **k):
        if name == "numpy":
            raise ModuleNotFoundError("No module named 'numpy'")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    with pytest.raises(FormatError, match=r"jtx-remote\[samples\]"):
        e4b._numpy()


# --------------------------------------------------------------------------- e4b (.E4B banks)
def test_sample_round_trip_mono_and_stereo():
    rng = np.random.default_rng(0)
    mono = e4b.Sample("Kick", (rng.normal(0, 3000, 1000)).astype(np.int16))
    st = e4b.Sample("Pad loop", (rng.normal(0, 3000, (500, 2))).astype(np.int16), rate=48000, loop=(100, 400))
    for s in (mono, st):
        b = s.pack()
        assert len(b) == 0x5C + s.data.size * 2
        back = e4b.Sample.unpack(b)
        assert back.name == s.name and back.rate == s.rate and back.loop == s.loop
        assert np.array_equal(back.data, s.data)
    flags = st.pack()[0x3A]
    assert flags & 0x60 == 0x60 and flags & 0x01
    assert struct.unpack("<h", st.pack()[0x38:0x3A])[0] == 94          # 48 kHz: +94/64 semitone pitch offset
    assert mono.pack()[0x3A] == 0x20


def test_bank_layout_and_round_trip():
    kick = e4b.Sample("Kick", np.full(100, 1000, np.int16))
    bass = e4b.Sample("Bass C1", np.full(200, -1000, np.int16))
    kit = e4b.Preset("Kit", [e4b.Voice([e4b.Zone(1, 36, 36, 36, volume=-3)], submix=e4b.SUBMIX["sub1"], pan=-64),
                            e4b.Voice([e4b.Zone(1, 42, 46, 42)], assign="Mono A")])
    bp = e4b.Preset("Bass", [e4b.Voice([e4b.Zone(2, 0, 30, 24), e4b.Zone(2, 31, 127, 36)])])
    smf = b"MThd\0\0\0\x06\0\x01\0\x01\x01\xe0MTrk\0\0\0\x04\0\xff\x2f\0"
    bank = e4b.Bank({0: kit, 1: bp}, {1: kick, 2: bass}, {10: e4b.Channel(0), 4: e4b.Channel(1, pan=-64)},
                    {0: ("Song", smf)})
    data = bank.pack()
    assert struct.unpack(">I", data[4:8])[0] == len(data) - 12
    chunks, _ = e4b.read_chunks(data)
    assert [(c.tag, c.index) for c in chunks] == [(b"E4Ma", 0), (b"E4P1", 0), (b"E4P1", 1), (b"E3S1", 1),
                                                   (b"E3S1", 2), (b"E4s1", 0)]   # sequences last, as EOS
    back = e4b.Bank.unpack(data)
    assert back.sequences[0] == ("Song", smf)
    assert (back.channels[10].preset, back.channels[4].pan, back.channels[1].preset) == (0, -64, -1)
    info = e4b.preset_info(back.presets[0])
    assert [v["zones"][0]["keys"] for v in info["voices"]] == [(36, 36), (42, 46)]
    v0 = back.presets[0][0x52:]
    assert (v0[e4b.V_SUBMIX], v0[e4b.V_PAN]) == (1, 0xC0)
    v1 = back.presets[0][0x52 + 0x132:]
    assert v1[e4b.V_ASSIGN] == e4b.ASSIGN_GROUPS.index("Mono A") == 15
    assert [z["root"] for z in e4b.preset_info(back.presets[1])["voices"][0]["zones"]] == [24, 36]


def test_bank_checks():
    with pytest.raises(e4b.BankError):
        e4b.Bank({0: e4b.Preset("P", [e4b.Voice([e4b.Zone(5)])])}).pack()       # zone uses a missing sample
    with pytest.raises(e4b.BankError):
        e4b.Bank({0: e4b.Preset("P")}, sequences={50: ("x", b"MThd")}).pack()


def _big_bank(frames: int) -> bytes:
    rng = np.random.default_rng(1)
    st = e4b.Sample("Pad", rng.integers(-30000, 30000, (frames, 2)).astype(np.int16))
    mono = e4b.Sample("Kick", np.array([0x1234, -2, 0x0102, 0, 0, 0, 0, 0], np.int16))
    pr = e4b.Preset("P", [e4b.Voice([e4b.Zone(1)]), e4b.Voice([e4b.Zone(2)])])
    return e4b.Bank({0: pr}, {1: mono, 2: st}).pack()


def _sample_offsets(bank: bytes) -> list:
    return [first for first, _ in e4b._sample_runs(bank)]


def test_floppy_images_span_disks():
    bank = _big_bank(1_000_000)                        # about 4 MB: three disks
    imgs = e4b.floppy_images(bank, "My Song")
    assert len(imgs) == 3 and all(len(i) == 1_474_560 for i in imgs)
    h = imgs[1][:0x4C]
    assert h[:16] == b"Emulator 4 Fdisk" and h[16:32] == b"My Song         "
    blocks = (len(bank) + 511) // 512
    assert struct.unpack(">IIIII", h[0x24:0x38]) == (1, 2, 3, len(bank), 0x45344230)
    assert struct.unpack(">I", h[0x3C:0x40])[0] == struct.unpack(">I", h[0x48:0x4C])[0] == blocks
    assert imgs[0][512:524] == bank[:12]                 # FORM header as on disk
    assert e4b.read_floppies(list(reversed(imgs))) == ("My Song", bank)


def test_floppy_disk_count():
    small = _big_bank(8)
    assert len(e4b.floppy_images(small, "one")) == 1
    room = e4b.FLOPPY_DATA - len(small)                  # stereo frames are 4 bytes: fill disk 1 as far as fits...
    assert len(e4b.floppy_images(_big_bank(8 + room // 4), "x")) == 1
    assert len(e4b.floppy_images(_big_bank(9 + room // 4), "x")) == 2    # ...then one frame more


def test_floppy_samples_are_big_endian():
    """EOS floppies hold sample PCM big-endian (verified on the E6400); read_floppies gives the bank back in disk
    order (little-endian), byte for byte."""
    bank = _big_bank(10)
    img = e4b.floppy_images(bank, "x")[0][512:512 + len(bank)]
    assert img == e4b.swap_sample_data(bank) and img != bank
    assert struct.pack(">h", 0x1234) + struct.pack(">h", -2) in img     # the mono sample, big-endian
    assert img[:12] == bank[:12]                                        # headers untouched
    assert e4b.read_floppies(e4b.floppy_images(bank, "x")) == ("x", bank)


def test_bank_puts_sequences_after_samples_so_sample_data_is_even():
    """An odd-length E4s1 before the samples put every sample's data at an odd offset, which EOS's floppy load
    shifts by a byte; Bank.pack writes sequences last, as EOS does."""
    smf = b"MThd" + struct.pack(">IHHH", 6, 0, 1, 96) + b"MTrk" + struct.pack(">I", 7) + b"\x00\xff\x01\x03abc"
    assert len(e4b.sequence_body("s", smf)) % 2 == 1
    pr = e4b.Preset("P", [e4b.Voice([e4b.Zone(1)]), e4b.Voice([e4b.Zone(2)])])
    smp = {1: e4b.Sample("A", np.arange(9, dtype=np.int16)), 2: e4b.Sample("B", np.arange(11, dtype=np.int16))}
    bank = e4b.Bank({0: pr}, smp, sequences={0: ("s", smf)}).pack()
    tags = [c.tag for c in e4b.read_chunks(bank)[0]]
    assert tags == [b"E4Ma", b"E4P1", b"E3S1", b"E3S1", b"E4s1"]
    assert all(o % 2 == 0 for o in _sample_offsets(bank))
    assert len(e4b.floppy_images(bank, "x")) == 1


def test_floppy_refuses_sample_data_at_an_odd_offset():
    smf = b"MThd" + struct.pack(">IHHH", 6, 0, 1, 96) + b"MTrk" + struct.pack(">I", 7) + b"\x00\xff\x01\x03abc"
    pr = e4b.Preset("P", [e4b.Voice([e4b.Zone(1)])])
    chunks = [e4b.Chunk(b"E4Ma", 0, e4b.pack_map({})), e4b.Chunk(b"E4P1", 0, pr.pack()),
              e4b.Chunk(b"E4s1", 0, e4b.sequence_body("s", smf)),
              e4b.Chunk(b"E3S1", 1, e4b.Sample("A", np.arange(8, dtype=np.int16)).pack())]
    bank = e4b.write_chunks(chunks)                                     # the old order: the song first
    assert _sample_offsets(bank)[0] % 2 == 1
    with pytest.raises(e4b.BankError, match="odd file offsets"):
        e4b.floppy_images(bank, "x")


def test_swap_sample_data_converts_dos_floppy_order():
    """swap_sample_data converts between disk order (LE) and floppy order (BE): its own inverse, touching only
    E3S1 sample bodies, not headers or other chunks."""
    bank = _big_bank(10)
    swapped = e4b.swap_sample_data(bank)
    assert swapped != bank and e4b.swap_sample_data(swapped) == bank
    assert struct.pack("<h", 0x1234) + struct.pack("<h", -2) in bank
    assert struct.pack(">h", 0x1234) + struct.pack(">h", -2) in swapped
    diff = [i for i in range(len(bank)) if bank[i] != swapped[i]]
    chunks, _ = e4b.read_chunks(bank)
    i, data_ranges = 12, []
    for c in chunks:
        n = 10 + len(c.body)
        if c.tag == b"E3S1":
            data_ranges.append(range(i + 10 + e4b.SAMPLE_HDR, i + n))
        i += n
    assert diff and all(any(d in r for r in data_ranges) for d in diff)
    with pytest.raises(e4b.BankError):
        e4b.swap_sample_data(b"x" * 100)


# --------------------------------------------------------------------------- emu3 (disk images)
def _small_bank(tag: bytes, size: int) -> bytes:
    body = (tag * (size // len(tag) + 1))[:size - 12]
    return b"FORM" + struct.pack(">I", len(body)) + b"E4B0" + body


@pytest.mark.parametrize("gb,cse", [(1, 5), (2, 6), (4, 7)])
def test_geometry_matches_eos_formatted_disks(gb, cse):
    """4.62's format arithmetic gives mpc2emu's EOS-formatted references (1/2/4 GB): a fixed directory, the
    cluster size scaling."""
    g = emu3.geometry(gb * 2 ** 30 // 512)
    assert (g.last_block, g.fat, g.fat_blocks, g.root, g.root_blocks, g.dircon, g.dircon_blocks, g.data,
            g.clusters, g.cse) == (gb * 2 ** 21 - 1, 2, 4, 6, 7, 13, 169, 182, 1023, cse)


def test_format_add_list_read(tmp_path):
    img = tmp_path / "HD1_512.hda"
    g = emu3.format_image(img, 64 << 20)
    assert img.stat().st_size == 64 << 20
    raw = img.read_bytes()[:512]
    assert raw[:4] == b"EMU3" and raw[0x2D] == 8 and raw[0x32:0x34] == b"\x01\x0d"
    with emu3.Disk(img) as d:
        (default,) = d.folders()
        assert default.name == "Default Folder" and default.blocks == []
        free0 = d.free_bytes()
        a = _small_bank(b"A", 3 * d.g.cluster_bytes // 2)            # 1.5 clusters
        b = _small_bank(b"B", 512 * 7)                                # exact block multiple: brem must be 512
        d.add_bank(default, 0, "SONG A", a)
        d.add_bank(default, 7, "SONG B", b)
        (f,) = d.folders()
        assert f.blocks == [g.dircon]
        banks = d.banks(f)
        assert [(e.number, e.name, e.clusters, e.size) for e in banks] == [(0, "SONG A", 2, len(a)),
                                                                            (7, "SONG B", 1, len(b))]
        assert d.read_bank(banks[0]) == a and d.read_bank(banks[1]) == b
        assert d.free_bytes() == free0 - 3 * d.g.cluster_bytes
        ent = d.read(f.blocks[0])[32:64]
        assert ent[0x1A:0x20] == b"\x81\x00E4B0" and struct.unpack("<HH", ent[0x16:0x1A]) == (7, 512)
        d.add_bank(f, 0, "SONG A2", _small_bank(b"C", 1000))          # replace bank 0: free old clusters, keep slot
        assert [e.name for e in d.banks(f)] == ["SONG A2", "SONG B"]
        assert d.free_bytes() == free0 - 2 * d.g.cluster_bytes


def test_many_banks_take_a_second_directory_block(tmp_path):
    img = tmp_path / "x.hda"
    g = emu3.format_image(img, 32 << 20)
    with emu3.Disk(img) as d:
        f = d.folders()[0]
        for n in range(20):
            d.add_bank(f, n, f"B{n}", _small_bank(bytes([65 + n]), 600))
        f = d.folders()[0]
        assert f.blocks == [g.dircon, g.dircon + 1]
        assert struct.unpack("<I", d.read(1)[:4])[0] == g.dircon + 2
        assert [e.number for e in d.banks(f)] == list(range(20))
        new = d.add_folder("BUZZ_BEAT")
        d.add_bank(new, 3, "v1", _small_bank(b"Z", 900))
        assert [(x.name, len(x.blocks)) for x in d.folders()] == [("Default Folder", 2), ("BUZZ_BEAT", 1)]


def test_bank_from_e4b_round_trips_through_an_image(tmp_path):
    bank = e4b.Bank({0: e4b.Preset("P", [e4b.Voice([e4b.Zone(1)])])},
                    {1: e4b.Sample("S", np.zeros(100, "int16"))}).pack()
    img = tmp_path / "x.hda"
    emu3.format_image(img, 16 << 20)
    with emu3.Disk(img) as d:
        d.add_bank(d.folders()[0], 5, "TEST", bank)
        assert e4b.read_chunks(d.read_bank(d.banks(d.folders()[0])[0]))[0][0].tag == b"E4Ma"


def test_rejects_non_banks_and_bad_images(tmp_path):
    img = tmp_path / "x.hda"
    emu3.format_image(img, 16 << 20)
    with emu3.Disk(img) as d, pytest.raises(emu3.DiskError):
        d.add_bank(d.folders()[0], 0, "x", b"RIFF....WAVE")
    bad = tmp_path / "bad.hda"
    bad.write_bytes(b"\0" * 4096)
    with pytest.raises(emu3.DiskError):
        emu3.Disk(bad)


# --------------------------------------------------------------------------- e3bank (Emulator III CD banks)
def _make_e3_bank(kind: str, frames=(100, -100, 200, -200, 300, -300), stereo=False, right_first=False) -> bytes:
    ptab, npre, pbase, stab, nsamp = e3bank.LAYOUT[kind]
    tag = b"EMULATOR THREE " if kind == "three" else b"EMULATOR 3X    "
    data = bytearray(0x3000 if kind == "3x" else 0x1000)
    data[0:16] = tag + b"\0"
    data[16:32] = b"Test Bank       "
    preset = bytearray(e3bank.PRESET_HEADER)
    preset[0:16] = b"Test Preset     "
    preset[16 + 37] = 1                     # one note zone
    for k in range(88):
        preset[16 + 38 + k] = 0 if 36 <= k + 21 <= 48 else 0xFF
    note_zone = bytes([0, 0, 0, 0xFF])      # primary zone 0, no secondary
    zone = bytearray(e3bank.ZONE_SIZE)
    zone[0], zone[1], zone[2] = 48 - 21, 1, 0
    zone[41] = (-10) & 0xFF
    pdata = bytes(preset) + note_zone + bytes(zone)
    first = 0x1A6FE if kind == "three" else 0  # offsets as the bank stores them
    offs = [first] + [first + len(pdata)] * npre
    struct.pack_into(f"<{npre + 1}I", data, ptab, *offs)
    paddr = pbase + first
    data[paddr:paddr + len(pdata)] = pdata
    sample_area = pbase + offs[npre] + 1
    n = len(frames)
    hdr = bytearray(92)
    hdr[0:16] = b"Test Sample C3  "
    end = 92 + 2 * (n - 1)
    opts = 0x01 | (0x60 if stereo else 0x20)
    first, second = 0, (2 * n if stereo else 0)
    lo, ro = (second, first) if right_first else (first, second)
    struct.pack_into("<9I I H H 2I", hdr, 16, 0, 92 + lo, 92 + ro, end + lo, end + ro, 92 + 2 + lo, 92 + 2 + ro,
                     92 + 8 + lo, 92 + 8 + ro, 22050, 0, opts, 0, 0)
    left, right = struct.pack(f"<{n}h", *frames), struct.pack(f"<{n}h", *[-f for f in frames])
    body = left if not stereo else (right + left if right_first else left + right)
    soffs = [0] * (nsamp + 1)
    soffs[0] = e3bank.SAMPLE_OFFSET
    soffs[nsamp] = e3bank.SAMPLE_OFFSET + len(hdr) + len(body)
    struct.pack_into(f"<{nsamp + 1}I", data, stab, *soffs)
    need = sample_area + len(hdr) + len(body)
    if len(data) < need:
        data.extend(bytes(need - len(data)))
    data[sample_area:sample_area + 92] = hdr
    data[sample_area + 92:need] = body
    return bytes(data[:need])


@pytest.mark.parametrize("kind", ["three", "3x"])
def test_reads_bank(kind):
    b = e3bank.read(_make_e3_bank(kind))
    assert (b.name, b.format) == ("Test Bank", kind)
    [p] = b.presets
    assert p.name == "Test Preset"
    [z] = p.zones
    assert (z.low, z.high, z.root, z.sample, z.tuning, z.layer) == (36, 48, 48, 1, -10, "pri")
    s = b.samples[1]
    assert (s.name, s.rate, s.channels, s.loop, s.loop_start, s.loop_end) == ("Test Sample C3", 22050, 1, True, 1, 4)
    assert struct.unpack("<6h", s.frames) == (100, -100, 200, -200, 300, -300)


@pytest.mark.parametrize("right_first", [False, True])
def test_stereo_interleaves_and_wav(right_first):
    """Left first, or right first (as some Vol. 1 stereo banks store it): each channel read from its own start."""
    b = e3bank.read(_make_e3_bank("3x", frames=(1, 2, 3), stereo=True, right_first=right_first))
    s = b.samples[1]
    assert s.channels == 2 and struct.unpack("<6h", s.frames) == (1, -1, 2, -2, 3, -3)
    with wave.open(io.BytesIO(e3bank.wav_bytes(s, 48))) as w:
        assert (w.getnchannels(), w.getframerate(), w.getnframes()) == (2, 22050, 3)
    data = e3bank.wav_bytes(s, 48)
    i = data.index(b"smpl")
    assert struct.unpack_from("<I", data, i + 8 + 12)[0] == 48        # root key
    assert struct.unpack_from("<I", data, i + 8 + 28)[0] == 1         # one loop
    assert e3bank.roots(b) == {1: 48}


def test_rejects_other_data():
    assert not e3bank.is_e3(b"FORM....")
    with pytest.raises(e3bank.E3Error):
        e3bank.read(b"\0" * 64)


def _wav_root(data: bytes):
    """The root key a WAV's smpl chunk carries, or None if it has no smpl chunk (parsed here so the test needs no
    jtx helper)."""
    i = data.find(b"smpl")
    return struct.unpack_from("<I", data, i + 8 + 12)[0] if i >= 0 else None


def test_a_sample_no_preset_plays_takes_the_key_its_name_gives():
    """E-mu names middle C C3; no note and no loop: no smpl chunk, not a made-up 60."""
    assert [e3bank.name_root(n) for n in ("Trumpet F#4", "Mini Lead D3", "Bb ff Clar D1", "Rasp 1b", "puls96f0",
                                          "Scratch 1")] == [78, 62, 38, None, None, None]
    s = e3bank.Sample(1, "Trumpet F#4", 44100, 1, False, 0, 0, b"\0\0" * 100)
    assert _wav_root(e3bank.wav_bytes(s)) == 78
    s.name = "Scratch 1"
    assert _wav_root(e3bank.wav_bytes(s)) is None
    s.loop, s.loop_end = True, 50
    assert _wav_root(e3bank.wav_bytes(s)) == 60                      # a loop needs the chunk
    assert _wav_root(e3bank.wav_bytes(s, 48)) == 48


# --------------------------------------------------------------------------- banklib (SOURCE#PRESET)
def test_banklib_lists_and_resolves_a_bank_file(tmp_path):
    bank = e4b.Bank({3: e4b.Preset("Lead", [e4b.Voice([e4b.Zone(1)])])},
                    {1: e4b.Sample("S", np.zeros(64, "int16"))}).pack()
    p = tmp_path / "MyBank.E4B"
    p.write_bytes(bank)
    (ref,) = banklib.banks(p)
    assert ref.folder is None and ref.name == "MyBank.E4B"
    assert [(n, name) for n, name, *_ in banklib.presets(ref)] == [(3, "Lead")]
    data, number, desc = banklib.resolve(f"{p}#3")
    assert data == bank and number == 3 and "preset 3" in desc
    with pytest.raises(banklib.LibraryError):
        banklib.resolve(f"{tmp_path / 'nope.E4B'}#0")
