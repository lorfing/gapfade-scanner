"""Daily bars for symbols under the name they had at the time."""
import sys, json
sys.path.insert(0, "desk")
import pandas as pd, numpy as np
import prices as P
out = {}
for t in open("probe/need.txt").read().split():
    d, s = pd.Timestamp("20" + t[:6]), t[6:]
    end = min(d + pd.Timedelta(days=330), pd.Timestamp("2026-07-01"))
    rec = {}
    for adj in ("all", "raw"):
        try:
            j = P.get("https://data.alpaca.markets/v2/stocks/bars", symbols=s, timeframe="1Day", start=str((d - pd.Timedelta(days=5)).date()), end=str(end.date()),
                      feed="sip", limit=10000, adjustment=adj, asof=str((d + pd.Timedelta(days=30)).date()))
        except Exception as e:
            print("failed", type(e).__name__); j = {}
        rec[adj] = [[b["t"][:10], b["o"], b["h"], b["l"], b["c"], b["v"] * b.get("vw", b["c"])] for b in (j.get("bars") or {}).get(s, [])]
    out[t] = rec
np.savez_compressed("out.npz", j=np.array(json.dumps(out)))
print("packed", len(out), sum(1 for v in out.values() if v["all"]))
