from common import *
a, b = sys.argv[1:3]; T = [t for t in range(21, end) if a <= days[t] < b]
if TEST: T = T[5:8]
R, X, sy, dy = [], [], [], []; bad = []; near = np.zeros(end, "int32")
for n, t in enumerate(T):
    d, js = days[t], np.flatnonzero(ok[t - 1] & np.isfinite(p.c[t]) & np.isfinite(p.c[t - 1])); by = {p.syms[j]: j for j in js}; S = sorted(by)
    try:
        last = {}
        for i in range(0, len(S), 1000):
            for s, bs in bars(S[i:i + 1000], "30Min", d, "04:00", d, "08:59"):
                x = last.get(s, (0, 0)); last[s] = (bs[-1]["c"], x[1] + sum(q["v"] * q["vw"] for q in bs))
        # last close in today's prices (splits, dividends)
        prev = {s: p.c[t - 1, by[s]] * p.raw[t, by[s]] / p.c[t, by[s]] for s in last}
        c3 = sorted(s for s, (x, u) in last.items() if u >= 50000 and x / prev[s] >= 1.03 and x / prev[s] < 6)
        near[t] = len(last)
        got = {}
        for i in range(0, len(c3), 400):
            for s, bs in bars(c3[i:i + 400] + (["SPY"] if i == 0 else []), "5Min", d, "04:00", d, "15:59"): got.setdefault(s, []).extend(bs)
        for s, bs in got.items():
            pv = prev[s] if s != "SPY" else p.c[t - 1, p.ix[s]] * p.raw[t, p.ix[s]] / p.c[t, p.ix[s]]
            m = (clock([q["t"] for q in bs])[1] - 240) // 5; x = np.full((144, 5), np.nan, "float32"); w = (m >= 0) & (m < 144)
            x[m[w]] = np.array([(q["h"] / pv, q["l"] / pv, q["c"] / pv, q["vw"] / pv, np.log(max(q["v"] * q["vw"], 1))) for q in bs], "float32")[w]
            sy.append(s); dy.append(t); R.append((pv, p.o[t, by[s] if s != "SPY" else p.ix[s]] * p.raw[t, by[s] if s != "SPY" else p.ix[s]] / p.c[t, by[s] if s != "SPY" else p.ix[s]])); X.append(x)
    except Exception as e:
        bad.append(t); print("skipped", type(e).__name__, str(e)[:80].split("?")[0], flush=True)
    if n % 100 == 0: print(n, len(T), len(S), len(X), round(time.time() - t0), "s", flush=True)
X = np.array(X); q = X[..., :4]
jj = np.array([p.ix[s] for s in sy]); tt = np.array(dy)
np.savez_compressed("out.npz", vol=vol[tt - 1, jj], r20=p.c[tt - 1, jj] / p.c[tt - 21, jj] - 1, ppx=p.raw[tt - 1, jj], days=np.array(days[:end]), t=np.array(dy, "int32"), sym=np.array(sy), prev=np.array(R)[:, 0].astype("float32"), open=np.array(R)[:, 1].astype("float32"), bad=np.array(bad), seen=near,
    P=np.where(np.isfinite(q), np.clip((q - 1) * 10000, -9999, 32000), -32768).round().astype("int16"), usd=np.nan_to_num(X[..., 4]).astype("float16"))
print("rows", len(X), "skipped", len(bad))
