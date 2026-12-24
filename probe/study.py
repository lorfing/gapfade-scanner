"""Did jumps with an official filing behind them fade more? Results are written to a file that only leaves encrypted.
A: short from the alert hour to the opening auction (backtest-real.csv, real traded prices), to Jun 2026 only.
B: short from the open to the close, ten years."""
import csv, sys
sys.path.insert(0, "desk")
import numpy as np, pandas as pd
import filings as F, lab as L, prices as P
out = open("result.txt", "w"); say = lambda *a: print(*a, file=out)
p, st = P.Panel.load(), F.Store()
own = st.owners(p.syms)
o = np.lexsort((st.min, st.cik)); cik, mins, kinds = st.cik[o], st.min[o].astype("int64"), st.kind[o]
def look(s, day, hm0, hm1, prev):
    """(filed?, results?, other news?, shelf?, sales in a year) known at hm1; None when the company is unknown"""
    f = lambda d, hm: int(pd.Timestamp(f"{d} {hm}").tz_localize("America/New_York").timestamp() // 60)
    a, b = f(prev if hm0 >= "12" else day, hm0), f(prev if hm1 >= "12" else day, hm1)
    for c, last in own.get(s, []):
        if day <= last:
            i, j = np.searchsorted(cik, [c, c + 1]); m, k = mins[i:j], kinds[i:j]
            if not len(m) or b < m[0]: return None
            w = k[(m > a) & (m <= b)]
            y = k[(m > b - 525600) & (m <= b)]; z = k[(m > b - 3 * 525600) & (m <= b)]
            return dict(filed=len(w) > 0, results=bool((w & F.RESULTS).any()), other=len(w) > 0 and not (w & F.RESULTS).any(),
                        deal=bool((w & (F.DEAL | F.BID)).any()), sale=bool((w & (F.SALE | F.PRIVATE)).any()), shelf=bool((z & F.SHELF).any()), sales=int(((y & F.SALE) > 0).sum()))
    return None
def line(name, d):
    if len(d) < 5: return say(f"{name:38s} n={len(d)}")
    g = d.assign(t=pd.factorize(d.day)[0])
    say(f"{name:38s} n={len(d):5d} days={d.day.nunique():4d} win={100*(d.net>0).mean():4.0f}% avg={d.net.mean():+.2f} med={d.net.median():+.2f} t={L.clustered(d.net.to_numpy(float), pd.factorize(pd.to_datetime(d.day).dt.to_period('W'))[0]):+.1f} no-top5={d.net.sort_values().iloc[:-5].mean():+.2f} | <=2025 {d.net[d.day<'2026'].mean():+.2f} 2026 {d.net[d.day>='2026'].mean():+.2f}")
days = p.dates.strftime("%Y-%m-%d").tolist(); ix = {d: i for i, d in enumerate(days)}
rows = []
for r in csv.DictReader(open("reviews/backtest-real.csv")):
    if r["day"] >= "2026-07-01" or r["day"] not in ix: continue
    prev = days[ix[r["day"]] - 1]
    n = look(r["sym"], r["day"], "16:00", "08:00" if r["session"] == "pre" else "18:00", prev)
    rows.append(dict(day=r["day"], ses=r["session"], gap=float(r["gap_pct"]), net=float(r["net"]), known=n is not None, **(n or {})))
d = pd.DataFrame(rows)
say("A alert to open; rows", len(d), "known", round(d.known.mean(), 3)); d = d[d.known]
for ses in ("pre", "post"):
    e = d[d.ses == ses]; say("==", ses)
    for lo, hi in ((0, 999), (5, 999), (10, 999)):
        x = e[(e.gap >= lo) & (e.gap < hi)]; t = f"gap>={lo} "
        f = lambda c: x[c].astype(bool)
        line(t + "all", x); line(t + "filed", x[f("filed")]); line(t + "nothing filed", x[~f("filed")]); line(t + "results", x[f("results")])
        line(t + "other filing", x[f("other")]); line(t + "deal", x[f("deal")]); line(t + "share sale tonight", x[f("sale")])
        line(t + "shelf", x[f("shelf")]); line(t + "sold shares past year", x[x.sales > 0]); line(t + "never sold, no shelf", x[(x.sales == 0) & ~f("shelf")])
lab = L.Lab(p); F.attach(lab, st)
say("\nB open to close, short, net of costs")
for g in (5, 7.5, 10):
    for name, c in (("all", []), ("filed", [["filing", ">", 0]]), ("nothing filed", [["filing", "=", 0]]), ("results", [["results", ">", 0]]), ("deal", [["deal", ">", 0]])):
        s = dict(side="short", entry="open", exit=dict(at="close", days=0), when=[["gap", ">", g], *c], max_per_day=200)
        m = lab.test(s)[0]; f = lambda k: f"n={m[k]['trades']} win={m[k]['win']} avg={m[k]['avg']} edge={m[k]['edge']} t={m[k]['tstat']}"
        say(f"gap>{g} {name:14s} study {f('study')} | check {f('check')}")
out.close(); print("study done")
import base64, gzip, json, requests
c = {s: int(v) for s, v in requests.get(F.LISTS[-1], timeout=60).json().items()}
c.update({s: k for k, i in st.info.items() for s in i["tickers"]})
json.dump(dict(sorted(c.items())), open("ciks.json", "w"), separators=(",", ":"))
b = base64.b64encode(gzip.compress(open("ciks.json", "rb").read())).decode()
for i in range(0, len(b), 800): print("CIK:" + b[i:i + 800])
