"""Gianno's morning shorts on the PAPER account: a third idea, kept apart from the day shorts (play.py) and from the old gap shorts (trader.py).
The rule is kept in the brain (desk_state key "slip"), because this repo and its logs are public. Never print rules, tickers or results here."""
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import play as D            # noqa: E402
import trader as G          # noqa: E402
from brain import Brain     # noqa: E402

NY = "America/New_York"


def quote_at(sym, t):
    """(bid, ask) of all exchanges as they stood at that second, or None. Only for times more than 15 minutes ago."""
    j = D.data(f"/v2/stocks/{sym}/quotes", start=D.iso(t - pd.Timedelta(minutes=2)), end=D.iso(t), feed="sip", sort="desc", limit=20, asof=str(t.date()))
    for q in j.get("quotes") or []:
        if q["ap"] >= q["bp"] > 0:
            return q["bp"], q["ap"]
    return None


def measure(brain):
    """What would past trades of the idea have paid at real bids and asks? And does the live reading of a morning agree with the test's?"""
    import scanner
    ref = brain.state("slip_study")                            # the list is too long for the brain: an encrypted file, its key is in the brain
    box = D.requests.get(ref["url"], timeout=60)
    box.raise_for_status()
    job = json.loads(subprocess.run(["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-pass", "env:KEY"], input=box.content, env=os.environ | {"KEY": ref["key"]},
                                    capture_output=True, check=True).stdout)
    out, flags = [], {a["symbol"]: int(bool(a.get("shortable") and a.get("easy_to_borrow"))) for a in G.api("GET", "/v2/assets", params=dict(status="active", asset_class="us_equity")) or []}
    seen, names = [], sorted({r[1] for r in job["seen"]})
    past = {}
    for i in range(0, len(names), 100):
        for s, d in scanner.bars(names[i:i + 100], period="60d").items():
            past[s] = {str(k): v for k, v in d.groupby(d.index.date)}
    for day in sorted({r[0] for r in job["seen"]}):
        rows, at = [r for r in job["seen"] if r[0] == day], lambda hm: pd.Timestamp(f"{day} {hm}").tz_localize(NY)
        sip = D.bars([r[1] for r in rows], "5Min", at("04:00"), at("08:39:59"))
        for r in rows:
            y, b = past.get(r[1], {}).get(day), sip.get(r[1], [])
            if y is None:
                continue
            y = y[y.index < at("09:00")]
            late = y[y.index >= at("08:40")]
            if len(y):
                last = float(y["Close"].iloc[-1])
                hi = max([q["h"] for q in b] + [float(late["High"].max()) if len(late) else 0, last])
                seen.append([*r[:2], *r[3:], round((last / r[2] - 1) * 100, 2), round((1 - last / hi) * 100, 2), round((1 - last / float(y["High"].max())) * 100, 2),
                             round(sum(q["v"] * q["vw"] for q in b))])
        D.time.sleep(0.4)
    brain.state("slip_seen", dict(rows=seen))
    D.log("compared the live reading")
    for i, (day, s, *_) in enumerate(job["rows"]):
        at = lambda hm: pd.Timestamp(f"{day} {hm}").tz_localize(NY)
        try:
            q = [quote_at(s, at(hm)) for hm in ("09:00:45", "09:03:00", "11:30:05")]
        except D.requests.RequestException:
            q = [None] * 3
        out.append([i, *q, flags.get(s)])
        D.time.sleep(1.0)
        if i % 300 == 299 or i == len(job["rows"]) - 1:
            brain.state("slip_quotes", dict(rows=out))
            D.log(i + 1, "looked at")


if __name__ == "__main__":
    if sys.argv[1] == "measure":
        measure(Brain())
