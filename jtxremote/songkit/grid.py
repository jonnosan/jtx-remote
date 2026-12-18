"""Step `grid`: the record's tempo and bar grid, measured from the kick in the drums stem (WORK/grid.json).

1. Kick onsets: the drums stem low-passed at 120 Hz.
2. Tempo: a straight-line fit of the onsets to beat numbers, from the song file's bpm_hint, refined three times.
3. Downbeat: which of the 4 beat phases is beat 1. It is the phase where the kick and bass onsets are strongest,
   because a bar's first beat is usually its heaviest. The song file can set it.
4. beat0: the first downbeat at or after 0 s. bars: up to where the mix fades under 30 dB of its median bar.

Every value can be pinned in the song file's [grid]. A per-bar drift correction is measured again at render time
from the same kick onsets (render.corrections).
"""
import json

import numpy as np

SR = 22050


def _lp(y, f=120):
    import scipy.signal as ss
    return ss.sosfiltfilt(ss.butter(4, f, "lp", fs=SR, output="sos"), y)


def kick_onsets(drums):
    import librosa
    env = librosa.onset.onset_strength(y=_lp(drums), sr=SR, hop_length=64)
    return librosa.onset.onset_detect(onset_envelope=env, sr=SR, hop_length=64, units="time", backtrack=False)


def _coherence(on, beat):
    z = np.exp(2j * np.pi * on / beat).mean()
    return abs(z), np.angle(z)


def fit_tempo(on, bpm_hint):
    """(seconds per beat, time of beat 0, residual sd s). A phase-coherence search over tempo (within 8 % of the
    hint, coarse then fine) finds the beat whose grid the most kicks fall on; a straight-line fit through the kicks
    within a quarter beat of that grid then refines it. Rounding gaps to beat numbers drifts over a long song."""
    best = None
    for lo, hi, step in [(0.92, 1.08, 0.0005), (-0.0006, 0.0006, 0.00001)]:
        base = bpm_hint if best is None else best
        rng = np.arange(base * lo, base * hi, base * step) if best is None else np.arange(base + base * lo, base + base * hi, base * step)
        scores = [_coherence(on, 60.0 / b)[0] for b in rng]
        best = float(rng[int(np.argmax(scores))])
    beat = 60.0 / best
    icpt = _coherence(on, beat)[1] / (2 * np.pi) * beat
    k = np.round((on - icpt) / beat).astype(int)
    keep = np.abs(on - (icpt + beat * k)) < 0.25 * beat      # off-beat kicks do not pull the fit
    slope, icpt = np.polyfit(k[keep], on[keep], 1)
    res = on[keep] - (icpt + slope * k[keep])
    return float(slope), float(icpt), float(res.std())


def downbeat(drums, bass, beat, icpt, dur):
    import librosa
    y = _lp(drums) + _lp(bass, 300)
    env = librosa.onset.onset_strength(y=y, sr=SR, hop_length=256)
    t = librosa.times_like(env, sr=SR, hop_length=256)
    nb = int((dur - icpt) / beat)
    score = np.zeros(4)
    for i in range(max(0, nb)):
        bt = icpt + i * beat
        m = (t >= bt - 0.03) & (t <= bt + 0.03)
        if m.any():
            score[i % 4] += env[m].max()
    return int(np.argmax(score)), score


def bar_count(mix, beat0, bar):
    lv = []
    b = 0
    while beat0 + (b + 1) * bar <= len(mix) / SR:
        seg = mix[int((beat0 + b * bar) * SR):int((beat0 + (b + 1) * bar) * SR)]
        lv.append(20 * np.log10(np.sqrt(np.mean(seg ** 2)) + 1e-9))
        b += 1
    lv = np.array(lv)
    med = np.median(lv)
    n = len(lv)
    while n > 1 and lv[n - 1] < med - 30:
        n -= 1
    return n


def measure(cfg, stems):
    import librosa
    L = {k: librosa.load(stems / f"{k}.wav", sr=SR, mono=True)[0] for k in ["drums", "bass", "other", "vocals"]}
    g = cfg["grid"]
    on = kick_onsets(L["drums"])
    beat, icpt, sd = fit_tempo(on, cfg["source"]["bpm_hint"])
    if g["bpm"]:
        beat = 60.0 / g["bpm"]
    db, score = downbeat(L["drums"], L["bass"], beat, icpt, len(L["drums"]) / SR)
    if g["downbeat"] is not None:
        db = int(g["downbeat"])
    first = icpt + db * beat
    first -= np.floor(first / (4 * beat)) * 4 * beat                # the earliest downbeat at or after 0 s
    beat0 = float(g["beat0"]) if g["beat0"] is not None else float(first)
    mix = sum(L.values())
    bars = int(g["bars"]) if g["bars"] else bar_count(mix, beat0, 4 * beat)
    bpm_play = cfg["play"]["bpm"] or round(60.0 / beat)
    return {"bpm": 60.0 / beat, "beat0": beat0, "bars": bars, "bpm_play": bpm_play,
            "measured": {"bpm": 60.0 / beat if not g["bpm"] else None, "fit_beat0": first, "residual_ms": sd * 1000,
                         "kicks": int(len(on)), "downbeat_scores": [round(float(x), 2) for x in score],
                         "downbeat": db}}


def run(cfg, work, stems):
    g = measure(cfg, stems)
    (work / "grid.json").write_text(json.dumps(g, indent=1) + "\n")
    m = g["measured"]
    print(f"record {g['bpm']:.3f} BPM (fit residual {m['residual_ms']:.1f} ms over {m['kicks']} kick onsets), "
          f"first downbeat {g['beat0']:.4f} s (phase {m['downbeat']}, scores {m['downbeat_scores']}), "
          f"{g['bars']} bars; SR-18 plays at {g['bpm_play']} BPM")
    return g


def load(work):
    return json.loads((work / "grid.json").read_text())
