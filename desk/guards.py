"""Guards that need market data or Alpaca's own books. (The ones that only need the ledger run every
5 minutes in edge/ledger.ts.) Each returns pass, fail or unknown, and a failure re-opens its mistake."""
import json
from pathlib import Path

import numpy as np
import pandas as pd

import lab as L
import prices as P
import selftest

NY = "America/New_York"
DATA = Path(__file__).parent.parent / "data"


def _row(id, mistake, title, ok, detail):
    return dict(id=id, mistake_id=mistake, title=title, detail=detail,
                status="unknown" if ok is None else "pass" if ok else "fail")


def keys():
    import requests
    r = requests.get("https://paper-api.alpaca.markets/v2/account", headers=P.headers(), timeout=30)
    if r.status_code >= 500 or r.status_code == 429:
        return _row("alpaca_keys", "keys-rejected", "Alpaca accepts our keys", None, f"Alpaca is busy ({r.status_code})"), None
    acc = r.json() if r.ok else None
    d = requests.get("https://data.alpaca.markets/v2/stocks/SPY/bars/latest", params=dict(feed="iex"), headers=P.headers(), timeout=30)
    ok = r.ok and d.status_code not in (401, 403)
    return _row("alpaca_keys", "keys-rejected", "Alpaca accepts our keys", ok, "Trading and price keys both work" if ok else "Alpaca rejected the keys"), acc


def closes():
    """Every alert of the last week was measured against the right official close."""
    alerts = [a for a in json.loads((DATA / "alerts.json").read_text()) if not a.get("invalid")]
    since = pd.Timestamp.now(tz=NY) - pd.Timedelta(days=8)
    alerts = [a for a in alerts if pd.Timestamp(a["alert_time"]) > since]
    if not alerts:
        return _row("base_close", "wrong-close", "Alerts use the right close", None, "No alerts in the last week")
    syms = sorted({a["ticker"].replace("-", ".") for a in alerts})
    px = {}
    for s, bs in P.bars(syms, "1Day", str((since - pd.Timedelta(days=8)).date()), adjustment="raw"):
        for b in bs:
            px.setdefault(s, {})[b["t"][:10]] = b["c"]
    bad, n = [], 0
    for a in alerts:
        t = pd.Timestamp(a["alert_time"]).tz_convert(NY)
        day = str(t.date())
        have = px.get(a["ticker"].replace("-", "."), {})
        past = sorted(d for d in have if d < day or (d == day and t.hour >= 16))
        if t.hour >= 16 and day not in have:
            continue                                  # today's official close is not out yet
        if not past:
            continue
        n += 1
        if abs(a["base_close"] / have[past[-1]] - 1) > 0.01:
            bad.append(f"{a['ticker']} {day} used {a['base_close']}, official {have[past[-1]]}")
    return _row("base_close", "wrong-close", "Alerts use the right close", not bad if n else None,
                "; ".join(bad[:4]) if bad else f"{n} alerts of the last week checked against official closes")


def fills():
    """Every booked trade equals what Alpaca really filled."""
    trades = [t for t in json.loads((DATA / "trades.json").read_text()) if t["status"] in ("open", "closed")]
    if not trades:
        return _row("fills_match", "false-take-profit", "Booked trades match Alpaca's fills", None, "No trades yet")
    url = "https://paper-api.alpaca.markets/v2/account/activities/FILL"
    acts, token = [], None
    while True:
        p = dict(after=pd.Timestamp(trades[0]["placed"]).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ"), direction="asc", page_size=100)
        if token:
            p["page_token"] = token
        page = P.get(url, **p)
        acts += page
        if len(page) < 100:
            break
        token = page[-1]["id"]
    by = {}
    for f in acts:
        q, v = by.get(f["order_id"], (0, 0))
        by[f["order_id"]] = (q + float(f["qty"]), v + float(f["qty"]) * float(f["price"]))
    bad, n = [], 0
    for t in trades:
        legs = [("short", [t["entry_order"]], t["entry_price"])]
        if t["status"] == "closed":
            legs.append(("cover", t.get("cover_orders") or [t.get("cover_order")], t["exit_price"]))
        for leg, ids, booked in legs:
            q = sum(by.get(i, (0, 0))[0] for i in set(ids))
            v = sum(by.get(i, (0, 0))[1] for i in set(ids))
            n += 1
            if not q:
                bad.append(f"{t['ticker']} {leg}: no fill at Alpaca")
            elif abs(v / q - booked) > max(0.011, booked * 0.0005) or abs(q - t["qty"]) > 0.5:
                bad.append(f"{t['ticker']} {leg}: booked {t['qty']} at {booked:.2f}, Alpaca {q:.0f} at {v / q:.2f}")
    return _row("fills_match", "false-take-profit", "Booked trades match Alpaca's fills", not bad,
                "; ".join(bad[:4]) if bad else f"All {n} shorts and covers agree with Alpaca")


def minutes(lab):
    """The prices within the day must agree with the official daily prices: at 15:30 inside the day's range."""
    d = lab.day
    px, hi, lo = d.st.data["px"][:, :, -1], d.st.data["hi"][:, :, -1], d.st.data["lo"][:, :, -1]
    raw = lab.p.raw[:, d.col] / lab.p.c[:, d.col]
    has = np.isfinite(px) & np.isfinite(raw)
    inside = (hi <= lab.p.h[:, d.col] * raw * 1.002) & (lo >= lab.p.l[:, d.col] * raw * 0.998)
    share = 100 * inside[has].mean() if has.any() else 0
    want = d.top | d.funds
    want[:L.WARM] = False
    full = 100 * (has & want).sum() / max(want.sum(), 1)
    return _row("minute_prices", "untraded-backtest", "Prices within the day agree with the daily ones", share > 99 and full > 95,
                f"{share:.1f}% inside the official range, {full:.1f}% of the days present (short days have none at 15:30)")


def bench(panel):
    ok = panel.meta.get("source") == "alpaca-sip"
    gone = panel.meta.get("delisted", 0)
    out = [_row("real_prices", "untraded-backtest", "Tests use real traded prices", ok, f"Alpaca, all US exchanges, up to {panel.dates[-1]:%b %-d, %Y}"),
           _row("delisted_included", "survivors-only", "Dead companies are in the tests", gone >= 100, f"{gone} delisted stocks among {len(panel.syms)}")]
    try:
        lab = L.Lab(panel)
        ok = lab.eligible(L.MIN_DVOL)
        low = float(panel.raw[ok].min())
        split = int((panel.raw[ok] < panel.c[ok] * 0.5).sum())
        out.append(_row("price_that_day", "penny-stocks", "Cheap stocks stay out of the tests", low >= L.MIN_PRICE,
                        f"Lowest real price used: ${low:.2f}. {split:,} stock days look dearer now than they were, because of later splits"))
    except (TypeError, ValueError) as e:
        out.append(_row("price_that_day", "penny-stocks", "Cheap stocks stay out of the tests", False, f"Real prices are missing ({e})"))
    try:
        note, good = selftest.run(), True
    except AssertionError as e:
        note, good = f"The test bench got a known answer wrong: {e}", False
    out.append(_row("locked_years", "hindsight-filter", "The final exam stays locked and nothing peeks ahead", good, note))
    return out
