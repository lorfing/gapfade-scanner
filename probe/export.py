"""Pack 5-minute prices of some past days for a study. Nothing after June 2026 is read."""
import sys, time
sys.path.insert(0, "desk")
import numpy as np, pandas as pd
import filings as F, prices as P
t0 = time.time(); p, st = P.Panel.load(), F.Store()
end = int(np.searchsorted(p.dates, pd.Timestamp("2026-07-01"))); c = p.c
med = pd.DataFrame(p.dv[:end]).rolling(60, min_periods=20).median().to_numpy().copy()
med[:, p.is_fund] = np.nan
rk = pd.DataFrame(np.where((p.raw[:end] >= 5) & np.isfinite(c[:end]), -med, np.nan)).rank(axis=1).to_numpy()
r5 = np.full((end, c.shape[1]), np.nan); r5[5:] = c[5:end] / c[:end - 5] - 1
ev = np.nan_to_num(rk, nan=9e9) <= 100; ev &= np.nan_to_num(r5) >= 0.10; ev[-1] = False
T, S = np.nonzero(ev); days = p.dates.strftime("%Y-%m-%d")
print("events", len(T), "days", len(set(T)), flush=True)
own = st.owners([p.syms[j] for j in sorted(set(S))]); o = np.lexsort((st.min, st.cik)); ck, mn = st.cik[o], st.min[o]
utc = lambda d, hm: int(pd.Timestamp(f"{d} {hm}").tz_localize("America/New_York").timestamp() // 60)
def filed(s, t):
    for cik, last in own.get(s, []):
        if days[t] <= last:
            i, j = np.searchsorted(ck, [cik, cik + 1]); a, b = utc(days[t - 5], "16:00"), utc(days[t + 1], "07:00")
            return int(np.searchsorted(mn[i:j], b) > np.searchsorted(mn[i:j], a)) if j > i and mn[i] < a else -1
    return -1
X = np.full((len(T), 144, 5), np.nan, "float32"); M = np.full((end, 144), np.nan, "float32")   # 04:00-16:00: high low close vwap dollars
fl = np.array([filed(p.syms[j], t) for t, j in zip(T, S)], "int8")
bad = 0
for n, t in enumerate(sorted(set(T))):
    d, ix = days[t + 1], {p.syms[S[k]]: k for k in np.flatnonzero(T == t)}
    a = pd.Timestamp(f"{d} 04:00").tz_localize("America/New_York")
    try:
        for s, bs in P.bars(sorted(ix) + ["SPY"], "5Min", a.tz_convert("UTC").isoformat(), (a + pd.Timedelta(hours=11, minutes=59)).tz_convert("UTC").isoformat(), adjustment="raw"):
            for b in bs:
                i = int((pd.Timestamp(b["t"]) - a).total_seconds() // 300)
                if 0 <= i < 144:
                    if s == "SPY": M[t, i] = b["c"]
                    else: X[ix[s], i] = b["h"], b["l"], b["c"], b["vw"], b["v"] * b["vw"]
    except Exception as e:
        bad += 1; print("skipped a day", type(e).__name__, flush=True)
    if n % 200 == 0: print(n, round(time.time() - t0), "s", flush=True)
print("done, days skipped", bad)
np.savez_compressed("out.npz", day=np.array([days[t] for t in T]), sym=np.array([p.syms[j] for j in S]), nxt=np.array([days[t + 1] for t in T]), filed=fl, X=X,
                    M=M[T], prev=np.array([c[t, j] * p.raw[t + 1, j] / c[t + 1, j] for t, j in zip(T, S)]))
