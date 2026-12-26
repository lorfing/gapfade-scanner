"""Gianno's test bench. A strategy is a small spec (see README.md); every test follows the same rules:

- only what was known at the moment of entry is used (no look-ahead)
- a stock counts on a day only if it was liquid on that day; delisted stocks are included
- every trade pays costs, and is compared with what the whole market did over the same hours
- luck is judged with days and weeks as blocks: 59 alerts on one morning are one event
- study 2016-2023 is for finding ideas, check 2024-Jun 2026 for judging them, and the final
  exam (July 2026 on) stays shut until Carlo opens it, once, for an idea that passed everything
"""
import hashlib, json, warnings

import numpy as np
import pandas as pd

from prices import FUNDS

ENGINE = "lab-3"
CHECK_FROM, FINAL_FROM = pd.Timestamp("2024-01-01"), pd.Timestamp("2026-07-01")
FUND_COST = 0.05                           # % per round trip for the big funds
STOCK_COST = (0.10, 0.05, 1.0)             # % per round trip: 0.10 + 0.05 x normal daily swing, at most 1. A calm stock
                                           # (2% a day) costs 0.20, a wild one (8%) costs 0.50: spreads grow with the swings
CALM_COST = 0.20                           # what a calm stock costs, the least any stock idea must beat
MIN_DVOL = 20e6                            # dollars traded on a typical (median) day of the last 20, so one crazy day does not count
MIN_PRICE = 5.0                            # the real price that day, before later splits
OPS = {"<": np.less, "<=": np.less_equal, ">": np.greater, ">=": np.greater_equal, "=": np.equal}
FILED = {"filing", "results", "deal", "sale", "shelf", "sales1y", "since_results", "peer_gap", "star_gap"}    # filings.py fills these in
NOW = {"gap", "pre_gap"} | FILED                      # known this morning, before the open. Everything else is yesterday's
SHORT = {"short_days", "short_change"}                 # shorts.py fills these in, as public at the close
WARM = 252                                 # days needed before the first signal


def _roll(a, n, how="mean", minp=None):
    r = pd.DataFrame(a).rolling(n, min_periods=minp or n)
    return getattr(r, how)().to_numpy("float32")


def _shift(a, n):
    out = np.full_like(a, np.nan)
    out[n:] = a[:-n]
    return out


class NotReady(Exception):
    """The idea is fine, but its prices are not here yet: it waits for a later shift."""


class Lab:
    """The stock market. Cappucino's markets (world.py) change what is below and the few methods that differ."""
    what, tide, tide_name = "stocks", "spy", "the S&P 500"        # what is traded, and the market everything moves with
    calm = 1                                                      # % a day: below this that market is calm
    leads = {f.lower() for f in FUNDS}                            # names a signal may look at: tlt.ret5
    extra = frozenset()                                           # signals only this market has
    dips = False                                                  # can an order wait below the market?

    def __init__(self, panel):
        self.p, self._f = panel, {}
        d = panel.dates
        ym = d.year * 12 + d.month
        first = pd.Series(np.arange(len(d))).groupby(np.asarray(ym)).cumcount().to_numpy() + 1
        # trading days left in the month, counted on the business calendar so the last month is right too
        end = np.array([np.busday_count(x.date(), (x + pd.offsets.MonthEnd(0) + pd.Timedelta(days=1)).date()) for x in d])
        self.cal = dict(dow=d.dayofweek.to_numpy() + 1, month=d.month.to_numpy(), day_of_month=first, days_to_month_end=end)
        self.last_close = pd.DataFrame(panel.c).ffill().to_numpy("float32")     # exit price for a stock that vanished
        self._bench = {}
        self.day = None                            # prices within the day (intraday.Day), once downloaded

    # ---- what we know about a stock at the close of each day (percent unless noted) ----
    def feat(self, name):
        if name not in self._f:
            if name in FILED:
                raise NotReady("company filings are still being downloaded")
            if name == "pre_gap":                    # premarket.py fills this in
                raise NotReady("prices before the open are still being downloaded")
            if name in SHORT:
                raise NotReady("short interest is not here yet")
            with np.errstate(all="ignore"):
                self._f[name] = self._calc(name).astype("float32")
        return self._f[name]

    def _calc(self, name):
        p, c = self.p, self.p.c
        if name.startswith("ret"):
            return (c / _shift(c, int(name[3:])) - 1) * 100
        if name == "momentum":                       # last year without the last month
            return (_shift(c, 21) / _shift(c, 252) - 1) * 100
        if name == "gap":
            return (p.o / _shift(c, 1) - 1) * 100
        if name == "intraday":
            return (c / p.o - 1) * 100
        if name == "close_in_range":                 # 0 = closed at the low, 100 = at the high
            return np.where(p.h > p.l, (c - p.l) / (p.h - p.l) * 100, 50)
        if name == "vol20":
            return _roll(self.feat("ret1"), 20, "std")
        if name == "rvol":                           # dollars traded / 20-day average before today
            return p.dv / _shift(_roll(p.dv, 20), 1)
        if name == "dvol20":                         # millions of dollars a day
            return _roll(p.dv, 20) / 1e6
        if name == "typical_dvol":                   # median, in millions
            return _roll(p.dv, 20, "median") / 1e6
        if name == "from_high":
            return (c / _roll(p.h, 252, "max", 200) - 1) * 100
        if name == "from_low":
            return (c / _roll(p.l, 252, "min", 200) - 1) * 100
        if name in ("vs_ma50", "vs_ma200"):
            return (c / _roll(c, int(name[5:])) - 1) * 100
        if name == "overnight20":
            return _roll(self.feat("gap"), 20, "sum")
        if name == "intraday20":
            return _roll(self.feat("intraday"), 20, "sum")
        if name == "shock":                          # today's move measured in normal daily swings
            return self.feat("ret1") / _shift(self.feat("vol20"), 1)
        if name == "range":                          # today's high-low distance, same measure
            return (p.h / p.l - 1) * 100 / _shift(self.feat("vol20"), 1)
        if name == "squeeze":                        # swings of the last week compared with the last month
            return _roll(self.feat("ret1"), 5, "std") / self.feat("vol20")
        if name in ("rel5", "rel20"):                # move compared with the S&P 500
            r = self.feat("ret" + name[3:])
            return r - r[:, [p.ix[self.tide.upper()]]]
        if name == "max20":
            return _roll(self.feat("ret1"), 20, "max")
        if name in ("down_days", "up_days"):
            r = self.feat("ret1")
            hit = r < 0 if name == "down_days" else r > 0
            out = np.zeros(hit.shape, "float32")
            for t in range(1, len(out)):
                out[t] = np.where(hit[t], out[t - 1] + 1, 0)
            return out
        raise ValueError(f"unknown feature {name}")

    def market(self, name):
        """Market-wide series: spy.<feature> (or any other fund: tlt.ret5), or breadth (share of liquid stocks above their 50-day average)."""
        if name == "breadth":
            if "breadth" not in self._f:
                ok, up = self.eligible(MIN_DVOL), self.feat("vs_ma50") > 0
                self._f["breadth"] = (ok & up).sum(1) / np.maximum(ok.sum(1), 1) * 100
            return self._f["breadth"]
        fund, f = name.split(".", 1)
        return self.feat(f)[:, self.p.ix[fund.upper()]]

    def eligible(self, min_dvol):
        key = f"ok{min_dvol}"
        if key not in self._f:
            with np.errstate(all="ignore"):
                self._f[key] = (self.feat("typical_dvol") * 1e6 >= min_dvol) & (self.p.raw >= MIN_PRICE) & ~self.p.is_fund
        return self._f[key]

    # ---- one strategy ----
    def _signal(self, spec):
        """days x stocks: enter that day? Entry at the open only sees yesterday's close (plus the gap itself)."""
        T, N = self.p.c.shape
        lag = 1 if spec["entry"] in ("open", "dip") else 0
        lag += 0 if spec["entry"] == "dip" else spec.get("delay", 0)          # an order waiting for a fall: late means a late fill (world.py)
        uni = spec.get("universe") or {}
        if uni.get("symbols"):
            miss = [s for s in uni["symbols"] if s not in self.p.ix]
            if miss:
                raise ValueError(f"no prices for {', '.join(miss)}")
            ok = np.zeros((T, N), bool)
            ok[:, [self.p.ix[s] for s in uni["symbols"]]] = True
        else:
            base = self.eligible(uni.get("min_dvol", MIN_DVOL))
            k = max(lag, 1)
            ok = np.zeros((T, N), bool)
            ok[k:] = base[:-k]                       # liquid as of the day before entry
        for name, op, val in spec["when"]:
            if name in self.cal:
                x = self.cal[name]
                ok &= (np.isin(x, val) if op == "in" else OPS[op](x, val))[:, None]
                continue
            now = name.split(".")[-1] in NOW and spec["entry"] == "open"     # today's gap and filings are seen at today's open
            k = spec.get("delay", 0) if now else lag
            x = self.market(name)[:, None] if name == "breadth" or "." in name else self.feat(name)
            with np.errstate(invalid="ignore"):
                hit = OPS[op](x, val)
            ok &= np.vstack([np.zeros((k, hit.shape[1]), bool), hit[:-k]]) if k else hit
        ok[:WARM] = False
        return ok, lag

    def _moves(self, spec):
        """Raw % move from entry to exit for every stock and day, and how many days it takes."""
        n, p = spec["exit"]["days"], self.p
        a = p.o if spec["entry"] == "open" else p.c
        out = p.o if spec["exit"]["at"] == "open" else p.c
        T = len(a)
        x = np.full(a.shape, np.nan, "float32")
        x[:T - n] = out[n:] if n else out
        held = np.full(a.shape, np.nan, "float32")
        held[:T - n] = self.last_close[n:] if n else self.last_close
        with np.errstate(all="ignore"):
            return (np.where(np.isfinite(x), x, held) / a - 1) * 100

    def trades(self, spec, final=False):
        validate(spec, self)
        if spec.get("clock"):
            if self.day is None:
                raise NotReady("prices within the day are still being downloaded")
            return self.day.trades(spec, final)
        sig, lag = self._signal(spec)
        mv = self._moves(spec)
        n, side = spec["exit"]["days"], 1 if spec["side"] == "long" else -1
        dates = self.p.dates
        T = len(dates)
        end = T - n
        stop = T if final else int(np.searchsorted(dates, FINAL_FROM))       # the final exam stays shut
        end = min(end, stop - n)
        sig[max(end, 0):] = False
        sig &= np.isfinite(mv)
        cap = spec.get("max_per_day", 20)
        rf, order = spec.get("rank") or ["dvol20", "high"]
        rk = self.feat(rf)
        rlag = 0 if rf in NOW and spec["entry"] == "open" else lag
        busy = np.zeros(sig.shape[1], int)
        D, S = [], []
        for t in np.flatnonzero(sig.any(1)):
            js = np.flatnonzero(sig[t] & (busy <= t))                       # one position per stock at a time
            if len(js) > cap:
                v = np.nan_to_num(rk[t - rlag, js] * (-1 if order == "high" else 1), nan=np.inf)
                js = js[np.argsort(v, kind="stable")[:cap]]
            busy[js] = t + max(n, 1)
            D += [t] * len(js)
            S += js.tolist()
        D, S = np.array(D, int), np.array(S, int)
        raw = mv[D, S].astype("float64")
        uni = "list" if (spec.get("universe") or {}).get("symbols") else "stocks"
        df = pd.DataFrame(dict(t=D, s=S, date=dates[D], gross=side * raw))
        df["fee"] = self.paid(spec, D, S)
        df["cost"] = df.fee + self.interest(spec, D, S)
        df["net"] = df.gross - df.cost
        # share of the money in each trade: room is kept for a full day of positions, every day they overlap
        df["w"] = self.share(spec, cap, n)
        df["bench"] = side * self.bench(spec, mv, uni)[D] if len(D) else 0.0
        df["edge"] = df.net - df.bench
        return df

    def cost(self, days, stocks):
        a, b, top = STOCK_COST
        return np.minimum(a + b * np.nan_to_num(self.feat("vol20")[np.maximum(days - 1, 0), stocks], nan=8.0), top)

    def paid(self, spec, days, stocks):
        """Trading costs in % per round trip."""
        return FUND_COST if (spec.get("universe") or {}).get("symbols") else self.cost(days, stocks)

    def interest(self, spec, days, stocks):
        """What the broker charges for holding overnight, in % of the trade. Not counted for stocks."""
        return 0.0

    def share(self, spec, cap, n):
        return 1.0 if (spec.get("universe") or {}).get("symbols") else 1 / (cap * max(n, 1))

    def bench(self, spec, mv, uni):
        """What the same hours paid without the signal. Stocks: the average liquid stock that day.
        Funds: the same fund held every day (average up to that point's window)."""
        syms = tuple((spec.get("universe") or {}).get("symbols") or ())
        key = (spec["entry"], spec["exit"]["at"], spec["exit"]["days"], syms)
        if key not in self._bench:
            with np.errstate(all="ignore"), warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)          # days before the first liquid stock
                if uni == "stocks":
                    ok = np.vstack([np.zeros((1, mv.shape[1]), bool), self.eligible(MIN_DVOL)[:-1]])
                    b = np.nanmean(np.where(ok, np.clip(mv, -60, 60), np.nan), axis=1)
                else:
                    day = np.nanmean(mv[:, [self.p.ix[s] for s in syms]], axis=1)
                    b = np.empty(len(day))
                    for lo, hi in ((None, CHECK_FROM), (CHECK_FROM, FINAL_FROM), (FINAL_FROM, None)):
                        w = window(self.p.dates, lo, hi)
                        b[w] = np.nanmean(day[w]) if w.any() else 0.0
            self._bench[key] = np.nan_to_num(b)
        return self._bench[key]

    def test(self, spec, final=False):
        df = self.trades(spec, final)
        n = spec["exit"]["days"]
        out = dict(all=stats(df[df.date < FINAL_FROM], n), study=stats(df[df.date < CHECK_FROM], n),
                   check=stats(df[(df.date >= CHECK_FROM) & (df.date < FINAL_FROM)], n))
        if final:
            out["final"] = stats(df[df.date >= FINAL_FROM], n)
        return out, df

    def show(self, df, n=12):
        """A few example trades for the dashboard: the latest ones."""
        return [dict(ticker=self.p.syms[r.s], day=str(r.date.date()), pct=round(r.net, 2)) for r in df.tail(n)[::-1].itertuples()]


def window(dates, lo, hi):
    w = np.ones(len(dates), bool)
    if lo is not None:
        w &= np.asarray(dates >= lo)
    if hi is not None:
        w &= np.asarray(dates < hi)
    return w


def clustered(v, block):
    """t-value of the plain average of v when everything inside one block may move together. The blocks are
    only used for the uncertainty. Averaging per block first would flatter ideas that buy a fall: a dip that
    bounces is one trade, a dip that goes on is many, all in the same week (Dec 23)."""
    if len(v) < 3:
        return 0.0
    avg = v.mean()
    r = np.bincount(block - block.min(), v - avg)
    se = (r @ r) ** 0.5 / len(v)
    return float(avg / se) if se > 0 else 0.0


def tstat(df, col, hold):
    """The weaker of two views: every trade counts the same, and every day counts the same (59 trades on one
    morning are one event). A block is a week, or the holding time if that is longer."""
    k = max(5, hold)
    day = df.groupby("t")[col].mean()
    return min(clustered(df[col].to_numpy("float64"), (df.t // k).to_numpy()), clustered(day.to_numpy("float64"), day.index.to_numpy() // k))


def stats(df, hold):
    if df.empty:
        return dict(trades=0, days=0, win=None, avg=None, edge=None, tstat=None)
    day = df.groupby("date")[["net", "edge"]].mean()
    curve = (df.net * df.w).groupby(df.date).sum().cumsum()        # return on the whole account
    yrs = max((df.date.max() - df.date.min()).days / 365.25, 0.25)
    r = dict(trades=len(df), days=len(day), win=(df.net > 0).mean() * 100, avg=df.net.mean(), median=df.net.median(),
             edge=df.edge.mean(), avg_day=day.net.mean(), edge_day=day.edge.mean(),
             tstat=min(tstat(df, "net", hold), tstat(df, "edge", hold)), t_net=tstat(df, "net", hold), t_edge=tstat(df, "edge", hold),
             worst=df.net.min(), best=df.net.max(), per_year=curve.iloc[-1] / yrs,
             drawdown=float((curve - curve.cummax().clip(lower=0)).min()), trades_month=len(df) / yrs / 12)
    return {k: (int(v) if k in ("trades", "days") else round(float(v), 3)) for k, v in r.items()}


def years(df):
    g = df.groupby(df.date.dt.year).net
    return [dict(y=int(y), n=int(len(x)), avg=round(float(x.mean()), 3), win=round(float((x > 0).mean() * 100), 1)) for y, x in g]


def curve(df, hold, points=160):
    if df.empty:
        return []
    c = (df.net * df.w).groupby(df.date).sum().cumsum()
    c = c.iloc[np.unique(np.linspace(0, len(c) - 1, min(points, len(c))).astype(int))]
    return [dict(d=str(d.date()), v=round(float(v), 2)) for d, v in c.items()]


FEATURES = {"momentum", "gap", "pre_gap", "intraday", "close_in_range", "vol20", "rvol", "dvol20", "from_high", "from_low",
            "vs_ma50", "vs_ma200", "overnight20", "intraday20", "down_days", "up_days",
            "shock", "range", "squeeze", "rel5", "rel20", "max20"} | {f"ret{n}" for n in (1, 2, 3, 5, 10, 20, 60, 120, 250)} | FILED | SHORT
CALENDAR = {"dow", "month", "day_of_month", "days_to_month_end"}


def validate(s, lab=Lab):
    """Specs also come from the AI rounds, so anything unknown is refused with a clear message."""
    assert s.get("side") in ("long", "short"), "side must be long or short"
    inside = set()
    if s.get("clock"):
        import intraday
        assert s.get("entry") == "clock", "a spec with a clock needs entry clock"
        intraday.validate(s)
        inside = intraday.FEATURES
    else:
        assert s.get("entry") in ("open", "close") or s.get("entry") == "dip" and lab.dips, "entry must be open or close"
        assert (s["entry"] == "dip") == ("dip" in s), "entry dip needs dip, how deep the fall must be, and only that entry has it"
        assert s["entry"] != "dip" or isinstance(s["dip"], (int, float)) and 0.5 <= s["dip"] <= 5 and s["side"] == "long", "a dip is bought, 0.5 to 5 normal days deep"
        e = s.get("exit") or {}
        assert e.get("at") in ("open", "close") and isinstance(e.get("days"), int) and 0 <= e["days"] <= 120, "bad exit"
        assert not (e["days"] == 0 and (s["entry"] == "close" or e["at"] == "open")), "exit must be after entry"
    assert s.get("when") or (s.get("universe") or {}).get("symbols"), "a stock strategy needs at least one condition"
    for c in s.get("when", []):
        assert len(c) == 3, f"condition needs 3 parts: {c}"
        name, op, val = c
        fund, _, base = name.rpartition(".")
        assert not fund or fund in lab.leads, f"unknown fund {fund}"
        assert name in CALENDAR or name == "breadth" or base in FEATURES or base in inside or base in lab.extra, f"unknown feature {name}"
        assert op in ("<", "<=", ">", ">=", "=") or (op == "in" and name in CALENDAR and isinstance(val, list)), f"bad test {op}"
        assert op == "in" or isinstance(val, (int, float)), f"value must be a number: {c}"
    r = s.get("rank")
    assert r is None or (r[0] in FEATURES | lab.extra and r[1] in ("high", "low")), "bad rank"
    assert isinstance(s.get("max_per_day", 20), int) and 1 <= s.get("max_per_day", 20) <= 200, "bad max_per_day"


def spec_hash(s):
    keep = {k: s[k] for k in ("market", "side", "entry", "dip", "clock", "chart", "setting", "exit", "when", "universe", "rank", "max_per_day") if s.get(k)}
    keep["when"] = sorted(keep.get("when", []), key=str)
    return hashlib.sha256(json.dumps(keep, sort_keys=True).encode()).hexdigest()[:16]
