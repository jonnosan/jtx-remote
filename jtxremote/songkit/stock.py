"""Step `stock`: the stock SR-18 sounds a song plays, as WAVs, from the owner's own sound-ROM dump.

A song names a stock sound as "Sound__sampleid", for example TekKik1__ac4f5f64: the sound's name and which of its
velocity layers to simulate with. Only those samples are written (WORK/stock/), so nothing else of the factory
ROM is copied out.
"""
import pathlib

import numpy as np

from ..devices.sr18_soundrom import DumpReader, SoundRom


KICK_WORDS = ("kik", "kick", "kk", "bd")


def needed(cfg, rom):
    """The named stock sounds (the kick, and the open hat if one is named); for kick = "auto", every kick-like
    sound's samples (into stock/kicks/)."""
    extra = [(cfg["drums"]["open_hat"], "")] if cfg["drums"].get("open_hat") else []
    extra += [((cfg["drums"].get("hat2") or {})["sound"], "")] if (cfg["drums"].get("hat2") or {}).get("sound") else []
    if cfg["drums"]["kick"] != "auto":
        return [(cfg["drums"]["kick"], "")] + extra
    return [(f"{s.name}__{sid}", "kicks") for s in rom.sounds() if any(w in s.name.lower() for w in KICK_WORDS)
            for sid in s.sample_ids] + extra


def run(cfg, work, dump_dir):
    import soundfile as sf
    rom = SoundRom(DumpReader(dump_dir).read)
    samples = {s.id: s for s in rom.samples()}
    out = pathlib.Path(work) / "stock"
    out.mkdir(parents=True, exist_ok=True)
    sounds = rom.sounds()
    want = needed(cfg, rom)
    for name, sub in want:
        sound, sid = name.split("__")
        if not any(s.name == sound and sid in s.sample_ids for s in sounds):
            raise SystemExit(f"{name}: no sound {sound} using sample {sid} in this ROM")
        s, pcm = rom.sample_pcm(samples[sid])
        (out / sub).mkdir(exist_ok=True)
        sf.write(out / sub / f"{name.replace('/', '_').replace(' ', '_')}.wav",
                 np.frombuffer(pcm, "<i2").reshape(-1, s.channels), s.rate, subtype="PCM_16")
    print(f"{len(want)} stock samples into {out}" + (" (kicks/: the candidates for kick = auto)" if want and want[0][1] else ""))
    return out
