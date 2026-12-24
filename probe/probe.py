"""Build the filings store and print its shape only."""
import collections, sys, time
sys.path.insert(0, "desk")
import numpy as np, pandas as pd
import filings as F, lab as L, prices as P
t0 = time.time()
p = P.Panel.load(); st = F.Store()
done = st.update(p.syms, 50, lambda *a: print(f"{time.time()-t0:.0f}s", *a, flush=True))
print("complete", done, "rows", len(st.cik), "companies", len(st.info))
t = pd.to_datetime(st.min.astype("int64") * 60, unit="s", utc=True).tz_convert("America/New_York")
res = (st.kind & F.RESULTS) > 0
for y in (2016, 2018, 2020, 2022, 2024, 2026):
    m = res & (t.year == y); print(y, m.sum(), dict(sorted(collections.Counter(t[m].hour).items())))
l = L.Lab(p); F.attach(l, st)
ok = np.vstack([np.zeros((1, len(p.syms)), bool), l.eligible(L.MIN_DVOL)[:-1]]); ok[:L.WARM] = False
yr = p.dates.year
for y in range(2017, 2027):
    m = ok & (yr == y)[:, None]; g = m & (np.nan_to_num(l.feat("gap")) >= 5)
    print(y, "known", round(l.filed[m].mean(), 3), "gappers", g.sum(), "known", round(l.filed[g].mean(), 3), "filed", round(float(np.nanmean(l._f["filing"][g])), 3), "results", round(float(np.nanmean(l._f["results"][g])), 3), "| normal days filed", round(float(np.nanmean(l._f["filing"][m])), 3), "star>=5", int((g & (l._f["star_gap"] >= 5)).sum()), "sale/shelf", round(float(np.nanmean(l._f["sales1y"][g] > 0)), 3), round(float(np.nanmean(l._f["shelf"][g])), 3))
for s in ("MRNA", "PANW", "META", "TWTR", "ATVI", "ANT", "SPLK", "FB"):
    print(s, st.owners([s])[s])
# run 2
