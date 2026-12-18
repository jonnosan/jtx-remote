"""Voice timing: how far a rendered voice sits behind the record, from envelope cross-correlation.

Each record bar starts on its own kick phase (the drift correction) and is compared with the same bar of the render.
The two are 1 ms envelopes, normalised, cross-correlated and summed over the bars; the lag at the peak is the result.
It does not depend on attack shape, unlike threshold onsets: a slow acoustic kick and a fast drum machine kick line up
by their energy.
"""
import numpy as np


def env_ms(y, sr):
    w = int(round(sr / 1000))
    z = np.abs(y)
    n = len(z) // w
    return z[:n * w].reshape(n, w).max(1)


def lag(rec, sr_rec, ren, sr_ren, bar_starts_rec, bar_starts_ren, bar_len, L=100):
    """Seconds the render is behind the record (positive = late). bar_starts_*: seconds; bar_len: the render's bar."""
    er, en = env_ms(rec, sr_rec), env_ms(ren, sr_ren)
    n = int(bar_len * 1000)
    acc = np.zeros(2 * L + 1)
    for a_s, c_s in zip(bar_starts_rec, bar_starts_ren):
        a, c = int(a_s * 1000), int(c_s * 1000)
        r, m = er[a:a + n], en[max(0, c - L):c + n + L]
        if c - L < 0 or len(r) < n or len(m) < n + 2 * L or r.max() < 1e-4 or m.max() < 1e-4:
            continue
        r = (r - r.mean()) / (r.std() + 1e-9)
        acc += [np.dot(r, (m[k:k + n] - m[k:k + n].mean()) / (m[k:k + n].std() + 1e-9)) for k in range(2 * L + 1)]
    return (int(np.argmax(acc)) - L) / 1000 if acc.any() else None
