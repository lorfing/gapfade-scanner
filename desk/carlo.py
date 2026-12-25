"""Carlo questions whatever survives Francesca, opens the final exam for the few that earned it,
and gives the verdict. He never approves trading: the best verdict is "worth discussing"."""
import numpy as np
import pandas as pd

import lab as L
import prices as P

AT_OPEN = {"gap", "peer_gap", "star_gap"}     # only known once the opening auction is over
SAMPLE = 60             # recent trades priced again with the real opening minutes

pct = lambda x: "nothing (no trades)" if x is None else f"{x:+.2f}%"


def reality(lab, spec, df, priced):
    """Take trades spread over the last two years and ask Alpaca what was really paid in the first five
    minutes. The official opening price is one single auction, and a signal that picks extreme openings
    picks the openings nobody else got. Returns (trades checked, how much worse per trade, % easy to borrow)."""
    p = lab.p
    d = df[df.date >= L.CHECK_FROM]
    d = d.iloc[np.unique(np.linspace(0, len(d) - 1, min(SAMPLE, len(d))).astype(int))]
    side, worse = 1 if spec["side"] == "long" else -1, []
    if priced:
        for t, g in d.groupby("t"):
            paid = P.opening_minutes(str(p.dates[t].date()), [p.syms[s] for s in g.s])
            for s in g.s:
                official = p.o[t, s] * p.raw[t, s] / p.c[t, s]          # the opening price as people saw it that day
                x = paid.get(p.syms[s])
                if x and official > 0 and abs(x / official - 1) < 0.5:
                    worse.append(side * (x / official - 1) * 100)
    borrow = None
    if spec["side"] == "short":
        easy = P.easy_to_borrow()
        late = [p.syms[s] for s in df.s.tail(SAMPLE)]
        borrow = 100 * sum(s in easy for s in late) / max(len(late), 1)
    return len(worse), float(np.mean(worse)) if worse else 0.0, borrow


def early_signal(lab, spec):
    """An order for the closing auction must go in by 15:50, before the closing price exists. Decide with
    the 15:50 price instead, still get in at the real close, and see what is left. One fund only."""
    p, (fund,) = lab.p, spec["universe"]["symbols"]
    seen = P.by_ten_to_four(fund)
    names = sorted({fund, "SPY"} | {c[0].split(".")[0].upper() for c in spec["when"] if "." in c[0]})
    ix, me = [p.ix[s] for s in names], names.index(fund)
    mv = lab._moves(spec)[:, p.ix[fund]]
    side, n = 1 if spec["side"] == "long" else -1, spec["exit"]["days"]
    bench = lab.bench(spec, lab._moves(spec), "list")
    stop = int(np.searchsorted(p.dates, L.FINAL_FROM)) - n
    rows, free = [], 0
    for t in range(L.WARM + 25, stop):
        now = seen.get(str(p.dates[t].date()))
        if not now or t < free or not np.isfinite(mv[t]):
            continue
        w = slice(t - 275 if t >= 275 else 0, t + 1)
        small = P.Panel(p.dates[w], names, {f: getattr(p, f)[w][:, ix].copy() for f in P.FIELDS}, {})
        small.c[-1, me], small.h[-1, me], small.l[-1, me], small.dv[-1, me] = now
        mini = L.Lab(small)
        ok = True
        for name, op, val in spec["when"]:
            if name in lab.cal:
                x = lab.cal[name][t]
                ok = bool(x in val if op == "in" else L.OPS[op](x, val))
            elif name == "breadth":
                ok = bool(L.OPS[op](lab.market(name)[t], val))
            else:
                col = names.index(name.split(".")[0].upper()) if "." in name else me
                ok = bool(L.OPS[op](mini.feat(name.split(".")[-1])[-1, col], val))
            if not ok:
                break
        if ok:
            net = side * mv[t] - L.FUND_COST
            rows.append((t, p.dates[t], net, net - side * bench[t]))
            free = t + max(n, 1)
    df = pd.DataFrame(rows, columns=["t", "date", "net", "edge"])
    if len(df) < 30:
        return len(df), 0.0, 0.0, 0.0
    return len(df), df.net.mean(), df.edge.mean(), min(L.tstat(df, "net", n), L.tstat(df, "edge", n))


def same_bet(df, others):
    """The name of an already shortlisted strategy that wins and loses on the same days."""
    mine = (df.net * df.w).groupby(df.date).sum()
    for name, o in others:
        both = pd.concat([mine, (o.net * o.w).groupby(o.date).sum()], axis=1).fillna(0)
        if both.corr().iloc[0, 1] > 0.5:
            return name
    return None


def critique(lab, row, spec, m, df, reviews, killed, opened=(), others=()):
    """Returns (review rows, verdict, reason, score, final stats or None)."""
    dead = [r for r in reviews if r["fatal"] and r["result"] == "fail"]
    if dead:
        d = dead[0]
        return [], "killed", f"{d['title']}: no. {d['detail']}.", None, None
    out, a, st, ch = [], m["all"], m["study"], m["check"]

    def add(key, title, result, detail, cost=0):
        out.append(dict(check_key=key, title=title, result=result, fatal=False, detail=detail, numbers={"cost": cost}, sort=len(out)))

    add("reason", "Is there a reason it should work?", "pass" if row.get("why") else "warn",
        row.get("why") or "Nobody has explained why other traders would leave this money on the table.", 0 if row.get("why") else 10)
    if AT_OPEN & {c[0].split(".")[-1] for c in spec.get("when", [])} and spec["entry"] == "open":
        add("fill", "Could we really get this price?", "warn", "The gap is only known at the opening price itself, so a real order fills slightly later and worse.", 10)
    elif spec["entry"] == "close" and spec.get("when") and any(c[0] not in L.CALENDAR for c in spec["when"]):
        add("fill", "Could we really get this price?", "warn", "The signal uses the closing price, so the order goes in minutes before the close on an estimate.", 5)
    else:
        add("fill", "Could we really get this price?", "pass", "Everything it needs is known well before the order goes in.")
    if ch["avg"] < 0.5 * st["avg"]:
        add("fading", "Is it wearing off?", "warn", f"{pct(st['avg'])} per trade before 2024, {pct(ch['avg'])} since.", 15)
    else:
        add("fading", "Is it wearing off?", "pass", f"{pct(st['avg'])} per trade before 2024, {pct(ch['avg'])} since.")
    bad = a["drawdown"] < -2.5 * max(a["per_year"], 0.01)
    add("pain", "How bad does it get?", "warn" if bad else "pass",
        f"Worst losing stretch {abs(a['drawdown']):.0f}% against {a['per_year']:.0f}% in an average year. Worst single trade {pct(a['worst'])}.", 15 if bad else 0)
    yr = [y for y in L.years(df)]
    tot = [y["avg"] * y["n"] for y in yr]
    top = max(tot) / sum(tot) if sum(tot) > 0 else 1
    add("one_year", "Is it all from one year?", "warn" if top > 0.45 else "pass",
        f"The best year ({yr[tot.index(max(tot))]['y']}) brought {top:.0%} of the profit.", 10 if top > 0.45 else 0)
    ruin = a["drawdown"] < -50 or a["worst"] <= -100
    add("ruin", "Could one bad spell wipe us out?", "warn" if ruin else "pass",
        f"The account's worst losing stretch was {abs(a['drawdown']):.0f}%, and the worst single trade {pct(a['worst'])}."
        + (" A short can lose more than was put in." if a["worst"] <= -100 else ""), 25 if ruin else 0)
    names = {c[0] for c in spec.get("when", [])}
    twin = [k for k in killed if k["id"] != row.get("parent_id") and (k.get("spec") or {}).get("side") == spec["side"]
            and (names or spec.get("chart")) and names == {c[0] for c in k["spec"].get("when", [])} and k["spec"].get("chart") == spec.get("chart")]
    if twin:
        add("twin", "Have we killed this before?", "warn", f"Close relative of \"{twin[0]['name']}\", which was killed: {twin[0]['verdict_reason']}", 10)
    for r in reviews:                       # Francesca's non-fatal wounds count too
        if r["result"] == "warn":
            out.append(dict(check_key="f_" + r["check_key"], title=f"{r['title']}? (Francesca's doubt)", result="warn", fatal=False,
                            detail=r["detail"], numbers={"cost": 25 if r["check_key"] == "luck_bar" else 10}, sort=len(out)))
    score = max(100 - sum(r["numbers"]["cost"] for r in out), 0)

    lucky = any(r["check_key"] == "luck_bar" and r["result"] == "warn" for r in reviews)
    if spec.get("market") in ("coins", "charts") and (spec.get("universe") or {}).get("top") != 5:
        add("offered", "Can we trade these coins?", "warn", "Exchanges open to Europeans offer the biggest coins with leverage, not all of these. Check the list before believing this.", 10)
        score = max(100 - sum(r["numbers"]["cost"] for r in out), 0)
    close_call = lucky and a["tstat"] >= 3 and score >= 25       # only luck is left as a doubt: worth knowing if the prices are real
    if (close_call or score >= 60 and not lucky) and not ruin and not spec.get("market") and not (spec.get("universe") or {}).get("symbols") and spec["entry"] in ("open", "close"):
        # only now, because it asks Alpaca for minute prices
        priced = spec["entry"] == "open" and not any(c[0] == "pre_gap" for c in spec["when"])     # those orders get the auction price
        n, slip, borrow = reality(lab, spec, df, priced)
        if priced:
            left, edge = a["avg"] - slip, a["edge"] - slip
            ok = n >= 20 and left > 0 and edge > 0
            add("real_fill", "Still pays at prices we could really get?", "pass" if ok else "warn",
                f"{n} recent trades priced again with the first five minutes of real trading: {abs(slip):.2f}% {'worse' if slip > 0 else 'better'} per trade, which leaves {pct(left)}."
                if n >= 20 else f"Only {n} trades could be priced again with real minutes, too few to trust.", 0 if ok else 45)
        if borrow is not None:
            add("short", "Can it be shorted?", "pass" if borrow >= 70 else "warn",
                f"{borrow:.0f}% of the last {SAMPLE} stocks are easy to borrow at Alpaca today. Overnight financing is not in the costs.", 0 if borrow >= 70 else 45)
        score = max(100 - sum(r["numbers"]["cost"] for r in out), 0)
    needs_close = spec["entry"] == "close" and any(c[0] not in L.CALENDAR for c in spec.get("when", []))
    if score >= 60 and not lucky and not ruin and needs_close:
        syms = (spec.get("universe") or {}).get("symbols") or []
        if len(syms) == 1:
            n, avg, edge, t = early_signal(lab, spec)
            ok = n >= 100 and avg > 0 and edge > 0 and t >= 2
            add("early_signal", "Does it work when we must decide before the close?", "pass" if ok else "warn",
                f"Deciding at 15:50 New York time gives {n} trades, {pct(avg)} each, {pct(edge)} against the market, strength {t:.1f}.", 0 if ok else 45)
        else:
            add("early_signal", "Does it work when we must decide before the close?", "warn", "Not checked yet for a basket of stocks, so it cannot pass.", 45)
    if score >= 60 and not lucky and not ruin:
        twin = same_bet(df, others)
        if twin:
            add("same_bet", "Is it a new bet?", "warn", f"It wins and loses on the same days as \"{twin}\", which is already on the list.", 45)
    score = max(100 - sum(r["numbers"]["cost"] for r in out), 0)
    if score < 60 or lucky or ruin:
        worst = max((r for r in out if r["result"] == "warn"), key=lambda r: r["numbers"]["cost"])
        return out, "needs_work", f"Survived Francesca, but Carlo is not convinced. {worst['title']} {worst['detail']}", score, None
    fin = lab.test(spec, final=True)[0]["final"]           # opened once, only for ideas that got this far
    if fin["trades"] < 20 or fin["days"] < 10:
        add("final", "Final exam, July 2026 on", "warn", f"Only {fin['trades']} trades so far, too few to judge.")
        return out, "needs_work", "Passed everything, but the final months have too few trades to judge.", score, fin
    ok = fin["avg"] > 0 and fin["edge"] > 0
    add("final", "Final exam, July 2026 on", "pass" if ok else "fail", f"{fin['trades']} trades, {pct(fin['avg'])} each, {pct(fin['edge'])} against the market."
        + (" This exam was already opened once, under older test rules." if row["id"] in opened else ""))
    if not ok:
        return out, "killed", f"Failed the final exam: {pct(fin['avg'])} per trade since July 2026.", min(score, 30), fin
    return out, "shortlisted", f"Passed every attack and the final exam ({pct(fin['avg'])} per trade since July 2026). Worth discussing.", score, fin
