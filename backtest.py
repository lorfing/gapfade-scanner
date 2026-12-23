#!/usr/bin/env python3
"""
Real-price backtest of the gap-fade short (Dec 2026).

Why: Alfredo's live alerts (Yahoo prices) looked good, but checked against Alpaca's
all-exchange trades many alert prices were never traded. This re-tests the idea on
Alpaca SIP hourly bars (every exchange, real volume and trade counts), 2 years back.

Rules (no look-ahead):
  premarket   signal = 07:00-07:59 ET bar closes >= GAP above the prior regular close,
              entry  = volume-weighted price of the 08:00-08:59 ET bar (needs real trading),
              exit   = official open (daily bar open).
  after-hours signal = 17:00-17:59 ET bar closes >= GAP above that day's close,
              entry  = VWAP of the 18:00-18:59 ET bar, exit = next trading day's open.
  A bar counts only with >= MIN_TRADES trades and >= MIN_DOLLARS traded.
  Weekend = Friday after-hours or Monday premarket signal.
  Costs: COST round trip (spread + fees), shown separately.
Limits: today's large caps only (survivorship), no news history, no overnight-session data.
Heavy on Alpaca's shared rate limit: run it on a weekend, not while Alfredo is scanning
(Dec 22 run left 7 overnight scans with partial prices).
Usage: python backtest.py [years]   -> reviews/backtest-real.md + reviews/backtest-real.csv
"""
import csv, os, sys, time
from pathlib import Path

import pandas as pd
import requests

GAP = 0.05
GAP_MEGA = 0.03
MEGA = 50e9
MIN_TRADES = 30
MIN_DOLLARS = 100_000
COST = 0.002
NY = "America/New_York"
HERE = Path(__file__).parent
H = {"APCA-API-KEY-ID": os.getenv("ALPACA_KEY_ID", "").strip(),
     "APCA-API-SECRET-KEY": os.getenv("ALPACA_SECRET_KEY", "").strip()}


def get_bars(symbols, timeframe, start, end):
    out, token = {}, None
    while True:
        p = dict(symbols=",".join(symbols), timeframe=timeframe, start=start, end=end, feed="sip",
                 limit=10000, adjustment="split")
        if token:
            p["page_token"] = token
        for attempt in range(6):
            r = requests.get("https://data.alpaca.markets/v2/stocks/bars", params=p, headers=H, timeout=60)
            if r.status_code == 429:
                time.sleep(10 * (attempt + 1))
                continue
            break
        r.raise_for_status()
        j = r.json()
        for s, bs in (j.get("bars") or {}).items():
            out.setdefault(s, []).extend(bs)
        token = j.get("next_page_token")
        if not token:
            return out
        time.sleep(0.3)


def good(b):
    return b and b.get("n", 0) >= MIN_TRADES and b.get("v", 0) * b.get("vw", 0) >= MIN_DOLLARS


def trades_for(sym, hourly, daily, cap):
    need = GAP_MEGA if cap >= MEGA else GAP
    d = pd.DataFrame(daily)
    if d.empty:
        return []
    d["day"] = pd.to_datetime(d["t"]).dt.tz_convert(NY).dt.date
    d = d.set_index("day")
    days = list(d.index)
    hb = {}
    for b in hourly:
        ts = pd.Timestamp(b["t"]).tz_convert(NY)
        hb[(ts.date(), ts.hour)] = b
    out = []
    for i in range(1, len(days)):
        day, prev = days[i], days[i - 1]
        open_ = d.loc[day, "o"]
        # premarket: base = previous regular close
        base = d.loc[prev, "c"]
        sig, ent = hb.get((day, 7)), hb.get((day, 8))
        if sig and sig["c"] >= base * (1 + need) and good(sig) and good(ent):
            out.append(dict(sym=sym, day=str(day), session="pre", weekend=pd.Timestamp(day).weekday() == 0,
                            base=base, signal=sig["c"], entry=ent["vw"], open=open_, cap_b=round(cap / 1e9, 1)))
        # after-hours of prev day -> today's open
        base = d.loc[prev, "c"]
        sig, ent = hb.get((prev, 17)), hb.get((prev, 18))
        if sig and sig["c"] >= base * (1 + need) and good(sig) and good(ent):
            out.append(dict(sym=sym, day=str(day), session="post", weekend=pd.Timestamp(prev).weekday() == 4,
                            base=base, signal=sig["c"], entry=ent["vw"], open=open_, cap_b=round(cap / 1e9, 1)))
    for t in out:
        t["gap_pct"] = round((t["entry"] / t["base"] - 1) * 100, 2)
        t["gross"] = round((t["entry"] / t["open"] - 1) * 100, 3)     # short: entry -> open
        t["net"] = round(t["gross"] - COST * 100, 3)
    return out


def paths():
    """How each price moved after the alert, for the winners-against-losers comparison (Dec 23).
    15-minute bars around every past signal of backtest-real.csv, and 5-minute bars for the hour after
    each of Alfredo's own alerts. Prices only: reviews/paths-2y.csv and reviews/paths-alerts.csv."""
    import json
    from collections import defaultdict
    by = defaultdict(list)
    for r in csv.DictReader(open(HERE / "reviews" / "backtest-real.csv")):
        by[(r["day"], r["session"])].append(r)
    days = sorted({d for d, _ in by})
    cal = requests.get("https://paper-api.alpaca.markets/v2/calendar", headers=H, timeout=30,
                       params=dict(start="2024-12-01", end=days[-1])).json()
    cal = [c["date"] for c in cal]
    ts = lambda d, m: pd.Timestamp(f"{d} {m // 60:02d}:{m % 60:02d}").tz_localize(NY).tz_convert("UTC").isoformat()
    cell = lambda b: f"{b['c']}|{b['vw']}|{round(b['v'] * b['vw'])}" if b else ""
    rows, t0 = [], time.time()
    for k, ((day, ses), rs) in enumerate(sorted(by.items())):
        on, marks = (day, range(420, 570, 15)) if ses == "pre" else (cal[cal.index(day) - 1], range(1020, 1200, 15))
        syms = sorted({r["sym"] for r in rs})
        got = get_bars(syms + ["SPY", "QQQ", "IBIT"], "15Min", ts(on, marks[0]), ts(on, marks[-1] + 14))
        for s in syms + ["SPY", "QQQ", "IBIT"]:
            at = {}
            for b in got.get(s, []):
                t = pd.Timestamp(b["t"]).tz_convert(NY)
                at[t.hour * 60 + t.minute] = b
            rows.append([day, ses, s] + [cell(at.get(m)) for m in marks] + [""] * (12 - len(marks)))
        time.sleep(max(0, 0.7 * (k + 1) - (time.time() - t0)))     # at most ~85 requests a minute
        if k % 100 == 0:
            print(f"{k}/{len(by)} mornings and evenings", flush=True)
    with open(HERE / "reviews" / "paths-2y.csv", "w", newline="") as f:
        csv.writer(f).writerows([["day", "session", "sym"] + [f"b{i}" for i in range(12)]] + rows)
    rows, groups_ = [], defaultdict(set)
    for a in json.loads((HERE / "data" / "alerts.json").read_text()):
        if not a.get("invalid") and a["session"] != "night":
            groups_[a["alert_time"]].add(a["ticker"])
    for at, syms in sorted(groups_.items()):
        st = pd.Timestamp(at).floor("5min")
        got = get_bars(sorted(syms) + ["QQQ", "IBIT"], "5Min", (st - pd.Timedelta(minutes=30)).tz_convert("UTC").isoformat(),
                       (st + pd.Timedelta(minutes=64)).tz_convert("UTC").isoformat())
        for s in sorted(syms) + ["QQQ", "IBIT"]:
            m = {round((pd.Timestamp(b["t"]).tz_convert(NY) - st).total_seconds() / 60): b for b in got.get(s, [])}
            rows.append([at, s] + [cell(m.get(x)) for x in range(-30, 65, 5)])
        time.sleep(0.7)
    with open(HERE / "reviews" / "paths-alerts.csv", "w", newline="") as f:
        csv.writer(f).writerows([["alert_time", "sym"] + [f"m{x}" for x in range(-30, 65, 5)]] + rows)
    print("paths saved")


def stats(rows):
    if not rows:
        return "0 | | | |"
    g = [r["net"] for r in rows]
    return (f"{len(g)} | {sum(x > 0 for x in g) / len(g):.0%} | {sum(g) / len(g):+.2f}% | "
            f"{sorted(g)[len(g) // 2]:+.2f}% | ${sum(g) * 50:+,.0f}")


def main():
    if sys.argv[-1] == "paths":
        return paths()
    years = float(sys.argv[1]) if len(sys.argv) > 1 else 2
    from scanner import universe
    caps = universe()
    syms = [s for s in caps if "-" not in s and "." not in s]
    print("universe", len(syms))
    end = (pd.Timestamp.now(tz="UTC") - pd.Timedelta(minutes=20)).isoformat()
    start = (pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=int(365 * years))).isoformat()
    rows = []
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def one(grp):
        daily = get_bars(grp, "1Day", start, end)
        hourly = get_bars(grp, "1Hour", start, end)
        out = []
        for s in grp:
            out += trades_for(s, hourly.get(s, []), daily.get(s, []), caps.get(s, 0))
        return out

    groups_ = [syms[i:i + 25] for i in range(0, len(syms), 25)]
    done = 0
    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = [ex.submit(one, g) for g in groups_]
        for f in as_completed(futs):
            try:
                rows += f.result()
            except Exception as e:
                print("group failed:", repr(e))
            done += 1
            print(f"{done}/{len(groups_)} groups, {len(rows)} trades so far", flush=True)
            if done % 10 == 0 or done == len(groups_):
                report(rows, syms, years, partial=done < len(groups_))
    return


def report(rows, syms, years, partial=False):
    out = HERE / "reviews"
    out.mkdir(exist_ok=True)
    if rows:
        with open(out / "backtest-real.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    cut = (pd.Timestamp.now() - pd.Timedelta(days=183)).strftime("%Y-%m-%d")
    groups = [("All", rows)]
    for ses, name in (("pre", "Premarket"), ("post", "After-hours")):
        s = [r for r in rows if r["session"] == ses]
        groups += [(name, s), (f"{name} · weekend", [r for r in s if r["weekend"]]),
                   (f"{name} · gap 5-10%", [r for r in s if 5 <= r["gap_pct"] < 10]),
                   (f"{name} · gap 10-20%", [r for r in s if 10 <= r["gap_pct"] < 20]),
                   (f"{name} · gap 20%+", [r for r in s if r["gap_pct"] >= 20]),
                   (f"{name} · mega caps 3-5%", [r for r in s if r["cap_b"] >= 50 and r["gap_pct"] < 5]),
                   (f"{name} · last 6 months", [r for r in s if r["day"] >= cut])]
    md = [f"# Gap-fade backtest on real traded prices ({years:g} years, Alpaca all-exchange data)", "",
          f"{len(syms)} US stocks (today's >$2B caps). Short at the VWAP of the hour after the signal "
          f"(premarket 8-9 ET, after-hours 18-19 ET; bars with >= {MIN_TRADES} trades and "
          f">= ${MIN_DOLLARS:,} traded), cover at the official open. Net of {COST:.1%} round-trip costs. "
          "$ column: $5k per trade, no daily cap." + (" PARTIAL RUN." if partial else ""), "",
          "| Group | Trades | Won | Avg net | Median net | $ total |", "|---|---|---|---|---|---|"]
    md += [f"| {n} | {stats(r)} |" for n, r in groups]
    (out / "backtest-real.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    main()
