"""Facts around an alert that a headline misses, all free and without a key:
- official filings at the US regulator (SEC), usually public within seconds: results, a deal, a share sale
- can the company sell new shares, and how often did it do so in the past year
- how much Reddit talks about it (kept in the log only, to test later: nobody gives this history away)
Everything here is optional: if a site does not answer, the alert goes out without it."""
import json, time
from pathlib import Path

import pandas as pd
import requests

HERE = Path(__file__).parent
UA = {"User-Agent": "stock-research/1.0", "Accept-Encoding": "gzip, deflate"}
KIND = {"2.02": "results", "1.01": "a deal", "2.01": "a deal", "3.02": "a private share sale", "5.02": "a management change"}
SALE, SHELF, BID = ("424B5", "424B4"), ("S-3", "S-3ASR", "F-3", "F-3ASR"), ("425", "SC TO-T", "SC 14D9")
_ciks, _down, _reddit = {}, [0], [0.0, {}]


def read_filings(j, since, now):
    """What a company's filing list says at `now` about the time since `since` (the last close)."""
    r, tonight = j["filings"]["recent"], []
    out = dict(shelf=False, sales1y=0)
    for form, at, items in zip(r["form"], r["acceptanceDateTime"], r["items"]):
        t, form = pd.Timestamp(at), form.removesuffix("/A")
        if t > now:
            continue
        if t < now - pd.Timedelta(days=3 * 365):
            break                                  # newest first
        out["shelf"] |= form in SHELF
        out["sales1y"] += form in SALE and t > now - pd.Timedelta(days=365)
        if t > since:
            if form.startswith("8-K"):
                tonight += [KIND[i] for i in (items or "").split(",") if i in KIND] or ["other news"]
            elif form == "6-K":
                tonight.append("news from abroad")
            elif form in SALE:
                tonight.append("a share or bond sale")
            elif form in BID:
                tonight.append("a takeover paper")
    out["filed"] = sorted(set(tonight), key=tonight.index)
    if len(out["filed"]) > 1 and "other news" in out["filed"]:
        out["filed"].remove("other news")
    return out


def official(ticker, since, now):
    """None when we cannot know (company not on our list, or the site is down)."""
    if not _ciks:
        _ciks.update(json.loads((HERE / "data" / "ciks.json").read_text()))
    cik = _ciks.get(ticker.replace("-", "."), _ciks.get(ticker))
    if not cik or _down[0] >= 3:                   # three failures in a row: leave it until the next loop
        return None
    try:
        r = requests.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", headers=UA, timeout=8)
        r.raise_for_status()
        _down[0] = 0
        time.sleep(0.15)
        return read_filings(r.json(), since, now)
    except Exception as e:
        _down[0] += 1
        print("filings:", ticker, repr(e)[:150])
        return None


def reddit(ticker):
    """{rank, mentions, before}: mentions on Reddit's stock forums in the last 24 hours, and the 24 hours before."""
    if time.time() - _reddit[0] > 1800:
        _reddit[0], got = time.time(), {}
        try:
            for page in (1, 2, 3):
                r = requests.get(f"https://apewisdom.io/api/v1.0/filter/all-stocks/page/{page}", headers=UA, timeout=8)
                r.raise_for_status()
                got.update({x["ticker"]: dict(rank=x["rank"], mentions=x["mentions"], before=x.get("mentions_24h_ago") or 0) for x in r.json()["results"]})
        except Exception as e:
            print("reddit:", repr(e)[:150])
        _reddit[1] = got
    return _reddit[1].get(ticker) if _reddit[1] else None


def add(h, since, now):
    """Put the facts on an alert, before it is written and sent."""
    if (o := official(h["ticker"], since, now)) is not None:
        h["official"] = o
    if (x := reddit(h["ticker"])) is not None:
        h["reddit"] = x


def lines(h):
    o = h.get("official")
    if o is None:
        return []
    out = ["📄 Official filing: " + ", ".join(o["filed"]) if o["filed"] else "📄 No official filing"]
    if "a share or bond sale" not in o["filed"] and o["shelf"] and o["sales1y"]:
        out.append(f"💰 Can sell new shares or bonds any day: did it {o['sales1y']}x in the past year")
    return out
