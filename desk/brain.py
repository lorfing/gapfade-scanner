"""Client for the brain (Supabase) through the `desk` edge function.
No database key lives on GitHub: each request carries GitHub's own signed token for this workflow."""
import os, time

import requests

URL = "https://rwjtwvfyarpqywgfoppu.supabase.co/functions/v1/desk"


class Brain:
    def __init__(self):
        self.tok, self.at = None, 0

    def _token(self):
        if not self.tok or time.time() - self.at > 200:      # GitHub's tokens live 5 minutes
            r = requests.get(os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"] + "&audience=lorf-desk", timeout=20,
                             headers={"Authorization": "bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]})
            r.raise_for_status()
            self.tok, self.at = r.json()["value"], time.time()
        return self.tok

    def call(self, **body):
        body = {k: v for k, v in body.items() if v is not None}     # a null would reach the database as the word "null"
        for attempt in range(4):
            try:
                r = requests.post(URL, json=body, headers={"Authorization": "Bearer " + self._token()}, timeout=60)
            except requests.RequestException:
                if attempt == 3 or body["op"] == "insert":   # never risk inserting twice
                    raise
                time.sleep(4 * (attempt + 1))
                continue
            if r.status_code < 300:
                return r.json()
            if r.status_code < 500 or attempt == 3 or body["op"] == "insert":
                raise RuntimeError(f"brain {body['op']} {body.get('table') or body.get('fn')}: {r.status_code} {r.text[:200]}")
            time.sleep(4 * (attempt + 1))

    def select(self, table, columns="*", where=(), order=None):
        out, off = [], 0
        while True:
            d = self.call(op="select", table=table, columns=columns, where=list(where), order=order, offset=off)["data"]
            out += d
            if len(d) < 1000:
                return out
            off += 1000

    def upsert(self, table, rows, on_conflict=None, ignore=False):
        for i in range(0, len(rows), 200):
            self.call(op="upsert", table=table, rows=rows[i:i + 200], on_conflict=on_conflict, ignore=ignore)

    def insert(self, table, rows):
        if rows:
            self.call(op="insert", table=table, rows=rows)

    def update(self, table, values, where):
        self.call(op="update", table=table, values=values, where=where)

    def rpc(self, fn, **args):
        return self.call(op="rpc", fn=fn, args=args)["data"]

    def state(self, key, value=None):
        if value is None:
            r = self.select("desk_state", "value", [["key", "eq", key]])
            return r[0]["value"] if r else None
        from datetime import datetime, timezone
        self.upsert("desk_state", [dict(key=key, value=value, updated_at=datetime.now(timezone.utc).isoformat())])

    def event(self, agent, title, detail="", level="info", strategy_id=None, dedupe=None):
        row = dict(agent=agent, title=title, detail=detail, level=level, strategy_id=strategy_id, dedupe=dedupe)
        if dedupe:
            self.upsert("desk_events", [row], on_conflict="dedupe", ignore=True)
        else:
            self.insert("desk_events", [row])

    def mistake(self, **p):
        return self.rpc("desk_log_mistake", p=p)
