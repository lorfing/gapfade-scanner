import sys, time, pickle; sys.path.insert(0, "desk")
import requests
import prices as P, world as W
out = {}
for s in ("QQQ", "GLD", "SLV", "USO", "SPY", "TLT", "UUP", "SMH"):
    try:
        out[s, "5m"] = [(b["t"], b["o"], b["h"], b["l"], b["c"], b["v"], b["vw"]) for _, bs in P.bars([s], "5Min", "2016-01-01", adjustment="split") for b in bs]
        print("ok", flush=True)
    except Exception as e:
        print("failed", type(e).__name__, flush=True)
for s in ("QQQ", "GLD", "SLV", "USO", "BNO", "SPY", "TLT", "UUP", "SMH", "GC=F", "SI=F", "CL=F", "BZ=F", "NQ=F", "ES=F", "^VIX", "^VIX3M", "^VXN", "^GVZ", "^OVX", "^IRX", "^TNX", "DX-Y.NYB", "^NDX", "TIP", "GDX", "XLE", "HYG"):
    try:
        out[s, "1d"] = W.yahoo(s)
    except Exception as e:
        print("failed", type(e).__name__)
    time.sleep(0.4)
for s in ("GC=F", "SI=F", "CL=F", "NQ=F"):
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{s}", headers=W.UA, timeout=40, params=dict(range="730d", interval="60m", includePrePost="true"))
    out[s, "1h"] = r.json() if r.ok else None
pickle.dump(out, open("x.pkl", "wb"), protocol=5)
