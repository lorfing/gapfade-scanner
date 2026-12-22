# Market data study (Dec 22 2026)

Descriptive only: what stocks do around gaps. No strategy was picked or tested.

- Source: Yahoo daily bars, Jan 2022 to Jun 2026, about 1,070 stocks a day (today's >$2B US stocks,
  price $5+, $10M+ traded a day). First-hour data covers Dec 2024 to Jun 2026.
- July 2026 onward is left out on purpose, so later ideas can be checked on it. The earlier gap-fade
  work already used those months for gap shorts, so for that idea they are not fresh.
- Stocks that shrank or were delisted are missing, which makes multi-day returns after any gap look
  too good. Do not trust the `next5` / `next20` columns as evidence.
- Dozens of slices were looked at. Expect some to stand out by luck.
- `collect.py` builds the daily files, `collect_first_hour.py` adds the first hour. Both use Yahoo only.
  The workflow reruns `collect_first_hour.py` when that file changes on this branch.
