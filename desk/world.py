"""Cappucino's markets, everything that is not a share, on the same test bench as the stocks.

coins    every coin ever traded against the dollar on Binance since 2017, dead ones included (public files on
         data.binance.vision). A day runs from midnight to midnight UTC and never closes, so tonight's close is
         tomorrow's open. `funding` = what buyers of perpetual futures pay sellers a day.
futures  currencies, metals, energy, crops and bonds since 2007, through US-listed funds that hold them (Yahoo).
         A fund's price already contains the cost of rolling futures and the foreign interest, which a chart of the
         raw future or the currency pair hides. `crowd` = where big speculators stand (US regulator, weekly).

Funds cost what a CFD account pays: the spread, plus interest for every night a trade is held. Coins are bought or shorted on an
exchange with leverage: the fee and slippage, plus the real funding, which one side pays to the other.
Trades start at the next open after the signal. Nothing here uses Alpaca, so it never gets in Alfredo's way.
"""
import csv, io, json, re, time, zipfile
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import requests

import lab as L
import sweep
from prices import FIELDS, HOME, Panel

UA = {"User-Agent": "Mozilla/5.0"}
CURRENCIES = ["FXE", "FXB", "FXY", "FXF", "FXC", "FXA"]
METALS = ["GLD", "SLV", "PPLT", "PALL", "CPER"]
ENERGY = ["USO", "BNO", "UNG"]
CROPS = ["CORN", "WEAT", "SOYB", "DBA"]
BONDS = ["TLT", "IEF", "TIP", "LQD", "HYG", "EMB"]
TRADED = CURRENCIES + METALS + ENERGY + CROPS + BONDS
SPREAD = {**dict.fromkeys(CURRENCIES, 0.03), **dict.fromkeys(BONDS, 0.05), **dict.fromkeys(ENERGY, 0.08), **dict.fromkeys(CROPS, 0.20),
          "GLD": 0.04, "SLV": 0.10, "PPLT": 0.20, "PALL": 0.40, "CPER": 0.10, "UNG": 0.30}      # % per round trip
WATCHED = {"SPY": "SPY", "UUP": "UUP", "VIX": "^VIX"}                                             # signals only, not traded
MARKUP = 2.5                                       # % a year the broker adds on top of the interest rate, on both sides
COIN_NIGHT = 0.03                                  # funding on a normal day, %. Assumed against both sides when the real one is not known
COT = dict(GLD="088691", SLV="084691", PPLT="076651", PALL="075651", CPER="085692", USO="067651", BNO="067651", UNG="023651", CORN="002602",
           WEAT="001602", SOYB="005602", TLT="020601", IEF="043602", FXE="099741", FXB="096742", FXY="097741", FXF="092741", FXC="090741", FXA="232741")
COT_LATE = [("2013-10-01", "2013-11-15"), ("2018-12-20", "2019-03-10"), ("2025-10-01", "2026-01-15")]     # shutdowns: reports came out weeks late

BUCKET = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
STABLE = set("USDC BUSD TUSD USDP PAX FDUSD DAI USDS USDSB SUSD UST USTC EUR GBP AUD AEUR EURI XUSD USD1 BFUSD USDE RLUSD USDT PAXG XAUT WBTC WBETH BNSOL U RWUSD".split())
REBUILD_DAYS = 25
TOKEN_STOCKS = 20605                               # June 1, 2026: from then on Binance also lists US stocks as "coins" (NVDAB, TSLAB)


class World(L.Lab):
    """One of the two markets. `side_data` holds the extra tables: funding or crowd, and the interest rate."""
    extra = frozenset({"funding", "crowd"})

    def __init__(self, panel, market, more):
        super().__init__(panel)
        self.name = market
        d = panel.dates
        if market == "coins":
            self.what, self.tide, self.tide_name, self.calm, self.leads = "coins", "btc", "Bitcoin", 2.5, {"btc", "eth"}
            self.cal = dict(dow=d.dayofweek.to_numpy() + 1, month=d.month.to_numpy(), day_of_month=d.day.to_numpy(),
                            days_to_month_end=(d.days_in_month - d.day).to_numpy() + 1)
            self.traded = set(panel.syms)
            f = more["funding"]                      # % a day, what buyers paid sellers that day
            self._f["funding"] = pd.DataFrame(f).rolling(7, min_periods=5).mean().to_numpy("float32")
            # what buyers pay sellers when positive, and the other way round
            self.night = {s: np.vstack([np.zeros((1, f.shape[1])), np.cumsum(np.where(np.isfinite(f), k * f, COIN_NIGHT), 0)]) for s, k in (("long", 1), ("short", -1))}
        else:
            self.what, self.leads, self.traded = "funds", {s.lower() for s in panel.syms}, set(TRADED)
            self._f["crowd"], self.rate = more["crowd"], more["rate"]

    def eligible(self, min_dvol):
        if self.name == "futures":
            return np.isfinite(self.p.c) & np.array([s in self.traded for s in self.p.syms])
        if (key := f"ok{min_dvol}") not in self._f:
            with np.errstate(all="ignore"):
                self._f[key] = self.feat("typical_dvol") * 1e6 >= min_dvol
        return self._f[key]

    def paid(self, spec, days, stocks):
        if not len(days):
            return 0.0
        if self.name == "coins":
            return np.maximum(self.cost(days, stocks), 0.15)
        return np.array([SPREAD.get(s, 0.0) for s in self.p.syms])[stocks]

    def interest(self, spec, days, stocks):
        ex, days = spec["exit"], np.asarray(days, int)
        if self.name == "coins":                    # a coin day closes at midnight, so even one day pays a night
            paid = self.night[spec["side"]]
            return paid[np.minimum(days + ex["days"] + (ex["at"] == "close"), len(paid) - 1), stocks] - paid[days, stocks]
        d = self.p.dates.values.astype("datetime64[D]").astype(int)
        nights = d[np.minimum(days + ex["days"], len(d) - 1)] - d[days]
        # buying costs the interest rate plus the markup, shorting earns the rate minus the markup
        side = 1 if spec["side"] == "long" else -1
        return nights / 365 * (MARKUP + side * self.rate[np.maximum(days - 1, 0)])

    def share(self, spec, cap, n):
        syms = (spec.get("universe") or {}).get("symbols")
        return 1 / min(cap * max(n, 1), len(syms)) if syms else 1 / (cap * max(n, 1))

    def trades(self, spec, final=False):
        syms = (spec.get("universe") or {}).get("symbols")
        assert spec.get("market") == self.name, f"this idea belongs to the market {spec.get('market')}"
        assert spec.get("entry") == "open", "Cappucino's trades start at the next open"
        assert syms or self.name == "coins", "name the funds to trade"
        assert not syms or set(syms) <= self.traded, f"not traded here: {set(syms or ()) - self.traded}"
        assert not any(c[0].split(".")[-1] == "gap" for c in spec.get("when", [])), "gaps are not reliable here"
        return super().trades(spec, final)


# ---- coins ----
def _session():
    s = requests.Session()
    s.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=40, max_retries=3))
    return s


def _list(s, prefix):
    out, mark = [], ""
    while True:
        r = s.get(BUCKET, params=dict(prefix=prefix, delimiter="/", marker=mark), timeout=40)
        r.raise_for_status()
        t = r.content.decode("utf-8")
        out += re.findall(r"<CommonPrefixes><Prefix>([^<]+)", t) + re.findall(r"<Key>([^<]+\.zip)<", t)
        if "<IsTruncated>true" not in t:
            return out
        nxt = re.findall(r"<NextMarker>([^<]+)", t)
        mark = nxt[0] if nxt else re.findall(r"<Key>([^<]+)<", t)[-1]


def _rows(s, key):
    r = s.get(f"{BUCKET}/{key}", timeout=40)
    r.raise_for_status()
    z = zipfile.ZipFile(io.BytesIO(r.content))
    return [x for x in csv.reader(io.StringIO(z.read(z.namelist()[0]).decode())) if x and x[0][:1].isdigit()]


def _day(ms):
    ms = int(ms)
    return (ms // 1000 if ms > 1e14 else ms) // 86_400_000          # files since 2025 count in microseconds


def is_coin(base, known):
    """Not a stable coin, a wrapped coin, or one of Binance's leveraged tokens (BTCUP, ETHBEAR)."""
    if base in STABLE or not re.fullmatch(r"[A-Z0-9]{1,15}", base):
        return False
    return not any(base.endswith(x) and (base[:-len(x)] in known or not base[:-len(x)]) for x in ("UP", "DOWN", "BULL", "BEAR"))


def split_relaunches(days, close):
    """A ticker that stops and comes back at a wildly different price is another coin (Luna in 2022) or a
    redenomination. Returns the places where a new life starts. A crash while trading goes on is real and stays."""
    return [i for i in range(1, len(days)) if days[i] - days[i - 1] > 1 and not 1 / 3 < close[i] / close[i - 1] < 3]


def coins_build(log):
    s = _session()
    bases = [x.split("/")[-2][:-4] for x in _list(s, "data/spot/monthly/klines/") if x.endswith("USDT/")]
    bases = [b for b in bases if is_coin(b, set(bases))]
    with ThreadPoolExecutor(32) as ex:
        files = list(ex.map(lambda b: [f for f in _list(s, f"data/spot/monthly/klines/{b}USDT/1d/")], bases))
        log(f"coins: {len(bases)} coins, {sum(map(len, files))} files")
        got = list(ex.map(lambda f: _rows(s, f), [f for fs in files for f in fs]))
        it, bars = iter(got), {}
        for b, fs in zip(bases, files):
            rows = {_day(r[0]): [float(r[k]) for k in (1, 2, 3, 4, 7)] for f in fs for r in next(it)}
            if rows and not (b.endswith("B") and min(rows) >= TOKEN_STOCKS):
                bars[b] = rows
        fut = {x.split("/")[-2] for x in _list(s, "data/futures/um/monthly/fundingRate/")}
        pairs = [(b, p) for b in bars for p in (f"{b}USDT", f"1000{b}USDT") if p in fut]
        files = list(ex.map(lambda x: _list(s, f"data/futures/um/monthly/fundingRate/{x[1]}/"), pairs))
        got = iter(list(ex.map(lambda f: _rows(s, f), [f for fs in files for f in fs])))
        paid = {}
        for (b, _), fs in zip(pairs, files):
            for f in fs:
                for r in next(got):
                    paid.setdefault(b, {}).setdefault(_day(int(r[0]) + 1000), []).append(float(r[2]) * 100)
    log(f"coins: funding for {len(paid)} of them")
    return bars, {b: {d: sum(v) for d, v in x.items()} for b, x in paid.items()}


def coins_tail(bars, log):
    """The current month, from Binance's public price address. Only finished days."""
    s, today = _session(), int(time.time() // 86400)
    last = max(max(r) for r in bars.values())
    alive = [b for b, r in bars.items() if max(r) >= last - 2]

    def one(b):
        r = s.get("https://data-api.binance.vision/api/v3/klines", timeout=30,
                  params=dict(symbol=b + "USDT", interval="1d", startTime=(max(bars[b]) - 1) * 86_400_000, limit=100))
        return b, r.json() if r.ok else []
    with ThreadPoolExecutor(8) as ex:
        n = 0
        for b, rows in ex.map(one, alive):
            new = {_day(x[0]): [float(x[k]) for k in (1, 2, 3, 4, 7)] for x in rows if _day(x[0]) < today}
            bars[b].update(new)
            n += bool(new)
    log(f"coins: {n} of {len(alive)} living coins up to date")


def coins_panel(bars, paid):
    first = min(min(r) for r in bars.values())
    T = max(max(r) for r in bars.values()) - first + 1
    cols, syms, fund = [], [], []
    for b, rows in sorted(bars.items()):
        days = sorted(rows)
        cuts = [0, *split_relaunches(days, [rows[d][3] for d in days]), len(days)]
        for k, (i, j) in enumerate(zip(cuts, cuts[1:])):
            a, f = np.full((T, 5), np.nan, "float32"), np.full(T, np.nan, "float32")
            for d in days[i:j]:
                a[d - first] = rows[d]
                f[d - first] = paid.get(b, {}).get(d, np.nan)
            cols.append(a)
            fund.append(f)
            syms.append(b if k == len(cuts) - 2 else f"{b}.OLD{k + 1}")
    data = {f: np.column_stack([c[:, k] for c in cols]) for k, f in enumerate(FIELDS)}
    dates = pd.date_range(pd.Timestamp(first, unit="D"), periods=T)
    return Panel(dates, syms, dict(data, raw=data["c"]), {}), dict(funding=np.column_stack(fund))


def coins(log=print):
    box = HOME / "coins.json"
    st = json.loads(box.read_text()) if box.exists() else None
    if not st or time.time() - st["built"] > REBUILD_DAYS * 86400:
        bars, paid = coins_build(log)
        st = dict(built=time.time())
    else:
        bars, paid = ({b: {int(d): v for d, v in r.items()} for b, r in st[k].items()} for k in ("bars", "paid"))
    coins_tail(bars, log)
    HOME.mkdir(parents=True, exist_ok=True)
    box.write_text(json.dumps(dict(built=st["built"], bars=bars, paid=paid)))
    return World(*_with(coins_panel(bars, paid), "coins"))


def _with(made, market):
    return made[0], market, made[1]


# ---- currencies, metals, energy, crops, bonds ----
def yahoo(symbol):
    for wait in (3, 15, 40, 0):
        r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}", headers=UA, timeout=40,
                         params=dict(period1=1136073600, period2=int(time.time()), interval="1d", events="div,split"))
        if r.ok or not wait:
            break
        time.sleep(wait)
    r.raise_for_status()
    x = r.json()["chart"]["result"][0]
    q = x["indicators"]["quote"][0]
    d = pd.to_datetime(x["timestamp"], unit="s", utc=True).tz_convert("America/New_York").normalize().tz_localize(None)
    df = pd.DataFrame({k: q[f] for k, f in (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"), ("v", "volume"))}, index=d, dtype="float64")
    df["dv"] = df.v * df.c
    k = np.array(x["indicators"]["adjclose"][0]["adjclose"], "float64") / df.c      # dividends and interest paid out count
    for f in "ohlc":
        df[f] *= k
    return df[~df.index.duplicated(keep="last")].dropna(subset=["c"])


def tidy(df):
    """Thin funds sometimes print an opening price nobody traded: such an open is blanked, and so no trade starts there."""
    prev = df.c.shift()
    odd = ((df.o / prev - 1).abs() > 0.12) & ((df.c / prev - 1).abs() < 0.05) | (df.o > df.h * 1.001) | (df.o < df.l * 0.999)
    df.loc[odd, "o"] = np.nan
    return df


def crowd(dates, syms):
    """Net position of big speculators as a share of the market, ranked 0-100 within the last 3 years.
    Tuesday's count comes out on Friday; here it is used from six days after the count."""
    rows, off = [], 0
    while True:
        r = requests.get("https://publicreporting.cftc.gov/resource/6dca-aqww.json", timeout=90, params={
            "$select": "cftc_contract_market_code as k,report_date_as_yyyy_mm_dd as d,open_interest_all as oi,noncomm_positions_long_all as a,noncomm_positions_short_all as b",
            "$where": f"report_date_as_yyyy_mm_dd>'2004-01-01' and cftc_contract_market_code in({','.join(repr(c) for c in sorted(set(COT.values())))})",
            "$order": "report_date_as_yyyy_mm_dd,cftc_contract_market_code", "$limit": 20000, "$offset": off})
        r.raise_for_status()
        rows += r.json()
        if len(r.json()) < 20000:
            break
        off += 20000
    df = pd.DataFrame(rows)
    df["d"] = pd.to_datetime(df.d)
    df["net"] = (df.a.astype(float) - df.b.astype(float)) / df.oi.astype(float)
    net = df.pivot_table(index="d", columns="k", values="net").resample("W-TUE").last()
    rank = net.rolling(156, min_periods=100).rank(pct=True) * 100
    rank.index += pd.Timedelta(days=6)
    for a, b in COT_LATE:
        rank.loc[a:b] = np.nan
    daily = rank.reindex(dates, method="ffill", tolerance=pd.Timedelta(days=9))
    return np.column_stack([daily[COT[s]] if COT.get(s) in daily else np.full(len(dates), np.nan) for s in syms]).astype("float32")


def futures(log=print):
    names = {**{s: s for s in TRADED}, **WATCHED}
    got = {}
    for s, y in names.items():
        got[s] = tidy(yahoo(y)) if s != "VIX" else yahoo(y)
        time.sleep(0.4)
    ny = pd.Timestamp.now(tz="America/New_York")
    dates = got["SPY"].index
    dates = dates[(dates >= "2006-01-01") & ((dates < ny.normalize().tz_localize(None)) | (ny.hour >= 17))]
    syms = list(got)
    data = {f: np.column_stack([got[s][f].reindex(dates) for s in syms]).astype("float32") for f in FIELDS}
    rate = yahoo("^IRX").c.reindex(dates).ffill().bfill().clip(0, 25).to_numpy()
    log(f"funds: {len(syms)} from {dates[0].date()} to {dates[-1].date()}")
    return World(Panel(dates, syms, dict(data, raw=data["c"]), {}), "futures", dict(crowd=crowd(dates, syms), rate=rate))


# ---- his pattern machine ----
HOLDS = [("open", dict(at="close", days=0)), ("open", dict(at="close", days=2)), ("open", dict(at="close", days=6)), ("open", dict(at="close", days=20))]
COIN = [(f, op, v) for f, op, vals in [
    ("ret1", "<", (-20, -10, -5)), ("ret1", ">", (5, 10, 25)), ("ret5", "<", (-30, -15)), ("ret5", ">", (20, 50)), ("ret20", "<", (-40, -20)), ("ret20", ">", (30, 100)),
    ("ret60", "<", (-50,)), ("ret60", ">", (50, 150)), ("close_in_range", "<", (10,)), ("close_in_range", ">", (90,)), ("vol20", "<", (3,)), ("vol20", ">", (8,)),
    ("rvol", ">", (2, 5)), ("rvol", "<", (0.5,)), ("from_high", ">", (-5,)), ("from_high", "<", (-80,)), ("from_low", "<", (10,)), ("vs_ma50", "<", (-30, 0)), ("vs_ma50", ">", (0, 50)),
    ("vs_ma200", "<", (0,)), ("vs_ma200", ">", (0,)), ("down_days", ">=", (3, 5)), ("up_days", ">=", (3, 5)), ("shock", "<", (-2.5,)), ("shock", ">", (2.5,)), ("squeeze", "<", (0.4,)),
    ("rel5", "<", (-15,)), ("rel5", ">", (15,)), ("rel20", "<", (-30,)), ("rel20", ">", (30,)), ("max20", ">", (25,)), ("max20", "<", (5,)),
    ("funding", ">", (0.05, 0.1)), ("funding", "<", (0, -0.03))] for v in vals]
MOOD = [None, ("btc.vs_ma200", ">", 0), ("btc.vs_ma200", "<", 0), ("btc.vs_ma50", ">", 0), ("btc.vs_ma50", "<", 0), ("btc.ret1", "<", -3), ("btc.ret1", ">", 3),
        ("btc.ret20", ">", 10), ("btc.ret20", "<", -10), ("btc.vol20", "<", 2), ("btc.vol20", ">", 4), ("breadth", "<", 20), ("breadth", ">", 80), ("dow", "in", (6, 7)), ("dow", "=", 1)]
FUND = [(f, op, v) for f, op, vals in [
    ("shock", "<", (-2, -3)), ("shock", ">", (2, 3)), ("ret5", "<", (-4,)), ("ret5", ">", (4,)), ("ret20", "<", (-8, 0)), ("ret20", ">", (0, 8)), ("ret60", "<", (0,)), ("ret60", ">", (0,)),
    ("ret250", "<", (0, -15)), ("ret250", ">", (0, 15)), ("vs_ma200", "<", (0,)), ("vs_ma200", ">", (0,)), ("from_high", ">", (-1,)), ("from_high", "<", (-25,)), ("from_low", "<", (2,)),
    ("close_in_range", "<", (15,)), ("close_in_range", ">", (85,)), ("down_days", ">=", (3, 5)), ("up_days", ">=", (3, 5)), ("squeeze", "<", (0.5,)), ("rvol", ">", (2,)),
    ("crowd", ">", (80, 95)), ("crowd", "<", (20, 5)), ("vix.ret5", ">", (20,)), ("vix.ret5", "<", (-15,)), ("spy.ret5", "<", (-3,)), ("spy.ret5", ">", (3,)), ("spy.vs_ma200", "<", (0,)),
    ("uup.ret20", ">", (2,)), ("uup.ret20", "<", (-2,)), ("tlt.ret20", ">", (4,)), ("tlt.ret20", "<", (-4,)), ("gld.ret20", ">", (4,)), ("uso.ret20", ">", (10,)), ("uso.ret20", "<", (-10,)),
    ("dow", "=", (1, 2, 3, 4, 5)), ("days_to_month_end", "<=", (3,)), ("day_of_month", "<=", (3,))] for v in vals]


class Cells(sweep.Cells):
    holds = HOLDS

    def __init__(self, lab, fund, hold):
        super().__init__(lab, fund, hold)
        spec = dict(exit=self.exit)
        self.fees = {k: np.broadcast_to(lab.interest(dict(spec, side=s), self.t, self.s), self.t.shape) for k, s in ((1, "long"), (-1, "short"))}

    def interest(self, side, i):
        return self.fees[side][i]

    def mask(self, c):
        return super().mask(c if c[1] != "in" else (c[0], ">=", min(c[2])))         # the only list used is the weekend


def machine(market):
    import itertools

    def grid():
        H = range(len(HOLDS))
        if market == "coins":
            out = [(None, h, (c,) + ((m,) if m else ())) for h in H for c in COIN for m in MOOD]
            out += [(None, h, (a, b)) for h in H for a, b in itertools.combinations(COIN, 2) if a[0] != b[0]]
            out += [(f, h, (c,)) for f in ("BTC", "ETH") for h in H for c in COIN if not c[0].startswith("rel")]
        else:
            out = [(f, h, (c,)) for f in TRADED for h in H for c in FUND if not c[0].startswith(f.lower() + ".")]
        return [out[i] for i in np.random.default_rng(17).permutation(len(out))]

    def spec_of(item, side):
        fund, h, signals = item
        s = dict(market=market, side=side, entry="open", exit=dict(HOLDS[h][1]), when=[[f, op, list(v) if op == "in" else v] for f, op, v in signals])
        if fund:
            return dict(s, universe=dict(symbols=[fund]))
        return dict(s, rank=[signals[0][0], "high" if signals[0][1][0] == ">" else "low"])
    return sweep.Machine("coins-2" if market == "coins" else "futures-1", grid, Cells, spec_of, " on coins" if market == "coins" else " on currencies, commodities and bonds")


# ---- checks before every shift ----
def healthy(lab):
    """Is this data fit to judge anything? Returns (ok, what was found)."""
    p, now = lab.p, pd.Timestamp.now(tz="UTC").tz_localize(None).normalize()
    late = (now - p.dates[-1]).days
    n = int(lab.eligible(L.MIN_DVOL)[-1].sum())
    if lab.name == "coins":
        ok = late <= 2 and n >= 8 and len(p.syms) > 500 and {"BTC", "ETH"} <= set(p.syms)
        jump = np.nanmax(np.abs(p.o[1:] / p.c[:-1] - 1)[-900:, p.ix["BTC"]])
        ok &= bool(jump < 0.01)                      # a market that never closes opens where it closed
        return ok, f"{len(p.syms)} coins, {n} liquid now, prices to {p.dates[-1].date()}"
    ok = late <= 5 and n == len(TRADED) and np.isfinite(lab.feat("crowd")[-900:, p.ix["GLD"]]).mean() > 0.6
    return bool(ok), f"{n} of {len(TRADED)} funds, prices to {p.dates[-1].date()}"


def selftest():
    """Known answers on made-up prices: costs, interest, the entry day, dead coins, the locked months."""
    rng = np.random.default_rng(1)
    T, N = 3000, 25
    dates = pd.date_range("2018-06-01", periods=T)
    c = 50 * np.exp(np.cumsum(rng.normal(0, 0.03, (T, N)), 0))
    o = np.vstack([c[:1], c[:-1]])
    c[1500:, 5] *= 2.0                                # one coin doubles on day 1500 and falls 10% the day after
    c[1501:, 5] *= c[1500, 5] * 0.9 / c[1501, 5]
    o[1501, 5] = c[1500, 5]
    o[1502:, 5] = c[1501:-1, 5]
    data = dict(o=o, c=c, h=np.maximum(o, c), l=np.minimum(o, c), dv=np.full((T, N), 5e7), raw=c)
    p = Panel(dates, ["BTC", "ETH"] + [f"X{i}" for i in range(2, N)], {k: v.astype("float32") for k, v in data.items()}, {})
    fund = np.full((T, N), np.nan, "float32")
    fund[1600:, 7] = -0.3                             # here sellers pay buyers
    lab = World(p, "coins", dict(funding=fund))
    s = dict(market="coins", side="short", entry="open", exit=dict(at="close", days=0), when=[["ret1", ">", 60]])
    d = lab.trades(s)
    assert len(d) == 1 and d.t[0] == 1501 and abs(d.gross[0] - 10) < 0.01, "a coin trade starts on the wrong day or price"
    assert abs(d.cost[0] - d.fee[0] - COIN_NIGHT) < 1e-4 and d.fee[0] >= 0.15, "the night is not paid"
    n = [lab.interest(dict(side=k, exit=dict(at="close", days=2)), np.array([1700]), np.array([7]))[0] for k in ("short", "long")]
    assert abs(n[0] - 0.9) < 1e-5 and abs(n[1] + 0.9) < 1e-5, "funding is wrong"
    r = lab.test(dict(market="coins", side="long", entry="open", exit=dict(at="close", days=2), when=[["ret1", "<", -2]]))[1]
    assert abs(L.tstat(r, "gross", 2)) < 3.5 and r.date.max() < L.FINAL_FROM - pd.Timedelta(days=2), "an edge in random prices, or a look at the locked months"
    fr = World(Panel(dates, ["SPY", "GLD"], {k: getattr(p, k)[:, :2] for k in (*FIELDS, "raw")}, {}), "futures", dict(crowd=np.zeros((T, 2)), rate=np.full(T, 5.0)))
    f = dict(market="futures", side="long", entry="open", exit=dict(at="close", days=20), when=[], universe=dict(symbols=["GLD"]))
    a, b = fr.trades(f), fr.trades(dict(f, side="short"))
    assert abs((a.cost - a.fee)[0] - 20 / 365 * 7.5) < 1e-6 and abs((b.cost - b.fee)[0] + 20 / 365 * 2.5) < 1e-6, "interest is wrong"
    m = machine("coins")
    it = (None, 0, (("ret1", ">", 5), ("btc.ret1", ">", 1)))
    x = lab.test(dict(m.spec_of(it, "short"), max_per_day=200))[0]["study"]
    _, short, n = Cells(lab, None, 0).strength(it[2])
    assert n == x["trades"] and abs(short - max(x["tstat"], 0)) < 0.01, "the pattern machine disagrees with the bench"
    for bad in (dict(s, when=[["gap", ">", 3]]), dict(s, universe=dict(symbols=["NOPE"])), dict(f, universe=dict(symbols=["SPY"]))):
        try:
            (fr if bad["market"] == "futures" else lab).trades(bad)
        except AssertionError:
            continue
        raise AssertionError("a wrong idea was accepted")
    assert split_relaunches([1, 2, 3, 20, 21], [80, 1, 0.0001, 9, 8]) == [3], "Luna: the crash must stay, the new coin must be apart"
    known = {"BTC", "J", "BTCUP"}
    assert is_coin("SYRUP", known) and not is_coin("BTCUP", known) and not is_coin("USDC", known), "coin list"
    return "Cappucino's bench gives the right answer on 10 hand-worked cases"


if __name__ == "__main__":
    print(selftest())
