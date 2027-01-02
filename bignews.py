"""
HUGE NEWS alert: a big company, a type A announcement, and a price that is really reacting to it. Up or down, any session.
Plus a heads-up before the dates that are known in advance (results of the giants, data/events.json).
Alert only: it never trades and Gianno does not read it. Runs from .github/workflows/bignews.yml, apart from Alfredo's scan.

Why it starts from the price: the free news feed prints a story hours after the event (Dec 17 2026: Moderna jumped at 06:50 New York,
the story came at 15:01). So a jump makes us look for the reason, and the number of outlets telling the same reason says how big it is.

Alert = the stock moved MOVE% more than the middle big stock, on two checks in a row, AND
        OUTLETS different outlets name the company together with one kind of type A news (fewer when the move is violent),
        or the company itself filed results, a deal or a change at the top with the regulator.
A move of UNEXPLAINED% goes out even when the reason is not clear yet.
One alert per jump, and one per company, kind of news and direction in QUIET_DAYS. News that hits a whole sector goes out as one message.

python bignews.py --loop | --dry (prints what it would send and what it saw, sends nothing)
"""
import html
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf
from yfinance import EquityQuery

import bigmove
import iran
import scanner as sc
import tags

# ---- thresholds (tune these) ----
BIG = 50e9                 # a big company
GIANT = 500e9
MOVE, MOVE_GIANT = 5.0, 4.0
OUTLETS = 4
VIOLENT, OUTLETS_VIOLENT = 8.0, 3
UNEXPLAINED = 10.0
QUIET_DAYS = 4
RESULTS_CAP = 200e9        # whose results get a heads-up
ALSO = {"PANW", "CRWD", "MRNA", "ORCL", "ANT", "MSTR", "HOOD"}      # names yann follows, whatever their size
MAX_AGE_MIN = 20
MAX_AGE_NIGHT = 45         # the free overnight feed is about 15 minutes late
EVERY = 150                # seconds between checks
MAX_LOOKUPS = 12           # news searches per check
# ---------------------------------
NY, ROME = "America/New_York", "Europe/Rome"
HERE = Path(__file__).parent
STATE = HERE / "data" / "bignews.json"
EVENTS = HERE / "data" / "events.json"
UA = {"User-Agent": "Mozilla/5.0 (compatible; stock-research/1.0)"}

BN = r"\$\s?\d+(?:\.\d+)?\s?(?:billion|bn|b)\b"
KINDS = {k: (label, re.compile(rx, re.I)) for k, (label, rx) in {
    "results": ("Results or forecast", r"\b((beats?|misses|tops|reports?|posts?|raises?|cuts?|lowers?|slashes|warns?|lifts?|hikes?|strong|weak|record|"
                r"disappointing|blowout|after|on|following)\b.{0,45}\b(earnings|results|guidance|outlook|forecast|profit|revenue|sales|quarter|margins?)|"
                r"(earnings|results|guidance|outlook|forecast|profit|revenue|sales|quarter)\b.{0,30}\b(beats?|miss(es)?|tops?|raised|cut|disappoints?|warning))\b"),
    "deal": ("Takeover or merger", r"\b(to (acquire|buy|merge)|acquires?|acquisition|takeover|merger|buyout|tie-up|agrees to (buy|sell)|bid for|spin-?offs?)\b"),
    "drug": ("Drug trial or approval", r"\b(fda|ema|phase (1|2|3|i|ii|iii)|(clinical|cancer|late-stage|mid-stage) (trial|study|data)|trial (results|data|win|fail\w*)|topline|vaccine)\b"),
    "gov": ("Government or court", r"\b(tariffs?|export (curbs?|controls?|bans?|restrictions?|rules?|bill)|antitrust|ftc|doj|justice department|sanctions?|ban(s|ned)?|break-?up|"
            r"probes?|pentagon|white house|congress|lawmakers|trump|supreme court|appeals court|court ruling|jury|verdict|fined)\b"),
    "contract": ("Big contract or partner", rf"{BN}.{{0,60}}\b(deal|contract|order|agreement|commitment|investment)|"
                 rf"\b(deal|contract|order|agreement|invest(s|ment)?|commitment)\b.{{0,60}}{BN}|\b(partnership|partners with|teams up|signs|wins)\b"),
    "boss": ("Change at the top", r"\b(ceo|cfo|chief executive|chairman)\b.{0,40}\b(resigns?|steps? down|stepping down|ousted|fired|departs?|to leave|exits?|retires?|replaced|successor|dies)\b|"
             r"\b(names|appoints)\b.{0,30}\bceo\b"),
    "index": ("Joins an index", r"\b(joins?|joining|added to|inclusion|to enter)\b.{0,30}\b(s&p ?500|nasdaq-?100|dow jones industrial)\b"),
    "trouble": ("Trouble at the company", r"\b(outage|breach|hack(ed|s)?|cyberattack|recalls?|bankruptcy|default|halts?|suspends?|strike|crash|explosion|fraud|accounting|short.seller|"
                r"lawsuit|scandal|layoffs|job cuts)\b"),
    "tech": ("Breakthrough", r"\b(breakthrough|quantum)\b"),
    "shares": ("Shares sold, split or bought back", r"\b(stock split|share sale|stock sale|offering|lock-?up|unlock|buyback|repurchase|suspends dividend)\b"),
}.items()}
# opinions, lists and lawyers' adverts: they name the company but announce nothing
NOISE = re.compile(r"\b(price targets?|analysts?|upgrad\w*|downgrad\w*|rating|zacks|should you|better buy|stocks? to (buy|watch)|things to|insider|sells? .{0,20}shares|movers|"
                   r"stock market today|markets? (today|wrap|news|live)|dow jones|futures|wall street|s&p 500 (gains|falls|rises|slips)|predict\w*|by 20\d\d|options|dividend stock|etf|"
                   r"cramer|undervalued|overvalued|valuation|preview|ahead of|what to expect|here's why|technical|holdings in|position in|stake in|shares (bought|sold|acquired) by|"
                   r"trading (up|down)|vs\.?|purchases? of|discloses?|top pick|reiterates|reasons?|trending|class action|rosen|worst day|best day|investors have|securities fraud|"
                   r"donat\w*|trump accounts?|scandal puts)\b|sold \$|\?", re.I)
WIDE = re.compile(r"\b(tariffs?|export|congress|trump|white house|lawmakers)\b", re.I)      # hits many companies at once
FILED = {"results": "results", "a deal": "deal", "a management change": "boss"}
TRUSTED = ("Reuters", "Bloomberg", "CNBC", "The Wall Street Journal", "WSJ", "Financial Times", "MarketWatch", "Barron's", "AP News", "Yahoo Finance")

# how headlines write a company when Yahoo's own name does not help; the first one is used to search
ALIAS = {"GOOGL": "Google|Alphabet", "SPCX": "SpaceX", "XOM": "Exxon", "TSM": "TSMC", "IBM": "IBM", "META": "Meta", "JPM": "JPMorgan", "AMD": "AMD", "PG": "Procter",
         "BRK-B": "Berkshire", "MRK": "Merck", "KO": "Coca-Cola", "DIS": "Disney", "LLY": "Eli Lilly|Lilly", "GE": "GE Aerospace", "GEV": "GE Vernova", "AMZN": "Amazon",
         "BMY": "Bristol Myers|Bristol-Myers", "WDC": "Western Digital", "TGT": "Target", "GM": "General Motors|GM", "PANW": "Palo Alto", "FCX": "Freeport-McMoRan|Freeport",
         "C": "Citigroup|Citi", "ASML": "ASML", "PBR": "Petrobras", "CNQ": "Canadian Natural", "RY": "Royal Bank of Canada|RBC", "RCL": "Royal Caribbean", "DAL": "Delta Air|Delta",
         "HWM": "Howmet", "BA": "Boeing", "LRCX": "Lam Research", "CDNS": "Cadence", "AMAT": "Applied Materials", "CEG": "Constellation Energy", "MPC": "Marathon Petroleum",
         "QCOM": "Qualcomm", "SKHY": "SK Hynix", "ACN": "Accenture", "BUD": "AB InBev|Anheuser", "UPS": "UPS", "RTX": "RTX|Raytheon", "SCHW": "Charles Schwab|Schwab",
         "HD": "Home Depot", "MA": "Mastercard", "BAC": "Bank of America|BofA", "SO": "Southern Company", "ADP": "ADP", "BBVA": "BBVA", "BTI": "British American Tobacco"}
SUFFIX = re.compile(r"[,.]?\s+(inc|incorporated|corp|corporat\w*|co|company|holdings?|group|ltd|limited|plc|pbc|sa|s\.a|n\.v|nv|ag|se|llc|lp|\(the\)?|technology|technologies|"
                    r"companies|sciences|systems|platforms|markets|laboratories|energy|networks|international|& co|&|resources|petroleum|a/s|p\.l\.c|new|sponsored|registered)\.?$", re.I)


def names(ticker, yahoo_name):
    if ticker in ALIAS:
        return ALIAS[ticker].split("|")
    n = (yahoo_name or ticker).strip().removeprefix("The ")
    for _ in range(6):
        n = SUFFIX.sub("", n).strip()
    return [n]


def news_about(ticker, name, since):
    return search(f"{name} stock", since)


def search(words, since):
    """[(time, title, outlet)] from Google News since `since`."""
    hours = max(1, int((pd.Timestamp.now(tz="UTC") - since).total_seconds() // 3600) + 1)
    when = f"{hours}h" if hours <= 24 else f"{hours // 24 + 1}d"
    r = requests.get("https://news.google.com/rss/search", headers=UA, timeout=15,
                     params=dict(q=f"{words} when:{when}", hl="en-US", gl="US", ceid="US:en"))
    r.raise_for_status()
    if "<rss" not in r.text[:500]:
        raise ValueError("Google News did not answer with a feed")
    out = []
    for t, d in re.findall(r"<item><title>(.*?)</title>.*?<pubDate>(.*?)</pubDate>", r.text, re.S):
        title, _, outlet = html.unescape(t).rpartition(" - ")
        at = pd.Timestamp(d).tz_convert("UTC")
        if title and at >= since:
            out.append((at, title, outlet))
    return out


def judge(items, ticker, aliases):
    """{kind: {outlet: title}}: which type A news these headlines tell, one title per outlet."""
    about = re.compile(r"\b(" + "|".join(map(re.escape, aliases)) + "|" + re.escape(ticker) + r")\b")
    by = {}
    for _, title, outlet in sorted(items):
        if not about.search(title) or NOISE.search(title):
            continue
        for kind, (_, rx) in KINDS.items():
            if rx.search(title):
                by.setdefault(kind, {}).setdefault(outlet, title)
    return by


def best(by):
    """(kind, number of outlets, the headline to show, its outlet)"""
    if not by:
        return None, 0, "", ""
    kind = max(by, key=lambda k: len(by[k]))
    outlet = next((o for o in TRUSTED if o in by[kind]), next(iter(by[kind])))
    return kind, len(by[kind]), by[kind][outlet], outlet


def reason(kind, outlets, filed, excess):
    """The kind of news this alert is about, 'unclear' for a violent move without one, or None = no alert."""
    if kind and outlets >= (OUTLETS_VIOLENT if abs(excess) >= VIOLENT else OUTLETS):
        return kind
    for f in filed:
        if f in FILED:
            return FILED[f]
    return "unclear" if abs(excess) >= UNEXPLAINED else None


def big_quotes():
    q = EquityQuery("and", [EquityQuery("eq", ["region", "us"]), EquityQuery("gt", ["intradaymarketcap", BIG]),
                            EquityQuery("gt", ["avgdailyvol3m", 500_000]), EquityQuery("gt", ["intradayprice", 5])])
    out, off = {}, 0
    while off < 1000:
        page = sc.screen(q, off)
        out.update({x["symbol"]: x for x in page if x.get("exchange") in bigmove.EXCHANGES and x["symbol"] != "GOOG"})
        if len(page) < 250:
            break
        off += 250
    return out


def session_of(now):
    s = bigmove.session_of(now, sc.session_close_time)
    if s:
        return s
    ct = sc.session_close_time(now.date()) if now.weekday() < 5 else None
    return "open" if ct and "09:35" <= now.strftime("%H:%M") < ct else None


def moves(session, now, qs, night):
    """{ticker: dict(base, price, move, excess)}: change since the last close, alone and against the middle big stock."""
    out = {}
    for t, x in qs.items():
        base, age = x.get("regularMarketPrice"), MAX_AGE_MIN
        if session == "night":
            price, ts = (night.get(t) or (None, None))[:2]
            age = MAX_AGE_NIGHT
        elif session == "open":
            base, price, ts = x.get("regularMarketPreviousClose"), x.get("regularMarketPrice"), x.get("regularMarketTime")
        else:
            price, ts = x.get(f"{session}MarketPrice"), x.get(f"{session}MarketTime")
        if not base or not price or not ts:
            continue
        at = ts if isinstance(ts, pd.Timestamp) else pd.Timestamp(ts, unit="s", tz="UTC")
        if now - at > pd.Timedelta(minutes=age):
            continue
        out[t] = dict(ticker=t, base=round(base, 2), price=round(price, 2), move=(price / base - 1) * 100, at=at.isoformat())
    mid = statistics.median(m["move"] for m in out.values()) if len(out) >= 20 else 0.0
    for m in out.values():
        m["excess"] = round(m["move"] - mid, 1)
        m["move"] = round(m["move"], 1)
    return out


def known(sent, ticker, kind, up, now):
    """Already told: the same jump (whatever kind the headlines call it by now), or the same kind of news a few days back.
    A jump that went out without a reason goes out once more when the reason is there."""
    for a in sent:
        age = now - pd.Timestamp(a["time"])
        if a["ticker"] == ticker and (a["move"] > 0) == up and age < pd.Timedelta(days=QUIET_DAYS):
            if a["kind"] == kind or (age < pd.Timedelta(days=1) and (kind == "unclear" or a["kind"] != "unclear")):
                return True
    return False


def swing(ticker, now):
    """How far the stock is expected to move on a normal day, in % and in dollars, from its option prices: what a call and a put at today's
    price cost together. The free prices come from Alpaca's indicative feed, 15 minutes late. None when there is no fair price."""
    day, late = now.tz_localize(None).normalize(), now.hour >= 16
    try:
        chain = sc.alpaca_get(f"/v1beta1/options/snapshots/{ticker}", feed="indicative", limit=1000,
                              expiration_date_gte=f"{day + pd.Timedelta(days=5):%Y-%m-%d}", expiration_date_lte=f"{day + pd.Timedelta(days=14):%Y-%m-%d}").get("snapshots") or {}
        both = {}
        for name, o in chain.items():
            q = o.get("latestQuote") or {}
            bid, ask = q.get("bp") or 0, q.get("ap") or 0
            if 0 < bid <= ask < bid * 1.4:
                both.setdefault(name[-15:-9], {}).setdefault(int(name[-8:]) / 1000, {})[name[-9]] = (bid + ask) / 2
        for end in sorted(both):
            pairs = {k: v for k, v in both[end].items() if len(v) == 2}
            if len(pairs) < 3:
                continue
            strike = min(pairs, key=lambda k: abs(pairs[k]["C"] - pairs[k]["P"]))      # call and put cost the same where the price is now
            days = len(pd.bdate_range(day + pd.Timedelta(days=int(late)), pd.Timestamp("20" + end)))
            dollars = sum(pairs[strike].values()) / 0.8 / days ** 0.5
            pct = dollars / strike * 100
            return (round(pct, 1), round(dollars, 2)) if 0.5 < pct < 25 else None
    except Exception as e:
        print("option prices:", ticker, repr(e)[:150])
    return None


def fmt(h):
    up = h["move"] > 0
    label = KINDS[h["kind"]][0] if h["kind"] in KINDS else f"{KINDS[h['guess']][0]}, but few sources so far" if h.get("guess") else "Reason not clear yet"
    lines = [f"{'🟢' if up else '🔴'} {h['name']} ({h['ticker']}) {'UP' if up else 'DOWN'} {abs(h['move']):.1f}%",
             f"{h['base']:.2f} → {h['price']:.2f}", f"📌 {label}"]
    if h.get("headline"):
        lines.append(f"📰 {h['headline'][:140]}" + (f" ({h['outlet']})" if h.get("outlet") else ""))
    if h.get("filed"):
        lines.append("📄 Official filing: " + ", ".join(h["filed"]))
    if h.get("swing"):      # checked on 20 big stocks, 2024 to mid 2026: after a jump, half a day's swing was touched in half of the cases
        pct, dollars = h["swing"]
        lines.append(f"📏 Normal day: about ±{pct:.1f}% (${dollars:.2f}). A stop closer than {pct / 2:.1f}% is hit about half the time")
    return "\n".join(lines)


def message(hits, now):
    return f"🅰️ HUGE NEWS\n{now.tz_convert(ROME):%a %H:%M} Rome\n\n" + "\n\n".join(fmt(h) for h in hits)


def check(now, state, dry=False):
    """One round: who is moving, why, and is it type A. Returns the alerts."""
    session = session_of(now)
    if not session:
        state["seen"] = {}
        return []
    qs = list_or_kept(session, now)
    night = sc.alpaca_overnight([t for t in qs if "-" not in t and "." not in t]) if session == "night" else {}
    m = moves(session, now, qs, night)
    movers = [x for t, x in m.items() if abs(x["excess"]) >= (MOVE_GIANT if (qs[t].get("marketCap") or 0) >= GIANT else MOVE)]
    seen, state["seen"] = state.get("seen", {}), {x["ticker"]: [x["at"], x["excess"]] for x in movers}
    # twice in a row, on two different prices: a single wrong trade is not a move
    held = [x for x in movers if dry or (x["ticker"] in seen and seen[x["ticker"]][0] != x["at"] and seen[x["ticker"]][1] * x["excess"] > 0)]
    for x in movers:      # the same price seen again keeps its place
        if x not in held and x["ticker"] in seen and seen[x["ticker"]][0] == x["at"]:
            state["seen"][x["ticker"]] = seen[x["ticker"]]
    print(f"{now:%m-%d %H:%M} {session}: {len(m)} of {len(qs)} priced, moving: " + ", ".join(f"{x['ticker']} {x['excess']:+}" for x in movers))
    since, hits, asked = sc.last_close(now).tz_convert("UTC"), [], state.setdefault("asked", {})
    for x in sorted(held, key=lambda x: (asked.get(x["ticker"], ""), -abs(x["excess"])))[:MAX_LOOKUPS]:      # longest not looked at first
        t, up = x["ticker"], x["move"] > 0
        asked[t] = now.isoformat()
        alias = names(t, qs[t].get("shortName"))
        try:
            by = judge(news_about(t, alias[0], since), t, alias)
        except Exception as e:
            print("google news:", t, repr(e)[:150])
            by = judge([(pd.Timestamp(n["pubDate"]), n["title"], "Alpaca") for n in sc.company_news(t, since)], t, alias)
            state["blind"] = state.get("blind", 0) + 1
        else:
            state["blind"] = 0
        kind, n, headline, outlet = best(by)
        filed = (tags.official(t, since, now) or {}).get("filed", [])
        why = reason(kind, n, filed, x["excess"])
        print(f"  {t} {x['excess']:+}: {kind} from {n} outlets, filed {filed or 'nothing'} -> {why}: {headline[:90]}")
        if not why or known(state["sent"], t, why, up, now):
            continue
        if bigmove.split_near(t, now):
            continue
        hits.append(x | dict(name=alias[0], kind=why, guess=kind, headline=headline, outlet=outlet, outlets=n, filed=[f for f in filed if f in FILED],
                             wide=why == "gov" and bool(WIDE.search(headline)), swing=swing(t, now), time=now.isoformat(timespec="minutes")))
    if any(h["wide"] for h in hits):      # a law or a tariff moves a whole sector: tell it once, with everybody it hits
        told = any(a.get("wide") and now - pd.Timestamp(a["time"]) < pd.Timedelta(hours=12) for a in state["sent"])
        hits = [h for h in hits if not h["wide"] or not told or abs(h["excess"]) >= UNEXPLAINED]
    return hits


KEPT = {}


def list_or_kept(session, now):
    """Yahoo's list; overnight only the last close and the names are needed from it, so the evening's one is enough."""
    if session == "night" and KEPT.get("late") and now - KEPT["at"] < pd.Timedelta(hours=11):
        return KEPT["qs"]
    KEPT.update(at=now, qs=big_quotes(), late=session in ("post", "night"))
    return KEPT["qs"]


# ---- what is coming ----
def results_ahead(start, end):
    """[(time in New York, ticker, name, 'results' and when)] for the giants and yann's names."""
    out = []
    for off in range(0, 1000, 100):
        d = yf.Calendars(start=start.date(), end=end.date()).get_earnings_calendar(market_cap=10e9, filter_most_active=False, limit=100, offset=off, force=True)
        for t, r in d.iterrows():
            if (r.get("Marketcap") or 0) < RESULTS_CAP and t not in ALSO or t == "GOOG" or "." in t or re.fullmatch(r"\w{4}[FY]", t):      # last: foreign shares outside the exchanges
                continue
            at = pd.Timestamp(r["Event Start Date"])
            at = (at.tz_localize("UTC") if at.tzinfo is None else at).tz_convert(NY)
            when = {"BMO": "before the open", "AMC": "after the close"}.get(str(r.get("Timing")), "")
            if start <= at < end:
                out.append((at, t, f"{names(t, r.get('Company'))[0]} ({t})", "results " + when))
        if len(d) < 100:
            break
    return out


def events_ahead(start, end):
    out = []
    for e in json.loads(EVENTS.read_text()):
        at = pd.Timestamp(e["when"])
        at = at.tz_localize(NY) if at.tzinfo is None else at.tz_convert(NY)
        if start <= at < end:
            out.append((at, e["ticker"], e["what"] + ("" if e.get("sure", True) else " (not confirmed)"), None if len(e["when"]) > 10 else "day"))
    return out


def agenda(now):
    """The evening before each trading day: tomorrow. On Sunday: the whole week. None when nothing is coming."""
    rome = now.tz_convert(ROME)
    first = rome.normalize() + pd.Timedelta(days=1)
    week = rome.weekday() == 6
    end = first + pd.Timedelta(days=6 if week else 1)
    a, b = first.tz_localize(None).tz_localize(NY), end.tz_localize(None).tz_localize(NY)      # days as New York counts them
    rows = events_ahead(a, b)
    try:
        rows += results_ahead(a, b)
    except Exception as e:
        print("results dates:", repr(e)[:200])
    if not rows:
        return None
    lines = []
    for day in sorted({r[0].date() for r in rows}):
        today = sorted((r for r in rows if r[0].date() == day), key=lambda r: r[0])
        if week:
            lines.append(f"\n{day:%a %b %-d}")
        lines += ["• " + text + ("" if when else f", {at.tz_convert(ROME):%a %H:%M} Rome") for at, _, text, when in today if not (when or "").startswith("results")]
        for part in ("results before the open", "results after the close", "results "):
            if who := [text for _, _, text, when in today if when == part]:
                lines.append(f"• {part.strip().capitalize()}: " + ", ".join(who))
    return ("📅 BIG DATES " + ("THIS WEEK" if week else f"TOMORROW ({first:%a %b %-d})") + "\n" + "\n".join(lines))


def soon(now, state):
    """One hour before an event that has an hour."""
    out = []
    for at, t, text, when in events_ahead(now, now + pd.Timedelta(minutes=65)):
        key = f"{t} {at.isoformat()}"
        if when is None and key not in state["reminded"]:
            state["reminded"].append(key)
            out.append(f"⏰ SOON: {text}\n{at.tz_convert(ROME):%H:%M} Rome")
    return out


def heads_up(now, state):
    rome = now.tz_convert(ROME)
    today = f"{rome:%Y-%m-%d}"
    if rome.hour >= 18 and rome.weekday() in (0, 1, 2, 3, 6) and state.get("agenda") != today:
        state["agenda"] = today
        if text := agenda(now):
            sc.notify(text)
    for text in soon(now, state):
        sc.notify(text)


# ---- running ----
def load():
    s = json.loads(STATE.read_text()) if STATE.exists() else {}
    return dict(sent=[], reminded=[], seen={}, asked={}) | s


def save(state):
    import subprocess
    state["sent"], state["reminded"] = state["sent"][-500:], state["reminded"][-50:]
    keep = {k: state[k] for k in ("sent", "reminded", "agenda", "iran") if k in state}
    if STATE.exists() and json.loads(STATE.read_text()) == keep:
        return
    STATE.write_text(json.dumps(keep, indent=1, ensure_ascii=False))
    run = lambda *a: subprocess.run(["git", *a], cwd=HERE, capture_output=True, text=True).returncode
    run("add", str(STATE))
    run("commit", "-m", "Update big news log")
    for _ in range(3):
        if run("pull", "--rebase", "-q") == 0 and run("push", "-q") == 0:
            return
        time.sleep(5)


def step(now, state):
    heads_up(now, state)
    try:
        for text in iran.run(search, TRUSTED, state, now):
            sc.notify(text)
    except Exception as e:
        print("iran:", repr(e)[:300])
    hits = check(now, state)
    for i in range(0, len(hits), 8):
        sc.notify(message(hits[i:i + 8], now))
    state["sent"] += hits
    save(state)


def second_starter(now, asked):
    """Gianno's jobs are started by Alfredo's loop. Were it down at that minute, a morning or a buy-back would be missed, so this loop asks again
    a little later. A job that is running already makes the second one wait, and its orders have fixed names: nothing trades twice."""
    ct = sc.session_close_time(now.date()) if now.weekday() < 5 else None
    if not ct:
        return
    m = now.hour * 60 + now.minute
    end = int(ct[:2]) * 60 + int(ct[3:5])
    for key, a, b, inputs in (("morning in", 8 * 60 + 42, 8 * 60 + 55, dict(hold="slip")), ("morning out", 11 * 60 + 20, 11 * 60 + 50, dict(hold="slip")),
                              ("day in", 9 * 60 + 10, 9 * 60 + 22, dict(play="true")), ("day out", end - 28, end - 6, dict(play="true")), ("close", end - 28, end - 6, dict(hold="close"))):
        if a <= m < b and (now.date(), key) not in asked and sc.start_job("desk.yml", **inputs):
            asked.add((now.date(), key))


def loop(max_minutes=320):
    t0, fails, state, asked = time.time(), 0, load(), set()
    while time.time() - t0 < max_minutes * 60:
        try:
            second_starter(pd.Timestamp.now(tz=NY), asked)
        except Exception as e:
            print("second starter:", repr(e)[:200])
        try:
            step(pd.Timestamp.now(tz=NY), state)
            fails = 0
        except Exception as e:
            fails += 1
            print("check failed:", repr(e)[:300])
        if fails == 15 or state.get("blind") == 40:      # say so instead of staying silent
            sc.notify("⚠️ Alfredo: the big news alert " + ("has had no prices" if fails == 15 else "cannot read the news") + " for a while. It keeps trying.")
            state["blind"] = 41
        time.sleep(EVERY)


def dry():
    now, state = pd.Timestamp.now(tz=NY), load()
    for text in iran.run(search, TRUSTED, state, now, dry=True):
        print(text)
    for coin in ("xyz:CL", "xyz:XYZ100"):
        try:
            print(coin, iran.hyperliquid_day(coin, now))
        except Exception as e:
            print(coin, repr(e)[:200])
    hits = check(now, state, dry=True)
    print(message(hits, now) if hits else "nothing to send")
    for d in range(0, 8):
        print(agenda(now + pd.Timedelta(days=d)) or f"no dates on day {d}")
    try:      # Yahoo's dates for results, a month ahead
        for at, _, text, when in sorted(results_ahead(now, now + pd.Timedelta(days=35)), key=lambda r: r[0]):
            print(f"{at:%b %d %H:%M}", text, when)
    except Exception as e:
        print("results dates:", repr(e))
    for t, alias in (("NVDA", ["Nvidia"]), ("ANT", ["Anthropic"])):      # does the news search answer from here?
        got = news_about(t, alias[0], now.tz_convert("UTC") - pd.Timedelta(days=1))
        print(t, len(got), "headlines, newest", max(got)[0] if got else None, {k: len(v) for k, v in judge(got, t, alias).items()})
        print("  filed:", tags.official(t, sc.last_close(now), now))
        print("  normal day:", swing(t, now))


if __name__ == "__main__":
    sc.load_env()
    if "--loop" in sys.argv:
        loop()
        if os.getenv("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write("chain=true\n")
    else:
        dry()
