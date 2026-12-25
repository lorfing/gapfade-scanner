"""Gianno's pattern machine: tries tens of thousands of simple patterns, a batch every shift, without
downloading anything. Four kinds: one signal in a certain kind of market, two signals together,
one signal on one big fund, and one market leading another.

It only looks at the study years. Every pattern counts as a try, so the luck bar rises with each one.
The few that look strong go into the book, where the full test, Francesca and Carlo treat them like
any other idea, on the check years too."""
import itertools, time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import intraday
import lab as L
import words
from prices import FUNDS

STRONG = 3.5            # strength needed in the study years to earn a full test
SEND = 6                # at most this many a shift

HOLDS = [("close", dict(at="open", days=1)), ("open", dict(at="close", days=0)), ("close", dict(at="close", days=1)),
         ("open", dict(at="close", days=4)), ("open", dict(at="close", days=19))]
# only for a focus plan, numbered on from HOLDS (5, 6, 7, 8): trades held for weeks. The first grid must not change
LONGER = [("open", dict(at="close", days=9)), ("open", dict(at="close", days=39)), ("open", dict(at="close", days=59)), ("close", dict(at="close", days=9))]
STOCK = [(f, op, v) for f, op, vals in [
    ("ret1", "<", (-10, -5, -3)), ("ret1", ">", (3, 5, 10)), ("ret5", "<", (-20, -10, -5)), ("ret5", ">", (5, 10, 20)),
    ("ret20", "<", (-30, -15)), ("ret20", ">", (15, 30, 60)), ("ret60", "<", (-30,)), ("ret60", ">", (30, 75)),
    ("momentum", "<", (-40,)), ("momentum", ">", (30, 100)), ("gap", "<", (-7, -3)), ("gap", ">", (3, 7)),
    ("intraday", "<", (-5, -3)), ("intraday", ">", (3, 5)), ("close_in_range", "<", (5, 15)), ("close_in_range", ">", (85, 95)),
    ("vol20", "<", (1.2,)), ("vol20", ">", (4, 6)), ("rvol", "<", (0.6,)), ("rvol", ">", (2, 4)),
    ("from_high", ">", (-1, -5)), ("from_high", "<", (-30, -60)), ("from_low", "<", (3,)), ("from_low", ">", (100,)),
    ("vs_ma50", "<", (-20,)), ("vs_ma50", ">", (20,)), ("vs_ma200", "<", (0, -30)), ("vs_ma200", ">", (0, 50)),
    ("overnight20", "<", (-10,)), ("overnight20", ">", (15,)), ("intraday20", "<", (-15,)), ("intraday20", ">", (15,)),
    ("down_days", ">=", (3, 5)), ("up_days", ">=", (3, 5)), ("shock", "<", (-3,)), ("shock", ">", (3,)),
    ("range", ">", (3,)), ("range", "<", (0.6,)), ("squeeze", "<", (0.4,)), ("squeeze", ">", (1.6,)),
    ("rel5", "<", (-10,)), ("rel5", ">", (10,)), ("rel20", "<", (-20,)), ("rel20", ">", (20,)), ("max20", ">", (15,)), ("max20", "<", (2,)),
] for v in vals]
MARKET = [None] + [("dow", "=", d) for d in range(1, 6)] + [
    ("spy.vs_ma200", ">", 0), ("spy.vs_ma200", "<", 0), ("spy.vol20", "<", 0.7), ("spy.vol20", ">", 1.3), ("spy.ret1", "<", -1), ("spy.ret1", ">", 1),
    ("spy.ret5", "<", -2), ("spy.ret5", ">", 2), ("breadth", "<", 30), ("breadth", ">", 70), ("days_to_month_end", "<=", 3), ("day_of_month", "<=", 3)]
FUND = [(f, op, v) for f, op, vals in [
    ("ret1", "<", (-2, -1)), ("ret1", ">", (1, 2)), ("ret5", "<", (-5, -2)), ("ret5", ">", (2, 5)), ("ret20", "<", (-8, -3)), ("ret20", ">", (3, 8)),
    ("ret60", "<", (-5,)), ("ret60", ">", (5,)), ("momentum", "<", (0,)), ("momentum", ">", (0, 20)), ("gap", "<", (-1, -0.5)), ("gap", ">", (0.5, 1)),
    ("intraday", "<", (-1,)), ("intraday", ">", (1,)), ("close_in_range", "<", (10, 25)), ("close_in_range", ">", (75, 90)),
    ("vol20", "<", (0.8,)), ("vol20", ">", (1.5,)), ("rvol", ">", (1.5,)), ("rvol", "<", (0.7,)), ("from_high", ">", (-1,)), ("from_high", "<", (-10, -20)),
    ("vs_ma50", "<", (0,)), ("vs_ma50", ">", (0,)), ("vs_ma200", "<", (0,)), ("vs_ma200", ">", (0,)), ("down_days", ">=", (2, 3, 4)), ("up_days", ">=", (2, 3, 4)),
    ("shock", "<", (-2,)), ("shock", ">", (2,)), ("range", ">", (2,)), ("squeeze", "<", (0.5,)), ("rel5", "<", (-2,)), ("rel5", ">", (2,)),
    ("rel20", "<", (-4,)), ("rel20", ">", (4,)), ("dow", "=", (1, 2, 3, 4, 5)), ("days_to_month_end", "<=", (3,)), ("day_of_month", "<=", (3,)),
    ("breadth", "<", (30,)), ("breadth", ">", (70,))] for v in vals]


LEAD = ["TLT", "UUP", "USO", "GLD", "HYG", "SMH", "XLF", "IWM", "EEM"]          # does one market lead another?
LEADS = [("ret1", "<", -1), ("ret1", ">", 1), ("ret5", "<", -3), ("ret5", ">", 3), ("ret20", "<", -5), ("ret20", ">", 5),
         ("shock", "<", -2), ("shock", ">", 2), ("vs_ma200", "<", 0), ("vs_ma200", ">", 0), ("down_days", ">=", 3), ("up_days", ">=", 3)]


def grid():
    """All patterns in a fixed shuffled order: (fund or None, hold number, signals). Both sides are tried for each."""
    out = [(None, h, (c,) + ((m,) if m else ())) for h in range(len(HOLDS)) for c in STOCK for m in MARKET]
    out += [(None, h, (a, b)) for h in range(len(HOLDS)) for a, b in itertools.combinations(STOCK, 2) if a[0] != b[0]]
    out += [(f, h, (c,)) for f in FUNDS for h in range(len(HOLDS)) for c in FUND]
    out += [(f, h, ((f"{a.lower()}.{c[0]}", c[1], c[2]),)) for a in LEAD for c in LEADS for f in FUNDS if f != a for h in range(len(HOLDS))]
    return [out[i] for i in np.random.default_rng(7).permutation(len(out))]


class Cells:
    """The stock days a pattern can choose from, laid out flat so one pattern takes a few hundredths of a second."""

    holds = HOLDS + LONGER

    def __init__(self, lab, fund, hold):
        self.lab, p = lab, lab.p
        self.entry, self.exit = self.holds[hold]
        self.n = self.exit["days"]
        uni = dict(symbols=[fund]) if fund else {}
        spec = dict(side="long", entry=self.entry, exit=self.exit, universe=uni)
        mv = lab._moves(spec)
        ok = np.zeros(mv.shape, bool)
        if fund:
            ok[:, p.ix[fund]] = True
        else:
            ok[1:] = lab.eligible(L.MIN_DVOL)[:-1]
        ok[:L.WARM] = False
        ok[max(int(np.searchsorted(p.dates, L.CHECK_FROM)) - self.n, 0):] = False     # nothing may end in the check years
        self.t, self.s = np.nonzero(ok & np.isfinite(mv))
        self.move = mv[self.t, self.s].astype("float64")
        self.cost = lab.paid(spec, self.t, self.s)
        self.bench = lab.bench(spec, mv, "list" if fund else "stocks")[self.t]
        self.block = self.t // max(5, self.n)
        self.masks = {}

    def mask(self, c):
        if c not in self.masks:
            name, op, val = c
            lab, lag = self.lab, 1 if self.entry == "open" else 0
            if name in lab.cal:
                x = lab.cal[name][self.t]
            elif name == "breadth" or "." in name:
                x = lab.market(name)[self.t - (0 if name.split(".")[-1] in L.NOW else lag)]
            else:
                x = lab.feat(name)[self.t - (0 if name in L.NOW else lag), self.s]
            with np.errstate(invalid="ignore"):
                self.masks[c] = L.OPS[op](x, val)
        return self.masks[c]

    def interest(self, side, i):
        return 0.0                                  # stocks: overnight fees are not counted

    def strength(self, signals):
        """(strength as a buy, as a short, number of trades). Strength is the lab's t-value: the weaker of
        after-costs and against-the-market, per trade and per day."""
        m = self.mask(signals[0])
        for c in signals[1:]:
            m = m & self.mask(c)
        i = np.flatnonzero(m)
        if len(i) < 100:
            return 0.0, 0.0, len(i)
        t, b = self.t[i], self.block[i]
        per_day = np.bincount(t)
        days = np.flatnonzero(per_day)
        if len(days) < 60:
            return 0.0, 0.0, len(i)
        day_block = days // max(5, self.n)
        cost = self.cost[i] if isinstance(self.cost, np.ndarray) else self.cost
        out = []
        for side in (1, -1):
            net = side * self.move[i] - cost - self.interest(side, i)
            ts = []
            for v in (net, net - side * self.bench[i]):
                ts += [L.clustered(v, b), L.clustered(np.bincount(t, v)[days] / per_day[days], day_block)]
            out.append(max(min(ts), 0.0))
        return out[0], out[1], len(i)


class DayCells(Cells):
    """The same for patterns within the day."""

    def __init__(self, lab, fund, slot):
        self.day, (clock, self.exit) = lab.day, SLOTS[slot]
        self.k, self.n = intraday.CLOCK.index(clock), self.exit["days"]
        syms = [fund] if fund else None
        mv = self.day.moves(self.k, self.exit)
        ok = self.day.who(syms) & np.isfinite(mv)
        ok[:L.WARM] = False
        ok[max(int(np.searchsorted(lab.p.dates, L.CHECK_FROM)) - self.n, 0):] = False
        self.t, self.s = np.nonzero(ok)
        self.move = mv[self.t, self.s].astype("float64")
        self.cost = L.FUND_COST if fund else lab.cost(self.t, self.day.col[self.s])
        self.bench = self.day.bench(self.k, self.exit, syms)[self.t]
        self.block = self.t // 5
        self.masks = {}

    def mask(self, c):
        if c not in self.masks:
            m = self.day.signal(c, self.k)
            self.masks[c] = m[self.t, self.s if m.shape[1] > 1 else 0]
        return self.masks[c]


IN = ["09:35", "10:00", "10:30", "11:00", "12:00", "13:00", "14:00", "15:00", "15:30"]
SLOTS = [(c, dict(at=a, days=n)) for c in IN for a, n in [("close", 0), ("open", 1)] + (
    [(intraday.CLOCK[min(intraday.CLOCK.index(c) + 2, 12)], 0)] if c < "15:00" else [])]
SIGNS = [(f, op, v) for f, op, vals in [
    ("gap", "<", (-3, -1)), ("gap", ">", (1, 3)), ("day_move", "<", (-2, -1, -0.5)), ("day_move", ">", (0.5, 1, 2)),
    ("open_move", "<", (-1.5, -0.7, -0.3)), ("open_move", ">", (0.3, 0.7, 1.5)), ("last_half", "<", (-0.7, -0.3)), ("last_half", ">", (0.3, 0.7)),
    ("first_half", "<", (-0.7, -0.3)), ("first_half", ">", (0.3, 0.7)), ("day_spot", "<", (10, 25)), ("day_spot", ">", (75, 90)),
    ("vs_vwap", "<", (-0.5, -0.2)), ("vs_vwap", ">", (0.2, 0.5)), ("busy", "<", (0.6,)), ("busy", ">", (1.5, 2.5)),
    ("over_high", ">", (0, 0.5)), ("under_low", "<", (0, -0.5)), ("ret1", "<", (-2,)), ("ret1", ">", (2,)), ("ret5", "<", (-5,)), ("ret5", ">", (5,))] for v in vals]
AROUND = [None, ("spy.open_move", ">", 0.3), ("spy.open_move", "<", -0.3), ("spy.vs_ma200", ">", 0), ("spy.vs_ma200", "<", 0),
          ("spy.vol20", "<", 0.7), ("spy.vol20", ">", 1.3)] + [("dow", "=", d) for d in range(1, 6)] + [("days_to_month_end", "<=", 3), ("day_of_month", "<=", 3)]
DAY_FUNDS = ["SPY", "QQQ", "IWM", "DIA", "TLT", "GLD", "USO", "SMH", "XLF", "XLE", "XBI", "HYG", "EEM"]


def day_grid():
    out = [(None, h, (c,) + ((m,) if m else ())) for h in range(len(SLOTS)) for c in SIGNS for m in AROUND]
    out += [(None, h, (a, b)) for h in range(len(SLOTS)) for a, b in itertools.combinations(SIGNS, 2) if a[0] != b[0]]
    out += [(f, h, (c,) + ((m,) if m else ())) for f in DAY_FUNDS for h in range(len(SLOTS)) for c in SIGNS for m in AROUND[:7]
            if not (m and f == "SPY" and m[0] == "spy." + c[0])]
    return [out[i] for i in np.random.default_rng(11).permutation(len(out))]


def day_spec_of(item, side):
    fund, h, signals = item
    clock, ex = SLOTS[h]
    s = dict(side=side, entry="clock", clock=clock, exit=dict(ex), when=[list(c) for c in signals])
    return dict(s, universe=dict(symbols=[fund])) if fund else s


def spec_of(item, side):
    fund, h, signals = item
    entry, ex = Cells.holds[h]
    s = dict(side=side, entry=entry, exit=dict(ex), when=[list(c) for c in signals])
    if fund:
        s["universe"] = dict(symbols=[fund])
    else:
        f, op, _ = signals[0]
        s["rank"] = [f, "high" if op[0] == ">" else "low"]
    return s


class Machine:
    def __init__(self, name, grid, cells, spec_of, what):
        self.name, self.grid, self.cells, self.spec_of, self.what = name, grid, cells, spec_of, what


# change a name when its lists change: that machine then starts over
DAILY = Machine("grid-2", grid, Cells, spec_of, "")
WITHIN_DAY = Machine("day-1", day_grid, DayCells, day_spec_of, " within the day")


def focus(plan):
    """The machine for the desk's current focus. The plan is private and lives in the brain (desk_state "focus"):
    groups of {holds, core, extra, most, funds}. A pattern takes one signal from every list in core, plus up to `most` extras.
    With `funds` it is tried on each of those funds instead of on all stocks."""
    def grid():
        out = []
        for g in plan["groups"]:
            extra = [tuple(c) for c in g.get("extra", [])]
            more = [()] + [x for n in range(1, g.get("most", 2) + 1) for x in itertools.combinations(extra, n)]
            for core in itertools.product(*[[tuple(c) for c in row] for row in g["core"]]):
                for x in more:
                    names = [c[0] for c in core + x]
                    if len(set(names)) == len(names):
                        out += [(f, h, core + x) for f in g.get("funds") or [None] for h in g["holds"]]
        return [out[i] for i in np.random.default_rng(13).permutation(len(out))]
    return Machine(plan["name"], grid, Cells, spec_of, " on the current focus")


def name_of(spec):
    if spec.get("chart"):
        import charts
        return charts.name_of(spec)
    out = f"{'Buy' if spec['side'] == 'long' else 'Short'} {(spec.get('universe') or {}).get('symbols', [spec.get('market') or 'stocks'])[0]}: "
    out += f"at {spec['clock']}, " if spec.get("clock") else ""
    return (out + " and ".join(words.cond(c) for c in spec["when"]))[:110]


def family(spec):
    return (spec["side"], spec["entry"], spec.get("clock"), str(spec.get("chart")), str(spec["exit"]), str((spec.get("universe") or {}).get("symbols")), frozenset(c[0] for c in spec["when"]))


def batch(lab, start, minutes, save=lambda done, tries, found: None, machine=DAILY):
    """Go on from pattern number `start` for so many minutes. Returns (next number, patterns tried now, strong ones)."""
    items, until = machine.grid(), time.time() + minutes * 60
    found, at, tried, size = [], start, 0, 6000
    while at < len(items) and time.time() < until:
        part = items[at:at + size]
        groups = {}
        for it in part:
            groups.setdefault((it[1], it[0]), []).append(it)
        cells = None
        for (h, fund), its in sorted(groups.items(), key=lambda g: (g[0][0], g[0][1] or "")):
            if fund and fund not in lab.p.ix:
                continue
            cells = machine.cells(lab, fund, h)
            for c in {c for it in its for c in it[2]}:
                cells.mask(c)
            with ThreadPoolExecutor(4) as ex:
                for it, (buy, short, n) in zip(its, ex.map(lambda it: cells.strength(it[2]), its)):
                    for side, t in (("long", buy), ("short", short)):
                        if t >= STRONG:
                            found.append((t, machine.spec_of(it, side)))
        at += len(part)
        tried += 2 * len(part)
        save(at, tried, found)
    return at, tried, found


def pick(lab, found, taken):
    """The strongest patterns that hold up in the lab's own test, one per family, so ten versions of
    the same thing do not fill the book. Returns (chosen specs, the rest, kept for the next shift)."""
    out, left, taken = [], [], set(taken)
    for t, spec in sorted(found, key=lambda x: -x[0]):
        if len(out) == SEND:
            left.append([t, spec])
            continue
        if family(spec) in taken:
            continue
        m = lab.test(spec)[0]["study"]
        if m["trades"] and m["avg"] > 0 and m["edge"] > 0 and m["tstat"] >= STRONG:
            taken.add(family(spec))
            out.append(spec)
    return out, [x for x in left if family(x[1]) not in taken]
