"""
TRUMP / IRAN alert: one Telegram message when the story really turns, day and night, weekends and holidays too.
Runs inside the loop of bignews.py. Alert only.

The war fills the news every day, so single articles say nothing. A turn = OUTLETS different outlets with the same kind of headline
within HOURS hours. Tried on Google News, Dec 13-30 2026: ordinary days had 0-5 outlets per kind; "no immediate plan" (Dec 21-23) had
16-36 and "Trump weighs strikes" (Dec 30) had 58. March to November: it fires on the days of real strikes and of the April truce.
A kind that was told stays quiet until it has been out of the news for QUIET hours (strikes: once a day while they go on).
"""
import re

import pandas as pd
import requests
import yfinance as yf

HOURS = 3
OUTLETS = {"strike": 6, "iran": 8, "threat": 8, "ease": 8, "hormuz": 6}
QUIET = pd.Timedelta(hours=12)
AGAIN = pd.Timedelta(hours=24)
SEARCHES = ("Trump Iran strikes", "Iran")
LABEL = {"strike": "💥 STRIKES ON IRAN", "iran": "🚀 IRAN ATTACKS", "threat": "⚠️ New strikes on Iran being weighed or threatened",
         "ease": "🕊 Tension easing: truce, deal or strikes off", "hormuz": "🚢 Hormuz closing or reopening"}

WHO = r"\b(US|U\.S\.|America|American forces|Trump|Pentagon|Israel|IDF)\b"
STRIKE = re.compile(WHO + r".{0,40}\b((launch(es|ed)?|begins?|began|resumes?|resumed|orders?|ordered|announces?|announced|carr(y|ies|ied) out|conducts?)\b.{0,40}"
                    r"\b(strikes?|attacks?|bombing|operations?)\b.{0,25}\b(Iran|Tehran|Iranian)|(strikes?|struck|bombs?|bombed|hits?|attacks?|attacked|pounds?)\s+(\w+\s+){0,2}"
                    r"(Iran|Tehran|Iranian|Isfahan|Natanz|Fordow|Kharg))\b|\b(explosions?|blasts?|airstrikes?|strikes|bombs|Explosions?|Blasts?|Airstrikes?|Strikes)\b.{0,15}"
                    r"\b(rock|hit|heard|in|near|pound|shake|target)\b.{0,15}\b(Tehran|Iran|Isfahan)\b")
IRAN = re.compile(r"\bIran(ian)?\b.{0,25}\b(launch(es|ed)|fires?|fired|strikes|struck|attacks|attacked|hits|retaliates?)\b.{0,50}"
                  r"\b(Israel|US|U\.S\.|American|Kuwait|Saudi|UAE|Emirates|Qatar|Bahrain|missiles?)\b")
THREAT = re.compile(r"\b(Trump|US|U\.S\.|Israel|Pentagon)\b.{0,60}\b(weigh\w*|mull\w*|consider\w*|threatens?|vows?|prepar\w*|ready|high alert|readiness)\b.{0,70}"
                    r"\b(strikes?|attacks?|military action|war|bomb\w*)\b", re.I)
EASE = re.compile(r"\b(no (immediate |current )?plans?|cancel\w*|calls? off|called off|cease-?fire|truce|peace (deal|agreement)|deal (reached|agreed|close|signed|pending)|"
                  r"agree[sd]? to|pauses?|rules out|ruled out|backs? (off|down)|direct talks)\b", re.I)
NOT_EASE = re.compile(r"\b(reject\w*|teeter\w*|violat\w*|threaten\w*|test(s|ing)|fail\w*|collaps\w*|breaks?|broken|ignores?|dismiss\w*|despite|end of|no serious|weigh\w*|mull\w*)\b", re.I)
HORMUZ = re.compile(r"\b(clos(es?|ed|ing)|shuts?|blocks?|seals?|reopen\w*)\b.{0,40}\bHormuz\b|\bHormuz\b.{0,30}\b(closed|shut|blocked|reopen\w*)\b", re.I)
HEDGE = re.compile(r"\b(weigh\w*|mull\w*|consider\w*|could|may|might|would|will|plans?|planned|threat\w*|warn\w*|if|whether|possible|potential|prospect|risks?|ready|readiness|"
                   r"cancel\w*|claims? he|denies|reject\w*|Cuba|Iraq|Iran-backed|Iranian-backed|proxies|up to Israel|discuss\w*|urges?|no urgency)\b", re.I)
NOISE = re.compile(r"\b(opinion|analysis|blogs?|podcast|video|watch|photos?|explain\w*|fact-check\w*|what (to|we|does|do|it|could)|who|why|how|timeline|guide|top \d+|poll|review|live|"
                   r"years?|history|editorial|letter|stocks? to|celebrat\w*|democrats|senate|congress|epstein)\b|\?", re.I)
ABOUT = re.compile(r"\b(Iran\w*|Tehran|Hormuz)\b")


def kind_of(title):
    if not ABOUT.search(title) or NOISE.search(title):
        return None
    if EASE.search(title):
        return None if NOT_EASE.search(title) else "ease"
    if HEDGE.search(title):
        return "threat" if THREAT.search(title) else None
    for kind, rx in (("hormuz", HORMUZ), ("strike", STRIKE), ("iran", IRAN), ("threat", THREAT)):
        if rx.search(title):
            return kind
    return None


def count(items):
    """{kind: {outlet: (time, title)}}, the newest title of each outlet."""
    by = {}
    for at, title, outlet in sorted(items):
        if k := kind_of(title):
            by.setdefault(k, {})[outlet] = (at, title)
    return by


def turns(by, state, now):
    """The kinds to tell now. state["iran"] = {kind: [last told, last seen hot]}."""
    st, new = state.setdefault("iran", {}), []
    for kind, outlets in by.items():
        if len(outlets) < OUTLETS[kind]:
            continue
        told, hot = (pd.Timestamp(x) for x in st.get(kind, ["2000-01-01T00:00Z"] * 2))
        if now - hot > QUIET or (kind == "strike" and now - told > AGAIN):
            new.append(kind)
            st[kind] = [now.isoformat(timespec="minutes")] * 2
        elif now - hot > pd.Timedelta(hours=1):       # not every round: each change is a commit
            st[kind] = [st[kind][0], now.isoformat(timespec="minutes")]
    return new


def yahoo_day(symbol, now):
    d = yf.Ticker(symbol).history(period="5d", interval="5m")["Close"].dropna()
    if now - d.index[-1] > pd.Timedelta(minutes=40):
        return None                                    # that market is closed
    return float(d.iloc[-1] / d[d.index <= now - pd.Timedelta(hours=24)].iloc[-1] - 1) * 100


def hyperliquid_day(coin, now):
    """Oil and Nasdaq trade there day and night, also at weekends."""
    ms = int(now.timestamp() * 1000)
    r = requests.post("https://api.hyperliquid.xyz/info", timeout=15,
                      json=dict(type="candleSnapshot", req=dict(coin=coin, interval="1h", startTime=ms - 25 * 3600_000, endTime=ms)))
    r.raise_for_status()
    c = r.json()
    return (float(c[-1]["c"]) / float(c[0]["c"]) - 1) * 100


def markets(now):
    out = []
    for name, symbol, coin in (("Oil", "CL=F", "xyz:CL"), ("Nasdaq", "NQ=F", "xyz:XYZ100")):
        for source in (lambda: yahoo_day(symbol, now), lambda: hyperliquid_day(coin, now)):
            try:
                v = source()
            except Exception as e:
                print("market:", name, repr(e)[:150])
                continue
            if v is not None:
                out.append(f"{name} {v:+.1f}%")
                break
    return "📊 " + ", ".join(out) + " in 24 hours" if out else ""


def message(kind, outlets, trusted, now):
    outlet = next((o for o in trusted if o in outlets), None) or max(outlets, key=lambda o: outlets[o][0])
    return "\n".join(x for x in (f"🚨 TRUMP / IRAN\n{now.tz_convert('Europe/Rome'):%a %H:%M} Rome\n", LABEL[kind],
                                 f"📰 {outlets[outlet][1][:140]} ({outlet})", markets(now)) if x)


def run(search, trusted, state, now, dry=False):
    """search(words, since) -> [(time, title, outlet)]. Returns the messages to send."""
    since, items = now.tz_convert("UTC") - pd.Timedelta(hours=HOURS), []
    for words in SEARCHES:
        items += search(words, since)
    by = count(items)
    if dry:
        print(f"iran: {len(items)} headlines, " + ", ".join(f"{k} {len(v)}" for k, v in by.items()))
    return [message(k, by[k], trusted, now) for k in turns(by, state, now)]
