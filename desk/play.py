"""Gianno's day trades on the PAPER account: the strategy yann picked from the desk, traded beside his overnight shorts
and counted apart from them.

What to trade is kept in the brain (desk_state key "play"), because this repo and its logs are public:
  {"strategy_id", "side": "short", "when": [["pre_gap", ">", x], ["ret20", "<", y]], "size": dollars, "max": trades a day, "from": day}
Never print tickers, rules or results here. They go to the brain (desk_trades, ids starting with "play|") and to Telegram.

Two short jobs a day (the "play" job of desk.yml, started by Alfredo's loop, with GitHub's timer as a backup):
  before the open   9:00 list the liquid stocks, 9:24 look at the prices, 9:26 send the orders, 9:32 book the real fills
  before the close  buy everything back 2 minutes before the close, book it, and compare with the official prices
Alpaca's paper account never fills auction orders, so these are market orders that wait for the bell.
Every order has a fixed name for its day and stock and Alpaca refuses a name twice, so a second run can never trade twice.
"""
import os
import re
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import prices as P          # noqa: E402  (names of what is not a common stock)
import trader as G          # noqa: E402  (Gianno's connection to the paper account)
from brain import Brain     # noqa: E402
from lab import MIN_DVOL, MIN_PRICE, OPS     # noqa: E402

NY = "America/New_York"
KNOWN = {"pre_gap", "ret20"}
DOLLARS = 50_000            # traded before the open, as in the tests
NEAR = 3                    # % away from the last close at 9:15 to stay on the list
now = lambda: pd.Timestamp.now(tz=NY)
iso = lambda t: t.tz_convert("UTC").isoformat()


def log(*a):
    print(f"[{now():%H:%M:%S}]", *a, flush=True)


def tell(text):
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if tok and chat:
        try:
            r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", data=dict(chat_id=chat, text=text[:3900]), timeout=20)
            log("telegram", r.status_code)
        except requests.RequestException as e:      # a message must never stop a buy-back
            log("telegram", type(e).__name__)


money = lambda x: f"{'+' if x >= 0 else '-'}${abs(x):,.0f}"


def wait_until(t):
    time.sleep(max(0, (t - now()).total_seconds()))


def data(path, **params):
    """Market data, without the desk's long pauses: this runs right before the bell."""
    for k in range(6):
        r = requests.get("https://data.alpaca.markets" + path, params=params, headers=G._hdr(), timeout=40)
        if r.status_code != 429 and r.status_code < 500:
            break
        time.sleep(3 * (k + 1))
    r.raise_for_status()
    return r.json()


def bars(syms, timeframe, start, end, adjustment="raw", n=200):
    end = min(end, now() - pd.Timedelta(minutes=16))            # the free plan shows all exchanges 15 minutes late
    out = {}
    for i in range(0, len(syms), n):
        token = None
        while True:
            j = data("/v2/stocks/bars", symbols=",".join(syms[i:i + n]), timeframe=timeframe, start=iso(start), end=iso(end), feed="sip",
                     limit=10000, adjustment=adjustment, **({"page_token": token} if token else {}))
            for s, bs in (j.get("bars") or {}).items():
                out.setdefault(s, []).extend(bs)
            token = j.get("next_page_token")
            if not token:
                break
    return out


def session(day):
    """(open, close) of a trading day in New York time, or None."""
    j = G.api("GET", "/v2/calendar", params=dict(start=str(day), end=str(day))) or []
    if not j or j[0]["date"] != str(day):
        return None
    return tuple(pd.Timestamp(f"{day} {j[0][k]}").tz_localize(NY) for k in ("open", "close"))


def stocks():
    """{symbol: can it be shorted} for common stocks, chosen by name like the test bench does."""
    out = {}
    for a in G.api("GET", "/v2/assets", params=dict(status="active", asset_class="us_equity")) or []:
        s, name = a["symbol"], a.get("name") or ""
        if (a.get("exchange") in ("NYSE", "NASDAQ", "ARCA", "AMEX", "BATS") and re.fullmatch(r"[A-Z]{1,5}", s) and s not in P.FUNDS
                and not P.IS_FUND.search(name) and not P.NOT_STOCK.search(name)):
            out[s] = bool(a.get("shortable") and a.get("easy_to_borrow"))
    return out


def fits(when, **x):
    return all(bool(OPS[op](x[f], v)) for f, op, v in when if f in x)


def daily(syms, day, when):
    """Liquid stocks whose last month fits: {symbol: (last close, % in 20 days)}. Only what was known the evening before."""
    end = pd.Timestamp(day).tz_localize(NY)
    raw = bars(syms, "1Day", end - pd.Timedelta(days=45), end - pd.Timedelta(minutes=1))
    last = max((b["t"][:10] for bs in raw.values() for b in bs), default=None)
    ok = {}
    for s, bs in raw.items():
        d = bs[-20:]
        if len(bs) >= 21 and bs[-1]["t"][:10] == last and bs[-1]["c"] >= MIN_PRICE and np.median([b["v"] * b["vw"] for b in d]) >= MIN_DVOL:
            ok[s] = bs[-1]["c"]
    adj = bars(sorted(ok), "1Day", end - pd.Timedelta(days=45), end - pd.Timedelta(minutes=1), "all")
    out = {}
    for s, c in ok.items():
        bs = adj.get(s, [])
        if len(bs) >= 21:
            r = (bs[-1]["c"] / bs[-21]["c"] - 1) * 100
            if fits(when, ret20=r):
                out[s] = (c, r)
    return out, last


def premarket(syms, day):
    """{symbol: (last price, dollars since 8:00)} from all exchanges. Live, it is 16 minutes behind."""
    at = lambda hm: pd.Timestamp(f"{day} {hm}").tz_localize(NY)
    return {s: (bs[-1]["c"], sum(b["v"] * b["vw"] for b in bs)) for s, bs in bars(syms, "5Min", at("08:00"), at("09:24:59"), n=400).items() if bs}


def yahoo(syms, day):
    """{symbol: last price before the open}: Yahoo is not delayed."""
    import scanner
    out = {}
    for i in range(0, len(syms), 200):
        for s, d in scanner.bars(syms[i:i + 200], period="1d").items():
            d = d[(d.index.date == pd.Timestamp(day).date()) & (d.index.hour * 60 + d.index.minute < 570)]
            if len(d):
                out[s] = float(d["Close"].iloc[-1])
    return out


def read(syms, day, traded):
    """Yahoo's prices, asked again with a new login when it leaves out stocks that did trade: (prices, share of those it knows)."""
    import scanner
    px = yahoo(sorted(syms), day)
    known = lambda: len(traded & set(px)) / len(traded) if traded else 1.0
    if known() < 0.9:
        scanner.yahoo_login("csrf")
        px |= yahoo(sorted(traded - set(px)), day)
    return px, known()


def pick(rule, base, price, usd):
    """Today's signals, biggest gap first: rows of (symbol, price, gap, 20-day move)."""
    rows = []
    for s, (close, r) in base.items():
        if s not in price or usd.get(s, 0) < DOLLARS:
            continue
        gap = (price[s] / close - 1) * 100
        if abs(gap) < 100 and fits(rule["when"], pre_gap=gap):      # more than double is nearly always a reverse split
            rows.append((s, price[s], gap, r))
    return sorted(rows, key=lambda x: -abs(x[2]))[:rule["max"]]


def order(name):
    """The order with this name, or None if there is none. No answer is not the same as no order."""
    for k in range(6):
        try:
            r = requests.get(f"{G.TRADING}/v2/orders:by_client_order_id", params=dict(client_order_id=name), headers=G._hdr(), timeout=20)
            if r.ok or r.status_code == 404:
                return r.json() if r.ok else None
        except requests.RequestException:
            pass
        time.sleep(2 * (k + 1))
    raise RuntimeError("Alpaca does not answer about an order")


def send(name, sym, qty, side):
    """A market order under a fixed name. If that name exists already, the first order counts."""
    return order(name) or G.api("POST", "/v2/orders", json=dict(symbol=sym, qty=str(qty), side=side, type="market", time_in_force="day",
                                                                client_order_id=name)) or order(name)


def row(rule, day, sym, status, **x):
    return dict(id=f"play|{day}|{sym}", strategy_id=rule["strategy_id"], ticker=sym, side="short", status=status, updated_at=iso(now()), **x)


def enter(brain, rule, day, opens):
    shortable = stocks()
    base, last = daily(sorted(shortable), day, rule["when"])
    log(f"{len(shortable)} stocks, {len(base)} on the first list, prices to {last}")
    wait_until(opens - pd.Timedelta(minutes=15))
    traded = {s for s, (_, d) in premarket(sorted(base), day).items() if d >= DOLLARS} if base else set()
    first, share = read(base, day, traded)
    seen = dict(day=str(day), at=iso(now()), prices_to=last, listed=len(base), traded=len(traded), read=len(first), covered=round(share, 3))
    brain.state("play_last", seen)
    if share < 0.8:                           # a blind morning must not look like a quiet one
        raise RuntimeError(f"no price for {(1 - share) * 100:.0f}% of the stocks that traded before the open")
    base = {s: v for s, v in base.items() if s in first and abs(first[s] / v[0] - 1) * 100 >= NEAR}
    usd = {s: d for s, (_, d) in premarket(sorted(base), day).items()} if base else {}
    log(f"{len(base)} on the short list")
    wait_until(opens - pd.Timedelta(minutes=5, seconds=40))
    price, share = read(base, day, set(base)) if base else ({}, 1.0)
    signals = pick(rule, base, price, usd)
    brain.state("play_last", seen | dict(near=len(base), covered_late=round(share, 3), signals=len(signals)))
    if share < 0.8:
        raise RuntimeError(f"no price for {(1 - share) * 100:.0f}% of the short list right before the open")
    if now() > opens - pd.Timedelta(minutes=2):
        log("too late for the open")
        brain.event("gianno", "Missed the open for the day shorts", "The price check took too long, so no order was sent.", "bad")
        return
    pos = G.api("GET", "/v2/positions")
    acc = G.api("GET", "/v2/account") or {}
    if pos is None or not acc.get("equity"):
        raise RuntimeError("the paper account does not answer")
    held = {p["symbol"] for p in pos} | {o["symbol"] for o in G.api("GET", "/v2/orders", params=dict(status="open", limit=500)) or []
                                         if not o["client_order_id"].startswith("play-")}
    room, rows = int(float(acc["equity"]) // rule["size"]), []
    known = {t["ticker"] for t in todays(brain, day)}          # a second run only adds what is missing
    for s, px, gap, r in signals:
        if s in known:
            continue
        raw = dict(play=True, pre_gap=round(gap, 2), ret20=round(r, 2), seen=px)
        qty = int(rule["size"] // px)
        why = ("already held by another trade" if s in held else "cannot be shorted on Alpaca" if not shortable[s]
               else "one share costs too much" if qty < 1 else "no capital left" if room < 1 else "")
        room -= not why
        rows.append(row(rule, day, s, "skipped" if why else "pending", qty=None if why else qty, reason=why, placed_at=iso(now()), raw=raw))
    brain.upsert("desk_trades", rows)         # written down first: whatever happens next, the buy-back knows about it
    for t in rows:
        if t["status"] == "pending":
            send(f"play-in-{day}-{t['ticker']}", t["ticker"], t["qty"], "sell")
    log(f"{len(signals)} signals")
    wait_until(opens + pd.Timedelta(minutes=2))
    booked = book_entries(brain, rule, day)
    lines = [f"🔻 {t['ticker']} {t['qty']:g} @ ${t['entry_price']:.2f} (was +{t['raw']['pre_gap']:.1f}% before the open)" for t in booked if t["status"] == "open"]
    lines += [f"⏸ {t['ticker']} skipped: {t['reason']}" for t in booked if t["status"] == "skipped"]
    lines += [f"⚪ {t['ticker']} not shorted: {t['reason']}" for t in booked if t["status"] == "unfilled"]
    lines += [f"⚠️ {t['ticker']}: the short is not filled yet" for t in booked if t["status"] == "pending"]
    if lines:
        tell("🤖 Gianno · day shorts\n" + "\n".join(lines) + "\nHe buys back just before the close.")


def todays(brain, day):
    return brain.select("desk_trades", where=[["id", "like", f"play|{day}|%"]])


def book_entries(brain, rule, day):
    """What Alpaca really filled, never what was asked."""
    out = []
    for t in todays(brain, day):
        if t["status"] == "pending":
            o = order(f"play-in-{day}-{t['ticker']}") or dict(status="refused")
            q = float(o.get("filled_qty") or 0)
            if q and o["status"] in ("filled", "canceled", "expired"):
                t.update(status="open", qty=q, entry_price=float(o["filled_avg_price"]), placed_at=o["filled_at"] or t["placed_at"])
            elif o.get("status") in ("refused", "rejected", "canceled", "expired"):
                t.update(status="unfilled", reason=f"order {o['status']}")
            t["updated_at"] = iso(now())
            brain.upsert("desk_trades", [t])
        out.append(t)
    return out


def leave(brain, rule, day, closes):
    seen = brain.state("play_last") or {}
    if rule.get("on") and seen.get("day") != str(day) and seen.get("missed") != str(day):
        tell("⚠️ Gianno check\nThe day shorts job never read the prices this morning, so it opened no short. Claude looks into it.")
        brain.state("play_last", seen | dict(missed=str(day)))
        brain.mistake(id="play-no-morning", agent="gianno", title="No day shorts reading", what_happened=f"{day}: the job before the open never read the prices.",
                      rule="The job before the close checks that the morning was read.", status="open")
    if not any(t["status"] in ("pending", "open") for t in todays(brain, day)):
        if now() > closes + pd.Timedelta(minutes=17):
            official(brain, day)
        return log("nothing to buy back")
    wait_until(closes - pd.Timedelta(minutes=2))
    for t in todays(brain, day):              # nothing may start this late
        if t["status"] == "pending" and (o := order(f"play-in-{day}-{t['ticker']}")) and o["status"] not in ("filled", "canceled", "expired", "rejected"):
            G.cancel_wait(o["id"])
    mine = [t for t in book_entries(brain, rule, day) if t["status"] == "open"]
    for t in mine:
        pos = G.short_position(t["ticker"])   # only ever buy what is really short
        if pos:
            send(f"play-out-{day}-{t['ticker']}", t["ticker"], int(min(pos[0], t["qty"])), "buy")
    end = max(closes, now()) + pd.Timedelta(minutes=1)
    left = book_exits(brain, day, mine)
    while left and now() < end:
        time.sleep(5)
        left = book_exits(brain, day, left)
    for t in left:                            # still short after the bell: buy in the evening session instead
        o = order(f"play-out-{day}-{t['ticker']}")
        if o and o["status"] not in ("filled", "canceled", "expired", "rejected"):
            G.cancel_wait(o["id"])
        pos = G.short_position(t["ticker"])
        if pos and pos[1]:
            G.api("POST", "/v2/orders", json=dict(symbol=t["ticker"], qty=str(int(min(pos[0], t["qty"]))), side="buy", type="limit", time_in_force="day",
                                                  extended_hours=True, limit_price=str(round(pos[1] * 1.02, 2)), client_order_id=f"play-late-{day}-{t['ticker']}"))
    if left:
        tell("⚠️ Gianno check\nNot bought back by the close: " + ", ".join(t["ticker"] for t in left) + ". I am trying again in the evening session.")
    wait_until(closes + pd.Timedelta(minutes=18))
    left = book_exits(brain, day, left)
    official(brain, day)
    done = [t for t in todays(brain, day) if t["status"] == "closed"]
    if done:
        lines = [f"{'✅' if t['pnl'] > 0 else '❌'} {t['ticker']} ${t['entry_price']:.2f} → ${t['exit_price']:.2f} {money(t['pnl'])} ({t['pnl_pct']:+.1f}%)" for t in done]
        past = [t["pnl"] for t in brain.select("desk_trades", "pnl", [["id", "like", "play|%"], ["status", "eq", "closed"]])]
        tell("🤖 Gianno · day shorts\n" + "\n".join(lines) + f"\nToday {money(sum(t['pnl'] for t in done))}. "
             f"So far {sum(p > 0 for p in past)} of {len(past)} won, {money(sum(past))}.")
    if left:
        brain.mistake(id="play-not-closed", agent="gianno", title="A day short was still open after the close", status="open",
                      what_happened=f"{len(left)} on {day}", rule="Day shorts are bought back before the close, or in the evening session.")


def book_exits(brain, day, mine):
    """Book every buy-back Alpaca filled completely. Returns the trades that are still open."""
    left = []
    for t in mine:
        os_ = [o for o in (order(f"play-{k}-{day}-{t['ticker']}") for k in ("out", "late")) if o and float(o.get("filled_qty") or 0)]
        q = sum(float(o["filled_qty"]) for o in os_)
        if q < t["qty"]:
            left.append(t)
            continue
        late = any(o["client_order_id"].startswith("play-late-") for o in os_)
        x = sum(float(o["filled_qty"]) * float(o["filled_avg_price"]) for o in os_) / q
        t.update(status="closed", exit_price=round(x, 4), closed_at=max(o["filled_at"] for o in os_), updated_at=iso(now()),
                 pnl=round((t["entry_price"] - x) * t["qty"], 2), pnl_pct=round((1 - x / t["entry_price"]) * 100, 2),
                 reason="after the close" if late else "before the close")
        brain.upsert("desk_trades", [t])
    return left


def official(brain, day):
    """Put the official opening and closing price next to every signal, traded or not: that is what the test assumed."""
    ts = todays(brain, day)
    st = pd.Timestamp(day).tz_localize(NY)
    px = bars([t["ticker"] for t in ts], "1Day", st, st + pd.Timedelta(hours=23)) if ts else {}
    for t in ts:
        b = [b for b in px.get(t["ticker"], []) if b["t"][:10] == str(day)]
        if b:
            t["raw"] = t["raw"] | dict(official_open=b[0]["o"], official_close=b[0]["c"], as_tested=round((1 - b[0]["c"] / b[0]["o"]) * 100, 2))
            brain.upsert("desk_trades", [t | dict(updated_at=iso(now()))])


def rehearse(brain, rule, day):
    """No trades: the signals of a past day, written to the brain to compare with the test bench, and one order sent and withdrawn."""
    base, last = daily(sorted(stocks()), day, rule["when"])
    pre = premarket(sorted(base), day)
    rows = pick(rule, base, {s: x for s, (x, _) in pre.items()}, {s: d for s, (_, d) in pre.items()})
    name = f"play-test-{now():%Y%m%d%H%M%S}"
    o = send(name, "F", 1, "sell") if (session(now().date()) or (None,))[0] is None else None       # only while the market is shut all day
    end = G.cancel_wait(o["id"]) if o else {}
    brain.state("play_rehearsal", dict(day=day, prices_to=last, first_list=len(base), signals=[dict(ticker=s, price=p, pre_gap=round(g, 2), ret20=round(r, 2)) for s, p, g, r in rows],
                                       order=o and o.get("status"), withdrawn=end.get("status"), again=bool(o) and (send(name, "F", 1, "sell") or {}).get("id") == o["id"]))
    log("rehearsal done")


def main():
    brain, day = Brain(), now().date()
    rule = brain.state("play")
    if not rule:
        return log("nothing to trade")
    assert rule["side"] == "short" and {c[0] for c in rule["when"]} == KNOWN, "this rule cannot be traded yet"
    if len(sys.argv) > 1 and sys.argv[1]:
        return rehearse(brain, rule, sys.argv[1])
    s = session(day)
    if not s or str(day) < rule["from"]:
        return log("no trading today")
    opens, closes = s
    try:
        if opens - pd.Timedelta(minutes=95) <= now() < opens - pd.Timedelta(minutes=3):
            if rule.get("on"):
                enter(brain, rule, day, opens)
        elif closes - pd.Timedelta(minutes=130) <= now() < closes + pd.Timedelta(hours=2):
            leave(brain, rule, day, closes)
        else:
            log("not near the open or the close")
    except Exception as e:
        tell("⚠️ Gianno check\nThe day shorts job stopped with an error. Claude looks into it. Open shorts are visible in Alpaca.")
        e.told = True                         # said before anything else: the brain may be what is broken
        brain.mistake(id="crash-play", agent="gianno", title="The day shorts job crashed", what_happened=f"{type(e).__name__}: {str(e)[:300]}",
                      rule="Orders have fixed names, so the job can be started again at any time.", status="open")
        raise


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        if not getattr(e, "told", False):
            tell("⚠️ Gianno check\nThe day shorts job could not start. Claude looks into it.")
        raise
