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
Trades are logged in data/trades.json.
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
ENTRY_TTL_MIN = 30          # cancel an unfilled entry after 30 minutes
LAST_ENTRY = 9 * 60 + 20    # no new shorts after 9:20 NY (too late for the opening auction)
MOO_FROM, MOO_CUTOFF = 7 * 60, 9 * 60 + 27   # Alpaca rejects opening-auction orders after 9:28

TRADING = "https://paper-api.alpaca.markets"   # paper only, never the live endpoint
DATA = "https://data.alpaca.markets"
HERE = Path(__file__).parent
TRADES = HERE / "data" / "trades.json"
NY = "America/New_York"


def _hdr():
    return {"APCA-API-KEY-ID": os.getenv("ALPACA_KEY_ID", "").strip(),
            "APCA-API-SECRET-KEY": os.getenv("ALPACA_SECRET_KEY", "").strip()}


def api(method, path, **kw):
    r = requests.request(method, TRADING + path, headers=_hdr(), timeout=30, **kw)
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


def open_trades(trades):
    return [t for t in trades if t["status"] in ("pending", "open")]


def on_alerts(new, session, now):
    """Called by the scanner with the alerts it just sent."""
    if not ENABLED:
        return
    m = now.hour * 60 + now.minute
    if session == "pre" and m >= LAST_ENTRY:
        print("bot: too close to the open, no new shorts")
        return
    trades = load()
    live = open_trades(trades)
    exposure = sum(t["qty"] * t["entry_limit"] for t in live)
    held = {t["ticker"] for t in live}
    equity = float((api("GET", "/v2/account") or {}).get("equity") or 0)
    msgs = []

    def skip(h, why):
        msgs.append(f"⏸ {h['ticker']} skipped: {why}")
        trades.append(dict(ticker=h["ticker"], alert_time=h["alert_time"], gap_pct=h["gap_pct"],
                           session=session, news_grade=h.get("news_grade"), status="skipped", reason=why))

    for h in new:
        sym = h["ticker"]
        if h.get("followup") or sym in held:
            continue                     # never add to a short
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
    if msgs:
        _notify("🤖 Gianno\n" + "\n".join(msgs))


def _order(oid):
    return api("GET", f"/v2/orders/{oid}") or {}


def _close(t, price, why, now):
    t.update(status="closed", exit_price=round(price, 2), exit_reason=why,
             closed=now.isoformat(timespec="minutes"))
    t["pnl"] = round((t["entry_price"] - price) * t["qty"], 2)
    t["pnl_pct"] = round((1 - price / t["entry_price"]) * 100, 2)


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
    msgs, changed = [], False
    for t in open_trades(trades):          # current rules apply to shorts already open
        if (t.get("stop_pct"), t.get("tp_pct")) != (SL, TP):
            t.update(stop_pct=SL, tp_pct=TP)
            changed = True
        if t.get("cover_reason") == "tp" and not TP and t.get("cover_order"):
            api("DELETE", f"/v2/orders/{t['cover_order']}")   # old take-profit order: back to cover-at-open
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
                changed = True
                continue
            elif (now - pd.Timestamp(t["placed"]) > pd.Timedelta(minutes=ENTRY_TTL_MIN)
                  or (wd <= 4 and LAST_ENTRY <= m < 16 * 60)):   # never open a short into the open
                api("DELETE", f"/v2/orders/{t['entry_order']}")
                continue   # next pass records it as unfilled (or a partial fill)
            else:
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
            elif t.get("cover_reason") in ("stop", "tp"):
                continue   # buy-back already working
        rth = wd <= 4 and 9 * 60 + 30 <= m < 16 * 60
        # safety: only ever buy what Alpaca shows as short, so a cover can never open a long
        try:
            pos = short_position(sym)
        except Exception as e:
            print("position:", sym, repr(e))
            continue
        if pos is None:
            if not t.get("cover_order"):     # closed outside the bot (e.g. by hand in Alpaca)
                t.update(status="gone", closed=now.isoformat(timespec="minutes"))
                msgs.append(f"ℹ️ {sym}: no short at Alpaca any more, stopped tracking it")
                changed = True
            continue
        t["qty"] = pos[0]
        # stop: bot-managed, because Alpaca has no stop orders outside regular hours
        px = last_price(sym, now)
        hit = None
        if px and px >= t["entry_price"] * (1 + t["stop_pct"]):
            hit = "stop"
        elif px and t.get("tp_pct") and px <= t["entry_price"] * (1 - t["tp_pct"]):
            hit = "tp"
        if hit:
            if t.get("cover_order"):
                api("DELETE", f"/v2/orders/{t['cover_order']}")
            body = dict(symbol=sym, qty=str(t["qty"]), side="buy")
            body.update(dict(type="market", time_in_force="day") if rth else
                        dict(type="limit", time_in_force="day", extended_hours=True,
                             limit_price=str(round(px * 1.01, 2))))
            o = api("POST", "/v2/orders", json=body)
            if o:
                t.update(cover_order=o["id"], cover_reason=hit)
                msgs.append(f"🛑 {sym} at ${px:.2f}: stop reached, buy-back order sent" if hit == "stop"
                            else f"🎯 {sym} at ${px:.2f}: take-profit level, buy-back order sent")
                changed = True
            continue
        # exit at the open: opening-auction order between 7:00 and 9:27 NY on weekdays
        if wd <= 4 and MOO_FROM <= m <= MOO_CUTOFF and not t.get("cover_order"):
            o = api("POST", "/v2/orders", json=dict(symbol=sym, qty=str(t["qty"]), side="buy",
                                                     type="market", time_in_force="opg"))
            if o:
                t.update(cover_order=o["id"], cover_reason="open")
                changed = True
        # missed the auction (entered late or order rejected): buy back at market after 9:35
        elif rth and m >= 9 * 60 + 35 and not t.get("cover_order"):
            o = api("POST", "/v2/orders", json=dict(symbol=sym, qty=str(t["qty"]), side="buy",
                                                     type="market", time_in_force="day"))
            if o:
                t.update(cover_order=o["id"], cover_reason="after open")
                changed = True
    if changed:
        save(trades)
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
            return head + f"– | {'no fill' if t['status'] == 'unfilled' else 'skipped: ' + t['reason']} | – | – |"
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
        if qty != t["qty"] or abs(avg - t["entry_price"]) > 0.005:
            print(f"reconcile {t['ticker']}: log {t['qty']} @ {t['entry_price']} -> Alpaca {qty} @ {avg}")
            t.update(qty=qty, entry_price=avg)
            changed = True
    for sym, p in pos.items():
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


def check():
    """Read-only: is the paper account reachable and allowed to short?"""
    a = api("GET", "/v2/account")
    if not a:
        print("bot check: account not reachable with these keys")
        return
    print("bot check:", {k: a.get(k) for k in ("status", "account_number", "equity", "buying_power",
                                                 "multiplier", "shorting_enabled", "trading_blocked")})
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
    for sym in ("PANW", "MRNA", "AAPL"):
        s = api("GET", f"/v2/assets/{sym}") or {}
        print("asset", sym, {k: s.get(k) for k in ("shortable", "easy_to_borrow", "overnight_tradable")})
