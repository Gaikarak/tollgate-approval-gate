# Human-in-the-Loop Approval Gate

[![CI](https://github.com/Gaikarak/tollgate-approval-gate/actions/workflows/ci.yml/badge.svg)](https://github.com/Gaikarak/tollgate-approval-gate/actions/workflows/ci.yml)

> **Part of [concord-agent-platform](https://github.com/Gaikarak/concord-agent-platform)**: this component is composed with eight others into one durable, approval-gated agent platform ([live demo](https://concord-agent-platform.onrender.com)).

A workflow engine that pauses before risky actions, posts to Slack for approval, and resumes from the exact step, even days later, with a tamper-evident audit trail. Fail-closed throughout.

## Architecture

```mermaid
sequenceDiagram
  participant W as Engine
  participant DB as SQLite (state + audit chain)
  participant S as Slack
  participant H as Approver
  W->>DB: run + cursor (atomic txn per step)
  W->>W: low-risk steps execute
  W->>DB: approval pending (expires = now + TTL), status=waiting
  W->>S: Block Kit message [Approve][Reject]
  Note over W: process may exit; nothing is held in memory
  H->>S: click (days later)
  S->>W: signed POST (HMAC v0, ≤5 min old)
  W->>W: approver ∈ allowlist? still pending? not expired?
  W->>DB: decision + audit (one-shot, atomic)
  W->>W: execute risky step, continue to next
```

## What is verified (8 tests, all pass)
* Pauses *before* the risky action; nothing risky ran.
* Resume after 3 simulated days **in a fresh engine instance** (only the DB file survives); earlier steps are not re-run; exact audit event sequence asserted.
* Non-approver rejected **and audited**; double-click/replay is a no-op (risky action executed exactly once).
* Rejection halts the run; **expiry fails closed**.
* Audit chain: editing a row or deleting a row is detected by `verify_chain()`.
* Slack: forged signature → 401, replay with stale timestamp → 401, valid callback applies once.
* Real process hard-killed inside the step *after* the approved one; a new process finishes without re-running the dangerous step.

## Teardown

**What broke / what I learned**: the unavoidable window is between "side effect done" and "cursor committed". If the process dies there the step re-runs: **at-least-once**. The risky actions are the ones where that matters most, so pass an idempotency key to the downstream system using `approval_id`.

**Costs**: no LLM spend. Slack's free tier supports interactive messages; each approval is one message plus one callback.

**Scope**: the Slack transport is injected (`make_notifier(post)`), and callback verification follows Slack's documented v0 signing scheme. The hash chain is tamper-evident; for stronger guarantees anchor the head hash in an external log sink. Approver identity is the Slack user id inside a signed payload.

## Run
```
pip install -r requirements.txt && python -m pytest -q
```

## Evidence

- CI runs on every push and pull request on Python 3.11 and 3.12 (lint, format check, tests); the full test log is attached to each run. Status: the badge at the top of this page.
- [Recorded local run](docs/proof/test-run.txt) with the environment header: 8 passed in 1.36s.

<a href="https://github.com/Gaikarak"><img src="https://raw.githubusercontent.com/Gaikarak/relapse/main/docs/images/signature.svg" alt="Designed and developed by Ak" width="260"></a>
