#!/usr/bin/env python3
"""
Collect market data for the brainstorm: what US stocks do overnight, around gaps and
through the day. Descriptive only: no trading rules, no strategy results.

Source: Yahoo (never Alpaca, whose limit is shared with Alfredo and Gianno).
Period: 2022-01-01 to 2026-06-30. July 2026 onward is deliberately left out, so whatever
we come up with later can still be checked on months nobody has looked at here.
Universe: today's >$2B US stocks (so past losers that shrank or vanished are missing).

Writes to research/data/:
  market.csv       one row per day: average stock's overnight and daytime move, gap counts, SPY
  gaps.csv.gz      one row per stock-day opening 3%+ away from the prior close
  allstocks.csv    baseline: every stock-day grouped by size of gap
"""
import sys, time
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "research" / "data"
START, END = "2021-11-01", "2026-07-01"      # END is exclusive; Nov-Dec 2021 only warms up averages
FIRST_DAY = pd.Timestamp("2022-01-01")
MIN_PRICE, MIN_DOLLAR_VOL = 5, 10e6          # 20-day average dollars traded, known before the day
MIN_GAP = 0.03


def download(syms, size, **kw):
    parts, missing = [], []
    for i in range(0, len(syms), size):
        grp = syms[i:i + size]
        for attempt in range(4):
            try:
                d = yf.download(grp, auto_adjust=False, group_by="column", progress=False, threads=4, **kw)
                if len(d):
                    break
            except Exception as e:
                print("retry", i, repr(e))
            time.sleep(15 * (attempt + 1))
        else:
            missing += grp
            continue
        parts.append(d[["Open", "High", "Low", "Close", "Volume"]])
        print(f"{i + len(grp)}/{len(syms)}", flush=True)
        time.sleep(1)
    d = pd.concat(parts, axis=1)
    print("batches missing:", missing)
    return d.loc[:, ~d.columns.duplicated()]


def main():
    from scanner import universe
    caps = universe()
    syms = sorted(s for s in caps if "-" not in s and "." not in s)
    print("universe", len(syms))
    OUT.mkdir(parents=True, exist_ok=True)

    d = download(syms, 50, start=START, end=END, interval="1d")
    d.index = pd.DatetimeIndex(d.index).tz_localize(None).normalize()
    O, H, L, C, V = (d[k].astype(float) for k in ("Open", "High", "Low", "Close", "Volume"))
    P = C.shift(1)
    dollars = (C * V).rolling(20).mean().shift(1)
    ok = (P >= MIN_PRICE) & (dollars >= MIN_DOLLAR_VOL) & O.notna() & C.notna()
    ok &= (O / P - 1).abs() < 1
    ok.loc[ok.index < FIRST_DAY] = False
    gap = (O / P - 1).where(ok)
    day = (C / O - 1).where(ok)

    spy = yf.download("SPY", start=START, end=END, interval="1d", auto_adjust=False, progress=False)
    spy.columns = spy.columns.get_level_values(0)
    spy.index = pd.DatetimeIndex(spy.index).tz_localize(None).normalize()
    spy = spy.reindex(d.index)
    m = pd.DataFrame(dict(stocks=ok.sum(axis=1), avg_overnight=gap.mean(axis=1), avg_day=day.mean(axis=1),
                          up3=(gap >= .03).sum(axis=1), up5=(gap >= .05).sum(axis=1),
                          down3=(gap <= -.03).sum(axis=1), down5=(gap <= -.05).sum(axis=1),
                          spy_overnight=spy["Open"] / spy["Close"].shift(1) - 1,
                          spy_day=spy["Close"] / spy["Open"] - 1,
                          days_closed=d.index.to_series().diff().dt.days))
    m = m[m.index >= FIRST_DAY]
    m.round(6).to_csv(OUT / "market.csv", index_label="day")

    ret = C / P - 1
    avg_ret = ret.where(ok).mean(axis=1)
    fwd, fwd_mkt = {}, {}
    for n in (1, 5, 20):
        fwd[n] = C.shift(-n) / C - 1
        fwd_mkt[n] = fwd[n].where(ok).mean(axis=1)
    hit = gap.abs() >= MIN_GAP
    idx = np.argwhere(hit.to_numpy())
    r, c = idx[:, 0], idx[:, 1]
    g = lambda f: f.to_numpy()[r, c]
    s = lambda x: x.to_numpy()[r]
    ev = pd.DataFrame(dict(
        sym=np.array(C.columns)[c], day=d.index[r].strftime("%Y-%m-%d"), days_closed=s(m["days_closed"].reindex(d.index)),
        prev=g(P), open=g(O), high=g(H), low=g(L), close=g(C),
        gap=g(gap), open_to_close=g(day),
        mkt_overnight=s(gap.mean(axis=1)), mkt_day=s(day.mean(axis=1)),
        vol_x=g(V / V.rolling(20).mean().shift(1)),
        run5=g(P / C.shift(6) - 1), run20=g(P / C.shift(21) - 1),
        vol20=g(ret.rolling(20).std().shift(1)), dollars=g(dollars),
        cap_b=[round(caps[x] / 1e9, 1) for x in np.array(C.columns)[c]],
        **{f"next{n}": g(fwd[n]) for n in fwd}, **{f"mkt_next{n}": s(fwd_mkt[n]) for n in fwd}))

    # Baseline for every stock-day, by gap size
    bins = [-1, -.2, -.1, -.05, -.03, -.01, .01, .03, .05, .1, .2, 1]
    base = pd.DataFrame(dict(gap=gap.to_numpy().ravel(), day=day.to_numpy().ravel(),
                             excess=day.sub(day.mean(axis=1), axis=0).to_numpy().ravel())).dropna()
    b = base.groupby(pd.cut(base.gap, bins), observed=True).agg(
        n=("day", "size"), avg_day=("day", "mean"), median_day=("day", "median"),
        up_share=("day", lambda x: (x > 0).mean()), avg_excess=("excess", "mean"))
    b.round(6).to_csv(OUT / "allstocks.csv")

    # Hour-by-hour path for gap days inside Yahoo's 730-day hourly window
    hs = (pd.Timestamp.now() - pd.Timedelta(days=725)).strftime("%Y-%m-%d")
    hot = sorted(ev[ev.day >= hs].sym.unique())
    print("hourly for", len(hot), "stocks from", hs)
    h = download(hot, 40, start=hs, end=END, interval="1h", prepost=False)
    h.index = pd.DatetimeIndex(h.index).tz_convert("America/New_York")
    hc = h["Close"].astype(float)
    hc.index = pd.MultiIndex.from_arrays([hc.index.strftime("%Y-%m-%d"), hc.index.strftime("%H%M")], names=["day", "t"])
    long = hc.stack().rename("px").reset_index()
    long.columns = ["day", "t", "sym", "px"]
    w = long.pivot_table(index=["sym", "day"], columns="t", values="px")
    w = w[[t for t in ("0930", "1030", "1130", "1230", "1330", "1430", "1530") if t in w]]
    w.columns = ["h" + t for t in w.columns]
    ev = ev.merge(w.reset_index(), on=["sym", "day"], how="left")
    ev.round(6).to_csv(OUT / "gaps.csv.gz", index=False)
    print(len(ev), "gap rows;", ev.h0930.notna().sum(), "with hourly path")
    print(b)


if __name__ == "__main__":
    main()
