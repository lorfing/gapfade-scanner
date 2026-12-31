"""
Stock watch: says on Telegram when a stock yann follows for a short (WATCHES) shows signs of turning down after its run.
Alert only, it never trades and is not read by the paper bot. Runs from .github/workflows/watch.yml.

Peak   = highest price since the start of the watch held for two 5-minute closes in a row, any session.
CRACK  = two 5-minute closes in a row at least half a normal day's swing under the peak and, while the
         market is open, also under the day's average traded price.
TURN   = two 5-minute closes in a row under the low of the last full trading day.
OFF    = a new peak after either alert: the turn failed. The watch then starts again from the new peak.
Each alert goes out once per peak.

Tested Dec 23 2026 with hourly closes on 403 US stocks worth $30B+ over two years (1,239 jumps of 8%+
in a day): shorting CRACK or TURN lost slightly on average and won 40-47% of the time after 1-5 days.
So these are heads-ups, not a proven entry.

python watch.py --loop | --dry (prints the current reading, sends nothing)
"""
import json
import os
import sys
import time
from pathlib import Path

import pandas as pd
import yfinance as yf

import scanner as sc

WATCHES = {      # ticker: name, first moment that counts for the peak, day the watch stops by itself
    "ANT": ("ANTHROPIC", "2026-12-23 09:30", "2027-01-23"),
    "PANW": ("PALO ALTO", "2026-12-29 09:30", "2027-01-23"),
    "MRNA": ("MODERNA", "2026-12-29 09:30", "2027-01-23"),
}
SWING_DAYS = 14
SWING_PART = 0.5
MAX_AGE_MIN = 20            # a price older than this is not a live price
CHECK_AGREES = 0.01         # Yahoo's price must be this close to a real Alpaca trade when there is one
EVERY = 120                 # seconds between checks
NY = "America/New_York"
DATA = Path(__file__).parent / "data"


def state_file(ticker):
    return DATA / f"watch_{ticker.lower()}.json"


def read_state(ticker):
    f = state_file(ticker)
    return json.loads(f.read_text()) if f.exists() else {}


def prices(ticker, now):
    """Finished 5-minute bars, 04:00-20:00 New York."""
    d = yf.download([ticker], period="1mo", interval="5m", prepost=True, group_by="ticker",
                    progress=False, threads=False)[ticker].dropna(subset=["Close"]).tz_convert(NY)
    return d[d.index <= now - pd.Timedelta(minutes=5)]


def day_table(bars, close_time):
    """High, low and close of every regular session in the bars."""
    reg = bars.between_time("09:30", "15:59")
    rows = {}
    for day, d in reg.groupby(reg.index.date):
        d = d[d.index.strftime("%H:%M") < (close_time(day) or "16:00")]
        if len(d):
            rows[day] = dict(high=d["High"].max(), low=d["Low"].min(), close=d["Close"].iloc[-1])
    return pd.DataFrame(rows).T


def reading(bars, now, close_time, start, night=()):
    """Everything the rules need. night = [(time, price)] seen overnight, oldest first."""
    days = day_table(bars, close_time)
    today, ct = now.date(), close_time(now.date())
    hm = now.strftime("%H:%M")
    is_open = ct is not None and now.weekday() < 5 and "09:30" <= hm < ct
    done = days if ct and hm >= ct else days[[d < today for d in days.index]]
    last14 = done.tail(SWING_DAYS)
    since = bars[bars.index >= pd.Timestamp(start, tz=NY)]
    closes = [(t, float(p)) for t, p in since["Close"].items()]
    path = sorted(closes + list(night))
    avg = None
    if is_open:
        d = bars[(bars.index.date == today)].between_time("09:30", "15:59")
        if d["Volume"].sum() > 0:
            avg = float(((d["High"] + d["Low"] + d["Close"]) / 3 * d["Volume"]).sum() / d["Volume"].sum())
    return dict(path=path, open=is_open, avg=avg, prev_day=done.index[-1], prev_low=float(done["low"].iloc[-1]),
                prev_close=float(done["close"].iloc[-1]),
                swing=float(((last14["high"] - last14["low"]) / last14["close"]).mean()))


def top(path):
    """Highest level held for two closes in a row, so one wrong print cannot make a peak."""
    p = [x for _, x in path]
    return max(min(a, b) for a, b in zip(p, p[1:]))


def judge(r, state):
    """Returns (events, new state). Events: 'off', 'crack', 'turn'."""
    s = dict(peak=0.0, crack=False, turn=False) | state
    if len(r["path"]) < 2:
        return [], s
    events = []
    peak = top(r["path"])
    if peak > s["peak"]:
        if s["crack"] or s["turn"]:
            events.append("off")
        s.update(peak=peak, crack=False, turn=False)
    last2 = [p for _, p in r["path"][-2:]]
    line = s["peak"] * (1 - SWING_PART * r["swing"])
    crack = all(p <= line for p in last2) and (not r["open"] or (r["avg"] is not None and last2[-1] < r["avg"]))
    turn = all(p < r["prev_low"] for p in last2)
    if turn and not s["turn"]:
        events.append("turn")
        s.update(turn=True, crack=True)
    elif crack and not s["crack"]:
        events.append("crack")
        s["crack"] = True
    return events, s


def message(ticker, event, price, r, s, now):
    name = WATCHES[ticker][0]
    rome = f"{now.tz_convert('Europe/Rome'):%a %H:%M} Rome"
    down = (price / s["peak"] - 1) * 100
    vs = (price / r["prev_close"] - 1) * 100
    now_line = f"Now {price:.2f} ({vs:+.1f}% vs last close)"
    if event == "off":
        return f"❌ {name} ({ticker}): TURN FAILED\n{rome}\n{now_line}\nNew high since the alert. Still climbing."
    if event == "crack":
        return (f"🟠 {name} ({ticker}): FIRST CRACK\n{rome}\n{now_line}\n{down:.1f}% from the top ({s['peak']:.2f})\n"
                "Early sign only, it often bounces.")
    return (f"🔴 {name} ({ticker}): TURNING DOWN\n{rome}\n{now_line}\n{down:.1f}% from the top ({s['peak']:.2f})\n"
            f"Fell under the last full day's low ({r['prev_low']:.2f}).\nStronger sign, not a sure one.")


def official_close(ticker, day, now):
    """The day's closing price including the closing auction, or None when Alpaca has no bar for it.
    The last 5-minute bar misses the auction (Dec 22: 137.51 instead of 137.85)."""
    j = sc.alpaca_get("/v2/stocks/bars", symbols=ticker, timeframe="1Day", feed="sip", limit=10,
                      start=f"{day}T00:00:00Z", end=(now - pd.Timedelta(minutes=16)).tz_convert("UTC").isoformat())
    for b in (j.get("bars") or {}).get(ticker, []):
        if pd.Timestamp(b["t"]).tz_convert(NY).date() == day:
            return float(b["c"])
    return None


def real_trade(ticker, now):
    """Latest trade on the IEX exchange (free and live), or None when there is no recent one."""
    t = (sc.alpaca_get(f"/v2/stocks/{ticker}/trades/latest", feed="iex") or {}).get("trade") or {}
    if not t.get("p") or now - pd.Timestamp(t["t"]).tz_convert(NY) > pd.Timedelta(minutes=5):
        return None
    return float(t["p"])


def check(ticker, now, dry=False):
    state = read_state(ticker)
    hm, wd = now.strftime("%H:%M"), now.weekday()
    overnight = (hm >= "20:00" and wd in (6, 0, 1, 2, 3)) or (hm < "04:00" and wd < 5)
    if not dry and not overnight and (wd >= 5 or not "04:00" <= hm < "20:00" or sc.session_close_time(now.date()) is None):
        return
    night = [(pd.Timestamp(t), p) for t, p in state.get("night", [])]
    if overnight:
        p, ts = (sc.alpaca_overnight([ticker]).get(ticker) or (None, None))[:2]
        ts = ts.tz_convert(NY) if ts is not None else None
        # a trade counts only once, and one every 5 minutes at most, like the daytime closes
        if p and now - ts <= pd.Timedelta(minutes=MAX_AGE_MIN) and (
                not night or ts - night[-1][0] >= pd.Timedelta(minutes=5)):
            night.append((ts, p))
    night = [x for x in night if now - x[0] < pd.Timedelta(days=5)]
    r = reading(prices(ticker, now), now, sc.session_close_time, WATCHES[ticker][1], night)
    if not r["path"]:
        print(ticker, "no prices since the start yet")
        return
    at, price = r["path"][-1]
    if dry:
        r["prev_close"] = official_close(ticker, r["prev_day"], now) or r["prev_close"]
        print(json.dumps(dict(ticker=ticker, at=str(at), price=price, iex=real_trade(ticker, now), peak=top(r["path"]) if len(r["path"]) > 1 else None,
                              **{k: v for k, v in r.items() if k != "path"}), indent=1, default=str))
        return
    if now - at > pd.Timedelta(minutes=MAX_AGE_MIN):
        print(ticker, "last price is old:", at)
        return
    events, new = judge(r, state)
    if events and not overnight:
        real = real_trade(ticker, now)
        if real and abs(real / price - 1) > CHECK_AGREES:
            print(f"{ticker} prices disagree, waiting: Yahoo {price:.2f}, real trade {real:.2f}")
            return
    if events:
        r["prev_close"] = official_close(ticker, r["prev_day"], now) or r["prev_close"]
    for e in events:
        sc.notify(message(ticker, e, price, r, new, now))
    new.update(night=[(t.isoformat(), p) for t, p in night])
    if events:
        new["sent"] = state.get("sent", []) + [dict(time=now.isoformat(timespec="minutes"), event=e, price=round(price, 2),
                                                   peak=round(new["peak"], 2)) for e in events]
    if new != state:
        state_file(ticker).write_text(json.dumps(new, indent=1))


def save():
    import subprocess
    run = lambda *a: subprocess.run(["git", *a], cwd=DATA, capture_output=True, text=True).returncode
    run("add", *[state_file(t).name for t in WATCHES if state_file(t).exists()])
    if run("diff", "--cached", "--quiet"):
        run("commit", "-m", "Update stock watch")
    for _ in range(3):
        if run("pull", "--rebase", "-q") == 0 and run("push", "-q") == 0:
            return
        time.sleep(5)


def loop(max_minutes=320):
    t0, fails, saved = time.time(), dict.fromkeys(WATCHES, 0), None
    while time.time() - t0 < max_minutes * 60:
        now = pd.Timestamp.now(tz=NY)
        for ticker in list(fails):
            name, _, end = WATCHES[ticker]
            if f"{now:%Y-%m-%d}" >= end:
                if not read_state(ticker).get("ended"):
                    sc.notify(f"{name} ({ticker}) watch ended as planned. Ask Claude to restart it if you still want it.")
                    state_file(ticker).write_text(json.dumps(read_state(ticker) | dict(ended=True), indent=1))
                del fails[ticker]
                continue
            try:
                check(ticker, now)
                fails[ticker] = 0
            except Exception as e:
                fails[ticker] += 1
                print(ticker, "check failed:", repr(e)[:300])
                if fails[ticker] == 15:      # half an hour blind: say so instead of staying silent
                    sc.notify(f"⚠️ {name} watch has had no prices for 30 minutes. No alerts until it recovers.")
        if not fails:
            save()
            return False
        # commit on alerts at once, on new peaks at most every 15 minutes
        s = {t: read_state(t) for t in WATCHES}
        sent = sum(len(x.get("sent", [])) for x in s.values())
        if saved is None or sent != saved[0] or (s != saved[2] and time.time() - saved[1] > 900):
            save()
            saved = (sent, time.time(), s)
        time.sleep(EVERY)
    save()
    return True


if __name__ == "__main__":
    sc.load_env()
    if "--loop" in sys.argv:
        again = loop()
        if os.getenv("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write(f"chain={'true' if again else 'false'}\n")
    else:
        for t in WATCHES:
            check(t, pd.Timestamp.now(tz=NY), dry=True)
