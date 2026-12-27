"""Francesca tries to kill every strategy. One fatal failure and it is dead.
From what is left she builds stronger versions, chosen on the study years only."""
import copy
from statistics import NormalDist

import lab as L
import sharpe

pct = lambda x: "nothing (no trades)" if x is None else f"{x:+.2f}%"


def luck_bar(tries):
    """The more ideas we try, the more look good by luck. This is the t-value a strategy needs when
    `tries` ideas were tried and only a 5% chance of a lucky winner among all of them is accepted."""
    return NormalDist().inv_cdf(1 - 0.05 / max(tries, 1))


def certainty(spec, df, tries):
    """How sure is it? (the sharpe numbers of all, study and check years, the review rows)"""
    n = spec["exit"]["days"]
    old, new = df.date < L.CHECK_FROM, (df.date >= L.CHECK_FROM) & (df.date < L.FINAL_FROM)
    s = dict(all=sharpe.summary(df[old | new], n), study=sharpe.summary(df[old], n), check=sharpe.summary(df[new], n))
    a, c = s["all"], s["check"]
    r = sharpe.weaker(df[old | new], n)
    after = 0.0 if r is None else sharpe.deflated(r, tries)
    a["deflated"] = round(after, 1)
    length = f"{max(5, n)} trading days" if n > 5 else "week"
    show = lambda x: "Under 0.1" if x < 0.1 else "Over 99.9" if x > 99.9 else f"{x:.1f}"
    if c["psr"] is None:
        text = "Too short a record since 2024 to say anything."
    else:
        text = f"{show(c['psr'])}% sure the edge since 2024 is real, 95% is needed. Sharpe ratio {c['sharpe']:.2f} a year."
        if a["need"]:
            text += f" At its usual quality a new record needs about {a['need_trades']:,} trades, or {a['need']} blocks of one {length}, to reach 95%."
    rows = [dict(check_key="psr", title="Sure enough in the years it had not seen? (PSR)", result="pass" if (c["psr"] or 0) >= 95 else "warn", fatal=False,
                 detail=text, numbers=c, sort=50),
            dict(check_key="deflated", title="Still sure after all our tries? (deflated Sharpe)", result="pass" if after >= 95 else "warn", fatal=False,
                 detail=f"{show(a['psr'] or 0)}% sure as the only idea ever tried, {show(after).lower()}% as the best of {tries:,}. "
                        + (f"It would stay above 95% for up to {a['tries_ok']:,} tries." if a["tries_ok"] else "It never reaches 95%, not even alone."),
                 numbers=dict(tries=tries, **a), sort=51)]
    return s, rows


def attack(lab, spec, m, df, tries):
    """Returns the review rows. m = the test result, df = its trades (final exam excluded)."""
    out = []

    def add(key, title, ok, detail, fatal=True, **numbers):
        out.append(dict(check_key=key, title=title, result="pass" if ok else ("fail" if fatal else "warn"), fatal=fatal,
                        detail=detail, numbers=numbers, sort=len(out)))
        return ok

    a, st, ch = m["all"], m["study"], m["check"]
    if not add("enough", "Enough separate days", a["trades"] >= 100 and a["days"] >= 60 and ch["days"] >= 15,
               f"{a['trades']} trades on {a['days']} different days, {ch['days']} of them since 2024", days=a["days"]):
        return out                      # nothing below means anything on a handful of days
    add("makes_money", "Makes money after costs", a["avg"] > 0 and a["avg_day"] > 0,
        f"{pct(a['avg'])} per trade, {pct(a['avg_day'])} per day traded", avg=a["avg"])
    add("beats_market", "Better than just holding the market", a["edge"] > 0 and a["edge_day"] > 0,
        f"{pct(a['edge'])} per trade and {pct(a['edge_day'])} per day traded, compared with the market", edge=a["edge"])
    add("unseen", "Works in years it was not built on", ch["avg"] > 0 and ch["edge_day"] > 0,
        f"{lab.p.dates[L.WARM].year}-2023: {pct(st['avg'])} per trade. Since 2024: {pct(ch['avg'])} per trade, {pct(ch['edge_day'])} per day against the market", study=st["avg"], check=ch["avg"])
    if any(r["fatal"] and r["result"] == "fail" for r in out):
        return out                      # already dead: no need to run the slow attacks

    cost = df.fee.mean()
    add("double_cost", "Survives double costs", a["avg"] - cost > 0, f"{pct(a['avg'] - cost)} per trade if trading costs twice as much")
    cut = max(int(len(df) * 0.01), 1)
    rest = df.sort_values("net").iloc[:-cut].net.mean()
    add("no_lottery", "Not carried by a few lucky trades", rest > 0, f"{pct(rest)} per trade without the best {cut} trades")
    yr = [y for y in L.years(df) if y["n"] >= 5]
    good = sum(y["avg"] > 0 for y in yr)
    add("most_years", "Works in most years", good >= 0.6 * len(yr), f"Made money in {good} of {len(yr)} years")

    # small changes to the numbers must not break it
    near = lab.neighbours(spec) if hasattr(lab, "neighbours") else []        # a chart idea has settings instead of limits
    for i, c in enumerate(spec.get("when", [])) if not near else ():
        if c[0] in L.CALENDAR or not c[2]:
            continue
        for k in (0.8, 1.25):
            s = copy.deepcopy(spec)
            s["when"][i][2] = c[2] * k
            near.append(s)
    near += [dict(copy.deepcopy(spec), dip=round(spec["dip"] * k, 3)) for k in (0.8, 1.25)] if spec.get("dip") else []
    tried, held = len(near), 0
    for s in near:
        r = lab.test(s)[0]["all"]
        held += bool(r["trades"] and r["avg"] > 0 and r["edge"] > 0)
    if tried:
        add("neighbours", "Still works if the numbers change a little", held >= 0.7 * tried, f"{held} of {tried} nearby versions still make money")

    s = dict(copy.deepcopy(spec), delay=1)
    r = lab.test(s)[0]["all"]
    late = "half an hour" if spec.get("clock") else "one candle" if spec.get("chart") else "a few hours" if spec.get("dip") else "a day"
    add("one_day_late", f"Still works {late.replace('a day', 'one day')} late", bool(r["trades"] and r["avg"] > 0), f"{pct(r['avg'])} per trade when entered {late} later", fatal=False)
    if not spec.get("clock") and not (spec.get("universe") or {}).get("symbols"):
        s = copy.deepcopy(spec)
        s["universe"] = dict(s.get("universe") or {}, min_dvol=100e6)
        r = lab.test(s)[0]["all"]
        add("big_stocks", f"Works in the most traded {lab.what}", bool(r["trades"] and r["avg"] > 0), f"{pct(r['avg'])} per trade in {lab.what} trading over $100M a day", fatal=False)
    bar = luck_bar(tries)
    add("luck_floor", "More than chance", a["tstat"] >= 2, f"Strength {a['tstat']:.1f}, pure chance rarely gets past 2", t=a["tstat"])
    add("luck_bar", f"Stands out among {tries} tries", a["tstat"] >= bar,
        f"Strength {a['tstat']:.1f}. After {tries} tries it takes {bar:.1f} to rule out a lucky find", fatal=False, t=a["tstat"], bar=round(bar, 2))
    s, rows = certainty(spec, df, tries)
    for part, numbers in s.items():
        m[part].update(numbers)
    return out + rows


def stronger(lab, spec, m):
    """Try one change at a time on the study years. Returns (best spec or None, how many were tried)."""
    ideas = lab.variants(spec) if hasattr(lab, "variants") else plain(lab, spec)
    base = m["study"]
    best = None
    for note, s in ideas:
        try:
            r = lab.test(s)[0]["study"]
        except AssertionError:
            continue
        if r["days"] < 60 or r["avg"] <= 0 or r["edge"] <= 0:
            continue
        if r["tstat"] > (best[2]["tstat"] if best else (base["tstat"] or 0) + 0.5):
            best = (note, s, r)
    return best, len(ideas)


def plain(lab, spec):
    """The changes she tries on an idea made of daily signals."""
    ideas = []

    def v(note, **ch):
        s = copy.deepcopy(spec)
        add = ch.pop("add", None)
        if add:
            if any(c[0] == add[0] for c in s.get("when", [])):
                return
            s.setdefault("when", []).append(add)
        s.update(ch)
        ideas.append((note, s))

    tide, calm = lab.tide, lab.calm
    v(f"only while {lab.tide_name} is above its 200-day average", add=[f"{tide}.vs_ma200", ">", 0])
    v(f"only while {lab.tide_name} is below its 200-day average", add=[f"{tide}.vs_ma200", "<", 0])
    v("only when the market is calm", add=[f"{tide}.vol20", "<", calm])
    v("only when the market is nervous", add=[f"{tide}.vol20", ">", calm])
    if not (spec.get("universe") or {}).get("symbols") and not spec.get("clock"):
        v(f"only {lab.what} in a long uptrend", add=["vs_ma200", ">", 0])
        v(f"only {lab.what} in a long downtrend", add=["vs_ma200", "<", 0])
        v("only on unusually heavy trading", add=["rvol", ">", 2])
        v("only on normal or light trading", add=["rvol", "<", 1])
        v(f"only {lab.what} trading over $100M a day", universe=dict(min_dvol=100e6))
    d = spec["exit"]["days"]
    for n in () if spec.get("clock") else {2 * d, d // 2} if d > 1 else {3, 5}:
        v(f"held for {n} trading days", exit=dict(spec["exit"], days=n))
    if spec.get("dip"):
        v(f"only deeper falls ({spec['dip'] * 1.33:.1f} normal days)", dip=round(spec["dip"] * 1.33, 2))
    for i, c in enumerate(spec.get("when", [])):
        if c[0] not in L.CALENDAR and c[2]:
            far = (c[2] > 0) == (c[1] in (">", ">="))       # stricter = further out
            s = copy.deepcopy(spec)
            s["when"][i][2] = round(c[2] * (1.5 if far else 0.67), 2)
            ideas.append((f"a stricter limit ({c[0]} {c[1]} {s['when'][i][2]:g})", s))
    return ideas
