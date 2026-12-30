from common import *
yr = p.dates[:end].year.to_numpy(); O, C, U, M = [], [], [], []
for y in range(2016, 2027):
    base = y - 1 if y > 2016 else 2016
    w = yr == base; dv = np.where(np.isfinite(p.c[:end][w]).sum(0) > 100, np.nan_to_num(p.dv[:end][w]).mean(0), 0); dv[p.is_fund] = 0
    S = sorted(np.array(p.syms)[np.argsort(-dv)[:200]].tolist() + ["SPY", "QQQ", "IWM"]); D = [d for d, q in zip(days, yr) if q == y]; ix = {d: i for i, d in enumerate(D)}
    if TEST: S, D = S[:8], D[:5]
    A = np.full((3, len(D), len(S), 13), np.nan, "float32")
    for i in range(0, len(S), 8):
        got = {}
        for s, bs in bars(S[i:i + 8], "30Min", D[0], "09:30", D[-1], "15:59"): got.setdefault(s, []).extend(bs)
        for s, bs in got.items():
            dd, m = clock([q["t"] for q in bs]); j = S.index(s)
            for q, d, k in zip(bs, dd, m):
                if 570 <= k < 960 and d in ix: A[:, ix[d], j, (k - 570) // 30] = q["o"], q["c"], q["v"] * q["vw"]
    O.append(A[0]); C.append(A[1]); U.append(A[2]); M.append((D, S)); print(y, len(S), len(D), np.isfinite(A[0]).mean().round(3), round(time.time() - t0), "s", flush=True)
out = {}
for y, o, c, u, (D, S) in zip(range(2016, 2027), O, C, U, M):
    out |= {f"o{y}": o, f"r{y}": np.where(np.isfinite(o), np.clip(np.nan_to_num(c / o - 1) * 50000, -32000, 32000), -32768).round().astype("int16"), f"u{y}": np.log(np.maximum(np.nan_to_num(u), 1)).astype("float16"), f"d{y}": np.array(D), f"s{y}": np.array(S)}
np.savez_compressed("out.npz", **out)
