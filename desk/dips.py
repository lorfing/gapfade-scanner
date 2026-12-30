"""Hourly coin ideas on Alpaca's own prices: the chart bench (charts.py) fed with Alpaca's hourly bars, so test and paper trade use the same code.
Never print rules, tickers or results here: this repo and its logs are public."""
import numpy as np
import pandas as pd

import charts as C
import lab as L
import play as D

PAIRS = {"BTCUSDT": "BTC/USD", "ETHUSDT": "ETH/USD", "SOLUSDT": "SOL/USD"}
UTC = "UTC"
hour_of = lambda t: int(pd.Timestamp(t).timestamp()) // 3600 - C.H0


def hourly(pair, start, end):
    """[(hour since 2020, open, high, low, close, dollars)]"""
    out, token = [], None
    while True:
        j = D.data("/v1beta3/crypto/us/bars", symbols=pair, timeframe="1Hour", start=D.iso(start), end=D.iso(end), limit=10000, **({"page_token": token} if token else {}))
        out += [(hour_of(b["t"]), b["o"], b["h"], b["l"], b["c"], b["v"] * (b["vw"] or b["c"])) for b in (j.get("bars") or {}).get(pair, [])]
        token = j.get("next_page_token")
        if not token:
            return out
        D.time.sleep(0.4)


def bench(bars, end):
    """The chart bench on these bars, up to (not including) hour `end`. An hour without a bar stands still."""
    coins, days = {}, -(-end // 24)
    use = np.zeros((days, len(PAIRS)), bool)
    for j, (sym, rows) in enumerate(bars.items()):
        r = np.array([x for x in rows if x[0] < end], float)
        a = int(-(-r[0, 0] // 24) * 24)
        x, k = np.full((7, end - a), np.nan), r[:, 0].astype(int) - a
        x[:4, k[k >= 0]] = r[k >= 0, 1:5].T
        x[3] = pd.Series(x[3]).ffill().bfill().to_numpy()
        for q in range(3):
            x[q] = np.where(np.isnan(x[q]), x[3], x[q])
        x[:4] = np.log(x[:4])
        x[4], x[5], x[6] = 1.0, 0.5, 0.0                       # volume and funding play no part in these ideas
        coins[sym], use[a // 24:, j] = (a, x), True
    return C.Charts(coins, use, np.tile(np.arange(1.0, len(coins) + 1), (days, 1)), np.full((days, len(coins)), 1e9))


def simple(df, lab):
    return [dict(day=str(d.date()), coin=lab.syms[s], hour=int(h), gross=round(g, 3), net=round(n, 3)) for d, s, h, g, n in zip(df.date, df.s, df.hour, df.gross, df.net)]


def trades(lab, spec, fee=None):
    """The bench's trades with the hour they began. fee: % for the round trip instead of the bench's own costs."""
    keep = {}
    inner = lab.orders

    def spy(*a, **k):
        keep["t"] = inner(*a, **k)
        return keep["t"]
    lab.orders = spy
    try:
        df = lab.trades(spec)
    finally:
        lab.orders = inner
    t = keep["t"]
    at = {(int(c), int(s) // 24, round(float(g), 9)): int(s) for c, s, g, ok in zip(t["coin"], t["start"], t["gross"], t["ok"]) if ok}
    df["hour"] = [at[int(s), int(d) - L.WARM, round(float(g), 9)] for s, d, g in zip(df.s, df.t, df.gross)]
    if fee is not None:
        df["net"] = df.gross - fee
    return df


def measure(specs):
    """Each idea on Binance futures (what was tested) and on Alpaca's coins (what would trade), same months. Seen months only."""
    C.LIQ = 0.9                                                # bought with own money: nobody closes it for us
    a, b = pd.Timestamp("2021-01-01", tz=UTC), pd.Timestamp("2026-07-01", tz=UTC)
    alp = bench({s: hourly(p, a, b - pd.Timedelta(minutes=1)) for s, p in PAIRS.items()}, hour_of(b))
    ref, out = C.load(D.log), {}
    first = {s: alp.coins[s][0] + 95 * 24 for s in PAIRS}
    for x, spec in specs.items():
        limit = spec["chart"][0] in C.MOVING
        A, B = trades(alp, spec, 0.40 if limit else 0.50), trades(ref, spec)
        rows = simple(A, alp)
        if limit:                                              # minute by minute: would an order placed a minute into the hour really have filled?
            for r in rows:
                h = pd.Timestamp((r["hour"] + C.H0) * 3600, unit="s", tz=UTC)
                m = (D.data("/v1beta3/crypto/us/bars", symbols=PAIRS[r["coin"]], timeframe="1Min", start=D.iso(h + pd.Timedelta(minutes=1)), end=D.iso(h + pd.Timedelta(minutes=59)), limit=100).get("bars") or {}).get(PAIRS[r["coin"]], [])
                c0, xs = alp.coins[r["coin"]]
                fr = alp._frames("1h", 1, 1.0)[0][r["coin"]]
                days = float(spec["chart"][0][-1])
                i = r["hour"] - c0 - 1
                lim = float(np.exp(fr.top[i] - days * fr.normal[i]))
                r["late"] = None
                if m:
                    hit = m[0]["o"] < lim or any(z["l"] < lim * 0.9995 for z in m)
                    px = min(m[0]["o"], lim) if hit else None
                    if px:
                        sold = float(np.exp(xs[3][min(r["hour"] - c0 + 23, xs.shape[1] - 1)]))
                        r["late"] = round((sold / px - 1) * 100 - 0.40, 3)
                D.time.sleep(0.5)
        out[x] = dict(alpaca=rows, bench=[r for r in simple(B, ref) if r["hour"] >= first[r["coin"]]])
        D.log("measured one coin idea")
    return out
