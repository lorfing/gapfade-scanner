#!/usr/bin/env python3
"""One shift of Lorf's trading desk: guards, Corto, Gianno's bench, Francesca, Carlo.
Runs in GitHub Actions (desk.yml). Everything found goes to the private brain, not to this public log."""
import os, re, sys, time, traceback
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests

import carlo, corto, filings, francesca, guards, intraday, premarket, prices, sharpe, shorts, study, sweep, words
import lab as L
from brain import Brain

START = time.time()
MAX_MIN = 75            # stop taking new ideas after this; the rest waits for the next shift
DAY_MIN = 100           # minutes a shift for downloading prices within the day, until they are complete
PREMARKET_MIN = 60      # the same for prices before the open
FILINGS_MIN = 40        # minutes a shift for company filings: one long download, then a few minutes
SWEEP_MIN = 25          # minutes a shift for the pattern machine
MAX_GEN = 2             # Francesca may improve a strategy twice, no endless tweaking
now = lambda: datetime.now(timezone.utc).isoformat()
log = lambda *a: print(f"[{(time.time() - START) / 60:5.1f}m]", *a, flush=True)


def step(brain, name, fn, problems):
    """Run one part of the shift. A crash is logged as a mistake and never stops the other parts."""
    try:
        return fn()
    except Exception as e:
        traceback.print_exc()
        problems.append(name)
        brain.mistake(id=f"crash-{name}", agent={"reading": "corto", "oddities": "corto", "twins": "corto"}.get(name, "cappucino" if name.startswith("world") else "gianno"),
                      title=f"The desk's {name} step crashed", what_happened=f"{type(e).__name__}: {str(e)[:300]}",
                      rule="The other steps carry on, and this stays open until the cause is fixed.", status="open")
        return None


def telegram(brain, text=None):
    """Sends only between 9:00 and 22:00 Rome time; anything found at night waits in the brain."""
    wait = brain.state("telegram_waiting") or []
    if text:
        wait.append(text)
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if wait and tok and chat and 9 <= pd.Timestamp.now(tz="Europe/Rome").hour < 22:
        r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", data=dict(chat_id=chat, text="\n\n".join(wait)[:3500]), timeout=20)
        wait = [] if r.ok else wait
    brain.state("telegram_waiting", wait)


def slug(name, taken):
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60].strip("-")
    out, k = s, 2
    while out in taken:
        out, k = f"{s}-{k}", k + 1
    return out


def propose(brain, book, idea, origin="corto", parent=None):
    """Put a new idea in the book, unless exactly the same one was tried before."""
    h = L.spec_hash(idea["spec"])
    if any(r["spec_hash"] == h for r in book.values()):
        return None
    row = dict(id=slug(("world " if idea["spec"].get("market") else "") + idea["name"], book), name=idea["name"][:120], idea=words.describe(idea["spec"]), why=idea.get("why", ""),
               origin=origin, parent_id=parent, research_ids=idea.get("research_ids", []), spec=idea["spec"], spec_hash=h, stage="idea")
    brain.insert("desk_strategies", [row])
    book[row["id"]] = dict(row, verdict=None, verdict_reason="")
    return book[row["id"]]


def judge(brain, lab, book, row, tries, opened="final_opened"):
    """One idea through Gianno, Francesca and Carlo. A shortlisted idea is not announced from here: twice the
    first winners turned out to be flaws in the test (Dec 23), so the daily AI round checks it first."""
    sid, spec = row["id"], row["spec"]
    m, df = lab.test(spec)
    hits = francesca.attack(lab, spec, m, df, tries["n"])
    listed = [(r["name"], lab.test(r["spec"])[1]) for r in book.values() if r.get("verdict") == "shortlisted" and r["id"] != sid]
    dead = [r for r in book.values() if r.get("verdict") == "killed" and r["id"] != sid]
    questions, verdict, reason, score, final = carlo.critique(lab, row, spec, m, df, hits, dead, seen := brain.state(opened) or [], listed)
    if final:
        brain.state(opened, sorted({*seen, sid}))
        m["final"] = final
    brain.insert("desk_tests", [dict(strategy_id=sid, engine=L.ENGINE, data_from=str(lab.p.dates[L.WARM].date()), data_to=str(lab.p.dates[-1].date()),
                                     locked_from=str(L.FINAL_FROM.date()), metrics=m, years=L.years(df), curve=L.curve(df, spec["exit"]["days"]),
                                     sample_trades=lab.show(df))])
    asked = {("francesca", r["check_key"]) for r in hits} | {("carlo", r["check_key"]) for r in questions}
    for r in brain.select("desk_reviews", "agent,check_key,title", [["strategy_id", "eq", sid]]):
        # answers from an earlier test must not stand next to a new verdict
        if (r["agent"], r["check_key"]) not in asked and not r["check_key"].startswith("ai_"):
            old = dict(check_key=r["check_key"], title=r["title"], result="note", fatal=False, detail="Not asked in the latest test.", numbers={}, sort=90)
            (hits if r["agent"] == "francesca" else questions).append(old)
    brain.upsert("desk_reviews", [dict(r, strategy_id=sid, agent=a) for a, rows in (("francesca", hits), ("carlo", questions)) for r in rows],
                 on_conflict="strategy_id,agent,check_key")
    a = m["all"]
    upd = dict(stage="judged", verdict=verdict, verdict_by="francesca" if any(r["fatal"] and r["result"] == "fail" for r in hits) else "carlo",
               verdict_reason=reason, score=score, spec_hash=L.spec_hash(spec), idea=row["idea"] or words.describe(spec),
               summary={k: a[k] for k in ("trades", "win", "avg", "edge", "tstat")}, error=None, updated_at=now())
    brain.update("desk_strategies", upd, [["id", "eq", sid]])
    row.update(upd)
    who = upd["verdict_by"]
    title = {"killed": "Killed", "needs_work": "Not convinced by", "shortlisted": "Worth discussing"}[verdict]
    brain.event("gianno", f"Tested {row['name']}", f"{a['trades']:,} trades, {carlo.pct(a['avg'])} each after costs", strategy_id=sid)
    brain.event(who, f"{title}: {row['name']}", reason, "good" if verdict == "shortlisted" else "info", sid)
    return m


def rescore(brain, lab, book, tries):
    """Ideas judged before a new measure existed get its numbers too. Their verdict stays, and the final exam stays shut."""
    for sid, row in book.items():
        if row.get("verdict") not in ("needs_work", "shortlisted"):
            continue
        last = brain.select("desk_tests", "id,metrics", [["strategy_id", "eq", sid]], order=["id", "desc"])[:1]
        if not last or last[0]["metrics"].get("all", {}).get("sure") == sharpe.VERSION:
            continue
        try:
            df = lab.test(row["spec"])[1]
        except (AssertionError, KeyError, L.NotReady):          # its data is not loaded in this shift
            continue
        s, rows = francesca.certainty(row["spec"], df, tries["n"])
        m = last[0]["metrics"]
        brain.update("desk_tests", dict(metrics=dict(m, **{k: dict(m.get(k) or {}, **v) for k, v in s.items()})), [["id", "eq", last[0]["id"]]])
        brain.upsert("desk_reviews", [dict(r, strategy_id=sid, agent="francesca") for r in rows], on_conflict="strategy_id,agent,check_key")


def generation(book, row):
    n = 0
    while row and row.get("parent_id"):
        row, n = book.get(row["parent_id"]), n + 1
    return n


def work_through(brain, lab, book, tries, count="tries", opened="final_opened"):
    queue = [r for r in book.values() if r["stage"] == "idea"]
    done = 0
    while queue and (time.time() - START) / 60 < MAX_MIN:
        row = queue.pop(0)
        if not row["spec"] or "side" not in row["spec"]:
            brain.update("desk_strategies", dict(stage="needs_data", updated_at=now()), [["id", "eq", row["id"]]])
            continue
        tries["n"] += 1
        try:
            m = judge(brain, lab, book, row, tries, opened)
            done += 1
            if row["verdict"] != "shortlisted" and generation(book, row) < MAX_GEN and m["study"]["trades"] and m["study"]["avg"] > -0.15:
                best, n = francesca.stronger(lab, row["spec"], m)
                tries["n"] += n
                if best:
                    kid = propose(brain, book, dict(name=f"{row['name']}, {best[0]}", spec=best[1], why=row["why"], research_ids=row["research_ids"]),
                                  "francesca", row["id"])
                    if kid:
                        brain.event("francesca", f"Built a stronger version of {row['name']}", f"Now {best[0]}", strategy_id=kid["id"])
                        queue.insert(0, kid)
        except L.NotReady:
            continue                                       # stays an idea, a later shift will have the prices
        except (AssertionError, ValueError) as e:          # the spec itself is wrong: park it with the reason
            brain.update("desk_strategies", dict(stage="needs_data", error=str(e)[:300], updated_at=now()), [["id", "eq", row["id"]]])
        brain.state(count, tries)
        log(f"idea {done} judged, {len(queue)} waiting")
    return done


def patterns(brain, lab, book, tries, machine=sweep.DAILY, key="sweep", count="tries", who="gianno", minutes=SWEEP_MIN):
    """Gianno's pattern machine: a new batch every shift, and the strongest go into the book."""
    st = brain.state(key) or {}
    if st.get("grid") != machine.name:
        st = dict(grid=machine.name, at=0, tried=0, strong=0, sent=0, waiting=[])
    total = 2 * len(machine.grid())
    if 2 * st["at"] >= total and not st["waiting"]:
        return
    base, n0 = dict(st), tries["n"]

    def save(at, tried, found):
        tries["n"] = n0 + tried                             # every pattern counts, or luck would sneak in
        brain.state(count, tries)
        st.update(at=at, tried=base["tried"] + tried, total=total, strong=base["strong"] + len(found),
                  waiting=sorted(base["waiting"] + [[round(t, 2), s] for t, s in found], key=lambda x: -x[0])[:60])
        brain.state(key, st)
        log(f"patterns: {st['tried']} of {total}")
    _, tried, found = sweep.batch(lab, st["at"], minutes, save, machine)
    taken = [sweep.family(r["spec"]) for r in book.values() if "side" in r["spec"]]
    specs, left = sweep.pick(lab, st["waiting"], taken)
    sent = 0
    for s in specs:
        sent += bool(propose(brain, book, dict(name=sweep.name_of(s), spec=s), origin=who))
    st.update(waiting=left, sent=st["sent"] + sent)
    brain.state(key, st)
    if tried or sent:
        brain.event(who, f"Tried {tried:,} new patterns{machine.what}", f"{len(found)} looked strong in the years before 2024, {sent} go on to the full test")


def needs_filings(plan):
    return any(c[0] in L.FILED for g in plan["groups"] for row in g["core"] + [g.get("extra", [])] for c in row)


def main():
    brain, problems = Brain(), []
    before = brain.state("engine") or {}
    brain.state("engine", dict(before, running=True, started_at=now()))
    brain.rpc("desk_refresh_agents")

    def keys():
        row, acc = guards.keys()
        brain.rpc("desk_record_checks", rows=[row])
        if acc:
            brain.state("account", {k: float(acc[k]) for k in ("equity", "cash", "last_equity")} | dict(as_of=now()))
        return row["status"] == "pass"
    keys_ok = step(brain, "keys", keys, problems)
    if keys_ok:
        step(brain, "closes", lambda: brain.rpc("desk_record_checks", rows=[guards.closes()]), problems)
        step(brain, "fills", lambda: brain.rpc("desk_record_checks", rows=[guards.fills()]), problems)
    log("guards done")

    def progress(text):
        log(text)
        brain.state("progress", dict(text=text, at=now()))

    def reading():
        new, health = corto.read(brain)
        brain.state("sources", health)
        log("sources:", health)
        good = [x for x in new if x["score"] >= 40]
        if new:
            brain.event("corto", f"Read {len(new)} new papers and articles", f"{len(good)} look useful for us" if good else "Nothing useful for us this time")
    step(brain, "reading", reading, problems)
    step(brain, "rating", lambda: corto.rerate(brain), problems)

    p = step(brain, "prices", lambda: prices.panel(progress), problems) if keys_ok else None
    done, tries = 0, brain.state("tries") or dict(n=0)
    if p is not None:
        rows = guards.bench(p)
        brain.rpc("desk_record_checks", rows=rows)
        log(f"prices: {len(p.dates)} days, {len(p.syms)} stocks, {p.meta['delisted']} delisted, {p.meta['cleaned']} broken prices removed")
        if all(r["status"] == "pass" for r in rows):       # a broken bench must never judge anything
            lab = L.Lab(p)
            book = {r["id"]: r for r in brain.select("desk_strategies", order=["created_at", "asc"]) if not r["spec"].get("market")}     # the others are Cappucino's
            for r in book.values():
                if not r["spec_hash"] and "side" in r["spec"]:     # ideas written by hand or by the AI round
                    try:
                        r["spec_hash"] = L.spec_hash(r["spec"])
                    except (KeyError, TypeError):
                        pass

            def odd():
                last = brain.state("oddities") or {}
                if last.get("at", "") > (datetime.now(timezone.utc) - timedelta(days=20)).isoformat():
                    return
                rows, ideas, looked = corto.oddities(lab)
                brain.upsert("desk_research", rows)
                sent = sum(bool(propose(brain, book, i)) for i in ideas)
                if not last:
                    tries["n"] += looked           # every look counts as a try, or luck would sneak in
                brain.state("oddities", dict(at=now(), looked=looked, found=len(rows)))
                brain.event("corto", f"Found {len(rows)} oddities in the market data", f"{sent} are big enough to test")
            step(brain, "oddities", odd, problems)

            def similar():
                rows = corto.twins(lab)
                known = {r["id"] for r in brain.select("desk_research", "id", [["kind", "eq", "similarity"]])}
                brain.upsert("desk_research", rows, ignore=True)
                if rows[0]["id"] not in known:
                    brain.event("corto", rows[0]["title"], rows[0]["summary"])
            step(brain, "twins", similar, problems)
            log("research done")
            step(brain, "patterns", lambda: patterns(brain, lab, book, tries), problems)

            def within_day():
                st = intraday.store(lab, DAY_MIN, progress)
                if st is not None:
                    lab.day = intraday.Day(lab, st)
                    brain.rpc("desk_record_checks", rows=[guards.minutes(lab)])
                    patterns(brain, lab, book, tries, sweep.WITHIN_DAY, "sweep_day")
            step(brain, "within day", within_day, problems)

            def official():
                st = filings.Store()
                if st.update(p.syms, FILINGS_MIN, progress):
                    filings.attach(lab, st)
            step(brain, "filings", official, problems)

            def focused():
                plan = (brain.state("focus") or {}).get("plan")
                if plan and not (needs_filings(plan) and "filing" not in lab._f):
                    patterns(brain, lab, book, tries, sweep.focus(plan), "sweep_focus")
            step(brain, "focus", focused, problems)

            def before_open(minutes):
                st = premarket.Store()
                if st.update(lab, minutes, progress):
                    premarket.attach(lab, st)
            step(brain, "premarket", lambda: before_open(2), problems)          # enough for the newest day

            def shorted():
                st = shorts.Store()
                st.update(p.syms, str(p.dates[-1].date()), progress)
                shorts.attach(lab, st)
            step(brain, "short interest", shorted, problems)
            if "pre_gap" in lab._f:
                step(brain, "study", lambda: study.run(brain, lab, progress), problems)
            done = step(brain, "testing", lambda: work_through(brain, lab, book, tries), problems) or 0
            step(brain, "rescore", lambda: rescore(brain, lab, book, tries), problems)
            if "pre_gap" not in lab._f:
                step(brain, "premarket", lambda: before_open(PREMARKET_MIN), problems)       # the first download, last because it takes an hour
        else:
            problems.append("bench")
    # Gianno's paper shorts all belong to the overnight gap strategy, the only one he trades
    step(brain, "trade links", lambda: brain.update("desk_trades", dict(strategy_id="overnight-gap-short"), [["strategy_id", "is", None]]), problems)
    step(brain, "telegram", lambda: telegram(brain), problems)
    brain.state("engine", dict(running=False, started_at=datetime.fromtimestamp(START, timezone.utc).isoformat(), finished_at=now(),
                               tested=done, tries=tries["n"], problems=problems, prices_to=str(p.dates[-1].date()) if p is not None else before.get("prices_to")))
    brain.rpc("desk_refresh_agents")
    log(f"shift over: {done} ideas judged, problems: {problems or 'none'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
