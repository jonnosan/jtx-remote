"""Step `render`: transcribe the stems, cut the samples, simulate the SR-18 playing the song, write the upload set.

The SR-18 layout, so MUTE + an instrument mutes each part live:
  DRUM  kick (a stock sound), hat and clap (cut from the drums stem)
  BASS  every other hit (the 'other' and 'bass' stems together): onsets grouped by timbre and pitch, one sample per
        group, each sample on its own key of a custom sound (16 zones), one bass program per pattern, played mono
  PERC  the vocal phrases, one pad each (a phrase longer than max_seconds is split at its quietest point)

How the parts are found:
- Grid: the record's beats from grid.json, with a per-bar drift correction from the kick onsets.
- Kick: per bar from low-band onsets, on the nearest 16th, its velocity from its peak.
- Hat: a vote per 16-bar block and bar position in the 4-bar phrase.
- Clap: on 2 and 4 where the 1.2-4 kHz band says so.
- Hits: every onset in other+bass; hits in the first exact_bars bars keep their own sample, later ones join a
  group when the timbre cosine passes thr and the pitch-class cosine passes chroma_thr. A pattern needing more
  than `zones` samples is split into 4- then 2-bar patterns, and only then are its least-used samples swapped.

Simulation: every sample is converted to its upload form, mono 16-bit at a header rate that makes the record's
tempo play at the SR-18's tempo. It is played the way the SR-18 voices it: one-shots at that rate, the BASS hits
choking each other, and per-voice delays in ticks.
"""
import io
import json
import pathlib
import sys
from collections import Counter, defaultdict

import numpy as np

from . import grid as gridmod
from . import songfile

SR = 22050          # analysis rate
SR0 = 44100         # cutting rate
OUT_SR = 44100      # render rate
PARTS = ["drums", "bass", "other", "vocals"]


def _pcm16_roundtrip(y, sr):
    """y as a 16-bit WAV would hold it (normalised to 0.89 first)."""
    import soundfile as sf
    b = io.BytesIO()
    sf.write(b, y / (np.max(np.abs(y)) + 1e-9) * 0.89, sr, subtype="PCM_16", format="WAV")
    b.seek(0)
    return sf.read(b)[0]


def run(cfg, work: pathlib.Path, stock: pathlib.Path, only=None):
    import librosa
    import scipy.signal as ss
    import soundfile as sf

    stems = songfile.stems_dir(work)
    G = gridmod.load(work)
    out = work / "render"
    out.mkdir(exist_ok=True)
    BPM0, B1, NBARS, BPM = G["bpm"], G["beat0"], G["bars"], G["bpm_play"]
    BEAT0 = 60 / BPM0
    BAR0 = 4 * BEAT0
    BEAT = 60 / BPM
    BAR = 4 * BEAT
    HC = cfg["hits"]
    L = {k: librosa.load(stems / f"{k}.wav", sr=SR, mono=True)[0] for k in PARTS}

    def band(y, lo, hi):
        kind, wn = ("bp", [lo, hi]) if lo and hi else (("hp", lo) if lo else ("lp", hi))
        return ss.sosfiltfilt(ss.butter(4, wn, kind, fs=SR, output="sos"), y)

    def onset_env(y):
        e = librosa.onset.onset_strength(y=y, sr=SR, hop_length=64)
        return e, librosa.times_like(e, sr=SR, hop_length=64)

    # --- per-bar phase correction from kick onsets ---
    ek, tk = onset_env(band(L["drums"], None, 120))
    kon = librosa.onset.onset_detect(onset_envelope=ek, sr=SR, hop_length=64, units="time")
    corr = []
    for b in range(NBARS):
        beats = B1 + b * BAR0 + np.arange(4) * BEAT0
        d = [kon[np.argmin(abs(kon - t))] - t for t in beats if len(kon) and abs(kon[np.argmin(abs(kon - t))] - t) < 0.06]
        corr.append(float(np.median(d)) if d else (corr[-1] if corr else 0.0))

    def t_of(b, s):
        return B1 + b * BAR0 + s * BEAT0 / 4 + corr[b]   # b 0-based bar, s 0-based 16th

    def grid_pos(t):
        """A record time -> beats from bar 1 on the drift-corrected grid."""
        b = int(np.clip((t - B1) // BAR0, 0, NBARS - 1))
        while b > 0 and t < t_of(b, 0):
            b -= 1
        while b < NBARS - 1 and t >= t_of(b + 1, 0):
            b += 1
        nxt = t_of(b + 1, 0) if b + 1 < NBARS else t_of(b, 0) + BAR0
        return 4 * (b + (t - t_of(b, 0)) / (nxt - t_of(b, 0)))

    def step_strength(env, times, w=0.035):
        S = np.zeros((NBARS, 16))
        for b in range(NBARS):
            for s in range(16):
                t = t_of(b, s)
                m = (times >= t - w) & (times <= t + w)
                S[b, s] = env[m].max() if m.any() else 0
        return S

    def lvl(y, b):
        a = int(t_of(b, 0) * SR)
        return 20 * np.log10(np.sqrt(np.mean(y[a:a + int(BAR0 * SR)] ** 2)) + 1e-9)

    LV = {k: np.array([lvl(L[k], b) for b in range(NBARS)]) for k in L}

    def blocks():
        for b0 in range(0, NBARS, 16):
            for ph in range(4):
                yield b0, ph, [b for b in range(b0 + ph, min(b0 + 16, NBARS), 4)]

    def on_bars(k, bars):   # bars where the part plays (within 12 dB of its song median)
        med = np.median(LV[k][LV[k] > -60])
        return [b for b in bars if LV[k][b] > med - 12]

    # --- drums ---
    drum = {k: np.zeros((NBARS, 16)) for k in ["kick", "hat", "clap"]}
    Sd = {}
    for name, lo, hi in [("kick", None, 120), ("hat", 7000, None), ("clapband", 1200, 4000)]:
        e, t = onset_env(band(L["drums"], lo, hi))
        Sd[name] = step_strength(e, t)
    KLP = band(L["drums"], None, 120)
    BL = {"kick": np.array([lvl(KLP, b) for b in range(NBARS)]),
          "hat": np.array([lvl(band(L["drums"], 7000, None), b) for b in range(NBARS)])}

    def kick_transcribe():
        on = librosa.onset.onset_detect(y=KLP, sr=SR, hop_length=64, units="time", backtrack=False)
        pk = np.array([20 * np.log10(np.abs(KLP[int(t * SR):int((t + 0.05) * SR)]).max() + 1e-9) for t in on])
        med = np.median(pk[pk > pk.max() - 20])
        K = np.zeros((NBARS, 16))
        for t, p_ in zip(on, pk):
            if p_ < med - 14:
                continue
            q = grid_pos(t) * 4
            b, s_ = int(round(q)) // 16, int(round(q)) % 16
            if 0 <= b < NBARS and abs(q - round(q)) < 0.35:
                K[b, s_] = max(K[b, s_], min(1.0, 10 ** ((p_ - med) / 20)))
        return K

    KICK_BAR = kick_transcribe()
    for b0, ph, bars in blocks():
        pb = on_bars("drums", bars)
        for name in ["kick", "hat"]:   # a vote per block; the kick is then replaced per bar where the drums play
            pbi = [b for b in bars if BL[name][b] > np.median(BL[name]) - 12]
            if not pbi:
                continue
            m = Sd[name][pbi].mean(0)
            m = m / m.max()
            vote = float(cfg["drums"].get("hat_vote", 0.5)) if name == "hat" else 0.5
            for s in range(16):
                if m[s] >= vote:
                    for b in pbi:
                        drum[name][b, s] = min(1.0, m[s] * 10 ** ((BL[name][b] - np.median(BL[name][BL[name] > -60])) / 20))
        if not pb:
            continue
        for b in bars:
            drum["kick"][b] = KICK_BAR[b]
        c = Sd["clapband"][pb].mean(0)
        if c[4] > 1.25 * c[8]:            # a clap on 2 and 4 stands out over the kick-only beat 3
            for b in pb:
                drum["clap"][b, 4] = drum["clap"][b, 12] = 1.0
        for b in bars:
            if b not in pb:
                drum["clap"][b] = 0

    # --- groove (opt-in, [drums] groove = true): the record's hat feel ---
    # Timing: each hat onset's offset from its 16th on the drift-corrected grid, as a fraction of a 16th, median per
    # 16th-in-the-beat, relative to the on-beat 16th; in sequencer ticks (24 per 16th) so it holds at any tempo.
    # Velocity: each transcribed hat's peak in the hat band against the loud hats (95th percentile), not the onset
    # vote, so accents and ghost notes keep their levels. (Pump Up The Jam's intro: a late, accented downbeat hat
    # and a ghost on the 16th after it, 19 Dec 2026.)
    GROOVE = {k: [0, 0, 0, 0] for k in ["kick", "hat", "clap"]}
    GROOVE_SEC = {}                             # 4-bar section -> the hat's ticks there (overrides GROOVE["hat"])

    def gtick(voice, b, s_):
        voice = "hat" if voice in ("ohat", "hat2") else voice   # the open hat and hat2 play on the hats' feel
        if voice == "hat" and b // 4 in GROOVE_SEC:
            return GROOVE_SEC[b // 4][s_ % 4]
        return GROOVE[voice][s_ % 4]
    if cfg["drums"].get("groove"):
        HB = band(L["drums"], 7000, None)
        # timing from each transcribed hat's PEAK at full rate (44.1 kHz: the 7 kHz band keeps its top), within
        # +-40 ms of its 16th; onset times at the 22 kHz analysis rate understated an intro's push (19 Dec 2026)
        HF = librosa.load(stems / "drums.wav", sr=SR0, mono=True)[0]
        HF = ss.sosfiltfilt(ss.butter(4, 7000, "hp", fs=SR0, output="sos"), HF)
        offs = {}                          # (4-bar section, 16th in the beat) -> offsets in 16ths
        for b in range(NBARS):
            for s_ in range(16):
                if not drum["hat"][b, s_]:
                    continue
                t = t_of(b, s_)
                a = int((t - 0.04) * SR0)
                w = np.abs(HF[max(0, a):a + int(0.08 * SR0)])
                if len(w):
                    offs.setdefault((b // 4, s_ % 4), []).append((np.argmax(w) / SR0 - 0.04) / (BEAT0 / 4))

        def ticks(sel):
            med = [float(np.median(sel[k])) if len(sel[k]) else 0.0 for k in range(4)]
            return [int(round((med[k] - med[0]) * 24)) for k in range(4)]
        allk = {k: [x for (sec, k_), v in offs.items() if k_ == k for x in v] for k in range(4)}
        GROOVE["hat"] = ticks(allk) if cfg["drums"].get("groove_timing", True) else [0, 0, 0, 0]
        for sec in sorted({sec for sec, _ in offs}):    # a 4-bar section's own feel where it has enough hats
            sk = {k: offs.get((sec, k), []) for k in range(4)}
            if all(len(sk[k]) >= 8 for k in range(4)) and cfg["drums"].get("groove_timing", True):
                GROOVE_SEC[sec] = ticks(sk)
        amp = np.zeros((NBARS, 16))
        for b in range(NBARS):
            for s_ in range(16):
                t = t_of(b, s_)
                a = int(max(0, t - 0.035) * SR)
                amp[b, s_] = np.abs(HB[a:a + int(0.07 * SR)]).max()
        on_h = drum["hat"] > 0
        if on_h.any():
            ref = np.percentile(amp[on_h], 95) + 1e-12
            drum["hat"][on_h] = np.clip(amp[on_h] / ref, 0.05, 1.0)

    # --- full-rate stems, one-shots ---
    L_full = {k: librosa.load(stems / f"{k}.wav", sr=SR0, mono=True)[0] for k in PARTS}

    def norm(y):
        return y / (np.max(np.abs(y)) + 1e-9) * 0.89

    def hp(y, f, sr=SR0):
        return ss.sosfiltfilt(ss.butter(4, f, "hp", fs=sr, output="sos"), y)

    def trim_attack(y, sr=SR0, pre=0.001):
        """Start a one-shot at its own attack (a sample with pre-roll plays late on the pad)."""
        w = max(1, int(0.001 * sr))
        e = np.array([np.abs(y[i:i + w]).max() for i in range(0, len(y) - w, w)])
        k = int(np.argmax(e))
        j = k
        while j > 0 and e[j] > 0.1 * e[k]:
            j -= 1
        return y[max(0, j * w - int(pre * sr)):]

    def at_straight(bar, step):     # 1-based bar and step on the straight (uncorrected) grid
        return B1 + (bar - 1) * BAR0 + (step - 1) * BEAT0 / 4

    def cut(y, t0, dur, fade=0.02, pre=0.005):
        a = max(0, int((t0 - pre) * SR0))
        s = y[a:a + int(dur * SR0)].copy()
        f = int(fade * SR0)
        s[-f:] *= np.linspace(1, 0, f)
        s[:int(pre * SR0)] *= np.linspace(0, 1, int(pre * SR0))
        return s

    def pick_kick():
        """The stock kick closest to the record's: the record's template is the onset-aligned average of its
        strongest transcribed kicks (low-passed at 2 kHz, 300 ms); each stock kick (stock step, kicks/) is
        scored on its 1 ms envelope shape over the first 300 ms, in two bands (< 150 Hz, 150 Hz-2 kHz), and
        on where its low band peaks. A kick that peaks late against the record's sounds late or flams."""
        lp2 = ss.sosfiltfilt(ss.butter(4, 2000, "lp", fs=SR0, output="sos"), L_full["drums"])
        strong = sorted(((drum["kick"][b, s], b, s) for b in range(NBARS) for s in range(16) if drum["kick"][b, s]), reverse=True)[:40]
        segs = []
        for _, b, s in strong:
            a = int(t_of(b, s) * SR0) - int(0.02 * SR0)
            seg = lp2[a:a + int(0.35 * SR0)]
            k = int(np.argmax(np.abs(seg) > 0.2 * np.abs(seg).max()))
            segs.append(seg[k:k + int(0.3 * SR0)])
        n = min(len(x) for x in segs)
        tmpl = np.mean([x[:n] / (np.abs(x[:n]).max() + 1e-9) for x in segs], axis=0)

        def shape(y, sr):
            y = librosa.resample(y, orig_sr=sr, target_sr=SR0) if sr != SR0 else y
            k = int(np.argmax(np.abs(y) > 0.2 * np.abs(y).max()))
            y = np.pad(y[k:], (0, 300 * 44))[:300 * 44]
            lo = ss.sosfiltfilt(ss.butter(4, 150, "lp", fs=SR0, output="sos"), y)
            mid = ss.sosfiltfilt(ss.butter(4, [150, 2000], "bp", fs=SR0, output="sos"), y)
            el, em = (np.abs(x[:300 * 44]).reshape(300, 44).max(1) for x in (lo, mid))
            return el / (el.max() + 1e-9), em / (max(el.max(), 1e-9)), int(np.argmax(el))
        tl, tm, tp = shape(tmpl, SR0)
        best = None
        for f in sorted((stock / "kicks").glob("*.wav")):
            y, sr = sf.read(f, always_2d=True)
            yl, ym, yp = shape(y.mean(1), sr)
            score = float(np.abs(yl - tl).mean() + 0.5 * np.abs(ym - tm).mean() + abs(yp - tp) / 100)
            if best is None or score < best[0]:
                best = (score, f.stem, yp)
        if best is None:
            raise SystemExit("kick = auto needs the stock kicks: run the stock step with --dump first")
        (stock / best[1]).with_suffix(".wav").write_bytes((stock / "kicks" / f"{best[1]}.wav").read_bytes())
        print(f"kick: {best[1]} (score {best[0]:.3f}; its low band peaks at {best[2]} ms, the record's at {tp} ms)", file=sys.stderr)
        return best[1]

    KICK = cfg["drums"]["kick"]
    if KICK == "auto":
        KICK = pick_kick()
    kick, kr = sf.read(stock / f"{KICK}.wav", always_2d=True)
    kick = kick.mean(1)

    hc = cfg["drums"]["hat"]
    if hc == "auto":    # 16ths where the hat band is strong and the kick and clap bands are quiet
        sc = [(b, s) for b in range(NBARS) for s in range(16) if drum["hat"][b, s] and not drum["kick"][b, s]
              and not drum["clap"][b, s]]
        hat_steps = sc[:12]
    else:
        hat_steps = [(b - 1, s - 1) for b in hc["bars"] for s in hc["steps"]]
    _hh = []
    for b_, s_ in hat_steps:
        a_ = int(t_of(b_, s_) * SR0) - int(0.03 * SR0)
        seg = L_full["drums"][a_:a_ + int(0.2 * SR0)]
        e_ = np.abs(hp(seg, 3000))
        k_ = int(np.argmax(e_ > 0.3 * e_.max()))
        _hh.append(seg[max(0, k_ - int(0.002 * SR0)):][:int(0.12 * SR0)])
    _hh = [trim_attack(hp(x, 3000)) for x in _hh]

    def sharpness(x):   # rise over 3 ms to the peak, minus the peak's lateness: crisp and early
        e = 20 * np.log10(np.array([np.abs(x[i:i + 44]).max() for i in range(0, min(len(x), 2205) - 44, 44)]) + 1e-9)
        k = int(np.argmax(e))
        return (e[k] - e[max(0, k - 3)]) - 0.5 * k

    hat_y = norm(max(_hh, key=sharpness))
    hat_y[-int(0.01 * SR0):] *= np.linspace(1, 0, int(0.01 * SR0))

    # --- open hat (opt-in): [drums] open_hat = "Sound__sampleid" (a stock open hat, like the kick) ---
    # Per 4-bar section and 16th in the beat, the hat band 80 ms after each hat's peak against the peak: a closed
    # hat is gone (< -20 dB), an open one still rings. Positions whose median is above open_db move to the "ohat"
    # voice (DRUM pad 4). With choke (default on) the closed and open hat pads share an assign group, so the next
    # hat cuts the open one, as a hi-hat does; the render does the same. (Pump Up The Jam: the open hat on the
    # offbeat 16th through the main body, cut ~100 ms later; one closed-hat sample lost the house lift. 19 Dec 2026.)
    drum["ohat"] = np.zeros((NBARS, 16))
    OHAT, OPEN_SEC, ohat_x = cfg["drums"].get("open_hat"), {}, None
    if OHAT:
        # Per 4-bar section and 16th in the beat: the hat band's AVERAGED envelope after the hits' peaks, and the
        # time it takes to fall 20 dB. Averaging matters: in a dense hat band (shakers, a ringing open hat) single
        # quiet hits give no reliable decay. The position that rings longest in a section is open if it rings at
        # least open_ms; one per section (a 909's closed hat chokes its open hat, so a longer ring on the next 16th
        # is the open hat carrying on). (Pump Up The Jam, 19 Dec 2026: open on the offbeat in bars 13-16, 21-24,
        # 29-40, 49-56, 73-84; 40-90 ms elsewhere.)
        OPEN_MS = float(cfg["drums"].get("open_ms", 95))
        OPEN_STEPS = [int(x) - 1 for x in cfg["drums"].get("open_steps", [2, 3, 4])]   # 16ths in the beat, 1-based
        HO = hp(L_full["drums"], 7000)
        fl = SR0 // 1000
        for sec in range(0, NBARS // 4 + 1):
            t20 = {}
            for k in OPEN_STEPS:
                envs = []
                for b in range(sec * 4, min(sec * 4 + 4, NBARS)):
                    for bt in range(4):
                        s_ = bt * 4 + k
                        if not drum["hat"][b, s_]:
                            continue
                        a = max(0, int((t_of(b, s_) - 0.01) * SR0))
                        w = np.abs(HO[a:a + int(0.04 * SR0)])
                        if not len(w) or w.max() <= 0:
                            continue
                        p_ = a + int(np.argmax(w))
                        seg = np.abs(HO[p_:p_ + 150 * fl])
                        if len(seg) == 150 * fl:
                            e = seg.reshape(150, fl).max(1)
                            envs.append(e / (e[0] + 1e-12))
                if len(envs) >= 4:
                    m_ = np.convolve(np.mean(envs, 0), np.ones(10) / 10, mode="same")   # 10 ms smoothing
                    db = 20 * np.log10(m_ / (m_[:5].max() + 1e-12) + 1e-9)
                    t20[k] = 150
                    lo = 0.0
                    for i, v in enumerate(db):      # down to -20 dB, or (after 60 ms) a 6 dB rise: the next hit
                        lo = min(lo, v)
                        if v < -20 or (i > 60 and v > lo + 6):
                            t20[k] = i
                            break
            if t20:
                k = max(t20, key=t20.get)
                if t20[k] >= OPEN_MS:
                    OPEN_SEC[(sec, k)] = t20[k]
        for b in range(NBARS):
            for s_ in range(16):
                if drum["hat"][b, s_] and (b // 4, s_ % 4) in OPEN_SEC:
                    drum["ohat"][b, s_], drum["hat"][b, s_] = drum["hat"][b, s_], 0.0
        ox, osr = sf.read(stock / f"{OHAT}.wav", always_2d=True)
        ohat_x = (ox.mean(1), osr)
    CHOKE_HAT = bool(cfg["drums"].get("choke", True))

    # --- the hat band's sound from a bar on (opt-in, [drums] hat2 = {from_bar, sound = "Sound__sampleid"}): the
    # closed-hat events from that bar go to a stock sound on DRUM pad 5 (in the hats' choke group). Pump Up The Jam's
    # main body (bar 17 on) is a cabasa texture on every 16th, not the intro's hat: Cabasa2 scores 5-8 against the
    # record's averaged 16ths, the cut hat 23-24 (band balance 2-16 kHz + decay; 20 Dec 2026).
    drum["hat2"] = np.zeros((NBARS, 16))
    H2 = cfg["drums"].get("hat2") or {}
    hat2_x = None
    if H2.get("sound"):
        for b in range(int(H2.get("from_bar", 1)) - 1, NBARS):
            drum["hat2"][b], drum["hat"][b] = drum["hat"][b].copy(), 0.0
        hx2, hr2 = sf.read(stock / f"{H2['sound']}.wav", always_2d=True)
        hat2_x = (hx2.mean(1), hr2)

    # --- closed-hat ring per 4-bar section (opt-in, [drums] hat_ring = true): the record's offbeat closed hats' averaged,
    # 10 ms-smoothed ring (ms to -20 dB above 7 kHz, stopping at the next hit), written per pattern as
    # "hat_ring_ms" so the device builder can set the hat pad's decay. (Pump Up The Jam: 45-56 ms in the tight main
    # sections, 75-85 ms in the intro, against ~80-90 ms for the one cut sample. 20 Dec 2026.)
    HAT_RING = {}
    if cfg["drums"].get("hat_ring"):
        HR = hp(L_full["drums"], 7000)
        fr = SR0 // 1000
        for sec in range(0, NBARS // 4 + 1):
            envs = []
            for b in range(sec * 4, min(sec * 4 + 4, NBARS)):
                for s_ in range(2, 16, 4):      # the offbeat closed hats only: the downbeat rings on with the kick
                    if not drum["hat"][b, s_]:  # and shakers, and the 16th after an open hat is the open hat ringing
                        continue
                    a = max(0, int((t_of(b, s_) - 0.01) * SR0))
                    w = np.abs(HR[a:a + int(0.04 * SR0)])
                    if not len(w) or w.max() <= 0:
                        continue
                    p_ = a + int(np.argmax(w))
                    seg = np.abs(HR[p_:p_ + 150 * fr])
                    if len(seg) == 150 * fr:
                        e = seg.reshape(150, fr).max(1)
                        envs.append(e / (e[0] + 1e-12))
            if len(envs) >= 8:
                m_ = np.convolve(np.mean(envs, 0), np.ones(10) / 10, mode="same")
                db = 20 * np.log10(m_ / (m_[:5].max() + 1e-12) + 1e-9)
                HAT_RING[sec], lo = 150, 0.0
                for i, v in enumerate(db):
                    lo = min(lo, v)
                    if v < -20 or (i > 60 and v > lo + 6):
                        HAT_RING[sec] = i
                        break
    cc = cfg["drums"]["clap"]
    if cc == "auto":    # the clap with the least kick under it
        cand = [(b, s) for b in range(NBARS) for s in (4, 12) if drum["clap"][b, s]][:32]
        if cand:
            b_, s_ = min(cand, key=lambda x: drum["kick"][x[0], x[1]] * 10 + Sd["kick"][x[0], x[1]] / (Sd["kick"].max() + 1e-9))
            clap_src = (b_ + 1, s_ + 1)
        else:
            clap_src = None
    else:
        clap_src = (cc["bar"], cc["step"])
    clap_y = None
    if clap_src:
        raw = _pcm16_roundtrip(cut(L_full["drums"], at_straight(*clap_src) - 0.01, 0.35), SR0)
        clap_y = norm(trim_attack(hp(raw, 300)))

    # --- vocals: phrases gated from the vocal stem, a repeat of an earlier phrase reuses its sample ---
    VC = cfg["vocals"]
    vshare = np.mean(L["vocals"] ** 2) / (np.mean(sum(L.values()) ** 2) + 1e-12)
    use_vox = VC["enabled"] is True or (VC["enabled"] == "auto" and vshare > 0.01)
    voc, vox_parts = [], {}
    if use_vox:
        v = L_full["vocals"]
        h = int(0.02 * SR0)
        r = np.array([np.sqrt(np.mean(v[k:k + h] ** 2)) for k in range(0, len(v) - h, h)])
        on = 20 * np.log10(r + 1e-9) > VC["gate_db"]
        segs = []
        k = 0
        while k < len(on):
            if on[k]:
                j = k
                while j < len(on) and on[j]:
                    j += 1
                segs.append([k * 0.02, j * 0.02])
                k = j
            else:
                k += 1
        ph = []
        for s in segs:
            if ph and s[0] - ph[-1][1] < 0.25:
                ph[-1][1] = s[1]
            else:
                ph.append(s)
        ph = [p for p in ph if p[1] - p[0] >= 0.15]
        feats, vrows = [], []
        for i, (a, b) in enumerate(ph, 1):
            M = librosa.power_to_db(librosa.feature.melspectrogram(y=v[int(a * SR0):int(b * SR0)], sr=SR0, hop_length=512, n_mels=40))
            rep = ""
            for j, (Mj, dj) in enumerate(feats):
                if abs(dj - (b - a)) / (b - a) < 0.15:
                    n = min(M.shape[1], Mj.shape[1])
                    x, y = M[:, :n].flatten(), Mj[:, :n].flatten()
                    x, y = x - x.mean(), y - y.mean()
                    if x @ y / (np.linalg.norm(x) * np.linalg.norm(y) + 1e-9) > 0.8:
                        rep = f"V{j+1:02d}"
                        break
            feats.append((M, b - a))
            vrows.append((f"V{i:02d}", round(a, 3), round(b - a, 2), rep))
        for vid, start, dur, rep in vrows:
            voc.append((grid_pos(start), rep or vid, dur, vid))
        MAXLEN = VC["max_seconds"]

        def split_long(y):
            if len(y) <= MAXLEN * SR0:
                return [(0.0, y)]
            h = int(0.03 * SR0)
            e = np.array([np.sqrt(np.mean(y[i:i + h] ** 2)) for i in range(0, len(y) - h, h)])
            lo, hi = int(len(y) / 3 / h), int(min(len(y) * 2 / 3, MAXLEN * SR0) / h)
            k = (lo + int(np.argmin(e[lo:hi]))) * h
            return [(0.0, y[:k])] + [(k / SR0 + o2, p) for o2, p in split_long(y[k:])]

        for vid, start, dur, rep in vrows:
            if not rep:
                t0, d = start - 0.005, dur + 0.08
                y = L_full["vocals"][int(t0 * SR0):int((t0 + d) * SR0)].copy()
                f = int(0.01 * SR0)
                y[-f:] *= np.linspace(1, 0, f)
                vox_parts[vid] = split_long(norm(y))
    vgroups = defaultdict(list)
    for pos, sid, dur, vid in voc:
        vgroups[sid].append(vid)
    repeated_ids = {sid for sid, x in vgroups.items() if len(x) >= 3}

    # --- the BASS line: sampled hits from other + bass ---
    def decay_len(y, drop=30.0):
        e = np.array([np.abs(y[i:i + 441]).max() for i in range(0, max(1, len(y) - 440), 441)]) + 1e-9
        k = int(np.argmax(e))
        below = np.where(20 * np.log10(e[k:] / e[k]) < -drop)[0]
        return len(y) if not len(below) else max(int(0.05 * SR0), (k + below[0] + 1) * 441)

    THR, CHROMA_THR, ZCAP, PLEN = HC["thr"], HC["chroma_thr"], HC["zones"], 4 * HC["pattern_bars"]

    def hit_part(yy):
        e2 = librosa.onset.onset_strength(y=yy, sr=SR0, hop_length=128)
        ht = librosa.onset.onset_detect(onset_envelope=e2, sr=SR0, hop_length=128, units="time", backtrack=True)
        ht = ht[(ht >= B1 - BEAT0) & (ht < t_of(NBARS - 1, 0) + BAR0)]
        ht = ht[np.r_[True, np.diff(ht) > 0.04]]   # a double onset (< 40 ms) is one hit
        CQ = np.abs(librosa.cqt(yy, sr=SR0, hop_length=128, fmin=librosa.note_to_hz("C1"), n_bins=84))
        Tq = librosa.times_like(CQ, sr=SR0, hop_length=128)
        hs = []
        for i, t in enumerate(ht):
            a = int(t * SR0)
            lv = 20 * np.log10(np.sqrt(np.mean(yy[a:a + int(0.1 * SR0)] ** 2)) + 1e-9)
            if lv < HC["floor_db"]:
                continue
            gap = min((ht[i + 1] - t) if i + 1 < len(ht) else 2.0, 2.0)
            q = np.searchsorted(Tq, t)
            w = CQ[:, q + 1:q + 1 + int(0.15 * SR0 / 128)].mean(1)
            f = np.log1p(30 * w)
            f = f - f.mean()
            f /= np.linalg.norm(f) + 1e-9
            c = np.array([w[k::12].sum() for k in range(12)])
            c /= np.linalg.norm(c) + 1e-9
            hs.append({"t": t, "lvl": lv, "gap": gap, "f": f, "c": c})
        gs = []
        EXACT = 4 * float(HC["exact_bars"])
        for h in hs:
            if grid_pos(h["t"]) < EXACT:
                gs.append({"f": h["f"], "c": h["c"], "m": [h], "exact": True})
                h["g"] = len(gs) - 1
                continue
            ok = [g for g in range(len(gs)) if gs[g]["f"] @ h["f"] > THR and gs[g]["c"] @ h["c"] > CHROMA_THR]
            best = max(ok, key=lambda g: gs[g]["f"] @ h["f"], default=None)
            if best is not None:
                gs[best]["m"].append(h)
                h["g"] = best
            else:
                gs.append({"f": h["f"], "c": h["c"], "m": [h]})
                h["g"] = len(gs) - 1
        for g in gs:
            if g.get("exact"):
                rep = g["m"][0]
            elif len(g["m"]) > 2:
                def env(h):
                    a = int(h["t"] * SR0)
                    n = int(max(min(h["gap"], 0.6), 0.08) * SR0)
                    y = np.abs(yy[a:a + n])
                    fr = np.array([y[i:i + 441].max() for i in range(0, int(0.6 * SR0), 441)]) if len(y) >= int(0.6 * SR0) \
                        else np.pad(np.array([y[i:i + 441].max() for i in range(0, len(y) - 440, 441)]), (0, 60), constant_values=np.nan)[:60]
                    return 20 * np.log10(fr / (np.nanmax(fr) + 1e-9) + 1e-6)
                need = min(max(h["gap"] for h in g["m"]), 1.5)
                cand = [h for h in g["m"] if h["gap"] >= 0.8 * need] or [max(g["m"], key=lambda h: h["gap"])]
                E = np.array([env(h) for h in g["m"]])
                med = np.nanmedian(E, axis=0)
                d = [np.nanmean(np.abs(env(h) - med)) - 0.5 * h["lvl"] / 10 for h in cand]
                rep = cand[int(np.nanargmin(d))]
            else:
                rep = max(g["m"], key=lambda h: h["lvl"] + 20 * min(h["gap"], 1.5))
            a = int((rep["t"] - 0.003) * SR0)
            n = int(max(rep["gap"], 0.08) * SR0)
            y = yy[a:a + n].copy()
            y = y[:decay_len(y)]
            fd = min(int(0.01 * SR0), len(y))
            y[-fd:] *= np.linspace(1, 0, fd)
            g["y"] = y
            g["peak"] = np.max(np.abs(yy[a:a + n]))
        top = max(np.max(np.abs(g["y"])) for g in gs) + 1e-9      # one normalisation for the whole part
        for g in gs:
            g["y"] = g["y"] / top * 0.89
        for h in hs:
            h["pos"] = grid_pos(h["t"])

        def seg_hits(p0, n):   # the pickup before bar 1 belongs to the first pattern
            return [h for h in hs if p0 <= h["pos"] < p0 + n or (p0 == 0 and h["pos"] < 0)]
        segs = []
        for p0 in range(0, 4 * NBARS, PLEN):
            n = PLEN
            while n > 8 and any(len({h["g"] for h in seg_hits(q, n)}) > ZCAP for q in range(p0, p0 + PLEN, n)):
                n //= 2
            segs += [(q, min(n, 4 * NBARS - q)) for q in range(p0, min(p0 + PLEN, 4 * NBARS), n)]
        swapped = 0
        for p0, n in segs:
            ph_ = seg_hits(p0, n)
            while True:
                use = defaultdict(list)
                for h in ph_:
                    use[h["g"]].append(h)
                if len(use) <= ZCAP:
                    break
                drop = min(use, key=lambda g: (len(use[g]), max(x["lvl"] for x in use[g])))
                keep = [g for g in use if g != drop]
                for h in use[drop]:
                    def score(g):
                        sim = gs[g]["f"] @ h["f"] + 2 * (gs[g]["c"] @ h["c"])
                        return sim - (0.5 if len(gs[g]["y"]) / SR0 < 0.8 * min(h["gap"], 1.5) else 0)
                    h["g"] = max(keep, key=score)
                    swapped += 1
        for h in hs:
            a = int(h["t"] * SR0)
            pk = np.max(np.abs(yy[a:a + int(max(h["gap"], 0.08) * SR0)]))
            h["vel"] = float(np.clip(pk / gs[h["g"]]["peak"], 0.05, 1.0))
        return hs, gs, segs, swapped

    hits, groups, SEGS, swapped = hit_part(L_full["other"] + L_full["bass"])
    print(f"BASS keymaps: {len(SEGS)} patterns ({', '.join(f'{n//4}-bar x{c}' for n, c in sorted(Counter(n for _, n in SEGS).items(), reverse=True))}); "
          f"{len(groups)} samples; {swapped} of {len(hits)} hits moved to a kept sample", file=sys.stderr)

    # --- simulate and write each variant ---
    def to_upload(y, sr, rate):
        """The sample as stored: mono 16-bit at `rate`, which plays the record's tempo at the SR-18's."""
        nominal = rate * BPM0 / BPM
        z = librosa.resample(y, orig_sr=sr, target_sr=nominal) if abs(nominal - sr) > 1 else y
        return np.round(np.clip(z, -1, 1) * 32767).astype(np.int16), rate

    def hdr_rate(base):
        return int(round(base * BPM / BPM0))

    LEAD = cfg["play"]["lead_bars"] * BAR
    TICK = 60 / BPM / 96
    DELAY = cfg["delay_ticks"]

    def play(buf, x16, rate, t, gain=1.0, cut=None):
        y = x16.astype(np.float32) / 32767
        n_out = int(len(y) * OUT_SR / rate)
        if cut:
            n_out = min(n_out, int(cut * OUT_SR))
        if n_out <= 0:
            return
        z = np.interp(np.arange(n_out) * rate / OUT_SR, np.arange(len(y)), y)
        f = min(int(0.008 * OUT_SR), n_out)
        z[-f:] *= np.linspace(1, 0, f)
        a = int((t + LEAD) * OUT_SR)
        if a < 0:
            z = z[-a:]
            a = 0
        e = min(len(buf), a + len(z))
        buf[a:e] += gain * z[:e - a]

    def bandrms(y, sr, lo, hi):
        kind, wn = ("bp", [lo, hi]) if lo and hi else (("hp", lo) if lo else ("lp", hi))
        return np.sqrt(np.mean(ss.sosfiltfilt(ss.butter(4, wn, kind, fs=sr, output="sos"), y) ** 2))

    span = int((B1 + NBARS * BAR0) * SR0)
    parts_ref = {k: np.sqrt(np.mean(L_full[k][:span] ** 2)) for k in L_full}
    parts_ref["other"] = np.sqrt(np.mean((L_full["other"] + L_full["bass"])[:span] ** 2))
    R22 = hdr_rate(22050)
    hat16, _ = to_upload(hat_y, SR0, R22)
    ohat16 = np.round(np.clip(ohat_x[0], -1, 1) * 32767).astype(np.int16) if ohat_x is not None else None
    ohat_r = ohat_x[1] if ohat_x is not None else None
    hat2_16 = np.round(np.clip(hat2_x[0], -1, 1) * 32767).astype(np.int16) if hat2_x is not None else None
    hat2_r = hat2_x[1] if hat2_x is not None else None

    def hat_cut(b, s_):
        """With choke: seconds until the next closed or open hat, which cuts this open one (None: no cut)."""
        if not CHOKE_HAT:
            return None
        for n_ in range(b * 16 + s_ + 1, NBARS * 16):
            if drum["hat"][n_ // 16, n_ % 16] or drum["ohat"][n_ // 16, n_ % 16] or drum["hat2"][n_ // 16, n_ % 16]:
                return (n_ - (b * 16 + s_)) * BEAT / 4
        return None
    clap16 = to_upload(clap_y, SR0, R22)[0] if clap_y is not None else None
    kick16 = np.round(kick * 32767).astype(np.int16)
    og16 = [to_upload(g["y"], SR0, R22)[0] for g in groups]

    def calibrate():
        """Per-voice delays in ticks, measured: render every voice with none, find each one's lag behind the record
        (timing.lag), and delay the early ones to meet the latest. The stock kick's attack, a cut sample's pre-roll
        and the hits' onset backtrack all differ by song."""
        from . import timing
        total = int((NBARS * BAR + LEAD + 4) * OUT_SR)
        buf = {k: np.zeros(total, np.float32) for k in ["kick", "hat", "clap", "synth", "vocals"]}
        for b in range(NBARS):
            for s in range(16):
                t = b * BAR + s * BEAT / 4
                if drum["kick"][b, s]:
                    play(buf["kick"], kick16, kr, t, drum["kick"][b, s])
                if drum["hat"][b, s]:
                    play(buf["hat"], hat16, R22, t + gtick("hat", b, s) * TICK, drum["hat"][b, s])
                if drum["ohat"][b, s] and ohat16 is not None:
                    play(buf["hat"], ohat16, ohat_r, t + gtick("ohat", b, s) * TICK, drum["ohat"][b, s], cut=hat_cut(b, s))
                if drum["clap"][b, s] and clap16 is not None:
                    play(buf["clap"], clap16, R22, t, drum["clap"][b, s])
        for i, h in enumerate(hits):
            nxt = hits[i + 1]["pos"] if i + 1 < len(hits) else None
            play(buf["synth"], og16[h["g"]], R22, h["pos"] * BEAT, h["vel"], cut=(nxt - h["pos"]) * BEAT if nxt else None)
        for pos, sid, dur, vid in voc:
            for o2, piece in vox_parts[sid]:
                play(buf["vocals"], to_upload(piece, SR0, R22)[0], R22, pos * BEAT + o2 * BPM0 / BPM, 1.0)

        def bandf(y, sr, lo, hi):
            if not (lo or hi):
                return y
            kind, wn = ("bp", [lo, hi]) if lo and hi else (("hp", lo) if lo else ("lp", hi))
            return ss.sosfiltfilt(ss.butter(4, wn, kind, fs=sr, output="sos"), y)
        rec = {"kick": (L["drums"], None, 120), "hat": (L["drums"], 7000, None), "clap": (L["drums"], 1200, 4000),
               "synth": (L["other"] + L["bass"], None, None), "vocals": (L["vocals"], None, None)}
        rs = [B1 + b * BAR0 + corr[b] for b in range(NBARS)]
        ns = [LEAD + b * BAR for b in range(NBARS)]
        lags = {}
        for k, (y, lo, hi) in rec.items():
            if np.sqrt(np.mean(buf[k] ** 2)) < 1e-5:
                continue
            v = timing.lag(bandf(y, SR, lo, hi), SR, bandf(buf[k], OUT_SR, lo, hi), OUT_SR, rs, ns, BAR)
            if v is not None:
                lags[k] = v
        mx = max(lags.values())
        ticks = {k: int(round((mx - lags.get(k, mx)) / TICK)) for k in ["kick", "hat", "clap", "synth", "vocals"]}
        print("voice lags with no delay, ms: " + ", ".join(f"{k} {v*1000:+.0f}" for k, v in lags.items())
              + f"; delays set, ticks: {ticks}", file=sys.stderr)
        return ticks
    report = []
    if DELAY == "auto":
        DELAY = calibrate()
    variants = {k: v for k, v in cfg["variants"].items() if not only or k in only}
    for vname, V in variants.items():
        rate = hdr_rate(V["rate"])
        total = int((NBARS * BAR + LEAD + 4) * OUT_SR)
        T = {p: np.zeros(total, np.float32) for p in PARTS}
        DT = {k: np.zeros(total, np.float32) for k in ["kick", "hat", "clap", "ohat"]}
        vset = [x for x in voc if V["vocals"] == "all" or (V["vocals"] == "repeated" and x[1] in repeated_ids)]
        used_v = sorted({x[1] for x in vset})
        v16 = {k: [(o2, to_upload(p, SR0, rate)[0]) for o2, p in vox_parts[k]] for k in used_v}
        for b in range(NBARS):
            for s in range(16):
                t = b * BAR + s * BEAT / 4
                if drum["kick"][b, s]:
                    play(DT["kick"], kick16, kr, t + (DELAY["kick"] + gtick("kick", b, s)) * TICK, drum["kick"][b, s])
                if drum["hat"][b, s]:
                    rg = HAT_RING.get(b // 4)       # a tight section: the device shortens the pad (decay); so here
                    play(DT["hat"], hat16, R22, t + (DELAY["hat"] + gtick("hat", b, s)) * TICK, drum["hat"][b, s],
                         cut=(rg * 1.25 / 1000) if rg and rg < 75 else None)
                if drum["clap"][b, s] and clap16 is not None:
                    play(DT["clap"], clap16, R22, t + (DELAY["clap"] + gtick("clap", b, s)) * TICK, drum["clap"][b, s])
                if drum["ohat"][b, s] and ohat16 is not None:
                    play(DT["ohat"], ohat16, ohat_r, t + (DELAY["hat"] + gtick("ohat", b, s)) * TICK, drum["ohat"][b, s],
                         cut=hat_cut(b, s))
                if drum["hat2"][b, s] and hat2_16 is not None:
                    play(DT["ohat"], hat2_16, hat2_r, t + (DELAY["hat"] + gtick("ohat", b, s)) * TICK, drum["hat2"][b, s],
                         cut=hat_cut(b, s))
        DT["hat"] = DT["hat"] + DT.pop("ohat")    # one level match for the hat band: closed and open together
        dstem = L_full["drums"][:span]
        for k, lo, hi in [("kick", None, 120), ("hat", 7000, None), ("clap", 1200, 4000)]:
            r = bandrms(DT[k], OUT_SR, lo, hi)
            target = bandrms(dstem, SR0, lo, hi) * {"clap": 0.6}.get(k, 1.0)
            if r > 0:
                T["drums"] += DT[k] * target / r
        for i, h in enumerate(hits):   # one choke group: each hit cuts the previous one
            nxt = hits[i + 1]["pos"] if i + 1 < len(hits) else None
            play(T["other"], og16[h["g"]], R22, h["pos"] * BEAT + DELAY["synth"] * TICK, h["vel"],
                 cut=(nxt - h["pos"]) * BEAT if nxt else None)
        for pos, sid, dur, vid in sorted(vset):
            for o2, piece in v16[sid]:
                play(T["vocals"], piece, rate, pos * BEAT + o2 * BPM0 / BPM + DELAY["vocals"] * TICK, 1.0)
        for p in ["other", "vocals"]:   # level match each part to its stem (drums: per voice above)
            r = np.sqrt(np.mean(T[p] ** 2))
            if r > 0:
                T[p] *= parts_ref[p] / r
        mix = sum(T.values())
        mix *= 0.89 / np.max(np.abs(mix))
        sf.write(out / f"demo_{vname}.wav", mix, OUT_SR, subtype="PCM_16")
        for p_ in T:
            sf.write(out / f"part_{p_}_{vname}.wav", T[p_], OUT_SR, subtype="PCM_16")
        # the upload set
        up = out / f"upload_{vname}"
        up.mkdir(exist_ok=True)
        man = ["file\tline\tslot\trate\tframes\tbytes"]

        def put(name, line, slot, x, r):
            sf.write(up / f"{name}.wav", x, r, subtype="PCM_16")
            man.append(f"{name}.wav\t{line}\t{slot}\t{r}\t{len(x)}\t{12+2*len(x)}")
        put("hat", "DRUM", "pad 2", hat16, R22)
        if clap16 is not None:
            put("clap", "DRUM", "pad 3", clap16, R22)
        for gi, x in enumerate(og16):
            put(f"bass_{gi:03d}", "BASS", "keymap zone", x, R22)
        perc_pad = {}
        for k in used_v:
            for pi_, (_, x) in enumerate(v16[k]):
                put(f"vox_{k}_{pi_}", "PERC", "pad", x, rate)
        (up / "manifest.tsv").write_text("\n".join(man) + "\n")
        KEY0 = HC["key0"]
        km = ["pattern\tfirst_bar\tbars\tzone\tkey\troot\tlevel\tsample"]
        plan = {"song": cfg["source"]["title"], "credit": cfg["source"]["credit"], "bpm": BPM, "lead_bars": cfg["play"]["lead_bars"],
                "ticks_per_quarter": 96, "kick": KICK, "patterns": []}
        if OHAT:
            plan["ohat"] = {"sound": OHAT, "choke": CHOKE_HAT}     # DRUM pad 4; choke: pads 2 and 4 in GROUP1
        if H2.get("sound"):
            plan["hat2"] = {"sound": H2["sound"], "from_bar": int(H2.get("from_bar", 1))}   # DRUM pad 5, same group
        for pi_, (p0, n) in enumerate(SEGS):
            in_seg = [h for h in hits if p0 <= h["pos"] < p0 + n or (p0 == 0 and h["pos"] < 0)]
            gs_ = sorted({h["g"] for h in in_seg})
            keyof = {g: KEY0 + z for z, g in enumerate(gs_)}
            for z, g in enumerate(gs_):
                km.append(f"{pi_+1}\t{p0//4+1}\t{n//4}\t{z+1}\t{KEY0+z}\t{KEY0+z}\t99\tbass_{g:03d}.wav")
            b0, nb = p0 // 4, n // 4
            dr, bs, pc = [], [], []
            for b in range(b0, b0 + nb):
                for s in range(16):
                    tick = (b - b0) * 384 + s * 24
                    for pad, voice in [(0, "kick"), (1, "hat"), (2, "clap"), (3, "ohat"), (4, "hat2")]:
                        if drum[voice][b, s]:
                            t_ = min(max(0, tick + DELAY["hat" if voice in ("ohat", "hat2") else voice] + gtick(voice, b, s)), nb * 384 - 1)
                            dr.append([t_, pad, max(1, round(127 * drum[voice][b, s]))])
            for i, h in enumerate(hits):
                if h in in_seg:
                    nxt = hits[i + 1]["pos"] if i + 1 < len(hits) else h["pos"] + 4
                    # a hit just before the pattern's end can round (with its delay) past it: the unit refuses an
                    # event outside the pattern, so it is clamped to the last tick (at most 2 ticks early)
                    tick = min(max(0, round((h["pos"] - p0) * 96)) + DELAY["synth"], n * 96 - 1)
                    bs.append([tick, keyof[h["g"]], max(1, round(127 * h["vel"])), max(1, round((nxt - h["pos"]) * 96))])
            pads = sorted({sid for pos, sid, _, _ in vset if p0 <= pos < p0 + n})
            for pos, sid, dur, vid in sorted(vset):
                if p0 <= pos < p0 + n:
                    for pi2, (o2, _) in enumerate(v16[sid]):
                        pc.append([round((pos - p0) * 96 + o2 * BPM0 / BPM / (60 / BPM) * 96) + DELAY["vocals"],
                                   f"vox_{sid}_{pi2}.wav"])
            plan["patterns"].append({**({"hat_ring_ms": int(np.median([HAT_RING[x] for x in range(b0 // 4, (b0 + nb - 1) // 4 + 1) if x in HAT_RING]))}
                                        if any(x in HAT_RING for x in range(b0 // 4, (b0 + nb - 1) // 4 + 1)) else {}),
                                     "first_bar": b0 + 1, "bars": nb,
                                     "bass_keymap": [f"bass_{g:03d}.wav" for g in gs_],
                                     "drum_events": dr, "bass_events": bs, "perc_events": pc,
                                     "perc_pads": sorted({e[1] for e in pc})})
        (up / "keymaps.tsv").write_text("\n".join(km) + "\n")
        (up / "plan.json").write_text(json.dumps(plan) + "\n")
        vbytes = sum(len(p) * 2 + 12 for k in used_v for _, p in v16[k])
        ob = len(hat16) * 2 + 12 + (len(clap16) * 2 + 12 if clap16 is not None else 0) + sum(len(x) * 2 + 12 for x in og16)
        nsamp = sum(len(v16[k]) for k in used_v)
        maxperc = max((len(p["perc_pads"]) for p in plan["patterns"]), default=0)
        report.append(f"{vname}: {len(used_v)} vocal phrases in {nsamp} samples ({vbytes/1e6:.2f} MB at {rate} Hz); "
                      f"drums+BASS {len(og16)+2} samples ({ob/1e6:.2f} MB); total {(vbytes+ob)/1e6:.2f} MB; "
                      f"most PERC pads in a pattern {maxperc} (limit 12)")
    # --- report ---
    lines = [f"{cfg['source']['title']}: SR-18 simulation at {BPM} BPM (record {BPM0:.3f}), {NBARS} bars", ""] + report + [""]
    zs = [len({h["g"] for h in hits if p0 <= h["pos"] < p0 + n or (p0 == 0 and h["pos"] < 0)}) for p0, n in SEGS]
    lines.append(f"patterns: {len(SEGS)} ({' '.join(f'{p0//4+1}+{n//4}' for p0, n in SEGS)}); BASS zones max {max(zs)} (limit {ZCAP})")
    lines.append(f"events: kick {int((drum['kick'] > 0).sum())}, hat {int((drum['hat'] > 0).sum())}, clap {int((drum['clap'] > 0).sum())}, "
                 f"BASS hits {len(hits)} from {len(groups)} samples, vocal triggers {len(voc)}"
                 + ("" if use_vox else f" (vocals off: the vocal stem is {vshare*100:.1f}% of the mix)"))
    if cfg["drums"].get("groove"):
        lines.append(f"groove: hat ticks per 16th in the beat, song {GROOVE['hat']}, by 4-bar section "
                     f"{ {sec * 4 + 1: v for sec, v in GROOVE_SEC.items()} } (24 ticks = a 16th); hat velocity from "
                     f"loudness; hat_vote {cfg['drums'].get('hat_vote', 0.5)}")
    if OHAT:
        lines.append(f"open hat: stock {OHAT} on DRUM pad 4{' (choked by the next hat: pads 2 and 4 in GROUP1)' if CHOKE_HAT else ''}; "
                     f"{int((drum['ohat'] > 0).sum())} hats moved, from 4-bar sections:16ths "
                     f"{ {f'{sec * 4 + 1}:{k + 1}': v for (sec, k), v in sorted(OPEN_SEC.items())} } (ms to -20 dB, averaged)")
    lines.append(f"one-shots: kick {KICK} (stock); hat the crispest of {len(_hh)} hat hits; clap from bar/step {clap_src}")
    lines += ["", "bar-by-bar (16 steps: K kick, C clap, H hat; BASS hits in the bar):"]
    for b in range(NBARS):
        d = "".join("K" if drum["kick"][b, s] else ("C" if drum["clap"][b, s] else ("H" if drum["hat"][b, s] else "."))
                    for s in range(16))
        nh = sum(1 for h in hits if b * 4 <= h["pos"] < (b + 1) * 4)
        lines.append(f"{b+1:3d} {d}  hits {nh}")
    (out / "song.txt").write_text("\n".join(lines) + "\n")
    print("\n".join(lines[:8]))
    return out
