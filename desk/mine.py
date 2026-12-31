"""Lorf's short on the PAPER account: yann's own way of shorting big names, kept apart from every other idea and with its own count.

Settings are kept in the brain (desk_state key "mine"), because this repo and its logs are public. Never print rules, tickers or results here:
  {"on", "id", "key", "version", "size", "from", "rule": {numbers for turn.py}, "picks": {ticker: day it was added}}
One job a day, started by Alfredo's loop with GitHub's timer as a backup, and a second one that waits and takes over (GitHub stops a job after 6 hours):
  all day   after every finished 5-minute bar turn.py reads the chart; a signal is sold short at the market, with a stop resting at Alpaca
  exits     half at the first target and the stop to the entry price, the rest at the second target, the stop, or 10 minutes before the close.
            hold.py's job at the close buys back whatever is left
A changed rule gets a new id, so every version keeps its own score."""
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import play as D            # noqa: E402
import trader as G          # noqa: E402
from turn import failed_bounce, levels     # noqa: E402

NY = "America/New_York"
KIND, MINUTES = "mine", 325
FIVE = pd.Timedelta(minutes=5)


def past(syms, day):
    """{symbol: (last high, normal daily swing, lows and closes of the last 5 full days, newest low first)}, only full days before `day`."""
    end, out = pd.Timestamp(day).tz_localize(NY), {}
    for s, bs in D.bars(syms, "1Day", end - pd.Timedelta(days=40), end - pd.Timedelta(minutes=1), "split").items():
        if len(bs) >= 14:
            out[s] = (bs[-1]["h"], float(np.mean([(b["h"] - b["l"]) / b["c"] for b in bs[-14:]])),
                      [b["l"] for b in reversed(bs[-5:])] + [b["c"] for b in bs[-5:]])
    return out


def today(syms, day, now):
    """{symbol: finished 5-minute bars since 4:00}: all exchanges where they are free (16 minutes late), Yahoo for the newest."""
    import scanner
    start, out = pd.Timestamp(f"{day} 04:00").tz_localize(NY), {}
    live = scanner.bars(syms, period="1d") if now > D.now() - pd.Timedelta(minutes=30) else {}
    cut = min(now, D.now() - pd.Timedelta(minutes=17)).floor("5min")      # bars that start before this and are over
    for s, bs in D.bars(syms, "5Min", start, cut - pd.Timedelta(seconds=1)).items():
        d = pd.DataFrame([(pd.Timestamp(b["t"]).tz_convert(NY), b["h"], b["l"], b["c"]) for b in bs], columns=["t", "High", "Low", "Close"]).set_index("t")
        d = d[d.index + FIVE <= cut]
        if s in live:
            y = live[s][["High", "Low", "Close"]]
            d = pd.concat([d, y[(y.index > d.index[-1]) & (y.index + FIVE <= now)]]) if len(d) else d
        out[s] = d
    return out


def look(rule, d, known, now):
    """(top, price, stop, first target, second target) when the newest finished bar is a signal, else None."""
    if len(d) < 10 or now - d.index[-1] > pd.Timedelta(minutes=9):
        return None
    hi, swing, below = known
    s = failed_bounce(*(d[c].to_numpy(float) for c in ("High", "Low", "Close")), hi, swing, rule)
    if not s or s[-1][0] != len(d) - 1:
        return None
    px = float(d["Close"].iloc[-1])
    lv = levels(px, s[-1][1], below, rule)
    return (s[-1][1], px, *lv) if lv else None


def enter(brain, H, plan, day, s, sig):
    top, seen, stop, one, two = sig
    x = dict(seen=seen, top=round(top, 2), stop=math.ceil(stop * 100) / 100, target=round(one, 2), target2=round(two, 2), version=plan["version"])
    if H.position(s) or any(o["symbol"] == s for o in G.api("GET", "/v2/orders", params=dict(status="open", limit=500)) or []):
        t = dict(id=f"hold|{plan['id']}|{day}|{s}", strategy_id=plan["id"], ticker=s, side="short", status="skipped", reason="another trade holds this stock",
                 placed_at=D.iso(D.now()), raw=dict(hold=True, key=plan["key"], kind=KIND, day=str(day), exit=str(day)[:10], **x))
        return H.note(brain, t)
    t = H.enter(brain, plan, KIND, day, s, "short", str(day)[:10], **x)
    return protect(brain, H, t) if t and t["status"] == "open" else t


def protect(brain, H, t):
    """A stop that rests at Alpaca, so the trade is covered even when this job dies. Its name goes into "outs" first: hold.leave() withdraws
    what is in there before it buys, and counts what it bought."""
    halved = t["raw"].get("half")
    n, px = H.name("out", t) + ("-stop2" if halved else "-stop"), round(float(t["entry_price"]), 2) if halved else t["raw"]["stop"]
    outs = t["raw"].get("outs", [])
    H.note(brain, t, stop_price=px, raw=t["raw"] | dict(outs=outs + [n] * (n not in outs), resting=n))
    left = int(float(t["qty"]) - (H.filled(t["raw"]["half"])[0] if halved else 0))
    H.put(n, t["ticker"], "buy", qty=str(left), type="stop", stop_price=f"{px:.2f}", time_in_force="gtc")
    return t


def halve(brain, H, t):
    """First target: buy back half, then the stop of the rest goes to the entry price."""
    q, n = int(float(t["qty"])) // 2, H.name("out", t) + "-half"
    o = D.order(t["raw"]["resting"])
    if o["status"] not in H.DONE and G.cancel_wait(o["id"]).get("status") == "filled":
        return t                                               # the stop was faster; the next look books it
    H.note(brain, t, raw=t["raw"] | dict(half=n, outs=t["raw"]["outs"] + [n]))
    H.work(n, t["ticker"], "buy", q, False)
    return protect(brain, H, t)


def price(H, s):
    """A real trade of the last minutes (IEX, live), else Yahoo."""
    try:
        t = D.data(f"/v2/stocks/{s}/trades/latest", feed="iex").get("trade") or {}
        if t.get("p") and D.now() - pd.Timestamp(t["t"]).tz_convert(NY) < pd.Timedelta(minutes=3):
            return float(t["p"])
    except D.requests.RequestException:
        pass
    return H.quote(s)


def manage(brain, H, over):
    """Open trades: has a stop been filled, is a target reached, is the day over? Returns [(what happened, trade)]."""
    done = []
    for t in H.mine(brain, status="open"):
        r = t["raw"]
        if r["kind"] != KIND:
            continue
        o = D.order(r["resting"]) if r.get("resting") else None
        if not o or r.get("half") and r["resting"].endswith("-stop"):      # the job died before the stop, or between the half and its new stop
            if not over:
                protect(brain, H, t)
                o = D.order(t["raw"]["resting"])
        r, state = t["raw"], (o or {}).get("status")
        px = None if over else price(H, t["ticker"])
        why = (("stop at the entry price" if r.get("half") else "stop") if state == "filled" else "out before the close" if over
               else "the stop was not accepted" if state in (None, *H.DONE)
               else "second target" if px and px <= r["target2"] else "first target" if px and px <= r["target"] and int(float(t["qty"])) < 2 else "")
        if why:
            t = H.leave(brain, t)
            done.append(("out", H.note(brain, t, reason=why) if t["status"] == "closed" else t))
        elif px and px <= r["target"] and not r.get("half"):
            done.append(("half", halve(brain, H, t)))
    return done


def report(brain, H, rows):
    lines, usd = [], lambda v: f"${float(v):,.2f}"
    for what, t in rows:
        s, r = t["ticker"], t["raw"]
        if what == "half" and r.get("half"):
            lines.append(f"✂️ {s}: half bought back near {usd(r['target'])}, stop moved to the entry {usd(t['entry_price'])}")
        elif what == "in" and t["status"] == "open":
            lines.append(f"🔻 Shorted {s} @ {usd(t['entry_price'])}\nStop {usd(r['stop'])} · targets {usd(r['target'])} and {usd(r['target2'])}")
        elif what == "in" and t["status"] in ("skipped", "unfilled"):
            lines.append(f"⚪ {s} not shorted: {t['reason']}")
        elif t["status"] == "closed":
            sofar = [float(x["pnl"]) for x in H.mine(brain, status="closed", strategy_id=t["strategy_id"])]
            lines.append(f"{'✅' if t['pnl'] > 0 else '❌'} {s} {usd(t['entry_price'])} → {usd(t['exit_price'])} {D.money(t['pnl'])} ({t['pnl_pct']:+.1f}%), {t['reason']}\n"
                         f"So far {sum(p > 0 for p in sofar)} of {len(sofar)} won, {D.money(sum(sofar))}")
    if lines:
        D.tell("🎯 Lorf's short (paper)\n" + "\n".join(lines))


def run(brain, H):
    start = D.now()
    day, s = start.date(), D.session(start.date())
    mine = lambda: [t for t in H.mine(brain, status="open") if t["raw"]["kind"] == KIND]
    if not s or start >= s[1] - pd.Timedelta(minutes=10) and not mine():
        return D.log("nothing to do")
    first, last, flat = s[0] + pd.Timedelta(minutes=15), s[1] - pd.Timedelta(hours=1), s[1] - pd.Timedelta(minutes=10)
    D.wait_until(s[0] + pd.Timedelta(seconds=30))
    H.finish(brain, "", (KIND,))                               # an entry that an interrupted job left half done; manage() gives it its stop
    known, bar, bad = {}, None, 0
    while True:
        now = D.now()
        if now - start > pd.Timedelta(minutes=MINUTES):
            return D.log("the next run takes over")
        rows = []
        try:
            rows += manage(brain, H, now >= flat)
            this = (now - pd.Timedelta(seconds=20)).floor("5min")
            if first <= now < last and this != bar:            # once per finished bar; the settings are read again every time
                plan = brain.state("mine")
                syms = sorted(k for k, since in plan["picks"].items() if since <= str(day)) if plan["on"] and str(day) >= plan["from"] else []
                taken = {t["ticker"] for t in H.mine(brain, strategy_id=plan["id"]) if t["raw"]["day"] == str(day)}
                if new := [k for k in syms if k not in known]:
                    known |= past(new, day)
                syms = [k for k in syms if k in known and k not in taken]
                bars = today(syms, day, this) if syms else {}
                fresh = sum(len(bars[k]) > 0 and this - bars[k].index[-1] <= pd.Timedelta(minutes=9) for k in bars)
                brain.state("mine_last", dict(day=str(day), at=D.iso(D.now()), watched=len(syms), fresh=fresh, taken=len(taken)))
                for k in bars:
                    if sig := look(plan["rule"], bars[k], known[k], this):
                        rows.append(("in", enter(brain, H, plan, day, k, sig)))
                bar = this                                     # only now: a bar that failed is read again
            bad = 0
        except Exception as e:
            bad += 1
            D.log("round failed:", type(e).__name__)
            if bad == 5:                                       # one bad round can be the network; five in a row cannot
                raise
        report(brain, H, [(w, t) for w, t in rows if t])
        if D.now() >= flat and not mine():
            return D.log("day done")
        if D.now() >= s[1] - pd.Timedelta(minutes=3):
            return D.log("the job at the close goes on")
        D.time.sleep(20)


def replay(brain, day):
    """A day that is over (or the day so far), bar by bar the way run() reads it. Only a note in the brain, never a trade."""
    plan, s, out = brain.state("mine"), D.session(day), {}
    syms = sorted(plan["picks"])
    known, bars = past(syms, day), today(syms, day, min(D.now().floor("5min"), s[1]))
    for k in syms:
        if k not in bars or k not in known:
            out[k] = "no prices"
            continue
        d, x = bars[k], dict(bars=len(bars[k]), last=str(bars[k].index[-1]), last_high=known[k][0], swing=round(known[k][1], 4), below=known[k][2])
        for i in range(10, len(d) - 1):
            at = d.index[i] + FIVE
            if s[0] + pd.Timedelta(minutes=15) <= at < s[1] - pd.Timedelta(hours=1) and (sig := look(plan["rule"], d.iloc[:i + 1], known[k], at)):
                x["signal"] = dict(at=str(at), levels=sig)
                x["then"] = [[str(u)[11:16], *map(float, r)] for u, r in zip(d.index[i + 1:], d.iloc[i + 1:].to_numpy())]
                break
        out[k] = x
    brain.state("mine_replay", dict(day=str(day), at=D.iso(D.now()), rows=out))
    D.log("replay done")


def drill(brain, H):
    """Two shares through every kind of exit on the paper account, with the same code as run(). Left out of every count, no messages."""
    plan, out = brain.state("mine"), {}
    s = plan["drill"]
    mine = lambda: [t for t in H.mine(brain, status="open") if t["raw"]["kind"] == KIND]
    if mine() or H.position(s):
        return brain.state("mine_drill", dict(at=D.iso(D.now()), error="something is open, no drill now"))
    # name: (stop, first target, second target) as a share of the price. Targets above the price count as reached at once
    cases = [(f"stop{k}", 1.0002, 0.9, 0.8) for k in range(1, 9)] + [("targets", 1.03, 1.01, 0.8), ("day_end", 1.03, 0.9, 0.8)]
    hit = False
    for name, stop, one, two in cases:                         # the price must rise a hair for the stop: several short tries
        if name.startswith("stop") and hit:
            continue
        px = price(H, s)
        t = enter(brain, H, plan | dict(key="drill", size=px * 2.05, version=0), f"{D.now():%Y-%m-%dT%H%M}{name}", s, (px, px, px * stop, px * one, px * two))
        if t["status"] != "open":
            out[name] = [t["status"], t["reason"]]
            continue
        steps, key, end = [f"in {t['entry_price']}"], t["id"], D.now() + pd.Timedelta(seconds=40)
        again = lambda: next((x for x in H.mine(brain, id=key)), None)
        try:
            steps.append(f"stop {(D.order(t['raw']['resting']) or {}).get('status')}")
            if name == "targets":                              # as if it had been sold higher, so the stop at the entry can rest
                H.note(brain, t, entry_price=round(float(t["entry_price"]) * 1.02, 2))
            while D.now() < end and (t := again())["status"] == "open":
                for what, x in manage(brain, H, name == "day_end"):
                    o = D.order(x["raw"]["resting"]) or {}
                    steps.append(f"{what}: {x['status']} {x['reason']}, stop order {o.get('status')} {o.get('qty')} @ {o.get('stop_price')}")
                    if what == "half":
                        H.note(brain, x, raw=x["raw"] | dict(target2=round(px * 1.01, 2)))
                D.time.sleep(5)
        finally:                                               # whatever happened: nothing stays open
            if (t := again())["status"] == "open":
                t = H.leave(brain, t)
                steps.append("closed by hand")
            H.note(brain, t, status="skipped" if t["status"] == "closed" else t["status"], reason="a drill with two shares, not a trade")
            hit |= any("closed stop," in x for x in steps)
            out[name] = steps + [f"out {t.get('exit_price')}"]
            brain.state("mine_drill", dict(at=D.iso(D.now()), steps=out))
    D.time.sleep(3)
    left = [o["client_order_id"] for o in G.api("GET", "/v2/orders", params=dict(status="open", limit=500)) or [] if o["symbol"] == s]
    brain.state("mine_drill", dict(at=D.iso(D.now()), steps=out, position_left=H.position(s), orders_left=left))
    D.log("drill done")


def main(brain, H, mode):
    plan = brain.state("mine")
    if not plan:
        return D.log("nothing to do")
    if mode == "mine-replay":
        return replay(brain, plan["replay"])
    if mode == "mine-drill":
        return drill(brain, H)
    run(brain, H)
