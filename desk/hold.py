"""Gianno's trades that last days, on the PAPER account: ideas that tested well, each one counted apart.

What to trade is kept in the brain (desk_state key "hold"), because this repo and its logs are public. Never print rules or results here.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import play as D            # noqa: E402  (orders with fixed names, prices, messages)
import paper                # noqa: E402
import trader as G          # noqa: E402
import world as W           # noqa: E402
from brain import Brain     # noqa: E402
from prices import FIELDS, Panel     # noqa: E402

NY, UTC = "America/New_York", "UTC"
log = D.log


def crypto_bars(pair, start, end, timeframe="1Min"):
    j = D.data("/v1beta3/crypto/us/bars", symbols=pair, timeframe=timeframe, start=start.isoformat(), end=end.isoformat(), limit=10000)
    return (j.get("bars") or {}).get(pair, [])


def measure(brain, plan):
    """Would Alpaca have paid what the test assumed? Every past trade of an idea again, at Alpaca's own prices. Seen months only."""
    out, labs = {}, {}
    for x in plan["measure"]:
        r = brain.select("desk_strategies", "id,spec", [["id", "eq", x["id"]]])[0]
        spec, sym = r["spec"], x["trade"]
        market = spec["market"]
        lab = labs[market] = labs.get(market) or (W.coins if market == "coins" else W.futures)(log)
        side, n = 1 if spec["side"] == "long" else -1, spec["exit"]["days"]
        days, rows = list(lab.p.dates), []
        for t in paper.signals(lab, spec, "2016-02-01" if market != "coins" else "2021-06-01"):
            if t["day"] >= "2026-07-01" or "out" not in t or t["out"] >= "2026-07-01":
                continue
            d = dict(day=t["day"], out=t["out"], bench=t["move"], net=t["net"])
            if market == "coins":
                a = pd.Timestamp(t["day"], tz=UTC)
                b = pd.Timestamp(t["out"], tz=UTC) + pd.Timedelta(days=1)
                i, o = (crypto_bars(sym, u + pd.Timedelta(minutes=1), u + pd.Timedelta(minutes=30)) for u in (a, b))
                if i and o:
                    d["alpaca"] = side * (o[0]["vw"] / i[0]["vw"] - 1) * 100
            else:
                k = days.index(pd.Timestamp(t["day"]))
                eve = pd.Timestamp(days[k - 1]).tz_localize(NY)
                on = pd.Timestamp(t["day"]).tz_localize(NY)
                get = lambda a, b, tf: D.bars([sym], tf, a, b, "all").get(sym, [])
                close = [b for b in get(pd.Timestamp(t["out"]).tz_localize(NY), pd.Timestamp(t["out"]).tz_localize(NY) + pd.Timedelta(hours=23), "1Day")]
                for name, u in (("evening", eve + pd.Timedelta(hours=18)), ("early", on + pd.Timedelta(hours=4))):
                    b = get(u, u + pd.Timedelta(hours=1), "5Min")
                    if b and close:
                        d[name] = side * (close[0]["c"] / b[0]["vw"] - 1) * 100
                d["weekend"] = (on - eve).days > 1
            D.time.sleep(1.2)          # Alfredo uses the same account limit
            rows.append({k: round(v, 3) if isinstance(v, float) else v for k, v in d.items()})
        out[x["id"]] = dict(trade=sym, rows=rows)
        log("measured one idea")
    acc = G.api("GET", "/v2/account") or {}
    out["account"] = {k: acc.get(k) for k in ("equity", "crypto_status", "non_marginable_buying_power", "shorting_enabled")}
    out["assets"] = {x["trade"]: {k: v for k, v in (G.api("GET", "/v2/assets/" + x["trade"].replace("/", "%2F")) or {}).items()
                                  if k in ("tradable", "shortable", "easy_to_borrow", "min_order_size", "min_trade_increment", "overnight_tradable")} for x in plan["measure"]}
    brain.state("hold_measure", out)


def main():
    brain = Brain()
    plan = brain.state("hold")
    if sys.argv[1:] == ["measure"]:
        return measure(brain, plan)


if __name__ == "__main__":
    main()
