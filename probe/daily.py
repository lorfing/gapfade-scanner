from common import *
k = int(sys.argv[1]); keep = np.flatnonzero(ok.any(0) | p.is_fund)
near = pd.DataFrame(ok[:, keep]).rolling(60, min_periods=1, center=True).max().to_numpy() > 0
near |= p.is_fund[keep]
g = lambda f: np.where(near, getattr(p, f)[:end, keep], np.nan)
c = g("c"); bp = lambda f: np.where(near & np.isfinite(c), np.clip(np.nan_to_num((g(f) / c - 1) * 20000), -32000, 32000), -32768).round().astype("int16")
out = {"c": c.astype("float32")} if k == 0 else dict(o=bp("o"), h=bp("h"), l=bp("l"), dv=np.log(np.maximum(g("dv"), 1)).astype("float16"), raw=np.where(near, g("raw") / c, np.nan).astype("float32").round(4), ok=ok[:, keep])
print(p.c.shape, days[0], days[end - 1], len(keep), near.sum())
if k == 0 and (P.HOME / "intraday.npz").exists():
    z = np.load(P.HOME / "intraday.npz"); e = int(np.searchsorted(z["dates"], "2026-07-01")); print("intraday", z["px"].shape, z["dates"][0])
    out.update(i_dates=z["dates"][:e], i_syms=z["syms"], i_px=z["px"][:e], i_fill=z["fill"][:e])
np.savez_compressed("out.npz", dates=np.array(days[:end]), syms=np.array(p.syms)[keep], fund=p.is_fund[keep], **out)
