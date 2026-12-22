"""Carlo questions whatever survives Francesca, opens the final exam for the few that earned it,
and gives the verdict. He never approves trading: the best verdict is "worth discussing"."""
import lab as L

pct = lambda x: "nothing (no trades)" if x is None else f"{x:+.2f}%"


def critique(lab, row, spec, m, df, reviews, killed):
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
    if any(c[0] == "gap" for c in spec.get("when", [])) and spec["entry"] == "open":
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
    if spec["side"] == "short":
        add("short", "Can it be shorted?", "warn", "Test costs do not include overnight financing or stocks nobody lends out.", 5)
    names = {c[0] for c in spec.get("when", [])}
    twin = [k for k in killed if k["id"] != row.get("parent_id") and (k.get("spec") or {}).get("side") == spec["side"]
            and names and names == {c[0] for c in k["spec"].get("when", [])}]
    if twin:
        add("twin", "Have we killed this before?", "warn", f"Close relative of \"{twin[0]['name']}\", which was killed: {twin[0]['verdict_reason']}", 10)
    for r in reviews:                       # Francesca's non-fatal wounds count too
        if r["result"] == "warn":
            out.append(dict(check_key="f_" + r["check_key"], title=f"Francesca's doubt: {r['title'].lower()}", result="warn", fatal=False,
                            detail=r["detail"], numbers={"cost": 25 if r["check_key"] == "luck_bar" else 10}, sort=len(out)))
    score = max(100 - sum(r["numbers"]["cost"] for r in out), 0)

    lucky = any(r["check_key"] == "luck_bar" and r["result"] == "warn" for r in reviews)
    if score < 60 or lucky:
        worst = max((r for r in out if r["result"] == "warn"), key=lambda r: r["numbers"]["cost"])
        return out, "needs_work", f"Survived the attacks, but: {worst['title']} {worst['detail']}", score, None
    fin = lab.test(spec, final=True)[0]["final"]           # opened once, only for ideas that got this far
    if fin["trades"] < 20 or fin["days"] < 10:
        add("final", "Final exam, July 2026 on", "warn", f"Only {fin['trades']} trades so far, too few to judge.")
        return out, "needs_work", "Passed everything, but the final months have too few trades to judge.", score, fin
    ok = fin["avg"] > 0 and fin["edge"] > 0
    add("final", "Final exam, July 2026 on", "pass" if ok else "fail", f"{fin['trades']} trades, {pct(fin['avg'])} each, {pct(fin['edge'])} against the market.")
    if not ok:
        return out, "killed", f"Failed the final exam: {pct(fin['avg'])} per trade since July 2026.", min(score, 30), fin
    return out, "shortlisted", f"Passed every attack and the final exam ({pct(fin['avg'])} per trade since July 2026). Worth discussing.", score, fin
