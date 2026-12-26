"""Cappucino's third market: chart trading on Bitcoin, Ether and Solana, long and short with leverage, on an exchange (no CFDs).

Prices are Binance's perpetual futures, hour by hour since 2020. Until Dec 2026 this was the 40 biggest coins; he now goes
deep on three. A trade is an order a person could place: a chart tool gives the signal when a candle
closes, then an entry (at market, or a limit order waiting at a level), a stop, a target or a trailing stop, and a time
limit. What happens next is followed hour by hour. When one candle touches both the stop and the target, the stop counts.

Costs: 0.05% for an order at market, 0.02% for a limit order (what OKX, Kraken and Binance charge a small account),
slippage, the real funding, and liquidation: with 5x leverage a coin that moves 19% the wrong way takes the whole stake.

Every tool is written once, for buying. Shorts use the same code on the chart turned upside down.
"""
import functools, math
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
from numba import njit

import lab as L
import sweep
import world as W
from prices import HOME, Panel

FRAMES = {"1h": 1, "4h": 4, "1d": 24}
COINS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
NAMES = dict(zip(COINS, ("Bitcoin", "Ether", "Solana")))
TOP = len(COINS)
MIN_DAY = 20e6
TAKER, MAKER = 0.05, 0.02
SLIP = ((500e6, 0.02), (0, 0.05))                  # % lost per market order: coins trading over $500M a day, and the others
LEVERAGE = 5
LIQ = 1 / LEVERAGE - 0.01
FIRST = pd.Timestamp("2020-01-01")
H0 = int(FIRST.timestamp()) // 3600
EXITS = {                                          # stop: "swing" = where the tool says it is wrong, or so many average candles (ATR)
    "swing-2r": dict(stop="swing", target=2.0, trail=0.0, bars=60),
    "swing-1r": dict(stop="swing", target=1.0, trail=0.0, bars=60),
    "atr-3r": dict(stop=1.5, target=3.0, trail=0.0, bars=60),
    "trail": dict(stop=3.0, target=0.0, trail=3.0, bars=120),
    "time": dict(stop=3.0, target=0.0, trail=0.0, bars=12),
    "ride": dict(stop=8.0, target=0.0, trail=8.0, bars=480),      # a far trailing stop, to stay in a move for days
    "hold": dict(stop=99.0, target=0.0, trail=0.0, bars=24),      # no stop: only the liquidation wall
}
MOVING = {"panic-2", "panic-3"}                    # limit orders that are moved every candle; the others wait 24 candles
IDEAS_ONLY = {"own-fall", "50-days"}               # tools and states for single ideas: his pattern machine leaves them out, so its numbering stays the same
jit = njit(cache=True, nogil=True)


# ---- arithmetic ----
@jit
def ema(x, n, wilder=False):
    a, out = (1 / n if wilder else 2 / (n + 1)), np.empty(len(x))
    y = np.nan
    for i in range(len(x)):
        if not np.isnan(x[i]):
            y = x[i] if np.isnan(y) else y + a * (x[i] - y)
        out[i] = y if i >= n - 1 else np.nan
    return out


@jit
def mean(x, n):
    out, s, bad = np.full(len(x), np.nan), 0.0, 0
    for i in range(len(x)):
        if np.isnan(x[i]):
            bad += 1
        else:
            s += x[i]
        if i >= n:
            if np.isnan(x[i - n]):
                bad -= 1
            else:
                s -= x[i - n]
        if i >= n - 1 and not bad:
            out[i] = s / n
    return out


@jit
def std(x, n):
    out = np.full(len(x), np.nan)
    for i in range(n - 1, len(x)):
        m = 0.0
        for j in range(i - n + 1, i + 1):
            m += x[j]
        m /= n
        s = 0.0
        for j in range(i - n + 1, i + 1):
            s += (x[j] - m) ** 2
        out[i] = (s / n) ** 0.5
    return out


@jit
def high(x, n):
    out = np.full(len(x), np.nan)
    for i in range(n - 1, len(x)):
        m = x[i]
        for j in range(i - n + 1, i):
            if x[j] > m:
                m = x[j]
        out[i] = m
    return out


def low(x, n):
    return -high(-x, n)


def lag(x, k=1):
    out = np.full(len(x), np.nan)
    if k < len(x):
        out[k:] = x[:-k]
    return out


@jit
def swings(h, l, k):
    """The last two swing highs and lows known at each candle: a high is one only once k candles have passed below it.
    Columns: high, its candle, the high before, its candle, and the same for the lows."""
    n = len(h)
    out, now = np.full((n, 8), np.nan), np.full(8, np.nan)
    for i in range(n):
        m = i - k
        if m >= k:
            up = dn = True
            for j in range(m - k, m + k + 1):
                if h[j] > h[m] or (h[j] == h[m] and j < m):
                    up = False
                if l[j] < l[m] or (l[j] == l[m] and j < m):
                    dn = False
            if up:
                now[2], now[3], now[0], now[1] = now[0], now[1], h[m], m
            if dn:
                now[6], now[7], now[4], now[5] = now[4], now[5], l[m], m
        out[i] = now
    return out


@jit
def levels(h, l, c, atr, k, touches):
    """Support and resistance: a price where at least `touches` of the last 16 swing points lie together.
    Per candle: the nearest such level under yesterday's close and the nearest above it."""
    n = len(h)
    out, pts, m = np.full((n, 2), np.nan), np.full(16, np.nan), 0
    for i in range(1, n):
        q = i - k
        if q >= k:
            up = dn = True
            for j in range(q - k, q + k + 1):
                up &= h[j] <= h[q]
                dn &= l[j] >= l[q]
            if up:
                pts[m % 16] = h[q]
                m += 1
            if dn:
                pts[m % 16] = l[q]
                m += 1
        w = 0.5 * atr[i - 1]
        if m < 16 or np.isnan(w):
            continue
        for a in range(16):
            cnt, tot = 0, 0.0
            for b in range(16):
                if abs(pts[b] - pts[a]) <= w:
                    cnt += 1
                    tot += pts[b]
            if cnt >= touches:
                v = tot / cnt
                if v <= c[i - 1] and not v <= out[i, 0]:
                    out[i, 0] = v
                if v > c[i - 1] and not v >= out[i, 1]:
                    out[i, 1] = v
    return out


@jit
def supertrend(h, l, c, atr, mult):
    n = len(c)
    up, lo, hi, d = np.zeros(n), np.nan, np.nan, 1.0
    for i in range(n):
        if np.isnan(atr[i]):
            continue
        m = (h[i] + l[i]) / 2
        a, b = m - mult * atr[i], m + mult * atr[i]
        lo = a if np.isnan(lo) or a > lo or c[i - 1] < lo else lo
        hi = b if np.isnan(hi) or b < hi or c[i - 1] > hi else hi
        if c[i] > hi:
            d = 1.0
        elif c[i] < lo:
            d = -1.0
        up[i] = d
    return up


@jit
def sar(h, l):
    n = len(h)
    up = np.ones(n)
    d, af, ep, s = 1.0, 0.02, h[0], l[0]
    for i in range(1, n):
        s += af * (ep - s)
        if d > 0 and l[i] < s:
            d, s, ep, af = -1.0, ep, l[i], 0.02
        elif d < 0 and h[i] > s:
            d, s, ep, af = 1.0, ep, h[i], 0.02
        elif d > 0 and h[i] > ep:
            ep, af = h[i], min(af + 0.02, 0.2)
        elif d < 0 and l[i] < ep:
            ep, af = l[i], min(af + 0.02, 0.2)
        up[i] = d
    return up


@jit
def blocks(o, h, l, c, atr, sw, kind, push):
    """After a break of structure with a strong move: a limit order back at where the move began.
    kind 0 = order block (the last falling candle before the rise), 1 = the 61.8% pullback of the rise.
    Returns (limit price, stop) at the candle of the break."""
    n = len(c)
    lim, stp = np.full(n, np.nan), np.full(n, np.nan)
    for i in range(2, n):
        top = sw[i, 0]
        if not (c[i] > top and c[i - 1] <= top) or np.isnan(atr[i]):
            continue
        m = int(sw[i, 1])
        for j in range(m, i + 1):
            if l[j] < l[m]:
                m = j
        if c[i] - l[m] < push * atr[i]:
            continue
        if kind == 1:
            lim[i], stp[i] = h[i] - 0.618 * (h[i] - l[m]), l[m] - 0.1 * atr[i]
            continue
        for q in range(min(m + 1, i - 1), max(m - 6, -1), -1):
            if c[q] < o[q]:
                if h[q] < c[i]:
                    lim[i], stp[i] = h[q], min(l[q], l[m]) - 0.1 * atr[i]
                break
    return lim, stp


@jit
def since(x, start):
    """Lowest x from candle start[i] + 1 to the candle before i."""
    out = np.full(len(x), np.nan)
    for i in range(len(x)):
        if not np.isnan(start[i]):
            m = np.inf
            for j in range(int(start[i]) + 1, i):
                m = min(m, x[j])
            out[i] = m
    return out


@jit
def follow(o, h, l, c, fund, at, lim, stop, risk, target, trail, life, hold, side):
    """Every order, hour by hour. All prices are logs, and upside down for shorts.
    Returns per order: hour in, hour out, % made before costs, funding paid (%), how it ended (0 never filled, 1 stop, 2 target, 3 time, 4 liquidated)."""
    n, K = len(c), len(at)
    out = np.zeros((K, 5))
    wall = math.log(1 - LIQ) if side > 0 else -math.log(1 + LIQ)
    for k in range(K):
        i = at[k]
        if i >= n:
            continue
        limit = not np.isnan(lim[k])
        p = o[i]
        if limit:
            j, end, found = i, min(i + life, n), False
            while j < end:
                if l[j] < lim[k]:
                    found = True
                    break
                j += 1
            if not found or o[j] <= stop[k]:
                continue
            i, p = j, min(o[j], lim[k])
        s = p - risk[k] if np.isnan(stop[k]) else min(stop[k], p - 0.3 * risk[k])
        r, t = p - s, np.inf
        if target > 0:
            t = p + target * r
        liq, best, kind = p + wall, h[i] if not limit else p, 3
        if s < liq:
            s = liq
        last = min(i + hold, n) - 1
        x, j = c[last], i
        while j <= last:
            if l[j] <= s:
                x = max(min(s, o[j]) if j > i else s, liq)
                kind = 4 if s <= liq else 1
                break
            if h[j] >= t and (j > i or not limit or c[j] >= t):      # the high of the hour the limit order filled may have come before it
                x, kind = t, 2
                break
            if trail > 0:
                best = max(best, h[j])
                s = max(s, best - trail * risk[k])
            j += 1
        j = min(j, last)
        move = math.exp(x - p) - 1 if side > 0 else 1 - math.exp(p - x)
        out[k, 0], out[k, 1], out[k, 2], out[k, 3], out[k, 4] = i, j, 100 * move, side * (fund[j] - fund[i]), kind
    return out


@jit
def one_at_a_time(coin, start, end, ok):
    """A coin that is already in a trade takes no second one. Rows are sorted by coin and hour of entry."""
    out, last, free = np.zeros(len(ok), np.bool_), -1, -1
    for i in range(len(ok)):
        if coin[i] != last:
            last, free = coin[i], -1
        if ok[i] and start[i] > free:
            out[i] = True
            free = end[i]
    return out


# ---- one coin on one time frame ----
class Frame:
    """Candles of one coin. side -1 turns the chart upside down. z stretches every setting (Francesca's test)."""

    def __init__(self, bars, k, side=1, z=1.0):
        self.k, self.side, self.z, self._m = k, side, z, {}
        o, h, l, c, usd, buy, fund = bars
        n = len(c) // k
        cut = lambda x: x[:n * k].reshape(n, k)
        o, h, l, c = cut(o)[:, 0], cut(h).max(1), cut(l).min(1), cut(c)[:, -1]
        self.o, self.h, self.l, self.c = (o, h, l, c) if side > 0 else (-o, -l, -h, -c)
        self.usd, b = cut(usd).sum(1), cut(buy).sum(1)
        self.lean = side * (np.divide(b, self.usd, out=np.full(n, 0.5), where=self.usd > 0) - 0.5) * 100      # % more buying than selling at market
        self.paid = side * cut(fund)[:, -1]                                                                   # running total of funding
        self.n = n

    def len(self, n):
        return max(int(round(n * self.z)), 2)

    def __getattr__(self, name):                          # indicators are worked out once, when asked for
        if name.startswith("_") or name not in IND:
            raise AttributeError(name)
        if name not in self._m:
            with np.errstate(all="ignore"):
                self._m[name] = IND[name](self)
        return self._m[name]


def rsi(f, n=14):
    d = f.c - lag(f.c)
    u, w = ema(np.where(np.isnan(d), np.nan, np.maximum(d, 0)), f.len(n), True), ema(np.where(np.isnan(d), np.nan, np.maximum(-d, 0)), f.len(n), True)
    return 100 * u / (u + w)


def adx(f):
    n = f.len(14)
    up, dn = f.h - lag(f.h), lag(f.l) - f.l
    a = ema(np.where(np.isnan(up), np.nan, np.where((up > dn) & (up > 0), up, 0.0)), n, True)
    b = ema(np.where(np.isnan(up), np.nan, np.where((dn > up) & (dn > 0), dn, 0.0)), n, True)
    return np.column_stack([a, b, ema(100 * np.abs(a - b) / (a + b), n, True)])


def cloud(f):
    mid = lambda n: (high(f.h, f.len(n)) + low(f.l, f.len(n))) / 2
    t, k = mid(9), mid(26)
    a, b = lag((t + k) / 2, f.len(26)), lag(mid(52), f.len(26))
    return np.column_stack([t, k, np.maximum(a, b), np.minimum(a, b)])


def stoch(f):
    lo, hi = low(f.l, f.len(14)), high(f.h, f.len(14))
    return mean(100 * (f.c - lo) / (hi - lo), 3)


def vwap(f):
    n = max(f.len(24), 5)
    m = mean(f.c * f.usd, n) / mean(f.usd, n)
    return m, np.sqrt(np.maximum(mean((f.c - m) ** 2 * f.usd, n) / mean(f.usd, n), 0))


IND = dict(
    tr=lambda f: np.fmax(f.h, lag(f.c)) - np.fmin(f.l, lag(f.c)),
    atr=lambda f: ema(f.tr, 14, True),
    sw=lambda f: swings(f.h, f.l, f.len(5)),
    lv=lambda f: levels(f.h, f.l, f.c, f.atr, f.len(5), 3),
    ma9=lambda f: ema(f.c, f.len(9)), ma21=lambda f: ema(f.c, f.len(21)), ma50=lambda f: ema(f.c, f.len(50)), ma200=lambda f: ema(f.c, f.len(200)),
    mid=lambda f: mean(f.c, f.len(20)), sd=lambda f: std(f.c, f.len(20)),
    tight=lambda f: f.sd / mean(f.sd, f.len(100)),
    rsi=rsi, rsi2=lambda f: rsi(f, 2), adx=adx, cloud=cloud, stoch=stoch, vwap=vwap,
    macd=lambda f: ema(f.c, f.len(12)) - ema(f.c, f.len(26)),
    macds=lambda f: ema(f.macd, f.len(9)),
    st=lambda f: supertrend(f.h, f.l, f.c, f.atr, 3 * f.z), sar=lambda f: sar(f.h, f.l),
    busy=lambda f: f.usd / lag(mean(f.usd, f.len(20))),
    body=lambda f: (f.c - f.o) / lag(f.atr),
    obv=lambda f: np.cumsum(np.sign(np.nan_to_num(f.c - lag(f.c))) * f.usd),
    dip=lambda f: low(f.l, 10) - 0.1 * f.atr,               # default "swing" stop: under the last 10 candles
    day=lambda f: max(24 // f.k, 1),                         # candles in a day
    top=lambda f: high(f.h, f.day), bottom=lambda f: low(f.l, f.day),      # of the last 24 hours
    normal=lambda f: lag(mean(f.top - f.bottom, 20 * f.day), f.day),       # what a day usually spans, over the 20 days before this one
    toll=lambda f: (f.paid - lag(f.paid, max(72 // f.k, 1))) / 3,      # funding a day over the last 3 days
    leanz=lambda f: (f.lean - mean(f.lean, 50)) / std(f.lean, 50),
)


# ---- the tools. Each returns (signal, limit price or None, stop or None): the candle's close gives the signal ----
def up(x, y):
    """x crosses above y on this candle."""
    y = np.broadcast_to(y, x.shape)
    return (x > y) & (lag(x) <= lag(y))


def _bos(f, turn):
    s = f.sw
    rising = s[:, 4] > s[:, 6]
    falling = (s[:, 4] < s[:, 6]) & (s[:, 0] < s[:, 2])
    return up(f.c, s[:, 0]) & (lag(s[:, 0]) == s[:, 0]) & (falling if turn else rising), None, s[:, 4] - 0.1 * f.atr


def _sweep(f):
    s = f.sw
    return (f.l < s[:, 4]) & (f.c > s[:, 4]) & (since(f.l, s[:, 5]) >= s[:, 4]), None, f.l - 0.1 * f.atr


def _line(f, a, b):
    s, i = f.sw, np.arange(f.n)
    slope = (s[:, a] - s[:, b]) / (s[:, a + 1] - s[:, b + 1])
    return s[:, a] + slope * (i - s[:, a + 1]), slope


def _trend_break(f):
    y, k = _line(f, 0, 2)
    return (f.c > y) & (lag(f.c) <= y - k) & (k < 0) & (lag(f.sw[:, 1]) == f.sw[:, 1]), None, None


def _trend_bounce(f):
    y, k = _line(f, 4, 6)
    return (f.l <= y) & (f.c > y) & (lag(f.c) > y - k) & (k > 0), None, np.minimum(f.l, y) - 0.25 * f.atr


def _gap(f, deep):
    a = lag(f.h, 2)
    ok = (f.l - a > 0.3 * f.z * f.atr) & (lag(f.body) > f.z)
    return ok, (f.l + a) / 2 if deep else f.l, np.minimum(lag(f.l), lag(f.l, 2)) - 0.1 * f.atr


def _block(f, kind):
    lim, stp = blocks(f.o, f.h, f.l, f.c, f.atr, f.sw, kind, 2.5 * f.z)
    return np.isfinite(lim), lim, stp


def _divergence(f):
    s = f.sw
    r = np.append(f.rsi, np.nan)
    at = lambda col: r[np.where(np.isnan(s[:, col]), f.n, np.nan_to_num(s[:, col])).astype(int)]
    new = s[:, 5] != lag(s[:, 5])
    return new & (s[:, 4] < s[:, 6]) & (at(5) > at(7) + 3) & (at(7) < 40), None, s[:, 4] - 0.1 * f.atr


def _sr(f, what):
    lo, hi = f.lv[:, 0], f.lv[:, 1]
    if what == "bounce":
        return (f.l <= lo) & (f.c > lo), None, np.minimum(f.l, lo) - 0.25 * f.atr
    ok = f.c > hi
    return (ok, None, hi - f.atr) if what == "break" else (ok, hi, hi - f.atr)


def _panic(f, days):
    lim = f.top - days * f.z * f.normal
    return f.c > lim, lim, lim - f.normal


def _own_fall(f):
    """How far the coin moved in 12 hours beyond what Bitcoin's move explains, in its own normal moves of the last 60 days."""
    k = f.len(max(12 // f.k, 1))
    x, y = f.c - lag(f.c), f.btc.c - lag(f.btc.c)
    n = f.len(30 * f.day)
    link = (mean(x * y, n) - mean(x, n) * mean(y, n)) / (mean(y * y, n) - mean(y, n) ** 2)
    own = x - lag(link) * y
    return mean(own, k) * k ** 0.5 / std(own, f.len(60 * f.day)) < -2 * f.z, None, None


TOOLS = {
    "bos": ("a break of structure (BOS) with the trend", lambda f: _bos(f, False)),
    "choch": ("a break of structure that turns the trend (CHoCH)", lambda f: _bos(f, True)),
    "order-block": ("a limit order at the order block left by a strong break of structure", lambda f: _block(f, 0)),
    "fib-618": ("a limit order at the 61.8% Fibonacci pullback after a break of structure", lambda f: _block(f, 1)),
    "fair-value-gap": ("a limit order at the edge of a fair value gap", lambda f: _gap(f, False)),
    "fair-value-gap-mid": ("a limit order in the middle of a fair value gap", lambda f: _gap(f, True)),
    "liquidity-sweep": ("a sweep of the last swing point that closes back inside", _sweep),
    "trendline-break": ("a break of the trendline", _trend_break),
    "trendline-bounce": ("a bounce off the trendline", _trend_bounce),
    "level-bounce": ("a bounce off support or resistance touched 3 times", lambda f: _sr(f, "bounce")),
    "level-break": ("a break of support or resistance touched 3 times", lambda f: _sr(f, "break")),
    "level-retest": ("a limit order at a broken support or resistance level", lambda f: _sr(f, "retest")),
    "bollinger-break": ("a close outside the Bollinger band", lambda f: (up(f.c, f.mid + 2 * f.sd), None, f.mid)),
    "bollinger-squeeze": ("a close outside the Bollinger band after a squeeze", lambda f: (up(f.c, f.mid + 2 * f.sd) & (lag(f.tight) < 0.7), None, f.mid)),
    "bollinger-fade": ("a return inside the Bollinger band", lambda f: (up(f.c, f.mid - 2 * f.sd), None, None)),
    "keltner-break": ("a close outside the Keltner channel", lambda f: (up(f.c, f.ma21 + 2 * f.atr), None, f.ma21)),
    "range-20": ("a close beyond the last 20 candles", lambda f: (up(f.c, lag(high(f.h, f.len(20)))), None, None)),
    "range-55": ("a close beyond the last 55 candles", lambda f: (up(f.c, lag(high(f.h, f.len(55)))), None, None)),
    "false-break": ("a false break of the 20-candle range", lambda f: ((f.l < lag(low(f.l, f.len(20)))) & (f.c > lag(low(f.l, f.len(20)))), None, f.l - 0.1 * f.atr)),
    "rsi-back": ("RSI coming back from an extreme (30/70)", lambda f: (up(f.rsi, 30.0), None, None)),
    "rsi-strong": ("RSI pushing through 70 (30 for shorts)", lambda f: (up(f.rsi, 70.0), None, None)),
    "rsi-2": ("a 2-candle RSI extreme inside the trend", lambda f: ((f.rsi2 < 5) & (f.c > f.ma200), None, None)),
    "rsi-divergence": ("an RSI divergence", _divergence),
    "macd-cross": ("a MACD cross", lambda f: (up(f.macd, f.macds), None, None)),
    "macd-cross-late": ("a MACD cross against the last move", lambda f: (up(f.macd, f.macds) & (f.macd < 0), None, None)),
    "macd-zero": ("MACD crossing zero", lambda f: (up(f.macd, 0.0), None, None)),
    "average-9-21": ("the 9 average crossing the 21", lambda f: (up(f.ma9, f.ma21), None, None)),
    "average-21-50": ("the 21 average crossing the 50", lambda f: (up(f.ma21, f.ma50), None, None)),
    "average-50-200": ("the 50 average crossing the 200", lambda f: (up(f.ma50, f.ma200), None, None)),
    "average-pullback": ("a pullback to the 21 average inside the trend", lambda f: ((f.l <= f.ma21) & (f.c > f.ma21) & (f.ma21 > f.ma50) & (f.ma50 > f.ma200), None, f.ma50)),
    "supertrend": ("a Supertrend flip", lambda f: ((f.st > 0) & (lag(f.st) < 0), None, None)),
    "parabolic-sar": ("a parabolic SAR flip", lambda f: ((f.sar > 0) & (lag(f.sar) < 0), None, None)),
    "ichimoku-cloud": ("a break of the Ichimoku cloud", lambda f: (up(f.c, f.cloud[:, 2]), None, f.cloud[:, 3])),
    "ichimoku-cross": ("an Ichimoku line cross", lambda f: (up(f.cloud[:, 0], f.cloud[:, 1]) & (f.c > f.cloud[:, 2]), None, None)),
    "adx-trend": ("a new trend by ADX", lambda f: (up(f.adx[:, 2], 25.0) & (f.adx[:, 0] > f.adx[:, 1]), None, None)),
    "stochastic": ("the Stochastic coming back from an extreme", lambda f: (up(f.stoch, 20.0), None, None)),
    "vwap-cross": ("a cross of the moving VWAP", lambda f: (up(f.c, f.vwap[0]), None, None)),
    "vwap-fade": ("a stretch of 2.5 deviations from the moving VWAP", lambda f: (up(-(f.c - f.vwap[0]) / f.vwap[1], 2.5 * f.z), None, None)),
    "engulfing": ("an engulfing candle", lambda f: ((f.c > lag(f.o)) & (f.o <= lag(f.c)) & (lag(f.c) < lag(f.o)) & (f.body > f.z), None, f.l - 0.1 * f.atr)),
    "pin-bar": ("a pin bar", lambda f: ((np.minimum(f.o, f.c) - f.l > 0.66 * (f.h - f.l)) & (f.h - f.l > 1.5 * f.z * lag(f.atr)), None, f.l - 0.1 * f.atr)),
    "inside-bar": ("a break of an inside bar", lambda f: ((lag(f.h) < lag(f.h, 2)) & (lag(f.l) > lag(f.l, 2)) & (f.c > lag(f.h, 2)), None, lag(f.l, 2))),
    "three-candles": ("three strong candles in a row", lambda f: ((f.body > 0.5 * f.z) & (lag(f.body) > 0.5 * f.z) & (lag(f.body, 2) > 0.5 * f.z), None, None)),
    "big-candle": ("a candle of 3 normal ranges, followed", lambda f: (f.body > 3 * f.z, None, None)),
    "big-candle-fade": ("a candle of 3 normal ranges, faded", lambda f: (f.body < -3 * f.z, None, None)),
    "volume-climax": ("a sell-off (or run) on 4 times normal volume that closes off its extreme", lambda f: ((f.busy > 4 * f.z) & (f.l < lag(low(f.l, 20))) & (f.c > f.l + 0.4 * (f.h - f.l)), None, f.l - 0.1 * f.atr)),
    "volume-break": ("a 20-candle break on 3 times normal volume", lambda f: (up(f.c, lag(high(f.h, 20))) & (f.busy > 3 * f.z), None, None)),
    "obv-break": ("on-balance volume breaking out before the price", lambda f: (up(f.obv, lag(high(f.obv, f.len(50)))) & (f.c < lag(high(f.h, f.len(50)))), None, None)),
    "buyers-rush": ("unusually many buyers at market, followed", lambda f: (up(f.leanz, 2.5 * f.z), None, None)),
    "sellers-rush": ("unusually many sellers at market, faded", lambda f: (up(-f.leanz, 2.5 * f.z), None, None)),
    # distances counted in normal days: how far price usually travels in 24 hours
    "panic-2": ("a limit order 2 normal days below the 24-hour high (above the low for shorts), moved every candle", lambda f: _panic(f, 2.0)),
    "panic-3": ("a limit order 3 normal days below the 24-hour high (above the low for shorts), moved every candle", lambda f: _panic(f, 3.0)),
    "day-burst": ("a run of 1.5 normal days within 24 hours, followed", lambda f: (up(f.c, f.bottom + 1.5 * f.z * f.normal), None, None)),
    "calm-day-break": ("a break of the last 24 hours when they were unusually calm", lambda f: ((f.c > lag(f.top)) & (lag(f.top - f.bottom) < 0.6 * f.z * f.normal), None, lag(f.bottom))),
    "days-2": ("a close beyond the last 2 days", lambda f: (up(f.c, lag(high(f.h, f.len(2 * f.day)))), None, None)),
    "days-5": ("a close beyond the last 5 days", lambda f: (up(f.c, lag(high(f.h, f.len(5 * f.day)))), None, None)),
    "days-20": ("a close beyond the last 20 days", lambda f: (up(f.c, lag(high(f.h, f.len(20 * f.day)))), None, None)),
    "crowd-pays": ("the other side paying heavy funding", lambda f: (up(-f.toll, 0.1 * f.z), None, None)),
    "crowd-pays-follow": ("the own side paying heavy funding, followed", lambda f: (up(f.toll, 0.15 * f.z), None, None)),
    "own-fall": ("a 12-hour move against it of 2 normal moves more than Bitcoin explains", _own_fall),
}
# what else must be true at the signal. "with" and "against" are seen from the trade's own direction
STATES = {
    "with-trend": ("with the 200 average", lambda f, b, d: f.c > f.ma200), "against-trend": ("against the 200 average", lambda f, b, d: f.c < f.ma200),
    "structure": ("while the swings step in its direction", lambda f, b, d: (f.sw[:, 0] > f.sw[:, 2]) & (f.sw[:, 4] > f.sw[:, 6])),
    "day-with": ("with the daily trend", lambda f, b, d: d[0]), "day-against": ("against the daily trend", lambda f, b, d: ~d[0]),
    "btc-with": ("with Bitcoin's daily trend", lambda f, b, d: d[1]), "btc-against": ("against Bitcoin's daily trend", lambda f, b, d: ~d[1]),
    "btc-moving": ("while Bitcoin moves the same way", lambda f, b, d: b.c > b.ma21), "btc-lagging": ("while Bitcoin moves the other way", lambda f, b, d: b.c < b.ma21),
    "stretched": ("when RSI is over 60 (under 40 for shorts)", lambda f, b, d: f.rsi > 60), "washed-out": ("when RSI is under 40 (over 60 for shorts)", lambda f, b, d: f.rsi < 40),
    "busy": ("on 1.5 times normal volume", lambda f, b, d: f.busy > 1.5), "quiet": ("on light volume", lambda f, b, d: f.busy < 0.8),
    "tight": ("after a calm spell", lambda f, b, d: f.tight < 0.8), "wild": ("in a wild spell", lambda f, b, d: f.tight > 1.3),
    "trending": ("when ADX is over 25", lambda f, b, d: f.adx[:, 2] > 25), "ranging": ("when ADX is under 20", lambda f, b, d: f.adx[:, 2] < 20),
    "own-orders": ("with market orders on its side", lambda f, b, d: f.lean > 1), "other-orders": ("with market orders on the other side", lambda f, b, d: f.lean < -1),
    "paid": ("while the other side pays funding", lambda f, b, d: f.toll < 0), "crowded": ("while its own side pays over 0.05% a day", lambda f, b, d: f.toll > 0.05),
    "wide": ("on a candle twice as wide as usual", lambda f, b, d: f.h - f.l > 2 * lag(mean(f.h - f.l, 7 * f.day))),
    "weekday": ("from Monday to Friday", lambda f, b, d: ~d[2]),
    "50-days": ("on the right side of its 50-day average at that hour", lambda f, b, d: f.c > mean(f.c, 50 * f.day)),
    "weekend": ("at the weekend", lambda f, b, d: d[2]), "us-hours": ("while New York trades", lambda f, b, d: d[3]),
}


# ---- the market ----
class Charts:
    what, tide_name, name = "coins", "Bitcoin", "charts"
    cal = {}

    def __init__(self, coins, use, rank, usd):
        """coins = {name: (first hour, 7 rows of hourly numbers)}; use, rank, usd = days x coins (in the pool, place by size, dollars a day)."""
        self.coins, self.syms = coins, list(coins)
        self.use, self.rank, self.usd = use, rank, usd
        days = pd.date_range(FIRST - pd.Timedelta(days=L.WARM), periods=L.WARM + len(use))        # so that day number WARM is the first real one
        self.p = Panel(days, self.syms, {f: np.empty((len(days), 0)) for f in "ohlc"} | dict(dv=np.empty((len(days), 0)), raw=np.empty((len(days), 0))), {})
        self._events = functools.lru_cache(maxsize=4)(self._signals)
        self._frames = functools.lru_cache(maxsize=2)(self._candles)      # hourly candles of all coins fill the memory
        self.drift = self._drift()

    def _drift(self, only=None):
        """What an average hour in these coins (or in one of them) paid, for each period: the bar a trade must beat is holding for as long as it did."""
        T = len(self.use) * 24
        tot, cnt = np.zeros(T), np.zeros(T)
        for j, s in enumerate(self.syms):
            if only not in (None, s):
                continue
            a, x = self.coins[s]
            r = np.expm1(np.diff(x[3], prepend=x[3][0]))
            ok = np.repeat(self.use[:, j], 24)[a:a + len(r)]
            tot[a:a + len(r)][ok] += r[ok]
            cnt[a:a + len(r)][ok] += 1
        h = tot / np.maximum(cnt, 1)
        cut = [0, *(((d - FIRST).days * 24) for d in (L.CHECK_FROM, L.FINAL_FROM)), T]
        return [100 * h[a:b].mean() if len(h[a:b]) else 0.0 for a, b in zip(cut, cut[1:])]

    def _candles(self, tf, side, z):
        k = FRAMES[tf]
        with ThreadPoolExecutor(4) as ex:
            fr = dict(zip(self.syms, ex.map(lambda s: Frame(self.coins[s][1], k, side, z), self.syms)))
            day = dict(zip(self.syms, ex.map(lambda s: Frame(self.coins[s][1], 24, side, 1.0), self.syms))) if k < 24 else fr
        return fr, day

    def surroundings(self, s, tf, side, z):
        """Bitcoin's candles lined up with this coin's, the daily trends known then, weekend, New York hours."""
        k, (fr, day), a = FRAMES[tf], self._frames(tf, side, z), self.coins[s][0]
        f, b0 = fr[s], self.coins["BTCUSDT"][0]
        shift = (a - b0) // k
        ix = np.arange(f.n) + shift
        bad = (ix < 0) | (ix >= fr["BTCUSDT"].n)
        ix = np.clip(ix, 0, fr["BTCUSDT"].n - 1)
        b = _Lined(fr["BTCUSDT"], ix, bad)
        end = a + (np.arange(f.n) + 1) * k                       # the hour this candle is over
        def daily(name):
            d, da = day[name], self.coins[name][0]
            i = (end - da) // 24 - 1                              # last finished day
            t = d.c > d.ma50
            ok = (i >= 0) & (i < d.n)
            return ok & t[np.clip(i, 0, d.n - 1)]
        dow = (end // 24 + 2) % 7                                 # 2020-01-01 was a Wednesday; 0 = Monday
        hour = end % 24
        return f, b, (daily(s), daily("BTCUSDT"), dow >= 5, (hour >= 14) & (hour < 21) & (dow < 5))

    def _signals(self, tool, tf, side, z, states):
        """All signals of a tool on all coins, with what else was true then."""
        k, fn = FRAMES[tf], TOOLS[tool][1]
        self._frames(tf, side, z)

        def one(j):
            s = self.syms[j]
            with np.errstate(all="ignore"):
                f, b, d = self.surroundings(s, tf, side, z)
                f.btc = b
                ok, lim, stop = fn(f)
                a = self.coins[s][0]
                at = a + (np.arange(f.n) + 1) * k                 # the hour after the candle closed
                day = np.minimum(at // 24, len(self.use) - 1)
                i = np.flatnonzero(ok & np.isfinite(f.atr) & self.use[day, j] & (np.arange(f.n) >= 60))
                stop = f.dip if stop is None else stop
                return dict(j=np.full(len(i), j), at=at[i] - a, day=day[i], risk=f.atr[i], stop=stop[i], lim=lim[i] if lim is not None else np.full(len(i), np.nan),
                            **{q: np.asarray(c(f, b, d), bool)[i] for q in states for c in (STATES[q][1],)})
        with ThreadPoolExecutor(4) as ex:
            parts = [x for x in ex.map(one, range(len(self.syms))) if len(x["j"])]
        return {q: np.concatenate([x[q] for x in parts]) for q in parts[0]} if parts else None

    def orders(self, tool, tf, side, plan, z=1.0, stretch=1.0, delay=0, stop_hour=None, states=tuple(STATES)):
        """Every signal of a tool played out with one exit plan, before choosing among them."""
        e, x, k = self._events(tool, tf, side, z, states), EXITS[plan], FRAMES[tf]
        if e is None:
            return None
        hold, life = x["bars"] * k, k if tool in MOVING else 24 * k
        rows = np.zeros((len(e["j"]), 5))
        first = np.flatnonzero(np.diff(e["j"], prepend=-1))
        for a, b in zip(first, [*first[1:], len(e["j"])]):
            h0, bars = self.coins[self.syms[e["j"][a]]]
            o, h, l, c, _, _, fund = bars
            if side < 0:
                o, h, l, c = -o, -l, -h, -c
            risk = e["risk"][a:b] * (stretch if x["stop"] == "swing" else x["stop"] * stretch)
            stop = e["stop"][a:b] if x["stop"] == "swing" else np.full(b - a, np.nan)
            at = e["at"][a:b] + delay * k
            r = follow(o, h, l, c, fund, at, e["lim"][a:b], stop, risk, x["target"] * (stretch if x["stop"] == "swing" else 1), x["trail"] / x["stop"] if x["trail"] else 0.0, life, hold, side)
            r[:, 0] += h0
            r[:, 1] += h0
            if stop_hour is not None:
                r[h0 + at + life * np.isfinite(e["lim"][a:b]) + hold > stop_hour, 4] = 0
            rows[a:b] = r
        by = np.lexsort((-np.nan_to_num(e["lim"], nan=np.inf), rows[:, 0], e["j"]))      # in the order they were filled, the nearest price first: with several limit orders waiting on
        rows, e = rows[by], {q: v[by] for q, v in e.items()}                    # a coin, the first fill wins, whatever a later one would have made
        ok = rows[:, 4] > 0
        day = np.minimum(rows[:, 0].astype(int) // 24, len(self.use) - 1)
        usd = self.usd[day, e["j"]]
        slip = np.where(usd >= SLIP[0][0], SLIP[0][1], SLIP[1][1])
        limit, kind = np.isfinite(e["lim"]), rows[:, 4].astype(int)
        fee = np.where(limit, MAKER, TAKER + slip) + np.where(kind == 2, MAKER, TAKER + slip * np.where(np.isin(kind, (1, 4)), 2, 1))
        return dict(ok=ok, coin=e["j"], start=rows[:, 0].astype(int), end=rows[:, 1].astype(int), gross=rows[:, 2], fund=rows[:, 3], fee=fee, kind=kind, day=day,
                    rank=self.rank[e["day"], e["j"]], usd=usd, states=e)

    def validate(self, s):
        assert s.get("market") == "charts" and s.get("entry") == "chart", "a chart idea has market charts and entry chart"
        assert s.get("side") in ("long", "short"), "side must be long or short"
        c = s.get("chart") or [None] * 3
        assert len(c) == 3 and c[0] in TOOLS and c[1] in FRAMES and c[2] in EXITS, f"unknown chart setup {c}"
        assert all(len(w) == 3 and w[0] in STATES and w[1:] == ["=", 1] for w in s.get("when", [])), f"unknown state in {s.get('when')}"
        assert (s.get("universe") or {}).get("top") == TOP, "he trades three coins now: universe must be {top: 3}"
        assert s["universe"].get("only", COINS[0]) in COINS, f"only must be one of {COINS}"
        assert s.get("exit") == exit_of(c[1], c[2]), f"exit must be {exit_of(c[1], c[2])}"

    def trades(self, spec, final=False):
        self.validate(spec)
        tool, tf, plan = spec["chart"]
        side = 1 if spec["side"] == "long" else -1
        last = len(self.use) * 24 if final else (L.FINAL_FROM - FIRST).days * 24                  # the final exam stays shut
        t = self.orders(tool, tf, side, plan, spec.get("setting", 1.0), spec.get("stretch", 1.0), spec.get("delay", 0), last, tuple(w[0] for w in spec.get("when", [])))
        uni = spec["universe"]
        if t is None:
            t = {q: np.zeros(0) for q in ("start", "end", "gross", "fund", "fee", "kind", "day", "coin")}
            i = np.zeros(0, int)
        else:
            ok = t["ok"] & (t["usd"] >= uni.get("min_dvol", 0))
            if uni.get("only"):
                ok &= np.array([x == uni["only"] for x in self.syms])[t["coin"]]
            for w in spec.get("when", []):
                ok &= t["states"][w[0]]
            i = np.flatnonzero(one_at_a_time(t["coin"], t["start"], t["end"], ok))
            i = i[np.argsort(t["start"][i], kind="stable")]
        day, hours = t["day"][i].astype(int), t["end"][i] - t["start"][i] + 1
        df = pd.DataFrame(dict(t=day + L.WARM, s=t["coin"][i].astype(int), date=FIRST + pd.to_timedelta(day, unit="D"), gross=t["gross"][i], fee=t["fee"][i], hours=hours, kind=t["kind"][i]))
        df["cost"] = df.fee + t["fund"][i]
        df["net"] = df.gross - df.cost
        df["w"] = 1 if uni.get("only") else 1 / TOP
        era = np.searchsorted([(x - FIRST).days for x in (L.CHECK_FROM, L.FINAL_FROM)], day, side="right")
        df["bench"] = side * np.array(self._drift(uni["only"]) if uni.get("only") else self.drift)[era] * hours
        df["edge"] = df.net - df.bench
        return df

    test = L.Lab.test
    show = L.Lab.show

    def neighbours(self, spec):
        """Francesca's small changes: every length and limit of the tool, and the distance of stop and target."""
        return [dict(spec, **{k: v}) for k in ("setting", "stretch") for v in (0.8, 1.25)]

    def variants(self, spec):
        """Francesca's stronger versions: one more thing that must be true."""
        have = {w[0] for w in spec.get("when", [])}
        return [(f"only {STATES[q][0]}", dict(spec, when=spec.get("when", []) + [[q, "=", 1]])) for q in STATES if q not in have] if len(have) < 2 else []


class _Lined:
    """Another coin's candles, read at this coin's candles."""

    def __init__(self, f, ix, bad):
        self.f, self.ix, self.bad = f, ix, bad

    def __getattr__(self, name):
        x = getattr(self.f, name)[self.ix].astype("float64")
        x[self.bad] = np.nan
        return x


def exit_of(tf, plan):
    return dict(at="chart", days=max(7, math.ceil(EXITS[plan]["bars"] * FRAMES[tf] / 24)))


def describe(s):
    tool, tf, plan = s["chart"]
    x, k = EXITS[plan], FRAMES[tf]
    n = (s.get("universe") or {}).get("top", 40)
    who = NAMES[only] if (only := (s.get("universe") or {}).get("only")) else "Bitcoin, Ether or Solana" if n == TOP else f"the {n} most traded coins"
    when = "".join(", " + STATES[w[0]][0] for w in s.get("when", []))
    stop = "Stop where the chart idea is wrong" if x["stop"] == "swing" else "No stop" if x["stop"] > 50 else f"Stop {x['stop']:g} average candles away"
    aim = f"target {x['target']:g} times the risk" if x["target"] else "a trailing stop" if x["trail"] else "no target"
    hours = x["bars"] * k
    return (f"{'Buy' if s['side'] == 'long' else 'Short'} {who} on {TOOLS[tool][0]}, on {dict(zip(FRAMES, ('1-hour', '4-hour', 'daily')))[tf]} candles{when}. "
            f"{stop}, {aim}, out after {f'{hours} hours' if hours < 72 else f'{hours // 24} days'} at the latest.")


# ---- his chart machine ----
def setups():
    """All setups, tools shuffled."""
    tools = [t for t in TOOLS if t not in IDEAS_ONLY]
    tools = [tools[i] for i in np.random.default_rng(23).permutation(len(tools))]
    return [(tool, tf, plan) for tf in ("1h", "4h", "1d") for tool in tools for plan in EXITS]


SETUPS = setups()


class Cells:
    """One setup, both sides, study years only. A pattern adds what else must be true."""

    def __init__(self, lab, fund, number):
        self.tool, self.tf, self.plan = SETUPS[number]
        self.lab = lab
        self.sides = [lab.orders(self.tool, self.tf, side, self.plan, stop_hour=(L.CHECK_FROM - FIRST).days * 24) for side in (1, -1)]
        self.hold = exit_of(self.tf, self.plan)["days"]

    def mask(self, c):
        pass

    def strength(self, signals):
        out, least = [], 0
        for t, side in zip(self.sides, (1, -1)):
            if t is None:
                out.append(0.0)
                continue
            ok = t["ok"]
            for c in signals:
                ok = ok & t["states"][c[0]]
            i = np.flatnonzero(one_at_a_time(t["coin"], t["start"], t["end"], ok))
            days = np.flatnonzero(n := np.bincount(t["day"][i])) if len(i) else ()
            least = max(least, len(i))
            if len(i) < 100 or len(days) < 60:
                out.append(0.0)
                continue
            d = t["day"][i] + L.WARM
            net = t["gross"][i] - t["fee"][i] - t["fund"][i]
            ts = []
            for v in (net, net - side * self.lab.drift[0] * (t["end"][i] - t["start"][i] + 1)):
                ts += [L.clustered(v, d // self.hold), L.clustered(np.bincount(t["day"][i], v)[days] / n[days], (days + L.WARM) // self.hold)]
            out.append(max(min(ts), 0.0))
        return out[0], out[1], least


def machine():
    def grid():
        return [(None, n, ((q, "=", 1),) if q else ()) for n in range(len(SETUPS)) for q in (None, *STATES) if q not in IDEAS_ONLY]

    def spec_of(item, side):
        tool, tf, plan = SETUPS[item[1]]
        return dict(market="charts", side=side, entry="chart", chart=[tool, tf, plan], exit=exit_of(tf, plan), when=[list(c) for c in item[2]], universe=dict(top=TOP))
    return sweep.Machine("charts-2", grid, Cells, spec_of, " on coin charts")


# ---- prices ----
def _digest(sym):
    """Hour by hour: first price, high, low, last price, dollars, dollars bought at market. And the funding."""
    s, bars, paid = W._session(), [], []
    with ThreadPoolExecutor(12) as ex:
        for rows in ex.map(lambda f: W._rows(s, f), W._list(s, f"data/futures/um/monthly/klines/{sym}/1h/")):
            bars += [[int(r[0]) // 3_600_000, *(float(r[k]) for k in (1, 2, 3, 4, 7, 10))] for r in rows]
        for rows in ex.map(lambda f: W._rows(s, f), W._list(s, f"data/futures/um/monthly/fundingRate/{sym}/")):
            paid += [[round(int(r[0]) / 3_600_000), float(r[2]) * 100] for r in rows]
    return sym, np.array(bars), np.array(paid)


def lives(bars, paid):
    """One coin's history as unbroken hourly rows [(first hour since 2020, 7 x hours)]. A contract that stops for a day or more
    and returns at a wildly different price is another coin. Missing hours stand still."""
    bars = bars[np.argsort(bars[:, 0], kind="stable")]
    bars = bars[np.append(np.diff(bars[:, 0]) > 0, True)]
    t, c = bars[:, 0].astype(int) - H0, bars[:, 4]
    jump = np.abs(np.log(c[1:] / c[:-1])) > math.log(3)
    cuts = [0, *(np.flatnonzero((np.diff(t) > 24) & jump) + 1), len(t)]
    out = []
    for i, j in zip(cuts, cuts[1:]):
        a = -(-t[i] // 24) * 24                            # start and stop on whole UTC days
        n = (t[j - 1] + 1 - a) // 24 * 24
        if n < 24:
            continue
        x, k = np.full((7, n), np.nan), t[i:j] - a
        ok = (k >= 0) & (k < n)
        x[:6, k[ok]] = bars[i:j, 1:][ok].T
        x[3] = pd.Series(x[3]).ffill().bfill().to_numpy()
        for q in range(3):
            x[q] = np.where(np.isnan(x[q]), x[3], x[q])
        x[4:6] = np.nan_to_num(x[4:6])
        x[:4] = np.log(x[:4])
        x[6] = 0
        if len(paid):
            f = paid[:, 0].astype(int) - H0 - a
            f_ok = (f >= 0) & (f < n)
            np.add.at(x[6], f[f_ok], paid[f_ok, 1])
        x[6] = np.cumsum(x[6])
        out.append((int(a), x))
    return out


def pool(daily):
    """days x coins: in the pool, place by size, typical dollars a day over the 30 days before."""
    names, d0 = list(daily), H0 // 24
    T = max(max(d) for d in daily.values()) - d0 + 1
    dv = np.full((T, len(names)), np.nan)
    for j, s in enumerate(names):
        for d, v in daily[s].items():
            if d >= d0:
                dv[d - d0, j] = v[4]
    med = pd.DataFrame(dv).rolling(30, min_periods=20).median().shift(1)
    rank = med.rank(axis=1, ascending=False, method="first").fillna(9999).to_numpy()
    med = med.fillna(0).to_numpy()
    return names, (rank <= TOP) & (med >= MIN_DAY), rank, med


def build(log):
    s = W._session()
    def days(sym):
        return {W._day(r[0]): [float(r[k]) for k in (1, 2, 3, 4, 7)] for f in W._list(s, f"data/futures/um/monthly/klines/{sym}/1d/") for r in W._rows(s, f)}
    with ThreadPoolExecutor(32) as ex:
        daily = dict(zip(COINS, ex.map(days, COINS)))
    names, use, rank, usd = pool(daily)
    keep = [j for j in range(len(names)) if use[:, j].any()]
    with ThreadPoolExecutor(4) as ex:
        got = list(ex.map(_digest, [names[j] for j in keep]))
    return assemble(got, use[:, keep], rank[:, keep], usd[:, keep])


def assemble(got, use, rank, usd):
    coins, cols, T = {}, [], len(use)
    for j, (sym, bars, paid) in enumerate(got):
        parts = lives(bars, paid)
        for k, (a, x) in enumerate(parts):
            mine = np.zeros(T, bool)
            mine[max(a, 0) // 24:min((a + x.shape[1]) // 24, T)] = True
            mine &= use[:, j]
            d = np.flatnonzero(mine)
            if not len(d):
                continue
            lo, hi = max((d[0] - 230) * 24, a, 0), min((d[-1] + 130) * 24, a + x.shape[1], T * 24)      # what the slowest average and the longest trade need
            cols.append((sym if k == len(parts) - 1 else f"{sym}.OLD{k + 1}", lo, x[:, lo - a:hi - a].copy(), mine, j))
    for sym, lo, x, _, _ in cols:
        coins[sym] = (lo, x)
    j = [c[4] for c in cols]
    return coins, np.column_stack([c[3] for c in cols]), rank[:, j], usd[:, j]


def load(log=print):
    """Complete months only. Rebuilt when Binance has published a new month, kept in between."""
    box, now = HOME / "charts3.npz", pd.Timestamp.now(tz="UTC").tz_localize(None)
    if box.exists():
        z = np.load(box, allow_pickle=False)
        have = FIRST + pd.Timedelta(days=len(z["use"]))
        if have >= (now - pd.Timedelta(days=4)).normalize().replace(day=1):            # the last month comes out in the first days of the next
            edge = np.cumsum([0, *z["n"]])
            return Charts({str(s): (int(a), z["x"][:, i:j].astype("float64")) for s, a, i, j in zip(z["syms"], z["at"], edge, edge[1:])}, z["use"], z["rank"], z["usd"])
    coins, use, rank, usd = build(log)
    HOME.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(box, syms=np.array(list(coins)), at=[a for a, _ in coins.values()], n=[x.shape[1] for _, x in coins.values()],
                        x=np.concatenate([x for _, x in coins.values()], 1), use=use, rank=rank, usd=usd)
    return Charts(coins, use, rank, usd)


def name_of(s):
    """A short name for the book."""
    tool, tf, plan = s["chart"]
    what = {"swing-2r": "aim 2x risk", "swing-1r": "aim 1x risk", "atr-3r": "aim 3x risk", "trail": "trailing stop", "time": "out after 12 candles", "hold": "held 24 candles", "ride": "far trailing stop"}[plan]
    when = "".join(", " + STATES[w[0]][0] for w in s.get("when", []))
    return f"{'Buy' if s['side'] == 'long' else 'Short'} {TOOLS[tool][0]}, {tf}{when}, {what}"[:118]


# ---- checks before every shift ----
def healthy(lab):
    last, n = FIRST + pd.Timedelta(days=len(lab.use) - 1), int(lab.use[-30:].sum(1).min())
    late = (pd.Timestamp.now(tz="UTC").tz_localize(None) - last).days
    a, x = lab.coins["BTCUSDT"]
    jump = float(np.abs(x[0][1:] - x[3][:-1]).max())
    ok = late <= 36 and n == TOP == len(lab.syms) and jump < 0.02 and a == 0
    return bool(ok), f"{n} coins hour by hour, prices to {last.date()}"


def made_up(coins=12, days=900, seed=3):
    """Prices that wander without memory: nobody can earn on these, and each hour is made of 60 small steps."""
    rng, n, out = np.random.default_rng(seed), days * 24, {}
    for j in range(coins):
        p = 4 + np.cumsum(rng.normal(0, 0.0011, n * 60) - 0.0011 ** 2 / 2).reshape(n, 60)
        o, usd = np.append(4, p[:-1, -1]), np.exp(rng.normal(16, 1, n))
        out["BTCUSDT" if j == 0 else f"C{j}USDT"] = (0, np.vstack([o, np.maximum(p.max(1), o), np.minimum(p.min(1), o), p[:, -1], usd, usd * np.clip(rng.normal(0.5, 0.03, n), 0, 1), np.zeros(n)]))
    use = np.ones((days, coins), bool)
    use[:60] = False
    return out, use, np.tile(np.arange(1.0, coins + 1), (days, 1)), np.full((days, coins), 6e8)


def selftest():
    # one order at a time on hand-made candles: buy at 100, stop at 95
    ln, nan = np.log, np.nan
    def play(bars, lim=nan, target=2.0, trail=0.0, fund=None, side=1, stop=ln(95), risk=ln(100 / 95)):
        o, h, l, c = ln(np.array(bars, float)).T
        if side < 0:
            o, h, l, c = -o, -l, -h, -c
        return follow(o, h, l, c, np.zeros(len(o)) if fund is None else np.array(fund, float), np.array([0]), np.array([lim]), np.array([stop]), np.array([risk]), target, trail, 3, 5, side)[0]
    calm = [100, 101, 99, 100]
    r = play([calm, [100, 120, 94, 110], calm])
    assert r[4] == 1 and abs(r[2] + 5) < 1e-6, "a candle that touches both stop and target must count as the stop"
    r = play([calm, [100, 112, 99, 111], calm])
    assert r[4] == 2 and abs(r[2] - (100 / 95 * 100 / 95 - 1) * 100) < 1e-6 and r[1] == 1, "the target is wrong"
    r = play([calm, [90, 91, 89, 90], calm])
    assert abs(r[2] + 10) < 1e-6, "a jump over the stop must fill at the worse price"
    r = play([calm, [100, 100, 60, 70], calm], stop=ln(50))
    assert r[4] == 4 and abs(r[2] + 100 * LIQ) < 1e-6, "liquidation is missing"
    r = play([calm, [100, 130, 100, 125], calm], side=-1, stop=-ln(200), risk=ln(2))
    assert r[4] == 4 and abs(r[2] + 100 * LIQ) < 1e-6, "liquidation of a short is missing"
    assert play([calm, calm, calm, [90, 91, 89, 90]], lim=ln(98))[4] == 0, "a limit order must not fill after its time, or beyond its stop"
    r = play([calm, [100, 108, 97, 99], [99, 99, 99, 99]], lim=ln(98), target=1.0)
    assert r[4] == 3 and r[0] == 1, "the high of the hour a limit order filled cannot be used"
    assert abs(play([calm, calm, calm], fund=[0, 0.01, 0.03], target=0.0)[3] - 0.03) < 1e-9 and abs(play([calm, calm, calm], fund=[0, 0.01, 0.03], target=0.0, side=-1, stop=-ln(200))[3] + 0.03) < 1e-9, "funding is wrong"
    # nothing may see the future, and nothing may earn on prices without memory
    full = made_up()
    cut = 700 * 24
    old = ({s: (a, x[:, :cut]) for s, (a, x) in full[0].items()}, *(x[:700] for x in full[1:]))
    A, B, z = Charts(*full), Charts(*old), []
    TOOLS["anything"] = ("a limit order on every candle", lambda f: (np.ones(f.n, bool), f.c - 0.5 * f.atr, f.c - 1.5 * f.atr))
    try:
        for tool in TOOLS:
            for side in (1, -1):
                a, b = (x._signals(tool, "4h", side, 1.0, tuple(STATES)) for x in (A, B))
                a = {q: v[a["at"] < cut] for q, v in a.items()} if a else None
                assert (a is None and b is None) or all(np.array_equal(a[q][a["at"] < cut], b[q][b["at"] < cut], equal_nan=a[q].dtype.kind == "f") for q in a), f"{tool} looks into the future"
                t = A.orders(tool, "4h", side, "swing-1r")
                g = t["gross"][one_at_a_time(t["coin"], t["start"], t["end"], t["ok"])] if t else []
                if len(g) > 200:
                    z.append(g.mean() / g.std() * len(g) ** 0.5)
    finally:
        del TOOLS["anything"]
    assert max(z) < 4.5 and abs(np.mean(z)) < 0.8, f"a tool earns on prices without memory: {max(z):.1f}, {np.mean(z):.2f}"
    # the machine and the bench must agree
    s = dict(market="charts", side="short", entry="chart", chart=["level-retest", "4h", "swing-2r"], exit=exit_of("4h", "swing-2r"), when=[["btc-with", "=", 1]], universe=dict(top=TOP))
    m = A.test(s)[0]["study"]
    _, t, n = Cells(A, None, SETUPS.index(("level-retest", "4h", "swing-2r"))).strength((("btc-with", "=", 1),))
    assert abs(t - max(m["tstat"], 0)) < 0.01, "the chart machine disagrees with the bench"
    assert L.spec_hash(s) != L.spec_hash(dict(s, chart=["bos", "4h", "swing-2r"])), "two chart ideas look the same"
    one = A.trades(dict(s, universe=dict(top=TOP, only="BTCUSDT")))
    assert len(one) and set(one.s) == {0} and len(one) == (A.trades(s).s == 0).sum(), "an idea for one coin trades another"
    return f"The chart bench gives the right answer on 8 hand-worked orders, and none of {len(TOOLS)} tools sees the future"


if __name__ == "__main__":
    print(selftest())
