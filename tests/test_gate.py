import hashlib
import hmac
import json
import subprocess
import sys
import pathlib
from urllib.parse import urlencode
import pytest

from gate.engine import Engine, GateError, Step
from gate.slack import handle_interaction, make_notifier
from gate.store import Store

ROOT = pathlib.Path(__file__).resolve().parents[1]
SECRET = "s3cret"


class Clk:
    t = 1_000_000.0

    def __call__(self):
        return self.t


def setup(tmp_path, clk=None, ttl=7 * 86400):
    clk = clk or Clk()
    log, sent = [], []
    acts = {
        "read": lambda a: log.append(("read", a)) or "ok",
        "delete_prod": lambda a: log.append(("delete", a)) or "deleted",
        "email": lambda a: log.append(("email", a)) or "sent",
    }
    st = Store(str(tmp_path / "g.db"))
    eng = Engine(st, acts, make_notifier(sent.append), {"U_ALICE"}, ttl_s=ttl, clock=clk)
    return eng, st, log, sent, clk


FLOW = [
    Step("read", {"t": "orders"}),
    Step("delete_prod", {"table": "orders"}, risk="critical", summary="Drop orders"),
    Step("email", {"to": "team"}),
]


def test_pauses_before_risky_action_and_nothing_risky_ran(tmp_path):
    eng, st, log, sent, _ = setup(tmp_path)
    assert eng.start(FLOW, "r1") == "waiting_approval"
    assert [l[0] for l in log] == ["read"] and len(sent) == 1
    assert sent[0]["blocks"][1]["block_id"] == "r1-1"


def test_resume_days_later_from_exact_step_in_new_process_state(tmp_path):
    eng, st, log, sent, clk = setup(tmp_path)
    eng.start(FLOW, "r1")
    clk.t += 3 * 86400  # three days pass
    eng2, st2, log2, _, _ = setup(tmp_path, clk)  # "new process": only the sqlite file survives
    assert eng2.decide("r1-1", "U_ALICE", True) == "done"
    assert [l[0] for l in log2] == ["delete", "email"]  # 'read' NOT re-run, resumed at step 1
    ok, bad = st2.verify_chain()
    assert ok and bad is None
    events = [r["event"] for r in st2.db.execute("select event from audit order by seq")]
    assert events == [
        "run_started",
        "step_executed",
        "approval_requested",
        "approved",
        "step_executed",
        "step_executed",
        "run_completed",
    ]


def test_non_approver_rejected_and_audited_double_click_harmless(tmp_path):
    eng, st, log, *_ = setup(tmp_path)
    eng.start(FLOW, "r1")
    with pytest.raises(GateError, match="not an authorised"):
        eng.decide("r1-1", "U_MALLORY", True)
    assert "delete" not in [l[0] for l in log]
    eng.decide("r1-1", "U_ALICE", True)
    with pytest.raises(GateError, match="already approved"):
        eng.decide("r1-1", "U_ALICE", True)
    assert [l[0] for l in log].count("delete") == 1  # executed exactly once
    assert any(
        r["event"] == "decision_denied_not_an_approver" for r in st.db.execute("select event from audit")
    )


def test_rejection_stops_run(tmp_path):
    eng, st, log, *_ = setup(tmp_path)
    eng.start(FLOW, "r1")
    assert eng.decide("r1-1", "U_ALICE", False) == "rejected"
    assert [l[0] for l in log] == ["read"]


def test_expiry_fails_closed(tmp_path):
    eng, st, log, _, clk = setup(tmp_path, ttl=86400)
    eng.start(FLOW, "r1")
    clk.t += 2 * 86400
    assert eng.advance("r1") == "expired"
    with pytest.raises(GateError):
        eng.decide("r1-1", "U_ALICE", True)
    assert "delete" not in [l[0] for l in log]


def test_audit_tamper_detected(tmp_path):
    eng, st, *_ = setup(tmp_path)
    eng.start(FLOW, "r1")
    eng.decide("r1-1", "U_ALICE", True)
    assert st.verify_chain()[0]
    st.db.execute("update audit set actor='U_BOB' where event='approved'")
    ok, seq = st.verify_chain()
    assert not ok and seq is not None
    st2 = Store(str(tmp_path / "g2.db"))  # deletion also detected
    e2 = Engine(st2, {"read": lambda a: 1}, lambda r: None, set(), clock=Clk())
    e2.start([Step("read", {})] * 3, "x")
    st2.db.execute("delete from audit where seq=2")
    assert not st2.verify_chain()[0]


def _signed(body: bytes, ts: float, secret=SECRET):
    sig = (
        "v0="
        + hmac.new(secret.encode(), b"v0:" + str(int(ts)).encode() + b":" + body, hashlib.sha256).hexdigest()
    )
    return {"X-Slack-Request-Timestamp": str(int(ts)), "X-Slack-Signature": sig}


def test_slack_callback_signature_replay_and_flow(tmp_path):
    eng, st, log, _, clk = setup(tmp_path)
    eng.start(FLOW, "r1")
    payload = {"user": {"id": "U_ALICE"}, "actions": [{"action_id": "approve", "value": "r1-1"}]}
    body = urlencode({"payload": json.dumps(payload)}).encode()
    now = clk.t
    assert handle_interaction(eng, SECRET, _signed(body, now, "wrong"), body, now)[0] == 401  # forged
    assert handle_interaction(eng, SECRET, _signed(body, now - 1000), body, now)[0] == 401  # replayed/old
    assert "delete" not in [l[0] for l in log]
    code, msg = handle_interaction(eng, SECRET, _signed(body, now), body, now)
    assert code == 200 and "done" in msg and "delete" in [l[0] for l in log]
    assert (
        "already" in handle_interaction(eng, SECRET, _signed(body, now), body, now)[1]
    )  # replay of valid msg is a no-op


def test_hard_crash_between_steps_resumes(tmp_path):
    """Kill a real process after the risky step's approval; a fresh process finishes the run."""
    code = f'''
import sys, os; sys.path.insert(0, r"{ROOT}")
from gate.engine import Engine, Step; from gate.store import Store
st = Store(r"{tmp_path / "c.db"}")
def boom(a): os._exit(9)
acts = {{"read": lambda a: 1, "danger": lambda a: 1, "email": boom}}
e = Engine(st, acts, lambda r: None, {{"U"}})
steps = [Step("read", {{}}), Step("danger", {{}}, risk="high"), Step("email", {{}})]
if sys.argv[1] == "a": e.start(steps, "c1")
else: e.decide("c1-1", "U", True)
'''
    f = tmp_path / "p.py"
    f.write_text(code)
    assert subprocess.run([sys.executable, str(f), "a"]).returncode == 0
    assert subprocess.run([sys.executable, str(f), "b"]).returncode == 9  # dies inside step 3 (email)
    st = Store(str(tmp_path / "c.db"))
    assert st.db.execute("select cursor from runs").fetchone()[0] == 2  # step 2 durably recorded, step 3 not
    ok_actions = {
        "read": lambda a: 1,
        "danger": lambda a: 1 / 0,
        "email": lambda a: 1,
    }  # danger must NOT re-run
    assert Engine(st, ok_actions, lambda r: None, {"U"}).advance("c1") == "done"
