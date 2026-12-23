"""Ten years of daily prices from Alpaca (all US exchanges, real trades), delisted stocks included.

The free plan allows 200 requests a minute, shared with Alfredo. The desk takes at most 45 and
stops during the first 3 minutes of every quarter hour, when Alfredo scans, and from 9:20 to 9:50 New York time.
The big monthly download only runs at the weekend (Dec 22: a backtest
at full speed left 7 overnight scans half blind).
"""
import json, os, re, shutil, time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

HOME = Path(os.getenv("DESK_DATA", str(Path.home() / "deskdata")))
START = "2016-01-01"
FIELDS = ("o", "h", "l", "c", "dv")                # dv = dollars traded
PER_MIN = 45
MIN_MONTH_DOLLARS = 200e6                          # ever ~$10M a day: smaller names are never tradable here
REBUILD_DAYS = 30
FUNDS = ["SPY", "QQQ", "IWM", "DIA", "TLT", "IEF", "GLD", "SLV", "USO", "HYG", "SMH", "XBI", "KRE", "XLB", "XLC",
         "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY", "EEM", "EFA", "UUP", "VNQ", "ARKK"]
IS_FUND = re.compile(r"\b(ETF|ETFs|ETN|ETNs|Fund|Funds|iShares|ProShares|Direxion|SPDR|Leveraged|Bull|Bear|Vanguard|"
                     r"Invesco|WisdomTree|GraniteShares|2X|3X|Index|iPath|VelocityShares|YieldMax|Grayscale|Bitwise)\b", re.I)
NOT_STOCK = re.compile(r"\b(Warrants?|Units?|Rights?|Preferred|Pfd|Notes?|Debentures?|Subordinated)\b", re.I)
_last = [0.0]


def headers():
    return {"APCA-API-KEY-ID": os.getenv("ALPACA_KEY_ID", "").strip(),
            "APCA-API-SECRET-KEY": os.getenv("ALPACA_SECRET_KEY", "").strip()}


def busy():
    """True while Alfredo scans, and around the opening bell, when Gianno buys back his shorts."""
    ny = pd.Timestamp.now(tz="America/New_York")
    return ny.minute % 15 < 3 or (ny.dayofweek < 5 and 9 * 60 + 20 <= ny.hour * 60 + ny.minute < 9 * 60 + 50)


def polite_wait():
    while busy():
        time.sleep(5)
    wait = _last[0] + 60 / PER_MIN - time.time()
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.time()


def get(url, **params):
    for attempt in range(8):
        polite_wait()
        try:
            r = requests.get(url, params=params, headers=headers(), timeout=60)
        except requests.RequestException:
            time.sleep(10)
            continue
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(20 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("Alpaca did not answer after 8 tries")


def bars(symbols, timeframe, start, end=None, adjustment="all"):
    """Yields (symbol, [bar, ...]) pages. `end` stays 20 minutes back: the free plan blocks newer data."""
    end = end or (pd.Timestamp.now(tz="UTC") - pd.Timedelta(minutes=20)).isoformat()
    token = None
    while True:
        p = dict(symbols=",".join(symbols), timeframe=timeframe, start=start, end=end, feed="sip",
                 limit=10000, adjustment=adjustment)
        if token:
            p["page_token"] = token
        j = get("https://data.alpaca.markets/v2/stocks/bars", **p)
        yield from (j.get("bars") or {}).items()
        token = j.get("next_page_token")
        if not token:
            return


def stock_list():
    """Common stocks, active and delisted, plus a fixed list of big funds."""
    seen, delisted = {}, set()
    for status in ("active", "inactive"):
        for a in get("https://paper-api.alpaca.markets/v2/assets", status=status, asset_class="us_equity"):
            s, name = a["symbol"], a.get("name") or ""
            if s in seen or a.get("exchange") not in ("NYSE", "NASDAQ", "ARCA", "AMEX", "BATS"):
                continue
            if not re.fullmatch(r"[A-Z]{1,5}", s) or IS_FUND.search(name) or NOT_STOCK.search(name):
                continue
            seen[s] = name
            if status == "inactive":
                delisted.add(s)
    for f in FUNDS:
        seen[f] = "fund"
        delisted.discard(f)
    return list(seen), delisted


class Panel:
    """dates x symbols tables. Prices are adjusted for splits and dividends."""

    def __init__(self, dates, syms, data, meta):
        self.dates, self.syms, self.meta = pd.DatetimeIndex(dates), list(syms), meta
        for f in FIELDS:
            setattr(self, f, data[f])
        self.raw = data.get("raw")                 # the close people really saw that day, before later splits
        self.ix = {s: i for i, s in enumerate(self.syms)}
        self.is_fund = np.array([s in FUNDS for s in self.syms])

    def save(self):
        HOME.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(HOME / "panel.npz", dates=self.dates.values.astype("datetime64[D]"),
                            syms=np.array(self.syms), raw=self.raw, **{f: getattr(self, f) for f in FIELDS})
        (HOME / "meta.json").write_text(json.dumps(self.meta))

    @classmethod
    def load(cls):
        if not (HOME / "panel.npz").exists():
            return None
        z = np.load(HOME / "panel.npz", allow_pickle=False)
        return cls(z["dates"], z["syms"].tolist(), {f: z[f] for f in z.files if f not in ("dates", "syms")}, json.loads((HOME / "meta.json").read_text()))


def _fill(store, sym, bs, day_ix):
    """Write one symbol's bars into the store {field: {sym: column}}."""
    col = store.setdefault(sym, {f: np.full(len(day_ix), np.nan, "float32") for f in FIELDS})
    for b in bs:
        i = day_ix.get(b["t"][:10])
        if i is not None:
            col["o"][i], col["h"][i], col["l"][i], col["c"][i] = b["o"], b["h"], b["l"], b["c"]
            col["dv"][i] = b["v"] * b.get("vw", b["c"])


def _clean(p):
    """A 6x jump or 90% drop between two bars is nearly always a broken adjustment or a reused
    ticker, so the day and the 5 around it are blanked. Returns how many were found."""
    r = p.c[1:] / p.c[:-1]
    g = p.o[1:] / p.c[:-1]
    bad = (r > 6) | (r < 0.1) | (g > 6) | (g < 0.1)
    t, s = np.nonzero(np.nan_to_num(bad))
    for i, j in zip(t, s):
        for f in FIELDS:
            getattr(p, f)[max(0, i - 1):i + 5, j] = np.nan
    return len(t)


def opening_minutes(day, symbols):
    """What was really paid in the first five minutes of a day: {symbol: average traded price}."""
    st = pd.Timestamp(f"{day} 09:30").tz_localize("America/New_York")
    out = {}
    for s, bs in bars(symbols, "1Min", st.tz_convert("UTC").isoformat(), (st + pd.Timedelta(minutes=4, seconds=59)).tz_convert("UTC").isoformat()):
        v = sum(b["v"] for b in bs) + out.get(s, (0, 0))[1]
        out[s] = (sum(b["v"] * b["vw"] for b in bs) + out.get(s, (0, 0))[0], v)
    return {s: a / v for s, (a, v) in out.items() if v}


def by_ten_to_four(fund):
    """What was known at 15:50 New York time, the last moment to send an order for the closing auction:
    {day: (price, high so far, low so far, dollars so far)}."""
    out = {}
    for _, bs in bars([fund], "10Min", START):
        for b in bs:
            t = pd.Timestamp(b["t"]).tz_convert("America/New_York")
            if not 570 <= t.hour * 60 + t.minute <= 940:       # bars that start 9:30 to 15:40
                continue
            d = str(t.date())
            _, h, l, v = out.get(d, (0, 0, float("inf"), 0))
            out[d] = (b["c"], max(h, b["h"]), min(l, b["l"]), v + b["v"] * b["vw"])
    return out


def easy_to_borrow():
    return {a["symbol"] for a in get("https://paper-api.alpaca.markets/v2/assets", status="active", asset_class="us_equity")
            if a.get("shortable") and a.get("easy_to_borrow")}


def trading_days(last=None):
    j = get("https://paper-api.alpaca.markets/v2/calendar", start=START, end=str(last or pd.Timestamp.now(tz="America/New_York").date()))
    now = pd.Timestamp.now(tz="America/New_York")
    done = [d["date"] for d in j if pd.Timestamp(f"{d['date']} {d['close']}").tz_localize("America/New_York")
            + pd.Timedelta(minutes=30) < now]          # only finished sessions, never a half day of prices
    return done


def _download(keep, days, adjustment, log):
    """Daily bars for a list of stocks. Every finished batch is kept, so a run that is cut off
    continues where it stopped."""
    parts = HOME / "parts" / adjustment
    parts.mkdir(parents=True, exist_ok=True)
    ix, store = {d: i for i, d in enumerate(days)}, {}
    for i in range(0, len(keep), 100):
        part = parts / f"{i}.npz"
        if part.exists():
            z = np.load(part, allow_pickle=False)
            store.update({s: {f: z[f][:, k] for f in FIELDS} for k, s in enumerate(z["syms"].tolist())})
            continue
        new = {}
        for s, bs in bars(keep[i:i + 100], "1Day", START, adjustment=adjustment):
            _fill(new, s, bs, ix)
        got = sorted(new)
        if got:
            np.savez(parts / "tmp.npz", syms=np.array(got), **{f: np.column_stack([new[s][f] for s in got]) for f in FIELDS})
            (parts / "tmp.npz").rename(part)
        store.update(new)
        if i % 500 == 0:
            log(f"{'real' if adjustment == 'raw' else 'adjusted'} daily prices {i} of {len(keep)} stocks")
    return store


def _raw_close(store, syms, n):
    none = np.full(n, np.nan, "float32")
    return np.column_stack([store[s]["c"] if s in store else none for s in syms])


def build(log=print):
    """About 90 minutes of polite downloading. Batches older than 2 days are thrown away."""
    plan = HOME / "parts" / "plan.json"
    if plan.exists() and time.time() - json.loads(plan.read_text())["at"] < 2 * 86400:
        j = json.loads(plan.read_text())
        keep, delisted, days = j["keep"], set(j["delisted"]), j["days"]
        log(f"continuing an unfinished download of {len(keep)} stocks")
    else:
        shutil.rmtree(HOME / "parts", ignore_errors=True)
        (HOME / "parts").mkdir(parents=True)
        keep, delisted = liquid_ever(log)
        days = trading_days()
        plan.write_text(json.dumps(dict(at=time.time(), keep=keep, delisted=sorted(delisted), days=days)))
    store = _download(keep, days, "all", log)
    got = sorted(store)
    raw = _raw_close(_download(keep, days, "raw", log), got, len(days))
    p = Panel(days, got, {f: np.column_stack([store[s][f] for s in got]) for f in FIELDS} | dict(raw=raw), {})
    p.meta = dict(source="alpaca-sip", built=days[-1], delisted=len(delisted & set(got)), cleaned=_clean(p))
    p.save()
    shutil.rmtree(HOME / "parts", ignore_errors=True)
    return p


def liquid_ever(log):
    syms, delisted = stock_list()
    log(f"{len(syms)} symbols listed, {len(delisted)} of them delisted")
    keep = set(FUNDS)
    for i in range(0, len(syms), 200):              # monthly bars first: cheap way to skip tiny stocks
        for s, bs in bars(syms[i:i + 200], "1Month", START):
            if any(b["v"] * b.get("vw", b["c"]) >= MIN_MONTH_DOLLARS for b in bs):
                keep.add(s)
    log(f"{len(keep)} were liquid at some point")
    return sorted(keep), delisted


def update(p, log=print):
    """Add finished sessions. A stock whose past prices moved (split, dividend) is downloaded again."""
    days = trading_days()
    new = [d for d in days if d > str(p.dates[-1].date())]
    if not new:
        return p
    n_old = len(p.dates)
    pad = lambda a: np.vstack([a, np.full((len(new), a.shape[1]), np.nan, "float32")])
    p = Panel(list(p.dates.strftime("%Y-%m-%d")) + new, p.syms, {f: pad(getattr(p, f)) for f in (*FIELDS, "raw")}, p.meta)
    alive = [s for s, ok in zip(p.syms, np.isfinite(p.c[max(0, n_old - 15):n_old]).any(axis=0)) if ok]
    ix = {d: i for i, d in enumerate(p.dates.strftime("%Y-%m-%d"))}
    start = str(p.dates[max(0, n_old - 5)].date())
    redo = []

    def put(cols):
        for s, col in cols.items():
            j, rows = p.ix[s], np.isfinite(col["c"])
            for f in FIELDS:
                getattr(p, f)[rows, j] = col[f][rows]

    for i in range(0, len(alive), 200):
        fresh = {}
        for s, bs in bars(alive[i:i + 200], "1Day", start):
            _fill(fresh, s, bs, ix)
        for s, col in fresh.items():
            old = p.c[:n_old, p.ix[s]]
            both = np.isfinite(old) & np.isfinite(col["c"][:n_old])
            if both.any() and np.nanmax(np.abs(col["c"][:n_old][both] / old[both] - 1)) > 0.0005:
                redo.append(s)
        put({s: c for s, c in fresh.items() if s not in redo})
    real = {}
    for i in range(0, len(alive), 200):
        for s, bs in bars(alive[i:i + 200], "1Day", start, adjustment="raw"):
            _fill(real, s, bs, ix)
    for s, col in real.items():
        ok = np.isfinite(col["c"])
        p.raw[ok, p.ix[s]] = col["c"][ok]
    for i in range(0, len(redo), 100):
        fresh = {}
        for s, bs in bars(redo[i:i + 100], "1Day", START):
            _fill(fresh, s, bs, ix)
        put(fresh)
    log(f"{len(new)} new sessions, {len(alive)} live stocks, {len(redo)} re-adjusted")
    p.meta["cleaned"] = p.meta.get("cleaned", 0) + _clean(p)
    p.save()
    return p


def panel(log=print):
    p = Panel.load()
    age = 999 if p is None else (pd.Timestamp.now() - pd.Timestamp(p.meta["built"])).days
    weekend = pd.Timestamp.now(tz="America/New_York").dayofweek >= 5
    if p is None or (age > REBUILD_DAYS and weekend):
        try:
            return build(log)
        except Exception:
            if p is None:
                raise
            log("rebuild failed, updating the old prices instead")
    if p.raw is None:                              # a price file from before the real closes were kept
        days = list(p.dates.strftime("%Y-%m-%d"))
        p.raw = _raw_close(_download(p.syms, days, "raw", log), p.syms, len(days))
        p.save()
        shutil.rmtree(HOME / "parts", ignore_errors=True)
    return update(p, log)
