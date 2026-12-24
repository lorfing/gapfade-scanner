import collections, os, sys, requests
sys.path.insert(0, "desk")
import prices as P
N = "https://data.alpaca.markets/v1beta1/news"
def q(**p):
    P.polite_wait()
    r = requests.get(N, headers=P.headers(), params=p, timeout=40)
    return r.json() if r.ok else (print(r.status_code, r.text[:200]) or {"news": []})
for lo in ("2015-01-01", "2019-01-01", "2022-01-01", "2024-01-01", "2025-01-01"):
    n = q(start=lo + "T00:00:00Z", limit=1, sort="asc")["news"]; print("first after", lo, [(x["created_at"], x["source"]) for x in n])
    n = q(start=lo + "T00:00:00Z", limit=1, sort="asc", symbols="AAPL")["news"]; print("   AAPL", [(x["created_at"], x["source"]) for x in n])
for d in ("2025-06-10", "2025-09-10", "2025-12-10", "2026-03-10", "2026-06-10", "2026-09-10", "2026-12-17"):
    n = q(start=d + "T10:00:00Z", end=d + "T14:00:00Z", limit=50)["news"]
    print(d, len(n), collections.Counter(x["source"] for x in n), n and n[-1]["created_at"], "symbols/story", sum(len(x["symbols"]) for x in n) / max(len(n), 1))
n = q(limit=50)["news"]; print("latest", n[0]["created_at"], collections.Counter(x["source"] for x in n), "with text", sum(bool(x.get("content")) for x in n))
n = q(symbols="MRNA", start="2026-12-16T21:00:00Z", end="2026-12-17T14:30:00Z", limit=50)["news"]; print("MRNA", len(n), [(x["created_at"], x["headline"][:70], len(x["content"])) for x in n[-3:]])
