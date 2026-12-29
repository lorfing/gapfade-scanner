"""Specs in plain words, so every strategy on the dashboard reads like a sentence."""
F = dict(ret1="one-day move", ret2="2-day move", ret3="3-day move", ret5="one-week move", ret10="two-week move",
         ret20="one-month move", ret60="three-month move", ret120="six-month move", ret250="one-year move",
         momentum="last year's move without the latest month", gap="opening gap", intraday="move from open to close",
         close_in_range="closing spot in the day's range (0 low, 100 high)", vol20="daily swings over a month",
         rvol="trading compared with normal", dvol20="dollars traded a day (millions)", from_high="distance from the one-year high",
         from_low="distance from the one-year low", vs_ma50="distance from the 50-day average",
         push3="three-day move in normal swings", quiet="last week's swings against two months", lead30="price measured in Ether (funds: in gold) against its 30-day high",
         vs_ma100="distance from the 100-day average", vs_ma200="distance from the 200-day average", overnight20="sum of a month's overnight moves",
         intraday20="sum of a month's daytime moves", down_days="down days in a row", up_days="up days in a row",
         shock="one-day move in normal daily swings", range="day's range in normal daily swings", squeeze="last week's swings against last month's",
         rel5="one-week move against the S&P 500", rel20="one-month move against the S&P 500", max20="best day of the month",
         day_move="move since yesterday's close, in normal daily swings", open_move="move since the open, in normal daily swings",
         last_half="last half hour's move, in normal daily swings", first_half="first half hour's move, in normal daily swings",
         day_spot="spot in the day's range so far (0 low, 100 high)", vs_vwap="distance from the day's average price, in normal daily swings",
         busy="trading so far compared with normal", over_high="distance from yesterday's high, in normal daily swings",
         under_low="distance from yesterday's low, in normal daily swings",
         sales1y="share or bond sales in the past year", since_results="days since the last results",
         pre_gap="gap at 9:25, before the open", peer_gap="biggest gap among its 5 closest look-alikes", star_gap="biggest gap among look-alikes that filed news overnight",
         funding="what buyers pay sellers a day (perpetual futures)", crowd="how far big speculators lean long (0-100, against the last 3 years)",
         **{f"over{n}": f"close against the highest price of the {n} days before" for n in (3, 5, 20, 55)}, **{f"under{n}": f"close against the lowest price of the {n} days before" for n in (3, 5, 20, 55)},
         breadth="share of stocks above their 50-day average", dow="weekday", month="month",
         day_of_month="trading day of the month", days_to_month_end="trading days left in the month")
FLAG = dict(filing=("official news filed overnight", "no official news filed overnight"), results=("results out overnight", "no results overnight"),
            deal=("a deal filed overnight", "no deal filed overnight"), sale=("a share or bond sale filed overnight", "no share or bond sale overnight"),
            shelf=("permission on file to sell new shares or bonds", "no permission on file to sell new shares or bonds"))
UNIT = {"sales1y": "", "since_results": "", "rvol": "x", "dvol20": "", "down_days": "", "up_days": "", "dow": "", "month": "", "day_of_month": "",
        "days_to_month_end": "", "close_in_range": "", "shock": "x", "range": "x", "day_move": "", "open_move": "", "last_half": "", "first_half": "", "day_spot": "", "vs_vwap": "", "busy": "x",
        "crowd": "", "over_high": "", "under_low": "", "squeeze": "x", "push3": "x", "quiet": "x"}
OPS = {"<": "under", "<=": "at most", ">": "over", ">=": "at least", "=": "exactly", "in": "one of"}
NAMES = dict(NQ="the Nasdaq 100 future", CL="the US oil future")
DAYS = {1: "Monday", 2: "Tuesday", 3: "Wednesday", 4: "Thursday", 5: "Friday", 6: "Saturday", 7: "Sunday"}


def cond(c):
    name, op, v = c
    if name == "dow":
        return "on " + " or ".join(DAYS.get(x, str(x)) for x in (v if isinstance(v, list) else [v])) if op in ("=", "in") else f"weekday {OPS[op]} {v}"
    if name in FLAG and v == 0 and op in (">", "="):
        return FLAG[name][op == "="]
    fund, _, base = name.rpartition(".")
    whose = "" if not fund else "the S&P 500’s " if fund == "spy" else "Bitcoin’s " if fund == "btc" else f"{fund.upper()}’s "
    val = ", ".join(map(str, v)) if isinstance(v, list) else f"{v:g}{UNIT.get(base, '%')}"
    return f"{whose}{F.get(base, base)} {OPS[op]} {val}"


def describe(s):
    if s.get("chart"):
        import charts
        return charts.describe(s)
    u = (s.get("universe") or {}).get("symbols")
    coins = s.get("market") == "coins"
    what = ", ".join(NAMES.get(x, x) for x in u) if u else "Bitcoin, Ether or Solana" if coins else "the 40 most traded US stocks" if s.get("clock") else "liquid US stocks"
    verb = "Buy" if s["side"] == "long" else "Short"
    e, n = s["exit"], s["exit"]["days"]
    when = " with " + ", ".join(cond(c) for c in s["when"]) if s.get("when") else ""
    if s.get("clock"):
        at = {"close": "the same day's close", "open": "the next open"}.get(e["at"], f"{e['at']} the same day")
        return f"{verb} {what}{when}. Get in at {s['clock']} New York time, get out at {at}."
    out = ("the same day's close" if n == 0 else f"the next {e['at']}" if n == 1 else f"the {e['at']} {n} {'days' if coins else 'trading days'} later")
    if s.get("dip"):
        return f"{verb} {what}{when}. Get in with an order waiting {s['dip']:g} normal days under yesterday's high, get out at {out}."
    return f"{verb} {what}{when}. Get in at the {s['entry']}, get out at {out}."
