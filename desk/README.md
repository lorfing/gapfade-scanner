# Lorf's trading desk

Six agents around one private database, "the brain" (Supabase project *Lorf Tracker*, tables `desk_*`).
Paper trading and research only. Nothing here can place an order, and "shortlisted" means "worth discussing".

| Agent | Does | Where |
|---|---|---|
| Alfredo | alerts, around the clock | `../scanner.py` |
| Gianno | tests ideas on 10 years of prices, tries patterns by the thousand; paper trades | `lab.py`, `sweep.py`, `prices.py`; `../trader.py` |
| Francesca | tries to kill each idea, builds stronger versions | `francesca.py` |
| Carlo | critic, final verdict, guards against repeated mistakes | `carlo.py`, `guards.py` |
| Corto | papers, quant blogs, firms, oddities and look-alikes in the data | `corto.py` |
| Cappucino | seven markets: Bitcoin, Ether, Solana, gold, silver, oil, Nasdaq 100. Reads, finds ideas, tries patterns | `cappucino.py`, `world.py`, `charts.py`, `paper.py` |

## How it runs
- `desk.yml` runs a shift (`run.py`) every few hours, started by GitHub's timer and by Alfredo's loop.
- The `desk` edge function (`edge/`) copies alerts and trades to the brain every 5 minutes and checks the ledger guards.
- Cappucino has his own job in the same workflow (`cappucino.py`), with his own prices, cache and count of tries.
- A daily AI round reads what Corto found, writes new ideas and adds written criticism. See `AI_ROUND.md`.
- No database key is stored on GitHub: the workflow proves itself with GitHub's signed token, accepted only
  from `desk.yml` on `main`. This repo and its logs are public, so ideas and results must never be printed or committed.

## Gianno's day trades
`play.py` trades one strategy yann picked from the desk on the paper account: in at the open, out just before the close, counted apart from his
old overnight shorts (`desk_trades` ids start with `play|`). The rule is in the brain (`desk_state` key `play`), never here. The `play` job of `desk.yml` runs it twice
a day, started by Alfredo's loop. Each signal also keeps the official opening and closing price, so real fills can be compared with the test.
Set `on` to false to stop new trades; what is open is still bought back.

## Gianno's trades that last days
`hold.py` paper trades ideas that tested well and are held for days, each one counted apart (`desk_trades` ids start with `hold|`). Which ideas, with their
rules copied and fixed, is in the brain (`desk_state` key `hold`), never here. `"on": false` there stops new trades, open ones still end on their day.
The `hold` job of `desk.yml` runs at midnight UTC (`coins`), at 18:00 New York (`funds`) and before the close (`close`). By hand, without trading:
`measure` works out past trades at Alpaca's own prices, `rehearse` compares today's signal code with the test bench and has one far-away order withdrawn.

## The pattern machine
`sweep.py` tries about 86,000 simple patterns (one signal in a certain market, two signals together, one signal on one
fund, one market leading another), 25 minutes a shift, using the saved prices only, so Alfredo keeps Alpaca to himself. It sees the study years only.
Every pattern counts as a try and raises the luck bar. At most 6 a shift, one per family, go on to the full test.

A second machine does the same with prices within the day (`intraday.py`): about 267,000 patterns on 13 funds and on each
year's 40 most traded stocks, chosen by the year before. Its 5-minute bars come from Alpaca's free plan, about an hour of
polite downloading once, then a few requests a day. A trade gets the average price really paid in the next five minutes.

A third one follows the current focus: a plan kept in the brain (`desk_state` key `focus`), not in this public repo. Each group in
the plan has `holds` (numbers in `sweep.HOLDS`, then `sweep.LONGER`), `core` (lists, one signal is taken from each) and `extra` (up to `most` are added), and
`funds` when it is about funds instead of stocks.
The same key holds `shelves`, subjects Corto adds to his library reading every shift.

## A closer look at one idea
`study.py` writes down every trade of one same-day idea, with the signals known before it and the way the price went during the day, so
the daily round can work out why it wins and when it loses. The plan is in `desk_state` key `study` (`spec`, `signals`, optionally `path`:
the narrower idea whose 5-minute prices are fetched). Set `done` to false to run it once more. What is learned this way is a lead, not
proof: a new rule built on it is a new idea and has to pass the usual test.

## How sure is it? (PSR)
The same number of trades does not deserve the same trust: rare, violent losses need a longer record. `sharpe.py` measures that the way
quants do (Bailey and Lopez de Prado), on the weekly gains of the whole account, against zero and against the market, and keeps the weaker of the two:
- `psr`: the chance in % that the edge is real given the length, lopsidedness and extremes of the record. 95 is the bar, asked of the check years.
- `need` / `need_trades`: how long a new record must be to reach 95 at this quality. This is how long an idea stays on paper before it is judged.
- `deflated` / `tries_ok`: the same chance as the best of all our tries, and how many tries it would survive. It is stricter than the truth, because
  many tries resemble each other. It costs no points in Carlo's score, the luck bar already asks that question.

## Path of an idea
`idea` → Gianno tests → Francesca attacks (one fatal failure = `killed`) → Carlo asks questions → final exam →
`shortlisted`, `needs_work` or `killed`. Study years 2016-2023, check years 2024 to June 2026, final exam July 2026 on.
`needs_data` = the bench cannot test it (needs minute prices, news history, ...) or the spec had an error (see `error`).

## Strategy spec
```json
{"side": "short", "entry": "open", "exit": {"at": "close", "days": 0},
 "when": [["gap", ">", 5], ["ret20", "<", -10], ["spy.vs_ma200", ">", 0]],
 "universe": {"min_dvol": 20000000}, "rank": ["gap", "high"], "max_per_day": 20}
```
- `entry`/`exit.at`: `open` or `close`; `exit.days` = trading days after entry (0 = same day).
- `universe`: liquid US stocks by default, or `{"symbols": ["SPY"]}` for one or more funds listed in `prices.py`.
- `when` features (percent, known at the previous close for an `open` entry, at that day's close for a `close` entry):
  `ret1 ret2 ret3 ret5 ret10 ret20 ret60 ret120 ret250 momentum gap intraday close_in_range vol20 rvol dvol20
  from_high from_low vs_ma50 vs_ma200 overnight20 intraday20 down_days up_days`,
  and `shock range` (today in normal daily swings), `squeeze` (last week's swings / last month's), `rel5 rel20` (against the S&P 500), `max20` (best day). `gap` is today's for an `open` entry.
  Prefix `spy.` for the market, or any other fund in `prices.py` (`tlt.ret5`); `breadth` = % of stocks above their 50-day average.
- Within the day: `"entry": "clock", "clock": "10:00"` (9:35, then every half hour to 15:30, New York time) with `exit` at a later
  clock time or `close` (days 0), or `open` (days 1). Universe: funds, or the 40 most traded stocks when left out. Extra features,
  in normal daily swings: `day_move open_move last_half first_half vs_vwap over_high under_low`, plus `day_spot` (0-100) and `busy`
  (1 = normal). Prefix a fund as above (`spy.open_move`). Daily features are yesterday's, `gap` is this morning's.
- Calendar of the entry day: `dow` (1 = Monday), `month`, `day_of_month` (trading day), `days_to_month_end` (1 = last). These also take `in` with a list.
- Company filings (`filings.py`, the US regulator's own records since 2016), as known at 9:25 this morning: `filing` (any official
  news since yesterday's close), `results`, `deal`, `sale` (new shares, or bonds: the form is the same), `shelf` (allowed to sell new shares, last 3 years): 1 or 0, so
  use `["filing", ">", 0]` or `["filing", "=", 0]`. `sales1y` = such sales in a year, `since_results` = days. Look-alikes = the 5 stocks that moved
  most like it: `peer_gap` = their biggest gap this morning, `star_gap` = the same among those that filed news. A stock whose
  filings we cannot find never qualifies.
- `pre_gap` (`premarket.py`): the gap at 9:25, before the open, so the order can still join the opening auction and get the official opening
  price. Known only for stocks that opened 3% or more away from the last close and traded $50,000 since 8:00. Use it instead of `gap`: a
  real order cannot see `gap`, `peer_gap` and `star_gap` before the auction is over.
- `short_days` and `short_change` (`shorts.py`, FINRA's free figures, twice a month since the end of 2017): how many normal days of trading it takes to buy back
  every share sold short, and the change in % since the count before. Known from the 9th business day after the count, never earlier.
- `rank` picks which stocks to take when more than `max_per_day` qualify.

A stock counts on a day only if its real price that day was $5 or more (before later splits) and it traded $20M on a
typical day. Costs per round trip: 0.05% for funds; for stocks 0.10% plus 0.05 times the normal daily swing, so 0.20% for a
calm stock and up to 1% for a wild one. Before the final exam Carlo prices 60 recent trades again with the first five
minutes of real trading, and checks that the stocks can be borrowed. `per_year` and `drawdown` are on the whole account. Metrics: `avg` per trade after costs, `edge` = avg minus the market over the same hours,
`tstat` = the weaker of the two, per trade and per day, with weekly blocks for the uncertainty. Prices are Alpaca all-exchange daily bars, adjusted, delisted stocks included.

## Cappucino's markets
Same bench, same attacks, same years, with `"market"` added to the spec (see `world.py`). His strategies' ids start with `world-`, his
reading with `cap-`. Every trade starts at the next `open` after the signal
(funds can also wait for a fall, see `dip`), and `gap` cannot be used.
- `"market": "coins"`: Bitcoin, Ether and Solana day by day since 2017. A day runs midnight to midnight UTC, so `open` is the next midnight.
  Extra signal `funding`: % a day that buyers of perpetual futures paid sellers over the last week. Other markets to look at: `btc.`, `eth.` and `sol.`.
- `"market": "futures"`: gold (GLD), silver (SLV), oil (USO) and the Nasdaq 100 (QQQ) since 2007; `universe` is required. Extra signal `crowd`:
  where big speculators stand (0-100). Other markets to look at: any fund in `world.py`, for example `uup.ret20`, `ovx.vs_ma50` or `gdx.ret5`.
- `"entry": "dip", "dip": 2` (funds only, buying only): an order that waits all day, 2 normal days under yesterday's high. A normal day is the
  high-low distance over two days, averaged over the last 20. `exit` 1 to 20 days later, at the open or the close. It is compared with just holding.
- `NQ` and `CL` are the futures of the Nasdaq 100 and US oil, open nearly around the clock, so they catch moves outside US hours. Held 5 days at
  most: a raw future hides its roll.
- Extra signals on both markets: `vs_ma100`; `push3` = three-day move in normal swings; `quiet` = swings of the week before today against two
  months; `lead30` > 0 = priced in Ether (funds: in gold), the highest close of 30 days.
- Breakouts on both: `over20` > 0 is a close above the highest price of the 20 days before, `under20` < 0 a close below the lowest (also 3, 5 and 55).
- `"market": "charts"`: chart trading on the same three coins (`charts.py`), hour by hour since 2020, long and short. A spec names a setup
  `"chart": [tool, timeframe, exit plan]` from `TOOLS`, `FRAMES` and `EXITS`, with `entry` `chart`, `"universe": {"top": 3}`, and `when` holding up
  to 3 of the `STATES`, written `["btc-with", "=", 1]`. `exit` must be what `exit_of(timeframe, plan)` gives.
  `"universe": {"top": 3, "only": "ETHUSDT"}` keeps an idea to one coin, judged against holding that coin. Tools and states in `IDEAS_ONLY` are for single
  ideas and stay out of his pattern machine.
  Compare a new idea with buying or shorting all three in the same hours: coins fall and rise together.
- Costs: funds are CFDs and pay the spread plus the US interest rate plus 2.5% a year to buy, and earn the rate minus 2.5% to short. Coins are traded on an
  exchange with leverage: fees (0.05% per order at market, 0.02% for a limit order), slippage and the real funding. Chart trades assume 5x and can be liquidated.
- A new chart tool is one line in `TOOLS`, written for buying. `selftest()` then checks that it cannot see the future. Rename the machine when the lists change.
- On paper (`paper.py`): the ideas named in `desk_state` key `paper_plan` (`{"from": day, "ids": [...]}`) are followed from that day on, and every
  signal and result is written to `paper_world` for the Trades page. Nothing is ordered anywhere. A price or result that is noted once never changes.
- Limits: a fund only trades in US hours, so its nights and weekends are gaps.

Known limits: daily prices only; the ticker list covers what Alpaca still knows, so some dead companies are missing;
a stock that vanishes is sold at its last price; the closing price is
assumed for entries at the close; overnight financing on shorts is not included.

## Lorf's short (`mine.py`, `turn.py`)
yann's own way of shorting the big names they pick, on paper and with its own count. Settings, picks and rule numbers: `desk_state` key `mine`
(`"on": false` stops new trades). A changed rule gets a new `id`, so each version keeps its own score. Modes of `hold.py`: `mine` trades,
`mine-replay` reads a past day into `mine_replay`, `mine-drill` sends two shares through every kind of order and leaves them out of the count.
