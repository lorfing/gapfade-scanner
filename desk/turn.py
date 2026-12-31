"""Reading a chart for the short of a failed bounce: pure sums, no orders and no network. Used live by mine.py and by the check on past days.
All numbers come in through `rule` (kept in the brain), because this repo is public."""


def failed_bounce(high, low, close, last_high, swing, rule):
    """[(bar, top)]: every finished 5-minute bar at which a bounce under the top turned down again. Bars of one day from 4:00 on, oldest first."""
    top, crack, lo, back, out = last_high, False, None, None, []
    for i in range(1, len(close)):
        held = min(close[i], close[i - 1])                     # two closes, so one wrong print makes no top
        if held > top:
            top, crack = held, False
        line = top * (1 - rule["weak"] * swing)
        if not crack:
            if max(close[i], close[i - 1]) <= line:
                crack, lo, back = True, min(low[i], low[i - 1]), high[i]
            continue
        if low[i] <= lo:                                       # a new low: the bounce starts again from here
            lo, back = low[i], close[i]
            continue
        back = max(back, high[i])
        if back - lo >= rule["bounce"] * (top - lo) and close[i] < low[i - 1] and close[i] < top:
            out.append((i, top))
    return out


def levels(price, top, below, rule):
    """(stop, first target, second target) from the chart, or None when the trade does not make sense.
    below: lows and closes of the last full days; the first one is the last day's low."""
    stop = top * (1 + rule["room"] / 100)
    risk = stop / price - 1
    if not 0 < risk <= rule["max_risk"] / 100:
        return None
    gap = 1 - rule["apart"] / 100
    under = lambda p: max((x for x in below if x <= p * gap), default=None)      # the next clear level
    one = below[0] if below[0] <= price * gap else under(price)
    two = one and under(one)
    if not two or 1 - two / price < risk:                      # the stop is too far away for what can be won
        return None
    early = 1 + rule["early"] / 100
    return stop, one * early, two * early
