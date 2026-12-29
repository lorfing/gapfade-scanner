"""
Gianno: paper-trading bot for Alfredo's alerts (Alpaca PAPER account only).

Plan agreed with yann (Dec 21 2026, see thread):
  entry  - when Alfredo alerts, short with a limit order just under the alert price
           (after-hours, overnight or pre-market; Alpaca only takes limit orders then)
  size   - $5,000 per trade (20%+ movers too); as many shorts as the $100k capital allows
           (no margin: open shorts stay under the account equity)
  exit   - match Alfredo's recap (yann, Dec 21): no take profit, buy back in the opening auction (market-on-open), same as the
           scoreboard's "short to open"; anything still open after 9:35 is bought at market.
           Safety stop at +8% above entry: on Alfredo's 194 recapped alerts (Dec 8-18) an 8%
           stop never changed a result, while 1.5% flipped 7 winners into losses. Alpaca runs no stop orders outside 9:30-16:00, so the bot checks prices every
           5 minutes itself.
  re-alerts ("STILL RISING") never add to a short.
  crowded mornings (yann, Dec 23) - no new shorts overnight or premarket while 20+ stocks are jumping, and
           unfilled orders are cancelled. Two years of real prices: shorts on such mornings lost 0.41% each,
           on quieter ones they were about even. Shorts already open keep their plan (8% stop, bought at the bell).
  bitcoin (yann, Dec 23) - only one bitcoin stock short at a time. If several alert together, the biggest jump is taken.
  results nights (yann, Dec 24) - no evening short when the company filed its results since the close (tags.py).
           Such shorts lost on average in both checks; if the filing list does not answer, he trades as before.
  the bell - buy-backs go out first, are followed until they fill, and a late or missing one is reported at
           once. A separate job (bell.yml) checks Alpaca at 9:31 and buys back if the loop did not.
STOPPED (yann, Dec 29): no new shorts from Alfredo's alerts any more. Everything below only finishes what is still open.
Trades are logged in data/trades.json.
His second strategy, in at the open and out at the close (yann, Dec 25), runs apart from this file: see desk/play.py.
"""
import json, math, os
from pathlib import Path

import pandas as pd
import requests

ENABLED = True              # master switch: no orders are sent while False (go-live: yann, Dec 21)
SIZE = 5000
TP = None                   # no take profit: hold to the open like Alfredo's recap (was 3%)
SL = 0.08                   # safety stop; never triggered on Alfredo's 194 recapped alerts
LIMIT_UNDER = 0.005         # entry limit 0.5% under the alert price, to get filled
STOPPED = "2026-12-29T17:43-05:00"   # yann, Dec 29: no new shorts on Alfredo's alerts, they lost money at real prices. Shorts still
                            # open are followed and bought back as before. None = trade them again
CROWDED = 20                # this many stocks jumping = crowded morning, no new shorts
BITCOIN = set("MSTR HOOD COIN CRCL MARA RIOT CLSK IREN CIFR HUT WULF CORZ BITF BTBT BTDR BMNR SBET GLXY".split())
                            # they move with bitcoin, so two of them are nearly the same bet (yann, Dec 23): one at a time
NO_NEW = ("2026-12-24T13:00-05:00", "2026-12-27T20:00-05:00")   # no new shorts Thursday evening: no way out until Monday (yann)
LATE = 9 * 60 + 33          # a buy-back after this is late
ENTRY_TTL_MIN = 30          # cancel an unfilled entry after 30 minutes
CHASE_UNDER = 0.003         # re-priced entry: 0.3% under the live price
GAP_ALIVE = 0.02            # stop chasing once the stock is less than 2% above its prior close
LAST_ENTRY = 9 * 60 + 20    # no new shorts after 9:20 NY (too late for the opening auction)
MOO_FROM, MOO_CUTOFF = 7 * 60, 9 * 60 + 27   # Alpaca rejects opening-auction orders after 9:28
USE_OPG = False             # Alpaca PAPER does not fill opening-auction orders (OKLO's expired on Dec 21),
                            # so the paper bot sends a market order right at 9:30 instead. Live: True.
OPEN_EXIT_UNTIL = 9 * 60 + 40   # market buy-back window after the bell

TRADING = "https://paper-api.alpaca.markets"   # paper only, never the live endpoint
DATA = "https://data.alpaca.markets"
HERE = Path(__file__).parent
TRADES = HERE / "data" / "trades.json"
NY = "America/New_York"


def _hdr():
    return {"APCA-API-KEY-ID": os.getenv("ALPACA_KEY_ID", "").strip(),
            "APCA-API-SECRET-KEY": os.getenv("ALPACA_SECRET_KEY", "").strip()}


def api(method, path, **kw):
    import time
    for attempt in range(5):
        r = requests.request(method, TRADING + path, headers=_hdr(), timeout=30, **kw)
        if r.status_code != 429:
            break
        time.sleep(3 * (attempt + 1))
    if r.status_code >= 300:
        print("alpaca trade:", method, path, r.status_code, r.text[:300])
        return None
    return r.json() if r.text else {}


def load():
    return json.loads(TRADES.read_text()) if TRADES.exists() else []


def save(t):
    TRADES.parent.mkdir(exist_ok=True)
    TRADES.write_text(json.dumps(t, indent=1))


def _notify(text):
    from scanner import notify
    notify(text)


def short_position(sym):
    """Alpaca's own view of the short: (shares, Alpaca's current price), or None if not short."""
    r = requests.get(f"{TRADING}/v2/positions/{sym}", headers=_hdr(), timeout=20)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    p = r.json()
    if p.get("side") != "short":
        return None
    return abs(int(float(p["qty"]))), float(p.get("current_price") or 0) or None


def last_price(sym, now):
    """Price used for the stop: Alpaca's own mark for the open short (the same number the Alpaca
    P&L uses). On Dec 21 the old IEX/Yahoo lookup read ASTS at $28.70 while it traded ~$31-33,
    which fired a false take-profit. Fallbacks only if Alpaca gives no mark."""
    try:
        pos = short_position(sym)
        if pos and pos[1]:
            return pos[1]
    except Exception as e:
        print("position price:", sym, repr(e))
    m = now.hour * 60 + now.minute
    feed = "overnight" if (m >= 20 * 60 or m < 4 * 60) else "iex"
    try:
        r = requests.get(f"{DATA}/v2/stocks/{sym}/trades/latest", params={"feed": feed},
                         headers=_hdr(), timeout=20)
        if r.ok:
            tr = r.json().get("trade") or {}
            ts = pd.Timestamp(tr.get("t")) if tr.get("t") else None
            if tr.get("p") and ts is not None and now - ts.tz_convert(NY) < pd.Timedelta(minutes=20):
                return float(tr["p"])
    except Exception as e:
        print("price:", sym, repr(e))
    try:
        import yfinance as yf
        d = yf.download([sym], period="1d", interval="1m", prepost=True, progress=False, threads=False)
        return float(d["Close"].dropna().iloc[-1].squeeze())
    except Exception as e:
        print("yahoo price:", sym, repr(e))
    return None


def trading_day(now):
    from scanner import session_close_time
    return now.weekday() <= 4 and session_close_time(now.date()) is not None


def open_trades(trades):
    return [t for t in trades if t["status"] in ("pending", "open")]


def _state(**new):
    st = json.loads(BOT_STATE.read_text()) if BOT_STATE.exists() else {}
    if new:
        st.update(new)
        BOT_STATE.write_text(json.dumps(st))
    return st


def set_crowd(n, session, now):
    """The scanner reports how many stocks are jumping. A morning that was crowded once stays crowded until the open."""
    if session == "pre" and n < CROWDED and crowd(now):
        return
    _state(crowd=dict(at=now.isoformat(timespec="minutes"), session=session, n=n))


def crowd(now):
    """How many stocks are jumping, if that is too many for new shorts, else 0."""
    c = _state().get("crowd") or {}
    if not c or c["n"] < CROWDED or not (now.hour >= 20 or now.hour * 60 + now.minute < 570):
        return 0
    at = pd.Timestamp(c["at"])
    # premarket: valid for that morning. Overnight: only as fresh as the last scan.
    return c["n"] if (c["session"] == "pre" and at.date() == now.date()) or now - at < pd.Timedelta(minutes=20) else 0


def stopped(at):
    return bool(STOPPED) and pd.Timestamp(at) >= pd.Timestamp(STOPPED)


def on_alerts(new, session, now):
    """Called by the scanner with the alerts it just sent."""
    if not ENABLED or stopped(now):
        return
    m = now.hour * 60 + now.minute
    trades = load()
    live = open_trades(trades)
    exposure = sum(t["qty"] * t["entry_limit"] for t in live)
    held = {t["ticker"] for t in live}
    equity = float((api("GET", "/v2/account") or {}).get("equity") or 0)
    msgs = []
    many = crowd(now) if session != "post" else 0
    passed = []

    def skip(h, why, quiet=False):
        if not quiet:
            msgs.append(f"⏸ {h['ticker']} skipped: {why}")
        trades.append(dict(ticker=h["ticker"], alert_time=h["alert_time"], gap_pct=h["gap_pct"],
                           session=session, news_grade=h.get("news_grade"), status="skipped", reason=why))

    for h in new:
        sym = h["ticker"]
        if h.get("followup") or sym in held:
            continue                     # never add to a short
        if many:
            skip(h, f"crowded morning, {many} stocks jumping", quiet=True)
            passed.append(sym)
            continue
        if session == "pre" and m >= LAST_ENTRY:
            skip(h, "alert after 15:20 Rome, too close to the open")
            continue
        if pd.Timestamp(NO_NEW[0]) <= now < pd.Timestamp(NO_NEW[1]):
            skip(h, "no new shorts before the long weekend")
            continue
        if session == "post" and "results" in (h.get("official") or {}).get("filed", []):
            skip(h, "results are out tonight, these shorts lose on average")
            continue
        if sym in BITCOIN and held & BITCOIN:
            skip(h, f"already short {', '.join(sorted(held & BITCOIN))}, one bitcoin stock at a time")
            continue
        size = SIZE
        if exposure + size > equity:
            skip(h, f"capital fully used (${exposure:,.0f} short)")
            continue
        asset = api("GET", f"/v2/assets/{sym}") or {}
        if not (asset.get("shortable") and asset.get("easy_to_borrow")):
            skip(h, "not shortable on Alpaca")
            continue
        if session == "night" and asset.get("overnight_tradable") is False:
            skip(h, "no overnight trading on Alpaca")
            continue
        # price check: Alfredo's price (Yahoo/Alpaca bars) vs Alpaca's latest trade. The sell limit
        # already protects us (it only fills at or above the limit), so a gap is logged and flagged.
        try:
            ap = alpaca_trade_price(sym, now)
        except Exception:
            ap = None
        if ap and abs(ap / h["price"] - 1) > 0.03:
            msgs.append(f"⚠️ {sym} price check: Alfredo ${h['price']:.2f} vs Alpaca ${ap:.2f}")
        limit = round(h["price"] * (1 - LIMIT_UNDER), 2)
        qty = math.floor(size / limit)
        if qty < 1:
            continue
        o = api("POST", "/v2/orders", json=dict(symbol=sym, qty=str(qty), side="sell", type="limit",
                                                 time_in_force="day", limit_price=str(limit),
                                                 extended_hours=True))
        if not o:
            skip(h, "short order rejected")
            continue
        t = dict(ticker=sym, qty=qty, entry_limit=limit, alert_price=h["price"],
                 base_close=h["base_close"], gap_pct=h["gap_pct"], session=session,
                 weekend=h.get("weekend", False), news_grade=h.get("news_grade"),
                 stop_pct=SL, tp_pct=TP, alert_time=h["alert_time"],
                 alpaca_price_at_alert=ap, entry_order=o["id"], placed=now.isoformat(timespec="minutes"), status="pending")
        trades.append(t)
        live.append(t)
        held.add(sym)
        exposure += qty * limit
    save(trades)
    try:
        write_xlsx()
    except Exception as e:
        print("xlsx:", repr(e))
    if passed:
        msgs.append(f"⏸ Crowded morning, {many} stocks jumping: no new shorts ({', '.join(passed)})")
    if msgs:
        _notify("🤖 Gianno\n" + "\n".join(msgs))


def _order(oid):
    return api("GET", f"/v2/orders/{oid}") or {}


def cancel_wait(oid, secs=20):
    """Cancel an order and wait until Alpaca confirms, so its shares are free for the next order."""
    import time
    api("DELETE", f"/v2/orders/{oid}")
    for _ in range(secs):
        o = _order(oid)
        if o.get("status") in ("canceled", "filled", "expired", "rejected"):
            return o
        time.sleep(1)
    return _order(oid)


def _set_cover(t, o, reason):
    t.update(cover_order=o["id"], cover_reason=reason)
    t.setdefault("cover_orders", []).append(o["id"])


def fills_avg(order_ids, after):
    """Volume-weighted price, shares and time of the last of Alpaca's real fills of these orders."""
    r = requests.get(f"{TRADING}/v2/account/activities/FILL", headers=_hdr(), timeout=20,
                     params=dict(after=pd.Timestamp(after).tz_convert("UTC").isoformat()))
    if not r.ok:
        return None, 0, None
    f = [x for x in r.json() if x.get("order_id") in order_ids]
    q = sum(float(x["qty"]) for x in f)
    return (sum(float(x["qty"]) * float(x["price"]) for x in f) / q if q else None), q, max((x["transaction_time"] for x in f), default=None)


def _close(t, price, why, now):
    try:
        real, q, at = fills_avg(set(t.get("cover_orders") or [t.get("cover_order")]), t["placed"])
    except Exception as e:
        print("fills:", repr(e))
        real = None
    if real:
        price = real          # Alpaca's actual fills (several orders or partial fills included)
        now = pd.Timestamp(at).tz_convert(NY)   # when it was really bought, not when this check noticed
    t.update(status="closed", exit_price=round(price, 2), exit_reason=why,
             closed=now.isoformat(timespec="minutes"))
    if why in ("open", "after open") and now.hour * 60 + now.minute >= LATE:
        _flag_once(t["ticker"] + "late", f"{t['ticker']} was bought back late, at {now.tz_convert('Europe/Rome'):%H:%M} Rome time.", now)
    t["pnl"] = round((t["entry_price"] - price) * t["qty"], 2)
    t["pnl_pct"] = round((1 - price / t["entry_price"]) * 100, 2)


def _found_cover(t):
    """Buy orders for this stock that Alpaca filled since the short was placed, but that this log does not know."""
    o = api("GET", "/v2/orders", params=dict(status="closed", symbols=t["ticker"], side="buy", limit=50,
                                             after=pd.Timestamp(t["placed"]).tz_convert("UTC").isoformat())) or []
    return [x for x in o if x.get("side") == "buy" and float(x.get("filled_qty") or 0) > 0]


def bell(now):
    """Around the opening bell: buy everything back, follow the orders until they fill, and speak up if one does not."""
    import time
    before = lambda t: pd.Timestamp(t["placed"]) < now.normalize() + pd.Timedelta(hours=9, minutes=30)
    while True:
        now = pd.Timestamp.now(tz=NY)
        m = now.hour * 60 + now.minute
        try:
            manage(now)
        except Exception as e:       # one bad answer must not cost the buy-back: try again in a few seconds
            print("bell:", repr(e))
        left = [t["ticker"] for t in load() if t["status"] == "open" and before(t)] if m >= 570 and trading_day(now) else []
        if not left:
            return
        if m >= LATE:
            _flag_once("bell" + ",".join(sorted(left)), f"Not bought back yet, {m - 570} minutes after the bell: {', '.join(left)}. "
                       "I keep trying. Don't buy it yourself while my order is waiting at Alpaca.", now)
            return
        time.sleep(10)


def bellwatch():
    """Runs as its own job (bell.yml), so it works even when the loop is down: at 9:31:30 New York time any short still
    open without a buy order is bought back here, and at 9:33 whatever is left is reported."""
    import time
    now = lambda: pd.Timestamp.now(tz=NY)
    day = now().normalize()
    if not day + pd.Timedelta(hours=8) <= now() <= day + pd.Timedelta(hours=9, minutes=50):
        print("bell watch: not near the bell")
        return
    wait = lambda h, m, s: time.sleep(max(0, (day + pd.Timedelta(hours=h, minutes=m, seconds=s) - now()).total_seconds()))

    def shorts():
        r = api("GET", "/v2/positions")
        if r is None:
            raise RuntimeError("positions not readable")
        r = [p for p in r if p["side"] == "short"]
        other = (day_shorts(now()) | longer(r, now())) - {t["ticker"] for t in open_trades(load())} if r else set()
        return {p["symbol"]: abs(int(float(p["qty"]))) for p in r if p["side"] == "short" and p["symbol"] not in other}

    def tried(fn):
        for k in range(4):
            try:
                return fn()
            except Exception as e:
                print("bell watch:", repr(e))
                time.sleep(5)
        return None
    wait(9, 31, 30)
    if not (tried(lambda: api("GET", "/v2/clock")) or {}).get("is_open"):
        print("bell watch: market closed")
        return
    left = tried(shorts)
    if left:
        buying = {o["symbol"] for o in tried(lambda: api("GET", "/v2/orders", params=dict(status="open", limit=500))) or [] if o["side"] == "buy"}
        rescued = [s for s, q in left.items() if s not in buying
                   and api("POST", "/v2/orders", json=dict(symbol=s, qty=str(q), side="buy", type="market", time_in_force="day"))]
        if rescued:
            _notify("⚠️ Gianno check\nThe buy-back order was missing at the bell, so the backup sent it: " + ", ".join(rescued))
    wait(9, 33, 5)
    left = tried(shorts)
    if left is None:
        _notify("⚠️ Gianno check\nAlpaca did not answer after the bell, so I can't confirm the buy-backs. Please look at Alpaca.")
    elif left:
        # a second buy by hand on top of a waiting order would leave us holding the stock, so say which is which
        buying = {o["symbol"] for o in tried(lambda: api("GET", "/v2/orders", params=dict(status="open", limit=500))) or [] if o["side"] == "buy"}
        wait_for, none = [x for x in left if x in buying], [x for x in left if x not in buying]
        _notify("⚠️ Gianno check\nStill short 3 minutes after the bell."
                + (f"\n{', '.join(wait_for)}: the buy-back is at Alpaca and waits to be filled. Don't buy it a second time." if wait_for else "")
                + (f"\n{', '.join(none)}: no buy-back order found. You can close it in Alpaca." if none else ""))
    print("bell watch:", "all bought back" if left == {} else left)


def manage(now):
    """Every 5 minutes: record fills, cancel stale entries, run stops, cover at the open."""
    if not ENABLED:
        return
    trades = load()
    try:
        reconcile(trades, now)
    except Exception as e:
        print("reconcile:", repr(e))
    if not open_trades(trades):
        return
    m, wd = now.hour * 60 + now.minute, now.weekday()
    open_day = trading_day(now)      # on a holiday a buy order would sit until the next opening
    msgs, changed = [], False
    for t in open_trades(trades):          # current rules apply to shorts already open
        if t.get("cover_order") and t["cover_order"] not in t.setdefault("cover_orders", []):
            t["cover_orders"].append(t["cover_order"])
            changed = True
        if (t.get("stop_pct"), t.get("tp_pct")) != (SL, TP):
            t.update(stop_pct=SL, tp_pct=TP)
            changed = True
        if t.get("cover_reason") == "tp" and not TP and t.get("cover_order"):
            cancel_wait(t["cover_order"])   # old take-profit order: back to cover-at-open
            t.pop("cover_order"); t.pop("cover_reason")
            changed = True
    for t in open_trades(trades):
        sym = t["ticker"]
        if t["status"] == "pending":
            o = _order(t["entry_order"])
            filled = float(o.get("filled_qty") or 0)
            if o.get("status") == "filled" or (filled and o.get("status") in ("canceled", "expired")):
                t.update(status="open", qty=int(filled), entry_price=float(o["filled_avg_price"]))
                stop = t["entry_price"] * (1 + t["stop_pct"])
                tp = f" · TP ${t['entry_price'] * (1 - t['tp_pct']):.2f}" if t.get("tp_pct") else ""
                msgs.append(f"🔻 SHORT {sym} {t['qty']} @ ${t['entry_price']:.2f}{tp} · stop ${stop:.2f} · cover at the open")
                changed = True
            elif o.get("status") in ("canceled", "expired", "rejected"):
                t["status"] = "unfilled"
                t.setdefault("unfilled_reason", "order " + o.get("status", "ended"))
                msgs.append(f"⚪ {sym} NOT shorted: {t['unfilled_reason']}")
                changed = True
                continue
            elif stopped(now):               # an order nobody took yet is a new short too
                t["unfilled_reason"] = "these shorts are stopped"
                cancel_wait(t["entry_order"])
                changed = True
                continue
            elif t["session"] != "post" and (many := crowd(now)):
                t["unfilled_reason"] = f"crowded morning, {many} stocks jumping"
                cancel_wait(t["entry_order"])
                changed = True
                continue
            elif (now - pd.Timestamp(t["placed"]) > pd.Timedelta(minutes=ENTRY_TTL_MIN)
                  or (wd <= 4 and LAST_ENTRY <= m < 16 * 60)):   # never open a short into the open
                t.setdefault("unfilled_reason", f"no buyer at ${t['entry_limit']:.2f} or better within "
                             f"{ENTRY_TTL_MIN} min (last price ${t.get('last_seen') or 0:.2f})")
                cancel_wait(t["entry_order"])
                changed = True
                continue   # next pass records it as unfilled (or a partial fill)
            else:
                # chase the price: Alfredo's alert price can be a single thin print (APAM Dec 21:
                # one 100-share trade) or already stale (GTES). Re-price to the live price while
                # the gap is still there; give up if the stock has fallen back toward its close.
                px = last_price(sym, now)
                if px:
                    t["last_seen"] = px
                    changed = True
                    if px < t["base_close"] * (1 + GAP_ALIVE):
                        t["unfilled_reason"] = (f"gap faded before a fill (now ${px:.2f}, "
                                                f"prior close ${t['base_close']:.2f})")
                        cancel_wait(t["entry_order"])
                        continue
                    lim = round(px * (1 - CHASE_UNDER), 2)
                    if lim < t["entry_limit"] - 0.01:
                        r = api("PATCH", f"/v2/orders/{t['entry_order']}", json=dict(limit_price=str(lim)))
                        if r and r.get("id"):
                            print(f"bot: {sym} entry re-priced {t['entry_limit']} -> {lim}")
                            t.update(entry_order=r["id"], entry_limit=lim)
                continue
        # --- open short ---
        if t.get("cover_order"):
            o = _order(t["cover_order"])
            if o.get("status") == "filled":
                _close(t, float(o["filled_avg_price"]), t.get("cover_reason", "open"), now)
                msgs.append(_closed_line(t))
                changed = True
                continue
            if o.get("status") in ("canceled", "expired", "rejected"):
                t.pop("cover_order")
                changed = True
            elif (o.get("type") == "market" and o.get("submitted_at")
                  and now - pd.Timestamp(o["submitted_at"]).tz_convert(NY) > pd.Timedelta(minutes=3)):
                cancel_wait(t["cover_order"])   # stuck/partial market buy: resend for what is left
                t.pop("cover_order")
                changed = True
            elif o.get("time_in_force") != "opg":
                continue   # buy-back already working (an auction order still lets the stop act)
        rth = open_day and 9 * 60 + 30 <= m < 16 * 60
        # safety: only ever buy what Alpaca shows as short, so a cover can never open a long
        try:
            pos = short_position(sym)
        except Exception as e:
            print("position:", sym, repr(e))
            continue
        if pos is None:
            if not t.get("cover_order"):     # closed outside the bot (e.g. by hand in Alpaca)
                found = _found_cover(t)
                if found:                    # the bell watch or yann bought it back
                    t["cover_orders"] = [o["id"] for o in found]
                    _close(t, float(found[0]["filled_avg_price"]), "open" if 570 <= m < OPEN_EXIT_UNTIL else "closed in Alpaca", now)
                    msgs.append(_closed_line(t))
                else:
                    t.update(status="gone", closed=now.isoformat(timespec="minutes"))
                    msgs.append(f"ℹ️ {sym}: no short at Alpaca any more, stopped tracking it")
                changed = True
            continue
        left = pos[0]          # shares still short at Alpaca (t["qty"] stays the shares shorted)
        # stop: bot-managed, because Alpaca has no stop orders outside regular hours
        at_bell = rth and m < 9 * 60 + 32 and not t.get("cover_order")   # everything is bought now anyway: no time for price checks
        px = None if at_bell else last_price(sym, now)
        hit = None
        if px and px >= t["entry_price"] * (1 + t["stop_pct"]):
            hit = "stop"
        elif px and t.get("tp_pct") and px <= t["entry_price"] * (1 - t["tp_pct"]):
            hit = "tp"
        if hit:
            if t.get("cover_order"):
                cancel_wait(t["cover_order"])
                pos = short_position(sym)      # some shares may have been bought in the meantime
                if pos is None:
                    t.pop("cover_order")
                    continue
                left = pos[0]
            body = dict(symbol=sym, qty=str(left), side="buy")
            body.update(dict(type="market", time_in_force="day") if rth else
                        dict(type="limit", time_in_force="day", extended_hours=True,
                             limit_price=str(round(px * 1.01, 2))))
            o = api("POST", "/v2/orders", json=body)
            if o:
                _set_cover(t, o, hit)
                msgs.append(f"🛑 {sym} at ${px:.2f}: stop reached, buy-back order sent" if hit == "stop"
                            else f"🎯 {sym} at ${px:.2f}: take-profit level, buy-back order sent")
                changed = True
            continue
        # exit at the open: opening-auction order (live) or a market order at 9:30 (paper)
        if USE_OPG and wd <= 4 and MOO_FROM <= m <= MOO_CUTOFF and not t.get("cover_order"):
            o = api("POST", "/v2/orders", json=dict(symbol=sym, qty=str(left), side="buy",
                                                     type="market", time_in_force="opg"))
            if o:
                _set_cover(t, o, "open")
                changed = True
        # paper: market buy at the bell; live: only if the auction order failed
        elif rth and not t.get("cover_order") and (not USE_OPG or m >= 9 * 60 + 35):
            o = api("POST", "/v2/orders", json=dict(symbol=sym, qty=str(left), side="buy",
                                                     type="market", time_in_force="day"))
            if o:
                _set_cover(t, o, "open" if m < OPEN_EXIT_UNTIL else "after open")
                changed = True
    if changed:
        save(trades)
        try:
            write_xlsx()
        except Exception as e:
            print("xlsx:", repr(e))
    if msgs:
        _notify("🤖 Gianno\n" + "\n".join(msgs))


def _closed_line(t):
    icon = "✅" if t["pnl"] > 0 else "❌"
    why = {"open": "at the open", "stop": "stop", "tp": "take profit", "after open": "after the open"}.get(t["exit_reason"], t["exit_reason"])
    return (f"{icon} COVER {t['ticker']} ${t['entry_price']:.2f} → ${t['exit_price']:.2f} ({why}) "
            f"{'+' if t['pnl'] >= 0 else '-'}${abs(t['pnl']):,.0f} ({t['pnl_pct']:+.1f}%)")


def review_md():
    """P&L table for reviews/bot.md, with Alfredo's recap result beside each bot trade."""
    from scanner import load_log
    trades = [t for t in load() if t["status"] in ("closed", "unfilled", "skipped")]
    if not trades:
        return None
    recap = {(a["ticker"], a["alert_time"]): a.get("result", {}).get("short_open_pct")
             for a in load_log() if not a.get("invalid")}
    done = [t for t in trades if t["status"] == "closed"]
    win = sum(t["pnl"] > 0 for t in done)
    both = [(t, recap.get((t["ticker"], t["alert_time"]))) for t in done]
    both = [(t, r) for t, r in both if r is not None]
    agree = sum((t["pnl"] > 0) == (r > 0) for t, r in both)
    why = {"open": "at the open", "stop": "stop", "tp": "take profit", "after open": "after the open"}

    def row(t):
        r = recap.get((t["ticker"], t["alert_time"]))
        rs = f"{r:+.1f}%" if r is not None else "?"
        day = (t.get("closed") or t["alert_time"])[:10]
        head = f"| {day} | {t['ticker']} | {t['gap_pct']:.1f}% | {t.get('news_grade') or '?'} | {rs} | "
        if t["status"] != "closed":
            return head + f"– | {('no fill: ' + t.get('unfilled_reason', '?')) if t['status'] == 'unfilled' else 'skipped: ' + t['reason']} | – | – |"
        diff = "" if r is None or (t["pnl"] > 0) == (r > 0) else " ⚠️"
        return head + (f"{t['pnl_pct']:+.1f}% | {why.get(t['exit_reason'], t['exit_reason'])} | "
                       f"{t['entry_price']:.2f} → {t['exit_price']:.2f} | {t['pnl']:+.0f}{diff} |")

    head = (f"# Gianno (paper bot)\n\n{len(done)} trades, {win} won ({win / max(len(done), 1):.0%}), "
            f"total ${sum(t['pnl'] for t in done):+,.0f} before costs. "
            f"{len(trades) - len(done)} alerts not traded (no fill or skipped).\n\n"
            f"Bot vs Alfredo's recap: same outcome on {agree} of {len(both)} trades. "
            "⚠️ marks a trade where they disagree (usually the safety stop, a missed fill, "
            "or the entry 0.5% under the alert price).\n\n"
            "| Day | Stock | Gap | News | Recap short to open | Bot result | Bot exit | Short → cover | P&L $ |\n"
            "|---|---|---|---|---|---|---|---|---|\n")
    return head + "\n".join(row(t) for t in trades) + "\n"


BOT_STATE = HERE / "data" / "bot_state.json"


def _flag_once(key, text, now):
    """Telegram a warning at most once a day per issue."""
    st = json.loads(BOT_STATE.read_text()) if BOT_STATE.exists() else {}
    k = f"{now.date()}|{key}"
    if k in st.get("flags", []):
        return
    st["flags"] = [f for f in st.get("flags", []) if f.startswith(str(now.date()))] + [k]
    BOT_STATE.write_text(json.dumps(st))
    _notify("⚠️ Gianno check\n" + text)


def day_shorts(now):
    """Stocks shorted at today's open by the day trades (desk/play.py). They are bought back at the close, not at the bell."""
    o = api("GET", "/v2/orders", params=dict(status="all", side="sell", limit=500, after=now.normalize().tz_convert("UTC").isoformat())) or []
    return {x["symbol"] for x in o if (x.get("client_order_id") or "").startswith("play-in-")}


def longer(positions, now):
    """Positions of the trades held for days (desk/hold.py). They have their own exit and are never touched at the bell."""
    mine = {p["symbol"] for p in positions if p.get("asset_class") == "crypto"}       # nothing else here buys coins
    for s in {p["symbol"] for p in positions} - mine:
        o = api("GET", "/v2/orders", params=dict(status="all", symbols=s, limit=500, after=(now - pd.Timedelta(days=60)).tz_convert("UTC").isoformat()))
        if o is None:
            raise RuntimeError("orders not readable")          # better no answer than buying back the wrong position
        if any((x.get("client_order_id") or "").startswith("hold-in-") for x in o):
            mine.add(s)
    return mine


def reconcile(trades, now):
    """Make Gianno's log agree with Alpaca's real positions; warn about anything that doesn't."""
    r = requests.get(f"{TRADING}/v2/positions", headers=_hdr(), timeout=20)
    r.raise_for_status()
    pos = {p["symbol"]: p for p in r.json()}
    changed = False
    tracked = {t["ticker"] for t in trades if t["status"] in ("pending", "open")}
    for t in trades:
        if t["status"] != "open":
            continue
        p = pos.get(t["ticker"])
        if not p:
            continue          # covered: the cover order's fill closes it in manage()
        qty, avg = abs(int(float(p["qty"]))), float(p["avg_entry_price"])
        if p["side"] != "short":
            _flag_once(t["ticker"] + "long", f"{t['ticker']} is LONG {qty} at Alpaca, expected a short. Check it.", now)
            continue
        if t.get("cover_order"):
            qty = t["qty"]    # a buy-back is under way: keep the shares originally shorted
        if qty != t["qty"] or abs(avg - t["entry_price"]) > 0.005:
            print(f"reconcile {t['ticker']}: log {t['qty']} @ {t['entry_price']} -> Alpaca {qty} @ {avg}")
            t.update(qty=qty, entry_price=avg)
            changed = True
    rest = [p for s, p in pos.items() if s not in tracked]
    held = longer(rest, now) if rest else set()
    other = day_shorts(now) if any(p["symbol"] not in held for p in rest) else set()
    for sym, p in pos.items():
        if sym not in tracked and (sym in held or sym in other and p["side"] == "short"):
            continue
        if sym not in tracked:
            _flag_once(sym + "untracked", f"Alpaca holds {p['side']} {abs(float(p['qty'])):g} {sym}, "
                       "which Gianno did not open. Close it in Alpaca if it is not yours.", now)
        elif p["side"] == "long":
            _flag_once(sym + "long", f"{sym} is LONG at Alpaca, expected a short. Check it.", now)
    if changed:
        save(trades)


def alpaca_trade_price(sym, now, max_age_min=15):
    """Alpaca's latest trade (IEX feed, or overnight feed at night), if recent."""
    m = now.hour * 60 + now.minute
    feed = "overnight" if (m >= 20 * 60 or m < 4 * 60) else "iex"
    r = requests.get(f"{DATA}/v2/stocks/{sym}/trades/latest", params={"feed": feed}, headers=_hdr(), timeout=20)
    if not r.ok:
        return None
    tr = r.json().get("trade") or {}
    if not tr.get("p") or not tr.get("t"):
        return None
    if now - pd.Timestamp(tr["t"]).tz_convert(NY) > pd.Timedelta(minutes=max_age_min):
        return None
    return float(tr["p"])


XLSX = HERE / "reviews" / "gianno_trades.xlsx"
EXIT_NAMES = {"open": "Buy to cover · market at the open", "after open": "Buy to cover · market after the open",
              "stop": "Buy to cover · stop", "tp": "Buy to cover · take profit"}


def write_xlsx():
    """reviews/gianno_trades.xlsx: one row per short with Alpaca's real fill prices, plus totals."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    trades = [t for t in load() if t["status"] in ("closed", "open", "pending")]
    wb = Workbook()
    ws = wb.active
    ws.title = "Gianno trades"
    head = ["Date", "Ticker", "Alfredo alert price", "Entry order", "Short price (fill)", "Fill vs alert", "Shares",
            "Exit order", "Cover price (fill)", "Outcome", "Won / lost $", "Won / lost %"]
    ws.append(head)
    for c in ws[1]:
        c.font = Font(bold=True)
    green, red = PatternFill("solid", fgColor="C6EFCE"), PatternFill("solid", fgColor="FFC7CE")
    for t in trades:
        closed = t["status"] == "closed"
        out = ("Won" if t["pnl"] > 0 else "Lost") if closed else ("Open" if t["status"] == "open" else "Waiting for fill")
        ws.append([t["alert_time"][:10], t["ticker"], t.get("alert_price"),
                   f"Short sell · limit ${t['entry_limit']:.2f}", t.get("entry_price"),
                   (t["entry_price"] / t["alert_price"] - 1) if t.get("entry_price") and t.get("alert_price") else None,
                   t.get("qty"),
                   EXIT_NAMES.get(t.get("exit_reason") or t.get("cover_reason"), "Buy to cover · at the open"),
                   t.get("exit_price") if closed else None, out,
                   t.get("pnl") if closed else None, (t.get("pnl_pct") or 0) / 100 if closed else None])
        r = ws.max_row
        if closed:
            for c in ws[r]:
                c.fill = green if t["pnl"] > 0 else red
        for col in "CEI":
            ws[f"{col}{r}"].number_format = '"$"#,##0.00'
        ws[f"F{r}"].number_format = "0.00%"
        ws[f"K{r}"].number_format = '"$"#,##0.00;[Red]-"$"#,##0.00'
        ws[f"L{r}"].number_format = "0.00%"
    n = max(ws.max_row, 2)
    ws["N1"], ws["O1"] = "Totals", ""
    ws["N1"].font = Font(bold=True)
    rows = [("Closed trades", f'=COUNTIF(J2:J{n},"Won")+COUNTIF(J2:J{n},"Lost")', "0"),
            ("Won", f'=COUNTIF(J2:J{n},"Won")', "0"),
            ("Lost", f'=COUNTIF(J2:J{n},"Lost")', "0"),
            ("Win rate", "=IF(O2=0,0,O3/O2)", "0.0%"),
            ("Total won / lost $", f"=SUM(K2:K{n})", '"$"#,##0.00;[Red]-"$"#,##0.00'),
            ("Avg fill vs alert", f"=IFERROR(AVERAGE(F2:F{n}),0)", "0.00%")]
    for i, (k, f, fmt) in enumerate(rows, start=2):
        ws[f"N{i}"], ws[f"O{i}"] = k, f
        ws[f"O{i}"].number_format = fmt
    for col, w in zip("ABCDEFGHIJKLNO", (11, 8, 12, 22, 12, 10, 8, 34, 12, 16, 13, 12, 20, 14)):
        ws.column_dimensions[col].width = w
    XLSX.parent.mkdir(exist_ok=True)
    wb.save(XLSX)


def retro():
    """Re-check Alfredo's past alerts against real all-exchange trades (Alpaca SIP, overnight
    feed at night): could a short really have been placed near the alert price, and what would
    a Gianno-style short (fill at the live price within 30 min while the gap is still 2%+) have
    made to the open? Writes reviews/tradable.md."""
    from scanner import load_log
    rows = []
    for a in load_log():
        res = a.get("result") or {}
        if a.get("invalid") or res.get("short_open_pct") is None or not res.get("open"):
            continue
        st = pd.Timestamp(a["alert_time"])
        feed = "overnight" if a["session"] == "night" else "sip"
        r = requests.get(f"{DATA}/v2/stocks/bars", headers=_hdr(), timeout=30,
                         params=dict(symbols=a["ticker"], timeframe="1Min", feed=feed, limit=1000,
                                     start=st.tz_convert("UTC").isoformat(),
                                     end=(st + pd.Timedelta(minutes=30)).tz_convert("UTC").isoformat()))
        bars = (r.json().get("bars") or {}).get(a["ticker"], []) if r.ok else []
        if feed == "overnight" and not bars:
            continue   # no overnight-session history on the free data plan: unknown, not "no trades"
        near = any(b["h"] >= a["price"] * (1 - LIMIT_UNDER) for b in bars)
        fill = None
        for b in bars:
            if b["c"] >= a["base_close"] * (1 + GAP_ALIVE):
                fill = b["c"] * (1 - CHASE_UNDER)
                break
            if b["c"] < a["base_close"] * (1 + GAP_ALIVE):
                break
        rows.append(dict(a=a, near=near, fill=fill, trades=sum(b.get("n", 0) for b in bars),
                         ret=(fill / res["open"] - 1) * 100 if fill else None))
    def stats(name, xs, key):
        v = [key(x) for x in xs if key(x) is not None]
        if not v:
            return f"| {name} | 0 | | | |"
        by, cap = {}, []
        for x in sorted(xs, key=lambda x: x["a"]["alert_time"]):
            if key(x) is None:
                continue
            d = x["a"]["result"]["trade_day"]
            by[d] = by.get(d, 0) + 1
            if by[d] <= 20:
                cap.append(key(x))
        return (f"| {name} | {len(v)} | {sum(y > 0 for y in v) / len(v):.0%} | {sum(v) / len(v):+.2f}% | "
                f"${sum(cap) * SIZE / 100:+,.0f} |")
    alf = lambda x: x["a"]["result"]["short_open_pct"]
    out = ["# Alfredo vs what was really tradable", "",
           f"{len(rows)} recapped alerts with data, Dec 8 onward (overnight-session alerts left out: "
           "Alpaca's free plan has no overnight trade history). Tradable = Alpaca's all-exchange trades in the 30 min "
           "after the alert. $100k column: $5k per short, first 20 a day, before costs.", "",
           "| Group | Trades | Won | Avg to open | $100k result |", "|---|---|---|---|---|",
           stats("Alfredo's recap, all alerts", rows, alf),
           stats("Alfredo's recap, only alerts that traded near the alert price", [x for x in rows if x["near"]], alf),
           stats("Gianno-style short at the real live price", rows, lambda x: x["ret"]),
           "", f"Never traded within 2% gap in 30 min (no real short possible): "
           f"{sum(x['fill'] is None for x in rows)} of {len(rows)}.",
           f"Never traded near the alert price: {sum(not x['near'] for x in rows)} of {len(rows)}.", "",
           "| Alert | Stock | Session | Alert price | Trades 30 min | Real fill | Open | Recap | Real |",
           "|---|---|---|---|---|---|---|---|---|"]
    for x in rows:
        a = x["a"]
        out.append(f"| {a['alert_time'][:16]} | {a['ticker']} | {a['session']} | {a['price']:.2f} | {x['trades']} | "
                   + (f"{x['fill']:.2f}" if x["fill"] else "none") + f" | {a['result']['open']:.2f} | "
                   f"{alf(x):+.1f}% | " + (f"{x['ret']:+.1f}%" if x["ret"] is not None else "–") + " |")
    (HERE / "reviews").mkdir(exist_ok=True)
    (HERE / "reviews" / "tradable.md").write_text("\n".join(out) + "\n")
    print("\n".join(out[:14]))


def diag(spec):
    """Read-only: 1-min all-exchange bars for SYM:START:END (NY times, e.g.
    GILD:2026-12-22T09:29:2026-12-22T09:33) plus Alpaca's shortable flags."""
    for item in spec.split(","):
        sym, rest = item.split(":", 1)
        a, b = rest[:16], rest[17:]
        st, en = pd.Timestamp(a).tz_localize(NY), pd.Timestamp(b).tz_localize(NY)
        asset = api("GET", f"/v2/assets/{sym}") or {}
        print("DIAG", sym, {k: asset.get(k) for k in ("shortable", "easy_to_borrow", "overnight_tradable", "tradable")})
        r = requests.get(f"{DATA}/v2/stocks/bars", headers=_hdr(), timeout=30,
                         params=dict(symbols=sym, timeframe="1Min", feed="sip", limit=10000,
                                     start=st.tz_convert("UTC").isoformat(), end=en.tz_convert("UTC").isoformat()))
        for x in ((r.json().get("bars") or {}).get(sym, []) if r.ok else []):
            print("  B", sym, pd.Timestamp(x["t"]).tz_convert(NY).strftime("%m-%d %H:%M"),
                  "o", x["o"], "h", x["h"], "l", x["l"], "c", x["c"], "v", x["v"], "n", x.get("n"))
        if not r.ok:
            print("  ERR", r.text[:200])
        if (en - st) <= pd.Timedelta(minutes=5):
            t = requests.get(f"{DATA}/v2/stocks/trades", headers=_hdr(), timeout=30,
                             params=dict(symbols=sym, feed="sip", limit=10000,
                                         start=st.tz_convert("UTC").isoformat(), end=en.tz_convert("UTC").isoformat()))
            for x in ((t.json().get("trades") or {}).get(sym, []) if t.ok else []):
                c = x.get("c") or []
                if "Q" in c or "O" in c or x["s"] >= 1000:
                    print("  T", sym, pd.Timestamp(x["t"]).tz_convert(NY).strftime("%H:%M:%S.%f")[:12], x["p"], x["s"], c)
            for f in api("GET", "/v2/account/activities/FILL", params={"date": st.strftime("%Y-%m-%d")}) or []:
                if f.get("symbol") == sym:
                    print("  FILL", sym, f["side"], f["qty"], f["price"], pd.Timestamp(f["transaction_time"]).tz_convert(NY).strftime("%H:%M:%S"))
        d = requests.get(f"{DATA}/v2/stocks/bars", headers=_hdr(), timeout=30,
                         params=dict(symbols=sym, timeframe="1Day", feed="sip",
                                     start=st.normalize().tz_convert("UTC").isoformat(),
                                     end=(en.normalize() + pd.Timedelta(days=1)).tz_convert("UTC").isoformat()))
        for x in ((d.json().get("bars") or {}).get(sym, []) if d.ok else []):
            print("  DAY", sym, x["t"][:10], "official open", x["o"], "close", x["c"])


def check():
    """Read-only: is the paper account reachable and allowed to short?"""
    a = api("GET", "/v2/account")
    if not a:
        print("bot check: account not reachable with these keys")
        return
    print("bot check:", {k: a.get(k) for k in ("status", "account_number", "equity", "buying_power",
                                                 "multiplier", "shorting_enabled", "trading_blocked")})
    print("calendar:", api("GET", "/v2/calendar", params=dict(start="2026-12-22", end="2026-12-29")))
    print("positions:")
    for p in api("GET", "/v2/positions") or []:
        print("  POS", p["symbol"], p["side"], p["qty"], "avg", p["avg_entry_price"], "now", p.get("current_price"),
              "unrealized", p.get("unrealized_pl"))
    print("orders since yesterday:")
    since = (pd.Timestamp.now(tz=NY) - pd.Timedelta(days=1)).isoformat()
    for o in sorted(api("GET", "/v2/orders", params=dict(status="all", after=since, limit=200)) or [],
                    key=lambda o: o["submitted_at"]):
        print("  ORD", o["submitted_at"][11:19], o["symbol"], o["side"], o["type"], o["time_in_force"],
              "qty", o["qty"], "lim", o.get("limit_price"), "->", o["status"], "filled", o.get("filled_qty"),
              "@", o.get("filled_avg_price"), o["id"][:8])
    print("fills:")
    for f in api("GET", "/v2/account/activities/FILL", params=dict(after=since)) or []:
        print("  FILL", f.get("transaction_time", "")[11:19], f["symbol"], f["side"], f["qty"], "@", f["price"])
    now = pd.Timestamp.now(tz=NY)
    for p in api("GET", "/v2/positions") or []:
        sym = p["symbol"]
        try:
            import yfinance as yf
            d = yf.download([sym], period="1d", interval="1m", prepost=True, progress=False, threads=False)
            yv = float(d["Close"].dropna().iloc[-1].squeeze())
        except Exception as e:
            yv = repr(e)
        print("  PRICE", sym, "alpaca mark", p.get("current_price"), "iex last", alpaca_trade_price(sym, now, 60),
              "yahoo 1m", yv)
    for t in load()[-6:]:
        if t["status"] not in ("unfilled", "pending"):
            continue
        st = pd.Timestamp(t["placed"])
        r = requests.get(f"{DATA}/v2/stocks/bars", headers=_hdr(), timeout=30,
                         params=dict(symbols=t["ticker"], timeframe="1Min", feed="sip",
                                     start=(st - pd.Timedelta(minutes=20)).tz_convert("UTC").isoformat(),
                                     end=min(st + pd.Timedelta(minutes=40),
                                             pd.Timestamp.now(tz=NY) - pd.Timedelta(minutes=16)).tz_convert("UTC").isoformat()))
        bars = (r.json().get("bars") or {}).get(t["ticker"], []) if r.ok else r.text[:200]
        print("  UNFILLED", t["ticker"], "limit", t["entry_limit"], "alert", t["alert_price"], "placed", t["placed"])
        for b in bars if isinstance(bars, list) else [bars]:
            print("    BAR", b if isinstance(b, str) else (pd.Timestamp(b["t"]).tz_convert(NY).strftime("%H:%M"),
                  "o", b["o"], "h", b["h"], "l", b["l"], "c", b["c"], "v", b["v"]))
    for sym in ("PANW", "MRNA", "AAPL"):
        s = api("GET", f"/v2/assets/{sym}") or {}
        print("asset", sym, {k: s.get(k) for k in ("shortable", "easy_to_borrow", "overnight_tradable")})
