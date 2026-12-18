"""Step `qa`: a variant's simulated render against the record (WORK/render/qa_<variant>.txt).

1. Per part and bar: log-mel cosine ('sim'), and an onset F-measure over onsets within 30 dB of the bar's peak.
   Each record bar is taken on its own kick phase.
2. Whole mix per 16th, on the first 8 bars and 4 bars from the middle: the level difference and the
   pitch-class cosine. The render's cells are offset by its measured lag behind the record, which carries the
   per-voice tick delays and the MP3 decoder delay. A cell is flagged under 0.9, or when the level is more than
   6 dB off.
3. Drum timing: each voice's lag behind the record, from an envelope cross-correlation (kick, clap, hat, the BASS
   hits, vocals). The spread between voices is what the ear hears as flams. Also the kick pattern per bar,
   record against render.
"""
import json

import numpy as np

SR = 22050


def run(cfg, work, variant=None):
    import librosa
    import scipy.signal as ss
    from . import grid as gridmod, songfile

    G = gridmod.load(work)
    stems = songfile.stems_dir(work)
    rdir = work / "render"
    variant = variant or next(iter(cfg["variants"]))
    B1, BEAT0, NB = G["beat0"], 60 / G["bpm"], G["bars"]
    BAR0 = 4 * BEAT0
    BEAT = 60 / G["bpm_play"]
    BAR = 4 * BEAT
    LEAD = cfg["play"]["lead_bars"] * BAR
    out = []

    def say(s=""):
        out.append(s)
        print(s)

    def band(y, lo, hi):
        kind, wn = ("bp", [lo, hi]) if lo and hi else (("hp", lo) if lo else ("lp", hi))
        return ss.sosfiltfilt(ss.butter(4, wn, kind, fs=SR, output="sos"), y)
    load = lambda p: librosa.load(p, sr=SR, mono=True)[0]
    d = load(stems / "drums.wav")
    kon = librosa.onset.onset_detect(onset_envelope=librosa.onset.onset_strength(y=band(d, None, 120), sr=SR, hop_length=64),
                                     sr=SR, hop_length=64, units="time")
    corr = []
    for b in range(NB):
        dd = [kon[np.argmin(abs(kon - t))] - t for t in B1 + b * BAR0 + np.arange(4) * BEAT0 if abs(kon[np.argmin(abs(kon - t))] - t) < 0.06]
        corr.append(float(np.median(dd)) if dd else (corr[-1] if corr else 0.0))

    # 1. per part and bar
    def mel(y):
        return librosa.power_to_db(librosa.feature.melspectrogram(y=y, sr=SR, n_fft=1024, hop_length=128, n_mels=64) + 1e-10)

    def fit(M, n=64):
        return np.array([np.interp(np.linspace(0, M.shape[1] - 1, n), np.arange(M.shape[1]), r) for r in M])

    def onsets(y):
        o = librosa.onset.onset_detect(y=y, sr=SR, hop_length=128, units="time", backtrack=False)
        r = librosa.feature.rms(y=y, frame_length=441, hop_length=128)[0]
        pk = r.max() + 1e-9
        return np.array([t for t in o if r[min(len(r) - 1, int(t * SR / 128) + 2):int(t * SR / 128) + 6].max(initial=0) > pk * 10 ** (-30 / 20)])
    # the render's overall lag behind the record (tick delays, MP3 decoder delay): every comparison is offset by it
    mp3 = next((work / "origin").glob("*.mp3"))
    st = load(mp3)
    rd = load(rdir / f"demo_{variant}.wav")
    n_ = int((B1 + NB * BAR0) * SR)
    st = st / np.sqrt(np.mean(st[:n_] ** 2))
    rd = rd / np.sqrt(np.mean(rd[int(LEAD * SR):int(LEAD * SR) + n_] ** 2))

    def envms(y):
        z = np.abs(y)
        n = len(z) // 22
        return z[:n * 22].reshape(n, 22).max(1)

    def lag(er, en, bars, L=100):
        acc = np.zeros(2 * L + 1)
        for b in bars:
            a = int((B1 + b * BAR0 + corr[b]) * 1000)
            c = int((LEAD + b * BAR) * 1000)
            n = int(BAR * 1000)
            r, m = er[a:a + n], en[c - L:c + n + L]
            if len(r) < n or len(m) < n + 2 * L or r.max() < 1e-4 or m.max() < 1e-4:
                continue
            r = (r - r.mean()) / (r.std() + 1e-9)
            acc += [np.dot(r, (m[k:k + n] - m[k:k + n].mean()) / (m[k:k + n].std() + 1e-9)) for k in range(2 * L + 1)]
        return (int(np.argmax(acc)) - L) / 1000
    LAG = lag(envms(st), envms(rd), range(NB))
    PLAG = lag(envms(sum(load(stems / f"{k}.wav") for k in ["drums", "bass", "other", "vocals"])), envms(rd), range(NB))

    src = {"drums": d, "other": load(stems / "other.wav") + load(stems / "bass.wav"), "vocals": load(stems / "vocals.wav")}
    rnd = {p: load(rdir / f"part_{p}_{variant}.wav") for p in src}
    summary = {}
    for part in src:
        st_, rd_ = src[part], rnd[part]
        if np.sqrt(np.mean(rd_ ** 2)) < 1e-5:
            say(f"{part:7s} not in this variant")
            continue
        rows = []
        for b in range(NB):
            a0, a1 = B1 + b * BAR0 + corr[b], B1 + (b + 1) * BAR0 + (corr[b + 1] if b + 1 < NB else corr[b])
            x = st_[int(a0 * SR):int(a1 * SR)]
            y = rd_[int((b * BAR + LEAD + PLAG) * SR):int(((b + 1) * BAR + LEAD + PLAG) * SR)]
            lx = 20 * np.log10(np.sqrt(np.mean(x ** 2)) + 1e-9)
            ly = 20 * np.log10(np.sqrt(np.mean(y ** 2)) + 1e-9)
            if lx < -45 and ly < -45:
                continue
            X, Y = fit(mel(x)), fit(mel(y))
            X, Y = np.maximum(X, X.max() - 60), np.maximum(Y, Y.max() - 60)
            X, Y = X - X.mean(), Y - Y.mean()
            sim = float((X * Y).sum() / (np.linalg.norm(X) * np.linalg.norm(Y) + 1e-9))
            ox, oy = onsets(x) / (a1 - a0), onsets(y) / BAR
            m = sum(1 for o in ox if len(oy) and np.min(abs(oy - o)) < 0.035 / BAR0)
            rows.append((b, sim, 2 * m / (len(ox) + len(oy)) if len(ox) + len(oy) else 1.0))
        if not rows:
            say(f"{part:7s} silent in record and render")
            continue
        summary[part] = (float(np.mean([r[1] for r in rows])), float(np.mean([r[2] for r in rows])))
        say(f"{part:7s} mean sim {summary[part][0]:.2f}, mean onset F {summary[part][1]:.2f}; worst bars: "
            + ", ".join(f"{r[0]+1}({r[1]:.2f}/{r[2]:.2f})" for r in sorted(rows, key=lambda r: r[1])[:8]))

    def cells(y, t0, step):
        C = librosa.feature.chroma_cqt(y=y[int(t0 * SR):int((t0 + 16 * step) * SR)], sr=SR, hop_length=128)
        r = librosa.feature.rms(y=y[int(t0 * SR):int((t0 + 16 * step) * SR)], hop_length=128)[0]
        res = []
        for s in range(16):
            a, b = int(s * step * SR / 128), int((s + 1) * step * SR / 128)
            c = C[:, a:b].mean(1)
            res.append((20 * np.log10(r[a:b].mean() + 1e-9), c / (np.linalg.norm(c) + 1e-9)))
        return res
    mid = max(9, NB // 2 - (NB // 2) % 4 + 1)
    say(f"\nmix per 16th (render offset by its lag {LAG*1000:+.0f} ms against the MP3, {PLAG*1000:+.0f} against the stems): level diff dB / pitch cosine; '.' = under 30 dB of the bar's peak")
    bad = n = 0
    for bar in list(range(1, min(9, NB + 1))) + list(range(mid, min(mid + 4, NB + 1))):
        S_ = cells(st, B1 + (bar - 1) * BAR0 + corr[bar - 1], BAR0 / 16)
        R_ = cells(rd, (bar - 1) * BAR + LEAD + LAG, BAR / 16)
        pk = max(x[0] for x in S_)
        line = []
        for (ls, cs), (lr, cr) in zip(S_, R_):
            if ls < pk - 30:
                line.append("    .    ")
                continue
            cos = float(cs @ cr)
            dl = lr - ls
            n += 1
            flag = cos < 0.9 or abs(dl) > 6
            bad += flag
            line.append(f"{dl:+3.0f}/{cos:.2f}" + ("*" if flag else " "))
        say(f"{bar:3d} " + " ".join(line))
    say(f"steps flagged: {bad} of {n}")

    # 3. timing
    rdd = rnd["drums"]
    vo = {}
    for nm, y_r, y_n, lo, hi in [("kick", d, rdd, None, 120), ("clap", d, rdd, 1200, 4000), ("hat", d, rdd, 7000, None),
                                 ("BASS hits", src["other"], rnd["other"], None, None), ("vocals", src["vocals"], rnd["vocals"], None, None)]:
        if np.sqrt(np.mean(y_n ** 2)) < 1e-4:
            continue
        a, b = (band(y_r, lo, hi), band(y_n, lo, hi)) if (lo or hi) else (y_r, y_n)
        vo[nm] = round(lag(envms(a), envms(b), range(NB), 45) * 1000)
    say(f"\nvoice lag behind the record, ms: " + ", ".join(f"{k} {v:+d}" for k, v in vo.items())
        + f" | spread {max(vo.values()) - min(vo.values())} ms")
    plan = json.loads((rdir / f"upload_{variant}" / "plan.json").read_text())
    zr = band(d, None, 120)
    onr = librosa.onset.onset_detect(y=zr, sr=SR, hop_length=64, units="time")
    pk = np.array([20 * np.log10(np.abs(zr[int(t * SR):int((t + 0.05) * SR)]).max() + 1e-9) for t in onr])
    med = np.median(pk[pk > pk.max() - 20])
    KR = [set() for _ in range(NB)]
    for t, p_ in zip(onr, pk):
        if p_ < med - 14:
            continue
        q = (t - B1) / BEAT0 * 4
        b = int(q // 16)
        if 0 <= b < NB:
            q -= corr[b] / BEAT0 * 4
            if abs(q - round(q)) < 0.35 and int(round(q)) // 16 < NB:
                KR[int(round(q)) // 16].add(int(round(q)) % 16 + 1)
    KN = [set() for _ in range(NB)]
    for p in plan["patterns"]:
        for tick, pad, vel in p["drum_events"]:
            if pad == 0:
                b = p["first_bar"] - 1 + tick // 384
                KN[b].add((tick % 384) // 24 + 1)
    badk = [b for b in range(NB) if KR[b] != KN[b]]
    say(f"kick pattern: {NB - len(badk)} of {NB} bars match the record"
        + (": differs in bars " + " ".join(str(b + 1) for b in badk[:20]) if badk else ""))
    (rdir / f"qa_{variant}.txt").write_text("\n".join(out) + "\n")
    return {"parts": summary, "mix_flagged": (bad, n), "lags": vo, "kick_bars_match": NB - len(badk)}
