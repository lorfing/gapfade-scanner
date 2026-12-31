"""Every job that trades, run for real on the paper account with one share or $15, while the market is open. Where a job belongs to another hour,
its clock is moved there. The books are kept in memory, so nothing of this is ever counted, and nothing goes to Telegram.
Dec 31: the morning shorts had passed every test and stopped on their first live morning. A new job goes through here first.
Never print rules, tickers or results: they go to the brain (desk_state "drill"). plan: {"tickers": [two quiet, cheap stocks], "coin", "parts"}"""
import re
import traceback

import pandas as pd

import play as D
import slip
import trader as G

NY = "America/New_York"


class Books:
    """Stands in for the brain: trades and states in memory, everything else is read from the real one."""

    def __init__(self, real):
        self.real, self.rows, self.st, self.said = real, {}, {}, []

    def select(self, table, columns="*", where=(), order=None):
        if table != "desk_trades":
            return self.real.select(table, columns, where, order)
        ok = lambda r: all(re.fullmatch(re.escape(v).replace("%", ".*"), str(r.get(k))) if op == "like" else r.get(k) == v for k, op, v in where)
        return [dict(r) for r in self.rows.values() if ok(r)]

    def upsert(self, table, rows, **_):
        assert table == "desk_trades"
        for r in rows:
            self.rows[r["id"]] = self.rows.get(r["id"], {}) | dict(r)

    def state(self, key, value=None):
        if value is None:
            return self.st.get(key)
        self.st[key] = value

    def event(self, *a, **k):
        self.said.append(["event", *map(str, a)])

    def mistake(self, **p):
        self.said.append(["mistake", p["id"], p["what_happened"]])


def main(real, H, plan):
    clock, wait, session, stocks, daily, tell = D.now, D.wait_until, D.session, D.stocks, D.daily, D.tell
    out, (one, two), day, stamp = {}, plan["tickers"], clock().date(), f"{clock():%H%M}"
    end = session(day)[1]
    assert session(day)[0] < clock() < end - pd.Timedelta(minutes=110), "only in the first part of a trading day"

    def shift(hm=None, on=None):
        """Move the clock to this hour (New York), or back to the real one."""
        by = pd.Timestamp(f"{on or day} {hm}").tz_localize(NY) - clock() if hm else pd.Timedelta(0)
        D.now = lambda: clock() + by

    def coin(b):
        lead = dict(id="drill", key="drill", size=15, fee=0.25)
        for sym in plan["coins"]:
            H.enter(b, lead, "coin", f"{clock():%Y-%m-%dT%H%M}", sym, "long", "2000", fee=0.25)
        H.finish(b, "3000", ("coin",))

    def dayshort(b):
        px = H.quote(one)
        D.stocks, D.daily = lambda: {one: True}, lambda *a: ({one: (px * 0.9, 0.0)}, "drill")
        rule, opens = dict(strategy_id="drill", side="short", when=[["pre_gap", ">", 1], ["ret20", "<", 900]], size=px * 1.5, max=1, on=True), clock() + pd.Timedelta(minutes=6, seconds=30)
        D.enter(b, rule, day, opens)
        D.wait_until = lambda t: wait(min(t, clock() + pd.Timedelta(minutes=3)))
        D.leave(b, rule, day, opens + pd.Timedelta(minutes=5))

    def funds(b):
        """The fund job of the last Monday morning at 4:05, with orders as they are outside market hours."""
        H.due = lambda *a: [True]
        load, last = H.W.futures, {}

        def past(log):
            lab = load(log)
            keep = lab.p.dates < pd.Timestamp(plan["monday"])
            lab.p.dates = lab.p.dates[keep]
            return lab
        H.W.futures = past
        shift("03:56:40", plan["monday"])
        x = dict(id="drill", key="drillf" + stamp, trade=two, size=1.5 * H.quote(two), spec=dict(entry="open", side="long", exit=dict(days=2)))
        x["from"] = "2026-01-01"
        try:
            H.funds(b, dict(on=True, leads=[x]))
        finally:
            H.W.futures = load
            shift()
        for t in H.mine(b, status="open"):
            H.leave(b, t, True)

    def morning(b):
        """This morning again from 8:49 on, with all stocks and the real rule, one or two shares each."""
        rule = real.state("slip") | dict(id="drill", key="drillm" + stamp, size=plan["morning_size"], on=True)
        shift("08:49:00")
        slip.enter(b, H, rule, day, None)
        shift("11:29:40")
        D.wait_until = lambda t: wait(min(t, D.now() + pd.Timedelta(minutes=1)))
        slip.leave(b, H, rule, day)
        shift("12:10:00")
        slip.leave(b, H, rule, day)

    def close(b):
        """The job at the close, one fund held to the next close and one to the next open."""
        soon = clock() + pd.Timedelta(minutes=8)
        D.session = lambda d: (session(d)[0], soon) if str(d) == str(day) else session(d)
        lead = lambda s, at: {"id": "drill-" + at, "key": "drill" + at + stamp, "trade": s, "size": 1.5 * H.quote(s), "from": "2026-01-01", "spec": dict(
            entry="close", side="long", universe=dict(symbols=[s]), when=[["down_days", ">=", 0]], exit=dict(at=at, days=1))}
        H.close(b, dict(on=True, leads=[lead(one, "close"), lead(two, "open")]))
        for t in H.mine(b, status="open"):
            H.note(b, t, raw=t["raw"] | dict(exit=str(day)))
        H.finish(b, str(day), ("near",))

    for part in plan["parts"]:
        b, said = Books(real), []
        D.tell = said.append
        shift()
        due = H.due
        try:
            dict(coin=coin, dayshort=dayshort, funds=funds, morning=morning, close=close)[part](b)
            err = None
        except Exception:
            err = traceback.format_exc()[-1500:]
        D.stocks, D.daily, D.session, D.wait_until, H.due = stocks, daily, session, wait, due
        shift()
        for t in [t for t in b.rows.values() if t["status"] in ("open", "pending")]:      # never leave anything behind
            try:
                if t["id"].startswith("play|"):
                    pos = G.short_position(t["ticker"])
                    if pos:
                        D.send(f"play-tidy-{clock():%H%M%S}-{t['ticker']}", t["ticker"], int(min(pos[0], t["qty"])), "buy")
                else:
                    H.leave(b, dict(t))
            except Exception as e:
                said.append("tidy: " + repr(e))
        out[part] = dict(error=err, trades=list(b.rows.values()), said=said, brain=b.said, states=b.st)
        real.state("drill", dict(at=D.iso(clock()), parts=out, left=[[p["symbol"], p["qty"]] for p in G.api("GET", "/v2/positions") or []]))
        D.log("one part done")
    D.tell = tell
