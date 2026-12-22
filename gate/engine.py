"""Workflow = ordered steps. Risky steps pause behind a human approval; state is in SQLite so
the process can die and the decision can arrive days later. Fail-closed: expiry == rejection."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from collections.abc import Callable

from .store import Store

RISKY = {"high", "critical"}


@dataclass
class Step:
    action: str
    args: dict
    risk: str = "low"  # low | high | critical
    summary: str = ""


class GateError(Exception):
    pass


class Engine:
    def __init__(
        self,
        store: Store,
        actions: dict[str, Callable[[dict], object]],
        notify: Callable[[dict], None],
        approvers: set[str],
        ttl_s: float = 7 * 86400,
        clock: Callable[[], float] = time.time,
    ):
        self.s, self.actions, self.notify, self.approvers, self.ttl, self.clock = (
            store,
            actions,
            notify,
            approvers,
            ttl_s,
            clock,
        )

    # ---- lifecycle -------------------------------------------------------
    def start(self, steps: list[Step], run_id: str | None = None) -> str:
        run_id = run_id or uuid.uuid4().hex[:12]
        with self.s.tx() as db:
            db.execute(
                "insert into runs(run_id,spec,cursor,status,created) values(?,?,0,'running',?)",
                (run_id, json.dumps([s.__dict__ for s in steps]), self.clock()),
            )
            self.s.audit(self.clock(), run_id, "system", "run_started", {"steps": len(steps)})
        return self.advance(run_id)

    def advance(self, run_id: str) -> str:
        """Run steps until done or blocked on approval. Safe to call repeatedly / after a crash."""
        while True:
            r = self.s.db.execute("select * from runs where run_id=?", (run_id,)).fetchone()
            if r["status"] in ("done", "rejected", "expired"):
                return r["status"]
            if r["status"] == "waiting_approval":
                return self._maybe_expire(r)
            steps = json.loads(r["spec"])
            if r["cursor"] >= len(steps):
                with self.s.tx():
                    self.s.db.execute("update runs set status='done' where run_id=?", (run_id,))
                    self.s.audit(self.clock(), run_id, "system", "run_completed", {})
                return "done"
            st = Step(**steps[r["cursor"]])
            if st.risk in RISKY:
                return self._request_approval(r, st)
            self._execute(run_id, r["cursor"], st, actor="system")

    def _execute(self, run_id, idx, st: Step, actor: str):
        result = self.actions[st.action](st.args)  # side effect FIRST...
        with self.s.tx():  # ...then durable record + cursor, atomically
            self.s.db.execute(
                "update runs set cursor=?, status='running' where run_id=? and cursor=?",
                (idx + 1, run_id, idx),
            )
            self.s.audit(
                self.clock(),
                run_id,
                actor,
                "step_executed",
                {"step": idx, "action": st.action, "result": repr(result)[:200]},
            )

    def _request_approval(self, r, st: Step) -> str:
        aid = f"{r['run_id']}-{r['cursor']}"
        now = self.clock()
        with self.s.tx() as db:
            db.execute(
                "insert or ignore into approvals(approval_id,run_id,step,action,summary,status,requested,expires) "
                "values(?,?,?,?,?,'pending',?,?)",
                (aid, r["run_id"], r["cursor"], st.action, st.summary or st.action, now, now + self.ttl),
            )
            db.execute("update runs set status='waiting_approval' where run_id=?", (r["run_id"],))
            self.s.audit(
                now,
                r["run_id"],
                "system",
                "approval_requested",
                {"approval_id": aid, "action": st.action, "risk": st.risk},
            )
        self.notify(
            {
                "approval_id": aid,
                "run_id": r["run_id"],
                "action": st.action,
                "risk": st.risk,
                "summary": st.summary,
                "args": st.args,
            }
        )
        return "waiting_approval"

    def _maybe_expire(self, r) -> str:
        a = self.s.db.execute(
            "select * from approvals where run_id=? and status='pending'", (r["run_id"],)
        ).fetchone()
        if a and self.clock() > a["expires"]:
            with self.s.tx() as db:
                db.execute("update approvals set status='expired' where approval_id=?", (a["approval_id"],))
                db.execute("update runs set status='expired' where run_id=?", (r["run_id"],))
                self.s.audit(
                    self.clock(), r["run_id"], "system", "approval_expired", {"approval_id": a["approval_id"]}
                )
            return "expired"
        return "waiting_approval"

    # ---- human decision --------------------------------------------------
    def decide(self, approval_id: str, user: str, approve: bool) -> str:
        a = self.s.db.execute("select * from approvals where approval_id=?", (approval_id,)).fetchone()
        if not a:
            raise GateError("unknown approval")
        if user not in self.approvers:
            self.s.audit(
                self.clock(),
                a["run_id"],
                user,
                "decision_denied_not_an_approver",
                {"approval_id": approval_id},
            )
            raise GateError(f"{user} is not an authorised approver")
        if a["status"] != "pending":
            raise GateError(f"already {a['status']}")  # one-shot: replays/double-clicks are harmless
        if self.clock() > a["expires"]:
            self._maybe_expire(
                self.s.db.execute("select * from runs where run_id=?", (a["run_id"],)).fetchone()
            )
            raise GateError("approval expired")
        with self.s.tx() as db:
            n = db.execute(
                "update approvals set status=?, decided_by=?, decided_at=? where approval_id=? and status='pending'",
                ("approved" if approve else "rejected", user, self.clock(), approval_id),
            ).rowcount
            if n != 1:
                raise GateError("lost race: already decided")
            if not approve:
                db.execute("update runs set status='rejected' where run_id=?", (a["run_id"],))
            self.s.audit(
                self.clock(),
                a["run_id"],
                user,
                "approved" if approve else "rejected",
                {"approval_id": approval_id},
            )
        if not approve:
            return "rejected"
        run = self.s.db.execute("select * from runs where run_id=?", (a["run_id"],)).fetchone()
        st = Step(**json.loads(run["spec"])[a["step"]])
        self._execute(a["run_id"], a["step"], st, actor=f"{user} (approved)")
        return self.advance(a["run_id"])
