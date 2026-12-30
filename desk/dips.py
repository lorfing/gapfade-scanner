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
    """[(hour since 2020, open, high, low, close, dollars)] from Coinbase. Alpaca's own coin prices jump far away for a second now and then
    (thin book), which moved the 24-hour high and the normal range, so they only serve for the orders themselves."""
    out, a = [], start
    while a < end:
        b = min(a + pd.Timedelta(hours=299), end)
        for k in range(6):
            r = D.requests.get(f"https://api.exchange.coinbase.com/products/{pair.replace('/', '-')}/candles",
                               params=dict(granularity=3600, start=a.isoformat(), end=b.isoformat()), headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
            if r.status_code != 429 and r.status_code < 500:
                break
            D.time.sleep(2 * (k + 1))
        r.raise_for_status()
        out += [(int(t) // 3600 - C.H0, float(o), float(h), float(l), float(c), float(v) * float(c)) for t, l, h, o, c, v in r.json()]
        a = b + pd.Timedelta(hours=1)
        D.time.sleep(0.15)
    return sorted({x[0]: x for x in out}.values())


def minutes(pair, a, b):
    return (D.data("/v1beta3/crypto/us/bars", symbols=pair, timeframe="1Min", start=D.iso(a), end=D.iso(b), limit=1000).get("bars") or {}).get(pair, [])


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
    """Each idea on Binance futures (what was tested), on Coinbase (where the live signal comes from), and what Alpaca would have paid for the
    Coinbase signals: orders a minute into the hour, sold 24 hours later. Seen months only."""
    C.LIQ = 0.9                                                # bought with own money: nobody closes it for us
    a, b = pd.Timestamp("2021-01-01", tz=UTC), pd.Timestamp("2026-07-01", tz=UTC)
    base = bench({s: hourly(p, a if s != "SOLUSDT" else pd.Timestamp("2021-06-18", tz=UTC), b - pd.Timedelta(hours=1)) for s, p in PAIRS.items()}, hour_of(b))
    D.log("prices are here")
    ref, out = C.load(D.log), {}
    for x, spec in specs.items():
        A, B = trades(base, spec), trades(ref, spec)
        rows = [r for r in simple(A, base) if r["hour"] >= base.coins[r["coin"]][0] + 90 * 24]
        for r in rows:
            h, pair, (c0, xs) = stamp(r["hour"]), PAIRS[r["coin"]], base.coins[r["coin"]]
            m, z = minutes(pair, h + pd.Timedelta(minutes=1), h + pd.Timedelta(minutes=59)), minutes(pair, h + pd.Timedelta(hours=24), h + pd.Timedelta(hours=24, minutes=20))
            px = m[0]["o"] if m else None
            if m and spec["chart"][0] in C.MOVING:
                fr, i = base._frames("1h", 1, 1.0)[0][r["coin"]], r["hour"] - c0 - 1
                lim = float(np.exp(fr.top[i] - float(spec["chart"][0][-1]) * fr.normal[i]))
                r["touched"] = m[0]["o"] < lim or any(q["l"] < lim * 0.9995 for q in m)
                px = min(m[0]["o"], lim) if r["touched"] else None
            if px and z:
                r["alpaca"] = round(((z[0]["vw"] or z[0]["c"]) / px - 1) * 100 - 0.50, 3)
            D.time.sleep(0.6)
        first = min((r["hour"] for r in rows), default=0)
        out[x] = dict(live=rows, bench=[r for r in simple(B, ref) if r["hour"] >= first])
        D.log("measured one coin idea")
    return out


# ---- live, right after every full hour ----
def signals(bars, spec, now):
    """{coin: limit price, or None for a market order} for the hour that starts now. The bench itself gives the signal."""
    lab = bench(bars, now)
    side = 1
    t = lab._signals(spec["chart"][0], spec["chart"][1], side, 1.0, tuple(w[0] for w in spec["when"]))
    out, only = {}, spec["universe"].get("only")
    if t is None:
        return out
    ok = np.ones(len(t["j"]), bool)
    for w in spec["when"]:
        ok &= t[w[0]]
    for j, at, lim, good in zip(t["j"], t["at"], t["lim"], ok):
        sym = lab.syms[j]
        if good and at + lab.coins[sym][0] == now and only in (None, sym):
            out[sym] = float(np.exp(lim)) if np.isfinite(lim) else None
    return out


def check(spec):
    assert spec["market"] == "charts" and spec["side"] == "long" and spec["chart"][1:] == ["1h", "hold"], "this rule cannot be traded hour by hour"


class Memory:
    """Hourly bars of the three coins: the past once, then only the newest."""

    def __init__(self):
        self.rows = {}

    def upto(self, now):
        """All bars before hour `now`. The last one can take some seconds to appear; an hour without trades has none."""
        end = pd.Timestamp((now + C.H0) * 3600, unit="s", tz=UTC)
        for s, p in PAIRS.items():
            have = self.rows.setdefault(s, {})
            for k in range(6):
                for r in hourly(p, end - pd.Timedelta(hours=6) if have else end - pd.Timedelta(days=420), end - pd.Timedelta(seconds=1)):
                    if r[0] < now:
                        have[r[0]] = r
                if max(have, default=0) >= now - 1:
                    break
                D.time.sleep(5)
            if max(have, default=0) < now - 3:
                raise RuntimeError("no fresh coin prices")
        return {s: [v[h] for h in sorted(v)] for s, v in self.rows.items()}


def stamp(hour):
    return pd.Timestamp((hour + C.H0) * 3600, unit="s", tz=UTC)


def turn(brain, H, plan, memory, now):
    """One full hour: book what the resting orders bought, sell what has been held 24 hours, put in the new orders."""
    G = H.G
    leads, done, took = H.group(plan, "dips"), [], 0
    rest, bars = (brain.state("hold_resting") or {}).get("orders", {}), None
    for key, r in list(rest.items()):                          # last hour's orders are over
        o = D.order(r["name"])
        if o and o["status"] not in H.DONE:
            G.cancel_wait(o["id"])
            o = D.order(r["name"])
            if o["status"] not in H.DONE:
                raise RuntimeError("an order could not be withdrawn")
        q = float((o or {}).get("filled_qty") or 0)
        if q:
            at = o.get("filled_at") or o["updated_at"]
            t = dict(id=f"hold|{r['id']}|{r['day']}|{r['trade']}", strategy_id=r["id"], ticker=r["trade"], side="long", status="pending", reason="", placed_at=at, qty=q,
                     raw=dict(hold=True, key=r["key"], kind="dip", day=r["day"], exit=stamp(r["hour"] + 24).isoformat(), fee=r["fee"], limit=r["limit"]))
            sym = next(k for k, v in PAIRS.items() if v == r["trade"])
            bars = bars or memory.upto(now)
            low = min((x[3] for x in bars[sym] if r["hour"] <= x[0] < now), default=None)
            if low is None or low > r["limit"] * 1.003:        # only Alpaca's own price jumped down, the coin did not: not a trade of the test
                t["raw"] |= dict(flash=True, exit=stamp(now).isoformat())
            if not brain.select("desk_trades", "id", [["id", "eq", t["id"]]]):
                done.append(H.book_in(brain, t, q, q * float(o["filled_avg_price"]), at))
        del rest[key]
    brain.state("hold_resting", dict(orders=rest))
    out = H.finish(brain, stamp(now).isoformat(), ("dip",))
    for t in out:
        if t["raw"].get("flash") and t["status"] == "closed":  # sold at once and left out of every count
            H.note(brain, t, status="skipped", reason="only Alpaca's own price dipped, sold again at once")
    done = [t for t in done if t and not t["raw"].get("flash")] + [t for t in out if not t["raw"].get("flash")]
    if plan.get("on") and D.now() < stamp(now) + pd.Timedelta(minutes=15):
        bars = bars or memory.upto(now)
        busy = {(t["strategy_id"], t["ticker"]) for t in H.mine(brain, status="open") if t["raw"]["kind"] == "dip"}
        day = f"{stamp(now):%Y-%m-%dT%H}"
        for x in leads:
            if day[:10] < x["from"]:
                continue
            for sym, lim in signals(bars, x["spec"], now).items():
                pair = PAIRS[sym]
                if (x["id"], pair) in busy:
                    continue
                key = f"{x['key']}{sym[:3].lower()}"
                if lim is None:
                    done.append(H.enter(brain, dict(x, key=key), "dip", day, pair, "long", stamp(now + 24).isoformat(), fee=x["fee"]))
                    continue
                lim = float(f"{lim:.2f}")
                n = f"hold-in-{day}-{key}"
                rest[f"{x['id']}|{pair}"] = dict(name=n, id=x["id"], key=key, trade=pair, day=day, hour=now, limit=lim, fee=x["fee"])
                brain.state("hold_resting", dict(orders=rest))  # written down first: whatever happens next, it is found again
                o = H.put(n, pair, "buy", qty=f"{x['size'] / lim:.6f}", type="limit", time_in_force="gtc", limit_price=str(lim))
                took += bool(o and o["status"] not in ("rejected", "canceled", "expired"))
        if took < len(rest):
            brain.mistake(id="hold-hourly-refused", agent="gianno", title="Alpaca refused an hourly coin order", status="open",
                          what_happened=f"{len(rest) - took} of {len(rest)}", rule="Every hour counts the orders Alpaca really took.")
    brain.state("hold_hourly", dict(hour=stamp(now).isoformat(), at=D.iso(D.now()), resting=len(rest), taken=took))
    H.report(brain, [t for t in done if t])


def rehearse(brain, leads):
    """Does the live reading give the test's trades on past hours, with only what was known then? Seen months only, and today's reading."""
    a, b = pd.Timestamp("2024-06-01", tz=UTC), pd.Timestamp("2026-07-01", tz=UTC)
    bars, out = {s: hourly(p, a, b - pd.Timedelta(minutes=1)) for s, p in PAIRS.items()}, {}
    lab, fresh, now = bench(bars, hour_of(b)), Memory(), hour_of(D.now())
    recent = fresh.upto(now)
    for x in leads:
        check(x["spec"])
        t = trades(lab, x["spec"])
        t = t[t.hour > hour_of(a) + 420 * 24].tail(12)
        same = 0
        for s, h in zip(t.s, t.hour):
            got = signals({k: [r for r in v if h - 420 * 24 <= r[0] < h] for k, v in bars.items()}, x["spec"], int(h))
            c, lim = lab.syms[int(s)], got.get(lab.syms[int(s)], "none")
            low = float(np.exp(lab.coins[c][1][2][int(h) - lab.coins[c][0]]))
            same += lim is None or lim != "none" and low < lim
        live = signals(recent, x["spec"], now)
        px = {s: v[-1][4] for s, v in recent.items()}
        out[x["id"]] = dict(past_trades=len(t), found_live=int(same), now={s: v and round(v / px[s], 4) for s, v in live.items()},
                            frozen=brain.select("desk_strategies", "spec", [["id", "eq", x["id"]]])[0]["spec"] == x["spec"])
    return out


def run(brain, H, minutes=325):
    """Hour after hour until shortly before GitHub's limit. The next run takes the resting orders over."""
    start, memory, bad = D.now(), Memory(), 0
    now = hour_of(start)
    if (brain.state("hold_hourly") or {}).get("hour") == stamp(now).isoformat():
        now += 1                                               # the run before did this hour, and its orders stay: Alpaca takes a name only once
        D.wait_until(stamp(now).tz_convert("America/New_York") + pd.Timedelta(seconds=4))
    while True:
        plan = brain.state("hold")                             # read again every hour, so it can be switched off at any time
        for x in H.group(plan, "dips"):
            check(x["spec"])
        try:
            turn(brain, H, plan, memory, now)
            bad = 0
        except Exception as e:
            bad += 1
            D.log("hour failed:", type(e).__name__)
            if bad == 3:                                       # one bad hour can be the network; three in a row cannot
                raise
        now = max(now + 1, hour_of(D.now()))
        nxt = stamp(now).tz_convert("America/New_York")
        if nxt - start > pd.Timedelta(minutes=minutes):
            return D.log("the next run takes over")
        D.wait_until(nxt + pd.Timedelta(seconds=4))
