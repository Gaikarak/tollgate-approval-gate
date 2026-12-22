"""SQLite state + hash-chained audit log. Every state change is one transaction, so a
crash can never leave a half-applied step. Audit rows chain sha256(prev || row): editing or
deleting any historical row breaks verification."""

import hashlib
import json
import sqlite3

SCHEMA = """
create table if not exists runs(run_id text primary key, spec text not null, cursor integer not null default 0,
  status text not null, created real not null);
create table if not exists approvals(approval_id text primary key, run_id text not null, step integer not null,
  action text not null, summary text not null, status text not null, requested real not null, expires real not null,
  decided_by text, decided_at real);
create table if not exists audit(seq integer primary key autoincrement, ts real not null, run_id text, actor text not null,
  event text not null, data text not null, prev_hash text not null, hash text not null);
"""


class Store:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path, isolation_level=None)  # explicit BEGIN/COMMIT
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def tx(self):
        return _Tx(self.db)

    def audit(self, ts, run_id, actor, event, data: dict):
        prev = self.db.execute("select hash from audit order by seq desc limit 1").fetchone()
        prev_hash = prev["hash"] if prev else "0" * 64
        body = json.dumps(
            {"ts": ts, "run": run_id, "actor": actor, "event": event, "data": data}, sort_keys=True
        )
        h = hashlib.sha256((prev_hash + body).encode()).hexdigest()
        self.db.execute(
            "insert into audit(ts,run_id,actor,event,data,prev_hash,hash) values(?,?,?,?,?,?,?)",
            (ts, run_id, actor, event, json.dumps(data, sort_keys=True), prev_hash, h),
        )

    def verify_chain(self) -> tuple[bool, int | None]:
        prev = "0" * 64
        for r in self.db.execute("select * from audit order by seq"):
            body = json.dumps(
                {
                    "ts": r["ts"],
                    "run": r["run_id"],
                    "actor": r["actor"],
                    "event": r["event"],
                    "data": json.loads(r["data"]),
                },
                sort_keys=True,
            )
            if r["prev_hash"] != prev or hashlib.sha256((prev + body).encode()).hexdigest() != r["hash"]:
                return False, r["seq"]
            prev = r["hash"]
        return True, None


class _Tx:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        self.db.execute("begin immediate")
        return self.db

    def __exit__(self, et, *_):
        self.db.execute("rollback" if et else "commit")
