"""
Follows every BIG MOVE alert (bigmove.py) from the moment it is sent to the next official open.
A strategy of its own: kept apart from the gap alerts and never traded by the paper bot.

For each alert it records
  start      average price really paid in the first 5 minutes with trades after the alert
             (overnight: the first trade seen after the alert, because the free plan has no history)
  high/low   highest and lowest price between the alert and the open (1-minute averages, so one
             odd print does not count); high_at = when the high came, empty if it never climbed
  open       the opening auction price
  change     start -> open in %, minus = the stock fell
  from_high  high -> open in %. yann looks for a sharp fall, also after a climb (SHARP). The high is
             only known afterwards, so this is never a profit someone could have made.
A result counts only if the stock really traded around the alert (MIN_TRADES, MIN_DOLLARS).
One trade per stock, direction and trading day: "still moving" pings are followed but not counted.

One trading day later the stock is checked again (field "later"), because some only correct then: that day's
open and official close, the close of the first day, and the highest price since the alert, which is how
far it went against a short. The alert-to-open result is never changed by it.

Results: data/bigmoves.json (fields "track" and "later"), a Telegram recap after the open, reviews/bigmoves.md.
replay() rebuilds past days on the same 15-minute scan grid into data/bigmoves_past.json; past and
live results are always shown apart.
"""
import json
import time
from pathlib import Path

import pandas as pd
import yfinance as yf

import bigmove

MIN_TRADES = 10            # in the hour before the alert plus the 15 minutes after it
MIN_DOLLARS = 50_000
SHARP = 5.0                # % from the high to the open that counts as a sharp fall
START_WAIT = 15            # minutes: no trade within this time after the alert = could not get in
SEND_DELAY = 3             # minutes from scan to message, when the sending time was not saved
READY = 9 * 60 + 52        # NY minutes; the free plan shows 9:30-9:35 trades 15 minutes later
LATE_READY = 20            # minutes after the close before the closing price is read
PAST_BATCH = 5             # replayed moves checked per scan, so Alfredo is never held up
NY = "America/New_York"
HERE = Path(__file__).parent
PAST = HERE / "data" / "bigmoves_past.json"
REVIEW = HERE / "reviews" / "bigmoves.md"


def ny(t):
    return pd.Timestamp(t).tz_convert(NY)


def sent(a):
    """When the message went out. The scan starts up to a few minutes earlier (field "time")."""
    return ny(a["sent"]) if a.get("sent") else ny(a["time"]) + pd.Timedelta(minutes=SEND_DELAY)


def trade_day(day, close_time):
    """First day the market is really open, from the planned day on (Dec 24 evening -> Dec 28)."""
    d = pd.Timestamp(day)
    for _ in range(10):
        if d.weekday() < 5 and close_time(d.date()):
            return d.date()
        d += pd.Timedelta(days=1)
    return None


def minute_bars(sc, ticker, start, end):
    """1-minute all-exchange bars; None when Alpaca did not answer (so nothing gets judged on it)."""
    out, token = [], None
    while True:
        p = dict(symbols=ticker, timeframe="1Min", feed="sip", limit=10000,
                 start=start.tz_convert("UTC").isoformat(), end=end.tz_convert("UTC").isoformat())
        if token:
            p["page_token"] = token
        j = sc.alpaca_get("/v2/stocks/bars", **p)
        if not j:
            return None
        out += (j.get("bars") or {}).get(ticker, [])
        token = j.get("next_page_token")
        if not token:
            return [dict(t=ny(b["t"]), p=b["vw"], v=b["v"], n=b.get("n", 0)) for b in out if b.get("vw")]


def follow(alert, day, bars, open_price):
    """The record for one alert. bars = 1-minute bars from an hour before the alert to the open."""
    at, bell = sent(alert), pd.Timestamp(f"{day} 09:30").tz_localize(NY)
    after = [b for b in bars if at <= b["t"] < bell]
    if alert["session"] == "night":
        path = [(ny(ts), p, v) for _, p, ts, v in alert.get("path", [])]
        seen = [x for x in path if x[1] and x[0] > at]
        start = seen[0][1] if seen else None
        # overnight volume is the running total for the night; trade counts are not available
        real = bool(seen) and max(v * p for _, p, v in seen) >= MIN_DOLLARS
        prices = [(t, p) for t, p, _ in seen] + [(b["t"], b["p"]) for b in after]
    else:
        first = [b for b in after if b["t"] < at + pd.Timedelta(minutes=START_WAIT)]
        first5 = [b for b in first if b["t"] < first[0]["t"] + pd.Timedelta(minutes=5)]
        start = sum(b["p"] * b["v"] for b in first5) / sum(b["v"] for b in first5) if first5 else None
        around = [b for b in bars if at - pd.Timedelta(hours=1) <= b["t"] < at] + first
        real = sum(b["n"] for b in around) >= MIN_TRADES and sum(b["p"] * b["v"] for b in around) >= MIN_DOLLARS
        prices = [(b["t"], b["p"]) for b in after] + [(ny(ts), p) for _, p, ts, _ in alert.get("path", []) if ny(ts) > at]
    r = dict(day=str(day), start=round(start, 3) if start else None, open=open_price)
    if open_price is None:
        return dict(r, status="no open")
    r["vs_close"] = round((open_price / alert["base"] - 1) * 100, 2)
    if start is None:
        return dict(r, status="no trades")
    top_at, top = max(prices, key=lambda x: x[1])
    high = max(top, start)
    r.update(high=round(high, 3), low=round(min([p for _, p in prices] + [start]), 3),
             high_at=top_at.isoformat(timespec="minutes") if top > start else None,
             change=round((open_price / start - 1) * 100, 2), from_high=round((open_price / high - 1) * 100, 2))
    return dict(r, status="ok" if real else "thin")


def record_path(log, night, now):
    """Overnight prices cannot be fetched later, so keep them for every alert still being followed."""
    changed = False
    for a in log:
        if a.get("later") or a["ticker"] not in night:
            continue
        price, ts, vol = night[a["ticker"]]
        path = a.get("path", [])
        if ts <= sent(a) or (path and path[-1][2] == ts.isoformat()):
            continue          # nothing new traded since the alert or the last look
        a["path"] = path + [[now.strftime("%m-%d %H:%M"), round(price, 3), ts.isoformat(), int(vol)]]
        changed = True
    return changed


def next_day(day, close_time):
    return trade_day(pd.Timestamp(day) + pd.Timedelta(days=1), close_time)


def closing_time(sc, day):
    return pd.Timestamp(f"{day} {sc.session_close_time(day) or '16:00'}").tz_localize(NY)


def later_out(sc, log, now, limit=None, pause=0.0):
    """One trading day after the open: where is the stock, and how high did it go on the way?"""
    done = []
    for a in log:
        t = a.get("track")
        if not t or a.get("later") or (limit is not None and len(done) >= limit):
            continue
        if not t.get("start") or not t.get("open"):
            a["later"] = dict(status="none")      # nothing to compare with
            continue
        day = next_day(t["day"], sc.session_close_time)
        if day is None:
            continue
        end = closing_time(sc, day)
        if now < end + pd.Timedelta(minutes=LATE_READY):
            continue
        j = sc.alpaca_get("/v2/stocks/bars", symbols=a["ticker"], timeframe="1Day", feed="sip",
                          start=f"{t['day']}T00:00:00Z", end=f"{day}T23:59:59Z")
        closes = {str(ny(b["t"]).date()): b["c"] for b in (j.get("bars") or {}).get(a["ticker"], [])}
        bars = minute_bars(sc, a["ticker"], sent(a), end)
        if not j or bars is None:
            continue                              # Alpaca did not answer: next scan
        if t["day"] not in closes or str(day) not in closes:
            if now > end + pd.Timedelta(days=3):
                a["later"] = dict(status="none")  # halted or gone
            continue
        if bigmove.split_near(a["ticker"], end):
            a["later"] = dict(status="none")
            continue
        start = t["start"]
        points = [b["p"] for b in bars] + [p for _, p, ts, _ in a.get("path", []) if sent(a) < ny(ts) < end]
        high = max(points + [start, t["open"], closes[t["day"]], closes[str(day)]])
        pct = lambda p: round((p / start - 1) * 100, 2) if p else None
        opened = sc.official_open(a["ticker"], day)
        a["later"] = dict(status=t["status"], day=str(day), first_close=closes[t["day"]], open=opened,
                          close=closes[str(day)], first_close_change=pct(closes[t["day"]]), open_change=pct(opened),
                          change=pct(closes[str(day)]), high=round(high, 3), against=pct(high))
        done.append(a)
        time.sleep(pause)
    return done


def later_score(rows):
    ok = [a for a in rows if (a.get("later") or {}).get("status") == "ok"]
    if not ok:
        return None
    v = sorted(a["later"]["change"] for a in ok)
    w = sorted(a["later"]["against"] for a in ok)
    mid = lambda x: (x[(len(x) - 1) // 2] + x[len(x) // 2]) / 2
    return dict(n=len(ok), below=sum(x < 0 for x in v), avg=sum(v) / len(v), mid=mid(v), against=mid(w), worst=w[-1],
                to_open=sum(a["track"]["change"] for a in ok) / len(ok),
                only_later=sum(a["track"]["change"] >= 0 > a["later"]["change"] for a in ok))


def later_recap(rows, log):
    day = pd.Timestamp(rows[0]["later"]["day"])
    out = [f"📅 BIG MOVES · ONE DAY LATER\n{day:%a %b} {day.day}, at the close"]
    for a in sorted(rows, key=lambda a: a["later"]["change"]):
        t, x = a["track"], a["later"]
        out.append(f"{'⬆️' if x['change'] >= 0 else '⬇️'} {a['ticker']} {x['change']:+.1f}% since the alert\n"
                   f"Alert {t['start']:.2f}, open {t['open']:.2f} ({t['change']:+.1f}%), now {x['close']:.2f}\n"
                   f"Highest on the way: {x['high']:.2f} ({x['against']:+.1f}%)")
    s = later_score([a for a in firsts(log) if a["move"] > 0])
    if s:
        out.append(f"So far, up moves\n{s['below']} of {s['n']} were below the alert price a day later. "
                   f"Average {s['avg']:+.1f}%, against {s['to_open']:+.1f}% at the first open")
    return "\n\n".join(out)


def later_table(log):
    rows = firsts(log)
    out = ["| Group | Counted | Below the alert a day later | Average at the first open | Average a day later | Middle a day later "
           "| Fell only later | Typical rise against a short | Worst rise against a short |", "|---|---|---|---|---|---|---|---|---|"]
    for name, f in (("Up 15-20%", lambda m: 15 <= m < 20), ("Up 20%+", lambda m: m >= 20), ("All up", lambda m: m > 0),
                    ("All down", lambda m: m < 0)):
        s = later_score([a for a in rows if f(a["move"])])
        out.append(f"| {name} | {s['n']} | {s['below']} ({100 * s['below'] / s['n']:.0f}%) | {s['to_open']:+.2f}% | {s['avg']:+.2f}% | {s['mid']:+.2f}% "
                   f"| {s['only_later']} | {s['against']:+.1f}% | {s['worst']:+.1f}% |" if s else f"| {name} | 0 | | | | | | | |")
    return "One trading day later, at the official close:\n\n" + "\n".join(out)


def firsts(log):
    """The alerts that count: first ping per stock, direction and trading day."""
    seen, out = set(), []
    for a in log:
        t = a.get("track")
        if not t:
            continue
        k = (a["ticker"], a["move"] > 0, t["day"])
        if k not in seen:
            seen.add(k)
            out.append(a)
    return out


def score(rows):
    ok = [a["track"] for a in rows if a["track"]["status"] == "ok"]
    v = sorted(t["change"] for t in ok)
    if not v:
        return None
    mid = (v[(len(v) - 1) // 2] + v[len(v) // 2]) / 2
    return dict(n=len(v), fell=sum(x < 0 for x in v), avg=sum(v) / len(v), mid=mid, low=v[0], high=v[-1],
                sharp=sum(t["from_high"] <= -SHARP for t in ok))


def recap(rows, log):
    day = pd.Timestamp(rows[0]["track"]["day"])
    out = [f"📊 BIG MOVES · ALERT TO OPEN\n{day:%a %b} {day.day}"]
    skipped = []
    for a in sorted(rows, key=lambda a: -abs(a["track"].get("change", 0))):
        t = a["track"]
        if t["status"] != "ok":
            skipped.append(a["ticker"])
            continue
        up = t["change"] >= 0
        out.append(f"{'⬆️' if up else '⬇️'} {a['ticker']} {'ROSE' if up else 'FELL'} {abs(t['change']):.1f}%\n"
                   f"Alert ({'up' if a['move'] > 0 else 'down'} {abs(a['move']):.0f}%): {t['start']:.2f}\n"
                   + (f"Highest after: {t['high']:.2f} (+{(t['high'] / t['start'] - 1) * 100:.1f}%) at "
                      f"{ny(t['high_at']).tz_convert('Europe/Rome'):%H:%M} Rome\n" if t["high_at"] else "Never climbed above the alert price\n")
                   + f"Open: {t['open']:.2f} ({t['from_high']:+.1f}% from the high)"
                   + ("\n📉 SHARP FALL" if t["from_high"] <= -SHARP else ""))
    if skipped:
        out.append("Too few real trades, not counted: " + ", ".join(skipped))
    lines = []
    for name, up in (("Up moves", True), ("Down moves", False)):
        s = score([a for a in firsts(log) if (a["move"] > 0) == up])
        if s:
            lines.append(f"{name}: {s['fell']} of {s['n']} opened below the alert price, average {s['avg']:+.1f}%. "
                         f"Sharp falls from the high: {s['sharp']}")
    if lines:
        out.append("So far\n" + "\n".join(lines))
    return "\n\n".join(out)


def table(log):
    rows = firsts(log)
    groups = [("Up 15-20%", lambda m: 15 <= m < 20), ("Up 20%+", lambda m: m >= 20), ("All up", lambda m: m > 0),
              ("Down 15-20%", lambda m: -20 < m <= -15), ("Down 20%+", lambda m: m <= -20), ("All down", lambda m: m < 0)]
    out = ["| Group | Counted | Fell by the open | Average change | Middle result | Biggest fall | Biggest rise | Sharp fall from the high |",
           "|---|---|---|---|---|---|---|---|"]
    for name, f in groups:
        s = score([a for a in rows if f(a["move"])])
        out.append(f"| {name} | {s['n']} | {s['fell']} ({100 * s['fell'] / s['n']:.0f}%) | {s['avg']:+.2f}% | {s['mid']:+.2f}% "
                   f"| {s['low']:+.1f}% | {s['high']:+.1f}% | {s['sharp']} |" if s else f"| {name} | 0 | | | | | | |")
    left = sum(a["track"]["status"] != "ok" for a in rows)
    out.append(f"\n{len(rows)} alerts followed, {left} not counted (too few real trades, or no opening price).")
    return "\n".join(out)


def listing(log):
    out = ["| Day | Stock | Move at alert | Sent (NY) | Close before | Price after alert | High | High at (NY) | Low | Open | Alert to open | High to open | Day later | Alert to day later | Highest since the alert | Note |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    n = lambda x: f"{x:.2f}" if x is not None else ""
    for a in sorted(firsts(log), key=lambda a: (a["track"]["day"], a["time"]), reverse=True):
        t = a["track"]
        note = {"ok": "", "thin": "too few trades, not counted", "no trades": "nobody traded, not counted",
                "no open": "no opening price"}[t["status"]]
        ch = f"{t['change']:+.1f}%" if "change" in t else ""
        x = a.get("later") or {}
        lc = f"{x['change']:+.1f}%" if "change" in x else ""
        ag = f"{x['against']:+.1f}%" if "against" in x else ""
        fh = f"{t['from_high']:+.1f}%" if "from_high" in t else ""
        top = t["high_at"][5:16].replace("T", " ") if t.get("high_at") else ""
        out.append(f"| {t['day']} | {a['ticker']} | {a['move']:+.1f}% | {a['time'][5:16].replace('T', ' ')} {a['session']} | {n(a['base'])} "
                   f"| {n(t['start'])} | {n(t.get('high'))} | {top} | {n(t.get('low'))} | {n(t['open'])} | {ch} | {fh} | {n(x.get('close'))} | {lc} | {ag} | {note} |")
    return "\n".join(out)


def write_review(now):
    live = json.loads(bigmove.LOG.read_text()) if bigmove.LOG.exists() else []
    past = json.loads(PAST.read_text()) if PAST.exists() else []
    txt = (f"# Big moves: from the alert to the open\n\nUpdated {now:%Y-%m-%d %H:%M} NY. Stocks up or down 15%+ outside market hours. "
           "Minus = the stock fell between the alert and the open. Real traded prices, before costs. "
           "First alert per stock and day. "
           f"Sharp fall = the open is {SHARP:.0f}% or more below the highest price after the alert. The high is only known "
           "afterwards, so that fall is not a profit anyone could have made.\n\n## Live alerts\n\n" + table(live) + "\n\n" + later_table(live) + "\n\n" + listing(live) + "\n")
    if past:
        txt += ("\n## Replay of earlier days\n\nRebuilt afterwards with the same rules, every 15 minutes. "
                "These alerts were not sent at the time. No overnight (20:00-04:00 NY) alerts, that data is not available afterwards. "
                "Only stocks that still pass Alfredo's size and price limits today are included.\n\n"
                + table(past) + "\n\n" + later_table(past) + "\n\n" + listing(past) + "\n")
    REVIEW.parent.mkdir(exist_ok=True)
    REVIEW.write_text(txt)


def close_out(sc, log, now, pause=0.0):
    """Give every alert whose open has happened its result. Returns the ones finished now."""
    done = []
    for a in log:
        if a.get("track"):
            continue
        day = trade_day(a["day"], sc.session_close_time)
        if day is None:
            continue
        ready = pd.Timestamp(str(day)).tz_localize(NY) + pd.Timedelta(minutes=READY)
        if now < ready:
            continue
        bell = pd.Timestamp(f"{day} 09:30").tz_localize(NY)
        bars = minute_bars(sc, a["ticker"], sent(a) - pd.Timedelta(hours=1), bell)
        opened = sc.official_open(a["ticker"], day)
        late = now - ready > pd.Timedelta(hours=6)
        if bars is None or (opened is None and not late):
            continue          # Alpaca did not answer or no auction yet: try again at the next scan
        a["track"] = follow(a, day, bars, opened)
        done.append(a)
        time.sleep(pause)
    return done


def run(sc, now, all_past=False):
    log = json.loads(bigmove.LOG.read_text()) if bigmove.LOG.exists() else []
    settled = lambda rows: sum("later" in a for a in rows)     # also counts the ones that can't be checked
    before = settled(log)
    done, later = close_out(sc, log, now), later_out(sc, log, now)
    if done or settled(log) != before:
        bigmove.LOG.write_text(json.dumps(log, indent=1))
    past = json.loads(PAST.read_text()) if PAST.exists() else []
    m, before = now.hour * 60 + now.minute, settled(past)
    filled = []
    if not 9 * 60 + 15 <= m < READY:             # around the bell Alpaca belongs to Gianno
        filled = later_out(sc, past, now, limit=None if all_past else PAST_BATCH, pause=0.4)
    if settled(past) != before:
        PAST.write_text(json.dumps(past, indent=1))
    if not (done or later or filled):
        return
    write_review(now)
    keep = {id(a) for a in firsts(log)}
    for day in sorted({a["track"]["day"] for a in done}):
        rows = [a for a in done if a["track"]["day"] == day and id(a) in keep]
        if rows:
            sc.notify(recap(rows, log))
    for day in sorted({a["later"]["day"] for a in later}):
        rows = [a for a in later if a["later"]["day"] == day and id(a) in keep and a["later"]["status"] == "ok"]
        if rows:
            sc.notify(later_recap(rows, log))
    print(f"big move track: {len(done)} followed to the open, {len(later)} a day later, {len(filled)} replayed ones a day later")


def replay(sc, now, start):
    """Rebuild the alerts of past days: Yahoo finds candidates, Alpaca's real trades decide."""
    first = pd.Timestamp(start)
    names = [t for t in bigmove.quotes(sc) if "." not in t and "-" not in t]
    print(f"replay from {start}: {len(names)} stocks")
    cand = set()                      # (ticker, trading day it leads into)
    for i in range(0, len(names), 200):
        df = yf.download(names[i:i + 200], start=(first - pd.Timedelta(days=6)).date(), interval="5m", prepost=True,
                         group_by="ticker", progress=False, threads=True)
        for t in names[i:i + 200]:
            try:
                d = df[t].dropna(subset=["Close"]).tz_convert(NY)
            except KeyError:
                continue
            reg = d.between_time("09:30", "15:59")["Close"]
            closes = reg.groupby(reg.index.date).last()
            days = list(closes.index)
            for prev, day in zip(days, days[1:]):
                if pd.Timestamp(day) < first or day >= now.date():
                    continue
                gap = d[(d.index > reg.index[reg.index.date == prev][-1]) & (d.index < pd.Timestamp(f"{day} 09:30").tz_localize(NY))]
                if not gap.empty and max(gap["High"].max() / closes[prev] - 1, 1 - gap["Low"].min() / closes[prev]) >= 0.13:
                    cand.add((t, prev, day))
        print(f"  {min(i + 200, len(names))} checked, {len(cand)} candidates")
    log = []
    for t, prev, day in sorted(cand, key=lambda c: (c[2], c[0])):
        m = pd.Timestamp.now(tz=NY)
        while 9 * 60 + 20 <= m.hour * 60 + m.minute < 9 * 60 + 50:   # the bell belongs to Gianno
            time.sleep(60)
            m = pd.Timestamp.now(tz=NY)
        ct = sc.session_close_time(prev) or "16:00"
        shut = pd.Timestamp(f"{prev} {ct}").tz_localize(NY)
        bell = pd.Timestamp(f"{day} 09:30").tz_localize(NY)
        j = sc.alpaca_get("/v2/stocks/bars", symbols=t, timeframe="1Day", feed="sip",
                          start=f"{prev}T00:00:00Z", end=f"{prev}T23:59:59Z")
        base = ((j.get("bars") or {}).get(t) or [{}])[0].get("c")
        bars = minute_bars(sc, t, shut - pd.Timedelta(hours=1), bell)
        if not base or not bars or bigmove.split_near(t, bell):
            continue
        hits = []
        for at in pd.date_range(shut + pd.Timedelta(minutes=15), bell - pd.Timedelta(minutes=15), freq="15min"):
            sess = bigmove.session_of(at, sc.session_close_time)
            if sess not in ("pre", "post"):
                continue
            seen = [b for b in bars if max(shut, at - pd.Timedelta(minutes=bigmove.MAX_AGE_MIN)) <= b["t"] < at]
            if not seen:
                continue
            move = round((seen[-1]["p"] / base - 1) * 100, 1)
            h = dict(ticker=t, base=round(base, 2), price=round(seen[-1]["p"], 2), move=move, session=sess)
            if abs(move) >= bigmove.BIG_MOVE and bigmove.fresh([h], hits, str(day)):
                h.update(day=str(day), time=at.isoformat(timespec="minutes"))
                hits.append(h)
        log += hits
        time.sleep(0.6)
    close_out(sc, log, now, pause=0.6)
    later_out(sc, log, now, pause=0.4)
    PAST.write_text(json.dumps([a for a in log if a.get("track")], indent=1))
    write_review(now)
    print(f"replay done: {len(cand)} candidates, {len(log)} alerts")
