"""Downloads 1-minute prices for the bitcoin / MSTR / HOOD study. Stops at 30 June 2026: later months stay locked.
Uses the desk's polite Alpaca client (45 requests a minute, pauses while Alfredo scans and around the bell)."""
import io, os, sys, time, zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "desk"))
import prices as P

OUT = Path("out"); OUT.mkdir(exist_ok=True)
END = "2026-07-01T00:00:00Z"
log = lambda *a: print(*a, flush=True)


def bitcoin():
    parts = []
    for m in pd.period_range("2020-08", "2026-06", freq="M"):
        url = f"https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1m/BTCUSDT-1m-{m}.zip"
        for k in range(5):
            r = requests.get(url, timeout=60)
            if r.ok:
                break
            time.sleep(5)
        r.raise_for_status()
        z = zipfile.ZipFile(io.BytesIO(r.content))
        d = pd.read_csv(z.open(z.namelist()[0]), header=None, usecols=[0, 1, 2, 3, 4, 5], names=list("tohlcv"))
        d = d[pd.to_numeric(d.t, errors="coerce").notna()].astype(float)
        d["t"] = np.where(d.t > 1e14, d.t // 1_000_000, d.t // 1000).astype("int64")
        parts.append(d)
    b = pd.concat(parts)
    b = b[b.t < pd.Timestamp(END).timestamp()]
    np.savez_compressed(OUT / "BTC.npz", t=b.t.to_numpy(), **{k: b[k].to_numpy("float32") for k in "ohlcv"})
    log("bitcoin", len(b))


def stock(s, start):
    rows = []
    for _, bs in P.bars([s], "1Min", start, END, adjustment="split"):
        rows += [(b["t"], b["o"], b["h"], b["l"], b["c"], b["v"], b["vw"], b["n"]) for b in bs]
    d = pd.DataFrame(rows, columns=["t", "o", "h", "l", "c", "v", "vw", "n"])
    t = pd.to_datetime(d.pop("t"), utc=True).to_numpy("datetime64[s]").astype("int64")
    np.savez_compressed(OUT / f"{s}.npz", t=t, **{k: d[k].to_numpy("float32") for k in d})
    log(s, len(d))


def spreads():
    """The real gap between buyers and sellers at the hours a trade would happen, every 20th weekday."""
    rows = []
    for day in pd.bdate_range("2021-08-10", "2026-06-29")[::20]:
        for hm in ("08:00", "09:00", "09:31", "16:10"):
            at = pd.Timestamp(f"{day.date()} {hm}", tz="America/New_York")
            for s in ("MSTR", "HOOD"):
                j = P.get("https://data.alpaca.markets/v2/stocks/quotes", symbols=s, feed="sip", limit=200,
                          start=at.isoformat(), end=(at + pd.Timedelta(minutes=2)).isoformat())
                q = [(x["ap"], x["bp"]) for x in (j.get("quotes") or {}).get(s, []) if x["ap"] > 0 and x["bp"] > 0]
                if q:
                    a, b = np.array(q).T
                    rows.append((str(day.date()), hm, s, len(q), float(np.median((a - b) / (a + b) * 200))))
    pd.DataFrame(rows, columns=["day", "at", "s", "n", "spread"]).to_csv(OUT / "spreads.csv", index=False)
    log("spreads", len(rows))


bitcoin()
for s, start in (("MSTR", "2020-08-01"), ("HOOD", "2021-07-29"), ("COIN", "2021-04-14"), ("QQQ", "2020-08-01")):
    stock(s, start)
spreads()
