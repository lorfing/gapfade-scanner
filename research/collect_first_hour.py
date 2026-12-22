#!/usr/bin/env python3
"""
Adds first-hour detail to the gap days in research/data/gaps.csv.gz (gaps of 5%+, Dec 2024 to
June 2026, the part Yahoo has hourly bars for). Descriptive only; Yahoo only, never Alpaca.

Why: full-day volume separates gaps that keep going from gaps that fade, but it is only known
at the close. First-hour volume is known at 10:30, so this shows how much was visible early.
All prices here come from the hourly bars, so entry and later prices share one split basis.

Writes research/data/first_hour.csv.gz
"""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collect import END, OUT, download


def main():
    ev = pd.read_csv(OUT / "gaps.csv.gz")
    start = (pd.Timestamp.now() - pd.Timedelta(days=725)).strftime("%Y-%m-%d")
    ev = ev[(ev.day >= start) & (ev.gap.abs() >= .05)]
    syms = sorted(ev.sym.unique())
    print(len(ev), "gap days,", len(syms), "stocks")
    h = download(syms, 40, start=start, end=END, interval="1h", prepost=False)
    h.index = pd.DatetimeIndex(h.index).tz_convert("America/New_York")
    at = lambda t: h[h.index.strftime("%H%M") == t]
    first, last = at("0930"), at("1530")
    for x in (first, last):
        x.index = x.index.strftime("%Y-%m-%d")
    v = first["Volume"].astype(float)
    parts = dict(fh_open=first["Open"], fh_high=first["High"], fh_low=first["Low"], fh_close=first["Close"],
                 fh_vol_x=v / v.rolling(20, min_periods=15).mean().shift(1), last=last["Close"])
    ev = ev[["sym", "day"]]
    for k, f in parts.items():
        s = f.astype(float).stack().rename(k)
        s.index.names = ["day", "sym"]
        ev = ev.merge(s.reset_index(), on=["sym", "day"], how="left")
    ev.round(6).to_csv(OUT / "first_hour.csv.gz", index=False)
    print(ev.notna().sum())


if __name__ == "__main__":
    main()
