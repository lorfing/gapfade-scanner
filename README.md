# Alfredo, the gap scanner

Alerts on US stocks trading 5%+ above their last close (3%+ for caps over $50B) outside market hours: after-hours,
overnight and pre-market, every 15 minutes, from Sunday night to Friday evening. After the next open and close it sends a
short result report. `trader.py` (Gianno) shorted the alerts on an Alpaca paper account until Dec 29 2026. Not financial advice.

- **Prices:** Yahoo Finance (`yfinance`) for scans, Alpaca's free plan for overnight prices, real trades and fills.
- **Logs:** alerts in `data/alerts.json`, paper trades in `data/trades.json`, daily reviews and the scoreboard in `reviews/`.
- **Running:** `scan.yml` is one long loop that hands over to a fresh run every 5 hours or so. GitHub's timers only restart it
  if it died. `bell.yml` checks the 9:31 buy-backs, `watch.yml` follows ANT, PANW and MRNA for a turn down, `desk.yml` runs the trading desk.
- **Upkeep:** a daily check and a weekly cleanup, see [CHECKUP.md](CHECKUP.md).

## BIG MOVE alert
`bigmove.py` pings in all caps, headline BIG MOVE, when a US-listed stock is up or down
15%+ vs its last close in pre-market, after-hours or overnight (cap $300M+, price $2+,
200K+ average volume). Checked every 15 minutes; pings again if the move grows another
10 points. Never traded by the paper bot; logged in data/bigmoves.json.

`bigtrack.py` follows each of these alerts to the next open, as a strategy of its own: the price really
paid after the alert, the high and low on the way, the opening auction, and again one trading day later. Recap on Telegram around 15:52-16:00
Rome, all results in reviews/bigmoves.md. Past days: run the workflow with `bigreplay` = a start date.

## Trading desk
The five agents (Alfredo, Gianno, Francesca, Carlo, Corto) and their shared brain: see [desk/README.md](desk/README.md).

## Huge news
`bignews.py` (own loop, `bignews.yml`): big companies ($50B+) whose price really reacts to a type A announcement, up or down, any session,
and a heads-up before known dates (`data/events.json`, results of the giants). Alerts only, Gianno does not trade them.
`iran.py`, in the same loop: one alert when the Trump / Iran story really turns (many outlets at once), nights and weekends too.

## Setup
Settings -> Secrets and variables -> Actions: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `ALPACA_KEY_ID`, `ALPACA_SECRET_KEY`.

Test: Actions -> premarket-scan -> Run workflow, with one of the options ticked. Thresholds are at the top of `scanner.py`.

## Limits
- GitHub's timers often start late or not at all, which is why the loop starts its own next run.
- Yahoo sometimes refuses cloud addresses; a scan tries again, and a lost one shows up in the desk's checks.
- Alpaca's free plan refuses all-exchange prices less than 15 minutes old.
