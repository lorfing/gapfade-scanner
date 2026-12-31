"""
BIG MOVE alert: any US-listed stock up OR down 15%+ vs its last regular close in
after-hours, overnight or pre-market. Alert only: it never reaches the paper bot and
keeps its own log (data/bigmoves.json), so the gap-fade stats stay clean.
bigtrack.py then follows every alert to the next open.
Pre/after-hours prices: Yahoo screener quotes. Overnight: Alpaca's overnight feed.
"""
import json
from pathlib import Path

import pandas as pd
import yfinance as yf
from yfinance import EquityQuery

import bigtrack
import tags

# ---- thresholds (tune these) ----
BIG_MOVE = 15.0            # % up or down that triggers a ping
STEP = 10.0                # ping again when the move grows by this many more points
MIN_CAP = 300e6            # below this, 15% moves happen all day long
MIN_AVG_VOL = 200_000
MIN_PRICE = 2
MAX_AGE_MIN = 90           # ignore older prints
PER_MESSAGE = 8
EXCHANGES = {"NMS", "NGM", "NCM", "NYQ", "ASE", "PCX", "BTS"}   # listed only, no OTC
# ---------------------------------
LOG = Path(__file__).parent / "data" / "bigmoves.json"
LABEL = {"pre": "PRE-MARKET", "post": "AFTER HOURS", "night": "OVERNIGHT"}


def session_of(now, close_time):
    """pre / post / night / None. close_time(day) gives 'HH:MM', or None when the market is closed."""
    m, wd = now.hour * 60 + now.minute, now.weekday()
    if m >= 20 * 60:
        return "night" if wd in (6, 0, 1, 2, 3) else None
    if wd >= 5:
        return None
    if m < 4 * 60:
        return "night"
    ct = close_time(now.date())
    if ct is None:
        return None
    if m < 9 * 60 + 30:
        return "pre"
    h, mi = map(int, ct.split(":"))
    return "post" if m >= h * 60 + mi + 5 else None      # 13:00 on early-close days


def setup_day(now):
    """The trading day this move leads into; one ping per stock and direction for each."""
    d = now.normalize()
    if now.hour >= 12:
        d += pd.Timedelta(days=1)
    while d.weekday() >= 5:
        d += pd.Timedelta(days=1)
    return f"{d:%Y-%m-%d}"


KEPT = {}      # the last full answer: overnight only the last close and the names are needed from it


def quotes_or_kept(sc, session, now):
    """Yahoo's list, or overnight the one from earlier the same evening when Yahoo refuses (Dec 30: 5 checks lost)."""
    try:
        KEPT.update(at=now, qs=quotes(sc), after_close=session in ("post", "night"))
    except Exception:
        if session != "night" or not KEPT.get("after_close") or now - KEPT["at"] > pd.Timedelta(hours=11):
            raise
        print("big move: using the last list")
    return KEPT["qs"]


def quotes(sc):
    q = EquityQuery("and", [
        EquityQuery("eq", ["region", "us"]),
        EquityQuery("gt", ["intradaymarketcap", MIN_CAP]),
        EquityQuery("gt", ["avgdailyvol3m", MIN_AVG_VOL]),
        EquityQuery("gt", ["intradayprice", MIN_PRICE]),
    ])
    out, off = {}, 0
    while off < 6000:
        page = sc.screen(q, off)
        if not page:
            break
        out.update({x["symbol"]: x for x in page if x.get("exchange") in EXCHANGES})
        off += 250
    return out


def find(session, now, qs, night):
    hits = []
    for t, x in qs.items():
        base = x.get("regularMarketPrice")
        if session == "night":
            price, ts = (night.get(t) or (None, None))[:2]
        else:
            price, ts = x.get(f"{session}MarketPrice"), x.get(f"{session}MarketTime")
            ts = pd.Timestamp(ts, unit="s", tz="UTC") if ts else None
        if not base or not price or ts is None or now - ts > pd.Timedelta(minutes=MAX_AGE_MIN):
            continue
        move = (price / base - 1) * 100
        if abs(move) >= BIG_MOVE:
            hits.append(dict(ticker=t, name=x.get("shortName") or t, base=round(base, 2), price=round(price, 2),
                             move=round(move, 1), cap=x.get("marketCap") or 0, session=session))
    return sorted(hits, key=lambda h: -abs(h["move"]))


def fresh(hits, log, day):
    out = []
    for h in hits:
        old = [abs(a["move"]) for a in log
               if a["ticker"] == h["ticker"] and a["day"] == day and a["move"] * h["move"] > 0]
        if not old or abs(h["move"]) >= max(old) + STEP:
            h["again"] = bool(old)
            out.append(h)
    return out


def split_near(ticker, now):
    """A stock split looks like a huge move but is not one."""
    try:
        s = yf.Ticker(ticker).splits
        return any(abs((d.date() - now.date()).days) <= 4 for d in s.index)
    except Exception:
        return False


def fmt(hits, now):
    out = []
    for h in hits:
        up = h["move"] > 0
        cap = f"${h['cap'] / 1e9:.1f}B" if h["cap"] >= 1e9 else f"${h['cap'] / 1e6:.0f}M"
        lines = [f"{'🟢' if up else '🔴'} {h['ticker']} {'UP' if up else 'DOWN'} {abs(h['move']):.1f}%"
                 + (" · STILL MOVING" if h.get("again") else ""),
                 f"{h['name']} · {cap}",
                 f"{h['base']:.2f} → {h['price']:.2f}"]
        if h.get("headline"):
            lines.append("📰 " + h["headline"][:110])
        lines += tags.lines(h)
        if h.get("thin"):
            lines.append("🧊 few trades seen so far, price may not be real")
        out.append("\n".join(lines))
    head = f"🚨 BIG MOVE 🚨\n{LABEL[hits[0]['session']]} · {now.tz_convert('Europe/Rome'):%a %H:%M} Rome"
    return (head + "\n\n" + "\n\n".join(out)).upper()


def run(sc, now, dry=False):
    """sc = the scanner module (shared price feeds, news lookup and messaging)."""
    session = session_of(now, sc.session_close_time)
    if not session:
        print("big move: market session closed")
        return
    qs = quotes_or_kept(sc, session, now)
    night = sc.alpaca_overnight([t for t in qs if "-" not in t and "." not in t]) if session == "night" else {}
    log = json.loads(LOG.read_text()) if LOG.exists() else []
    if not dry and bigtrack.record_path(log, night, now):
        LOG.write_text(json.dumps(log[-2000:], indent=1))
    day = setup_day(now)
    hits = find(session, now, qs, night)
    new = [h for h in fresh(hits, log, day) if not split_near(h["ticker"], now)]
    print(f"big move {session}: {len(qs)} stocks, "
          f"{len(night) if session == 'night' else sum(1 for x in qs.values() if x.get(session + 'MarketPrice'))} priced, "
          f"{len(hits)} over {BIG_MOVE:.0f}%, {len(new)} new")
    for h in new:
        h.update(day=day, time=now.isoformat(timespec="minutes"), headline=sc.headline(h["ticker"], now))
        tags.add(h, sc.last_close(now), now)
        try:
            n, dollars, _ = sc.recent_trading(h["ticker"], session, now)
            h["thin"] = n < sc.THIN_TRADES or dollars < sc.THIN_DOLLARS
        except Exception as e:
            print("big move trades:", repr(e))
    if dry:
        if session != "night":      # also check that the overnight feed answers for the whole list
            syms = [t for t in qs if "-" not in t and "." not in t]
            print(f"overnight feed check: {len(sc.alpaca_overnight(syms))} of {len(syms)} stocks priced")
        print(fmt(new, now) if new else "big move: nothing to send")
        return
    for i in range(0, len(new), PER_MESSAGE):
        sc.notify(fmt(new[i:i + PER_MESSAGE], now))
        for h in new[i:i + PER_MESSAGE]:      # minutes after `time`: following starts once the message is out
            h["sent"] = pd.Timestamp.now(tz=now.tz).isoformat(timespec="seconds")
    if new:
        LOG.parent.mkdir(exist_ok=True)
        LOG.write_text(json.dumps((log + new)[-2000:], indent=1))
