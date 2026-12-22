"""Small E64 banks built over MIDI: generated single-cycle waveforms sent as MIDI Sample Dumps, then presets set up
parameter by parameter with the editor SysEx (written up at https://github.com/jonnosan/jtx-undocumented-midi-details/tree/main/e6400). No drive needed; the result lives in the E64's
RAM, so it's reloaded after a power cycle. Bank files: jtx/e64banks/*.toml (`jtx e64load NAME`).

A bank file:

    name = "ACID"
    [waves.saw]                 # a waveform: shape saw|square, one sample per root (band-limited for its octave)
    shape = "saw"
    [[preset]]
    number = 0
    name = "Acid Saw"
    wave = "saw"
    [preset.voice]              # voice parameters by name (VOICE_PARAMS below), values as the E64 shows them
    filter_type = 1
    [preset.filter_env]         # six (rate, level) segments: atk1 atk2 dcy1 dcy2 rls1 rls2
    ...
    [[preset.cord]]             # patch cords in order (cord 0, 1, ...): source, destination, amount
    src = "vel<"; dst = "amp_volume"; amount = 20

Checked on the unit 11 Dec 2026: erasing the RAM bank leaves P000 with one default voice and no other presets;
New Voice on a preset that doesn't exist does nothing, so further presets are made with Preset Copy.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import tomllib

from . import monitor, seqclock
from . import protocol as eos
from .driver import E6400 as E64
from .protocol import (
    AMP_ENV,
    AUX_ENV,
    CORD0,
    CORDS,
    DESTS,
    FILTER_ENV,
    K_EXIT,
    P_PRESET,
    P_VOICE,
    P_ZONE,
    SEGMENTS,
    SOLO,
    SOURCES,
    VOICE_PARAMS,
    ZONE_PARAMS,
    u14,
)
from .protocol import E6400Error as RemoteError

RATE = 44100
# roots A1-A4: 44100 / 441 Hz is exactly 100 frames, so a whole cycle loops cleanly; zone fine tune -3 (1/64 semitone
# steps) brings 441 Hz down to 440.2 Hz
ROOTS = [(33, 800), (45, 400), (57, 200), (69, 100)]
KEY_SPLITS = [(0, 38), (39, 50), (51, 62), (63, 127)]
FINE = -3

# The names a bank file uses (voice and zone parameters, envelope segments, cord sources and destinations, solo
# modes) are the E64's own, from studiotools.devices.e6400.


def wave(shape: str, frames: int, top_hz: float = 15000.0) -> np.ndarray:
    """One cycle of a band-limited saw or square in `frames` samples at RATE, harmonics kept below top_hz even when
    the zone plays it half an octave up. Peak at half scale (-6 dBFS)."""
    f0 = RATE / frames
    n_max = max(1, int(top_hz / (f0 * 1.42)))
    t = np.arange(frames) / frames
    y = np.zeros(frames)
    for n in range(1, n_max + 1):
        if shape == "square" and n % 2 == 0:
            continue
        y += np.sin(2 * np.pi * n * t) / n
    if shape not in ("saw", "square"):
        raise ValueError(f"unknown wave shape {shape!r}")
    return np.round(y / np.abs(y).max() * 0.5 * 32767).astype(np.int16)


@dataclass
class Bank:
    name: str
    waves: dict
    presets: list
    sequence: dict | None = None

    @classmethod
    def load(cls, name: str, banks_dir=None) -> Bank:
        """A bank from a `.toml` path, or a bare `name` resolved in `banks_dir` (the studio passes its own dir)."""
        p = Path(name)
        if not p.suffix:
            if banks_dir is None:
                raise RemoteError(f"bank {name!r}: give a .toml path, or a banks_dir to resolve the name in")
            p = Path(banks_dir) / f"{name}.toml"
        if not p.exists():
            have = ", ".join(sorted(x.stem for x in Path(banks_dir).glob("*.toml"))) if banks_dir else ""
            raise RemoteError(f"no E64 bank {name!r}" + (f" (have: {have})" if have else ""))
        d = tomllib.loads(p.read_text())
        return cls(d.get("name", p.stem.upper()), d.get("waves", {}), d.get("preset", []), d.get("sequence"))

    def samples(self):
        """[(number, name, data, loop)] in send order: each wave's roots, numbered from 1."""
        out, n = [], 1
        for wname, w in self.waves.items():
            for root, frames in ROOTS:
                data = wave(w.get("shape", wname), frames)
                out.append((n, f"{w.get('label', wname)[:12]} {root}", data, (0, frames - 1)))
                n += 1
        return out

    def sample_numbers(self) -> dict:
        nums, n = {}, 1
        for wname in self.waves:
            nums[wname] = list(range(n, n + len(ROOTS)))
            n += len(ROOTS)
        return nums


def set_name(e: E64, cmd: int, n: int, text: str) -> None:
    """Preset or sample name (cmd `eos.C_PRESET_NAME` / `C_SAMPLE_NAME`), checked with its request (cmd + 1), which
    answers in the same form."""
    text = text[:16].ljust(16)
    got = None
    for _ in range(3):
        e.send(e.editor(cmd, *u14(n), *text.encode("ascii", "replace")))
        e.send(e.editor(cmd + 1, *u14(n)))
        try:
            m = e.wait_for(lambda m: eos.is_editor(m, e.device, cmd) and (m[6] | m[7] << 7) == n)
        except RemoteError:
            continue
        got = m[8:-1].decode("ascii", "replace")
        if got.rstrip() == text.rstrip():
            return
    raise RemoteError(f"name {n}: set {text.rstrip()!r}, reads back {got!r}")


def select(e: E64, preset: int, voice: int | None = None, zone: int | None = None) -> None:
    e.set_checked(P_PRESET, preset)
    if voice is not None:
        e.set_checked(P_VOICE, voice)
    if zone is not None:
        e.set_checked(P_ZONE, zone)


def _get(e: E64, pid: int, tries: int = 3) -> int:
    for k in range(tries):
        try:
            return e.get(pid)
        except RemoteError:
            if k == tries - 1:
                raise


def copy_preset(e: E64, src: int, dst: int) -> None:
    """Preset Copy, confirmed: the copy's filter type and solo mode must read back as the source's."""
    select(e, src, voice=0)
    want = [_get(e, VOICE_PARAMS["filter_type"]), _get(e, VOICE_PARAMS["solo"])]
    for _ in range(3):
        send_command(e, eos.C_COPY_PRESET, *u14(src), *u14(dst), settle=1.0)
        select(e, dst, voice=0)
        if [_get(e, VOICE_PARAMS["filter_type"]), _get(e, VOICE_PARAMS["solo"])] == want:
            return
    raise RemoteError(f"Preset Copy P{src:03d} -> P{dst:03d} didn't take")


def send_command(e: E64, *body: int, settle: float = 0.3) -> None:
    """An editor command with no reply (new zone, copy, erase): send, give it time, then a read round trip so the
    E64's SysEx queue has drained before the next message."""
    e.send(e.editor(*body))
    time.sleep(settle)
    _get(e, P_PRESET)


def build_preset(e: E64, p: dict, samples: list[int], log=print) -> None:
    """Set up preset p['number'] (which must exist, with one voice of one zone) from the bank entry."""
    num = p["number"]
    select(e, num, voice=0)
    # zones: the voice starts with one; add the rest, then set each
    for _ in range(len(ROOTS) - 1):
        send_command(e, eos.C_NEW_ZONE, *u14(num), *u14(0))
    for z, ((root, _), (lo, hi), s) in enumerate(zip(ROOTS, KEY_SPLITS, samples)):
        select(e, num, voice=0, zone=z)
        for k, v in (("sample", s), ("root", root), ("fine", FINE), ("key_low", lo), ("key_high", hi)):
            e.set_checked(ZONE_PARAMS[k], v)
    select(e, num, voice=0)
    for k, v in p.get("voice", {}).items():
        v = SOLO[v] if k == "solo" and isinstance(v, str) else v
        e.set_checked(VOICE_PARAMS[k], v)
    for key, base in (("amp_env", AMP_ENV), ("filter_env", FILTER_ENV), ("aux_env", AUX_ENV)):
        env = p.get(key)
        if env:
            for i, seg in enumerate(SEGMENTS):
                if seg in env:
                    rate, level = env[seg]
                    e.set_checked(base + 2 * i, rate)
                    e.set_checked(base + 2 * i + 1, level)
    cords = p.get("cord", [])
    for k in range(CORDS):
        c = cords[k] if k < len(cords) else {"src": "off", "dst": "off", "amount": 0}
        e.set_checked(CORD0 + 3 * k, SOURCES[c["src"]])
        e.set_checked(CORD0 + 3 * k + 1, DESTS[c["dst"]])
        e.set_checked(CORD0 + 3 * k + 2, c.get("amount", 0))
    set_name(e, eos.C_PRESET_NAME, num, p.get("name", f"Preset {num}"))
    log(f"P{num:03d} {p.get('name', '')}: {len(ROOTS)} zones, samples {samples[0]}-{samples[-1]}, {len(cords)} cords")


def load(e: E64, bank: Bank, erase: bool = True, log=print) -> float:
    """Erase the RAM bank (as loading a bank from disk would), send the samples, build the presets. Returns seconds."""
    t0 = time.monotonic()
    try:                                       # leave any edit screen first (EXIT x3), so nothing on screen is stale
        e.open()
        for _ in range(3):
            e.key(K_EXIT)
        e.close()
    except RemoteError:
        pass                                   # cosmetic: carry on
    if erase:
        send_command(e, eos.C_ERASE_BANK, settle=3.0)
    exact_rate = monitor.ping(e) is not None              # 4.63: the rate goes into the header exactly
    for n, name, data, loop in bank.samples():
        secs = e.send_sample(n, data, RATE, loop)
        if exact_rate:
            monitor.set_rate(e, n, RATE)
        set_name(e, eos.C_SAMPLE_NAME, n, name)
        log(f"sample {n} {name}: {len(data)} frames in {secs:.1f}s")
    nums = bank.sample_numbers()
    presets = sorted(bank.presets, key=lambda p: p["number"])
    first = presets[0]
    if first["number"] != 0:
        raise RemoteError("a MIDI-loaded bank starts at P000 (the preset an erased bank keeps)")
    build_preset(e, first, nums[first["wave"]], log)
    for p in presets[1:]:
        copy_preset(e, 0, p["number"])                                   # copy P000, then change what differs
        select(e, p["number"], voice=0)
        for z, s in enumerate(nums[p["wave"]]):
            select(e, p["number"], voice=0, zone=z)
            e.set_checked(ZONE_PARAMS["sample"], s)
        select(e, p["number"], voice=0)
        rest = {k: v for k, v in p.items() if k not in ("number", "wave")}
        _apply_overrides(e, p["number"], rest, first)
        set_name(e, eos.C_PRESET_NAME, p["number"], p.get("name", f"Preset {p['number']}"))
        log(f"P{p['number']:03d} {p.get('name', '')}: copy of P000 with {p['wave']} samples")
    if bank.sequence:
        record_sequence(e, bank.sequence, log)
    return time.monotonic() - t0


# ---------------------------------------------------------------------------------------------- the sequence
# One pattern, recorded into sequence s000 in real time (nothing uploads a sequence over MIDI; a bank file on a disk
# could carry it as an E4s1 chunk). Steps are 16ths: a semitone offset from `base`, "a" = accent (velocity 127, else
# `velocity`), "s" = slide (held into the next note, which the voice's Fingered Glide turns into a glide; into the
# same note it's a tie); "." = rest. Bars of 16 steps, separated by "|" or just spaces.



def parse_pattern(text: str) -> list[tuple[int | None, bool, bool]]:
    steps = []
    for tok in text.replace("|", " ").split():
        if tok == ".":
            steps.append((None, False, False))
        else:
            steps.append((int(tok.rstrip("as")), "a" in tok, "s" in tok))
    if not steps or len(steps) % 16:
        raise RemoteError(f"a pattern is whole bars of 16 steps (got {len(steps)})")
    return steps


def pattern_events(steps, base: int, bpm: float, velocity: int = 90, gate: float = 0.5):
    """[(seconds, midi bytes)] for the pattern on channel 1, starting at 0."""
    step, out, held = 60 / bpm / 4, [], None
    for i, (off, acc, slide) in enumerate(steps):
        t = i * step
        if off is None:
            if held is not None:
                out.append((t, bytes([0x80, held, 0])))
                held = None
            continue
        n = base + off
        if held != n:
            out.append((t, bytes([0x90, n, 127 if acc else velocity])))
            if held is not None:
                out.append((t + 0.001, bytes([0x80, held, 0])))      # after the new note: a slide
        held = n
        if not slide:
            out.append((t + step * gate, bytes([0x80, n, 0])))
            held = None
    if held is not None:
        out.append((len(steps) * step - 0.005, bytes([0x80, held, 0])))
    return sorted(out, key=lambda x: x[0])


def _retry(fn, tries: int = 4, wait: float = 1.0):
    for k in range(tries):
        try:
            return fn()
        except RemoteError:
            if k == tries - 1:
                raise
            time.sleep(wait)


def record_sequence(e: E64, seq: dict, log=print) -> None:
    """Record the pattern into s000 track 1 and loop it: Sequence Input: Quantize Input Yes (1/16); the Loop Region
    dialog: On, bar 1 to bar 1 + bars (both through `seqclock`, which presses Inc and Dec only on a field the screen
    shows the cursor on); MMC Record Strobe, the notes, MMC Record Exit. The E64's own tempo (120 in a new bank) is
    used, so the notes are played at it. The key-by-key version was checked on the unit 11 Dec 2026; this one, of
    14 Dec, only against the test fake."""
    steps = parse_pattern(seq["pattern"])
    bars, bpm = len(steps) // 16, seq.get("tempo", 120)
    _retry(e.open)
    try:
        seqclock.quantize_input(e, True, log)
        seqclock.set_loop(e, bars, log)                                     # leaves the sequencer's page showing
        before = seqclock.read_screen(e)
        for attempt in range(3):                # the MMC goes through the same SysEx queue, so it can be lost
            e.send(bytes(eos.mmc(e.device, eos.MMC_RECORD)))
            t0 = time.monotonic() + 0.02
            for t, msg in pattern_events(steps, seq.get("base", 45), bpm, seq.get("velocity", 90)):
                d = t0 + t - time.monotonic()
                if d > 0:
                    time.sleep(d)
                e.port.send(msg)
            time.sleep(0.05)
            e.send(bytes(eos.mmc(e.device, eos.MMC_RECORD_EXIT)))
            time.sleep(0.3)
            e.send(bytes(eos.mmc(e.device, eos.MMC_STOP)))
            time.sleep(1.5)
            after = seqclock.read_screen(e)
            if before[10:20] != after[10:20]:                               # track 1's row changed
                break
        else:
            raise RemoteError("the sequence didn't record (track 1 still empty)")
    finally:
        e.close()
    log(f"sequence s000: {bars} bar{'s' if bars > 1 else ''} at {bpm} BPM recorded on track 1, looping")


def _apply_overrides(e: E64, num: int, p: dict, first: dict) -> None:
    """Voice settings, envelopes and cords a copied preset sets differently from P000."""
    for k, v in p.get("voice", {}).items():
        if first.get("voice", {}).get(k) != v:
            e.set_checked(VOICE_PARAMS[k], SOLO[v] if k == "solo" and isinstance(v, str) else v)
