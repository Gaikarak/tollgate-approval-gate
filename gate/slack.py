"""Slack side: Block Kit message out, signed interaction callback in.
Signature scheme: https://api.slack.com/authentication/verifying-requests-from-slack
v0 = HMAC_SHA256(signing_secret, "v0:{timestamp}:{raw_body}"); reject if >5 min old (replay)."""

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qs


def build_message(req: dict) -> dict:
    return {
        "text": f"Approval needed: {req['action']}",
        "blocks": [
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f":warning: *{req['risk'].upper()} risk action*\n*{req['action']}* — {req['summary']}\nrun `{req['run_id']}`",
                },
            },
            {
                "type": "actions",
                "block_id": req["approval_id"],
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Approve"},
                        "style": "primary",
                        "action_id": "approve",
                        "value": req["approval_id"],
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Reject"},
                        "style": "danger",
                        "action_id": "reject",
                        "value": req["approval_id"],
                    },
                ],
            },
        ],
    }


def make_notifier(post):  # post(dict) is injected: real impl = HTTPS POST to webhook / chat.postMessage
    return lambda req: post(build_message(req))


def verify_signature(
    secret: str, timestamp: str, body: bytes, signature: str, now: float | None = None
) -> bool:
    try:
        if abs((now or time.time()) - float(timestamp)) > 300:
            return False
    except ValueError:
        return False
    mine = (
        "v0="
        + hmac.new(secret.encode(), b"v0:" + timestamp.encode() + b":" + body, hashlib.sha256).hexdigest()
    )
    return hmac.compare_digest(mine, signature)


def handle_interaction(engine, secret, headers: dict, body: bytes, now=None) -> tuple[int, str]:
    if not verify_signature(
        secret, headers.get("X-Slack-Request-Timestamp", ""), body, headers.get("X-Slack-Signature", ""), now
    ):
        return 401, "bad signature"
    payload = json.loads(parse_qs(body.decode())["payload"][0])
    act = payload["actions"][0]
    from .engine import GateError

    try:
        res = engine.decide(act["value"], payload["user"]["id"], act["action_id"] == "approve")
    except GateError as e:
        return 200, f"not applied: {e}"
    return 200, f"recorded: {res}"
