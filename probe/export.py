"""Pack daily prices and results dates of the most traded stocks for a study. All months."""
import sys
sys.path.insert(0, "desk")
import numpy as np, pandas as pd
import filings as F, prices as P
p, st = P.Panel.load(), F.Store()
end = int(np.searchsorted(p.dates, pd.Timestamp("2027-01-01")))
print(p.c.shape, p.dates[0], p.dates[end - 1], "filings", len(st.cik), "companies", len(st.info), "missing", len(st.missing()))
med = pd.DataFrame(p.dv[:end]).rolling(60, min_periods=30).median().to_numpy().copy()
med[:, p.is_fund] = np.nan
rank = pd.DataFrame(-med).rank(axis=1).to_numpy()
keep = np.flatnonzero((np.nan_to_num(rank, nan=9999) <= 220).any(0) | p.is_fund)
syms = [p.syms[j] for j in keep]
big = {c for x in st.owners(syms).values() for c, _ in x}
for c in big: st.info[c]["at"] = 0
new = {}
from concurrent.futures import ThreadPoolExecutor
with ThreadPoolExecutor(6) as pool:
    for c, info, rows in pool.map(F.company, sorted(big)):
        if info: new[c] = rows; st.info[c] = info
keep_old = ~np.isin(st.cik, list(new)); add = np.array([(c, m, k) for c, r in new.items() for m, k in r], "int64")
st.cik, st.min, st.kind = (np.concatenate([a[keep_old], add[:, i]]) for i, a in enumerate((st.cik, st.min, st.kind)))
print("refreshed", len(new), "of", len(big), "last filing", pd.Timestamp(int(st.min.max()) * 60, unit="s"), "last price", p.dates[-1])
cut = int(pd.Timestamp("2027-01-01").timestamp() // 60)
own, S, M = st.owners(syms), [], []
res = (st.kind & F.RESULTS) > 0
for k, s in enumerate(syms):
    lo = 0
    for c, last in own[s]:
        hi = cut if last == "9999" else min(cut, int(pd.Timestamp(last).timestamp() // 60) + 1440)
        m = np.sort(st.min[(st.cik == c) & res]); m = m[(m >= lo) & (m < hi)]
        S += [k] * len(m); M += m.tolist(); lo = max(lo, hi)
print("stocks", len(syms), "results", len(M), "stocks with results", len(set(S)))
np.savez_compressed("out.npz", dates=p.dates[:end].values.astype("datetime64[D]"), syms=np.array(syms), fund=p.is_fund[keep], raw=p.raw[:end, keep],
                    rs=np.array(S, "int32"), rm=np.array(M, "int32"), **{f: getattr(p, f)[:end, keep] for f in P.FIELDS})
# log
