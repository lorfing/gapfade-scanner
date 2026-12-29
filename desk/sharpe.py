"""How sure can we be of a track record? The Probabilistic and the Deflated Sharpe Ratio (Bailey and Lopez de Prado, 2012 and 2014).

The Sharpe ratio is the average gain divided by how much the gains swing. Two strategies with the same number of trades do not deserve
the same trust: one with rare, violent losses needs a far longer record. So:
- `psr`: the chance in % that the true Sharpe ratio is above zero, given the length of the record, its lopsidedness and its extremes
- `need`: how many weeks of record it takes, at this quality, to be 95% sure (their minimum track record length)
- `deflated`: the same chance when the best of `tries` worthless ideas is the yardstick instead of zero

One observation is a week (or the holding time, if longer) of the whole account, quiet weeks included, because trades of the same
days win and lose together. The papers take the spread of Sharpe ratios over all tries; we keep no list of 600,000 of them, so the spread a
worthless idea would show in a record of this length is used instead. Our tries also resemble each other, which makes `deflated` strict.

One change to the papers: their correction also makes us MORE sure of an idea with rare, big wins. In 20,000 simulated worthless records that passed
up to 6% instead of 5%, and against many tries it blows up. So here the correction only ever takes certainty away (Dec 27)."""
from math import exp, sqrt
from statistics import NormalDist

import numpy as np

N, SURE, EULER = NormalDist(), 0.95, 0.5772156649
VERSION = 2                 # a new number here makes `run.rescore` measure every idea again


def weeks(df, hold, col="net"):
    """Gains of the whole account per block of days, first trade to last, weeks without a trade as zero."""
    if df.empty:
        return np.zeros(0)
    b = (df.t // max(5, hold)).to_numpy()
    return np.bincount(b - b.min(), (df[col] * df.w).to_numpy("float64"))


def shape(r):
    """(Sharpe ratio per block, blocks, the correction for lopsided and extreme gains) or None when nothing can be said."""
    if len(r) < 10 or r.std() < 1e-12:
        return None
    z = (r - r.mean()) / r.std()
    sr = r.mean() / r.std(ddof=1)
    return sr, len(r), sqrt(max(1 - (z ** 3).mean() * sr + ((z ** 4).mean() - 1) / 4 * sr ** 2, 1.0))


def best_of(tries):
    """How many standard errors the luckiest of so many worthless ideas is expected to show."""
    n = max(tries, 2)
    return (1 - EULER) * N.inv_cdf(1 - 1 / n) + EULER * N.inv_cdf(1 - 1 / (n * exp(1)))


def psr(r, against=0.0):
    """Chance in % that the true Sharpe ratio per block is above `against`."""
    s = shape(r)
    return None if s is None else 100 * N.cdf((s[0] - against) * sqrt(s[1] - 1) / s[2])


def deflated(r, tries):
    return psr(r, best_of(tries) / sqrt(len(r) - 1)) if len(r) > 1 else None


def need(r):
    """Blocks of record it takes to be 95% sure at this quality. None when it does not even make money."""
    s = shape(r)
    return None if s is None or s[0] <= 0 else int(np.ceil(1 + (s[2] * N.inv_cdf(SURE) / s[0]) ** 2))


def tries_ok(r):
    """After how many tries this record would still be 95% sure. 0 = not even as the only idea ever tried."""
    s = shape(r)
    if s is None:
        return 0
    room = s[0] * sqrt(s[1] - 1) - N.inv_cdf(SURE) * s[2]
    if room < 0:
        return 0
    lo, hi = 0.0, 12.0                              # powers of ten
    for _ in range(40):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if best_of(10 ** mid) <= room else (lo, mid)
    return max(int(10 ** lo), 1)


def weaker(df, hold):
    """The record of the money made or of the lead on the market, whichever is less sure: riding a rising market is no skill."""
    both = [weeks(df, hold, c) for c in ("net", "edge")]
    if any(shape(r) is None for r in both):
        return None
    return min(both, key=psr)


def summary(df, hold):
    """What the bench keeps with every test."""
    r = weaker(df, hold) if len(df) else None
    if r is None:
        return dict(sharpe=None, psr=None, record=0, need=None, need_trades=None, tries_ok=0, sure=VERSION)
    n, yrs = need(r), max((df.date.max() - df.date.min()).days / 365.25, 0.25)
    return dict(sharpe=round(float(shape(r)[0] * sqrt(len(r) / yrs)), 2), psr=round(psr(r), 1), record=len(r), need=n,
                need_trades=None if n is None else int(np.ceil(n * len(df) / len(r))), tries_ok=tries_ok(r), sure=VERSION)


def selftest():
    # a normal record: mean 0.1, spread 1, 101 weeks. By hand 0.1 x 10 / sqrt(1 + 0.5 x 0.01) = 0.9975, so 84.07%
    x = np.array([N.inv_cdf((i + 0.5) / 100_001) for i in range(100_001)])
    q = x[::1000][:101]
    q = (q - q.mean()) / q.std(ddof=1) + 0.1
    skew, kurt = (((q - q.mean()) / q.std()) ** 3).mean(), (((q - q.mean()) / q.std()) ** 4).mean()
    by_hand = 100 * N.cdf(0.1 * 10 / sqrt(1 - skew * 0.1 + (kurt - 1) / 4 * 0.01))
    assert abs(psr(q) - by_hand) < 1e-6 and 83 < by_hand < 85, "the chance of a real edge is wrong"
    # their example of rare big losses: the same Sharpe ratio is worth less when the losses are violent
    calm = np.tile([1.2, -0.8], 100)
    wild = np.where(np.arange(200) % 20 == 0, -1.0, 0.0)
    wild = (wild - wild.mean()) / wild.std(ddof=1) * calm.std(ddof=1) + calm.mean()
    assert abs(shape(calm)[0] - shape(wild)[0]) < 1e-9 and psr(wild) < psr(calm) and need(wild) > need(calm), "violent losses are not punished"
    assert abs(psr(np.resize(calm, need(calm))) - 95) < 1.5, "the length of record it needs is wrong"
    assert shape(2 * wild.mean() - wild)[2] == 1 < shape(wild)[2], "rare big wins make us more sure"
    # the luckiest of 1,000 worthless ideas, checked against chance itself
    rng = np.random.default_rng(3)
    assert abs(rng.normal(size=(4000, 1000)).max(1).mean() - best_of(1000)) < 0.05, "the best lucky idea is wrong"
    r = rng.normal(0.25, 1, 300)
    k = tries_ok(r)
    assert deflated(r, k) >= 94.9 > deflated(r, k * 2) and deflated(r, 600_000) < psr(r), "the correction for our tries is wrong"
    lucky = [max(rng.normal(size=(100, 200)), key=lambda e: e.mean() / e.std()) for _ in range(300)]       # the best of 100 worthless ideas, 300 times over
    assert np.mean([psr(e) > 95 for e in lucky]) > 0.9 and np.mean([deflated(e, 100) > 95 for e in lucky]) < 0.05, "a lucky winner is not seen through"
    return "The Sharpe tests give the right answer"


if __name__ == "__main__":
    print(selftest())
