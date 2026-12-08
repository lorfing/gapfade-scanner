#!/usr/bin/env python3
"""
Gap-fade scanner (prototype). Finds US stocks trading well above yesterday's
close in the pre-market / after-hours session, and that are still rising.
Data: Yahoo Finance via the open-source `yfinance` library (free, delayed,
no 20:00-04:00 ET overnight session). Alerts: console + optional Telegram and/or WhatsApp (CallMeBot).

Not financial advice. This only flags candidates; it does not trade.

Setup (on your computer):
    pip install yfinance pandas requests
    export TELEGRAM_BOT_TOKEN=...   # optional, from @BotFather
    export TELEGRAM_CHAT_ID=...     # optional, your chat id
    export WHATSAPP_PHONE=+39...    # optional, your number (CallMeBot, free)
    export CALLMEBOT_APIKEY=...     # optional, key CallMeBot sends you
    python scanner.py               # one scan
Run it every 10-15 min between 04:00 and 09:25 ET (10:00-15:25 Rome),
e.g. with cron / Task Scheduler, or ask Claude to set up a scheduled run.
"""
import json, os, sys, time
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf
from yfinance import EquityQuery

# ---- thresholds (tune these) -------------------------------------------
MIN_GAP = 0.05            # price now >= +5% vs previous regular close
MIN_RISE_SINCE_4AM = 0.01 # still rising: now >= 4:00 ET price +1%
MIN_MARKET_CAP = 2e9      # bigger names are easier to borrow/short
MIN_AVG_VOLUME = 1_000_000
MIN_PRICE = 10
MAX_TICKERS = 1500
STATE = Path(__file__).with_name("alerted.json")
ENV_FILE = Path(__file__).with_name("gapfade.env")  # KEY=VALUE lines, keep private
# -------------------------------------------------------------------------

def universe():
    q = EquityQuery("and", [
        EquityQuery("eq", ["region", "us"]),
        EquityQuery("gt", ["intradaymarketcap", MIN_MARKET_CAP]),
        EquityQuery("gt", ["avgdailyvol3m", MIN_AVG_VOLUME]),
        EquityQuery("gt", ["intradayprice", MIN_PRICE]),
    ])
    out, off = [], 0
    while len(out) < MAX_TICKERS:
        r = yf.screen(q, offset=off, size=250, sortField="intradaymarketcap", sortAsc=False)
        quotes = r.get("quotes", [])
        if not quotes:
            break
        out += [x["symbol"] for x in quotes]
        off += 250
    return out

def scan(tickers):
    hits = []
    for i in range(0, len(tickers), 200):
        batch = tickers[i:i + 200]
        df = yf.download(batch, period="5d", interval="5m", prepost=True,
                         group_by="ticker", progress=False, threads=True)
        for t in batch:
            try:
                d = df[t].dropna(subset=["Close"])
            except KeyError:
                continue
            if d.empty:
                continue
            d = d.tz_convert("America/New_York")
            today = d.index[-1].date()
            prev = d[d.index.date < today]
            prev_reg = prev.between_time("09:30", "15:59")
            if prev_reg.empty:
                continue
            prev_close = prev_reg["Close"].iloc[-1]
            now = d[d.index.date == today]
            last = now["Close"].iloc[-1]
            first_pre = now.between_time("04:00", "04:59")
            ref4 = first_pre["Open"].iloc[0] if not first_pre.empty else None
            gap = last / prev_close - 1
            rise = (last / ref4 - 1) if ref4 else 0.0
            if gap >= MIN_GAP and rise >= MIN_RISE_SINCE_4AM:
                hits.append(dict(ticker=t, prev_close=round(prev_close, 2),
                                 last=round(last, 2), gap_pct=round(gap * 100, 1),
                                 since_4am_pct=round(rise * 100, 1),
                                 pre_high=round(now["High"].max(), 2),
                                 time=str(now.index[-1])))
    return sorted(hits, key=lambda h: -h["gap_pct"])

def telegram(text):
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if tok and chat:
        requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                      data={"chat_id": chat, "text": text}, timeout=15)

def whatsapp(text):
    phone, key = os.getenv("WHATSAPP_PHONE"), os.getenv("CALLMEBOT_APIKEY")
    if phone and key:
        requests.get("https://api.callmebot.com/whatsapp.php",
                     params={"phone": phone, "text": text, "apikey": key}, timeout=20)

def notify(text):
    telegram(text)
    whatsapp(text)

def in_premarket():
    now = pd.Timestamp.now(tz="America/New_York")
    return now.weekday() < 5 and 4 * 60 <= now.hour * 60 + now.minute < 9 * 60 + 30

def load_env():
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

def main():
    load_env()
    if "--test" in sys.argv:
        notify("Gap scanner connected. Alerts will arrive here on weekdays 10:00-15:30 Rome time.")
    if "--force" not in sys.argv and not in_premarket():
        print("Outside 04:00-09:30 ET on a weekday; skipping (use --force to scan anyway).")
        return
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    day = datetime.now().strftime("%Y-%m-%d")
    seen = set(state.get(day, []))
    hits = scan(universe())
    new = [h for h in hits if h["ticker"] not in seen]
    for h in hits:
        print(h)
    if new:
        lines = [f"{h['ticker']}: {h['last']} (+{h['gap_pct']}% vs close {h['prev_close']}, "
                 f"+{h['since_4am_pct']}% since 4am, pre-high {h['pre_high']})" for h in new]
        notify("Gap-up candidates (not advice):\n" + "\n".join(lines))
        state[day] = sorted(seen | {h["ticker"] for h in new})
        STATE.write_text(json.dumps({day: state[day]}))

if __name__ == "__main__":
    main()
