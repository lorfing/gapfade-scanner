import sys; sys.path.insert(0, ".")
import pandas as pd, scanner as S, tags as T
now = pd.Timestamp.now(tz=S.NY); print("last close", S.last_close(now))
for t, since in (("MRNA", "2026-12-16 16:00"), ("PANW", "2026-12-04 16:00"), ("BRK-B", "2026-12-22 16:00"), ("ANT", "2026-12-22 16:00"), ("NKE", "2026-12-01 16:00")):
    h = dict(ticker=t); T.add(h, pd.Timestamp(since, tz=S.NY), now); print(t, h, T.lines(h))
    print("  news", len(S.company_news(t, now - pd.Timedelta(days=9))), "| headline:", S.headline(t, now))
