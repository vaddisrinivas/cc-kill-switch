"""
kill-switch cloud relay. Deploy to Fly.io/Railway.
Receives webhooks (WhatsApp, generic HTTP), forwards to local daemon.

Env vars:
  RELAY_AUTH_TOKEN   — auth for relay endpoints
  LOCAL_DAEMON_URL   — e.g. https://machine.tail1234.ts.net:9876
  LOCAL_SECRET_KEY   — daemon's X-Secret-Key
  KNOWN_USERS        — JSON: {"phone": "username", ...}
"""
from __future__ import annotations

import hmac
import json
import os
import time

import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

app = FastAPI(title="kill-switch-relay")

TOKEN  = os.environ.get("RELAY_AUTH_TOKEN", "")
DAEMON = os.environ.get("LOCAL_DAEMON_URL", "")
SECRET = os.environ.get("LOCAL_SECRET_KEY", "")
USERS  = json.loads(os.environ.get("KNOWN_USERS", "{}"))


def _fwd(method: str, path: str, **kw):
    if not DAEMON:
        raise HTTPException(503, "LOCAL_DAEMON_URL not set")
    with httpx.Client(timeout=30) as c:
        r = c.request(method, f"{DAEMON}{path}", headers={"X-Secret-Key": SECRET}, **kw)
        return r.json()


def _check(token: str):
    if not hmac.compare_digest(token, TOKEN):
        raise HTTPException(403, "bad token")


# ── Direct endpoints ──────────────────────────────────────────────────────────

class Req(BaseModel):
    user: str = "remote"
    reason: str = ""
    token: str = ""
    resume_in: int | None = None
    force: bool = False
    duration: int = 30

@app.post("/kill")
def kill(r: Req):
    _check(r.token)
    return _fwd("POST", "/kill", json={"user": r.user, "reason": r.reason or "relay",
                                        "resume_in": r.resume_in, "force": r.force})

@app.post("/resume")
def resume(r: Req):
    _check(r.token)
    return _fwd("POST", "/resume", json={"user": r.user, "reason": r.reason or "relay"})

@app.get("/status")
def status(token: str = ""):
    _check(token)
    return _fwd("GET", "/status")


# ── WhatsApp webhook ──────────────────────────────────────────────────────────

@app.post("/webhook/whatsapp")
async def whatsapp(request: Request):
    body = await request.json()
    phone, msg = _parse_wa(body)
    if not phone or not msg:
        return {"status": "no_message"}
    user = USERS.get(phone)
    if not user:
        return {"status": "unknown_user"}
    cmd = msg.lower().strip()
    if cmd in ("kill", "stop", "halt"):
        return _fwd("POST", "/kill", json={"user": user, "reason": f"WhatsApp from {phone}"})
    if cmd in ("resume", "start", "go"):
        return _fwd("POST", "/resume", json={"user": user, "reason": f"WhatsApp from {phone}"})
    if cmd in ("status", "check"):
        return _fwd("GET", "/status")
    return {"status": "unknown_command", "help": "kill | resume | status"}


# ── Generic webhook ───────────────────────────────────────────────────────────

@app.post("/webhook/generic")
async def generic(request: Request):
    b = await request.json()
    _check(b.get("token", ""))
    action = b.get("action", "status")
    user = b.get("user", "unknown")
    reason = b.get("reason", "webhook")
    if action == "kill":
        return _fwd("POST", "/kill", json={"user": user, "reason": reason})
    if action == "resume":
        return _fwd("POST", "/resume", json={"user": user, "reason": reason})
    if action == "status":
        return _fwd("GET", "/status")
    raise HTTPException(400, f"unknown action: {action}")


@app.get("/health")
def health():
    return {"ok": True, "ts": time.time(), "daemon": bool(DAEMON)}


def _parse_wa(body: dict) -> tuple[str, str]:
    # Twilio
    if "From" in body:
        return body.get("From", "").replace("whatsapp:", "").strip("+"), body.get("Body", "")
    # Meta
    try:
        msg = body["entry"][0]["changes"][0]["value"]["messages"][0]
        return msg["from"], msg.get("text", {}).get("body", "")
    except (KeyError, IndexError):
        return "", ""
