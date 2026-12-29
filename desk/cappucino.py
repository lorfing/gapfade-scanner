#!/usr/bin/env python3
"""Cappucino's shift: Bitcoin, Ether, Solana, gold, silver, oil and the Nasdaq 100, nothing else. He reads, finds ideas and tries
patterns on his own prices (world.py), and chart tools on the coins hour by hour (charts.py); Gianno's bench, Francesca and Carlo judge them exactly like the stock ideas.
Runs in desk.yml next to the stock shift, with his own count of tries. Results go to the private brain, never to this public log."""
import re, sys
from datetime import datetime, timezone

import charts
import corto
import lab as L
import paper
import run as R
import world as W
from brain import Brain

SWEEP = 12                  # minutes a shift for each of his three pattern machines
TITLES = dict(coins="crypto", futures="gold, silver, oil and Nasdaq", charts="hourly crypto")
LIBRARY = [                 # two shelves a shift, most cited first
    "bitcoin breakout trading strategy", "cryptocurrency time series momentum", "bitcoin intraday return patterns", "bitcoin overreaction large price drops", "bitcoin volatility breakout",
    "bitcoin futures basis funding rate", "liquidations leverage bitcoin futures", "open interest bitcoin futures returns", "bitcoin weekend effect returns", "ethereum bitcoin lead lag returns",
    "bitcoin options expiry price", "bitcoin ETF flows returns", "stablecoin flows bitcoin returns", "limit order book imbalance bitcoin returns", "bitcoin nasdaq correlation intraday",
    "opening range breakout profitability", "intraday momentum index futures", "overnight returns index futures", "nasdaq 100 rebalancing price pressure", "gamma hedging intraday momentum", "volatility breakout trading rules futures",
    "false breakout support resistance futures", "macroeconomic announcements stock index futures intraday", "FOMC announcement drift", "VIX futures predict stock returns",
    "gold intraday seasonality", "gold fixing price pattern", "gold returns real interest rates", "gold silver ratio trading", "silver futures returns predictability", "gold momentum trend following", "gold jumps intraday news",
    "crude oil inventory announcement returns", "crude oil intraday momentum", "crude oil futures term structure returns", "oil volatility index predict returns", "OPEC announcements oil price", "crude oil futures roll price pressure",
    "speculative positions futures predict returns", "time series momentum futures", "commodity futures reversal overreaction", "turn of the month futures"]
FEEDS = [
    ("arXiv", "paper", "https://export.arxiv.org/api/query?search_query=(cat:q-fin.TR+OR+cat:q-fin.ST+OR+cat:q-fin.PM)+AND+(all:bitcoin+OR+all:ethereum+OR+all:%22crude+oil%22+OR+all:gold+OR+all:nasdaq+OR+all:%22index+futures%22)&sortBy=submittedDate&sortOrder=descending&max_results=60"),
]
SUBJECT = re.compile(r"crypto|bitcoin|ethereum|\bether\b|solana|perpetual|funding rate|\bgold\b|\bsilver\b|precious metal|crude|\boil\b|\bwti\b|\bbrent\b|nasdaq|\bqqq\b|"
                     r"index futures|commodity futures|trend.following|managed futures|opening range|breakout", re.I)
TRADE = {"momentum": 14, "reversal": 14, "carry": 12, "predict": 10, "return": 6, "strateg": 10, "trading": 6, "profit": 10, "anomal": 12, "seasonal": 14, "intraday": 10,
         "overreact": 14, "drift": 10, "trend": 10, "breakout": 16, "premium": 8, "transaction cost": 10, "basis": 8, "funding": 10, "positions": 6, "mean reversion": 14, "lead-lag": 12, "backtest": 8}
DULL = {"blockchain technology": -20, "smart contract": -15, "mining pool": -20, "consensus": -15, "regulat": -10, "adoption": -12, "option pricing": -15, "insurance": -15,
        "energy consumption": -20, "tokeniz": -10, "survey": -8, "welfare": -12, "fiscal": -8, "bank lending": -12}


def rate(title, text):
    """0-100: is it about his markets, and is there a trade in it?"""
    t, body = title.lower(), text.lower()
    if not SUBJECT.search(t + " " + body) or corto.ELSEWHERE.search(t + " ") and not SUBJECT.search(t):
        return 0
    s = 20 if SUBJECT.search(t) else 5
    return int(max(0, min(100, s + sum(w * (2 if k in t else 1) for d in (TRADE, DULL) for k, w in d.items() if k in t or k in body))))


def read(brain):
    known = {r["url"] for r in brain.select("desk_research", "url")}
    rows, health = [], {}
    for name, kind, url in FEEDS:
        try:
            got = corto.parse(name, kind, corto.fetch(url))
            health[name] = f"ok, {len(got)} items"
            for x in got:
                x["id"], x["score"] = "cap-" + x["id"], rate(x["title"], x["summary"])
                x["status"] = "new" if x["score"] >= 30 else "ignored"
            rows += got
        except Exception as e:
            health[name] = f"failed: {type(e).__name__} {str(e)[:80]}"
    for i in range(2):
        try:
            got, health[f"Library {i + 1}"] = corto.library(brain, LIBRARY, "library_world", rate, "cap-")
            rows += got
        except Exception as e:
            health[f"Library {i + 1}"] = f"failed: {type(e).__name__} {str(e)[:80]}"
    rows = list({x["id"]: x for x in rows if x["url"] not in known and x["score"] > 0}.values())
    brain.upsert("desk_research", rows, ignore=True)
    brain.state("sources_world", health)
    good = sum(x["score"] >= 40 for x in rows)
    if rows:
        brain.event("cappucino", f"Read {len(rows)} papers on his seven markets", f"{good} look useful" if good else "Nothing useful this time")


def main():
    brain, problems, t0 = Brain(), [], datetime.now(timezone.utc)
    before = brain.state("engine_world") or {}
    brain.state("engine_world", dict(before, running=True, started_at=t0.isoformat()))
    brain.rpc("desk_refresh_agents")
    done, prices = 0, {}
    try:
        R.step(brain, "world reading", lambda: read(brain), problems)
        check = R.step(brain, "world check", lambda: (W.selftest(), charts.selftest(), paper.selftest()), problems)
        labs = {}
        for name, load in (("coins", W.coins), ("futures", W.futures), ("charts", charts.load)) if check else ():
            lab = R.step(brain, f"world {name}", lambda: load(R.log), problems)
            if lab is None:
                continue
            ok, found = (charts if name == "charts" else W).healthy(lab)
            brain.rpc("desk_record_checks", rows=[dict(id=f"world_{name}", title=f"Cappucino's {TITLES[name]} prices are complete and fresh",
                                                       status="pass" if ok else "fail", detail=found)])
            R.log(name, found)
            if ok:                                     # a broken market must never judge anything
                labs[name], prices[name] = lab, str(lab.p.dates[-1].date())
        tries = brain.state("tries_world") or dict(n=0)
        for name, lab in labs.items():
            def book():
                return {r["id"]: r for r in brain.select("desk_strategies", order=["created_at", "asc"]) if r["spec"].get("market") == name}
            mine = book()
            for r in mine.values():
                if not r["spec_hash"]:
                    r["spec_hash"] = L.spec_hash(r["spec"])
            # ideas with a reason behind them go first, before thousands of patterns raise the bar
            args = (brain, lab, mine, tries, "tries_world", "final_opened_world")
            done += R.step(brain, "world testing", lambda: R.work_through(*args), problems) or 0
            R.step(brain, "world patterns", lambda: R.patterns(brain, lab, mine, tries, charts.machine() if name == "charts" else W.machine(name), f"sweep_{name}", "tries_world", "cappucino", SWEEP), problems)
            done += R.step(brain, "world testing", lambda: R.work_through(*args), problems) or 0
            R.step(brain, "world rescore", lambda: R.rescore(brain, lab, mine, tries), problems)
        R.step(brain, "world paper", lambda: paper.follow(brain, labs), problems)
    finally:
        now = datetime.now(timezone.utc).isoformat()
        brain.state("engine_world", dict(running=False, started_at=t0.isoformat(), finished_at=now, tested=done, problems=problems, prices_to=prices,
                                         tries=(brain.state("tries_world") or {}).get("n", 0)))
        brain.rpc("desk_refresh_agents")
    R.log(f"shift over: {done} ideas judged, problems: {problems or 'none'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
