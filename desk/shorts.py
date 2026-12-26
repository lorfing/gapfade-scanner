"""How heavily every stock is shorted: FINRA's free twice-monthly figures (cdn.finra.org), listed stocks included.
A figure is counted on the 15th or the last business day of a month and published 7 business days later, so the
bench sees it from the 9th business day on, which also covers a holiday or two. FINRA keeps corrected figures only, so a few
may differ from what was first published."""
import io, json, time

import numpy as np
import pandas as pd
import requests

import prices as P

FILE = "shorts.json"
URL = "https://cdn.finra.org/equity/otcmarket/biweekly/shrt{:%Y%m%d}.csv"
WAIT = 9                           # business days from the count until the bench may use it
STALE = 45                         # days after which a figure says nothing any more
NAMES = ("short_days", "short_change")


def counts(first, last):
    """The nominal count dates: every 15th and last day of a month."""
    m = pd.date_range(first, last, freq="MS")
    return sorted(d for d in [*(m + pd.Timedelta(days=14)), *(m + pd.offsets.MonthEnd(0))] if d <= pd.Timestamp(last))


def fetch(nominal):
    """(count date, table) of the file for a nominal date: that day, or the last business day before it."""
    for back in range(7):
        d = nominal - pd.Timedelta(days=back)
        if d.dayofweek > 4:
            continue
        for attempt in range(3):
            try:
                r = requests.get(URL.format(d), timeout=60)
            except requests.RequestException:
                r = None
            if r is not None and r.status_code < 500 and r.status_code != 429:
                break
            time.sleep(5 * (attempt + 1))
        else:
            raise RuntimeError("FINRA did not answer after 3 tries")
        if r.ok:
            return str(d.date()), read(r.content)
        if r.status_code not in (403, 404):        # these two mean: no such file
            r.raise_for_status()
    return None, None


def read(raw):
    """{symbol: [shares short, shares traded a day, shares short the time before]}"""
    t = pd.read_csv(io.BytesIO(raw), sep="|", encoding="latin-1", dtype=str, keep_default_na=False, on_bad_lines="skip",
                    usecols=["symbolCode", "currentShortPositionQuantity", "averageDailyVolumeQuantity", "previousShortPositionQuantity", "stockSplitFlag"])
    n = lambda c: pd.to_numeric(t[c], errors="coerce").fillna(0).astype("int64")
    before = n("previousShortPositionQuantity").where(t.stockSplitFlag.str.strip() == "", 0)        # after a split the two do not compare
    return {s: [int(a), int(b), int(c)] for s, a, b, c in zip(t.symbolCode, n("currentShortPositionQuantity"), n("averageDailyVolumeQuantity"), before)}


class Store:
    """{count date: {symbol: [short, traded, before]}}, kept between shifts."""

    def __init__(self):
        f = P.HOME / FILE
        self.files = json.loads(f.read_text()) if f.exists() else {}

    def update(self, syms, last, progress=print):
        have, keep, new = set(self.files), set(syms), 0
        for nominal in counts("2017-12-01", last):
            if any(0 <= (nominal - pd.Timestamp(d)).days <= 6 for d in have):
                continue
            if np.busday_count(nominal.date(), pd.Timestamp(last).date()) < 7:       # not published yet
                continue
            day, table = fetch(nominal)
            if day:
                self.files[day] = {s: v for s, v in table.items() if s in keep}
                new += 1
        if new:
            (P.HOME / FILE).write_text(json.dumps(self.files, separators=(",", ":")))
            progress(f"short interest: {new} new files, {len(self.files)} in all")


def attach(lab, store):
    """short_days: how many normal days of trading it takes to buy back all shares sold short. short_change: % since the count before."""
    p = lab.p
    days, change = (np.full(p.c.shape, np.nan, "float32") for _ in NAMES)
    dates = p.dates.to_numpy("datetime64[D]")
    for d in sorted(store.files):
        out = np.busday_offset(np.datetime64(d), WAIT, roll="forward")
        w = (dates >= out) & (dates <= np.datetime64(d) + STALE)
        for s, (short, traded, before) in store.files[d].items():
            j = p.ix.get(s)
            if j is not None:
                days[w, j] = short / traded if traded else np.nan
                change[w, j] = (short / before - 1) * 100 if before else np.nan
    lab._f.update(short_days=days, short_change=change)
