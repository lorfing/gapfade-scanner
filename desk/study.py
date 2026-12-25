"""A closer look at one idea: every trade of its test with what was known before it, and how the day went.
Which idea, and what to write down, is a plan in the brain (`desk_state` key `study`); the trades go back to the brain
(`study_1`, `study_2`, ...) and never into the public log. It judges nothing and never sees the final exam."""
import pandas as pd

import lab as L
import prices as P

CHUNK = 1500                       # trades per row in the brain
MARKS = (5, 15, 30, 60, 120, 180, 240, 300, 360, 385)      # minutes after the open


def known(lab, name, t, s):
    """A signal as it stood right before an opening order on days t."""
    if name in lab.cal:
        return lab.cal[name][t]
    now = name.split(".")[-1] in L.NOW
    x = lab.market(name)[t - (not now)] if name == "breadth" or "." in name else lab.feat(name)[t - (not now), s]
    return x


def path(day, symbols):
    """{symbol: [[price, highest so far], ...]} at MARKS, from 5-minute prices as people saw them that day."""
    st = pd.Timestamp(f"{day} 09:30").tz_localize("America/New_York")
    got = {}
    for s, bs in P.bars(symbols, "5Min", st.tz_convert("UTC").isoformat(), (st + pd.Timedelta(minutes=389)).tz_convert("UTC").isoformat(), adjustment="raw"):
        got.setdefault(s, []).extend(bs)
    out = {}
    for s, bs in got.items():
        ends = [((pd.Timestamp(b["t"]) - st).total_seconds() / 60 + 5, b) for b in bs]
        out[s] = []
        for m in MARKS:
            seen = [b for e, b in ends if e <= m]
            out[s].append([seen[-1]["c"], max(b["h"] for b in seen)] if seen else None)
    return out


def trades(lab, spec, signals):
    """One dict per trade of an idea that opens and closes the same day."""
    assert spec["entry"] == "open" and spec["exit"] == dict(at="close", days=0), "only for trades from the open to the close"
    p, df = lab.p, lab.trades(spec)
    t, s = df.t.to_numpy(), df.s.to_numpy()
    raw = p.raw[t, s] / p.c[t, s]                                       # prices as people saw them that day
    x = pd.DataFrame(dict(day=[str(d.date()) for d in df.date], ticker=[p.syms[i] for i in s], gross=df.gross, cost=df.cost, bench=df.bench,
                          open=p.o[t, s] * raw, up=(p.h[t, s] / p.o[t, s] - 1) * 100, down=(p.l[t, s] / p.o[t, s] - 1) * 100))
    for k in (1, 5):                                                    # what came after the close, only inside the open years
        later = t + k
        ok = (later < len(p.dates)) & (p.dates[pd.Series(later).clip(upper=len(p.dates) - 1)] < L.FINAL_FROM)
        x[f"next{k}"] = pd.Series((lab.last_close[later.clip(max=len(p.dates) - 1), s] / p.c[t, s] - 1) * 100).where(ok)
    for n in signals:
        x[n] = known(lab, n, t, s)
    return x


def run(brain, lab, log=print):
    plan = brain.state("study")
    if not plan or plan.get("done"):
        return
    x = trades(lab, plan["spec"], plan["signals"])
    if plan.get("path"):
        keys = trades(lab, plan["path"], [])
        want = set(zip(keys.day, keys.ticker))
        ways = {}
        days = keys.groupby("day").ticker.apply(list)
        for i, (day, syms) in enumerate(days.items()):
            ways.update({(day, s): v for s, v in path(day, syms).items()})
            if i % 200 == 199:
                log(f"study: {i + 1} of {len(days)} days")
        x["core"] = [k in want for k in zip(x.day, x.ticker)]
        x["path"] = [ways.get(k) for k in zip(x.day, x.ticker)]
    rows = [{k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items() if v is not None and v == v}
            for r in x.astype(object).to_dict("records")]
    parts = [rows[i:i + CHUNK] for i in range(0, len(rows), CHUNK)]
    for i, r in enumerate(parts, 1):
        brain.state(f"study_{i}", r)
    brain.state("study", dict(plan, done=True, parts=len(parts), trades=len(rows)))
    log("study done")
