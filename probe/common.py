"""Pack past prices for a study."""
import os, sys, time
sys.path.insert(0, "desk")
import numpy as np, pandas as pd
import prices as P
TEST = os.getenv("TEST") == "1"
p = P.Panel.load(); end = int(np.searchsorted(p.dates, pd.Timestamp(os.getenv("END", "2026-07-01"))))
days = p.dates.strftime("%Y-%m-%d").tolist()
med = pd.DataFrame(p.dv[:end]).rolling(20, min_periods=15).median().to_numpy().copy()
ok = (med >= 20e6) & (np.nan_to_num(p.raw[:end]) >= 5) & ~p.is_fund
t0 = time.time(); vol = pd.DataFrame(p.c[:end] / np.vstack([np.full((1, p.c.shape[1]), np.nan), p.c[:end - 1]]) - 1).rolling(20, min_periods=15).std().to_numpy() * 100
def bars(syms, tf, day_a, hm_a, day_b, hm_b):
    at = lambda d, hm: pd.Timestamp(f"{d} {hm}").tz_localize("America/New_York").tz_convert("UTC").isoformat()
    token = None
    while True:
        k = dict(timeframe=tf, start=at(day_a, hm_a), end=at(day_b, hm_b), feed="sip", limit=10000, adjustment="raw")
        if token: k["page_token"] = token
        j = P.get("https://data.alpaca.markets/v2/stocks/bars?symbols=" + ",".join(syms), **k)
        yield from (j.get("bars") or {}).items()
        token = j.get("next_page_token")
        if not token: return
def clock(ts):
    x = pd.DatetimeIndex(pd.to_datetime(ts, utc=True)).tz_convert("America/New_York")
    return x.strftime("%Y-%m-%d").to_numpy(), (x.hour * 60 + x.minute).to_numpy()
# full run 2
