# Gap-fade backtest on real traded prices (2 years, Alpaca all-exchange data)

1251 US stocks (today's >$2B caps). Short at the VWAP of the hour after the signal (premarket 8-9 ET, after-hours 18-19 ET; bars with >= 30 trades and >= $100,000 traded), cover at the official open. Net of 0.2% round-trip costs. $ column: $5k per trade, no daily cap.

| Group | Trades | Won | Avg net | Median net | $ total |
|---|---|---|---|---|---|
| All | 6549 | 42% | -0.33% | -0.26% | $-106,502 |
| Premarket | 5547 | 41% | -0.32% | -0.27% | $-88,641 |
| Premarket · weekend | 1280 | 38% | -0.72% | -0.34% | $-45,867 |
| Premarket · gap 5-10% | 2621 | 42% | -0.39% | -0.27% | $-50,585 |
| Premarket · gap 10-20% | 681 | 44% | -0.36% | -0.28% | $-12,387 |
| Premarket · gap 20%+ | 184 | 43% | -0.34% | -0.38% | $-3,139 |
| Premarket · mega caps 3-5% | 1738 | 36% | -0.26% | -0.27% | $-22,335 |
| Premarket · last 6 months | 1801 | 37% | -0.65% | -0.34% | $-58,647 |
| After-hours | 1002 | 49% | -0.36% | -0.07% | $-17,861 |
| After-hours · weekend | 47 | 40% | -2.89% | -1.37% | $-6,798 |
| After-hours · gap 5-10% | 420 | 52% | -0.07% | +0.15% | $-1,442 |
| After-hours · gap 10-20% | 272 | 45% | -0.64% | -0.38% | $-8,658 |
| After-hours · gap 20%+ | 60 | 47% | -0.86% | -0.99% | $-2,592 |
| After-hours · mega caps 3-5% | 219 | 46% | -0.42% | -0.25% | $-4,577 |
| After-hours · last 6 months | 296 | 53% | +0.06% | +0.31% | $+873 |
