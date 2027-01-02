"""Temporary study on its own branch. Read only: asks Alpaca for option and stock prices, prints daily numbers, places no orders."""
import os
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import requests

H = {"APCA-API-KEY-ID": os.environ["ALPACA_KEY_ID"].strip(), "APCA-API-SECRET-KEY": os.environ["ALPACA_SECRET_KEY"].strip()}
NY = "America/New_York"


def get(path, **p):
    for k in range(8):
        r = requests.get("https://data.alpaca.markets" + path, params=p, headers=H, timeout=40)
        if r.status_code != 429 and r.status_code < 500:
            break
        time.sleep(4 + 4 * k)
    return r


def pages(path, **p):
    out = {}
    while True:
        r = get(path, **p)
        r.raise_for_status()
        j = r.json()
        for s, b in (j.get("bars") or {}).items():
            out.setdefault(s, []).extend(b)
        if not j.get("next_page_token"):
            return out
        p["page_token"] = j["next_page_token"]


def grid(c):
    """Strikes that may exist around price c."""
    o = set()
    for g in (0.5, 1, 2.5, 5, 10):
        if 0.0015 <= g / c <= 0.12:
            b = round(c / g) * g
            o |= {round(b + k * g, 2) for k in (-1, 0, 1)}
    return o


def week(a):
    s, mon, daily = a
    d = [b for b in daily[s] if mon <= b["d"] < mon + pd.Timedelta(days=5)]
    if not d:
        return []
    fri = mon + pd.Timedelta(days=11)
    ks = sorted(set().union(*(grid(b["c"]) for b in d)), key=lambda k: min(abs(k - b["c"]) for b in d))[:50]
    name = lambda e, t, k: f"{s}{e:%y%m%d}{t}{round(k * 1000):08d}"
    o = {}
    for e in (fri, fri - pd.Timedelta(days=1)):
        o = pages("/v1beta1/options/bars", symbols=",".join(name(e, t, k) for k in ks for t in "CP"), timeframe="1Day",
                  start=f"{mon:%Y-%m-%d}", end=min(f"{mon + pd.Timedelta(days=5):%Y-%m-%d}", TODAY), limit=10000)
        if o:
            break
    px = {(k, b["t"][:10]): (b["c"], b["n"]) for k, v in o.items() for b in v}
    by = {}
    for b in pages("/v2/stocks/bars", symbols=s, timeframe="5Min", start=f"{mon:%Y-%m-%d}", end=min(f"{mon + pd.Timedelta(days=9):%Y-%m-%d}", TODAY),
                   feed="sip", adjustment="raw", limit=10000).get(s, []):
        t = pd.Timestamp(b["t"]).tz_convert(NY)
        by.setdefault(f"{t:%Y-%m-%d}", []).append((t.hour * 60 + t.minute, b))
    res = []
    for b in d:
        i = daily[s].index(b)
        if i < 21 or i + 1 >= len(daily[s]):
            continue
        nx, day, best = daily[s][i + 1], f"{b['d']:%Y-%m-%d}", None
        for k in ks:
            c, p = px.get((name(e, "C", k), day)), px.get((name(e, "P", k), day))
            if c and p and min(c[1], p[1]) >= 5 and (best is None or abs(k - b["c"]) < abs(best[0] - b["c"])):
                best = (k, c[0] + p[0])
        if not best or abs(best[0] / b["c"] - 1) > 0.025:
            continue
        left = len(pd.bdate_range(b["d"], e)) - 1
        rng = sum((h["h"] - h["l"]) / h["c"] for h in daily[s][i - 19:i + 1]) * 5
        q = [(m, z) for m, z in by.get(f"{nx['d']:%Y-%m-%d}", []) if 570 <= m < 960]
        for at in (600, 690):
            ent, aft = [z for m, z in q if m < at], [z for m, z in q if m >= at]
            if not ent or len(aft) < 30:
                continue
            p = ent[-1]["c"]
            res.append(f"ROW {s} {nx['d']:%Y-%m-%d} {at} {b['c']} {best[1] / b['c'] * 100:.3f} {left} {rng:.3f} {p} "
                       f"{(max(z['h'] for z in aft) / p - 1) * 100:.3f} {(min(z['l'] for z in aft) / p - 1) * 100:.3f} {(aft[-1]['c'] / p - 1) * 100:.3f}")
    return res


def safe(a):
    try:
        return week(a)
    except Exception as x:
        return [f"ERR {a[0]} {a[1]:%F} {str(x)[:100]}"]


TODAY = f"{pd.Timestamp.now(tz='UTC') - pd.Timedelta(hours=1):%Y-%m-%dT%H:%M:%SZ}"
for s in ("NVDA", "PANW", "MRNA", "ANT"):
    for feed in ("indicative", "opra"):
        r = get(f"/v1beta1/options/snapshots/{s}", feed=feed, limit=1000, expiration_date_gte="2027-01-05", expiration_date_lte="2027-01-15")
        sn = (r.json().get("snapshots") or {}) if r.ok else {}
        print("SNAP", s, feed, r.status_code, len(sn), "iv", sum("impliedVolatility" in v for v in sn.values()),
              "quote", sum("latestQuote" in v for v in sn.values()), "" if r.ok else r.text[:120])
BIG = "NVDA PANW MRNA ORCL TSLA AMD META AMZN AAPL MSFT GOOGL MU AVGO CRWD PLTR MSTR HOOD COIN NFLX LLY".split()
daily = {}
for s in BIG + ["ANT"]:
    daily[s] = pages("/v2/stocks/bars", symbols=s, timeframe="1Day", start="2023-12-15", end=TODAY, feed="sip", adjustment="raw", limit=10000).get(s, [])
    for x in daily[s]:
        x["d"] = pd.Timestamp(x["t"][:10])
print("DAILY", {s: len(b) for s, b in daily.items()})
jobs = [(s, m, daily) for s in BIG for m in pd.date_range("2024-02-05", "2026-06-15", freq="14D")]
jobs += [(s, m, daily) for s in ("NVDA", "PANW", "MRNA", "ORCL", "ANT") for m in pd.date_range("2026-12-07", "2026-12-28", freq="7D")]
with ThreadPoolExecutor(3) as ex:
    for rows in ex.map(safe, jobs):
        for x in rows:
            print(x)
print("DONE")
