"""Gianno's trades that last days, on the PAPER account: ideas that tested well (yann, Dec 29), each one counted apart.

What to trade is kept in the brain (desk_state key "hold"), because this repo and its logs are public. Never print rules, tickers or results here.
  {"on": true, "leads": [{"id", "key", "trade", "size", "from", "spec"}],                       ideas on coins and funds, rule copied and fixed
   "shorts": {"on", "id", "key", "size", "before", "min_dvol", "list": [{"ticker", "release"}]}}     shorts tied to a date that is known ahead
Trades go to desk_trades, ids "hold|idea|day|symbol". Started by Alfredo's loop, with GitHub's timer as a backup:
  coins   midnight UTC: sell what is due, then buy at the new day's first price
  funds   18:00 New York, when the futures the idea was tested on open again (4:05 after a weekend): in the evening or morning session
  close   5 minutes before the close: buy the funds whose day so far asks for it (near.py). 2 minutes before: get out of what is due,
          and enter the shorts whose day it is. After the bell: hand in the sales meant for the next open
  dips    all day and night, right after every full hour: coin ideas on hourly prices (dips.py). It runs for hours, then the next one takes over
Every order has a fixed name and Alpaca refuses a name twice, so a second run can never trade twice. What is written in the brain decides
when a trade ends, so a missed run is made up for by the next one. A start that comes too late is skipped, never chased.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import play as D            # noqa: E402  (orders with fixed names, prices, messages)
import near                 # noqa: E402
import paper                # noqa: E402
import trader as G          # noqa: E402
import world as W           # noqa: E402
from brain import Brain     # noqa: E402
from prices import FIELDS, Panel     # noqa: E402

NY, UTC = "America/New_York", "UTC"
log = D.log


def crypto_bars(pair, start, end, timeframe="1Min"):
    j = D.data("/v1beta3/crypto/us/bars", symbols=pair, timeframe=timeframe, start=start.isoformat(), end=end.isoformat(), limit=10000)
    return (j.get("bars") or {}).get(pair, [])


def measure(brain, plan):
    """Would Alpaca have paid what the test assumed? Every past trade of an idea again, at Alpaca's own prices. Seen months only."""
    out, labs = {}, {}
    for x in plan["measure"]:
        r = brain.select("desk_strategies", "id,spec", [["id", "eq", x["id"]]])[0]
        spec, sym = r["spec"], x["trade"]
        market = spec["market"]
        lab = labs[market] = labs.get(market) or (W.coins if market == "coins" else W.futures)(log)
        side, n = 1 if spec["side"] == "long" else -1, spec["exit"]["days"]
        days, rows = list(lab.p.dates), []
        for t in paper.signals(lab, spec, "2016-02-01" if market != "coins" else "2021-06-01"):
            if t["day"] >= "2026-07-01" or "out" not in t or t["out"] >= "2026-07-01":
                continue
            d = dict(day=t["day"], out=t["out"], bench=t["move"], net=t["net"])
            if market == "coins":
                a = pd.Timestamp(t["day"], tz=UTC)
                b = pd.Timestamp(t["out"], tz=UTC) + pd.Timedelta(days=1)
                i, o = (crypto_bars(sym, u + pd.Timedelta(minutes=1), u + pd.Timedelta(minutes=30)) for u in (a, b))
                if i and o:
                    d["alpaca"] = side * ((o[0]["vw"] or o[0]["c"]) / (i[0]["vw"] or i[0]["c"]) - 1) * 100
            else:
                k = days.index(pd.Timestamp(t["day"]))
                eve = pd.Timestamp(days[k - 1]).tz_localize(NY)
                on = pd.Timestamp(t["day"]).tz_localize(NY)
                get = lambda a, b, tf: D.bars([sym], tf, a, b, "all").get(sym, [])
                close = [b for b in get(pd.Timestamp(t["out"]).tz_localize(NY), pd.Timestamp(t["out"]).tz_localize(NY) + pd.Timedelta(hours=23), "1Day")]
                for name, u in (("evening", eve + pd.Timedelta(hours=18)), ("early", on + pd.Timedelta(hours=4))):
                    b = get(u, u + pd.Timedelta(hours=1), "5Min")
                    if b and close:
                        d[name] = side * (close[0]["c"] / (b[0]["vw"] or b[0]["c"]) - 1) * 100
                d["weekend"] = (on - eve).days > 1
            D.time.sleep(1.2)          # Alfredo uses the same account limit
            rows.append({k: round(v, 3) if isinstance(v, float) else v for k, v in d.items()})
        out[x["id"]] = dict(trade=sym, rows=rows)
        log("measured one idea")
        brain.state("hold_measure", out)
    acc = G.api("GET", "/v2/account") or {}
    out["account"] = {k: acc.get(k) for k in ("equity", "crypto_status", "non_marginable_buying_power", "shorting_enabled")}
    out["assets"] = {x["trade"]: {k: v for k, v in (G.api("GET", "/v2/assets/" + x["trade"].replace("/", "%2F")) or {}).items()
                                  if k in ("tradable", "shortable", "easy_to_borrow", "min_order_size", "min_trade_increment", "overnight_tradable")} for x in plan["measure"]}
    brain.state("hold_measure", out)


def due(lab, spec):
    """Do the last finished day's prices ask for a trade? Same features and signs as the test bench."""
    from lab import OPS
    assert spec["entry"] == "open" and spec["exit"]["at"] == "close" and len(spec["universe"]["symbols"]) == 1, "this rule cannot be traded yet"
    k = lab.p.ix[spec["universe"]["symbols"][0]]
    hit = np.ones(len(lab.p.dates), bool)
    for name, op, val in spec["when"]:
        assert name not in lab.cal and "gap" not in name and name != "breadth", "this rule cannot be traded yet"
        x = lab.market(name) if "." in name else lab.feat(name)[:, k]
        with np.errstate(invalid="ignore"):
            hit &= np.asarray(OPS[op](x, val), bool)
    return hit


def group(plan, which):
    """The ideas of one job: coins (days), funds (evening), near (at the close), dips (hourly)."""
    def job(x):
        e = x["spec"]["entry"]
        return "dips" if e == "chart" else "near" if e == "close" else "coins" if "/" in x["trade"] else "funds"
    return [x for x in plan.get("leads", []) if job(x) == which]


def mine(brain, **where):
    return brain.select("desk_trades", where=[["id", "like", "hold|%"], *([k, "eq", v] for k, v in where.items())])


def note(brain, t, **x):
    t.update(x, updated_at=D.iso(D.now()))
    brain.upsert("desk_trades", [t])
    return t


def name(kind, t):
    return f"hold-{kind}-{t['raw']['day']}-{t['raw']['key']}" + ("-" + t["ticker"] if t["raw"]["kind"] in ("short", "morning", "mine") else "")


def position(sym):
    """(signed quantity, price now), or None when there is none. No answer raises."""
    r = D.requests.get(f"{G.TRADING}/v2/positions/{sym.replace('/', '')}", headers=G._hdr(), timeout=20)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    p = r.json()
    q = abs(float(p.get("qty_available") or p["qty"])) * (-1 if p["side"] == "short" else 1)
    return q, float(p.get("current_price") or 0)


DONE = ("filled", "canceled", "expired", "rejected", "refused")


def put(n, sym, side, **body):
    """An order under a fixed name. If the name exists already, the first order counts."""
    return D.order(n) or G.api("POST", "/v2/orders", json=dict(symbol=sym, side=side, client_order_id=n, **body)) or D.order(n)


def settle(n, seconds):
    """The order once it is done, or as it stands when the time is up."""
    end = D.now() + pd.Timedelta(seconds=seconds)
    o = D.order(n) or dict(status="refused")
    while o["status"] not in DONE and D.now() < end:
        D.time.sleep(3)
        o = D.order(n) or dict(status="refused")
    return o


def filled(n):
    """Shares and money of an order and its later tries (name, name-2, name-3 ...)."""
    q = usd = 0.0
    at = None
    for k in range(1, TRIES + 1):
        o = D.order(n if k == 1 else f"{n}-{k}")
        if o and float(o.get("filled_qty") or 0):
            q += float(o["filled_qty"])
            usd += float(o["filled_qty"]) * float(o["filled_avg_price"])
            at = o["filled_at"] or o["updated_at"]
    return q, usd, at


TRIES = 6


def work(n, sym, side, qty, evening):
    """Market order in the day and for coins. In the evening only limits exist: a little through the price, tried again a few times."""
    coin, left = "/" in sym, qty
    for k in range(1, TRIES + 1):
        m = n if k == 1 else f"{n}-{k}"
        if evening:
            px = quote(sym)
            if not px:
                D.time.sleep(20)
                continue
            lim = round(px * (1.002 if side == "buy" else 0.998), 2)
            put(m, sym, side, qty=str(int(left)), type="limit", time_in_force="day", extended_hours=True, limit_price=str(lim))
        else:
            put(m, sym, side, qty=f"{int(left * 1e8) / 1e8:.8f}" if coin else str(int(left)), type="market", time_in_force="gtc" if coin else "day")
        o = settle(m, 60)
        if o["status"] not in DONE:
            G.cancel_wait(o["id"])
        left = qty - filled(n)[0]
        if left <= qty * 1e-6 or (not coin and left < 1) or o["status"] in ("refused", "rejected"):
            break
        if not evening and not coin and not (G.api("GET", "/v2/clock") or {}).get("is_open"):
            break
    return filled(n)


def quote(sym):
    """The price right now, outside market hours too (Yahoo is not delayed)."""
    import scanner
    d = scanner.bars([sym], period="1d").get(sym)
    if d is None or not len(d) or D.now() - d.index[-1].tz_convert(NY) > pd.Timedelta(minutes=15):
        return None
    return float(d["Close"].iloc[-1])


def coin_price(pair):
    j = D.data("/v1beta3/crypto/us/latest/trades", symbols=pair)
    return float(j["trades"][pair]["p"])


def enter(brain, lead, kind, day, sym, side, exits, evening=False, **raw):
    """One new trade. It is written down before the order goes out, so whatever happens next, its exit is known."""
    key = f"hold|{lead['id']}|{day}|{sym}"
    if brain.select("desk_trades", "id", [["id", "eq", key]]):
        return None                                            # done by an earlier run
    t = dict(id=key, strategy_id=lead["id"], ticker=sym, side=side, status="pending", reason="", placed_at=D.iso(D.now()),
             raw=dict(hold=True, key=lead["key"], kind=kind, day=str(day), exit=str(exits), **raw))
    coin = "/" in sym
    px = coin_price(sym) if coin else quote(sym)
    acc = G.api("GET", "/v2/account") or {}
    pos = position(sym)
    want = 1 if side == "long" else -1
    asset = G.api("GET", "/v2/assets/" + sym.replace("/", "%2F")) or {}
    room = float(acc.get("non_marginable_buying_power" if coin else "buying_power") or 0)
    why = ("no price" if not px else "not tradable on Alpaca" if not asset.get("tradable")
           else "cannot be shorted on Alpaca" if want < 0 and not (asset.get("shortable") and asset.get("easy_to_borrow"))
           else "another trade holds the opposite position" if pos and pos[0] * want < 0
           else "another trade is short this stock" if pos and kind == "short" else "no capital left" if room < lead["size"] else "")
    qty = 0 if why else round(lead["size"] / px, 6) if coin else int(lead["size"] // px)
    if not why and not qty:
        why = "one share costs too much"
    if why:
        return note(brain, t, status="skipped", reason=why)
    note(brain, t, qty=qty)
    return book_in(brain, t, *work(name("in", t), sym, "buy" if want > 0 else "sell", qty, evening))


def book_in(brain, t, q, usd, at):
    """What Alpaca really filled, never what was asked."""
    if not q:
        return note(brain, t, status="unfilled", reason="the order was not filled")
    return note(brain, t, status="open", qty=q, entry_price=round(usd / q, 6), placed_at=at)


def leave(brain, t, evening=False):
    want = 1 if t["side"] == "long" else -1
    asked, n = float(t["qty"]), name("out", t) + f"-{D.now():%m%d}" + ("e" if evening else "")
    outs = t["raw"].get("outs", [])
    for x in outs:                                             # a sale handed in for the open that did not go through
        if (o := D.order(x)) and o["status"] not in DONE:
            G.cancel_wait(o["id"])
    if n not in outs:                                          # every day tries under a new name, and all of them count
        note(brain, t, raw=t["raw"] | dict(outs=(outs := outs + [n])))

    def total():
        f = [filled(x) for x in outs]
        return sum(x[0] for x in f), sum(x[1] for x in f), max((x[2] for x in f if x[2]), default=None)
    q, usd, at = total()
    if q < asked * 0.99:
        pos = position(t["ticker"])
        if not pos or pos[0] * want <= 0:                      # only ever close what is really there
            if not q:
                return note(brain, t, status="gone", closed_at=D.iso(D.now()), reason="no position at Alpaca any more")
        else:
            alone = sum(x["ticker"] == t["ticker"] for x in mine(brain, status="open")) <= 1
            net = 1 - t["raw"].get("fee", 0) / 100 if "/" in t["ticker"] and not alone else 1      # the fee is taken in coins, so a little less
            size = min(abs(pos[0]), asked * net - q)                                               # is left than was bought
            work(n, t["ticker"], "sell" if want > 0 else "buy", size, evening)
            q, usd, at = total()
    if q < asked * 0.99:
        return t                                               # still open, the next run goes on
    x, fee = usd / q, t["raw"].get("fee", 0) / 100
    e = float(t["entry_price"])
    pnl = want * (x - e) - fee * (x + e)
    return note(brain, t, status="closed", exit_price=round(x, 6), closed_at=at, pnl=round(pnl * asked, 2), pnl_pct=round(pnl / e * 100, 2), reason="as planned")


def finish(brain, moment, kinds, evening=False):
    """Book what an interrupted run left behind, then close every trade whose time has come."""
    out = []
    for t in mine(brain, status="pending"):
        if t["raw"]["kind"] not in kinds:                      # another job may be at work on it right now
            continue
        q, usd, at = filled(name("in", t))
        live = [o for k in range(1, TRIES + 1) if (o := D.order(name("in", t) + ("" if k == 1 else f"-{k}"))) and o["status"] not in DONE]
        for o in live:
            G.cancel_wait(o["id"])
        out.append(book_in(brain, t, *(filled(name("in", t)) if live else (q, usd, at))))
    for t in mine(brain, status="open"):
        if t["raw"]["kind"] in kinds and t["raw"]["exit"] <= moment:
            out.append(leave(brain, t, evening))
    return out


def report(brain, done):
    lines = []
    for t in done:
        if not t:
            continue
        what, px = t["ticker"], lambda v: f"${float(v):,.2f}"
        if t["status"] == "open" and t["raw"]["exit"][:10] <= str(D.now().date()):
            continue                                           # should be closed by now: the caller speaks up
        if t["status"] == "open":
            lines.append(f"{'🟢 Bought' if t['side'] == 'long' else '🔻 Shorted'} {what} @ {px(t['entry_price'])}, out {pd.Timestamp(t['raw']['exit'][:10]):%b %-d}")
        elif t["status"] == "closed":
            lines.append(f"{'✅' if t['pnl'] > 0 else '❌'} {what} {px(t['entry_price'])} → {px(t['exit_price'])} {D.money(t['pnl'])} ({t['pnl_pct']:+.1f}%)")
            past = [float(x["pnl"]) for x in mine(brain, status="closed", strategy_id=t["strategy_id"])]
            lines.append(f"This strategy so far: {sum(p > 0 for p in past)} of {len(past)} won, {D.money(sum(past))}")
        else:
            lines.append(f"⚪ {what} not traded: {t['reason']}")
    if lines:
        D.tell("🤖 Gianno · longer trades\n" + "\n".join(lines))


def free(brain, lead, until):
    """The test starts a new trade no earlier than the day the last one ends."""
    return not any(t["raw"]["exit"] > until for t in mine(brain, strategy_id=lead["id"]) if t["status"] in ("open", "closed", "pending"))


def coins(brain, plan):
    leads = group(plan, "coins")
    lab, start = W.coins(log), pd.Timestamp.now(tz=UTC)
    if start.hour == 23:                                       # come early, load the past, wait for the day to end
        D.wait_until((start.normalize() + pd.Timedelta(days=1, seconds=5)).tz_convert(NY))
    now = pd.Timestamp.now(tz=UTC)
    today = now.normalize()
    done = finish(brain, now.isoformat(), ("coin",))
    if plan.get("on") and now < today + pd.Timedelta(minutes=45):
        for _ in range(8):
            lab = W.coins(log)
            if lab.p.dates[-1] == today.tz_localize(None) - pd.Timedelta(days=1) and all(np.isfinite(lab.p.c[-1, lab.p.ix[c]]) for c in W.COINS):
                break
            D.time.sleep(20)
        else:
            raise RuntimeError("yesterday's coin prices are not there")
        for x in leads:
            if str(today.date()) >= x["from"] and due(lab, x["spec"])[-1] and free(brain, x, (today + pd.Timedelta(days=1)).isoformat()):
                out = today + pd.Timedelta(days=x["spec"]["exit"]["days"] + 1)
                done.append(enter(brain, x, "coin", today.date(), x["trade"], x["spec"]["side"], out.isoformat(), fee=x.get("fee", 0)))
    log("coins done")
    report(brain, done)


def sessions(a, b):
    """Trading days between two dates, from Alpaca's calendar."""
    j = G.api("GET", "/v2/calendar", params=dict(start=str(a), end=str(b)))
    if not j:
        raise RuntimeError("no trading calendar")
    return [x["date"] for x in j]


def funds(brain, plan):
    """18:00 in New York after a trading day, when the futures open again. Before a weekend or holiday they stay shut until the evening before
    the next trading day, when the fund does not trade yet: then it is bought at 4:05 that morning, the closest there is."""
    now = D.now()
    day = now.date()
    leads = group(plan, "funds")
    near = lambda at: at - pd.Timedelta(minutes=40) <= now < at + pd.Timedelta(minutes=30)
    eve, dawn = now.normalize() + pd.Timedelta(hours=18), now.normalize() + pd.Timedelta(hours=4, minutes=5)
    if not leads or not plan.get("on") or not D.session(day) or not (near(eve) or near(dawn)):
        return log("nothing to do for funds")
    at, near_by = (eve, sessions(day, day + pd.Timedelta(days=20))) if near(eve) else (dawn, sessions(day - pd.Timedelta(days=10), day + pd.Timedelta(days=20)))
    k = near_by.index(str(day)) + (at == eve)                  # the day the test would start in
    first, last = near_by[k], near_by[k - 1]                   # that day, and the last finished one
    if (pd.Timestamp(first) - pd.Timestamp(last)).days == 1 and at == dawn or (pd.Timestamp(first) - pd.Timestamp(last)).days > 1 and at == eve:
        return log("the other hour is for this day")
    D.wait_until(at - pd.Timedelta(minutes=8))
    for _ in range(5):
        lab = W.futures(log)
        if str(lab.p.dates[-1].date()) == last:
            break
        D.time.sleep(60)
    else:
        raise RuntimeError("the last day's fund prices are not there")
    D.wait_until(at + pd.Timedelta(seconds=5))
    done = []
    for x in leads:
        if last >= x["from"] and due(lab, x["spec"])[-1] and free(brain, x, first):
            done.append(enter(brain, x, "fund", first, x["trade"], x["spec"]["side"], near_by[k + x["spec"]["exit"]["days"]], True))
    log("funds done")
    report(brain, done)


def dates(release, before, cal):
    """(entry day, exit day): so many trading days before the release, and the trading day after it."""
    k = next(i for i, d in enumerate(cal) if d >= release)     # a release on a closed day counts from the next open one
    return cal[k - before], cal[k + 1]


def near_close(brain, plan, day, bell):
    """Buy funds while the day is nearly over. The rule is read from the day so far, exactly as in the check on past days."""
    leads, new, seen = [x for x in group(plan, "near") if plan.get("on") and day >= x["from"]], [], {}
    if not leads or D.now() > bell - pd.Timedelta(minutes=3):
        return new
    after = sessions(day, D.now().date() + pd.Timedelta(days=20))
    known = sessions(D.now().date() - pd.Timedelta(days=10), day)
    before = {x["trade"]: near.past(x["trade"], day) for x in leads}
    D.wait_until(bell - pd.Timedelta(minutes=5))
    for x in leads:
        sym = x["trade"]
        now = seen[sym] = seen.get(sym) or near.so_far(sym) or near.so_far(sym)
        ok = now and before[sym][3] == known[-2]
        hit = bool(ok and near.now_asks(x["spec"], before[sym], now))
        brain.state("hold_near_" + x["key"], dict(day=day, at=D.iso(D.now()), prices=bool(ok), hit=hit))
        if not ok:
            brain.mistake(id="hold-near-no-price", agent="gianno", title="A fund idea could not be read before the close", status="open",
                          what_happened=f"No fresh price on {day}", rule="No price, no trade: it is never guessed.")
        elif hit and free(brain, x, day):
            new.append(enter(brain, x, "near", day, sym, "long", after[x["spec"]["exit"]["days"]], at=x["spec"]["exit"]["at"]))
    return new


def close(brain, plan):
    now = D.now()
    s = D.session(now.date())
    if not s or not s[1] - pd.Timedelta(minutes=130) <= now < s[1] + pd.Timedelta(hours=2):
        return log("not near the close")
    day, shorts, todo = str(now.date()), plan.get("shorts") or {}, []
    cal = sessions(now.date() - pd.Timedelta(days=60), now.date() + pd.Timedelta(days=200)) if shorts.get("list") else []
    for x in shorts.get("list", []):
        a, b = dates(x["release"], shorts["before"], cal)
        for t in mine(brain, status="open", ticker=x["ticker"], strategy_id=shorts["id"]):
            if t["raw"]["exit"] != b:                          # the company moved the date
                note(brain, t, raw=t["raw"] | dict(exit=b))
        if a == day and shorts.get("on") and plan.get("on"):
            bs = D.bars([x["ticker"]], "1Day", now.normalize() - pd.Timedelta(days=45), now.normalize() - pd.Timedelta(minutes=1)).get(x["ticker"], [])[-20:]
            usd = float(np.median([v["v"] * v["vw"] for v in bs])) if len(bs) >= 15 else 0
            if usd >= shorts["min_dvol"] and bs[-1]["c"] >= 5:
                todo.append((x, b, usd))
    new = near_close(brain, plan, day, s[1])
    D.wait_until(s[1] - pd.Timedelta(minutes=2))
    evening = D.now() >= s[1]
    done = new + finish(brain, day, ("fund", "short", "near", "morning", "mine"), evening)
    if not evening:
        done += [enter(brain, shorts, "short", day, x["ticker"], "short", b, release=x["release"], dvol=round(usd)) for x, b, usd in todo]
    late = [t for t in mine(brain, status="open") if "/" not in t["ticker"] and t["raw"]["exit"] <= day]
    if late:                                                   # the bell came first: try once more in the evening session
        done = [t for t in done if t and t["id"] not in {x["id"] for x in late}] + [leave(brain, t, True) for t in late]
    if any(x["spec"]["exit"]["at"] == "open" for x in group(plan, "near")):
        D.wait_until(s[1] + pd.Timedelta(seconds=90))
        for t in mine(brain, status="open"):                   # a market order handed in after the bell is carried out at the next open
            if t["raw"].get("at") == "open" and t["raw"]["exit"] > day and not t["raw"].get("outs"):
                n = name("out", t) + f"-{t['raw']['exit'][5:7]}{t['raw']['exit'][8:10]}o"
                note(brain, t, raw=t["raw"] | dict(outs=[n]))
                put(n, t["ticker"], "sell", qty=str(int(float(t["qty"]))), type="market", time_in_force="day")
    log("close done")
    report(brain, done)
    stuck = [t for t in mine(brain, status="open") if "/" not in t["ticker"] and t["raw"]["exit"] <= day]
    if stuck:
        brain.mistake(id="hold-not-closed", agent="gianno", title="A longer trade was not closed on its day", status="open",
                      what_happened=f"{len(stuck)} on {day}", rule="The next run closes whatever is past its day.")
        D.tell("⚠️ Gianno check\nNot closed today as planned: " + ", ".join(t["ticker"] for t in stuck) + ". The next run tries again.")


def rehearse(brain, plan):
    """No trades: is the live signal the same as the test's on every past day, and does Alpaca take the orders? One order far away, withdrawn."""
    out = dict(at=D.iso(D.now()), leads={})
    labs = {}
    for x in group(plan, "coins") + group(plan, "funds"):
        m = x["spec"]["market"]
        lab = labs[m] = labs.get(m) or (W.coins if m == "coins" else W.futures)(log)
        k, warm = lab.p.ix[x["spec"]["universe"]["symbols"][0]], W.L.WARM
        live, test = due(lab, x["spec"]), lab._signal(x["spec"])[0][:, k]
        frozen = brain.select("desk_strategies", "spec", [["id", "eq", x["id"]]])[0]["spec"] == x["spec"]
        out["leads"][x["id"]] = dict(same=bool((live[warm:-1] == test[warm + 1:]).all()), days=len(live), signals=int(test.sum()), frozen=frozen,
                                     prices_to=str(lab.p.dates[-1].date()), now=bool(live[-1]), last=[str(d.date()) for d in lab.p.dates[1:][live[:-1]][-5:]])
    if new := group(plan, "near"):
        day = str(D.now().date())
        for x in new:
            before, now = near.past(x["trade"], day), near.so_far(x["trade"])
            out["leads"][x["id"]] = dict(days=len(before[0]), prices_to=before[3], seen_today=bool(now), now=bool(now and near.now_asks(x["spec"], before, now)),
                                         frozen=brain.select("desk_strategies", "spec", [["id", "eq", x["id"]]])[0]["spec"] == x["spec"])
    if group(plan, "dips"):
        import dips
        out["leads"] |= dips.rehearse(brain, group(plan, "dips"))
        out["resting"] = [(D.order(r["name"]) or {}).get("status") for r in (brain.state("hold_resting") or {}).get("orders", {}).values()]
    n = f"hold-test-{D.now():%Y%m%d%H%M%S}"
    px = coin_price("BTC/USD")
    o = put(n, "BTC/USD", "buy", qty="0.001", type="limit", time_in_force="gtc", limit_price=str(round(px * 0.5)))
    out["order"] = [o and o.get("status"), G.cancel_wait(o["id"]).get("status") if o else None, (D.order(n) or {}).get("filled_qty")]
    out["evening_quote"] = {x["trade"]: quote(x["trade"]) for x in plan["leads"] if "/" not in x.get("trade", "/")}
    if (plan.get("shorts") or {}).get("list"):
        cal = sessions(D.now().date() - pd.Timedelta(days=60), D.now().date() + pd.Timedelta(days=200))
        out["shorts"] = [dict(x, days=dates(x["release"], plan["shorts"]["before"], cal)) for x in plan["shorts"]["list"]]
    brain.state("hold_rehearsal", out)
    log("rehearsal done")


def main():
    brain, mode = Brain(), sys.argv[1]
    plan = brain.state("hold")
    if not plan or not (plan.get("leads") or plan.get("shorts") or mode == "measure"):
        return log("nothing to trade")
    if mode == "slip":
        import slip
        try:
            return slip.main(brain, sys.modules[__name__])
        except Exception as e:
            D.tell(f"⚠️ Gianno check\nThe morning shorts job stopped with an error ({D.now():%H:%M} New York). No new short after this. "
                   "What is open is bought back at 11:30 or before the close. Claude looks into it.")
            e.told = True                                      # said before anything else: the brain may be what is broken
            brain.mistake(id="crash-slip", agent="gianno", title="The morning shorts job crashed", what_happened=f"{type(e).__name__}: {str(e)[:300]}",
                          rule="Orders have fixed names, so the job can be started again; what is open is bought back at 11:30 or before the close.", status="open")
            raise
    if mode.startswith("mine"):                                # yann's own short on big names, counted apart
        import mine as M
        try:
            return M.main(brain, sys.modules[__name__], mode)
        except Exception as e:
            if mode != "mine":                                 # a test never sends a message: its error is only written down
                log("the test failed")
                return brain.state("mine_test_error", dict(at=D.iso(D.now()), mode=mode, error=f"{type(e).__name__}: {str(e)[:500]}"))
            D.tell("⚠️ Gianno check\nThe job for Lorf's short stopped with an error. Open shorts keep their stop and are bought back before the close. Claude looks into it.")
            e.told = True
            brain.mistake(id="crash-mine", agent="gianno", title="The job for Lorf's short crashed", what_happened=f"{mode}: {type(e).__name__}: {str(e)[:300]}",
                          rule="The stop rests at Alpaca and the job before the close buys back what is left.", status="open")
            raise
    if mode == "drill":
        import drill
        return drill.main(brain, sys.modules[__name__], plan["drill"])
    if mode == "check" and plan["check"].get("replay"):
        import slip
        return slip.replay(brain, plan["check"]["replay"])
    if mode == "check" and plan["check"].get("slip"):
        import slip
        return slip.measure(brain)
    if mode == "check":                                        # new candidates, chosen in the brain: {"near": [ids], "dips": [ids]}
        import dips
        import near
        spec = {r["id"]: r["spec"] for r in brain.select("desk_strategies", "id,spec")}
        for what, mod in (("near", near), ("dips", dips)):
            if ids := plan["check"].get(what):
                brain.state("hold_check_" + what, mod.measure({i: spec[i] for i in ids}))
        return
    if mode in ("measure", "rehearse"):
        return dict(measure=measure, rehearse=rehearse)[mode](brain, plan)
    try:
        if mode == "dips":
            import dips
            return dips.run(brain, sys.modules[__name__])
        dict(coins=coins, funds=funds, close=close)[mode](brain, plan)
    except Exception as e:
        D.tell(f"⚠️ Gianno check\nThe job for his longer trades ({mode}) stopped with an error. Claude looks into it.")
        e.told = True
        brain.mistake(id="crash-hold", agent="gianno", title="The job for longer trades crashed", what_happened=f"{mode}: {type(e).__name__}: {str(e)[:300]}",
                      rule="Orders have fixed names, so the job can be started again at any time.", status="open")
        raise


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        what = dict(slip="morning shorts", mine="Lorf's short", dips="hourly coin orders", coins="coin trades", funds="fund trades", close="trades due at the close").get(sys.argv[1])
        if what and not getattr(e, "told", False):
            D.tell(f"⚠️ Gianno check\nThe job for the {what} could not start. Claude looks into it.")
        raise
