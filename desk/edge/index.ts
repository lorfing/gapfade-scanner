// The brain's front door (Supabase edge function "desk").
//  - pg_cron calls it every 5 minutes (x-desk-secret) to copy Alfredo's alerts and Gianno's
//    trades from the repo and run the ledger guards.
//  - The desk engine (GitHub Actions, desk.yml on main) reads and writes desk_* tables, proving who
//    it is with GitHub's own signed token, so no database key is stored on GitHub.
import { createClient } from "npm:@supabase/supabase-js@2";
import { createRemoteJWKSet, jwtVerify } from "npm:jose@5";
import { alertRows, bigMoveRows, dailyRows, eventRows, guards, tradeRows } from "./ledger.ts";

const REPO = "lorfing/gapfade-scanner";
const RAW = `https://raw.githubusercontent.com/${REPO}/main/data/`;
const ISS = "https://token.actions.githubusercontent.com";
const JWKS = createRemoteJWKSet(new URL(`${ISS}/.well-known/jwks`));
const db = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!);
const RPC = ["desk_record_checks", "desk_log_mistake", "desk_refresh_agents"];

const json = (b: unknown, status = 200) =>
  new Response(JSON.stringify(b), { status, headers: { "content-type": "application/json" } });
const must = <T>(r: { data: T; error: { message: string } | null }) => {
  if (r.error) throw new Error(r.error.message);
  return r.data;
};

async function fromEngine(req: Request) {
  const tok = (req.headers.get("authorization") ?? "").replace(/^bearer /i, "");
  if (!tok) return false;
  try {
    const { payload: p } = await jwtVerify(tok, JWKS, { issuer: ISS, audience: "lorf-desk" });
    return p.repository === REPO && p.ref === "refs/heads/main" &&
      p.workflow_ref === `${REPO}/.github/workflows/desk.yml@refs/heads/main`;
  } catch { return false; }
}

async function file(name: string, optional = false) {
  const r = await fetch(RAW + name);
  if (optional && r.status === 404) return null;
  if (!r.ok) throw new Error(`${name}: ${r.status}`);
  return await r.text();
}

// Its own step: a problem here must never stop the alerts and trades from being copied.
async function syncBigMoves() {
  try {
    const [live, past] = await Promise.all([file("bigmoves.json", true), file("bigmoves_past.json", true)]);
    const now = new Date().toISOString();
    const value = { updated: now, live: bigMoveRows(JSON.parse(live ?? "[]")), past: bigMoveRows(JSON.parse(past ?? "[]")) };
    must(await db.from("desk_state").upsert({ key: "bigmoves", value, updated_at: now }));
    return value.live.length;
  } catch (e) {
    console.error("bigmoves", e);
    return "failed";
  }
}

async function sync(full: boolean) {
  const [a, t, h] = await Promise.all([file("alerts.json"), file("trades.json"), file("heartbeat.json")]);
  const alerts = JSON.parse(a!), trades = JSON.parse(t!), heart = JSON.parse(h!);
  // the overnight price log is one file per NY day; the last two days cover the latest session
  const day = (back: number) =>
    new Date(Date.now() - back * 864e5).toLocaleDateString("en-CA", { timeZone: "America/New_York" });
  const night = (await Promise.all([1, 0].map((d) => file(`night/${day(d)}.jsonl`, true))))
    .filter(Boolean).join("").split("\n").filter(Boolean).map((l) => JSON.parse(l));

  const since = full ? 0 : Date.now() - 6 * 864e5;
  const ar = alertRows(alerts, trades).filter((r) => Date.parse(r.alerted_at) > since);
  const tr = tradeRows(trades).filter((r) => full || !r.placed_at || Date.parse(r.placed_at) > since);
  if (ar.length) must(await db.from("desk_alerts").upsert(ar));
  if (tr.length) must(await db.from("desk_trades").upsert(tr));
  must(await db.from("desk_daily").upsert(dailyRows(alerts, trades)));
  const ev = eventRows(alerts, trades).filter((e) => Date.parse(e.at) > since);
  if (ev.length) must(await db.from("desk_events").upsert(ev, { onConflict: "dedupe", ignoreDuplicates: true }));
  must(await db.from("desk_state").upsert({ key: "heartbeat", value: heart, updated_at: new Date().toISOString() }));
  const g = guards(alerts, trades, heart, night, new Date());
  must(await db.rpc("desk_record_checks", { rows: g }));
  must(await db.rpc("desk_refresh_agents"));
  const big = await syncBigMoves();
  return { big_moves: big, alerts: ar.length, trades: tr.length, failing: g.filter((x) => x.status === "fail").map((x) => x.id) };
}

Deno.serve(async (req) => {
  if (req.method !== "POST") return json({ error: "POST only" }, 405);
  try {
    const secret = req.headers.get("x-desk-secret");
    if (secret) {
      if (!must(await db.rpc("desk_secret_ok", { s: secret }))) return json({ error: "no" }, 401);
      const b = await req.json().catch(() => ({}));
      return json(await sync(!!b.full));
    }
    if (!(await fromEngine(req))) return json({ error: "no" }, 401);
    const b = await req.json();
    if (b.op === "rpc") {
      if (!RPC.includes(b.fn)) return json({ error: "function not allowed" }, 400);
      return json({ data: must(await db.rpc(b.fn, b.args ?? {})) });
    }
    if (!/^desk_[a-z]+$/.test(b.table ?? "")) return json({ error: "table not allowed" }, 400);
    const q = db.from(b.table);
    if (b.op === "select") {
      let s = q.select(b.columns ?? "*");
      for (const [c, o, v] of b.where ?? []) s = s.filter(c, o, v);
      if (b.order) s = s.order(b.order[0], { ascending: b.order[1] !== "desc" });
      const from = b.offset ?? 0;
      return json({ data: must(await s.range(from, from + 999)) });
    }
    if (b.op === "upsert") {
      must(await q.upsert(b.rows, { onConflict: b.on_conflict, ignoreDuplicates: !!b.ignore }));
      return json({ ok: b.rows.length });
    }
    if (b.op === "insert") { must(await q.insert(b.rows)); return json({ ok: b.rows.length }); }
    if (b.op === "update") {   // there is no delete: the brain only grows
      if (!b.where?.length) return json({ error: "where needed" }, 400);
      let s = q.update(b.values);
      for (const [c, o, v] of b.where) s = s.filter(c, o, v);
      must(await s);
      return json({ ok: true });
    }
    return json({ error: "unknown op" }, 400);
  } catch (e) {
    console.error(e);
    return json({ error: String((e as Error).message ?? e) }, 500);
  }
});
