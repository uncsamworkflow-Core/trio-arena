"""Invented prices for tests and for the demo. No real market is copied: coin names are only labels here."""
from __future__ import annotations

import numpy as np

MAJORS = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "AVAXUSDT", "LINKUSDT", "TRXUSDT", "DOTUSDT", "LTCUSDT", "BCHUSDT", "SUIUSDT"]


def walk(symbols, t0, days, step=900, seed=7):
    """-> {symbol: rows [t, o, h, l, c, v, qv, tbq]}. A common market factor, changing trends and volatility, volume bursts and shocks."""
    rng = np.random.default_rng(seed); n = days * 86400 // step; per = 86400 // step
    seg = lambda sd, mean: np.repeat(rng.normal(0, sd, n // mean + 1), mean)[:n]
    f_vol = .018 * np.exp(seg(.35, per * 12)); f = (seg(.006, per * 25) + f_vol / np.sqrt(1) * rng.standard_normal(n) * np.sqrt(per)) / per
    out = {}
    for j, s in enumerate(symbols):
        beta = 1.0 if j == 0 else rng.uniform(.6, 1.4); own = (.012 if j == 0 else rng.uniform(.02, .045)) * np.exp(seg(.45, per * 9))
        drift = seg(.004 if j == 0 else .012, per * 18)
        calm = np.repeat(rng.random(n // (per * 2) + 1) < .35, per * 2)[:n]
        own = np.where(calm, own * .35, own)
        r = beta * f + (drift + own * rng.standard_t(5, n) / np.sqrt(5 / 3) * np.sqrt(per)) / per
        burst = np.zeros(n); k = rng.choice(n, max(1, n // 700), replace=False); up = rng.random(len(k)) < .62
        size = rng.uniform(1.5, 6, len(k)) * own[k] / np.sqrt(per)
        for a, u, z in zip(k, up, size):
            m = int(rng.integers(2, 30)); d = np.arange(m); w = np.exp(-d / 4); e = min(n, a + m)
            r[a:e] += (1 if u else -1) * z * w[:e - a]; burst[a:e] += (1 if u else -1) * (6 + 10 * z / (own[a] / np.sqrt(per))) / 4 * w[:e - a]
        for a in rng.choice(n, max(1, days // 160), replace=False):                 # rare crashes and squeezes
            m = int(rng.integers(per // 2, per * 2)); e = min(n, a + m); r[a:e] += rng.choice([-1, -1, 1]) * rng.uniform(.18, .38) / m
        c = (100 if j else 50000) * np.exp(np.cumsum(r)) * (1 if j == 0 else 10 ** rng.uniform(-2, 1))
        o = np.r_[c[0] / np.exp(r[0]), c[:-1]]; w = np.abs(rng.normal(0, 1, (2, n))) * own / np.sqrt(per) * .6
        h, l = np.maximum(o, c) * (1 + w[0]), np.minimum(o, c) * (1 - w[1])
        base = 10 ** (rng.uniform(5.2, 6.6) if j else 7.6) * (1 + .4 * np.sin(np.arange(n) * 2 * np.pi / per))
        qv = base * np.exp(rng.normal(0, .35, n)) * (1 + np.abs(burst)) * np.where(calm, .5, 1)
        tb = np.clip(.5 + .06 * rng.standard_normal(n) + 1.2 * np.tanh(r / (own / np.sqrt(per)) / 3) * .15 + np.where(burst > 1, .2, np.where(burst < -1, -.2, 0)), .02, .98)
        dg = 6
        o, h, l, c = (np.array([float(f"{x:.{dg}g}") for x in a]) for a in (o, h, l, c))
        h, l = np.maximum(h, np.maximum(o, c)), np.minimum(l, np.minimum(o, c)); t = t0 + np.arange(n) * step
        out[s] = np.c_[t, o, h, l, c, qv / c, qv, qv * tb]
    return out
