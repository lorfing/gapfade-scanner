"""Ideas followed on paper: every shift notes each new signal of the chosen ideas, and later how it ended. No order is ever sent.
A backtest can be lucky, days that had not happened yet cannot. So what is noted once never changes: not the entry price, not the result.
Which ideas, and from which day, is a plan in the brain (`paper_plan`); the notes go to `paper_world`, never to the public log."""
from datetime import datetime, timezone

import numpy as np
import pandas as pd

import words

now = lambda: datetime.now(timezone.utc).isoformat(timespec="minutes")


def signals(lab, spec, start):
    """Trades that started on or after `start`, by the bench's own rules: one position per market at a time, same prices, same costs.
    The ones still running have no `out`; `move` is where they stand at the last close, before costs."""
    p, n, side = lab.p, spec["exit"]["days"], 1 if spec["side"] == "long" else -1
    sig, price, out = lab._signal(spec)[0], lab.entry_price(spec), p.o if spec["exit"]["at"] == "open" else p.c
    found = []
    for name in spec["universe"]["symbols"]:
        s, free = p.ix[name], 0
        for t in range(int(np.searchsorted(p.dates, pd.Timestamp(start))), len(p.dates)):
            if t < free or not sig[t, s] or not np.isfinite(price[t, s]):
                continue
            free, end = t + max(n, 1), t + n
            x = dict(what=name, day=str(p.dates[t].date()), price=round(float(price[t, s]), 4))
            done = end < len(p.dates)
            last = float(out[end, s] if done else lab.last_close[-1, s])
            if done and not np.isfinite(last):
                last = float(lab.last_close[end, s])
            x["move"] = side * (last / float(price[t, s]) - 1) * 100
            if done:
                d, m = np.array([t]), np.array([s])
                cost = float(np.ravel(lab.paid(spec, d, m))[0] + np.ravel(lab.interest(spec, d, m))[0])
                x.update(out=str(p.dates[end].date()), exit=round(last, 4), net=round(x["move"] - cost, 3))
            x["move"] = round(x["move"], 3)
            found.append(x)
    return sorted(found, key=lambda x: x["day"])


def merge(old, new, at, side=1):
    """What was noted stays. A running trade only gains its end, worked out from the entry price noted first."""
    known = {(x["what"], x["day"]): dict(x) for x in old}
    for x in new:
        k = (x["what"], x["day"])
        was = known.get(k)
        if was is None:
            known[k] = dict(x, noted=at)
        elif "out" not in was:
            last = x["price"] * (1 + side * x["move"] / 100)
            move = round(side * (last / was["price"] - 1) * 100, 3)
            known[k] = dict(x, price=was["price"], move=move, noted=was["noted"])
            if "net" in x:
                known[k]["net"] = round(x["net"] + move - x["move"], 3)
    return sorted(known.values(), key=lambda x: (x["day"], x["what"]))


def follow(brain, labs):
    plan = brain.state("paper_plan")
    if not plan:
        return
    before = {x["id"]: x for x in (brain.state("paper_world") or {}).get("leads", [])}
    rows = {r["id"]: r for r in brain.select("desk_strategies", "id,name,idea,spec") if r["id"] in plan["ids"]}
    leads = []
    for i in plan["ids"]:
        r, was = rows.get(i), before.get(i, dict(trades=[]))
        if not r or r["spec"].get("market") not in labs:           # its prices failed today: keep the notes as they are
            leads += [was] if "id" in was else []
            continue
        got = merge(was["trades"], signals(labs[r["spec"]["market"]], r["spec"], plan["from"]), now(), 1 if r["spec"]["side"] == "long" else -1)
        old = {(x["what"], x["day"]): x for x in was["trades"]}
        for x in got:
            o, verb = old.get((x["what"], x["day"])), "Bought" if r["spec"]["side"] == "long" else "Shorted"
            what = words.NAMES.get(x["what"], x["what"])
            if o is None:
                brain.event("cappucino", f"On paper: {verb.lower()} {what}", r["name"], strategy_id=i, dedupe=f"paper|{i}|{x['what']}|{x['day']}|in")
            if "out" in x and not (o and "out" in o):
                brain.event("cappucino", f"On paper: {x['net']:+.2f}% on {what}", r["name"], "good" if x["net"] > 0 else "info", i, f"paper|{i}|{x['what']}|{x['day']}|out")
        leads.append(dict(id=i, name=r["name"], idea=r["idea"], side=r["spec"]["side"], trades=got))
    brain.state("paper_world", {"from": plan["from"], "updated": now(), "leads": leads})


def selftest():
    a = dict(what="X", day="2027-01-04", price=100.0, move=1.0)
    end = dict(out="2027-01-05", exit=102.0, net=1.9)
    first = merge([], [a], "t1")
    assert first == [dict(a, noted="t1")], "a new signal is not noted"
    done = merge(first, [dict(a, move=2.0, **end)], "t2")
    assert done == [dict(a, move=2.0, noted="t1", **end)], "a result is not added to the note"
    fixed = merge(first, [dict(a, price=101.0, move=round((102 / 101 - 1) * 100, 3), out="2027-01-05", exit=102.0, net=0.89)], "t2")[0]
    assert fixed["price"] == 100.0 and abs(fixed["move"] - 2) < 0.01 and abs(fixed["net"] - 1.9) < 0.01, "a corrected price moved the entry"
    assert merge(done, [dict(a, price=90.0, move=-9.0, out="2027-01-05", exit=80.0, net=-9.1)], "t3") == done, "a finished note was changed"
    assert merge(done, [], "t4") == done, "a note was lost"
    return "The paper notes stay as they were written"


if __name__ == "__main__":
    print(selftest())
