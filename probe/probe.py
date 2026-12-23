"""Which free data sources answer from a GitHub runner? Prints status and shapes only."""
import json, os, sys, time
import requests
sys.path.insert(0, "desk")
import prices as P
UA = {"User-Agent": "stock-research/1.0", "Accept-Encoding": "gzip, deflate"}
BR = {"User-Agent": "Mozilla/5.0 (compatible; feed reader)", "Accept": "application/json"}

def t(name, url, h=UA, f=lambda r: r.text[:150], **p):
    try:
        r = requests.get(url, headers=h, params=p, timeout=40)
        print(name, r.status_code, len(r.content), "|", f(r) if r.ok else r.text[:150].replace("\n", " "))
    except Exception as e:
        print(name, "ERR", repr(e)[:200])

N = "https://data.alpaca.markets/v1beta1/news"
for y in range(2015, 2027):
    P.polite_wait()
    t(f"news {y}", N, P.headers(), lambda r: f"{len(r.json()['news'])} next={bool(r.json().get('next_page_token'))} first={r.json()['news'][:1] and (r.json()['news'][0]['created_at'], r.json()['news'][0]['source'], sorted(r.json()['news'][0]))}",
      start=f"{y}-05-10T20:00:00Z", end=f"{y}-05-11T13:25:00Z", limit=50, symbols="AAPL,MSFT,TSLA,AMD,BAC", sort="asc")
P.polite_wait()
r = requests.get(N, headers=P.headers(), params=dict(limit=50), timeout=30); print("headers", {k: v for k, v in r.headers.items() if "ate" in k})
t("sec tickers", "https://www.sec.gov/files/company_tickers.json", f=lambda r: len(r.json()))
t("sec sub", "https://data.sec.gov/submissions/CIK0001682852.json", f=lambda r: (list(r.json()["filings"]["recent"]), len(r.json()["filings"]["recent"]["form"]), r.json()["filings"]["files"], r.json()["filings"]["recent"]["acceptanceDateTime"][:2]))
t("sec lookup", "https://www.sec.gov/Archives/edgar/cik-lookup-data.txt")
t("sec feed", "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&count=5&output=atom")
t("sec form.idx", "https://www.sec.gov/Archives/edgar/full-index/2018/QTR2/form.idx")
t("nasdaq earnings", "https://api.nasdaq.com/api/calendar/earnings", {**BR, "User-Agent": "Mozilla/5.0"}, date="2027-01-28", f=lambda r: str(r.json())[:600])
t("halts", "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts")
t("finra shvol 2018", "https://cdn.finra.org/equity/regsho/daily/CNMSshvol20180605.txt")
t("finra shvol 2024", "https://cdn.finra.org/equity/regsho/daily/CNMSshvol20240605.txt")
t("finra shvol 2026", "https://cdn.finra.org/equity/regsho/daily/CNMSshvol20261221.txt")
t("apewisdom", "https://apewisdom.io/api/v1.0/filter/all-stocks/page/1", f=lambda r: str(r.json())[:400])
t("stocktwits", "https://api.stocktwits.com/api/2/trending/symbols.json", f=lambda r: str(r.json())[:200])
t("wiki", "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/Moderna/daily/20261201/20261222", f=lambda r: len(r.json()["items"]))
t("ftd", "https://www.sec.gov/files/data/fails-deliver-data/cnsfails202611a.zip", f=lambda r: "zip")
p = P.Panel.load()
if p is not None:
    import numpy as np, lab as L
    l = L.Lab(p); g = l.feat("gap"); ok = np.vstack([np.zeros((1, g.shape[1]), bool), l.eligible(L.MIN_DVOL)[:-1]])
    cut = int(np.searchsorted(p.dates, L.FINAL_FROM))
    print("panel", p.c.shape, p.dates[-1])
    for k in (3, 4, 5, 8): 
        m = ok[:cut] & (abs(g[:cut]) >= k); print("gap", k, m.sum(), m.any(1).sum(), "up", (ok[:cut] & (g[:cut] >= k)).sum())
