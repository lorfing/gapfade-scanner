# Gap-fade premarket scanner

Flags US stocks trading 5%+ above their last close (3%+ for caps over $50B) and
still rising, in after-hours (16:00-20:00 NY, 22:00-02:00 Rome, every 30 min) and
pre-market (04:00-09:30 NY, 10:00-15:30 Rome, every 15 min). Friday after-hours and
Monday pre-market alerts are tagged WEEKEND GAP. After the next open and close it
sends a result report (short from alert price: worked or not), logs everything in
data/alerts.json, and sends a test-period summary on Fridays (TEST_START/TEST_END in
scanner.py). Alerts go to Telegram and/or WhatsApp (CallMeBot). Data: Yahoo Finance via
yfinance (free, delayed). Not financial advice; it only flags candidates.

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

## Setup
Settings -> Secrets and variables -> Actions -> New repository secret:
- `WHATSAPP_PHONE` (e.g. +39...) and `CALLMEBOT_APIKEY`, and/or
- `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`

Test: Actions -> premarket-scan -> Run workflow (tick "force").
Thresholds are at the top of scanner.py.

## Limits
- GitHub's scheduler can start runs 5-15 min late.
- Yahoo sometimes rate-limits cloud IPs; a failed scan just retries next slot.
- No 20:00-04:00 ET overnight data.
- Private repo: ~22 runs/day x ~2-3 min fits GitHub's free 2,000 min/month, but check usage.
