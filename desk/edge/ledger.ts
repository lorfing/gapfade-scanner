// Pure functions: repo JSON -> brain rows, plus the guards that only need the ledger.
// deno-lint-ignore-file no-explicit-any
export const GIANNO_START = Date.parse("2026-12-21T08:30:00-05:00"); // earlier alerts were never traded
const COVER_FIX = Date.parse("2026-12-23T00:00:00-05:00");           // buy-backs go first since then
const SCAN_FIX = Date.parse("2026-12-23T09:00:00-05:00");            // a scan tries again since then
const THIN_TAG = Date.parse("2026-12-22T17:00:00-05:00");
const HOLIDAYS = ["2026-12-25", "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
  "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"];
const iso = (s?: string | null) => s ? new Date(s).toISOString() : null;
const usd = (x: number) => `${x < 0 ? "-" : "+"}$${Math.abs(x).toFixed(0)}`;
export const alertId = (a: any) => `${a.ticker}|${a.alert_time}`;
const clock = (t: number) => new Date(t).toLocaleTimeString("en-GB", { timeZone: "America/New_York", hour: "2-digit", minute: "2-digit" });
const minutes = (s: string) => +s.slice(11, 13) * 60 + +s.slice(14, 16); // NY clock, as written by the scanner

export function alertRows(alerts: any[], trades: any[]) {
  const byId = new Map(trades.map((t) => [alertId(t), t]));
  return alerts.map((a) => {
    const t = byId.get(alertId(a));
    let outcome = "waiting", note = "", pnl: number | null = null;
    if (a.invalid) [outcome, note] = ["invalid", "False alert, compared with the wrong close"];
    else if (Date.parse(a.alert_time) < GIANNO_START) [outcome, note] = ["old_rules", "Before Gianno traded"];
    else if (t?.status === "closed") [outcome, pnl] = [t.pnl > 0 ? "won" : "lost", t.pnl];
    else if (t && !["pending", "open"].includes(t.status)) {
      [outcome, note] = ["not_traded", t.unfilled_reason ?? t.reason ?? "Nobody bought at the alert price"];
    } else if (!t && a.followup) [outcome, note] = ["not_traded", "Follow-up alert, Gianno never adds to a short"];
    else if (!t && a.open_done) [outcome, note] = ["not_traded", a.gianno?.reason ?? "Gianno placed no order"];
    return {
      id: alertId(a), ticker: a.ticker, alerted_at: iso(a.alert_time)!, session: a.session,
      weekend: !!a.weekend, followup: !!a.followup, price: a.price, prior_close: a.base_close, gap_pct: a.gap_pct,
      headline: a.headline ?? "", news_grade: a.news_grade ?? null, thin: a.thin ?? null, invalid: !!a.invalid,
      open_price: a.result?.open ?? null, close_price: a.result?.close ?? null,
      traded: ["open", "closed"].includes(t?.status), outcome, outcome_note: note, pnl, raw: a,
      updated_at: new Date().toISOString(),
    };
  });
}

export function tradeRows(trades: any[]) {
  return trades.map((t) => ({
    id: alertId(t), alert_id: alertId(t), ticker: t.ticker, side: "short", status: t.status,
    qty: t.qty ?? null, entry_price: t.entry_price ?? null, exit_price: t.exit_price ?? null,
    stop_price: t.entry_price && t.stop_pct ? +(t.entry_price * (1 + t.stop_pct)).toFixed(2) : null,
    pnl: t.pnl ?? null, pnl_pct: t.pnl_pct ?? null,
    reason: t.unfilled_reason ?? t.reason ?? t.exit_reason ?? "",
    placed_at: iso(t.placed ?? t.alert_time), closed_at: iso(t.closed), raw: t,
    updated_at: new Date().toISOString(),
  }));
}

export function dailyRows(alerts: any[], trades: any[]) {
  const d: Record<string, any> = {};
  const row = (day: string) => d[day] ??= { day, alerts: 0, traded: 0, won: 0, lost: 0, pnl: 0, pnl_total: 0 };
  for (const a of alerts) if (!a.invalid) row(a.alert_time.slice(0, 10)).alerts++;
  for (const t of trades) {
    if (t.status !== "closed") continue;
    const r = row(t.closed.slice(0, 10));
    r.traded++; r[t.pnl > 0 ? "won" : "lost"]++; r.pnl += t.pnl;
  }
  let sum = 0;
  return Object.values(d).sort((a, b) => a.day < b.day ? -1 : 1)
    .map((r) => ({ ...r, pnl: +r.pnl.toFixed(2), pnl_total: +(sum += r.pnl).toFixed(2) }));
}

export function eventRows(alerts: any[], trades: any[]) {
  const ev: any[] = alerts.filter((a) => !a.invalid).map((a) => ({
    at: iso(a.alert_time)!, agent: "alfredo", level: "info", dedupe: `alert:${alertId(a)}`,
    title: `${a.ticker} up ${a.gap_pct}%`, detail: a.headline ?? "", ref: { alert_id: alertId(a) },
  }));
  for (const t of trades) {
    const id = alertId(t), ref = { trade_id: id };
    if (["open", "closed"].includes(t.status)) {
      ev.push({ at: iso(t.placed)!, agent: "gianno", level: "info", dedupe: `short:${id}`, ref,
        title: `Shorted ${t.ticker} at $${(+t.entry_price).toFixed(2)}`, detail: `${t.qty} shares, paper` });
    }
    if (t.status === "closed") {
      ev.push({ at: iso(t.closed)!, agent: "gianno", level: t.pnl > 0 ? "good" : "bad", dedupe: `cover:${id}`, ref,
        title: `Covered ${t.ticker} ${usd(t.pnl)}`, detail: `$${(+t.entry_price).toFixed(2)} to $${(+t.exit_price).toFixed(2)}` });
    }
    if (["unfilled", "skipped"].includes(t.status)) {
      ev.push({ at: iso(t.placed ?? t.alert_time)!, agent: "gianno", level: "info", dedupe: `miss:${id}`, ref,
        title: `Did not short ${t.ticker}`, detail: t.unfilled_reason ?? t.reason ?? "Nobody bought at the alert price" });
    }
  }
  return ev;
}

export function guards(alerts: any[], trades: any[], heart: any, night: any[], now: Date) {
  const out: any[] = [];
  const add = (id: string, mistake_id: string, title: string, bad: string | false | null, ok: string) =>
    out.push({ id, mistake_id, title, status: bad === null ? "unknown" : bad ? "fail" : "pass", detail: bad || ok });
  const ny = now.toLocaleString("sv-SE", { timeZone: "America/New_York" }); // "YYYY-MM-DD HH:MM:SS"
  const today = ny.slice(0, 10), m = minutes(ny), wd = new Date(`${today}T12:00:00Z`).getUTCDay();
  const openDay = wd >= 1 && wd <= 5 && !HOLIDAYS.includes(today);

  const age = Math.round((now.getTime() - Date.parse(heart.loop_alive)) / 6e4);
  add("loop_alive", "loop-stopped-weekend", "Alfredo is awake", age > 45 && `Last sign of life ${age} minutes ago`,
    `Last sign of life ${age} minutes ago`);

  const late = trades.filter((t) => t.status === "closed" && t.exit_reason === "open" &&
    Date.parse(t.closed) >= COVER_FIX && minutes(t.closed) > 9 * 60 + 33);
  add("cover_at_bell", "late-covers", "Shorts are bought back at the bell",
    late.length > 0 && `${late.map((t) => `${t.ticker} at ${t.closed.slice(11, 16)}`).join(", ")} New York time`,
    "No late buy-back since the Dec 22 fix");

  const stuck = openDay && m >= 10 * 60 && m < 16 * 60
    ? trades.filter((t) => t.status === "open" && Date.parse(t.placed) < now.getTime() - (m - 570) * 6e4) : [];
  add("no_overstay", "opening-order-expired", "No short is left open after the bell",
    stuck.length > 0 && `Still open: ${stuck.map((t) => t.ticker).join(", ")}`, "Nothing left open");

  const byId = new Map(trades.map((t) => [alertId(t), t]));
  const wrong = alerts.filter((a) => {
    if (!a.gianno || a.invalid) return false;
    const t = byId.get(alertId(a)), closed = t?.status === "closed";
    return (a.gianno.status === "traded") !== closed || (closed && Math.abs(a.gianno.pnl - t.pnl) > 0.01);
  });
  add("recap_matches", "recap-not-traded", "Alfredo's recap matches Gianno's real fills",
    wrong.length > 0 && `Different: ${wrong.map((a) => a.ticker).join(", ")}`, "Every recap since Dec 21 agrees");

  const count: Record<string, number> = {};
  for (const a of alerts) if (!a.invalid) count[a.alert_time.slice(0, 10)] = (count[a.alert_time.slice(0, 10)] ?? 0) + 1;
  add("alert_flood", "sector-flood", "No alert flood today", (count[today] ?? 0) > 25 && `${count[today]} alerts today, probably one sector moving`,
    `${count[today] ?? 0} alerts today`);

  const untagged = alerts.filter((a) => Date.parse(a.alert_time) > THIN_TAG && a.session !== "night" && a.recent_trades == null);
  add("alert_traded", "phantom-prices", "Every alert is checked for real trades",
    untagged.length > 0 && `Not checked: ${untagged.slice(-5).map((a) => a.ticker).join(", ")}`, "All recent alerts checked");

  const n = night.map((x) => x.n).sort((a, b) => a - b), full = n[n.length - 1];
  const blind = n.filter((x) => x < full * 0.7).length;
  add("night_prices", "heavy-pulls", "Overnight scans see every stock", n.length === 0 ? null : blind > 0 && `${blind} of ${n.length} scans had missing prices`,
    n.length ? `${n.length} scans, all complete` : "No overnight scan logged yet");

  // overnight scans run every 15 minutes, so a longer pause inside one night means a lost scan
  const at = night.map((x) => Date.parse(x.t)).sort((a, b) => a - b).filter((x) => x > SCAN_FIX);
  const holes = at.slice(1).filter((x, i) => x - at[i] > 20 * 6e4 && x - at[i] < 6 * 36e5);
  const lost = new Set([...holes.map((x) => clock(x - 15 * 6e4)), ...(heart.failed ?? []).map((x: any) => x.at.slice(11, 16))]);
  add("no_scan_lost", "lost-scan", "No scan is skipped", lost.size > 0 && `Lost around ${[...lost].slice(-5).join(", ")} New York time`,
    "No lost scan since the Dec 23 fix");
  return out;
}

// Alfredo's BIG MOVE alerts followed to the next open (bigtrack.py): first alert per stock, direction and day.
export function bigMoveRows(log: any[]) {
  const seen = new Set<string>(), rows: any[] = [];
  for (const a of log) {
    const t = a.track, day = t?.day ?? a.day, k = `${a.ticker}|${a.move > 0}|${day}`;
    if (seen.has(k)) continue;
    seen.add(k);
    rows.push({
      ticker: a.ticker, day, alerted_at: iso(a.sent ?? a.time), session: a.session, move: a.move, base: a.base,
      start: t?.start ?? null, high: t?.high ?? null, low: t?.low ?? null, open: t?.open ?? null,
      change: t?.change ?? null, high_at: iso(t?.high_at), from_high: t?.from_high ?? null, status: t?.status ?? "waiting",
      later: a.later?.close == null ? null : { day: a.later.day, first_close: a.later.first_close, open: a.later.open, close: a.later.close,
        change: a.later.change, high: a.later.high, against: a.later.against },
    });
  }
  return rows;
}
