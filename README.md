# Gap-fade premarket scanner

Every 15 minutes during US premarket (04:00-09:30 New York, 10:00-15:30 Rome),
flags US stocks trading 5%+ above the prior close and still rising since 04:00,
and sends them to WhatsApp (CallMeBot) and/or Telegram. Data: Yahoo Finance via
yfinance (free, delayed). Not financial advice; it only flags candidates.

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
