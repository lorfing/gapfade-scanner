"""Pack daily prices of a set of stocks for a study. Nothing after June 2026 leaves here."""
import sys, json
sys.path.insert(0, "desk")
import numpy as np, pandas as pd
import filings as F, prices as P, shorts as S
p, st, sh = P.Panel.load(), F.Store(), S.Store()
end = int(np.searchsorted(p.dates, pd.Timestamp("2026-07-01")))
ok = np.isfinite(p.c[:end])
first = np.where(ok.any(0), ok.argmax(0), 10**6)
def gap(j):
    k = np.flatnonzero(ok[:, j])
    return len(k) > 1 and np.diff(k).max() >= 20
keep = np.array([j for j in range(ok.shape[1]) if gap(j)])
syms = [p.syms[j] for j in keep]
own = st.owners(syms)
names = {}
for status in ("inactive", "active"):
    for a in P.get("https://paper-api.alpaca.markets/v2/assets", status=status, asset_class="us_equity"):
        names[a["symbol"]] = a.get("name") or ""
want = set(syms)
meta = dict(own={s: own.get(s, []) for s in syms}, info={str(c): (st.info[c]["name"], st.info[c]["tickers"], st.info[c]["used"]) for s in syms for c, _ in own.get(s, []) if c in st.info},
            names={s: names.get(s, "") for s in syms}, shorts={d: {s: v for s, v in t.items() if s in want} for d, t in sh.files.items() if d < "2026-07-01"})
np.savez_compressed("out.npz", dates=p.dates[:end].values.astype("datetime64[D]"), syms=np.array(syms), fund=p.is_fund[keep], raw=p.raw[:end, keep],
                    meta=np.array(json.dumps(meta)), **{f: getattr(p, f)[:end, keep] for f in P.FIELDS})
print("packed", len(syms), p.dates[-1].date())
