"""Known-answer test of the bench, run before every session: made-up prices with results worked out
by hand. If the bench ever peeks ahead, miscounts a day or lets the final exam leak, this fails."""
import numpy as np
import pandas as pd

import filings as F
import intraday as I
import lab as L
import premarket as M
import shorts
import study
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


def fake_day(p):
    """Prices within the day for the made-up stocks: a random path from the open to the close."""
    T, N, M = len(p.dates), len(p.syms), len(I.CLOCK)
    rng = np.random.default_rng(5)
    px = p.o[:, :, None] * np.exp(np.cumsum(rng.normal(0, 0.002, (T, N, M)), 2))
    d = dict(px=px, hi=np.maximum.accumulate(px, 2) * 1.0005, lo=np.minimum.accumulate(px, 2) * 0.9995, usd=np.full((T, N, M), 1e6).cumsum(2), fill=px.copy())
    d["vol"] = (1e6 / px).cumsum(2)
    p.c[:] = px[:, :, -1] * np.exp(rng.normal(0, 0.001, (T, N)))
    p.raw[:] = p.c
    return I.Store(p.dates.strftime("%Y-%m-%d"), p.syms, {k: v.astype("float32") for k, v in d.items()})


def within_day():
    # 5-minute bars: at 10:00 only what ended by 10:00 is known, and the trade gets the next bar's average price
    bar = lambda hm, c, vw: (f"2026-01-06T{hm}:00Z", c + 1, c - 1, c, 100, vw)
    a = I.digest([bar("14:25", 50, 50), bar("14:30", 10, 10.5), bar("14:55", 12, 12.5), bar("15:00", 20, 12.8), bar("20:55", 30, 30)])["2026-01-06"]
    assert a[1].tolist() == [12, 13, 9, 2300, 200, np.float32(12.8)], "a half hour knows too much or too little"
    p = fake(seed=6)
    st = fake_day(p)
    t, j, k = 1500, 5, I.CLOCK.index("10:00")
    st.data["px"][t, j, k] = p.o[t, j] * 1.30                       # up 30% by 10:00, bought at 1.32, sold at 11:00 at 1.65
    st.data["fill"][t, j, k], st.data["fill"][t, j, k + 2] = p.o[t, j] * 1.32, p.o[t, j] * 1.65
    lab = L.Lab(p)
    lab.day = I.Day(lab, st)
    lab.day.top[:, 1:] = True
    d = lab.trades(dict(side="long", entry="clock", clock="10:00", exit=dict(at="11:00", days=0), when=[["open_move", ">", 15]]))
    assert len(d) == 1 and d.t[0] == t and abs(d.gross[0] - 25) < 0.01, "trade within the day priced wrong"
    for clock, sig in (("10:30", ("last_half", "<", -0.3)), ("15:30", ("day_spot", ">", 90)), ("12:00", ("vs_vwap", "<", -0.2))):
        h = next(i for i, s in enumerate(sweep.SLOTS) if s[0] == clock and s[1]["at"] == "close")
        s = sweep.day_spec_of((None, h, (sig,)), "long")
        x = lab.trades(s)
        assert len(x) > 1000 and abs(L.tstat(x, "gross", 0)) < 3.5, "an edge within the day appears in random prices"
        assert x.date.max() < L.FINAL_FROM, "a test within the day touched the locked months"
        m, (buy, _, n) = lab.test(s)[0]["study"], sweep.DayCells(lab, None, h).strength((sig,))
        assert n == m["trades"] and abs(buy - max(m["tstat"], 0)) < 0.01, "the pattern machine disagrees with the bench within the day"


def official():
    """Filings: what came out between yesterday's close and 9:25 counts this morning, nothing later does."""
    p = fake(seed=7)
    st = F.Store.__new__(F.Store)
    st.who = {1: ["X1"], 2: ["X2"], 3: ["X2"], 4: ["X4"]}
    now = dict(at=0)
    st.info = {1: dict(now, name="a", tickers=["X1"], used={}), 2: dict(now, name="old owner", tickers=[], used={"X2": ["2019-01-02", "2020-06-30"]}),
               3: dict(now, name="new owner", tickers=["X2"], used={}), 4: dict(now, name="known under another ticker", tickers=["ZZZ"], used={})}
    day = lambda t, hm: int(pd.Timestamp(f"{p.dates[t].date()} {hm}").tz_localize("America/New_York").timestamp() // 60)
    a = int(np.searchsorted(p.dates, pd.Timestamp("2019-06-03")))
    b = int(np.searchsorted(p.dates, pd.Timestamp("2021-06-01")))
    rows = [(1, day(300, "08:00"), F.OTHER), (1, day(1000, "16:05"), F.RESULTS), (1, day(1010, "09:26"), F.DEAL), (1, day(1020, "09:24"), F.SALE),
            (2, day(a, "07:00"), F.RESULTS), (2, day(b, "07:00"), F.RESULTS), (3, day(a, "07:30"), F.DEAL), (3, day(b + 1, "07:00"), F.DEAL),
            (4, day(1000, "08:00"), F.RESULTS)]
    st.cik, st.min, st.kind = (np.array(x) for x in zip(*rows))
    r = np.random.default_rng(3).normal(0, 0.02, len(p.dates))              # X1 and X6 move together, and only X1 files news
    p.c[:, 1], p.c[:, 6] = 50 * np.exp(np.cumsum(r)), 50 * np.exp(np.cumsum(r + np.random.default_rng(4).normal(0, 0.008, len(r))))
    p.raw[:] = p.c
    p.o[1:, 1] = p.c[:-1, 1]
    p.o[1001, 1] = p.c[1000, 1] * 1.15
    lab = L.Lab(p)
    F.attach(lab, st)
    on = lambda f, s: np.flatnonzero(np.nan_to_num(lab.feat(f)[:, s]) > 0).tolist()
    assert on("filing", 1) == [300, 1001, 1020] and on("results", 1) == [1001] and on("sale", 1) == [1020], "a filing counts on the wrong morning"
    assert on("results", 2) == [a] and on("deal", 2) == [b + 1], "a reused ticker got the wrong company's filings"
    assert np.isnan(lab.feat("filing")[200, 1]) and np.isnan(lab.feat("filing")[1000, 4]), "unknown was read as no news"
    assert abs(lab.feat("star_gap")[1001, 6] - 15) < 0.1 and lab.feat("star_gap")[1001, 1] == 0, "the look-alike of a star was missed"
    d = lab.trades(dict(side="short", entry="open", exit=dict(at="close", days=0), when=[["star_gap", ">", 10]]))
    assert d.t.tolist() == [1001] and d.s.tolist() == [6], "filings reach the trade on the wrong day"


def before_open():
    """The gap at 9:25 decides, the official opening price is paid, and a thin or missing price means unknown."""
    p = fake(seed=9)
    p.raw[:] = p.c / 2                         # a split later on: people saw half these prices
    p.o[1001, 1:5] = p.c[1000, 1:5] * 1.10
    lab, day = L.Lab(p), str(p.dates[1001].date())
    st = M.Store.__new__(M.Store)
    was = p.raw[1001] / p.c[1001]
    st.days = {day: {"X1": [float(p.c[1000, 1] * 1.08 * was[1]), 90_000], "X2": [float(p.c[1000, 2] * 1.04 * was[2]), 90_000],
                     "X3": [float(p.c[1000, 3] * 1.08 * was[3]), 900], "GONE": [5, 90_000]}}
    assert M.wanted(lab)[1001].nonzero()[0].tolist() == [1, 2, 3, 4], "the wrong mornings are downloaded"
    M.attach(lab, st)
    assert abs(lab.feat("pre_gap")[1001, 1] - 8) < 0.01 and np.isfinite(lab.feat("pre_gap")).sum() == 2, "the gap before the open is wrong"
    d = lab.trades(dict(side="short", entry="open", exit=dict(at="close", days=0), when=[["pre_gap", ">", 7]]))
    assert d.t.tolist() == [1001] and d.s.tolist() == [1], "the gap before the open reaches the wrong trade"
    assert abs(d.net[0] + d.cost[0] + (p.c[1001, 1] / p.o[1001, 1] - 1) * 100) < 0.01, "the opening price was not the one paid"
    x = study.trades(lab, dict(side="short", entry="open", exit=dict(at="close", days=0), when=[["pre_gap", ">", 7]]), ["pre_gap", "ret5", "spy.ret1", "dow"]).iloc[0]
    assert x.day == day and x.ticker == "X1" and abs(x.pre_gap - 8) < 0.01 and abs(x.open - p.o[1001, 1] / 2) < 0.01, "the study writes down the wrong trade"
    assert abs(x.ret5 - (p.c[1000, 1] / p.c[995, 1] - 1) * 100) < 0.01 and abs(x["spy.ret1"] - (p.c[1000, 0] / p.c[999, 0] - 1) * 100) < 0.01, "the study peeks ahead"
    assert abs(x.next1 - (p.c[1002, 1] / p.c[1001, 1] - 1) * 100) < 0.01, "the study mixes up the days after"


def shorted():
    """Short interest only counts once it was public, and a split makes the change unknown."""
    head = b'"symbolCode"|"currentShortPositionQuantity"|"previousShortPositionQuantity"|"stockSplitFlag"|"averageDailyVolumeQuantity"\n'
    t = shorts.read(head + b'"X1"|"300"|"200"|""|"100"\nX2|50|40|S|0\nNA|5|0||5\nX3|9')
    assert t == {"X1": [300, 100, 200], "X2": [50, 0, 0], "NA": [5, 5, 0]}, "a short interest file is read wrong"
    lab, st = L.Lab(fake(seed=11)), shorts.Store.__new__(shorts.Store)
    st.files = {"2020-06-15": t}
    shorts.attach(lab, st)
    f, d = lab.feat("short_days")[:, lab.p.ix["X1"]], lab.p.dates
    first, last = d[np.isfinite(f)][[0, -1]]
    assert str(first.date()) == "2020-06-26" and str(last.date()) == "2020-07-30" and np.nanmax(f) == 3, "short interest was known too early or for too long"
    assert np.nanmax(lab.feat("short_change")[:, lab.p.ix["X1"]]) == 50 and not np.isfinite(lab.feat("short_days")[:, lab.p.ix["X2"]]).any(), "the change in short interest is wrong"
    assert [str(x.date()) for x in shorts.counts("2024-02-01", "2024-03-20")] == ["2024-02-15", "2024-02-29", "2024-03-15"], "a count date is missing"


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
    plan = dict(name="t", groups=[dict(holds=[1], core=[[["gap", "<", -0.1]], [["ret1", "<", 0], ["ret5", "<", 0]]], extra=[["spy.gap", "<", 0], ["ret1", ">", -1]], most=2)])
    items = sweep.focus(plan).grid()
    assert sweep.spec_of((None, 7, items[0][2]), "long")["exit"]["days"] == 59 and sweep.Cells(lab, None, 7).n == 59, "the long holds are mixed up"
    assert len(items) == 6, "the focus machine builds the wrong patterns"       # 2 + 2 with the market + 1 + 1 (never one signal twice)
    items += sweep.focus(dict(name="t", groups=[dict(holds=[2], funds=["SPY"], core=[[["ret1", "<", 0]]], extra=[["spy.gap", "<", 0]], most=1)])).grid()
    assert len(items) == 8 and items[-1][0] == "SPY", "the focus machine forgets the funds"
    for it in items:
        m = lab.test(dict(sweep.spec_of(it, "long"), max_per_day=200))[0]["study"]
        buy, _, n = sweep.Cells(lab, it[0], it[1]).strength(it[2])
        assert n == m["trades"] and abs(buy - max(m["tstat"], 0)) < 0.01, "the focus machine disagrees with the bench"
    import sharpe
    sharpe.selftest()
    within_day()
    official()
    before_open()
    shorted()
    assert FUNDS[0] == "SPY"
    return "Bench gives the right answer on 19 hand-worked cases"


if __name__ == "__main__":
    print(run())
