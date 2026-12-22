"""Ten years of daily prices from Alpaca (all US exchanges, real trades), delisted stocks included.

The free plan allows 200 requests a minute, shared with Alfredo. The desk takes at most 45 and
stops during the first 3 minutes of every quarter hour, when Alfredo scans (Dec 22: a backtest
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


def polite_wait():
    while time.localtime().tm_min % 15 < 3:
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
        self.ix = {s: i for i, s in enumerate(self.syms)}
        self.is_fund = np.array([s in FUNDS for s in self.syms])

    def save(self):
        HOME.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(HOME / "panel.npz", dates=self.dates.values.astype("datetime64[D]"),
                            syms=np.array(self.syms), **{f: getattr(self, f) for f in FIELDS})
        (HOME / "meta.json").write_text(json.dumps(self.meta))

    @classmethod
    def load(cls):
        if not (HOME / "panel.npz").exists():
            return None
        z = np.load(HOME / "panel.npz", allow_pickle=False)
        return cls(z["dates"], z["syms"].tolist(), {f: z[f] for f in FIELDS}, json.loads((HOME / "meta.json").read_text()))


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


def trading_days(last=None):
    j = get("https://paper-api.alpaca.markets/v2/calendar", start=START, end=str(last or pd.Timestamp.now(tz="America/New_York").date()))
    now = pd.Timestamp.now(tz="America/New_York")
    done = [d["date"] for d in j if pd.Timestamp(f"{d['date']} {d['close']}").tz_localize("America/New_York")
            + pd.Timedelta(minutes=30) < now]          # only finished sessions, never a half day of prices
    return done


def build(log=print):
    """About an hour of polite downloading. Every finished batch is kept, so a run that is cut off
    continues where it stopped (batches older than 2 days are thrown away)."""
    parts, plan = HOME / "parts", HOME / "parts" / "plan.json"
    if plan.exists() and time.time() - json.loads(plan.read_text())["at"] < 2 * 86400:
        j = json.loads(plan.read_text())
        keep, delisted, days = j["keep"], set(j["delisted"]), j["days"]
        log(f"continuing an unfinished download of {len(keep)} stocks")
    else:
        shutil.rmtree(parts, ignore_errors=True)
        parts.mkdir(parents=True)
        keep, delisted = liquid_ever(log)
        days = trading_days()
        plan.write_text(json.dumps(dict(at=time.time(), keep=keep, delisted=sorted(delisted), days=days)))
    ix, store = {d: i for i, d in enumerate(days)}, {}
    for i in range(0, len(keep), 100):
        part = parts / f"{i}.npz"
        if part.exists():
            z = np.load(part, allow_pickle=False)
            for k, s in enumerate(z["syms"].tolist()):
                store[s] = {f: z[f][:, k] for f in FIELDS}
            continue
        new = {}
        for s, bs in bars(keep[i:i + 100], "1Day", START):
            _fill(new, s, bs, ix)
        got = sorted(new)
        if got:
            np.savez(parts / "tmp.npz", syms=np.array(got), **{f: np.column_stack([new[s][f] for s in got]) for f in FIELDS})
            (parts / "tmp.npz").rename(part)
        store.update(new)
        if i % 500 == 0:
            log(f"daily prices {i} of {len(keep)} stocks")
    got = sorted(store)
    p = Panel(days, got, {f: np.column_stack([store[s][f] for s in got]) for f in FIELDS}, {})
    p.meta = dict(source="alpaca-sip", built=days[-1], delisted=len(delisted & set(got)), cleaned=_clean(p))
    p.save()
    shutil.rmtree(parts, ignore_errors=True)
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
    p = Panel(list(p.dates.strftime("%Y-%m-%d")) + new, p.syms, {f: pad(getattr(p, f)) for f in FIELDS}, p.meta)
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
    if p is None or (pd.Timestamp.now() - pd.Timestamp(p.meta["built"])).days > REBUILD_DAYS:
        try:
            return build(log)
        except Exception:
            if p is None:
                raise
            log("rebuild failed, updating the old prices instead")
    return update(p, log)
