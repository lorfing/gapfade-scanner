"""Funds bought minutes before the close. The test used the official close; here the day so far stands in for it, in the check and live alike.
Never print rules, tickers or results here: this repo and its logs are public."""
import numpy as np
import pandas as pd

import play as D
import trader as G
from lab import OPS

NY = "America/New_York"


def feature(name, h, l, c):
    """One number for the last day of these daily highs, lows and closes. Same meaning as in lab.py."""
    if name == "close_in_range":
        return (c[-1] - l[-1]) / (h[-1] - l[-1]) * 100 if h[-1] > l[-1] else 50
    if name == "down_days":
        n = 0
        while n + 1 < len(c) and c[-1 - n] < c[-2 - n]:
            n += 1
        return n
    if name == "from_high":
        return (c[-1] / max(h[-252:]) - 1) * 100 if len(h) >= 200 else np.nan
    raise ValueError("this rule cannot be traded near the close")


def asks(spec, h, l, c):
    assert spec["entry"] == "close" and spec["side"] == "long" and len(spec["universe"]["symbols"]) == 1, "this rule cannot be traded near the close"
    return all(bool(OPS[op](feature(f, h, l, c), v)) for f, op, v in spec["when"])


def so_far(sym):
    """(high, low, price now) of today's session. Yahoo is not delayed. None when its prices are old or incomplete."""
    import scanner
    d = scanner.bars([sym], period="1d").get(sym)
    if d is None or not len(d):
        return None
    m = d.index.hour * 60 + d.index.minute
    d = d[(d.index.date == D.now().date()) & (m >= 570) & (m < 960)]
    if len(d) < 20 or D.now() - d.index[-1] > pd.Timedelta(minutes=11) or d.index[0].hour * 60 + d.index[0].minute > 575:
        return None
    return float(d["High"].max()), float(d["Low"].min()), float(d["Close"].iloc[-1])


def past(sym, day):
    """Highs, lows and closes of the finished days before this one."""
    end = pd.Timestamp(day).tz_localize(NY)
    r = [q for q in D.bars([sym], "1Day", end - pd.Timedelta(days=400), end - pd.Timedelta(minutes=1), "all").get(sym, [])
         if str(pd.Timestamp(q["t"]).tz_convert(NY).date()) < str(day)]
    return [q["h"] for q in r], [q["l"] for q in r], [q["c"] for q in r], str(pd.Timestamp(r[-1]["t"]).tz_convert(NY).date())


def now_asks(spec, before, today):
    (h, l, c, _), (hi, lo, px) = before, today
    return asks(spec, h + [hi], l + [lo], c + [px])


def measure(specs):
    """Every day since 2016: what the day looked like 5 minutes before the close, what was paid then, and what the test assumed. Seen months only."""
    a, b = pd.Timestamp("2016-01-04", tz=NY), pd.Timestamp("2026-07-01", tz=NY)
    ends = {x["date"]: x["close"] for y in range(2016, 2027) for x in G.api("GET", "/v2/calendar", params=dict(start=f"{y}-01-01", end=f"{y}-12-31"))}
    out, got = {}, {}
    for x, spec in specs.items():
        sym = spec["universe"]["symbols"][0]
        if sym not in got:
            day = {}
            for y in range(2016, 2027):
                for q in D.bars([sym], "5Min", max(a, pd.Timestamp(f"{y}-01-01", tz=NY)), min(b, pd.Timestamp(f"{y + 1}-01-01", tz=NY)), "all").get(sym, []):
                    t = pd.Timestamp(q["t"]).tz_convert(NY)
                    day.setdefault(str(t.date()), []).append((t.hour * 60 + t.minute, q))
                D.time.sleep(5)
            got[sym] = (D.bars([sym], "1Day", a, b, "all")[sym], day)
        daily, day = got[sym]
        ds = [str(pd.Timestamp(q["t"]).tz_convert(NY).date()) for q in daily]
        H, Lo, Cl = ([q[k] for q in daily] for k in "hlc")
        n = len(ds)
        see, pay, first = [None] * n, [None] * n, [None] * n
        for i, d in enumerate(ds):
            e = int(ends[d][:2]) * 60 + int(ends[d][3:5]) - 5
            reg = [(m, q) for m, q in day.get(d, []) if 570 <= m <= e]
            last = [q for m, q in reg if m == e]
            if last and len(reg) > 20:
                before = [q for m, q in reg if m < e]
                see[i] = (max(q["h"] for q in before), min(q["l"] for q in before), last[0]["o"])
                pay[i], first[i] = last[0]["vw"] or last[0]["o"], reg[0][1]["o"]
        rows, k, at_open = [], spec["exit"]["days"], spec["exit"]["at"] == "open"
        opens = [q["o"] for q in daily]
        for i in range(1, n - k):
            w = max(0, i - 260)
            test = asks(spec, H[w:i + 1], Lo[w:i + 1], Cl[w:i + 1])
            live = see[i] and asks(spec, H[w:i] + [see[i][0]], Lo[w:i] + [see[i][1]], Cl[w:i] + [see[i][2]])
            if test or live:
                r = dict(day=ds[i], test=test, live=bool(live), bench=round(((opens if at_open else Cl)[i + k] / Cl[i] - 1) * 100, 3))
                o = (first if at_open else pay)[i + k]
                if pay[i] and o:
                    r["alpaca"] = round((o / pay[i] - 1) * 100, 3)
                rows.append(r)
        out[x] = dict(rows=rows, days=n)
        D.log("measured one fund idea")
    return out


def selftest():
    s = dict(entry="close", side="long", universe=dict(symbols=["X"]), when=[["down_days", ">=", 2]])
    assert asks(s, [4, 4, 4], [1, 1, 1], [3, 2, 1.5]) and not asks(s, [4, 4, 4], [1, 1, 1], [3, 1.4, 1.5]), "down days are counted wrong"
    assert feature("close_in_range", [5], [1], [2]) == 25 and feature("close_in_range", [1], [1], [1]) == 50
    assert abs(feature("from_high", [10] * 250, [1] * 250, [9] * 250) + 10) < 1e-9
