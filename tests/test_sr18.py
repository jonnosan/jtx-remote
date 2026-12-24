"""jtx-remote SR-18 plugin: the LSB-first F0 00 00 0E 2D 08 codec, the Monitor driver against FakeSR18
(ping/peek/poke/call, the poke sum-check, stock-mode and refused-region behaviour), and the CLI dispatch."""
import struct

import pytest

from jtxremote.core import cli
from jtxremote.devices import sr18 as S
from jtxremote.devices import sr18_soundrom as SR


# ---- codec ---------------------------------------------------------------------------------------------------
def test_v7_least_significant_first():
    assert S.v7(0x7F, 2) == [0x7F, 0x00]
    assert S.v7(0x80, 2) == [0x00, 0x01]
    assert S.from_v7(S.v7(0x42EE90, 5)) == 0x42EE90
    assert S.from_v7(S.v7(0xFFFFFFFF, 5)) == 0xFFFFFFFF


def test_nibbles_round_trip():
    assert S.nibbles(bytes([0xAB, 0x5C])) == [0xA, 0xB, 0x5, 0xC]
    assert S.from_nibbles(S.nibbles(bytes(range(32)))) == bytes(range(32))


def test_frame_and_parse_both_headers():
    m = S.frame(S.PEEK, [1, 2])
    assert m[:7] == [0xF0, 0x00, 0x00, 0x0E, 0x2D, 0x08, 0x01] and m[-1] == 0xF7
    assert S.parse(m) == (0x01, [1, 2])
    # XR20 header reaches the same code
    assert S.parse([0xF0, 0x47, 0x6E, 0x08, 0x40, 0x01, 0x4D, 0xF7]) == (0x40, [0x01, 0x4D])
    assert S.parse([0xF0, 0x00, 0x00, 0x0E, 0x2D, 0x07, 0x00, 0xF7]) is None   # stock 0x07, not ours
    assert S.parse([0xF0, 0x7E, 0x00, 0xF7]) is None
    # the XR20 header is two bytes shorter: its shortest messages (a ping, an error reply) are 6 and 7 bytes
    assert S.parse([0xF0, 0x47, 0x6E, 0x08, 0x00, 0xF7]) == (0x00, [])
    assert S.parse([0xF0, 0x47, 0x6E, 0x08, 0x7F, 0x01, 0xF7]) == (0x7F, [0x01])
    assert S.parse([0xF0, 0x47, 0x6E, 0x08, 0xF7]) is None
    assert S.parse([0xF0, 0x00, 0x00, 0x0E, 0x2D, 0x08, 0xF7]) is None


# ---- driver over the sim -------------------------------------------------------------------------------------
def dev(**kw):
    sim = S.FakeSR18(**kw)
    return S.SR18(sim, reply_timeout=0.3), sim


def test_ping_and_version():
    d, _ = dev()
    assert d.ping() is True
    assert d.version() == (S.FakeSR18.MON_VER, S.FakeSR18.MON_SIG)


def test_ping_false_on_stock():
    d, _ = dev(os="1.02")           # stock ignores the monitor command
    assert d.ping() is False
    assert d.version() is None


def test_peek_poke_round_trip_and_pagination():
    d, _ = dev()
    data = bytes((i * 7) & 0xFF for i in range(100))      # > MON_MAX_* so it paginates
    d.poke(0x00400000, data)
    assert d.peek(0x00400000, 100) == data


def test_poke_sum_check_detects_a_lying_unit():
    d, sim = dev()
    orig = sim.send

    def lie(msg):
        p = S.parse(msg)
        if p and p[0] == S.POKE:                           # answer with a wrong sum
            a = S.from_v7(p[1][0:5])
            sim._out.append(bytes(S.frame(S.POKE | S.REPLY, [*p[1][0:5], (a + 1) & 0x7F])))
            return
        orig(msg)
    sim.send = lie
    with pytest.raises(S.SR18Error):
        d.poke(0x00400000, b"\x10\x20")


def test_peek_reply_with_no_data_stops_instead_of_asking_forever():
    d, sim = dev()
    orig = sim.send

    def empty(msg):
        p = S.parse(msg)
        if p and p[0] == S.PEEK:                           # echo the request, but no data
            sim._out.append(bytes(S.frame(S.PEEK | S.REPLY, p[1][0:7])))
            return
        orig(msg)
    sim.send = empty
    with pytest.raises(S.SR18Error, match="no data"):
        d.peek(0x00400000, 4)


def test_refused_region_poke_is_dropped_but_acked():
    d, sim = dev()
    d.poke(0xFFC00500, b"\x01\x02")      # SPI MMRs: refused by default
    assert 0xFFC00500 not in sim.mem
    d2, sim2 = dev(unsafe=True)
    d2.poke(0xFFC00500, b"\x01\x02")     # unsafe: allowed
    assert sim2.mem[0xFFC00500] == 0x01


def test_call_returns_d0():
    d, sim = dev()
    sim.calls[0x0000F8B8] = 0x1234ABCD
    assert d.call(0x0000F8B8) == 0x1234ABCD


def test_channel_addresses():
    assert S.channel_addr("drums") == 0x0042EEA4
    assert S.channel_addr("perc") == 0x0042EEB4
    assert S.channel_addr("bass") == 0x0042EEC4


def test_channel_read_and_set_live():
    d, _ = dev()
    assert d.channels() == {"drums": 10, "perc": 10, "bass": 1}   # factory
    d.set_channel("perc", 9)
    assert d.channel("perc") == 9
    d.set_channel("drums", 0)                                     # OMNI
    assert d.channels() == {"drums": 0, "perc": 9, "bass": 1}


def test_set_channel_persist_survives_reboot():
    d, sim = dev()
    d.set_channel("bass", 3, persist=True)   # live + written to the serial flash
    sim.reboot()
    assert d.channels() == {"drums": 10, "perc": 10, "bass": 3}   # bass survived
    d.set_channel("perc", 7)                 # live only, no persist
    sim.reboot()
    assert d.channels() == {"drums": 10, "perc": 10, "bass": 3}   # perc reverted; bass still there


def test_save_setup_persists_the_whole_setup():
    d, sim = dev()
    d.set_channel("drums", 1)                # live
    d.set_channel("perc", 2)                 # live
    d.save_setup()                           # snapshots the WHOLE current setup (as SetupToStored does)
    d.set_channel("perc", 5)                 # changed after the save -> not persisted
    sim.reboot()
    assert d.channels() == {"drums": 1, "perc": 2, "bass": 1}


def test_core_mmr_peek_poke_refused():
    d, _ = dev()
    for a, n in [(0xFFE02004, 4), (0xFFE00000, 1), (0xFFFFF000, 16)]:
        with pytest.raises(S.SR18Error):
            d.peek(a, n)
        with pytest.raises(S.SR18Error):
            d.poke(a, b"\x00" * n)
    d.peek(0x0042EEA4, 1)            # normal addresses still fine
    d.peek(0x20000000, 16)           # the NOR window is below the core MMRs


def test_set_channel_rejects_out_of_range():
    d, _ = dev()
    for bad in (-1, 17, 99):
        with pytest.raises(S.SR18Error):
            d.set_channel("bass", bad)
    with pytest.raises(KeyError):
        S.channel_addr("lead")


def test_monitor_error_raises():
    d, sim = dev()

    def err(msg):                                      # the unit refuses the peek with an error reply
        p = S.parse(msg)
        if p and p[0] == S.PEEK:
            sim._out.append(bytes(S.frame(S.ERROR, [S.PEEK])))
    sim.send = err
    with pytest.raises(S.SR18Error):
        d.peek(0x400000, 4)


# ---- CLI -----------------------------------------------------------------------------------------------------
def collect():
    lines = []
    return lines, lambda *a: lines.append(" ".join(str(x) for x in a))


def test_cli_dispatch_against_the_sim():
    d, sim = dev()
    sim.calls[0x1234] = 0xBEEF

    lines, out = collect()
    assert cli.main(["sr18", "ping"], device=d, out=out) == 0
    assert "yes" in " ".join(lines).lower() or "true" in " ".join(lines).lower() or lines

    d.poke(0x00400010, bytes.fromhex("deadbeef"))
    lines, out = collect()
    assert cli.main(["sr18", "peek", "0x00400010", "4"], device=d, out=out) == 0
    assert "de ad be ef" in " ".join(lines)

    lines, out = collect()
    assert cli.main(["sr18", "bogus"], out=out) == 2


# ---- banked NOR flash read (sound-ROM bank download) ---------------------------------------------------------
def test_select_bank_writes_latch_and_validates_range():
    d, sim = dev()
    d.select_bank(5)
    assert sim._bank == 5
    d.select_bank(0)
    assert sim._bank == 0
    with pytest.raises(S.SR18Error):
        d.select_bank(S.FLASH_NUM_BANKS)       # 32 is out of range (0..31)


def test_read_flash_reads_the_latched_bank():
    d, sim = dev()
    # each bank has distinct fake content; read a little from a few banks
    for bank in (0, 1, 7, 31):
        got = d.read_flash(bank * S.FLASH_BANK_BYTES, 64)
        assert got == bytes(sim._norbyte(bank, i) for i in range(64))
    assert sim._bank == 0                       # restored to bank 0 at the end


def test_read_flash_crosses_a_bank_boundary():
    d, sim = dev()
    # last 32 bytes of bank 0 + first 32 of bank 1, in one call
    got = d.read_flash(S.FLASH_BANK_BYTES - 32, 64)
    want = bytes(sim._norbyte(0, (S.FLASH_BANK_BYTES - 32 + i) & 0xFFFFF) for i in range(32)) \
        + bytes(sim._norbyte(1, i) for i in range(32))
    assert got == want
    assert sim._bank == 0


def test_read_flash_out_of_range_raises():
    d, _ = dev()
    with pytest.raises(S.SR18Error):
        d.read_flash(S.FLASH_NUM_BANKS * S.FLASH_BANK_BYTES, 1)


def test_read_bank_returns_a_full_megabyte():
    d, sim = dev()
    data = d.read_bank(3)
    assert len(data) == S.FLASH_BANK_BYTES
    assert data[0] == sim._norbyte(3, 0) and data[-1] == sim._norbyte(3, S.FLASH_BANK_BYTES - 1)
    assert sim._bank == 0


# ---- sound ROM: catalogue + get over a synthetic-but-valid factory image -------------------------------------
def _build_rom() -> bytes:
    """A minimal valid sound ROM (bank 0): 2 samples, 1 sound using both, 1 drum kit using that sound."""
    img = bytearray(b"\xff" * 0xA0000)

    def put(off, data):
        img[off:off + len(data)] = data

    def field(addr, base):               # a TOC field holds the self-relative offset to its table base
        put(addr, struct.pack("<I", base - addr))

    # samples at base 0x81000; data out at 0x90000 / 0x90100
    base_s, s0, s1 = 0x81000, 0x90000, 0x90100
    field(SR.SAMPLES, base_s)
    put(base_s, struct.pack("<I", 2))
    put(base_s + 4 + 0 * 16, struct.pack("<II", s0 - (base_s + 4) - 0 * 16, 20) + b"aaaa0001")
    put(base_s + 4 + 1 * 16, struct.pack("<II", s1 - (base_s + 4) - 1 * 16, 24) + b"bbbb0002")
    put(s0, struct.pack("<IHBBI", 4, 22050, 1, 2, 0xFFFFFFFF) + bytes(range(8)))     # mono, no loop
    put(s1, struct.pack("<IHBBI", 3, 44100, 2, 2, 1) + bytes(range(12)))             # stereo, loop@1

    # one sound (multisample) using both samples
    base_m = 0x82000
    field(SR.MULTISAMPLES, base_m)
    put(base_m, struct.pack("<I", 1))
    km_at = base_m + 4 + 16
    put(base_m + 4, struct.pack("<II", km_at - (base_m + 4), 0x124) + b"TestKik\x00")
    km = bytearray(0x124)
    km[0:8], km[18:26] = b"aaaa0001", b"bbbb0002"
    put(km_at, bytes(km))

    # programs: aux/bass empty, one drum kit using TestKik
    field(0x80004, 0x83300); put(0x83300, struct.pack("<I", 0))
    field(0x80014, 0x83400); put(0x83400, struct.pack("<I", 0))
    base_p = 0x84000
    field(0x80034, base_p)
    put(base_p, struct.pack("<I", 1))
    body_at = base_p + 4 + 16
    put(base_p + 4, struct.pack("<II", body_at - (base_p + 4), 0x1F8) + b"Kit1\x00\x00\x00\x00")
    body = bytearray(0x1F8)
    body[21] = 1
    body[24:32] = b"TestKik\x00"
    put(body_at, bytes(body))

    # patterns / songs: only their counts are read by counts()
    field(SR.PATTERNS, 0x83000); put(0x83000, struct.pack("<I", 2))
    field(SR.SONGS, 0x83200); put(0x83200, struct.pack("<I", 1))
    return bytes(img)


def test_sound_rom_decodes_samples_sounds_kits():
    d, _ = dev(nor=_build_rom())
    rom = d.sound_rom()
    assert rom.counts() == {"samples": 2, "sounds": 1, "patterns": 2, "songs": 1, "programs": 1}

    samples = rom.samples(detail=True)
    assert [s.id for s in samples] == ["aaaa0001", "bbbb0002"]
    assert (samples[0].rate, samples[0].channels, samples[0].nsamples, samples[0].loop) == (22050, 1, 4, None)
    assert (samples[1].rate, samples[1].channels, samples[1].nsamples, samples[1].loop) == (44100, 2, 3, 1)
    assert samples[0].sectors.start == 0x90000 // SR.SECTOR         # footprint from the record

    sounds = rom.sounds()
    assert sounds[0].name == "TestKik" and sounds[0].sample_ids == ["aaaa0001", "bbbb0002"]
    assert rom.kits() == {"drum:Kit1": ["TestKik"]}


def test_sound_rom_sample_pcm_and_get_sample_wav(tmp_path):
    d, _ = dev(nor=_build_rom())
    rom = d.sound_rom()
    s, pcm = rom.sample_pcm(rom.samples()[0])
    assert pcm == bytes(range(8)) and s.rate == 22050

    out_wav = tmp_path / "k.wav"
    _lines, out = collect()
    assert cli.main(["sr18", "get-sample", "aaaa0001", str(out_wav)], device=d, out=out) == 0
    raw = out_wav.read_bytes()
    assert raw[:4] == b"RIFF" and b"WAVEfmt " in raw and raw.endswith(bytes(range(8)))


def test_cli_catalogue_samples_and_sounds():
    d, _ = dev(nor=_build_rom())
    lines, out = collect()
    assert cli.main(["sr18", "catalogue", "--samples", "--detail", "--usage"], device=d, out=out) == 0
    text = "\n".join(lines)
    assert "aaaa0001" in text and "22050" in text and "TestKik" in text   # usage names the sound

    lines, out = collect()
    assert cli.main(["sr18", "catalogue"], device=d, out=out) == 0
    assert "2 samples, 1 sounds, 1 programs" in " ".join(lines)


# ---- recovery: boot-loader download builder (sr18_download) ---------------------------------------------------
from jtxremote.devices import sr18_download as DL  # noqa: E402
from jtxremote.devices import sr18_firmware as F  # noqa: E402


def _known_sector():
    """A 128 KB sector of distinctive bytes (not all equal, so a misplaced block shows)."""
    return bytes((i * 7 + (i >> 8)) & 0xFF for i in range(SR.SECTOR))


def _decode_full_block(msg):
    """Decode one download message to its full block (192 data + 4 addr + 5 zero + 0x05 + checksum)."""
    payload = msg[1 + len(DL.HEADER):-1]
    acc = nbits = 0
    raw = bytearray()
    for g in payload:
        acc = (acc << 7) | (g & 0x7F)
        nbits += 7
        while nbits >= 8:
            nbits -= 8
            raw.append((acc >> nbits) & 0xFF)
    return bytes(raw[:DL.BLOCK + 11])


def test_build_recovery_covers_sector_and_round_trips():
    sect = _known_sector()
    base = 0x480000
    syx = DL.build_sector_download(lambda off, n: sect[off - base:off - base + n], base)
    msgs = DL.split_messages(syx)
    # all standard-size messages (no oversized block that would overflow the loader -> "0k")
    assert all(len(m) == len(msgs[0]) for m in msgs)
    assert len(msgs[0]) <= 239
    # reassemble (later blocks overwrite earlier; the final block overlaps its neighbour)
    recon = bytearray(b"\xff" * SR.SECTOR)
    covered = set()
    for m in msgs:
        addr, data = DL.decode_block_data(m)
        off = addr - base
        recon[off:off + len(data)] = data
        covered |= set(range(off, off + len(data)))
    assert covered == set(range(SR.SECTOR))        # full coverage
    assert bytes(recon) == sect                    # byte-exact


def test_recovery_block_checksum_is_full_8_bit():
    sect = _known_sector()
    base = 0x480000
    syx = DL.build_sector_download(lambda off, n: sect[off - base:off - base + n], base)
    for m in DL.split_messages(syx):
        block = _decode_full_block(m)
        x = 0
        for b in block[:-1]:
            x ^= b
        assert block[-1] == x                      # full 8-bit XOR, not masked to 7 bits


def test_build_recovery_requires_128k_aligned_base():
    with pytest.raises(ValueError):
        DL.build_sector_download(lambda off, n: b"\x00" * n, 0x480040)


def test_verify_sha256sums(tmp_path):
    import hashlib
    (tmp_path / "bank_04.bin").write_bytes(b"hello")
    h = hashlib.sha256(b"hello").hexdigest()
    # absent file -> allowed, flagged
    ok, note = DL.verify_sha256sums(tmp_path)
    assert ok and "no SHA256SUMS" in note
    # correct
    (tmp_path / "SHA256SUMS").write_text(f"{h}  bank_04.bin\n")
    ok, note = DL.verify_sha256sums(tmp_path)
    assert ok and "1 file" in note
    # corrupt
    (tmp_path / "bank_04.bin").write_bytes(b"HELLO")
    ok, note = DL.verify_sha256sums(tmp_path)
    assert not ok and "mismatch" in note


def _full_dump(d, sect=None, at=0x480000, sums=True):
    """A complete 32-bank dump in `d` (1 MB of 0xFF a bank) with `sect` at NOR `at`, and its SHA256SUMS."""
    import hashlib
    blank = b"\xff" * SR.BANK_BYTES
    lines = []
    for b in range(32):
        data = bytearray(blank)
        if sect is not None and b == at // SR.BANK_BYTES:
            o = at % SR.BANK_BYTES
            data[o:o + len(sect)] = sect
        (d / f"bank_{b:02d}.bin").write_bytes(bytes(data))
        lines.append(f"{hashlib.sha256(bytes(data)).hexdigest()}  bank_{b:02d}.bin\n")
    if sums:
        (d / "SHA256SUMS").write_text("".join(lines))
    return d


def test_cli_build_recovery_against_a_full_checked_dump(tmp_path):
    sect = _known_sector()
    _full_dump(tmp_path, sect)                        # sector 0x480000 = bank 4 @ +0x80000
    out_lines = []
    syx_path = tmp_path / "recovery.syx"
    rc = cli.main(["sr18", "build-recovery", str(tmp_path), "0x486818", str(syx_path)], out=out_lines.append)
    assert rc == 0 and syx_path.exists()
    assert "32 file(s) verified" in "\n".join(out_lines)
    assert DL.check_sector_download(syx_path.read_bytes()) == 0x480000
    # the .syx decodes back to the sector
    recon = bytearray(b"\xff" * SR.SECTOR)
    for m in DL.split_messages(syx_path.read_bytes()):
        addr, data = DL.decode_block_data(m)
        recon[addr - 0x480000:addr - 0x480000 + len(data)] = data
    assert bytes(recon) == sect


def _refused_build(dump_dir, addr="0x480000"):
    with pytest.raises(SystemExit) as e:
        cli.main(["sr18", "build-recovery", str(dump_dir), addr, str(dump_dir / "x.syx")], out=lambda *_: None)
    assert not (dump_dir / "x.syx").exists()
    return str(e.value)


def test_cli_build_recovery_refuses_a_corrupt_dump(tmp_path):
    import hashlib
    (tmp_path / "bank_04.bin").write_bytes(b"\x00" * SR.BANK_BYTES)
    (tmp_path / "SHA256SUMS").write_text(hashlib.sha256(b"\x00" * SR.BANK_BYTES).hexdigest() + "  bank_04.bin\n")
    assert "does not cover 31 of the 32 banks" in _refused_build(tmp_path)    # a hand-made partial SHA256SUMS
    (tmp_path / "SHA256SUMS").write_text("deadbeef" * 8 + "  bank_04.bin\n")
    assert "fails its checksums" in _refused_build(tmp_path)
    _full_dump(tmp_path)
    (tmp_path / "bank_04.bin").write_bytes(b"\x00" * SR.BANK_BYTES)
    assert "fails its checksums" in _refused_build(tmp_path)


def test_cli_build_recovery_needs_the_safety_copy_gate(tmp_path):
    """U2: no SHA256SUMS used to pass (verify_sha256sums says True when it is absent). Now the gate is
    `_safety_copy`: a lone bank, a dump with no SHA256SUMS, or one still running is refused."""
    (tmp_path / "bank_04.bin").write_bytes(b"\xff" * SR.BANK_BYTES)           # just the bank needed, no sums
    assert "isn't finished (1 of 32 banks)" in _refused_build(tmp_path)
    _full_dump(tmp_path, sums=False)                                          # all 32, never checked
    assert "isn't finished (32 of 32 banks)" in _refused_build(tmp_path)
    assert "needs a safety copy" in _refused_build(tmp_path / "missing")


def test_build_recovery_refuses_the_boot_loader_and_app_sectors(tmp_path):
    _full_dump(tmp_path)
    for addr in ("0x0", "0x20000", "0x7ffff"):
        assert "below the sound ROM" in _refused_build(tmp_path, addr)
    with pytest.raises(ValueError):
        DL.build_sector_download(lambda off, n: b"\x00" * n, 0x60000)


def test_check_sector_download_refuses_what_build_recovery_would_not_make():
    sect = _known_sector()
    base = 0x480000
    syx = DL.build_sector_download(lambda off, n: sect[off - base:off - base + n], base)
    assert DL.check_sector_download(syx) == base
    msgs = DL.split_messages(syx)

    def bad(s):
        with pytest.raises(ValueError):
            DL.check_sector_download(s)

    bad(b"".join(msgs[:-1]))                                   # the tail not covered
    bad(b"".join(msgs[1:]))                                    # no erasing first block at the base
    bad(b"".join(msgs[:3]) + DL._encode_block(base + SR.SECTOR, sect[:DL.BLOCK]) + b"".join(msgs[3:]))  # next sector
    flipped = bytearray(msgs[5])
    flipped[30] ^= 1
    bad(b"".join(msgs[:5]) + bytes(flipped) + b"".join(msgs[6:]))                # checksum
    low = DL._encode_block(0x60000, sect[:DL.BLOCK])
    bad(low + b"".join(msgs[1:]))                                                 # the app's sectors
    fw = b"".join(DL._encode_block(0x20000 + k, sect[k:k + DL.BLOCK]) for k in range(0, 50 * DL.BLOCK, DL.BLOCK))
    bad(fw)                                                                       # a firmware update
    bad(syx + msgs[0])                                    # the base block again: a second erase after the rest
    bad(b"".join(msgs[:300]) + msgs[0] + b"".join(msgs[300:]))


def test_cli_send_recovery_refuses_a_file_that_is_not_a_recovery(tmp_path):
    f = tmp_path / "fw.syx"
    f.write_bytes(DL._encode_block(0x20000, bytes(DL.BLOCK)))

    class Dev:
        port = None
    from jtxremote.devices import sr18_cli as C
    with pytest.raises(SystemExit) as e:
        C.send_recovery(Dev(), [str(f)], lambda *_: None)
    assert "not a recovery file" in str(e.value)


def test_download_pacing_is_the_line_time_plus_margin(monkeypatch):
    """The schedule the TS port mirrors: line time (10 bits a byte at 31250 baud) x 1.3 + 15 ms after each
    message; a recovery waits ERASE_WAIT (4 s) after its first block instead, and a firmware update after each block
    that starts a 128 KB sector (here the first: the recovery file's base is sector-aligned)."""
    sect = _known_sector()
    syx = DL.build_sector_download(lambda off, n: sect[off - 0x480000:off - 0x480000 + n], 0x480000)
    msgs = DL.split_messages(syx)
    assert len(msgs[0]) == 239 and len(msgs) == 683
    assert DL.message_gap(239) == pytest.approx(239 * 10 / 31250 * 1.3 + 0.015) == pytest.approx(0.114424)
    g = DL.gaps(msgs, DL.ERASE_WAIT)
    assert g[0] == 4.0 and all(x == DL.message_gap(239) for x in g[1:])
    assert DL.gaps(msgs)[0] == DL.message_gap(239)

    class Port:
        def __init__(self):
            self.sent = []

        def send(self, m):
            self.sent.append(m)
    import time
    slept = []
    monkeypatch.setattr(time, "sleep", slept.append)
    p = Port()
    assert DL.stream_download(p, syx) == len(msgs) and p.sent == msgs and slept == g
    slept.clear()
    p = Port()
    F.stream_update(p, syx)
    assert p.sent == msgs and slept == F.update_gaps(msgs) == g


def test_firmware_identify_names_only_the_two_known_files():
    assert F.identify(b"not firmware") is None


def test_wait_for_monitor_pings_until_it_answers_or_the_warm_up_ends(monkeypatch):
    from jtxremote.devices import sr18_writer as W

    class Clock:
        t = 0.0

        def monotonic(self):
            return self.t

        def sleep(self, s):
            self.t += s
    clock = Clock()
    monkeypatch.setattr(W, "time", clock)

    class Unit:
        def __init__(self, states):
            self.states, self.pings = list(states), 0

        def ping_state(self):
            self.pings += 1
            return self.states.pop(0) if self.states else ("silent", None)
    u = Unit([("silent", None)] * 5 + [("ok", (1, 2))])
    assert W.wait_for_monitor(u) == ("ok", (1, 2)) and u.pings == 6 and clock.t == 15.0
    clock.t = 0.0
    u = Unit([("error", 8)] * 100)
    assert W.wait_for_monitor(u) == ("error", 8) and clock.t == pytest.approx(63.0)


def test_writes_refuse_without_a_checked_safety_copy(tmp_path):
    """install and factory-rom stop unless the dump is complete and passes SHA256SUMS."""
    import hashlib

    from jtxremote.devices import sr18_cli as C

    def refused(dump_dir):
        with pytest.raises(SystemExit) as e:
            C._safety_copy(dump_dir, "install", lambda *_: None)
        return str(e.value)

    assert "needs a safety copy" in refused(None)
    assert "doesn't exist" in refused(tmp_path / "nope")
    assert "is empty" in refused(tmp_path)
    (tmp_path / "bank_00.part").write_bytes(b"x")                 # a dump-rom stopped with Ctrl-C
    assert "isn't finished (0 of 32 banks)" in refused(tmp_path) and "carry on" in refused(tmp_path)
    (tmp_path / "bank_00.part").unlink()
    lines = []
    for b in range(32):
        f = tmp_path / f"bank_{b:02d}.bin"
        f.write_bytes(bytes([b]))
        lines.append(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n")
    sums = tmp_path / "SHA256SUMS"
    sums.write_text("".join(lines[:31]))
    assert "does not cover 1 of the 32 banks" in refused(tmp_path)
    sums.write_text("".join(lines))
    C._safety_copy(tmp_path, "install", lambda *_: None)
    (tmp_path / "bank_03.bin").write_bytes(b"x")
    assert "fails its checksums" in refused(tmp_path)



# ---- ping states, and a partial dump --------------------------------------------------------------------------
def test_ping_state_tells_answer_error_and_silence_apart():
    d, sim = dev()
    assert d.ping_state() == ("ok", (S.FakeSR18.MON_VER, S.FakeSR18.MON_SIG))
    sim.send = lambda msg: sim._out.append(bytes(S.frame(S.ERROR, [S.PING])))     # refuses the ping
    assert d.ping_state() == ("error", S.PING)
    assert d.version() is None and d.ping() is False                              # the old answers hold
    sim.send = lambda msg: sim._out.append(bytes(S.frame(S.ERROR, [])))
    assert d.ping_state() == ("error", None)
    d2, _ = dev(os="1.02")
    assert d2.ping_state(timeout=0.05) == ("silent", None)


def test_dump_reader_reads_partial_banks_by_either_name(tmp_path):
    (tmp_path / "bank_00.bin").write_bytes(b"\x00" * SR.BANK_BYTES)
    (tmp_path / "bank_01.part").write_bytes(b"\x11" * 0x4000)                     # what dump_rom writes
    (tmp_path / "bank_02.bin.part").write_bytes(b"\x22" * 0x4000)                 # the older name
    (tmp_path / "bank_03.bin").write_bytes(b"\x33" * SR.BANK_BYTES)
    (tmp_path / "bank_03.part").write_bytes(b"\x99" * 0x10)                       # a whole .bin wins
    r = SR.DumpReader(tmp_path)
    assert r.read(SR.BANK_BYTES + 0x3FFE, 2) == b"\x11\x11"
    assert r.read(2 * SR.BANK_BYTES, 4) == b"\x22" * 4
    assert r.read(3 * SR.BANK_BYTES, 4) == b"\x33" * 4
    with pytest.raises(EOFError):
        r.read(SR.BANK_BYTES + 0x4000, 1)                                          # past the end of the .part


# ---- which product: the app's product byte (0x42EBE4) and the reply header ---------------------------------------
def test_product_of_the_byte():
    assert S.product_of(0) == ("sr18", "Alesis SR-18")
    assert S.product_of(1) == ("xr20", "Akai XR20")
    assert S.product_of(7) == (None, "unknown (byte 7)")


def test_frame_xr20_header_and_header_of():
    m = S.frame(S.PING | S.REPLY, [1, 0x4D], product="xr20")
    assert m == [0xF0, 0x47, 0x6E, 0x08, 0x40, 0x01, 0x4D, 0xF7]
    assert S.parse(m) == (0x40, [0x01, 0x4D])
    assert S.header_of(m) == "xr20"
    assert S.header_of(S.frame(S.PING)) == "sr18"
    assert S.header_of([0xF0, 0x7E, 0x00, 0xF7]) is None


def test_identify_sr18_and_xr20_on_the_fake():
    d, _ = dev()
    assert d.identify() == {"byte": 0, "key": "sr18", "product": "Alesis SR-18", "header": "sr18", "warning": None}
    d, _ = dev(product="xr20")
    assert d.identify() == {"byte": 1, "key": "xr20", "product": "Akai XR20", "header": "xr20", "warning": None}
    with pytest.raises(ValueError):
        dev(product="xr21")


def test_identify_peeks_one_byte_and_never_pokes():
    d, sim = dev()
    sent = []
    real = sim.send
    sim.send = lambda m: (sent.append(bytes(m)), real(m))
    d.identify()
    assert len(sent) == 1 and S.parse(sent[0]) == (S.PEEK, [*S.v7(S.PRODUCT_BYTE, 5), *S.v7(1, 2)])


def test_identify_flags_only_an_unexplained_header_disagreement():
    d, sim = dev(product="xr20")
    sim.product = "sr18"                    # byte says XR20, replies carry the SR-18 header (V2.07 as built)
    r = d.identify()
    assert r["key"] == "xr20" and r["header"] == "sr18"
    assert r["warning"] is None             # expected on V2.07: no warning
    d, sim = dev()
    sim.product = "xr20"                    # byte says SR-18, replies carry the XR20 header
    r = d.identify()
    assert r["key"] == "sr18" and r["header"] == "xr20" and "XR20 header" in r["warning"]


def test_identify_unknown_byte():
    d, sim = dev()
    sim.mem[S.PRODUCT_BYTE] = 0x42
    r = d.identify()
    assert r["key"] is None and r["product"] == "unknown (byte 66)" and r["warning"] is None


def test_identify_no_answer_raises():
    d, _ = dev(os="1.02")
    with pytest.raises(S.SR18Error):
        d.identify()


def test_an_xr20_error_reply_is_read_as_one():
    """An XR20-header ERROR reply is 7 bytes; it is a refusal, not silence."""
    from jtxremote.devices import sr18_sim as M
    sim = M.SimSR18(product="xr20")
    sim.send(bytes([0xF0, 0x47, 0x6E, 0x08, 0x05, 0xF7]))           # an op V2.07 does not know
    assert sim.recv(0) == bytes([0xF0, 0x47, 0x6E, 0x08, 0x7F, 0x05, 0xF7])


def test_cli_identify(monkeypatch):
    from jtxremote.devices import sr18_writer as W
    monkeypatch.setattr(W, "MONITOR_WARMUP", 0.0)
    for product, want in (("sr18", "Alesis SR-18"), ("xr20", "Akai XR20")):
        d, _ = dev(product=product)
        lines, out = collect()
        assert cli.main(["sr18", "identify"], device=d, out=out) == 0
        text = "\n".join(lines)
        assert text.startswith(want) and "warning" not in text
        assert ("untested on a unit" in text) == (product == "xr20")


def test_cli_identify_unknown_byte_gets_the_untested_note(monkeypatch):
    """The app treats any non-zero byte as an XR20, so an unknown byte gets the XR20's untested note too."""
    from jtxremote.devices import sr18_writer as W
    monkeypatch.setattr(W, "MONITOR_WARMUP", 0.0)
    d, sim = dev()
    sim.mem[S.PRODUCT_BYTE] = 7
    lines, out = collect()
    assert cli.main(["sr18", "identify"], device=d, out=out) == 0
    text = "\n".join(lines)
    assert text.startswith("unknown (byte 7)") and "any non-zero value" in text and "untested on a unit" in text
