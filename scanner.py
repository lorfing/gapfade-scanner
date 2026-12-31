#!/usr/bin/env python3
"""
Gap-fade scanner. Flags US stocks trading well above their last regular close
in the after-hours (16:00-20:00 New York) or pre-market (04:00-09:30) session,
then reports what happened at the next open and close: did a short from the
alert price pay?

Data: Yahoo Finance via the open-source `yfinance` library (free, delayed,
overnight 20:00-04:00 NY prices from Alpaca's free 'overnight' feed when
ALPACA_KEY_ID / ALPACA_SECRET_KEY are set). Alerts: Telegram.
Not financial advice. The scanner itself never trades; trader.py can short its alerts
on an Alpaca PAPER account when its ENABLED switch is on.

Modes (picked automatically from New York time, or forced with a flag):
  after-hours scan   16:00-20:00 ET   (22:00-02:00 Rome)  heads-up the evening before
  pre-market scan    04:00-09:30 ET   (10:00-15:30 Rome)
  open report        10:35-16:00 ET   result at the open and at 10:30
  close report       after 16:05 ET   result at the close
Flags: --force (scan now), --test (send a test message), --report; the rest are in scan.yml
Secrets come from environment variables or gapfade.env next to this file.
"""
import json, os, re, sys, time
from datetime import date
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf
from yfinance import EquityQuery

import bigmove
import bigtrack
import tags
import trader

# ---- thresholds (tune these) -------------------------------------------
MIN_GAP = 0.05             # >= +5% vs last regular close ...
MIN_GAP_MEGA = 0.03        # ... or +3% for very large caps (PANW-type moves)
MEGA_CAP = 50e9
MIN_RISE_SINCE_START = -1.0  # off: the first print already reflects the overnight run (set 0.01 to require +1% within the session)
MIN_MARKET_CAP = 2e9       # bigger names are easier to borrow/short
MIN_AVG_VOLUME = 1_000_000
MIN_PRICE = 10
MAX_TICKERS = 1500
FOLLOWUP_STEP = 0.10      # re-alert when an alerted stock runs another +10% above its last alert price
DANGER_GAP = 0.20         # bigger gaps were a coin flip in the backtest
TAKEOVER_WORDS = ("acquire", "acquisition", "buyout", "takeover", "take-private", "take private",
                  "merger", "to be bought", "agrees to buy", "agreed to buy", "deal to buy", "tender offer")
SCORE_START = "2026-12-09"   # the scoreboard counts from the first full day
# -------------------------------------------------------------------------
HERE = Path(__file__).parent
LOG = HERE / "data" / "alerts.json"
STATE = HERE / "data" / "state.json"
ENV_FILE = HERE / "gapfade.env"
NY = "America/New_York"


def load_env():
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def _send(name, fn):
    for attempt in range(4):
        try:
            r = fn()
            print(f"{name}: {r.status_code}")
            if r.status_code < 500:
                return
        except requests.RequestException as e:
            print(f"{name}: attempt {attempt + 1} failed ({type(e).__name__})")
        time.sleep(3 * (attempt + 1))


def notify(text):
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if tok and chat:
        _send("telegram", lambda: requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                                                data={"chat_id": chat, "text": text}, timeout=15))
    print("----\n" + text + "\n----")


def load_log():
    return json.loads(LOG.read_text()) if LOG.exists() else []


def save_log(log):
    LOG.parent.mkdir(exist_ok=True)
    LOG.write_text(json.dumps(log, indent=1))


AVG_VOL = {}


def again(fn, *args, **kw):
    """One hiccup of a website must not cost a whole scan (Dec 23: the 3:30 overnight scan was lost)."""
    for attempt in range(3):
        try:
            return fn(*args, **kw)
        except Exception as e:
            print(f"{getattr(fn, '__name__', fn)}: attempt {attempt + 1} failed:", repr(e)[:200])
            if attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))


def yahoo_login(way="basic"):
    """Start over with Yahoo: a new session, without the saved cookie. yfinance keeps a cookie Yahoo no longer accepts (error 401),
    in memory and on disk, and then fails for hours (Dec 29: no big move check for a whole evening).
    way: Yahoo has two doors for a login, "basic" and "csrf". The first one is often closed for a while (error 429, Dec 30)."""
    from yfinance import cache, data
    data.SingletonMeta._instances.pop(data.YfData, None)
    try:
        cache.get_cookie_cache().store("curlCffi", None)
    except Exception as e:
        print("yahoo cookie:", repr(e))
    try:
        data.YfData()._set_cookie_strategy(way)
    except Exception as e:
        print("yahoo login:", repr(e))


def screen(q, offset):
    """One page of Yahoo's stock list. Every new attempt logs in again."""
    for attempt in range(4):
        try:
            return yf.screen(q, offset=offset, size=250, sortField="intradaymarketcap", sortAsc=False).get("quotes", [])
        except Exception as e:
            print(f"yahoo list: attempt {attempt + 1} failed:", repr(e)[:200])
            if attempt < 3:
                time.sleep(4 * attempt)
            yahoo_login("basic" if attempt == 1 else "csrf")      # also after the last try: yfinance would keep the refusal as its password
            if attempt == 3:
                raise


def universe():
    """The stocks to watch: {ticker: market cap}. The list hardly changes in a day, so without Yahoo the last one is used for up to a day."""
    try:
        LAST_LIST.update(at=time.time(), caps=_universe())
        if not LIST_FILE.exists() or time.time() - json.loads(LIST_FILE.read_text())["at"] > 12 * 3600:      # for a loop that starts while Yahoo refuses
            LIST_FILE.write_text(json.dumps(dict(LAST_LIST, vol=AVG_VOL)))
    except Exception:
        if not LAST_LIST and LIST_FILE.exists():
            saved = json.loads(LIST_FILE.read_text())
            AVG_VOL.update(saved.pop("vol"))
            LAST_LIST.update(saved)
        if time.time() - LAST_LIST.get("at", 0) > 86400:
            raise
        print("yahoo list: using the last one")
    return dict(LAST_LIST["caps"])


LAST_LIST = {}
LIST_FILE = Path(__file__).parent / "data" / "last_list.json"


def _universe():
    q = EquityQuery("and", [
        EquityQuery("eq", ["region", "us"]),
        EquityQuery("gt", ["intradaymarketcap", MIN_MARKET_CAP]),
        EquityQuery("gt", ["avgdailyvol3m", MIN_AVG_VOLUME]),
        EquityQuery("gt", ["intradayprice", MIN_PRICE]),
    ])
    out, off = {}, 0
    while len(out) < MAX_TICKERS:
        quotes = screen(q, off)
        if not quotes:
            break
        for x in quotes:
            out[x["symbol"]] = x.get("marketCap") or 0
            AVG_VOL[x["symbol"]] = x.get("averageDailyVolume3Month") or x.get("averageDailyVolume10Day") or 0
        off += 250
    return out


def bars(tickers, period="5d"):
    df = yf.download(list(tickers), period=period, interval="5m", prepost=True,
                     group_by="ticker", progress=False, threads=True)
    res = {}
    for t in tickers:
        try:
            d = df[t].dropna(subset=["Close"]) if len(tickers) > 1 or isinstance(df.columns, pd.MultiIndex) else df.dropna(subset=["Close"])
        except KeyError:
            continue
        if not d.empty:
            res[t] = d.tz_convert(NY)
    return res


def alpaca_keys_ok():
    """Do the keys themselves work? True / False, or None when Alpaca gives no clear answer."""
    head = {"APCA-API-KEY-ID": os.getenv("ALPACA_KEY_ID", ""), "APCA-API-SECRET-KEY": os.getenv("ALPACA_SECRET_KEY", "")}
    codes = []
    for url in ("https://paper-api.alpaca.markets/v2/account", "https://data.alpaca.markets/v2/stocks/SPY/trades/latest?feed=iex"):
        try:
            codes.append(requests.get(url, headers=head, timeout=30).status_code)
        except requests.RequestException:
            codes.append(0)
    if any(c in (401, 403) for c in codes):
        return False
    return True if codes == [200, 200] else None


def alpaca_denied(status, why=""):
    """Alpaca said no: warn on Telegram once a day, but only when the keys are really dead.
    Dec 23: it also answers 403 when a request asks for prices newer than the free plan shows,
    and that went out as "rejected the API keys" while the keys were fine."""
    if status not in (401, 403):
        return
    day = pd.Timestamp.now(tz=NY).strftime("%Y-%m-%d")
    st = json.loads(STATE.read_text()) if STATE.exists() else {}
    if st.get("alpaca_warned") == day:
        return
    for wait in (0, 20):
        time.sleep(wait)
        if alpaca_keys_ok() is not False:
            print("alpaca refused one request, the keys are not the problem:", status, why[:200])
            return
    st["alpaca_warned"] = day
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(st))
    notify("⚠️ Alfredo: Alpaca rejected the API keys (checked twice). Overnight scans, the volume line and Gianno "
           "are off until new keys are saved in GitHub (ALPACA_KEY_ID, ALPACA_SECRET_KEY).")


def alpaca_overnight(tickers):
    """Latest overnight (20:00-04:00 NY, Blue Ocean) trade per ticker from Alpaca's free 'overnight' feed."""
    key, sec = os.getenv("ALPACA_KEY_ID"), os.getenv("ALPACA_SECRET_KEY")
    out = {}
    for i in range(0, len(tickers), 100):
        for attempt in range(6):   # Dec 22: 429s during a backtest left 7 night scans half-blind
            r = again(requests.get, "https://data.alpaca.markets/v2/stocks/snapshots",
                             params={"symbols": ",".join(tickers[i:i + 100]), "feed": "overnight"},
                             headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": sec}, timeout=30)
            if r.status_code != 429:
                break
            time.sleep(5 * (attempt + 1))
        if r.status_code != 200:
            print("alpaca:", r.status_code, r.text[:200])
            alpaca_denied(r.status_code, r.text)
            continue
        j = r.json()
        j = j.get("snapshots", j)
        for t, snap in j.items():
            tr = (snap or {}).get("latestTrade") or {}
            if tr.get("p") and tr.get("t"):
                vol = ((snap.get("dailyBar") or {}).get("v")) or 0
                out[t] = (float(tr["p"]), pd.Timestamp(tr["t"]), vol)
    return out


def log_night(now, night, movers, log):
    """Overnight prices can't be fetched later on the free plan, so keep them now (data for the
    next strategy; nothing is sent): every 3%+ mover per scan in data/night/DAY.jsonl, and the
    overnight price path of each pending alert."""
    try:
        d = HERE / "data" / "night"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / f"{now:%Y-%m-%d}.jsonl", "a") as f:
            f.write(json.dumps(dict(t=now.isoformat(timespec="minutes"), n=len(night), movers=movers)) + "\n")
        changed = False
        for a in log:
            if a.get("open_done") or a.get("invalid") or a["ticker"] not in night:
                continue
            last, ts, vol = night[a["ticker"]]
            if now - ts.tz_convert(NY) > pd.Timedelta(minutes=90):
                continue      # nobody trades, for instance on a night before a holiday
            a.setdefault("night_path", []).append([now.strftime("%m-%d %H:%M"), round(last, 2), int(vol)])
            changed = True
        if changed:
            save_log(log)
    except Exception as e:
        print("night log:", repr(e))


CAL = {}
HEART = {}
FAILED = []          # scans that crashed since this loop started; the trading desk raises a flag on them


def session_close_time(day):
    """Official close for a day from Alpaca's calendar (13:00 on early-close days); 16:00 fallback."""
    k = str(day)
    if k not in CAL:
        try:
            key, sec = os.getenv("ALPACA_KEY_ID", "").strip(), os.getenv("ALPACA_SECRET_KEY", "").strip()
            r = requests.get("https://paper-api.alpaca.markets/v2/calendar", timeout=20,
                             params=dict(start=k, end=k),
                             headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": sec})
            j = r.json() if r.ok else []
            CAL[k] = (j[0]["close"] if j and j[0].get("date") == k else None) if r.ok else "16:00"
        except Exception:
            CAL[k] = "16:00"
    return CAL[k]      # None = market closed that day


def regular(d):
    """Only the bars of the regular session. On short days (Dec 24 closes at 13:00) later prices are after-hours."""
    reg = d.between_time("09:30", "15:59")
    ends = {x: session_close_time(x) or "16:00" for x in set(reg.index.date)}
    return reg[[t.strftime("%H:%M") < ends[t.date()] for t in reg.index]] if len(reg) else reg


def session_closes(tickers, now):
    """Close of the most recent regular session that ended before `now` (the session that just ended)."""
    out = {}
    for i in range(0, len(tickers), 200):
        batch = tickers[i:i + 200]
        daily = yf.download(batch, period="10d", interval="1d", progress=False, group_by="ticker", threads=True)
        for t, d in bars(batch, period="5d").items():
            reg = regular(d)
            reg = reg[reg.index < now - pd.Timedelta(minutes=5)]
            if reg.empty:
                continue
            day = reg.index[-1].date()
            ct = session_close_time(day) or "16:00"
            if day == now.date() and now.strftime("%H:%M") < ct:
                continue  # regular session still running
            close = float(reg["Close"].iloc[-1])
            try:   # prefer Yahoo's official close for that same day when it is already published
                dc = daily[t]["Close"].dropna()
                dc = dc[[x.date() == day for x in dc.index]]
                if not dc.empty:
                    close = float(dc.iloc[-1])
            except KeyError:
                pass
            out[t] = close
    return out


NEAR = 0.015          # how far the closing auction can sit from the last trades before it


def on_official_close(hits, now, caps):
    """Measure each hit from the official close. Yahoo's last 5 minutes stop just before the closing auction:
    Dec 24, MP closed at 41.56 in the auction, not at 40.85, so its "+5.1%" was really +3.3%."""
    at = last_close(now)
    day, px = str(at.date()), {}
    if hits and now - at >= pd.Timedelta(minutes=20):       # all-exchange prices arrive 15 minutes late
        for i in range(0, len(hits), 100):
            r = alpaca_get("/v2/stocks/bars", symbols=",".join(h["ticker"].replace("-", ".") for h in hits[i:i + 100]),
                           timeframe="1Day", feed="sip", adjustment="raw", limit=1000, start=day,
                           end=now.tz_convert("UTC").isoformat())
            for t, bs in (r.get("bars") or {}).items():
                px.update({t: b["c"] for b in bs if b["t"][:10] == day})
    out = []
    for h in hits:
        close = px.get(h["ticker"].replace("-", "."))
        if close and abs(close / h["base_close"] - 1) < 0.1:      # further apart is a split, not an auction
            h.update(base_close=round(close, 2), gap_pct=round((h["price"] / close - 1) * 100, 1))
        need = MIN_GAP_MEGA if caps.get(h["ticker"], 0) >= MEGA_CAP else MIN_GAP
        if h["price"] / h["base_close"] - 1 >= need:
            out.append(h)
    return out


def scan(session, now):
    caps = universe()
    log = load_log()
    hits = []
    tickers = list(caps)
    if session == "night":
        if not os.getenv("ALPACA_KEY_ID"):
            print("night scan skipped: no Alpaca key")
            return
        night = alpaca_overnight([t for t in tickers if "-" not in t and "." not in t])
        print(f"alpaca overnight prices: {len(night)} tickers"
              + (f", e.g. {next(iter(night.items()))}" if night else ""))
        closes = session_closes(list(night), now)
        movers = []
        for t, (last, ts, vol) in night.items():
            if now - ts.tz_convert(NY) > pd.Timedelta(minutes=90):
                continue  # stale print
            base = closes.get(t)
            if not base:
                continue
            gap = last / base - 1
            if abs(gap) >= 0.03:
                movers.append([t, round(last, 2), round(base, 2), round(gap * 100, 2), int(vol),
                               ts.tz_convert(NY).strftime("%H:%M")])
            need = MIN_GAP_MEGA if caps.get(t, 0) >= MEGA_CAP else MIN_GAP
            if gap >= need:
                hits.append(dict(ticker=t, base_close=round(base, 2), price=round(last, 2),
                                 gap_pct=round(gap * 100, 1), rise_pct=0.0, sess_high=round(last, 2),
                                 cap_b=round(caps.get(t, 0) / 1e9, 1), volume=int(vol)))
        log_night(now, night, movers, log)
        tickers = []
    for i in range(0, len(tickers), 200):
        for t, d in bars(tickers[i:i + 200]).items():
            reg = regular(d)
            if session == "pre":
                today = d[d.index.date == now.date()]
                prev_reg = reg[reg.index.date < now.date()]
                sess = today.between_time("04:00", "09:29")
            else:  # after-hours today
                prev_reg = reg[reg.index.date == now.date()]
                sess = d[d.index.date == now.date()].between_time("16:00", "19:59")
            if prev_reg.empty or sess.empty:
                continue
            base = float(prev_reg["Close"].iloc[-1])
            last = float(sess["Close"].iloc[-1])
            start = float(sess["Open"].iloc[0])
            gap, rise = last / base - 1, last / start - 1
            need = MIN_GAP_MEGA if caps.get(t, 0) >= MEGA_CAP else MIN_GAP
            if gap >= need - NEAR and rise >= MIN_RISE_SINCE_START:
                hits.append(dict(ticker=t, base_close=round(base, 2), price=round(last, 2),
                                 gap_pct=round(gap * 100, 1), rise_pct=round(rise * 100, 1),
                                 sess_high=round(float(sess["High"].max()), 2),
                                 cap_b=round(caps.get(t, 0) / 1e9, 1),
                                 volume=int(sess["Volume"].fillna(0).sum())))
    if session != "night":       # the night scan already starts from the official close
        hits = on_official_close(hits, now, caps)
    # weekend: Friday after-hours, Sunday-night overnight, Monday pre-market
    weekend = ((session == "post" and now.weekday() == 4) or (session == "pre" and now.weekday() == 0)
               or (session == "night" and (now.weekday() == 6 or (now.weekday() == 0 and now.hour < 4))))
    # one alert per ticker per pending setup (not yet reported)
    pending = {}
    for a in log:
        if not a.get("open_done") and not a.get("invalid"):
            pending[a["ticker"]] = a          # latest pending alert per ticker
    new = []
    for h in sorted(hits, key=lambda h: -h["gap_pct"]):
        prev = pending.get(h["ticker"])
        if prev is None:
            new.append(h)
        elif (h["price"] >= prev["price"] * (1 + FOLLOWUP_STEP)
              or (prev["gap_pct"] < DANGER_GAP * 100 <= h["gap_pct"])) and h["price"] > prev["base_close"]:
            # follow-up: same setup, still running higher (Moderna Dec 17: alerted +7%, ran to +40%)
            h.update(followup=True, prev_price=prev["price"], prev_time=prev["alert_time"])
            new.append(h)
    if session != "post" and not trader.stopped(now):     # Gianno opens no shorts while 20+ stocks are jumping
        try:
            trader.set_crowd(jumping(hits, session, now), session, now)
        except Exception as e:
            print("crowd:", repr(e))
    for h in new:
        h.update(session=session, weekend=weekend, alert_time=now.isoformat(timespec="minutes"))
        h["headline"] = headline(h["ticker"], now)
        tags.add(h, last_close(now), now)
        if session != "night":   # overnight volume comes from the Alpaca snapshot
            try:
                h["volume"], h["avg_volume"] = session_volume(h["ticker"], session, now)
                h["volume_feed"] = "SIP"
            except Exception as e:
                print("volume:", repr(e))
        h["runup_pct"] = prior_runup(h["ticker"], h["base_close"])
        try:
            n, dollars, last = recent_trading(h["ticker"], session, now)
            h.update(recent_trades=n, recent_dollars=dollars, recent_last=last,
                     thin=n < THIN_TRADES or dollars < THIN_DOLLARS)
        except Exception as e:
            print("recent trading:", repr(e))
        log.append(h)
    if new:
        notify(fmt_alert(new, session, weekend, now))
        save_log(log)
        try:
            trader.on_alerts(new, session, now)
        except Exception as e:
            print("bot:", repr(e))
    print(f"{session} scan: {len(hits)} hits, {len(new)} new")
    HEART.update(last_scan=now.isoformat(timespec="minutes"), session=session, hits=len(hits), new=len(new),
                 prices=len(night) if session == "night" else None)


NAMED = {}


def company_news(ticker, since):
    """Alpaca's news feed: every story is tagged with the one company it is about."""
    try:
        j = alpaca_get("/v1beta1/news", symbols=ticker, start=since.tz_convert("UTC").isoformat(), limit=20)
        return [dict(title=x["headline"], pubDate=x["created_at"], own=x.get("symbols") == [ticker]) for x in j.get("news") or []]
    except Exception as e:
        print("alpaca news:", ticker, repr(e)[:150])
        return []


def last_close(now):
    """When the last regular session ended."""
    day = now
    for _ in range(10):
        ct = session_close_time(day.date()) if day.weekday() < 5 else None
        at = ct and pd.Timestamp(f"{day.date()} {ct}").tz_localize(NY)
        if ct and at <= now:
            return at
        day = day.normalize() - pd.Timedelta(hours=12)
    return now - pd.Timedelta(hours=16)


def headline(ticker, when, hours=36):
    """Most recent news title for the ticker published in the last `hours` before `when`."""
    items, name = company_news(ticker, when - pd.Timedelta(hours=hours)), []
    try:
        tk = yf.Ticker(ticker)
        items = (tk.news or []) + items
        name = (tk.info.get("shortName") or "").replace(",", " ").split()
    except Exception as e:
        print("yahoo news:", ticker, repr(e)[:150])
    keys = [ticker.lower()] + ([name[0].lower()] if name and len(name[0]) > 2 else [])
    best = None
    for it in items:
        c = it.get("content", it)
        title = c.get("title") or ""
        ts = c.get("pubDate") or c.get("displayTime") or it.get("providerPublishTime")
        try:
            ts = pd.Timestamp(ts, unit="s", tz="UTC") if isinstance(ts, (int, float)) else pd.Timestamp(ts)
            if ts.tzinfo is None:
                ts = ts.tz_localize("UTC")
        except Exception:
            continue
        if title and when - pd.Timedelta(hours=hours) <= ts <= when + pd.Timedelta(minutes=5):
            tl = title.lower()
            rank = (it.get("own", False) or any(k in tl for k in keys), bool(GRADE_A.search(tl)) and not ROUNDUP.search(tl), ts)   # this company, then a real catalyst, then newest
            if best is None or rank > best[0]:
                best = (rank, title)
    NAMED[ticker] = bool(best and best[0][0])
    return best[1] if best else ""


def words(*w):
    """Match whole words from their start, so "Industrial" is not a trial and "Urban" is not a ban."""
    return re.compile(r"\b(?:" + "|".join(w) + ")")


GRADE_A = words("fda approv", "approval", "acquire", "acquisition", "buyout", "takeover", "merger", "to be bought",
                "agrees to buy", "raises guidance", "raised guidance", "raises outlook", "record revenue", "blowout",
                "pentagon", "department of defense", r"nsa\b", "white house", "federal", "government", "quantum", "post-quantum",
                "national security", "executive order", "tariff", r"ban(?:s|ned)?\b", "billion contract", "billion deal", "breakthrough",
                # clinical / biotech catalysts (Moderna Dec 17: cancer vaccine trial data, +40%)
                r"phase [123]\b", r"trials?\b", "vaccine", "clinical", "topline", "cancer", "data readout", "positive data")
GIANTS = words("nvidia", "openai", "microsoft", "apple", "amazon", "google", "s&p 500")   # big news only together with a deal
DEAL = words(r"deals?\b", "partner", "contract", "agreement", "invest", "signs", "join", "added to", "supplier")
GRADE_B = words("earnings", "results", "revenue", r"beats?\b", "guidance", "upgrade", "price target", "contract", "partner", "launch",
                "deal", "agreement", r"wins?\b", "awarded", "quarter", r"q[1-4]\b", "jumps", "soars", "surges", "spikes", "rallies")
# stories about the whole market or a list of stocks: they mention big names, but explain nothing about this one
ROUNDUP = words("stock market", "market today", "today['’]s market", "dow jones", "futures", "wall street", "market wrap",
                "stocks that explain", "more stocks", "analyst blog", "decision watch", "stocks to watch", "stocks moving",
                "biggest stock movers", "stocks making the biggest", "premarket movers", "midday movers")
GENERIC = re.compile(r"\?|should you|stocks to|\bpicks|is it time|here's why|\btop |\bbest |\bworst |^\$?[\d,]+ ")
HARD = words("fda approv", "approval", "acquire", "acquisition", "buyout", "takeover", "merger", "to be bought",
             "agrees to buy", "raises guidance", "raised guidance", "raises outlook")   # real news even in a generic title


def news_grade(ticker, title):
    """A = major company-specific catalyst, B = clear company news, C = loose/sector story, D = no news."""
    if not title:
        return "D"
    t = title.lower()
    if ROUNDUP.search(t) or (GENERIC.search(t) and not HARD.search(t)):
        return "C"
    if GRADE_A.search(t) or (GIANTS.search(t) and DEAL.search(t)):
        return "A" if NAMED.get(ticker, True) else "B"   # big theme, but the story isn't about this company
    return "B" if GRADE_B.search(t) else "C"


def alpaca_get(path, **params):
    key, sec = os.getenv("ALPACA_KEY_ID"), os.getenv("ALPACA_SECRET_KEY")
    if not key:
        return {}
    if params.get("feed") == "sip" and params.get("end"):   # the free plan refuses all-exchange prices under 15 minutes old
        newest = pd.Timestamp.now(tz="UTC") - pd.Timedelta(minutes=16)
        if pd.Timestamp(params["end"]) > newest:
            params["end"] = newest.isoformat()
    for attempt in range(5):
        r = requests.get("https://data.alpaca.markets" + path, params=params, timeout=30,
                         headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": sec})
        if r.status_code != 429:
            break
        time.sleep(5 * (attempt + 1))
    if r.status_code != 200:
        print("alpaca:", r.status_code, path, r.text[:200])
        alpaca_denied(r.status_code, r.text)
        return {}
    return r.json()


def session_volume(ticker, session, now):
    """(volume this session, average daily volume) on the same feed so the ratio is fair.
    Yahoo reports no pre/after-hours volume, so this uses Alpaca: IEX for pre/after-hours,
    the overnight feed for 20:00-04:00."""
    if session == "night":
        start = now.normalize() + pd.Timedelta(hours=20) if now.hour >= 20 else now.normalize() - pd.Timedelta(hours=4)
        feed = "overnight"
    elif session == "pre":
        start, feed = now.normalize() + pd.Timedelta(hours=4), "sip"
    else:
        start, feed = now.normalize() + pd.Timedelta(hours=16), "sip"
    # free plan: all-exchange (SIP) data is available up to 15 minutes ago
    end = now - pd.Timedelta(minutes=16)
    bars5 = alpaca_get("/v2/stocks/bars", symbols=ticker, timeframe="5Min", feed=feed, limit=1000,
                       start=start.tz_convert("UTC").isoformat(), end=end.tz_convert("UTC").isoformat())
    vol = sum(b.get("v", 0) for b in (bars5.get("bars") or {}).get(ticker, []))
    day = alpaca_get("/v2/stocks/bars", symbols=ticker, timeframe="1Day", feed="sip", limit=30,
                     start=(now - pd.Timedelta(days=45)).tz_convert("UTC").isoformat(),
                     end=end.tz_convert("UTC").isoformat())
    dv = [b.get("v", 0) for b in (day.get("bars") or {}).get(ticker, [])][-20:]
    return int(vol), int(sum(dv) / len(dv)) if dv else 0


GIANNO_START = "2026-12-21T08:30"   # alerts from here on get Gianno-based recaps
THIN_TRADES = 10          # fewer trades than this in the visible hour before an alert = thin
THIN_DOLLARS = 50_000     # ... or less than this traded


def recent_trading(ticker, session, now):
    """Trades in the hour before the alert (Alpaca all-exchange data, which the free plan shows
    with a 15-minute delay). Dec 21: APAM's alert price was one 100-share trade, ABT had none."""
    feed = "overnight" if session == "night" else "sip"
    end = now - pd.Timedelta(minutes=16)
    b = alpaca_get("/v2/stocks/bars", symbols=ticker, timeframe="1Min", feed=feed, limit=1000,
                   start=(now - pd.Timedelta(minutes=76)).tz_convert("UTC").isoformat(),
                   end=end.tz_convert("UTC").isoformat())
    bars = (b.get("bars") or {}).get(ticker, [])
    n = sum(x.get("n", 0) for x in bars)
    dollars = sum(x.get("v", 0) * x.get("vw", x.get("c", 0)) for x in bars)
    last = bars[-1]["c"] if bars else None
    return int(n), int(dollars), last


def jumping(hits, session, now):
    """How many stocks are really jumping, counted like the two-year check (backtest.py): over the gap threshold, with
    30+ trades and $100,000+ in the last visible hour. Before 5:16 that hour is not visible yet, so every hit counts."""
    if len(hits) < trader.CROWDED or session != "pre" or now.hour * 60 + now.minute < 5 * 60 + 16:
        return len(hits)
    real, syms, token = {}, [h["ticker"].replace("-", ".") for h in hits], None
    while True:
        b = alpaca_get("/v2/stocks/bars", symbols=",".join(syms), timeframe="1Min", feed="sip", limit=10000,
                       start=(now - pd.Timedelta(minutes=76)).tz_convert("UTC").isoformat(),
                       end=(now - pd.Timedelta(minutes=16)).tz_convert("UTC").isoformat(), **({"page_token": token} if token else {}))
        if "bars" not in b:
            return len(hits)          # no answer: stay on the safe side
        for s, bs in (b["bars"] or {}).items():
            n, d = real.get(s, (0, 0))
            real[s] = (n + sum(x.get("n", 0) for x in bs), d + sum(x.get("v", 0) * x.get("vw", 0) for x in bs))
        token = b.get("next_page_token")
        if not token:
            break
    count = sum(n >= 30 and d >= 100_000 for n, d in real.values())
    print(f"jumping: {len(hits)} over the threshold, {count} really trading")
    return count


def prior_runup(ticker, base_close, days=5):
    """% change over the `days` sessions before the gap, ending at the reference (previous) close."""
    try:
        d = yf.download([ticker], period="1mo", interval="1d", progress=False,
                        group_by="ticker", threads=False)[ticker]["Close"].dropna()
        near = [k for k, c in enumerate(d) if abs(c / base_close - 1) < 0.003]
        end = near[-1] if near else len(d) - 1
        if end - days < 0:
            return None
        return round((base_close / float(d.iloc[end - days]) - 1) * 100, 1)
    except Exception:
        return None


def fmt_vol(v):
    return f"{v / 1e6:.1f}M" if v >= 1e6 else f"{v / 1e3:.0f}K"


def extra_lines(h):
    out = []
    v, avg = h.get("volume") or 0, h.get("avg_volume") or 0
    if v and avg and h.get("volume_feed") in ("SIP", "IEX"):
        share = v / avg * 100
        word = "thin" if share < 2 else "normal" if share < 10 else "heavy"
        out.append(f"Volume: {fmt_vol(v)} · {word} ({share:.0f}% of a normal day)")
    elif v:
        out.append(f"Volume: {fmt_vol(v)} traded overnight")
    if h.get("thin"):
        out.append(f"🧊 THIN: only {h.get('recent_trades', 0)} trades (${h.get('recent_dollars', 0) / 1000:,.0f}k) "
                   "in the last hour. The price may not be real.")
    r = h.get("runup_pct")
    if r is not None:
        out.append(f"Prior 5 days: {r:+.1f}%" + (" · already ran up" if r >= 10 else ""))
    return out


def danger(h):
    w = []
    if h["gap_pct"] >= DANGER_GAP * 100:
        w.append("⚠️ Very big jump. These were a coin flip in testing and can squeeze hard.")
    if any(k in (h.get("headline") or "").lower() for k in TAKEOVER_WORDS):
        w.append("⚠️ Takeover news. Buyout jumps usually do not fade.")
    return w


def fmt_alert(new, session, weekend, now):
    when = f"{now.tz_convert('Europe/Rome'):%a %H:%M} Rome"
    out = []
    for h in new:
        grade = h.get("news_grade_override") or news_grade(h["ticker"], h.get("headline"))
        h["news_grade"] = grade
        big = [f"🚨🚨 {h['ticker']} UP {h['gap_pct']:.0f}% · 20%+ MOVER 🚨🚨"] if h["gap_pct"] >= DANGER_GAP * 100 else []
        if h.get("followup"):
            pt = pd.Timestamp(h["prev_time"]).tz_convert("Europe/Rome")
            lines = big + [f"📈 {h['ticker']} STILL RISING · News {grade}",
                     f"Previous close: {h['base_close']:.2f}",
                     f"Now: {h['price']:.2f}  (gap +{h['gap_pct']:.1f}%)",
                     f"Last alert: {h['prev_price']:.2f} at {pt:%H:%M}",
                     when]
            hl = h.get("headline")
            if hl:
                lines.append("📰 " + (hl if len(hl) <= 90 else hl[:87] + "..."))
            lines += tags.lines(h) + danger(h)
            out.append("\n".join(lines))
            continue
        lines = big + (["🗓 WEEKEND SCAN"] if weekend else []) + [f"🔔 {h['ticker']} · News {grade}",
                 f"Previous close: {h['base_close']:.2f}",
                 f"Overnight price: {h['price']:.2f}  (gap +{h['gap_pct']:.1f}%)",
                 when]
        hl = h.get("headline")
        if hl:
            lines.append("📰 " + (hl if len(hl) <= 90 else hl[:87] + "..."))
        lines += tags.lines(h) + extra_lines(h)
        lines += danger(h)
        lines.append("Jumped well above Friday's close over the weekend. This is the weekend-gap setup, so watch whether it fades at the open."
                     if weekend else
                     "Trading well above its last close outside market hours. Watch whether it fades back toward that close at the open.")
        out.append("\n".join(lines))
    return "\n\n".join(out)


def outcome(a, d):
    """Outcome for a short from the alert price, using the first regular session after the alert."""
    t0 = pd.Timestamp(a["alert_time"])
    after = d[d.index > t0]
    reg = regular(after)
    if reg.empty:
        return None
    day = reg.index[0].date()
    reg = reg[reg.index.date == day]
    pre = after[after.index < reg.index[0]]
    p = a["price"]
    o = dict(trade_day=str(day), open=round(float(reg["Open"].iloc[0]), 2))
    cross = official_open(a["ticker"], day)
    if cross:     # the exchange's opening auction price (Yahoo's first bar can differ by ~0.5%)
        o["open_yahoo"], o["open"] = o["open"], round(cross, 2)
    first_hour = reg.between_time("09:30", "10:29")
    if len(first_hour) >= 12:
        o["p1030"] = round(float(first_hour["Close"].iloc[-1]), 2)
    o["high_before_open"] = round(float(max(pre["High"].max() if not pre.empty else p, p)), 2)
    ct = pd.Timestamp(f"{day} {session_close_time(day) or '16:00'}").tz_localize(NY)
    if reg.index[-1] >= ct - pd.Timedelta(minutes=5):    # works on 13:00 early-close days too
        o["close"] = round(float(reg["Close"].iloc[-1]), 2)
        o["day_high"] = round(float(reg["High"].max()), 2)
    for k in ("open", "p1030", "close"):
        if k in o:
            o[f"short_{k}_pct"] = round((p - o[k]) / p * 100, 2)
    return o


OPEN_CROSS = {}


def official_open(ticker, day):
    """Opening auction print (trade condition 'O') from Alpaca's all-exchange trades.
    Dec 22: GILD auction $160.00, Yahoo's open $160.60."""
    k = (ticker, str(day))
    if k not in OPEN_CROSS:
        st = pd.Timestamp(f"{day} 09:30").tz_localize(NY)
        r = alpaca_get("/v2/stocks/trades", symbols=ticker, feed="sip", limit=10000,
                       start=st.tz_convert("UTC").isoformat(),
                       end=(st + pd.Timedelta(minutes=5)).tz_convert("UTC").isoformat())
        px = [x["p"] for x in (r.get("trades") or {}).get(ticker, []) if "O" in (x.get("c") or [])]
        if px or r:
            OPEN_CROSS[k] = px[0] if px else None
        return px[0] if px else None
    return OPEN_CROSS[k]


def gianno_trade(a):
    """Gianno's record for this alert (same ticker and alert time), or None."""
    for t in trader.load():
        if t.get("ticker") == a["ticker"] and t.get("alert_time") == a.get("alert_time"):
            return t
    return None


def gianno_result(a):
    """What Gianno did with this alert, stored on the alert so recaps, scoreboard and the
    sheet agree. 'wait' = his short is still open/pending, so hold the recap.
    'watched' = he no longer shorts these alerts (Dec 29): the recap only tells what the stock did."""
    t = gianno_trade(a)
    if not t and trader.stopped(a["alert_time"]):
        return dict(status="watched", reason="Alert only, these shorts stopped on Dec 29")
    if t and t["status"] in ("pending", "open"):
        return "wait"
    if t and t["status"] == "closed":
        return dict(status="traded", entry=t["entry_price"], exit=t["exit_price"],
                    exit_reason=t.get("exit_reason"), pnl=t["pnl"], pnl_pct=t["pnl_pct"])
    if t and t["status"] == "unfilled":
        why = t.get("unfilled_reason") or "nobody traded at the alert price"
    elif t and t["status"] == "skipped":
        why = t.get("reason", "skipped")
    elif t:
        why = t["status"]
    else:
        why = "Gianno placed no order"
    return dict(status="not traded", reason=why)


def fmt_result(a):
    o, p, c = a["result"], a["price"], a["base_close"]
    pct = lambda x: (x / c - 1) * 100
    gap = pct(p)
    g = a.get("gianno")
    if g is None:   # alerts from before Gianno: old format
        filled = (p - o["open"]) / (p - c) * 100 if p != c else 0
        ok = o["short_open_pct"] > 0
        s = (f"{'✅' if ok else '❌'} {a['ticker']} · short {'worked' if ok else 'did not work'}\n"
             f"Previous close: {c:.2f}\n"
             f"Overnight price: {p:.2f}  (gap +{gap:.1f}%)\n"
             f"Open: {o['open']:.2f}  ({pct(o['open']):+.1f}% vs prev close) → short {o['short_open_pct']:+.1f}%\n")
        if "close" in o:
            s += f"Close: {o['close']:.2f}  ({pct(o['close']):+.1f}% vs prev close) → short {o['short_close_pct']:+.1f}%\n"
        s += f"Gap closed at open: {max(filled, 0):.0f}%\n"
        return s + story(p, c, o)
    if g["status"] == "traded":
        ok = g["pnl"] > 0
        why = {"open": "at the open", "stop": "8% stop"}.get(g["exit_reason"], g["exit_reason"])
        s = (f"{'✅' if ok else '❌'} {a['ticker']} · Gianno's short {'worked' if ok else 'did not work'} "
             f"{'+' if g['pnl'] >= 0 else '-'}${abs(g['pnl']):,.0f} ({g['pnl_pct']:+.1f}%)\n"
             f"Previous close: {c:.2f}  · alert {p:.2f} (gap +{gap:.1f}%)\n"
             f"Shorted: {g['entry']:.2f}\n"
             f"Covered: {g['exit']:.2f} {why}  (official open {o['open']:.2f})\n")
        if "close" in o:
            s += f"Close: {o['close']:.2f}  ({pct(o['close']):+.1f}% vs prev close)\n"
        return s + ("The stock was lower at the cover than where Gianno shorted, so the short worked." if ok else
                    "The stock was higher at the cover than where Gianno shorted, so the short did not work.")
    if g["status"] == "watched":
        end = o.get("close", o["open"])
        how = "The jump was gone by the open" if o["open"] <= c else "Part of the jump was gone by the open" if o["open"] < p else "It opened even higher"
        s = (f"{'↘️' if o['open'] < p else '↗️'} {a['ticker']} · {o['open'] / p * 100 - 100:+.1f}% from the alert to the open\n"
             f"Previous close: {c:.2f}  · alert {p:.2f} (gap +{gap:.1f}%)\n"
             f"Open: {o['open']:.2f}  ({pct(o['open']):+.1f}% vs prev close)\n")
        if "close" in o:
            s += f"Close: {o['close']:.2f}  ({pct(o['close']):+.1f}% vs prev close)\n"
        s += how
        if "close" in o:
            s += ", and it fell during the day" if end < o["open"] else ", and it climbed during the day" if end > o["open"] else ""
        return s + "."
    s = (f"⚪ {a['ticker']} · not traded by Gianno\n"
         f"Why: {g['reason']}\n"
         f"Previous close: {c:.2f}  · alert {p:.2f} (gap +{gap:.1f}%)\n"
         f"Open: {o['open']:.2f}  ({pct(o['open']):+.1f}% vs prev close)\n")
    real = a.get("recent_last")
    if "recent_trades" not in a or (a.get("session") == "night" and not a.get("recent_trades")):
        s += "No real-trade data for the alert time, so there is no result to count."
    elif real and not a.get("thin") and a["recent_trades"] >= THIN_TRADES:
        h = (real / o["open"] - 1) * 100
        s += f"On paper only: a short at the last real trade {real:.2f} would be {h:+.1f}% at the open (not counted)."
    else:
        s += "The alert price barely traded, so there is no result to count."
    return s


def story(p, c, o):
    op, cl = o["open"], o.get("close")
    if op < p:
        first = ("The whole overnight jump was gone by the open" if op <= c
                 else "The overnight jump faded at the open")
        if cl is None:
            return first + ", so the short worked."
        if cl < op:
            return first + " and kept falling all day, so the short worked well."
        if cl < p:
            return first + " and bounced later but stayed below the overnight price, so the short still worked."
        return first + " but climbed back above the overnight price later, so it only paid if you covered early."
    if cl is not None and cl < p:
        return "It opened even higher than the overnight price and only faded later, so the short was painful at first."
    return "It kept rising after the open instead of fading, so the short did not work."


def report(now, final=False):
    log = load_log()
    todo = [a for a in log if not a.get("invalid") and not (a.get("close_done") if final else a.get("open_done"))]
    if not todo:
        print("report: nothing pending")
        return
    data = bars({a["ticker"] for a in todo}, period="10d")
    done = []
    for a in todo:
        d = data.get(a["ticker"])
        o = outcome(a, d) if d is not None else None
        if not o or (final and "close" not in o):
            continue
        if a.get("alert_time", "") >= GIANNO_START:
            g = gianno_result(a)
            if g == "wait" and now.hour < 12:
                continue
            if g == "wait":
                g = dict(status="not traded", reason="Gianno's cover not confirmed yet, check his sheet")
            a["gianno"] = g
        a["result"] = o
        a["open_done"] = True
        if final:
            a["close_done"] = True
        done.append(a)
    if done:
        notify("\n\n".join(fmt_result(a) for a in done))
        save_log(log)


def replay(ticker, day):
    """Replay one past day: first pre-market bar at/above the gap threshold becomes the alert."""
    d = bars([ticker], period="60d")[ticker]
    day = date.fromisoformat(day)
    reg = d.between_time("09:30", "15:59")
    base = float(reg[reg.index.date < day]["Close"].iloc[-1])
    sess = d[d.index.date == day].between_time("04:00", "09:29")
    cap = yf.Ticker(ticker).fast_info.get("marketCap") or 0
    need = MIN_GAP_MEGA if cap >= MEGA_CAP else MIN_GAP
    hit = sess[sess["Close"] / base - 1 >= need]
    if hit.empty:
        notify(f"Replay {ticker} {day}: no pre-market price reached +{need*100:.0f}% (max {sess['High'].max()/base*100-100:+.1f}%).")
        return
    t, row = hit.index[0], hit.iloc[0]
    a = dict(ticker=ticker, base_close=round(base, 2), price=round(float(row["Close"]), 2),
             gap_pct=round((row["Close"] / base - 1) * 100, 1),
             rise_pct=round((row["Close"] / sess["Open"].iloc[0] - 1) * 100, 1),
             weekend=day.weekday() == 0, alert_time=(t + pd.Timedelta(minutes=5)).isoformat(timespec="minutes"))
    a["headline"] = headline(ticker, t + pd.Timedelta(minutes=5), hours=96)
    if not a["headline"]:
        a["news_grade_override"] = "? (old date, news not available)"
    try:
        a["volume"], a["avg_volume"] = session_volume(ticker, "pre", t + pd.Timedelta(minutes=5))
        a["volume_feed"] = "SIP"
    except Exception:
        pass
    a["runup_pct"] = prior_runup(ticker, base)
    a["result"] = outcome(a, d)
    notify("⏪ REPLAY " + str(day) + "\n\nALERT\n" + fmt_alert([a], "pre", a["weekend"], t + pd.Timedelta(minutes=5))
           + "\n\nREPORT\n" + fmt_result(a))


def write_review(now):
    """Save a per-day review and a running scoreboard under reviews/ (no messages)."""
    bot = trader.review_md()
    if bot:
        (HERE / "reviews").mkdir(exist_ok=True)
        (HERE / "reviews" / "bot.md").write_text(bot)
    full = load_log()
    changed = False
    for a in full:   # fill in Gianno's result on recapped alerts that lack it
        if "result" in a and "gianno" not in a and a.get("alert_time", "") >= GIANNO_START:
            g = gianno_result(a)
            if g != "wait":
                a["gianno"], changed = g, True
    if changed:
        save_log(full)
    log = [a for a in full if a.get("close_done") and "result" in a and not a.get("invalid")]
    if not log:
        return
    out = HERE / "reviews"
    out.mkdir(exist_ok=True)
    def row(a):
        o = a["result"]
        return (f"| {a['ticker']} | {'weekend' if a.get('weekend') else 'weekday'} | {a.get('news_grade', '?')} "
                f"| {a['base_close']:.2f} | {a['price']:.2f} | +{a['gap_pct']:.1f}% | {o['open']:.2f} "
                f"| {o['short_open_pct']:+.1f}% | {o.get('short_close_pct', 0):+.1f}% "
                f"| {'yes' if o['short_open_pct'] > 0 else 'no'} | {gcell(a)} | {(a.get('headline') or '')[:70].replace('|', '/')} |")
    def gcell(a):
        g = a.get("gianno")
        if not g:
            return "–"
        if g["status"] == "traded":
            return f"{g['entry']:.2f}→{g['exit']:.2f} {g['pnl_pct']:+.1f}% (${g['pnl']:+,.0f})"
        return "alert only" if g["status"] == "watched" else "not traded: " + g["reason"][:50].replace("|", "/")
    head = ("| Ticker | Type | News | Prev close | Alert price | Gap | Open | Short to open | Short to close | Worked (alert price) | Gianno real fills | Headline |\n"
            "|---|---|---|---|---|---|---|---|---|---|---|---|")
    days = sorted({a["result"]["trade_day"] for a in log})
    for d in days:
        rows = [a for a in log if a["result"]["trade_day"] == d]
        (out / f"{d}.md").write_text(f"# Review {d}\n\nShort from the alert price, before costs.\n\n{head}\n"
                                     + "\n".join(row(a) for a in rows) + "\n")
    def line(name, rows):
        v = [r["result"]["short_open_pct"] for r in rows]
        c = [r["result"]["short_close_pct"] for r in rows if "short_close_pct" in r["result"]]
        if not v:
            return f"| {name} | 0 | | | |"
        return (f"| {name} | {len(v)} | {100 * sum(x > 0 for x in v) / len(v):.0f}% "
                f"| {sum(v) / len(v):+.2f}% | {sum(c) / len(c) if c else 0:+.2f}% |")
    test = [a for a in log if a["result"]["trade_day"] >= SCORE_START]
    groups = [("All", test), ("Weekend", [a for a in test if a.get("weekend")]),
              ("Weekday", [a for a in test if not a.get("weekend")])]
    groups += [(f"News {g}", [a for a in test if a.get("news_grade") == g]) for g in "ABCD"]
    groups += [("Gap under 10%", [a for a in test if a["gap_pct"] < 10]),
               ("Gap 10-20%", [a for a in test if 10 <= a["gap_pct"] < 20]),
               ("Gap 20%+", [a for a in test if a["gap_pct"] >= 20])]
    (out / "scoreboard.md").write_text(
        f"# Scoreboard since {SCORE_START}\n\nUpdated {now:%Y-%m-%d %H:%M} NY. Short from the alert price, before costs. Many of these prices could not really be traded: "
        "Gianno's real fills at the bottom are the true score.\n\n"
        "| Group | Trades | Worked at open | Avg short to open | Avg short to close |\n|---|---|---|---|---|\n"
        + "\n".join(line(n, r) for n, r in groups)
        + gianno_board(log)
        + "\n\nDaily files: " + ", ".join(f"[{d}]({d}.md)" for d in days) + "\n")


def gianno_board(log):
    """Gianno's real-fill score: only alerts he actually traded count."""
    g = [a["gianno"] for a in log if a.get("gianno") and a["gianno"]["status"] != "watched"]
    tr = [x for x in g if x["status"] == "traded"]
    if not g:
        return ""
    won = sum(x["pnl"] > 0 for x in tr)
    return (f"\n\n## Gianno, real fills (alerts from {GIANNO_START[:10]} to Dec 29, when these shorts stopped)\n\n"
            f"{len(g)} alerts: {len(tr)} traded, {len(g) - len(tr)} not traded (not counted). "
            + (f"Traded: {won}/{len(tr)} won ({100 * won / len(tr):.0f}%), total ${sum(x['pnl'] for x in tr):+,.0f}, "
               f"avg {sum(x['pnl_pct'] for x in tr) / len(tr):+.2f}%." if tr else ""))


def main():
    load_env()
    if "--replay" in sys.argv:
        i = sys.argv.index("--replay")
        for spec in sys.argv[i + 1].split(","):
            tk, dy = spec.split(":")
            replay(tk, dy)
        return
    now = pd.Timestamp.now(tz=NY)
    m = now.hour * 60 + now.minute
    if "--test" in sys.argv:
        notify("Gap scanner connected. Alerts: evenings 22:00-02:00 and mornings 10:00-15:30 Rome, with result reports after.")
    if "--report" in sys.argv:
        report(now, final=m >= 16 * 60 + 5)
    if "--closes" in sys.argv:
        for t in sys.argv[sys.argv.index("--closes") + 1].split(","):
            dd = yf.download([t], period="5d", interval="1d", progress=False, group_by="ticker", threads=False)
            print("daily", t, dd[t]["Close"].round(2).to_dict())
            b = bars([t])[t]
            r = b.between_time("09:30", "15:59")
            print("5m-reg-last-per-day", t, r.groupby(r.index.date)["Close"].last().round(2).to_dict())
            pre = b.between_time("04:00", "09:29")
            print("pre-volume-per-day", t, pre.groupby(pre.index.date)["Volume"].sum().to_dict())
            post = b.between_time("16:00", "19:59")
            print("post-volume-per-day", t, post.groupby(post.index.date)["Volume"].sum().to_dict())
        return
    if "--headline" in sys.argv:
        for t in sys.argv[sys.argv.index("--headline") + 1].split(","):
            print("headline", t, "=>", headline(t, now))
        return
    if "--backtest" in sys.argv:
        import backtest
        sys.argv = ["backtest.py", sys.argv[sys.argv.index("--backtest") + 1]]
        backtest.main()
        return
    if "--diag" in sys.argv:
        trader.diag(sys.argv[sys.argv.index("--diag") + 1])
        return
    if "--retro" in sys.argv:
        trader.retro()
        return
    if "--botcheck" in sys.argv:
        trader.check()
        return
    if "--bigmove" in sys.argv:
        bigmove.run(sys.modules[__name__], now, dry=True)
        return
    if "--bigtrack" in sys.argv:
        bigtrack.run(sys.modules[__name__], now, all_past=True)
        return
    if "--bigreplay" in sys.argv:
        bigtrack.replay(sys.modules[__name__], now, sys.argv[sys.argv.index("--bigreplay") + 1])
        return
    if "--night" in sys.argv:
        scan("night", now)
        return
    if "--force" in sys.argv:
        scan("pre" if m < 16 * 60 else "post", now)
        return
    if "--loop" in sys.argv:
        loop()
        return
    cycle(now)


def commit_log():
    import subprocess
    run = lambda *a: subprocess.run(["git", *a], cwd=HERE, capture_output=True, text=True)
    run("add", "data", "reviews")
    if run("diff", "--cached", "--quiet").returncode:
        run("commit", "-m", "Update alert log")
        run("pull", "--rebase", "-q")
        print("push:", run("push", "-q").returncode)


def start_job(name, **inputs):
    """Ask GitHub to start a separate job: bell.yml checks the buy-backs at 9:31, desk.yml with play trades the day shorts."""
    try:
        r = requests.post(f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/actions/workflows/{name}/dispatches",
                          headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}"}, json=dict(ref="main", inputs=inputs), timeout=20)
        print(name, "asked:", r.status_code)
        return r.ok
    except Exception as e:
        print(name, repr(e))
        return False


def hourly_alive():
    """Is the job for the hourly coin orders there? It starts its own successor; this is for when that chain breaks."""
    try:
        r = requests.get(f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/actions/workflows/desk.yml/runs", params=dict(per_page=40),
                         headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}"}, timeout=20)
        r.raise_for_status()
        return any(x["display_title"] == "hourly" and x["status"] != "completed" for x in r.json()["workflow_runs"])
    except Exception as e:
        print("hourly:", repr(e))
        return True      # no answer: do not start a second one blindly


def loop(max_minutes=320):
    """Scan every 15 minutes (paper bot checks every 5) for up to ~5h20m, then hand over (GitHub's job limit is 6h).
    Runs weekends too: GitHub's timer once failed to restart it on a Sunday night, so Monday was never scanned."""
    start = pd.Timestamp.now(tz=NY)
    last_cycle, watch, day_in, day_out, asked = None, False, False, False, set()
    while True:
        now = pd.Timestamp.now(tz=NY)
        if (now - start).total_seconds() > max_minutes * 60:
            break
        if 9 * 60 + 29 <= now.hour * 60 + now.minute < 9 * 60 + 45:
            try:   # Dec 22: the 9:30 scan ran first and delayed Gianno's buy-backs by 3 minutes
                trader.bell(now)
            except Exception as e:
                print("bot error:", repr(e))
        if not watch and now.weekday() < 5 and 9 * 60 <= now.hour * 60 + now.minute < 9 * 60 + 28:
            watch = start_job("bell.yml")
        ends_at = session_close_time(now.date()) if now.weekday() < 5 else None
        if ends_at:
            to_close = int(ends_at[:2]) * 60 + int(ends_at[3:5]) - now.hour * 60 - now.minute
            if not day_in and 9 * 60 <= now.hour * 60 + now.minute < 9 * 60 + 24:
                day_in = start_job("desk.yml", play="true")
            if not day_out and 5 < to_close <= 40:
                day_out = start_job("desk.yml", play="true")
        utc = now.tz_convert("UTC")
        for what, on in (("coins", 23 * 60 + 46 <= utc.hour * 60 + utc.minute or utc.hour * 60 + utc.minute < 20),      # Gianno's trades that last days
                         ("funds", bool(ends_at) and 17 * 60 + 40 <= now.hour * 60 + now.minute < 18 * 60 + 15),
                         ("funds ", bool(ends_at) and 3 * 60 + 40 <= now.hour * 60 + now.minute < 4 * 60 + 15
                          and ((now - pd.Timedelta(days=1)).weekday() > 4 or session_close_time((now - pd.Timedelta(days=1)).date()) is None)),
                         ("slip", bool(ends_at) and 8 * 60 + 30 <= now.hour * 60 + now.minute < 8 * 60 + 55),       # his morning shorts: in at 9:00 ...
                         ("slip ", bool(ends_at) and 11 * 60 + 10 <= now.hour * 60 + now.minute < 11 * 60 + 45),      # ... out at 11:30
                         ("mine", bool(ends_at) and 9 * 60 + 35 <= now.hour * 60 + now.minute < 10 * 60 + 5),         # Lorf's short, all day ...
                         ("mine ", bool(ends_at) and 13 * 60 <= now.hour * 60 + now.minute < 13 * 60 + 30),           # ... and the job that waits to take over
                         ("close", bool(ends_at) and 5 < to_close <= 40)):
            if on and what not in asked and start_job("desk.yml", hold=what.strip()):
                asked.add(what)
        if last_cycle is None or now.floor("15min") != last_cycle:
            last_cycle = now.floor("15min")
            if not hourly_alive():
                start_job("desk.yml", hold="dips")
            try:
                cycle(now)
            except Exception as e:
                print("cycle error:", repr(e))
                FAILED.append(dict(at=now.isoformat(timespec="minutes"), error=type(e).__name__))
            try:
                bigmove.run(sys.modules[__name__], now)
            except Exception as e:
                print("big move error:", repr(e))
                FAILED.append(dict(at=now.isoformat(timespec="minutes"), error="big moves " + type(e).__name__))
            try:
                bigtrack.run(sys.modules[__name__], pd.Timestamp.now(tz=NY))
            except Exception as e:
                print("big move track error:", repr(e))
        try:
            trader.manage(pd.Timestamp.now(tz=NY))
        except Exception as e:
            print("bot error:", repr(e))
        try:   # heartbeat: shows in the repo that the loop is alive and what the last scan saw
            (HERE / "data" / "heartbeat.json").write_text(json.dumps(dict(
                loop_alive=last_cycle.isoformat(timespec="minutes"), failed=FAILED[-10:], **HEART)))
        except Exception as e:
            print("heartbeat:", repr(e))
        commit_log()
        nxt = (now.floor("5min") + pd.Timedelta(minutes=5))
        wait = max(30, (nxt - pd.Timestamp.now(tz=NY)).total_seconds() + 20)
        bell = pd.Timestamp.now(tz=NY).normalize() + pd.Timedelta(hours=9, minutes=30, seconds=3)
        to_bell = (bell - pd.Timestamp.now(tz=NY)).total_seconds()
        if 0 < to_bell < wait:
            wait = to_bell      # Gianno buys back right at the 9:30 bell
        if (pd.Timestamp.now(tz=NY) - start).total_seconds() + wait > max_minutes * 60:
            break   # hand over to a fresh run well before GitHub's 6h limit
        ends, t = start + pd.Timedelta(minutes=max_minutes), pd.Timestamp.now(tz=NY)
        at = lambda h, mi: t.normalize() + pd.Timedelta(hours=h, minutes=mi)
        if at(8, 40) <= t < at(9, 0) and ends < at(9, 50):
            break   # never change shifts around the opening bell
        time.sleep(wait)
    print("loop end; asking for the next run")
    out = os.getenv("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write("chain=true\n")


def cycle(now):
    m = now.hour * 60 + now.minute
    wd = now.weekday()
    if (wd == 6 and m >= 20 * 60) or (wd <= 4 and m < 4 * 60) or (wd <= 3 and m >= 20 * 60):
        scan("night", now)   # Sun-Thu 20:00 to Mon-Fri 04:00 NY
        return
    if wd >= 5 or session_close_time(now.date()) is None:
        return   # weekend or market holiday (e.g. Dec 25)
    if 4 * 60 <= m < 9 * 60 + 30:
        scan("pre", now)
    elif 10 * 60 + 35 <= m < 16 * 60:
        report(now, final=False)
    elif 16 * 60 + 5 <= m < 20 * 60:
        report(now, final=True)
        write_review(now)
        scan("post", now)
    else:
        print("Outside scan/report windows; nothing to do.")


if __name__ == "__main__":
    main()
