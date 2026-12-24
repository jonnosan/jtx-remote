"""The SR-18-specific `jtx-remote` verbs over the factory sound ROM:

    sr18 catalogue [--sounds|--samples|--kits] [--usage] [--detail] [--tsv FILE]   (read-only, port)
    sr18 get-sample <id> OUT.wav                                                   (read-only, port)
    sr18 get-sound <name> OUT_DIR/                                                 (read-only, port)
    sr18 build-recovery DUMP_DIR FLASH_ADDR OUT.syx                                (offline, no device)
    sr18 send-recovery RECOVERY.syx                                                (port; unit in Download Ready)
    sr18 bank build WAV_DIR --dump DUMP --out OUT_DIR                              (offline, no device)
    sr18 check-factory [--dump OWN_DUMP]                                           (read-only, port; V2.07)
    sr18 identify                                                                  (read-only, port; V2.07)
    sr18 press KEY / sr18 chord HELD... KEY / sr18 release-keys                    (port; V2.07; idle key bytes)

Wired in through `SR18.cli_verbs()`; the decoding is `sr18_soundrom.SoundRom`, driven live by `SR18.read_flash`.
`--detail` reads each sample's header (rate / length / loop); `--usage` maps sounds<->samples and kits.

`build-recovery` / `send-recovery` rebuild one 128 KB sound-ROM sector from a dump, over the boot loader's
download mode — the way back from a sound-ROM sector write that left a sector half-written (the unit then asserts
at boot). The format and the loader's behaviour are in `sr18_download`. Build is offline and needs the complete,
checked safety copy (`_safety_copy`, as install does); send checks the file is one whole sound-ROM sector, then
streams it to a unit held in "Download Ready" (hold REC at power-on).
"""
from __future__ import annotations

import pathlib

from ..formats._wav import smpl_chunk, wav_bytes


def _parse(rest, valopts=("--tsv",)):
    """Tiny arg split: (positionals, flags set, {valopt: value}). Only `valopts` take a following value."""
    pos, flags, vals, i = [], set(), {}, 0
    while i < len(rest):
        a = rest[i]
        if a in valopts:
            vals[a] = rest[i + 1] if i + 1 < len(rest) else None
            i += 2
        elif a.startswith("--"):
            flags.add(a)
            i += 1
        else:
            pos.append(a)
            i += 1
    return pos, flags, vals


def _write(out, lines, tsv):
    if tsv:
        pathlib.Path(tsv).write_text("\n".join(lines) + "\n")
        out(f"wrote {tsv} ({len(lines) - 1} rows)")
    else:
        for ln in lines:
            out(ln)


def catalogue(dev, rest, out):
    _, flags, vals = _parse(rest)
    rom = dev.sound_rom()
    tsv = vals.get("--tsv")

    if "--samples" in flags:
        detail = "--detail" in flags
        usage = rom_sample_users(rom) if "--usage" in flags else None
        samples = rom.samples(detail=detail)
        cols = "sample_id\tlength\tsectors" + ("\trate\tseconds\tchannels\tloop" if detail else "") + \
               ("\tn_sounds\tused_by" if usage is not None else "")
        lines = [cols]
        for s in samples:
            row = [s.id, str(s.length), f"{s.sectors.start:#x}-{s.sectors.stop - 1:#x}"]
            if detail:
                row += [str(s.rate), f"{s.seconds:.2f}" if s.seconds else "", str(s.channels),
                        "" if s.loop is None else str(s.loop)]
            if usage is not None:
                u = usage.get(s.id, [])
                row += [str(len(u)), ",".join(u)]
            lines.append("\t".join(row))
        _write(out, lines, tsv)
        return

    if "--kits" in flags:
        kits = rom.kits()
        lines = ["kit\tn_sounds\tsounds"] + [f"{k}\t{len(v)}\t{','.join(v)}" for k, v in kits.items()]
        _write(out, lines, tsv)
        return

    if "--sounds" in flags:
        sounds = rom.sounds(with_samples="--usage" in flags)
        lines = ["sound\tn_samples\tsample_ids"] + \
                [f"{s.name}\t{len(s.sample_ids)}\t{','.join(s.sample_ids)}" for s in sounds]
        _write(out, lines, tsv)
        return

    c = rom.counts()
    out(f"SR-18 sound ROM: {c['samples']} samples, {c['sounds']} sounds, {c['programs']} programs "
        f"({c['patterns']} patterns, {c['songs']} songs). "
        f"Use --samples / --sounds / --kits [--usage] [--detail] [--tsv FILE] for the lists.")


def rom_sample_users(rom):
    """sample id -> [sound names using it]."""
    users: dict[str, list[str]] = {}
    for s in rom.sounds(with_samples=True):
        for sid in s.sample_ids:
            users.setdefault(sid, []).append(s.name)
    return users


def _find_sample(rom, sid):
    for s in rom.samples():
        if s.id == sid:
            return s
    raise SystemExit(f"no sample {sid!r} (try: sr18 catalogue --samples)")


def get_sample(dev, rest, out):
    pos, _, _ = _parse(rest)
    if len(pos) < 2:
        raise SystemExit("usage: sr18 get-sample <id> OUT.wav")
    sid, outpath = pos[0], pos[1]
    rom = dev.sound_rom()
    s, pcm = rom.sample_pcm(_find_sample(rom, sid))
    _save_wav(outpath, s, pcm)
    out(f"{outpath}: {s.rate} Hz, {s.channels}ch, {s.nsamples} frames"
        f"{'' if s.loop is None else f', loop@{s.loop}'}")


def get_sound(dev, rest, out):
    pos, _, _ = _parse(rest)
    if len(pos) < 2:
        raise SystemExit("usage: sr18 get-sound <name> OUT_DIR/")
    name, outdir = pos[0], pos[1]
    rom = dev.sound_rom()
    sound = next((s for s in rom.sounds(with_samples=True) if s.name == name), None)
    if sound is None:
        raise SystemExit(f"no sound {name!r} (try: sr18 catalogue --sounds)")
    by_id = {s.id: s for s in rom.samples()}
    d = pathlib.Path(outdir)
    d.mkdir(parents=True, exist_ok=True)
    for sid in sound.sample_ids:
        s, pcm = rom.sample_pcm(by_id[sid])
        _save_wav(str(d / f"{name}_{sid}.wav"), s, pcm)
    out(f"{name}: {len(sound.sample_ids)} sample(s) -> {outdir}")


def _save_wav(path, s, pcm):
    smpl = smpl_chunk(s.rate, loop=(s.loop, (s.nsamples or 1) - 1)) if s.loop is not None else None
    pathlib.Path(path).write_bytes(wav_bytes(pcm, s.rate, s.channels, 16, smpl=smpl))


def _safety_copy(dump_dir, verb, out):
    """Refuse `verb` unless `dump_dir` is a complete copy of the factory sound ROM that passes its SHA256SUMS:
    that copy is the only way back."""
    need = (f"refusing: {verb} needs a safety copy of the factory sound ROM first. It is the only way back.\n"
            f"Make one with:  jtx-remote --port NAME sr18 dump-rom DIR   (about 6 hours), then give {verb} that DIR.")
    if not dump_dir:
        raise SystemExit(need)
    from . import sr18_download as D
    d = pathlib.Path(dump_dir)
    sums = d / "SHA256SUMS"
    if not sums.is_file():
        done = len(list(d.glob("bank_*.bin"))) if d.is_dir() else 0
        started = d.is_dir() and (done or any(d.glob("bank_*.part")))
        if started:
            raise SystemExit(f"refusing: the safety copy in {dump_dir} isn't finished ({done} of 32 banks), so it "
                             f"can't be the way back yet.\nRun the same command again to carry on where it stopped:\n"
                             f"  jtx-remote --port NAME sr18 dump-rom {dump_dir}\n"
                             f"When all 32 banks are in, it writes {dump_dir}/SHA256SUMS and {verb} will accept it.")
        raise SystemExit(f"{need}\n{dump_dir} " + ("is empty." if d.is_dir() else "doesn't exist."))
    ok, note = D.verify_sha256sums(dump_dir)
    if not ok:
        raise SystemExit(f"refusing: the safety copy fails its checksums, so it is not a way back.\n{note}")
    listed = {line.split()[-1].lstrip("*") for line in sums.read_text().splitlines() if line.strip()}
    missing = [n for n in (f"bank_{b:02d}.bin" for b in range(32)) if n not in listed]
    if missing:
        raise SystemExit(f"{need}\n{dump_dir}/SHA256SUMS does not cover {len(missing)} of the 32 banks ({missing[0]} ...).")
    out(note)


def build_recovery(dev, rest, out):
    """Offline: build a boot-loader download `.syx` that rewrites the 128 KB sector containing FLASH_ADDR from a
    dump. The dump must pass the same safety-copy gate as install / factory-rom (all 32 banks, SHA256SUMS present
    and every bank checked): a recovery writes the unit's NOR from it, so the dump has to be known good and whole.
    Refuses a sector below the sound ROM. Touches no device (dev is unused)."""
    pos, _, _ = _parse(rest, valopts=())
    if len(pos) < 3:
        raise SystemExit("usage: sr18 build-recovery DUMP_DIR FLASH_ADDR OUT.syx")
    dump_dir, addr_s, outpath = pos[0], pos[1], pos[2]
    from . import sr18_download as D
    from .sr18_soundrom import DumpReader
    _safety_copy(dump_dir, "build-recovery", out)
    base = D.sector_base_of(int(addr_s, 0))
    try:
        syx = D.build_sector_download(DumpReader(dump_dir).read, base)
    except ValueError as e:
        raise SystemExit(f"refusing: {e}")
    pathlib.Path(outpath).write_bytes(syx)
    nblocks = len(D.split_messages(syx))
    out(f"{outpath}: {len(syx)} bytes, {nblocks} blocks — rewrites sector {base:#x}..{base + 0x20000:#x}.\n"
        f"The dump MUST be this unit's own (banks differ between units/firmware). To apply: hold REC at\n"
        f"power-on until 'Download Ready', then  jtx-remote --port NAME sr18 send-recovery {outpath}\n"
        f"(or send the .syx with any MIDI tool), then power-cycle normally.")


def send_recovery(dev, rest, out):
    """Stream a recovery `.syx` to a unit held in Download Ready, paced to the MIDI line. Only a file that
    `check_sector_download` accepts (one whole sound-ROM sector of standard blocks) is sent. One-way: the loader
    hangs on any bad block, so a glitch just stops it part-way (safe to power-cycle and resend)."""
    pos, _, _ = _parse(rest, valopts=())
    if not pos:
        raise SystemExit("usage: jtx-remote --port NAME sr18 send-recovery RECOVERY.syx  (unit in Download Ready)")
    from . import sr18_download as D
    syx = pathlib.Path(pos[0]).read_bytes()
    try:
        D.check_sector_download(syx)
    except ValueError as e:
        raise SystemExit(f"refused: {pos[0]} is not a recovery file build-recovery makes: {e}")
    n = D.stream_download(dev.port, syx, progress=lambda k, t: out(f"  {k}/{t} blocks sent"))
    out(f"sent {n} blocks. On the unit the kB counter should climb to the sector end with no 'download csum!'.\n"
        f"Then power-cycle normally. If it shows 'download csum!', re-enter Download Ready and resend.")


def firmware_build(dev, rest, out):
    """Offline: the V2.07 monitor firmware from your own stock 1.02 update file (`sr18_firmware`)."""
    pos, _, _ = _parse(rest, valopts=())
    if len(pos) < 2:
        raise SystemExit("usage: sr18 firmware-build STOCK_ld32-app-1.02.syx OUT.syx")
    from . import sr18_firmware as FW
    try:
        syx = FW.build_v207(pathlib.Path(pos[0]).read_bytes())
    except ValueError as e:
        raise SystemExit(f"not built: {e}")
    pathlib.Path(pos[1]).write_bytes(syx)
    out(f"{pos[1]}: V2.07 ({len(syx)} bytes, SHA-256 {FW.V207_SHA256[:16]}..., byte for byte the documented build).\n"
        f"To install: hold REC at power-on until 'Download Ready', then\n"
        f"  jtx-remote --port NAME sr18 firmware-send {pos[1]}\n"
        f"then power-cycle; `jtx-remote --port NAME sr18 ping` should answer.")


def firmware_send(dev, rest, out):
    """Stream a firmware update to a unit in Download Ready: only Alesis' stock 1.02 or the V2.07 build (by SHA-256),
    so a wrong file can't be sent by accident. Stock 1.02 is sent only after `check-factory` passes on the unit
    (still running V2.07), since stock has no monitor and the sound ROM can't be put back after it; then it asks
    for Download Ready. `--rom-not-factory-ok` sends it anyway and says what stays."""
    pos, flags, vals = _parse(rest, valopts=("--dump", "--stub", "--put-back"))
    if not pos:
        raise SystemExit("usage: jtx-remote --port NAME sr18 firmware-send FILE.syx  (unit in Download Ready)\n"
                         "       stock 1.02: [--dump OWN_DUMP] [--rom-not-factory-ok]  (unit running V2.07 first)")
    import hashlib

    from . import sr18_firmware as FW
    syx = pathlib.Path(pos[0]).read_bytes()
    what = FW.identify(syx)
    if what is None:
        sha = hashlib.sha256(syx).hexdigest()
        raise SystemExit(f"refused: {pos[0]} is neither stock 1.02 nor V2.07 (SHA-256 {sha[:16]}...)")
    if what == "stock 1.02":
        _before_stock(dev, flags, vals, out)
    out(f"sending {what} ({len(FW.D.split_messages(syx))} messages) — do not touch the unit or the cable")
    n = FW.stream_update(dev.port, syx, progress=lambda k, t: out(f"  {k}/{t}"))
    out(f"sent {n} messages. The unit writes as it receives; when its display settles, power-cycle it.")
    if what == "V2.07":
        out(f"Then check every byte landed (read only):  jtx-remote --port NAME sr18 firmware-verify {pos[0]}")


RESEND = ("Send the WHOLE update again: power-cycle holding REC until 'Download Ready', then firmware-send the same "
          "file. Never a part of it: a block at a 128 KB sector start erases that whole sector.")


def firmware_verify(dev, rest, out):
    """Read only: hash the app's NOR on the unit (V2.07 running) against the V2.07 update file's image, a 128 KB
    piece at a time (`sr18_writer.verify_app`, the v2 stub's NOR hash). Exits non-zero on any mismatch, with the
    advice to resend the whole file."""
    pos, _, _ = _parse(rest, valopts=())
    if not pos:
        raise SystemExit("usage: jtx-remote --port NAME sr18 firmware-verify V2.07.syx  (unit running V2.07)")
    from . import sr18_firmware as FW
    from . import sr18_writer as W
    syx = pathlib.Path(pos[0]).read_bytes()
    if FW.identify(syx) != "V2.07":
        raise SystemExit(f"refused: {pos[0]} is not the V2.07 build (only V2.07 has the monitor this check needs)")
    image = FW.update_image(syx)
    try:
        d = _unit(dev, out)
    except SystemExit as e:
        raise SystemExit(f"{e.code}\nIf the unit doesn't come up on V2.07 after a send, it did not land. {RESEND}")
    bad = W.verify_app(d, image, stub=W.V2)
    if not bad:
        out(f"V2.07 verified: all {len(image)} app bytes on the unit's NOR match {pos[0]} "
            f"({-(-len(image) // W.SECTOR)} pieces hashed on the unit).")
        return
    for at, n, unit, want in bad:
        out(f"  NOR {at:#x}+{n:#x}: the unit hashes {unit:#010x}, the file {want:#010x}")
    out(f"{len(bad)} piece(s) of the app did not land as sent (the loader can skip a block after a misjudged "
        f"erase, leaving 0xFF).\n{RESEND}")
    raise SystemExit("firmware not verified")


ROM_LOST = ("Stock 1.02 has no monitor: after it, the sound ROM can't be checked or rewritten over MIDI. Every sample "
            "and keymap a bank or song wrote stays in the sound ROM (its factory samples are gone, and the factory "
            "sounds and kits that used them play the new ones) until the unit runs V2.07 again "
            "(firmware-send V2.07, then factory-rom --dump YOUR_DUMP --go).")


def _factory_set(vals, out):
    """The set check-factory compares with: the unit's own dump (`--dump`, after the safety-copy gate) or the
    known SOUNDROM V1.06d."""
    from . import sr18_factory as FT
    if vals.get("--dump"):
        _safety_copy(vals["--dump"], "check-factory", out)
        return FT.table_from_dump(vals["--dump"])
    return FT.SOUNDROM_V106D


def _check_report(fs, rep, out):
    """Print a check-factory report; returns whether it passed."""
    if rep["matches"]:
        out(f"the sound ROM is factory: all {len(fs.hashes)} sectors match {fs.name}.")
        return True
    if rep["unknown"]:
        out(f"this unit's sound ROM isn't {fs.name} ({len(rep['differ'])} of {len(fs.hashes)} sectors differ): "
            f"another sound-ROM version or another unit's banks, not edits. Compare it with this unit's own dump: "
            f"--dump YOUR_DUMP.")
        return False
    shown = " ".join(f"{s:#x}" for s in rep["differ"][:32]) + (" ..." if len(rep["differ"]) > 32 else "")
    out(f"{len(rep['differ'])} sound-ROM sector(s) differ from {fs.name}: {shown}\n"
        f"Put them back first, while the unit runs V2.07:  sr18 factory-rom --dump YOUR_DUMP --go  "
        f"(it needs this unit's own dump). After stock 1.02 they can't be.")
    return False


def check_factory(dev, rest, out):
    """Hash every sound-ROM sector on the unit (V2.07) and compare with the known factory set, or with --dump DIR
    (this unit's own dump). Read only. Exits non-zero unless the sound ROM is factory."""
    _, _, vals = _parse(rest, valopts=("--dump", "--stub", "--put-back"))
    from . import sr18_writer as W
    stub, _ = _write_opts(vals)
    fs = _factory_set(vals, out)
    rep = W.check_factory(_unit(dev, out), fs, stub=stub, log=out,
                          progress=lambda k, n: out(f"  {k}/{n} sectors") if k % 21 == 0 else None)
    if not _check_report(fs, rep, out):
        raise SystemExit("not factory" + (": unknown sound ROM" if rep["unknown"] else ""))


def _wait_for_enter(prompt):
    """The pause between the check and the send (the user puts the unit in Download Ready); tests replace it."""
    input(prompt)


def _before_stock(dev, flags, vals, out):
    """The gate before stock 1.02: the unit must answer as V2.07 and its sound ROM pass check-factory, then the user
    puts it in Download Ready. `--rom-not-factory-ok` lets it through, saying what stays."""
    from . import sr18_writer as W
    override = "--rom-not-factory-ok" in flags
    stub, _ = _write_opts(vals)
    fs = _factory_set(vals, out)
    dev.reply_timeout = 2.0
    out("stock 1.02 has no monitor, so first the sound ROM is checked on the unit (it must be running V2.07)")
    state = W.wait_for_monitor(dev, W.MONITOR_WARMUP)
    if state[0] != "ok":
        if not override:
            raise SystemExit(
                "refused: the unit doesn't answer as V2.07, so its sound ROM can't be checked before stock 1.02.\n"
                "Switch it on normally (not in Download Ready), run this again: it checks the sound ROM, then asks "
                "for Download Ready.\nIf it already runs stock 1.02, or the cable is the trouble and you accept the "
                "risk, add --rom-not-factory-ok.")
        out(f"--rom-not-factory-ok: the sound ROM was not checked (no V2.07 answer). {ROM_LOST}")
        return
    rep = W.check_factory(dev, fs, stub=stub, log=out,
                          progress=lambda k, n: out(f"  {k}/{n} sectors") if k % 21 == 0 else None)
    if not _check_report(fs, rep, out):
        if not override:
            raise SystemExit("refused: stock 1.02 not sent, the sound ROM is not factory. "
                             "--rom-not-factory-ok sends it anyway.")
        lost = "an unknown sound ROM" if rep["unknown"] else f"sector(s) {', '.join(f'{s:#x}' for s in rep['differ'])}"
        out(f"--rom-not-factory-ok: sending stock 1.02 over {lost}. {ROM_LOST}")
    _wait_for_enter("Now put the unit in Download Ready: switch it off, hold REC while switching it on until the "
                    "screen says \"Download Ready\", then press Enter here (Ctrl-C to stop) ")


def _unit(dev, out, warmup=None):
    """The driver after a ping that answers (`sr18_writer.wait_for_monitor`; a just-opened network MIDI session
    can take ~30 s to pass data)."""
    from . import sr18_writer as W
    if dev.port is None:
        raise SystemExit("--go needs a MIDI port: jtx-remote --port NAME sr18 ...")
    dev.reply_timeout = 2.0
    state = W.wait_for_monitor(dev, W.MONITOR_WARMUP if warmup is None else warmup)
    if state[0] == "error":
        raise SystemExit(f"the V2.07 monitor answers the ping with an error (op {state[1]}): power-cycle "
                         f"the unit and try again")
    if state[0] != "ok":
        raise SystemExit("no answer from the V2.07 monitor (is the unit on V2.07, and on this port?)")
    return dev


def _was(rest):
    """Every `--was BUILD_DIR` (repeatable) -> [(upload_dir, keymaps)]."""
    out = []
    for i, a in enumerate(rest):
        if a == "--was" and i + 1 < len(rest):
            b = pathlib.Path(rest[i + 1])
            out.append((_upload_of(b), b / "keymaps_nor.tsv"))
    return out


def _upload_of(build):
    """The upload set a build used: the build folder itself when it holds slots.tsv (`sr18 bank build`), else
    songkit's render/upload_<variant>/ beside build_<variant>/."""
    if (build / "slots.tsv").is_file():
        return build
    return build.parent / "render" / ("upload_" + build.name.split("_", 1)[1])


def _write_opts(vals):
    """--stub v1|v2 and --put-back N, shared by install and factory-rom."""
    from . import sr18_writer as W
    name = (vals.get("--stub") or "v1").lower()
    if name not in W.STUBS:
        raise SystemExit(f"--stub is v1 or v2, not {name!r}")
    try:
        put_back = int(vals.get("--put-back") or 0)
    except ValueError:
        raise SystemExit("--put-back takes a number of sectors")
    return W.STUBS[name], put_back


STUB_NOTE = ("--stub v2: the absolute-offset flash stub (it sets the bank latch itself, so a stray note cannot move "
             "a write). UNTESTED ON A UNIT.")


def install(dev, rest, out):
    """Write a song's samples and keymaps into the sound ROM (`sr18song build` made BUILD_DIR)."""
    pos, flags, vals = _parse(rest, valopts=("--dump", "--upload", "--was", "--stub", "--put-back"))
    if not pos:
        raise SystemExit("usage: sr18 install BUILD_DIR --dump SOUND_ROM_DUMP [--upload UPLOAD_DIR] "
                         "[--was EARLIER_BUILD_DIR ...] [--put-back N] [--stub v1|v2] [--go]")
    stub, put_back = _write_opts(vals)
    _safety_copy(vals.get("--dump"), "install", out)
    from . import sr18_writer as W
    build = pathlib.Path(pos[0])
    upload = pathlib.Path(vals["--upload"]) if vals.get("--upload") else _upload_of(build)
    _, plan, edits = W.plan_install(vals["--dump"], upload, build / "keymaps_nor.tsv")
    out(f"{upload.name}: {sum(e[2].startswith('sample') for e in edits)} samples, "
        f"{sum(e[2].startswith('keymap') for e in edits)} keymaps -> {len(plan)} sound-ROM sectors")
    if "--go" not in flags:
        out("plan only; add --go to write (sequencer stopped, no notes sent meanwhile)")
        return
    if stub is W.V2:
        out(STUB_NOTE)
    try:
        W.install(_unit(dev, out), vals["--dump"], upload, build / "keymaps_nor.tsv", log=out, was=_was(rest),
                  stub=stub, put_back=put_back)
    except W.ForeignDump as e:
        raise SystemExit(f"refusing: {e}")


def factory_rom(dev, rest, out):
    """Compare the whole sound ROM with the dump; with --go put every sector that differs back."""
    _, flags, vals = _parse(rest, valopts=("--dump", "--was", "--stub", "--put-back"))
    _safety_copy(vals.get("--dump"), "factory-rom", out)
    from . import sr18_writer as W
    stub, put_back = _write_opts(vals)
    if stub is W.V2:
        out(STUB_NOTE)
    try:
        W.factory_rom(_unit(dev, out), vals["--dump"], go="--go" in flags, log=out, was=_was(rest), stub=stub,
                      put_back=put_back)
    except W.ForeignDump as e:
        raise SystemExit(f"refusing: {e}")


def dump_rom(dev, rest, out):
    """Copy the whole factory sound ROM to DIR (resumable; about 6 h over DIN). Keep it: it is the way back."""
    pos, _, vals = _parse(rest, valopts=("--compare", "--banks"))
    if not pos:
        raise SystemExit("usage: sr18 dump-rom DIR [--banks FIRST-LAST] [--compare EXISTING_DUMP]")
    from . import sr18_writer as W
    lo, _, hi = (vals.get("--banks") or "0-31").partition("-")
    banks = range(int(lo), int(hi or lo) + 1)
    out(f"copying banks {banks.start}-{banks.stop - 1} to {pos[0]}; Ctrl-C stops it, and running it again carries on")
    try:
        W.dump_rom(_unit(dev, out), pos[0], banks, compare=vals.get("--compare"), log=out)
    except KeyboardInterrupt:
        out("stopped; run the same command again to carry on")
    except W.DumpError as e:
        raise SystemExit(str(e))


def restore(dev, rest, out):
    """Write a restore (`sr18song build`'s restore.syx) into the user memory, then power-cycle."""
    pos, flags, _ = _parse(rest, valopts=())
    if not pos:
        raise SystemExit("usage: sr18 restore RESTORE.syx [--go]   (replaces every user pattern, song and Drum Set)")
    from . import sr18_writer as W
    syx = pathlib.Path(pos[0]).read_bytes()
    n, _ = W.restore_image(syx)
    out(f"{pos[0]}: {n} blocks. It replaces every user pattern, song and Drum Set on the unit.")
    if "--go" not in flags:
        out("plan only; add --go to write")
        return
    W.restore(_unit(dev, out), syx, log=out)


def bank(dev, rest, out):
    """Offline: `bank build WAV_DIR --dump DUMP --out OUT_DIR`: a user Drum Set from up to 24 WAVs (`sr18_bank`)."""
    pos, flags, vals = _parse(rest, valopts=("--dump", "--out", "--kit", "--name", "--keep", "--slot"))
    if len(pos) < 2 or pos[0] != "build" or not vals.get("--dump") or not vals.get("--out"):
        raise SystemExit("usage: sr18 bank build WAV_DIR --dump SOUND_ROM_DUMP --out OUT_DIR [--kit 0-99] "
                         "[--name NAME] [--keep SOUND,SOUND] [--slot PAD=SAMPLE_ID,...] [--minimal]\n"
                         "  WAV_DIR: up to 24 16-bit WAVs onto pads 1-24 in name order (1-12 DRUMS, 13-24 PERC), "
                         "or a pads.tsv (pad, file)")
    from . import sr18_bank as K
    try:
        override = dict((int(a), b) for a, b in (x.split("=", 1) for x in (vals.get("--slot") or "").split(",") if x))
        kit = int(vals.get("--kit") or 0)
    except ValueError:
        raise SystemExit("--kit takes a number; --slot takes PAD=SAMPLE_ID,...")
    keep = [x for x in (vals.get("--keep") or "").split(",") if x]
    try:
        plan = K.plan_bank(vals["--dump"], K.pads_from_dir(pos[1]), kit=kit, name=vals.get("--name") or "BANK",
                           keep_sounds=keep, override=override, pattern="--minimal" not in flags)
        lines = K.write_bank(plan, vals["--out"])
    except K.WriteError as e:
        raise SystemExit(f"not built: {e}")
    for ln in lines:
        out(ln)


def identify(dev, rest, out):
    """Which product the unit runs as (the app's product byte, one peek) and which header it answered with. A
    disagreement between the two is a warning; an XR20 is allowed everything, untested."""
    from . import sr18 as S
    ident = _unit(dev, out).identify()
    header = S.HEADER_NAMES.get(ident["header"], "?")
    out(f"{ident['product']}  (product byte {S.PRODUCT_BYTE:#x} = {ident['byte']}; replies carry the {header} header)")
    if ident["warning"]:
        out(f"warning: {ident['warning']}")
    if ident["key"] is None:
        out("the product byte is neither 0 (SR-18) nor 1 (XR20): the app treats any non-zero value as an XR20")
    if ident["key"] != "sr18":
        out(S.XR20_UNTESTED)


def _panel(dev, out):
    from . import sr18_writer as W
    return W.Panel(_unit(dev, out))


def screen(dev, rest, out):
    p = _panel(dev, out)
    out(f"[{p.screen()}]  {'running' if p.running() else 'stopped'}")


def _key_arg(k):
    return int(k, 0) if k[:1].isdigit() else k


def press(dev, rest, out):
    """One key pressed through the idle key bytes (no writer, no call): down, about 30 ms, up."""
    pos, _, _ = _parse(rest, valopts=())
    if len(pos) != 1:
        raise SystemExit("usage: sr18 press KEY   (a name in sr18_keys.KEYS: SONG, STOP, PLAY, PAD1, NUM5, ... or a key code)")
    from . import sr18_keys as K
    from . import sr18_writer as W
    p = _panel(dev, out)
    try:
        p.press(_key_arg(pos[0]))
    except (W.WriteError, K.StuckKey) as e:
        raise SystemExit(f"not sent: {e}")
    finally:
        p.release_all()
    p.clock.sleep(0.4)
    out(f"[{p.screen()}]  {'running' if p.running() else 'stopped'}")


def chord(dev, rest, out):
    """Hold every key but the last, press the last, let go: `sr18 chord MUTE DRUM` toggles the drum layer's mute."""
    pos, _, _ = _parse(rest, valopts=())
    if len(pos) < 2:
        raise SystemExit("usage: sr18 chord HELD... KEY   (e.g. MUTE DRUM: MUTE held, DRUM pressed, MUTE let go)")
    from . import sr18_keys as K
    from . import sr18_writer as W
    p = _panel(dev, out)
    before = p.keys.mutes()
    try:
        p.chord(*[_key_arg(k) for k in pos])
    except (W.WriteError, K.StuckKey) as e:
        raise SystemExit(f"not sent: {e}")
    finally:
        p.release_all()
    p.clock.sleep(0.1)
    after = p.keys.mutes()
    mutes = "  mutes (drum perc bass) " + " ".join(f"{b}" for b in after)
    if after != before:
        mutes += f" (were {' '.join(str(b) for b in before)})"
    untested = [k for k in pos if K.code_of(_key_arg(k)) not in K.VIRTUAL_TESTED]
    out(f"[{p.screen()}]  {'running' if p.running() else 'stopped'}{mutes}")
    if untested:
        out(f"untested on a unit through the idle bytes: {', '.join(untested)}")


def release_keys(dev, rest, out):
    """For a unit an earlier run left with a key held through its idle bytes: put the boot value back."""
    from . import sr18_keys as K
    p = _panel(dev, out)
    was = p.keys.clear_stuck()
    out(f"let go: {', '.join(K.KEY_NAMES[c] for c in was)}" if was else "no key was held through the idle bytes")


def play(dev, rest, out):
    """Song mode, then the song from the top on the unit's own tempo (`--pattern`: the current pattern instead)."""
    _, flags, _ = _parse(rest, valopts=())
    p = _panel(dev, out)
    if "--pattern" not in flags:
        p.song_mode()
    p.top()
    import time
    time.sleep(0.5)
    out(f"[{p.screen()}]  {'running' if p.running() else 'stopped'}")


def stop(dev, rest, out):
    p = _panel(dev, out)
    p.stop()
    out(f"[{p.screen()}]  stopped")


def verbs():
    """name -> (needs_port, handler); needs_port None: the port is opened only when --port is given (a plan
    without one). catalogue/get-* are live read-only (Monitor); build-recovery is offline;
    send-recovery streams to the boot loader."""
    return {
        "catalogue": (True, catalogue),
        "get-sample": (True, get_sample),
        "get-sound": (True, get_sound),
        "build-recovery": (False, build_recovery),
        "send-recovery": (True, send_recovery),
        "firmware-build": (False, firmware_build),
        "firmware-send": (True, firmware_send),
        "firmware-verify": (True, firmware_verify),
        "check-factory": (True, check_factory),
        "identify": (True, identify),
        "bank": (False, bank),
        "install": (None, install),
        "factory-rom": (True, factory_rom),
        "dump-rom": (True, dump_rom),
        "restore": (None, restore),
        "screen": (True, screen),
        "press": (True, press),
        "chord": (True, chord),
        "release-keys": (True, release_keys),
        "play": (True, play),
        "stop": (True, stop),
    }
