"""Prices within the day, for patterns that get in or out at a time of day.

From Alpaca's free 5-minute bars since 2016: the big funds, and for each year the 40 stocks that traded
most in the year BEFORE (picking today's favourites would be hindsight). For each half hour we keep what
was known by then, and the average price really paid in the next five minutes, which is what a trade gets."""
import time

import numpy as np
import pandas as pd

import lab as L
import prices as P

CLOCK = ["09:35"] + [f"{h:02d}:{m}" for h in range(10, 16) for m in ("00", "30")]      # 9:35, 10:00 ... 15:30
MARKS = [int(c[:2]) * 60 + int(c[3:]) for c in CLOCK]
KEEP = ("px", "hi", "lo", "usd", "vol", "fill")        # last price, high, low, dollars, shares so far; price paid next
TOP = 40
FEATURES = {"day_move", "open_move", "last_half", "first_half", "day_spot", "vs_vwap", "busy", "over_high", "under_low"}
FILE = P.HOME / "intraday.npz"
PARTS = P.HOME / "intraday"


def members(lab):
    """days x stocks: was this one of the 40 most traded stocks of the year before (or a big fund)?"""
    p, yr = lab.p, lab.p.dates.year.to_numpy()
    ok = np.zeros(p.c.shape, bool)
    for y in range(yr.min() + 1, yr.max() + 1):
        w = yr == y - 1
        with np.errstate(all="ignore"):
            usd = np.where(np.isfinite(p.c[w]).sum(0) > 150, np.nan_to_num(p.dv[w]).mean(0), 0)
        usd[p.is_fund] = 0
        ok[np.ix_(yr == y, np.argsort(-usd)[:TOP])] = True
    return ok


class Store:
    def __init__(self, dates, syms, data):
        self.dates, self.syms, self.data = list(dates), list(syms), data        # data: days x symbols x half hours
        self.ix = {s: i for i, s in enumerate(self.syms)}

    def save(self):
        np.savez_compressed(FILE, dates=np.array(self.dates), syms=np.array(self.syms), **self.data)

    @classmethod
    def load(cls):
        if not FILE.exists():
            return None
        z = np.load(FILE, allow_pickle=False)
        return cls(z["dates"].tolist(), z["syms"].tolist(), {k: z[k] for k in KEEP})


def digest(bs):
    """One stock's 5-minute bars -> {day: half hours x KEEP}. A bar counts only once it is over."""
    d = pd.DataFrame(bs, columns=["t", "h", "l", "c", "v", "vw"])
    ny = pd.to_datetime(d.t, utc=True).dt.tz_convert("America/New_York")
    d["m"], d["day"] = ny.dt.hour * 60 + ny.dt.minute, ny.dt.strftime("%Y-%m-%d")
    d = d[(d.m >= 570) & (d.m < 960)]
    out = {}
    for day, g in d.groupby("day"):
        m = g.m.to_numpy()
        h, l, usd, vol = np.maximum.accumulate(g.h.to_numpy()), np.minimum.accumulate(g.l.to_numpy()), (g.v * g.vw).cumsum().to_numpy(), g.v.cumsum().to_numpy()
        c, vw = g.c.to_numpy(), g.vw.to_numpy()
        a = np.full((len(MARKS), len(KEEP)), np.nan, "float32")
        for i, k in enumerate(MARKS):
            j = int(np.searchsorted(m, k)) - 1               # the last bar that started before k, so ended by k
            if j < 0 or m[-1] < k:                           # nothing traded yet, or a short day that is already over
                continue
            a[i, :5] = c[j], h[j], l[j], usd[j], vol[j]
            n = j + 1
            if n < len(m) and m[n] <= k + 10 and abs(vw[n] / c[j] - 1) < 0.2:
                a[i, 5] = vw[n]
        out[day] = a
    return out


def _fetch(syms, start, end):
    raw = {}
    for s, bs in P.bars(syms, "5Min", start, end, adjustment="raw"):
        raw.setdefault(s, []).extend((b["t"], b["h"], b["l"], b["c"], b["v"], b["vw"]) for b in bs)
    return {s: digest(b) for s, b in raw.items()}


def store(lab, minutes, log=print):
    """Returns the finished store, or None while the first download is still going (about an hour in all,
    a slice each shift; finished slices are kept)."""
    p, ok, until = lab.p, members(lab), time.time() + minutes * 60
    days = list(p.dates.strftime("%Y-%m-%d"))
    st = Store.load()
    yr = p.dates.year.to_numpy()
    if st is not None and st.dates[-1] == days[-1]:
        return st
    if st is not None and set(np.array(p.syms)[ok[-1] | p.is_fund]) <= set(st.syms) and days[:len(st.dates)] == st.dates:
        new = days[len(st.dates):]                           # add the days since the last shift
        now = [s for s, k in zip(p.syms, ok[-1] | p.is_fund) if k]
        got = {}
        for i in range(0, len(now), 20):
            got.update(_fetch(now[i:i + 20], new[0], None))
        for f, k in enumerate(KEEP):
            add = np.full((len(new), len(st.syms), len(MARKS)), np.nan, "float32")
            for s, by in got.items():
                for d, a in by.items():
                    if d in new:
                        add[new.index(d), st.ix[s]] = a[:, f]
            st.data[k] = np.concatenate([st.data[k], add])
        st.dates = days
        st.save()
        return st
    PARTS.mkdir(parents=True, exist_ok=True)
    jobs = []
    for y in range(yr.min(), yr.max() + 1):
        ss = [s for s, k in zip(p.syms, ok[yr == y][0] | p.is_fund) if k]
        jobs += [(y, i, ss[i:i + 5]) for i in range(0, len(ss), 5)]
    for n, (y, i, ss) in enumerate(jobs):
        part = PARTS / f"{y}-{'-'.join(ss)}.npz"
        if part.exists() and y < yr[-1]:
            continue
        if time.time() > until:
            log(f"prices within the day: {n} of {len(jobs)} slices")
            return None
        in_year = [d for d in days if d[:4] == str(y)]
        got = _fetch(ss, f"{y}-01-01", f"{y + 1}-01-01T00:00:00Z" if y < yr[-1] else None)
        a = np.full((len(ss), len(in_year), len(MARKS), len(KEEP)), np.nan, "float32")
        at = {d: k for k, d in enumerate(in_year)}
        for s, by in got.items():
            for d, x in by.items():
                if d in at:
                    a[ss.index(s), at[d]] = x
        np.savez_compressed(PARTS / "tmp.npz", a=a, syms=np.array(ss), days=np.array(in_year))
        (PARTS / "tmp.npz").rename(part)
        if n % 10 == 0:
            log(f"prices within the day: {n} of {len(jobs)} slices")
    syms = sorted({s for _, _, ss in jobs for s in ss})
    data = {k: np.full((len(days), len(syms), len(MARKS)), np.nan, "float32") for k in KEEP}
    pos, at = {s: i for i, s in enumerate(syms)}, {d: i for i, d in enumerate(days)}
    for y, i, ss in jobs:
        z = np.load(PARTS / f"{y}-{'-'.join(ss)}.npz", allow_pickle=False)
        rows, cols = [at[d] for d in z["days"].tolist()], [pos[s] for s in z["syms"].tolist()]
        for f, k in enumerate(KEEP):
            data[k][np.ix_(rows, cols)] = z["a"][..., f].transpose(1, 0, 2)
    st = Store(days, syms, data)
    st.save()
    P.shutil.rmtree(PARTS, ignore_errors=True)
    return st


class Day:
    """What the lab needs to test a spec with a `clock`. Attached to the lab as lab.day."""

    def __init__(self, lab, st):
        self.lab, self.st, p = lab, st, lab.p
        self.col = np.array([p.ix[s] for s in st.syms])
        self.funds = p.is_fund[self.col]
        self.top = members(lab)[:, self.col]
        with np.errstate(all="ignore"):
            to_raw = p.raw[:, self.col] / p.c[:, self.col]          # turns split-adjusted prices into that day's prices
            back = lambda a: L._shift(a[:, self.col], 1) * to_raw
            self.prev, self.yhigh, self.ylow = back(p.c), back(p.h), back(p.l)
            self.open, self.close = p.o[:, self.col] * to_raw, p.raw[:, self.col]
            night = np.full(p.c.shape, np.nan, "float32")
            night[:-1] = p.o[1:] / p.c[:-1]
            self.night = night[:, self.col]
            self.swing = L._shift(lab.feat("vol20")[:, self.col], 1)       # normal daily swing, known yesterday
        self._f, self._b = {}, {}

    def feat(self, name, k):
        """Known at half hour number k. Moves are in normal daily swings, so 1 means the same for every stock."""
        key = (name, k)
        if key not in self._f:
            d = {f: self.st.data[f][:, :, k] for f in KEEP}
            with np.errstate(all="ignore"):
                move = lambda a, b: (a / b - 1) * 100 / self.swing
                if name == "day_move":
                    x = move(d["px"], self.prev)
                elif name == "open_move":
                    x = move(d["px"], self.open)
                elif name == "last_half":
                    x = move(d["px"], self.st.data["px"][:, :, k - 1]) if k > 1 else np.full(d["px"].shape, np.nan)
                elif name == "first_half":
                    x = move(self.st.data["px"][:, :, 1], self.open) if k > 1 else np.full(d["px"].shape, np.nan)
                elif name == "day_spot":
                    x = np.where(d["hi"] > d["lo"], (d["px"] - d["lo"]) / (d["hi"] - d["lo"]) * 100, 50)
                    x = np.where(np.isfinite(d["px"]), x, np.nan)
                elif name == "vs_vwap":
                    x = move(d["px"], d["usd"] / d["vol"])
                elif name == "busy":                         # dollars so far against the same time on a normal day
                    x = d["usd"] / L._shift(L._roll(d["usd"], 20, "median", 10), 1)
                elif name == "over_high":
                    x = move(d["px"], self.yhigh)
                elif name == "under_low":
                    x = move(d["px"], self.ylow)
            self._f[key] = np.asarray(x, "float32")
        return self._f[key]

    def signal(self, c, k):
        name, op, val = c
        fund, _, base = name.rpartition(".")
        if base in FEATURES:
            x = self.feat(base, k)
            if fund:
                x = x[:, [self.st.ix[fund.upper()]]]
        elif name in self.lab.cal:
            x = self.lab.cal[name][:, None]
        else:                                                # daily things: yesterday's, except this morning's gap and filings
            x = self.lab.market(name)[:, None] if fund or name == "breadth" else self.lab.feat(name)[:, self.col]
            x = x if base in L.NOW else L._shift(x.astype("float32"), 1)
        if op == "in":
            return np.isin(x, val)
        with np.errstate(invalid="ignore"):
            return L.OPS[op](x, val)

    def moves(self, k, ex):
        a = self.st.data["fill"][:, :, k]
        with np.errstate(all="ignore"):
            if ex["at"] == "close":
                b = self.close
            elif ex["at"] == "open":
                b = self.close * self.night
            else:
                b = self.st.data["fill"][:, :, CLOCK.index(ex["at"])]
            x = (b / a - 1) * 100
        return np.where(np.abs(x) < 60, x, np.nan)

    def who(self, symbols):
        if not symbols:
            return self.top & ~self.funds
        ok = np.zeros(self.top.shape, bool)
        ok[:, [self.st.ix[s] for s in symbols]] = True
        return ok

    def bench(self, k, ex, symbols):
        """The same hours without the signal: the average of the 40 stocks that day, or the fund on an average day."""
        key = (k, str(ex), tuple(symbols or ()))
        if key not in self._b:
            m = np.where(self.who(symbols), self.moves(k, ex), np.nan)
            has = np.isfinite(m).any(1)
            day = np.zeros(len(m))
            day[has] = np.nanmean(m[has], 1)
            if symbols:
                for lo, hi in ((None, L.CHECK_FROM), (L.CHECK_FROM, L.FINAL_FROM), (L.FINAL_FROM, None)):
                    w = L.window(self.lab.p.dates, lo, hi)
                    day[w] = day[w & has].mean() if (w & has).any() else 0.0
            self._b[key] = day
        return self._b[key]

    def trades(self, spec, final=False):
        p, k = self.lab.p, CLOCK.index(spec["clock"])
        ex, syms = spec["exit"], (spec.get("universe") or {}).get("symbols")
        ok = self.who(syms)
        for c in spec["when"]:
            ok = ok & self.signal(c, k)
        ok[:L.WARM] = False
        late = spec.get("delay", 0)                          # Francesca's test: get in half an hour later
        if late and k + late < (CLOCK.index(ex["at"]) if ex["at"] in CLOCK else len(CLOCK)):
            k += late
        mv = self.moves(k, ex)
        stop = len(p.dates) if final else int(np.searchsorted(p.dates, L.FINAL_FROM))
        ok[max(stop - ex["days"], 0):] = False
        T, K = np.nonzero(ok & np.isfinite(mv))
        side = 1 if spec["side"] == "long" else -1
        df = pd.DataFrame(dict(t=T, s=self.col[K], date=p.dates[T], gross=side * mv[T, K].astype("float64")))
        df["fee"] = df["cost"] = L.FUND_COST if syms else (self.lab.cost(T, self.col[K]) if len(T) else 0.0)
        df["net"] = df.gross - df.cost
        df["w"] = 1.0 if syms else 1 / TOP
        df["bench"] = side * self.bench(k, ex, syms)[T] if len(T) else 0.0
        df["edge"] = df.net - df.bench
        return df


def validate(s):
    assert s["clock"] in CLOCK, f"clock must be one of {', '.join(CLOCK)}"
    e = s.get("exit") or {}
    assert (e.get("at"), e.get("days")) in (("close", 0), ("open", 1)) or (e.get("days") == 0 and e.get("at") in CLOCK and e["at"] > s["clock"]), "bad exit"
    assert s.get("when"), "needs at least one condition"
    assert not (s.get("universe") or {}).get("min_dvol"), "the stocks are the 40 most traded, so min_dvol does nothing"
