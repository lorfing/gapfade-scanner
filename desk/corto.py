"""Corto reads (papers, quant blogs, trading firms), looks for oddities in the prices themselves,
and finds days and stocks that resemble each other. What he finds becomes ideas for Gianno."""
import hashlib, html, json, re, time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import numpy as np
import pandas as pd
import requests
from defusedxml import ElementTree as ET

import lab as L
import words

LIBRARY = [   # one shelf a shift, most cited first, then on to the next page
    "overnight stock returns", "intraday return patterns stocks", "short-term reversal stock returns", "momentum stock returns", "earnings announcement drift",
    "short selling stock returns", "closing auction prices", "opening price stock market anomaly", "stock price gaps", "turn of the month effect",
    "day of the week effect stock returns", "holiday effect stock returns", "stock market seasonality", "idiosyncratic volatility returns",
    "lottery stocks returns", "52-week high momentum", "abnormal trading volume returns", "index inclusion price effect", "ETF flows stock returns",
    "leveraged ETF rebalancing", "option expiration stock prices", "FOMC announcement stock returns", "macroeconomic announcement premium",
    "industry momentum", "lead-lag stock returns", "pairs trading", "retail investor attention stock returns", "investor sentiment stock returns",
    "news and stock returns", "analyst revisions stock returns", "insider trading returns", "share repurchase returns", "dividend month premium",
    "stock split returns", "IPO lockup expiration", "tax-loss selling January effect", "market timing trend following", "volatility managed portfolios",
    "VIX futures term structure returns", "liquidity shocks stock returns", "limits to arbitrage anomalies", "post-publication anomaly returns",
    "transaction costs of anomalies", "backtest overfitting", "stock return autocorrelation", "extreme returns reversal", "premarket trading", "after-hours trading"]
SOURCES = [   # (name, kind, address)
    ("arXiv", "paper", "https://export.arxiv.org/api/query?search_query=cat:q-fin.TR+OR+cat:q-fin.ST+OR+cat:q-fin.PM&sortBy=submittedDate&sortOrder=descending&max_results=80"),
    ("NBER", "paper", "https://www.nber.org/rss/new.xml"),
    ("New York Fed", "paper", "https://libertystreeteconomics.newyorkfed.org/feed/"),
    ("Quantpedia", "article", "https://quantpedia.com/feed/"),
    ("Alpha Architect", "article", "https://alphaarchitect.com/feed/"),
    ("Robot Wealth", "article", "https://robotwealth.com/feed/"),
    ("Alvarez Quant Trading", "article", "https://alvarezquanttrading.com/feed/"),
    ("Quantifiable Edges", "article", "https://quantifiableedges.com/feed/"),
    ("Ernie Chan", "article", "http://epchan.blogspot.com/feeds/posts/default"),
    ("Rob Carver", "article", "https://qoppac.blogspot.com/feeds/posts/default"),
    ("The Financial Hacker", "article", "https://financial-hacker.com/feed/"),
    ("QuantInsti", "article", "https://blog.quantinsti.com/rss/"),
    ("QuantRocket", "article", "https://www.quantrocket.com/blog/rss.xml"),
    ("Jonathan Kinlay", "article", "https://jonathankinlay.com/feed/"),
    ("Proof Trading", "firm", "https://medium.com/feed/prooftrading"),
    ("Jane Street", "firm", "https://blog.janestreet.com/feed.xml"),
]
WORTH = {"overnight": 14, "intraday": 12, "reversal": 14, "momentum": 10, "anomal": 12, "earnings": 8, "seasonal": 12,
         "short sell": 12, "short-sell": 12, "short interest": 12, "gap": 6, "open": 2, "closing auction": 14, "auction": 8,
         "stock return": 12, "equit": 6, "stock": 6, "strategy": 8, "strategies": 8, "trading": 5, "predict": 5, "return": 5,
         "backtest": 8, "transaction cost": 8, "retail": 6, "volatility": 4, "etf": 5, "rebalanc": 12, "lead-lag": 14, "drift": 8,
         "news": 6, "sentiment": 4, "pairs": 8, "mean reversion": 14, "mean-reversion": 14, "index inclusion": 12}
DULL = {"crypto": -15, "bitcoin": -15, "option pricing": -15, "insurance": -20, "pension": -10, "defi": -15, "stochastic control": -10,
        "webinar": -30, "course": -15, "discount": -25, "certificate": -15, "inflation": -6, "mortgage": -15, "podcast": -10}


ELSEWHERE = re.compile(r"china|chinese|india|japan|tokyo|australia|korea|taiwan|malaysia|singapore|hong kong|philippine|indonesia|thai|vietnam|pakistan|saudi|"
                       r"egypt|turk|poland|polish|europe|german|french|italian|spanish|brazil|africa|nigeria|emerging|frontier market|international market|"
                       r"countries|depositor?ary receipt|corporate bond|currenc(y|ies) |carry trade|foreign exchange|forex|\bfx\b", re.I)
RATING = 2          # a new number here rates everything still unread once more


def _clean(s, n):
    s = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(s or "")))).strip()
    return s if len(s) <= n else s[:n].rsplit(" ", 1)[0] + "…"


def _when(s):
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s) if "," in s[:5] else datetime.fromisoformat(s.replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).isoformat()
    except ValueError:
        return None


def score(title, text):
    """0-100: is there something in it for US stocks held a day to a few weeks?"""
    t, body = title.lower(), text.lower()
    if ELSEWHERE.search(t + " "):           # a market we do not trade: only worth it when nothing else is left
        return min(15, score(ELSEWHERE.sub(" ", t + " ").strip(), text) // 2)     # the space again, or a title ending in "currency" goes round forever
    s = sum(w * (2 if k in t else 1) for k, w in WORTH.items() if k in t or k in body)
    return int(max(0, min(100, s + sum(w * (2 if k in t else 1) for k, w in DULL.items() if k in t or k in body))))


def parse(name, kind, xml):
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:                       # some feeds contain stray control characters or bare "&"
        txt = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", xml.decode("utf-8", "replace"))
        root = ET.fromstring(re.sub(r"&(?!#?\w+;)", "&amp;", txt).encode())
    tag = lambda e: e.tag.rsplit("}", 1)[-1]
    out = []
    for e in root.iter():
        if tag(e) not in ("item", "entry"):
            continue
        f, link = {}, None
        for c in e:
            k = tag(c)
            if k == "link":
                href = c.get("href") or (c.text or "").strip()
                if href and (link is None or c.get("rel") == "alternate"):
                    link = href
            elif k not in f and (c.text or "").strip():
                f[k] = c.text
        title = _clean(f.get("title"), 240)
        if not title or not re.match(r"https?://", link or ""):
            continue
        body = _clean(f.get("summary") or f.get("description") or f.get("content") or f.get("encoded"), 900)
        out.append(dict(id=kind + "-" + hashlib.sha256(re.sub(r"v\d+$", "", link).encode()).hexdigest()[:14], kind=kind, source=name,
                        title=title, url=link, summary=body, score=score(title, body), status="new" if score(title, body) >= 20 else "ignored",
                        published_at=_when(f.get("published") or f.get("pubDate") or f.get("date") or f.get("updated"))))
    return out


def library(brain, shelves=LIBRARY, key="library", rate=None, prefix=""):
    """The back catalogue: decades of published papers (OpenAlex), one subject per shift."""
    st = brain.state(key) or dict(next=0)
    k = st["next"]
    subject, page = shelves[k % len(shelves)], k // len(shelves) + 1
    words = subject.split()
    while True:         # every word must be in the paper, so a long subject finds nothing: ask again with a word less
        works = json.loads(fetch("https://api.openalex.org/works", {
            "filter": f"title_and_abstract.search:{' '.join(words)},type:article|preprint,cited_by_count:>10", "sort": "cited_by_count:desc", "per-page": 25, "page": page}))
        if works["results"] or len(words) <= 2:
            break
        words.pop()
    subject = " ".join(words)
    rows = []
    for w in works["results"]:
        title, link = _clean(w.get("display_name"), 240), w.get("doi") or w.get("id")
        spots = sorted((i, word) for word, at in (w.get("abstract_inverted_index") or {}).items() for i in at)
        body = _clean(" ".join(word for _, word in spots), 900)
        if not title or not body:
            continue
        pts = (rate or score)(title, body)
        where = ((w.get("primary_location") or {}).get("source") or {}).get("display_name") or "OpenAlex"
        rows.append(dict(id=prefix + "paper-" + hashlib.sha256(link.encode()).hexdigest()[:14], kind="paper", source=where[:80], title=title, url=link, summary=body,
                         score=pts, status="new" if pts >= 30 else "ignored", published_at=w.get("publication_date")))
    brain.state(key, dict(next=k + 1, subject=subject, page=page, found=len(rows)))
    return rows, f"ok, {len(rows)} papers on {subject}"


def fetch(url, params=None):
    """arXiv and OpenAlex turn busy callers away for a moment, so ask again before giving up."""
    for wait in (5, 20, 45, 0):
        try:
            r = requests.get(url, params=params, timeout=40, headers={"User-Agent": "Mozilla/5.0 (compatible; feed reader)"})
        except (requests.Timeout, requests.ConnectionError):
            if not wait:
                raise
            time.sleep(wait)
            continue
        if r.status_code not in (429, 503) or not wait:
            break
        time.sleep(wait)
    r.raise_for_status()
    return r.content


def rerate(brain):
    """The unread pile keeps the points it once got, so after a change to the rating it is rated again."""
    if (brain.state("rating") or {}).get("n") == RATING:
        return 0
    import cappucino
    rows = brain.select("desk_research", where=[["status", "eq", "new"]])
    for x in rows:
        if x["kind"] in ("paper", "article"):
            x["score"] = (cappucino.rate if x["id"].startswith("cap-") else score)(x["title"], x["summary"] or "")
            x["status"] = "new" if x["score"] >= 30 else "ignored"
    brain.upsert("desk_research", rows)
    brain.state("rating", dict(n=RATING, rated=len(rows), left=sum(x["status"] == "new" for x in rows)))
    return len(rows)


def read(brain):
    """Fetch every source; new items only are stored. Returns (new items, health per source)."""
    known = {r["id"] for r in brain.select("desk_research", "id")}
    rows, health = {}, {}
    for name, kind, url in SOURCES:
        try:
            got = parse(name, kind, fetch(url))
            health[name] = f"ok, {len(got)} items"
            rows.update({x["id"]: x for x in got if x["id"] not in known})
        except Exception as e:
            health[name] = f"failed: {type(e).__name__} {str(e)[:80]}"
    shelves = (brain.state("focus") or {}).get("shelves")          # subjects the floor is digging into now
    for name, args in [("Library", ())] + ([("Focus library", (shelves, "library_focus"))] if shelves else []):
        try:
            got, health[name] = library(brain, *args)
            rows.update({x["id"]: x for x in got if x["id"] not in known})
        except Exception as e:
            health[name] = f"failed: {type(e).__name__} {str(e)[:80]}"
    brain.upsert("desk_research", list(rows.values()), ignore=True)
    return list(rows.values()), health


# ---- oddities in the prices (study years only, so the check years stay clean) ----
SCAN = ["ret1", "ret5", "ret20", "ret60", "momentum", "gap", "intraday", "close_in_range", "vol20", "rvol", "from_high", "from_low",
        "overnight20", "intraday20", "down_days", "up_days", "shock", "range", "squeeze", "rel5", "rel20", "max20"]
AFTER = [("the following night", "close", dict(at="open", days=1)), ("the following day, open to close", "open", dict(at="close", days=0)),
         ("the following week", "open", dict(at="close", days=4))]


def oddities(lab):
    """Sort liquid stocks by one thing known at the close, and see what the top and bottom tenth do next,
    against all liquid stocks. Returns (observation rows, ideas)."""
    p = lab.p
    end = int(np.searchsorted(p.dates, L.CHECK_FROM)) - 6
    ok = lab.eligible(L.MIN_DVOL)[L.WARM:end]
    found, looked = [], 0
    moves = {}
    for txt, entry, ex in AFTER:
        mv = lab._moves(dict(entry=entry, exit=ex))
        moves[txt] = mv[L.WARM + 1:end + 1] if entry == "open" else mv[L.WARM:end]
    for f in SCAN:
        x = np.where(ok, lab.feat(f)[L.WARM:end], np.nan)
        rank = pd.DataFrame(x).rank(axis=1, pct=True).to_numpy()
        for side, m in (("top", rank > 0.9), ("bottom", rank <= 0.1)):
            has = m.any(1)
            if not has.any():
                continue
            edge = np.where(m[has], x[has], np.nan)
            lim = float(np.median(np.nanmin(edge, 1) if side == "top" else np.nanmax(edge, 1)))
            for txt, entry, ex in AFTER:
                looked += 1
                r = np.clip(moves[txt], -60, 60)
                with np.errstate(all="ignore"):
                    n = (m & np.isfinite(r)).sum(1)
                    d = np.where(n >= 5, np.nansum(np.where(m, r, 0), 1) / np.maximum(n, 1) - np.nanmean(np.where(ok, r, np.nan), 1), np.nan)
                df = pd.DataFrame(dict(t=np.arange(len(d)), v=d)).dropna()
                t = L.tstat(df, "v", ex["days"])
                if abs(t) >= 4.5:
                    found.append(dict(f=f, side=side, txt=txt, entry=entry, ex=ex, avg=float(df.v.mean()), t=t, lim=lim, days=len(df)))
    found.sort(key=lambda o: -abs(o["avg"]))
    rows, ideas = [], []
    for o in found[:14]:
        big = abs(o["avg"]) > L.CALM_COST
        name = words.F[o["f"]]
        rid = f"obs-{o['f']}-{o['side']}-{o['ex']['at']}{o['ex']['days']}"
        rows.append(dict(id=rid, kind="observation", source="Alpaca prices 2016-2023", score=int(min(100, abs(o["t"]) * 8)),
                         title=f"Stocks with the {'highest' if o['side'] == 'top' else 'lowest'} {name} {'beat' if o['avg'] > 0 else 'lagged'} the market {o['txt']}",
                         summary=f"The {o['side']} tenth of liquid stocks moved {o['avg']:+.2f}% against the average stock, over {o['days']} days. Strength {o['t']:.1f}, one of {looked} things checked.",
                         takeaway="Big enough to pay for trading costs, sent to Gianno." if big else "Real, but smaller than the cost of trading it.",
                         status="used" if big else "read", data=o))
        if big:
            op = (">" if o["side"] == "top" else "<")
            ideas.append(dict(name=f"{'Highest' if o['side'] == 'top' else 'Lowest'} {name}, {'buy' if o['avg'] > 0 else 'short'}",
                              why="", research_ids=[rid],
                              spec=dict(side="long" if o["avg"] > 0 else "short", entry=o["entry"], exit=o["ex"], when=[[o["f"], op, round(o["lim"], 2)]],
                                        rank=[o["f"], "high" if o["side"] == "top" else "low"], max_per_day=20)))
    return rows, ideas[:6], looked


def twins(lab):
    """Which past days looked like today, and which stocks that normally move together just came apart."""
    p, T = lab.p, len(lab.p.dates)
    day = str(p.dates[-1].date())
    cols = ["ret1", "ret5", "ret20", "ret60", "vol20", "from_high"]
    X = np.column_stack([lab.market("spy." + c) for c in cols] + [lab.market("breadth")])
    old = np.arange(L.WARM, min(T - 60, int(np.searchsorted(p.dates, L.FINAL_FROM)) - 6))
    z = (X - np.nanmean(X[old], 0)) / np.nanstd(X[old], 0)
    dist = np.sqrt(((z[old] - z[-1]) ** 2).sum(1))
    pick = []
    for i in old[np.argsort(np.where(np.isfinite(dist), dist, np.inf))]:
        if all(abs(i - j) > 10 for j in pick):
            pick.append(int(i))
        if len(pick) == 10:
            break
    spy = p.c[:, p.ix["SPY"]]
    after = [(spy[i + 5] / spy[i] - 1) * 100 for i in pick]
    up = sum(a > 0 for a in after)
    rows = [dict(id=f"sim-day-{day}", kind="similarity", source="Alpaca prices", score=40, published_at=None,
                 title=f"{day} looks most like {p.dates[pick[0]]:%B %-d, %Y}",
                 summary=f"Of the 10 most similar days since 2017, the S&P 500 was higher a week later in {up}, moving {np.mean(after):+.1f}% on average.",
                 takeaway="Background only: 10 days are far too few to trade on.", status="read",
                 data=dict(days=[dict(day=str(p.dates[i].date()), next_week=round(float(a), 2)) for i, a in zip(pick, after)]))]
    r = lab.feat("ret1")[-251:]
    dv = np.where(lab.eligible(100e6)[-1] & np.isfinite(r).all(0), lab.feat("dvol20")[-1], -1)
    top = np.argsort(-dv)[:600]
    top = top[dv[top] > 0]
    c = np.corrcoef(r[:-5, top].T)
    i, j = np.nonzero(np.triu(c, 1) > 0.8)
    wk = r[-5:, top].sum(0)
    sd = np.array([np.std(r[:-5, top[a]] - r[:-5, top[b]]) for a, b in zip(i, j)]) * 5 ** 0.5 if len(i) else np.array([])
    gap = (wk[i] - wk[j]) / sd if len(i) else sd
    seen = set()
    for k in np.argsort(-np.abs(gap)):
        a, b = p.syms[top[i[k]]], p.syms[top[j[k]]]
        if abs(gap[k]) < 2.5 or len(rows) > 5:
            break
        if a in seen or b in seen:
            continue
        seen |= {a, b}
        hi, lo = (a, b) if gap[k] > 0 else (b, a)
        rows.append(dict(id=f"sim-{'-'.join(sorted((a, b)))}-{day}", kind="similarity", source="Alpaca prices", score=int(min(100, abs(gap[k]) * 14)),
                         title=f"{a} and {b} usually move together, and just came apart",
                         summary=f"{hi} beat {lo} by {abs(wk[i[k]] - wk[j[k]]):.1f}% in five days, {abs(gap[k]):.1f} times their normal drift. They moved together {c[i[k], j[k]]:.0%} over the past year.",
                         takeaway="Check for news on one of them before reading anything into it.", status="read", data=dict(pair=[a, b])))
    return rows
