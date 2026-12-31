"""Gianno's morning shorts on the PAPER account: a third idea, kept apart from the day shorts (play.py) and from the old gap shorts (trader.py).

The rule is kept in the brain (desk_state key "slip"), because this repo and its logs are public. Never print rules, tickers or results here:
  {"on", "id", "key", "size", "from", "gap": % up, "off": % under the morning's high, "crowd": fewer jumping stocks than this}
Two short jobs, started by Alfredo's loop with GitHub's timer as a backup, with the orders and books of hold.py (trades "hold|...", kind "morning"):
  in    8:40 list the liquid stocks, 8:59 read the prices, 9:00 to 9:05 sell short with limit orders at the market
  out   11:30 buy everything back. Whatever is left is bought by the job at the close
The order names start with "hold-in-", so the watch at the opening bell leaves these shorts alone."""
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import play as D            # noqa: E402
import trader as G          # noqa: E402
from brain import Brain     # noqa: E402

NY = "America/New_York"


def quote_at(sym, t):
    """(bid, ask) of all exchanges as they stood at that second, or None. Only for times more than 15 minutes ago."""
    j = D.data(f"/v2/stocks/{sym}/quotes", start=D.iso(t - pd.Timedelta(minutes=2)), end=D.iso(t), feed="sip", sort="desc", limit=20, asof=str(t.date()))
    for q in j.get("quotes") or []:
        if q["ap"] >= q["bp"] > 0:
            return q["bp"], q["ap"]
    return None


def measure(brain):
    """What would past trades of the idea have paid at real bids and asks? And does the live reading of a morning agree with the test's?"""
    import scanner
    ref = brain.state("slip_study")                            # the list is too long for the brain: an encrypted file, its key is in the brain
    box = D.requests.get(ref["url"], timeout=60)
    box.raise_for_status()
    job = json.loads(subprocess.run(["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-pass", "env:KEY"], input=box.content, env=os.environ | {"KEY": ref["key"]},
                                    capture_output=True, check=True).stdout)
    out, flags = [], {a["symbol"]: int(bool(a.get("shortable") and a.get("easy_to_borrow"))) for a in G.api("GET", "/v2/assets", params=dict(status="active", asset_class="us_equity")) or []}
    seen, names = [], sorted({r[1] for r in job["seen"]})
    past = {}
    for i in range(0, len(names), 100):
        for s, d in scanner.bars(names[i:i + 100], period="60d").items():
            past[s] = {str(k): v for k, v in d.groupby(d.index.date)}
    for day in sorted({r[0] for r in job["seen"]}):
        rows, at = [r for r in job["seen"] if r[0] == day], lambda hm: pd.Timestamp(f"{day} {hm}").tz_localize(NY)
        sip = D.bars([r[1] for r in rows], "5Min", at("04:00"), at("08:39:59"))
        for r in rows:
            y, b = past.get(r[1], {}).get(day), sip.get(r[1], [])
            if y is None:
                continue
            y = y[y.index < at("09:00")]
            late = y[y.index >= at("08:40")]
            if len(y):
                last = float(y["Close"].iloc[-1])
                hi = max([q["h"] for q in b] + [float(late["High"].max()) if len(late) else 0, last])
                seen.append([*r[:2], *r[3:], round((last / r[2] - 1) * 100, 2), round((1 - last / hi) * 100, 2), round((1 - last / float(y["High"].max())) * 100, 2),
                             round(sum(q["v"] * q["vw"] for q in b))])
        D.time.sleep(0.4)
    brain.state("slip_seen", dict(rows=seen))
    D.log("compared the live reading")
    for i, (day, s, *_) in enumerate(job["rows"]):
        at = lambda hm: pd.Timestamp(f"{day} {hm}").tz_localize(NY)
        try:
            q = [quote_at(s, at(hm)) for hm in ("09:00:45", "09:03:00", "11:30:05")]
        except D.requests.RequestException:
            q = [None] * 3
        out.append([i, *q, flags.get(s)])
        D.time.sleep(1.0)
        if i % 300 == 299 or i == len(job["rows"]) - 1:
            brain.state("slip_quotes", dict(rows=out))
            D.log(i + 1, "looked at")


def replay(brain, day):
    """A morning that is over, read again the way enter() reads it, with real bids and asks. Only a note in the brain: it never becomes a trade."""
    rule, at = brain.state("slip"), lambda hm: pd.Timestamp(f"{day} {hm}").tz_localize(NY)
    can = D.stocks()
    base, last = D.daily(sorted(can), day, [])
    close = {s: v[0] for s, v in base.items()}
    b = D.bars(sorted(close), "5Min", at("04:00"), at("08:59:59"), n=200)
    part = lambda s, hm: [q for q in b[s] if pd.Timestamp(q["t"]) < at(hm)]
    usd = {s: sum(q["v"] * q["vw"] for q in part(s, "08:40")) for s in b}
    fit, crowd = signals(rule, close, {s: (b[s][-1]["c"], max(q["h"] for q in b[s])) for s in b}, usd)
    rows = [dict(ticker=s, seen=px, gap=round(g, 2), off=round(off, 2), can=can[s], quotes=[quote_at(s, at(hm)) for hm in ("09:00:45", "09:03:00", "11:30:05")])
            for s, px, hi, g, off in fit]
    usual = {}
    for d in pd.bdate_range(pd.Timestamp(day) - pd.Timedelta(days=9), day):      # how many stocks have traded by 8:50 on other mornings?
        t = lambda hm: pd.Timestamp(f"{d.date()} {hm}").tz_localize(NY)
        x = D.bars(sorted(close), "30Min", t("04:00"), t("08:49:59"), n=400)
        usual[str(d.date())] = [len(x), sum(sum(q["v"] * q["vw"] for q in y) >= D.DOLLARS for y in x.values())]
    if str(day) == str(D.now().date()):                        # the same reading as in the morning, with Yahoo as it answers now
        first, traded = read_all(close, day)
        usual["yahoo"] = dict(read=len(first), traded=len(traded), covered=round(coverage(traded, first), 3))
    brain.state("slip_replay", dict(day=str(day), at=D.iso(D.now()), prices_to=last, listed=len(close), traded=sum(bool(part(s, "08:50")) for s in b), jumping=crowd, rows=rows, usual=usual))
    D.log("replay done")


def morning(syms, day, sip):
    """{symbol: (last price, high since 4:00)} right now. High: all exchanges until 8:40, Yahoo (not delayed) after that."""
    import scanner
    at = lambda hm: pd.Timestamp(f"{day} {hm}").tz_localize(NY)
    out = {}
    for i in range(0, len(syms), 200):
        for s, y in scanner.bars(syms[i:i + 200], period="1d").items():
            y = y[(y.index >= at("04:00")) & (y.index < at("09:30"))]
            if len(y):
                last, late = float(y["Close"].iloc[-1]), y[y.index >= at("08:40")]
                out[s] = last, max([q["h"] for q in sip.get(s, [])] + [float(late["High"].max()) if len(late) else 0, last])
    return out


def coverage(traded, first):
    """Share of the stocks that surely traded this morning (all exchanges, 16 minutes late) for which Yahoo gave a price.
    Dec 31: over half of all stocks had not traded at all by 8:50, and counting those stopped a healthy morning."""
    return len(traded & set(first)) / len(traded) if traded else 0.0


def read_all(close, day):
    """Every stock's last price before the open, asked again with a new login when Yahoo leaves out stocks that did trade."""
    import scanner
    at = lambda hm: pd.Timestamp(f"{day} {hm}").tz_localize(NY)
    traded = {s for s, b in D.bars(sorted(close), "30Min", at("04:00"), at("08:39:59"), n=400).items() if sum(q["v"] * q["vw"] for q in b) >= D.DOLLARS}
    first = D.yahoo(sorted(close), day)
    if coverage(traded, first) < 0.9:
        scanner.yahoo_login("csrf")
        first |= D.yahoo(sorted(traded - set(first)), day)
    return first, traded


def signals(rule, close, seen, usd):
    """(stocks that fit, how many jump). seen: {symbol: (last, high)}. Biggest jump first."""
    up = {s: (seen[s][0] / close[s] - 1) * 100 for s in seen if s in close and usd.get(s, 0) >= D.DOLLARS}
    up = {s: g for s, g in up.items() if rule["gap"] <= g < 500}
    if len(up) >= rule["crowd"]:
        return [], len(up)
    fit = [(s, *seen[s], g, (1 - seen[s][0] / seen[s][1]) * 100) for s, g in up.items()]
    return sorted((x for x in fit if x[4] >= rule["off"]), key=lambda x: -x[3]), len(up)


def enter(brain, H, rule, day, opens):
    at = lambda hm: pd.Timestamp(f"{day} {hm}").tz_localize(NY)
    can = D.stocks()
    base, last = D.daily(sorted(can), day, [])
    close = {s: v[0] for s, v in base.items()}
    D.wait_until(at("08:50"))
    first, traded = read_all(close, day)
    near = sorted(s for s, p in first.items() if p / close[s] >= 1 + (rule["gap"] - 3) / 100)
    D.log(len(close), "stocks looked at")
    D.wait_until(at("08:56:30"))
    sip = D.bars(near, "5Min", at("04:00"), at("08:39:59"), n=400) if near else {}
    usd = {s: sum(q["v"] * q["vw"] for q in b) for s, b in sip.items()}
    D.wait_until(at("08:59:15"))
    seen = morning(near, day, sip) if near else {}
    fit, crowd = signals(rule, close, seen, usd)
    brain.state("slip_last", dict(day=str(day), at=D.iso(D.now()), prices_to=last, listed=len(close), read=len(first), traded=len(traded), covered=round(coverage(traded, first), 3), near=len(near), jumping=crowd, signals=len(fit)))
    if coverage(traded, first) < 0.8:                          # a blind morning must not look like a quiet one
        raise RuntimeError(f"no price for {len(traded - set(first))} of the {len(traded)} stocks that traded before the open")
    D.wait_until(at("09:00:02"))
    if D.now() > at("09:04"):
        return brain.event("gianno", "Missed the morning shorts", "The price check took too long, so no order was sent.", "bad")
    pos, acc = G.api("GET", "/v2/positions"), G.api("GET", "/v2/account") or {}
    if pos is None or not acc.get("equity"):
        raise RuntimeError("the paper account does not answer")
    held, room, todo = {p["symbol"] for p in pos}, float(acc.get("buying_power") or 0), []
    for s, px, hi, g, off in fit:
        key = f"hold|{rule['id']}|{day}|{s}"
        if brain.select("desk_trades", "id", [["id", "eq", key]]):
            continue
        qty = int(rule["size"] // px)
        why = ("another trade holds this stock" if s in held else "cannot be shorted on Alpaca" if not can[s] else "one share costs too much" if not qty
               else "no capital left" if room < rule["size"] else "")
        room -= 0 if why else rule["size"]
        t = dict(id=key, strategy_id=rule["id"], ticker=s, side="short", status="skipped" if why else "pending", reason=why, placed_at=D.iso(D.now()), qty=None if why else qty,
                 raw=dict(hold=True, key=rule["key"], kind="morning", day=str(day), exit=str(day), seen=px, gap=round(g, 2), off=round(off, 2)))
        H.note(brain, t)                                       # written down before the order goes out
        if not why:
            todo.append(t)
    done = []
    for k in range(1, 5):                                      # four rounds of about a minute, each at the price of that moment
        px = {s: v[0] for s, v in morning([t["ticker"] for t in todo], day, {}).items()} if k > 1 and todo else {}
        for t in todo:
            if D.now() >= at("09:05"):
                break
            left = int(t["qty"] - H.filled(H.name("in", t))[0])
            p = px.get(t["ticker"], t["raw"]["seen"])
            if left > 0:
                H.put(H.name("in", t) + ("" if k == 1 else f"-{k}"), t["ticker"], "sell", qty=str(left), type="limit", time_in_force="day", extended_hours=True,
                      limit_price=f"{p * (1 - rule['slip'] / 100):.2f}")
        D.time.sleep(45)
        for t in todo:                                         # what did not trade is withdrawn before the next round
            o = D.order(H.name("in", t) + ("" if k == 1 else f"-{k}"))
            if o and o["status"] not in H.DONE:
                G.cancel_wait(o["id"])
        todo2 = [t for t in todo if t["qty"] - H.filled(H.name("in", t))[0] >= 1]
        done += [H.book_in(brain, t, *H.filled(H.name("in", t))) for t in todo if t not in todo2]
        todo = todo2
        if not todo or D.now() >= at("09:04:30"):
            break
    done += [H.book_in(brain, t, *H.filled(H.name("in", t))) for t in todo]
    D.log("morning orders done")
    lines = [f"🔻 {t['ticker']} {t['qty']:g} @ ${t['entry_price']:.2f} (+{t['raw']['gap']:.1f}%)" for t in done if t["status"] == "open"]
    lines += [f"⚪ {t['ticker']} not shorted: {t['reason']}" for t in done if t["status"] != "open"]
    if lines:
        D.tell("🤖 Gianno · morning shorts\n" + "\n".join(lines) + "\nHe buys back at 11:30 New York time.")


def leave(brain, H, rule, day):
    at = lambda hm: pd.Timestamp(f"{day} {hm}").tz_localize(NY)
    if rule["on"] and (brain.state("slip_last") or {}).get("day") != str(day):
        D.tell("⚠️ Gianno check\nThe morning shorts job never read the prices today, so no short was opened by it. Claude looks into it.")
        brain.mistake(id="slip-no-morning", agent="gianno", title="No morning shorts reading", what_happened=f"{day}: the job before 9:00 New York never read the prices.",
                      rule="The 11:30 job checks that the morning was read.", status="open")
    mine = lambda: [t for t in H.mine(brain, strategy_id=rule["id"]) if t["raw"]["day"] == str(day)]
    if any(t["status"] in ("open", "pending") for t in mine()):
        D.wait_until(at("11:30:01"))
        done = H.finish(brain, str(day), ("morning",))
        lines = [f"{'✅' if t['pnl'] > 0 else '❌'} {t['ticker']} ${t['entry_price']:.2f} → ${t['exit_price']:.2f} {D.money(t['pnl'])} ({t['pnl_pct']:+.1f}%)" for t in done if t["status"] == "closed"]
        left = [t["ticker"] for t in done if t["status"] == "open"]
        if lines:
            past = [float(t["pnl"]) for t in H.mine(brain, status="closed", strategy_id=rule["id"])]
            D.tell("🤖 Gianno · morning shorts\n" + "\n".join(lines) + f"\nSo far {sum(p > 0 for p in past)} of {len(past)} won, {D.money(sum(past))}.")
        if left:
            D.tell("⚠️ Gianno check\nNot bought back yet: " + ", ".join(left) + ". The job before the close tries again.")
    todo = [t for t in mine() if "as_tested" not in t["raw"]]
    if todo:                                                   # what the test would have booked, for every signal, traded or not
        D.wait_until(at("11:53"))
        b = D.bars(sorted({t["ticker"] for t in todo}), "5Min", at("09:00"), at("11:35"))
        for t in todo:
            q = {pd.Timestamp(x["t"]).tz_convert(NY).strftime("%H:%M"): x["vw"] for x in b.get(t["ticker"], [])}
            e, x = q.get("09:00") or q.get("09:05"), q.get("11:30") or q.get("11:25") or q.get("11:20")
            if e and x:
                H.note(brain, t, raw=t["raw"] | dict(as_tested=round((1 - x / e) * 100, 2), tested_in=e, tested_out=x))
    D.log("morning exits done")


def main(brain, H):
    rule, now = brain.state("slip"), D.now()
    day, at = now.date(), lambda hm: pd.Timestamp(f"{now.date()} {hm}").tz_localize(NY)
    s = D.session(day)
    if not rule or not s or str(day) < rule["from"]:
        return D.log("nothing to do this morning")
    if at("08:20") <= now < at("08:58"):
        if rule["on"]:
            enter(brain, H, rule, day, s[0])
    elif at("11:00") <= now < s[1]:
        leave(brain, H, rule, day)
    else:
        D.log("not the hour for morning shorts")
