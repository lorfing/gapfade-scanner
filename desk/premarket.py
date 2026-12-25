"""What a stock was worth at 9:25 New York time, the last moment to send an order for the opening auction.
With it the bench can decide on `pre_gap` before the open and still get the official opening price, instead of
deciding on an opening price it could no longer trade at."""
import json
import time

import numpy as np
import pandas as pd

import lab as L
import prices as P

FILE = "premarket.json"
FROM, TO = "08:00", "09:24:59"     # the hour and a half before the order goes in
LEAST = 3                          # only mornings when the stock opened this many % away from the last close
DOLLARS = 50_000                   # less traded than this before the open is no real price


def wanted(lab):
    """days x stocks: liquid the day before, and opening far enough from the last close to matter."""
    ok = np.zeros(lab.p.c.shape, bool)
    ok[1:] = lab.eligible(L.MIN_DVOL)[:-1]
    ok[:L.WARM] = False
    with np.errstate(invalid="ignore"):
        return ok & (np.abs(lab.feat("gap")) >= LEAST)


def morning(day, symbols):
    """{symbol: (last price before 9:25, dollars traded since 8:00)}, in the prices of that day."""
    at = lambda hm: pd.Timestamp(f"{day} {hm}").tz_localize("America/New_York").tz_convert("UTC").isoformat()
    out = {}
    for i in range(0, len(symbols), 400):
        for s, bs in P.bars(symbols[i:i + 400], "5Min", at(FROM), at(TO), adjustment="raw"):
            out[s] = (bs[-1]["c"], out.get(s, (0, 0))[1] + sum(b["v"] * b["vw"] for b in bs))
    return out


class Store:
    """{day: {symbol: [price, dollars]}}, kept between shifts. Newest days first, so the download can stop anywhere."""

    def __init__(self):
        f = P.HOME / FILE
        self.days = json.loads(f.read_text()) if f.exists() else {}

    def save(self):
        (P.HOME / FILE).write_text(json.dumps(self.days, separators=(",", ":")))

    def update(self, lab, minutes, progress=print):
        """True once every day is in."""
        want, dates = wanted(lab), [str(d.date()) for d in lab.p.dates]
        todo = [t for t in np.flatnonzero(want.any(1))[::-1] if dates[t] not in self.days]
        end = time.time() + minutes * 60
        for k, t in enumerate(todo):
            if time.time() > end:
                progress(f"premarket prices: {len(self.days)} of {len(self.days) + len(todo) - k} days")
                self.save()
                return False
            got = morning(dates[t], [lab.p.syms[s] for s in np.flatnonzero(want[t])])
            self.days[dates[t]] = {s: [round(x, 4), int(d)] for s, (x, d) in got.items()}
            if k % 200 == 199:
                self.save()
                progress(f"premarket prices: {len(self.days)} of {len(self.days) + len(todo) - k - 1} days")
        if todo:
            self.save()
        return True


def attach(lab, store):
    """pre_gap: % above the last close at 9:25. Unknown when the stock opened within 3% or hardly traded before the open."""
    p, gap = lab.p, lab.feat("gap")
    out = np.full(p.c.shape, np.nan, "float32")
    for t, d in enumerate(p.dates):
        for s, (x, usd) in store.days.get(str(d.date()), {}).items():
            j = p.ix.get(s)
            if j is None or usd < DOLLARS:
                continue
            official = p.o[t, j] * p.raw[t, j] / p.c[t, j]          # the opening price as people saw it that day
            if official > 0 and abs(x / official - 1) < 0.5:
                out[t, j] = ((1 + gap[t, j] / 100) * x / official - 1) * 100
    lab._f["pre_gap"] = out
