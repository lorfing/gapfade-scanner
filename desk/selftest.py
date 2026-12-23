"""Known-answer test of the bench, run before every session: made-up prices with results worked out
by hand. If the bench ever peeks ahead, miscounts a day or lets the final exam leak, this fails."""
import numpy as np
import pandas as pd

import lab as L
import sweep
from prices import FIELDS, FUNDS, Panel


def fake(T=2800, N=30, seed=1):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2016-01-01", periods=T)
    c = 50 * np.exp(np.cumsum(rng.normal(0, 0.01, (T, N)), 0))
    o = np.vstack([c[:1], c[:-1]]) * np.exp(rng.normal(0, 0.003, (T, N)))
    data = dict(o=o, c=c, h=np.maximum(o, c) * 1.002, l=np.minimum(o, c) * 0.998, dv=np.full((T, N), 5e7))
    data["raw"] = c.copy()
    return Panel(dates, ["SPY"] + [f"X{i}" for i in range(1, N)], {k: data[k].astype("float32") for k in data}, {})


def run():
    p = fake()
    j, t = 5, 1500
    p.o[t, j], p.c[t, j] = p.c[t - 1, j] * 1.30, p.c[t - 1, j] * 1.30 * 0.90        # one 30% gap that falls 10% by the close
    lab = L.Lab(p)
    gap = dict(side="short", entry="open", exit=dict(at="close", days=0), when=[["gap", ">", 20]])
    d = lab.trades(gap)
    assert len(d) == 1 and d.t[0] == t and abs(d.net[0] - (10 - d.cost[0])) < 0.01 and 0.1 < d.cost[0] < 0.25, "gap trade priced wrong"
    # yesterday's signal, today's entry: buying after a 20% up day must enter the NEXT open
    big = dict(side="long", entry="open", exit=dict(at="close", days=1), when=[["ret1", ">", 15]])
    e = lab.trades(big)
    want = (p.c[t + 2, j] / p.o[t + 1, j] - 1) * 100 - e.cost[0]
    assert len(e) == 1 and e.t[0] == t + 1 and abs(e.net[0] - want) < 0.01, "entry day or holding time wrong"
    # random prices: no edge may appear
    r = lab.test(dict(side="long", entry="close", exit=dict(at="open", days=1), when=[["ret1", "<", -1]]))[0]["all"]
    assert r["trades"] > 3000 and abs(r["edge"] + 0.15) < 0.05, "edge found in random prices"
    # nor may the luck measure flatter ideas that buy a fall or a rise: before costs, random prices show nothing
    for sig in (["down_days", ">=", 2], ["up_days", ">=", 2], ["close_in_range", "<", 25], ["ret5", "<", -2]):
        x = lab.trades(dict(side="long", entry="close", exit=dict(at="close", days=1), when=[sig], max_per_day=200))
        assert abs(L.tstat(x, "gross", 1)) < 3.5, "the luck measure sees something in random prices"
    # locked months stay locked, including trades that would end inside them
    f = lab.trades(dict(side="long", entry="close", exit=dict(at="close", days=10), when=[["ret1", "<", 0]]))
    assert f.t.max() + 10 < np.searchsorted(p.dates, L.FINAL_FROM), "a test touched the locked months"
    # a stock that disappears is sold at its last price, not dropped
    q = fake(seed=2)
    for k in FIELDS:
        getattr(q, k)[1000:, 3] = np.nan
    g = L.Lab(q).trades(dict(side="long", entry="close", exit=dict(at="close", days=20), when=[["ret1", ">", -99]], max_per_day=200))
    assert ((g.s == 3) & (g.t > 975)).any(), "delisted stock was dropped"
    # cheap stocks and one-day wonders stay out: a real price under $5, or trading only on one crazy day
    q = fake(seed=3)
    q.raw[:, 4], q.dv[:, 6] = 2.0, 1e5
    q.dv[::25, 6] = 1e10
    h = L.Lab(q).trades(dict(side="long", entry="open", exit=dict(at="close", days=0), when=[["ret1", ">", -99]], max_per_day=200))
    assert not h.s.isin([4, 6]).any() and h.s.isin([5]).any(), "a stock nobody can trade got in"
    # the pattern machine must agree with the bench: here stocks bounce the day after a 1.5% fall
    b = fake(seed=4)
    fell = np.vstack([np.zeros((1, 30), bool), b.c[1:] / b.c[:-1] - 1 < -0.015])
    b.o[1:] = np.where(fell[:-1], b.c[1:] / 1.005, b.o[1:])
    lab, sig = L.Lab(b), (("ret1", "<", -1.5),)
    buy, short, n = sweep.Cells(lab, None, 1).strength(sig)
    m = lab.test(dict(sweep.spec_of((None, 1, sig), "long"), max_per_day=200))[0]["study"]
    assert n == m["trades"] and buy > 10 and abs(buy - m["tstat"]) < 0.01 and short == 0, "the pattern machine disagrees with the bench"
    assert FUNDS[0] == "SPY"
    return "Bench gives the right answer on 7 hand-worked cases"


if __name__ == "__main__":
    print(run())
