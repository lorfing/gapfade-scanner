"""Ten years of official company filings from the US regulator (SEC), with the minute each one became public.

Free, no key: https://data.sec.gov. A results release, a signed deal, a share sale: all have to be filed, so this
says which jumps had real company news behind them, back to 2016. (Alpaca's own news only goes back to Apr 2026.)

Which company was behind a ticker on a given day: today's tickers, a public list of tickers from 2021 and 2025, the ticker
companies put in their file names since about 2019, and for the rest the company name.
"""
import json, re, threading, time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import requests

import prices as P

UA = {"User-Agent": "stock-research/1.0", "Accept-Encoding": "gzip, deflate"}
PER_SEC = 5                                        # SEC allows 10
LISTS = [f"https://raw.githubusercontent.com/jadchaar/sec-cik-mapper/{v}/mappings/stocks/ticker_to_cik.json" for v in ("e58c70f6d75f83bd0f2c347b7162a1b6b3d87df5",
         "7883b83389836f9bba9bdfe53031467235746334")]
SINCE = "2015-06-01"
REFRESH_DAYS = 14
RESULTS, DEAL, SALE, SHELF, PRIVATE, OTHER, FOREIGN, BID = (1 << i for i in range(8))
FORMS = {"424B5": SALE, "424B4": SALE, "S-3": SHELF, "S-3ASR": SHELF, "F-3": SHELF, "F-3ASR": SHELF,
         "425": BID, "SC TO-T": BID, "SC 14D9": BID, "6-K": FOREIGN}
ITEMS = {"2.02": RESULTS, "1.01": DEAL, "2.01": DEAL, "3.02": PRIVATE}
_gate, _next = threading.Lock(), [0.0]


def fetch(url):
    for attempt in range(4):
        with _gate:
            wait = _next[0] - time.time()
            _next[0] = max(time.time(), _next[0]) + 1 / PER_SEC
        if wait > 0:
            time.sleep(wait)
        try:
            r = requests.get(url, headers=UA, timeout=40)
        except requests.RequestException:
            time.sleep(5)
            continue
        if r.status_code == 404:
            return None
        if r.status_code in (403, 429) or r.status_code >= 500:
            time.sleep(30 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("SEC did not answer after 4 tries")


def kind(form, items):
    """What a filing is, as flags. 0 = not interesting here."""
    if form.startswith("8-K"):
        k = 0
        for i in (items or "").split(","):
            k |= ITEMS.get(i.strip(), 0)
        return k or OTHER
    return FORMS.get(form.removesuffix("/A"), 0)


def digest(block):
    """One page of a company's filing list -> (minute, flags) rows and the tickers used in its file names."""
    rows, tick = [], {}
    for form, at, items, doc in zip(block["form"], block["acceptanceDateTime"], block["items"], block["primaryDocument"]):
        if at < SINCE:
            continue
        k = kind(form, items)
        if k:
            rows.append((int(pd.Timestamp(at).timestamp() // 60), k))
        m = re.match(r"([a-z]{1,5})-?(20\d{6})", doc or "") if form[:4] in ("10-K", "10-Q", "8-K", "20-F") else None
        if m:
            a, b = tick.get(m[1].upper(), (at[:10], at[:10]))
            tick[m[1].upper()] = (min(a, at[:10]), max(b, at[:10]))
    return rows, tick


def company(cik):
    j = fetch(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
    if j is None:
        return cik, None, []
    rows, tick = digest(j["filings"]["recent"])
    for f in j["filings"]["files"]:
        if f["filingTo"] >= SINCE:
            more, t = digest(fetch("https://data.sec.gov/submissions/" + f["name"]) or dict(form=[], acceptanceDateTime=[], items=[], primaryDocument=[]))
            rows += more
            for s, (a, b) in t.items():
                a0, b0 = tick.get(s, (a, b))
                tick[s] = (min(a, a0), max(b, b0))
    return cik, dict(name=j["name"], tickers=[t.upper() for t in j.get("tickers") or [] if t], used=tick, at=time.time()), rows


def plain(name):
    n = re.split(r"\b(common|class|ordinary|american depositary|depositary|adr|ads|shares?)\b", name.lower())[0]
    n = re.sub(r"/[a-z]{2,3}/?|[^a-z0-9 ]", " ", n)
    n = re.sub(r"\b(inc|corp|corporation|incorporated|co|company|ltd|limited|plc|holdings?|group|the|lp|llc|nv|sa|ag|trust|new)\b", " ", n)
    return " ".join(n.split())


def candidates(syms, log):
    """{company number: [tickers it may have had]}"""
    want, out, seen = set(syms), {}, set()
    for u in LISTS:
        r = requests.get(u, timeout=60)
        r.raise_for_status()
        for s, c in r.json().items():
            if s in want:
                out.setdefault(int(c), set()).add(s)
                seen.add(s)
    names = {}
    for q in range(2016, pd.Timestamp.now().year + 1):
        for part in (f"CY{q}Q1I", f"CY{q}Q3I"):
            j = fetch(f"https://data.sec.gov/api/xbrl/frames/us-gaap/Assets/USD/{part}.json")
            for x in (j or {}).get("data", []):
                names.setdefault(plain(x["entityName"]), set()).add(x["cik"])
    for status in ("active", "inactive"):
        for a in P.get("https://paper-api.alpaca.markets/v2/assets", status=status, asset_class="us_equity"):
            hit = names.get(plain(a.get("name") or "")) if a["symbol"] in want else None
            if hit and len(hit) <= 3:
                for c in hit:
                    out.setdefault(c, set()).add(a["symbol"])
                    seen.add(a["symbol"])
    log(f"filings: {len(out)} companies for {len(seen)} of {len(want)} tickers")
    return {c: sorted(s) for c, s in out.items()}


class Store:
    FILE, INFO = "filings.npz", "filings.json"

    def __init__(self):
        self.info, self.who, self.cik, self.min, self.kind = {}, {}, np.empty(0, "int32"), np.empty(0, "int32"), np.empty(0, "uint8")
        if (P.HOME / self.INFO).exists():
            j = json.loads((P.HOME / self.INFO).read_text())
            self.info, self.who = {int(k): v for k, v in j["info"].items()}, {int(k): v for k, v in j["who"].items()}
            self.who_at = j["who_at"]
            z = np.load(P.HOME / self.FILE)
            self.cik, self.min, self.kind = z["cik"], z["min"], z["kind"]

    def save(self):
        P.HOME.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(P.HOME / self.FILE, cik=self.cik, min=self.min, kind=self.kind)
        (P.HOME / self.INFO).write_text(json.dumps(dict(info=self.info, who=self.who, who_at=self.who_at)))

    def missing(self):
        return [c for c in self.who if c not in self.info]

    def update(self, syms, minutes, log=print):
        """Fetch what is new or old, for at most so many minutes. Continues where it stopped."""
        stop = time.time() + minutes * 60
        if not self.who or time.time() - self.who_at > 30 * 86400:
            self.who, self.who_at = candidates(syms, log), time.time()
        old = sorted((c for c in self.who if c in self.info and time.time() - self.info[c]["at"] > REFRESH_DAYS * 86400), key=lambda c: self.info[c]["at"])
        todo = self.missing() + old[:700]
        got = {}
        with ThreadPoolExecutor(6) as pool:
            for i in range(0, len(todo), 60):
                if time.time() > stop:
                    break
                for c, info, rows in pool.map(company, todo[i:i + 60]):
                    got[c] = rows
                    self.info[c] = info or dict(name="", tickers=[], used={}, at=time.time())
                if i % 600 == 0:
                    log(f"filings of {i} of {len(todo)} companies")
        if got:
            keep = ~np.isin(self.cik, list(got))
            add = [(c, m, k) for c, rows in got.items() for m, k in rows]
            cols = np.array(add, "int64").reshape(-1, 3)
            self.cik = np.concatenate([self.cik[keep], cols[:, 0]]).astype("int32")
            self.min = np.concatenate([self.min[keep], cols[:, 1]]).astype("int32")
            self.kind = np.concatenate([self.kind[keep], cols[:, 2]]).astype("uint8")
            self.save()
        return not self.missing()

    def owners(self, syms):
        """{ticker: [(company, last day it had the ticker), ...]} in time order: tickers get reused."""
        own = {}
        for c, maybe in self.who.items():
            i = self.info.get(c)
            if not i or not i["name"]:
                continue
            for s in set(maybe) | set(i["tickers"]) | set(i["used"]):
                if s in i["tickers"]:
                    last = "9999"
                elif s in i["used"]:
                    last = i["used"][s][1]
                elif i["tickers"] or i["used"]:
                    continue                       # the company is known under another ticker: a wrong guess
                else:
                    last = "0000"                  # only a guess by list or name, used when nothing better exists
                own.setdefault(s, []).append((last, c))
        out = {}
        for s in syms:
            x = sorted(own.get(s, []))
            sure = [y for y in x if y[0] != "0000"]
            guess = [y for y in x if y[0] == "0000"]
            out[s] = [(c, last) for last, c in sure] or [(c, "9999") for _, c in guess[-1:]]
        return out


def table(store, panel):
    """For each day and stock, what was public at 9:25 New York time. {feature: days x stocks}"""
    T, N = panel.c.shape
    ny = lambda d, hm: pd.DatetimeIndex([f"{x.date()} {hm}" for x in d]).tz_localize("America/New_York").tz_convert("UTC").tz_localize(None).values.astype("datetime64[m]").astype("int64")
    shut, now = ny(panel.dates, "16:00"), ny(panel.dates, "09:25")
    lo = np.concatenate([[now[0] - 1440], shut[:-1]])
    order = np.lexsort((store.min, store.cik))
    cik, mins, kinds = store.cik[order], store.min[order].astype("int64"), store.kind[order]
    names = ("filing", "results", "deal", "sale", "shelf", "sales1y", "since_results", "known")
    out = {k: np.zeros((T, N), "float32") for k in names}
    out["since_results"][:] = np.nan
    days = panel.dates.strftime("%Y-%m-%d").to_numpy()
    for s, who in store.owners(panel.syms).items():
        j, a = panel.ix[s], 0
        for c, last in who:
            b = int(np.searchsorted(days, last, "right")) if last != "9999" else T
            i0, i1 = np.searchsorted(cik, [c, c + 1])
            m, k = mins[i0:i1], kinds[i0:i1]
            if b > a and len(m):
                r = slice(a, b)
                n = lambda flag, x: np.searchsorted(m[(k & flag) > 0], x, "right")
                tonight = lambda flag: (n(flag, now[r]) > n(flag, lo[r])).astype("float32")
                out["filing"][r, j] = tonight(RESULTS | DEAL | SALE | PRIVATE | OTHER | FOREIGN | BID)
                out["results"][r, j], out["deal"][r, j], out["sale"][r, j] = tonight(RESULTS), tonight(DEAL | BID), tonight(SALE | PRIVATE)
                out["shelf"][r, j] = n(SHELF, now[r]) > n(SHELF, now[r] - 3 * 525600)       # a shelf is good for 3 years
                out["sales1y"][r, j] = n(SALE, now[r]) - n(SALE, now[r] - 525600)
                res = m[(k & RESULTS) > 0]
                if len(res):
                    at = np.searchsorted(res, now[r], "right") - 1
                    out["since_results"][r, j] = np.where(at >= 0, (now[r] - res[np.maximum(at, 0)]) / 1440, np.nan)
                # silence only means something while the company was filing
                out["known"][r, j] = (now[r] >= m[0]) & (now[r] <= m[-1] + 200 * 1440)
            a = max(a, b)
    for f in ("filing", "results", "deal", "sale", "shelf", "sales1y"):
        out[f][out["known"] == 0] = np.nan         # unknown is not the same as "nothing filed"
    return out


def copycats(lab, tab, n=5, least=0.5):
    """peer_gap: this morning's biggest gap among a stock's 5 closest companions. star_gap: the same, but only
    companions that filed official news overnight. Companions = the most similar daily moves (market taken out) over the
    120 days to the end of the month before."""
    p = lab.p
    T, N = p.c.shape
    r = lab.feat("ret1") - lab.feat("ret1")[:, [p.ix["SPY"]]]
    gap = np.nan_to_num(lab.feat("gap"), nan=-99)
    star = np.where(np.nan_to_num(tab["filing"]) > 0, gap, -99)
    ok = lab.eligible(20e6)
    out = {k: np.full((T, N), np.nan, "float32") for k in ("peer_gap", "star_gap")}
    ym = np.asarray(p.dates.year * 12 + p.dates.month)
    for t0 in np.flatnonzero(np.diff(ym)) + 1:
        t1 = t0 + int(np.argmax(np.append(ym[t0:] != ym[t0], True)))
        if t0 < 125:
            continue
        w = r[t0 - 120:t0]
        js = np.flatnonzero(ok[t0 - 1] & np.isfinite(w).all(0))
        x = np.clip(w[:, js], -10, 10)
        x = (x - x.mean(0)) / np.maximum(x.std(0), 1e-6)
        c = x.T @ x / len(x)
        np.fill_diagonal(c, -1)
        c[c > 0.97] = -1                           # two share classes of the same company
        k = min(n, len(js) - 1)
        if k < 1:
            continue
        best = np.argpartition(-c, k - 1, axis=1)[:, :k]
        near = np.take_along_axis(c, best, 1) >= least
        for name, g in (("peer_gap", gap), ("star_gap", star)):
            v = np.where(near[None], g[t0:t1][:, js[best]], -99).max(2)
            out[name][t0:t1, js] = np.where(v > -99, v, 0)      # no companion, or none with news: 0
    return out


FEATURES = {"filing", "results", "deal", "sale", "shelf", "sales1y", "since_results", "peer_gap", "star_gap"}


def attach(lab, store):
    """Give the bench the new features. They are this morning's, like the gap."""
    tab = table(store, lab.p)
    tab.update(copycats(lab, tab))
    lab._f.update({k: tab[k] for k in FEATURES})
    lab.filed = tab["known"]
