#!/usr/bin/env python3
"""
kill-switch: shared Claude account emergency stop.

Zero dependencies. Integrates with cc-retrospect, cc-later, cc-manager.

Commands:
  kill      Kill all Claude sessions + cc-later agents
  resume    Lift kill switch, re-enable cc-later dispatch
  override  Bypass kill switch with token for N minutes
  status    Show state, cost, sessions, cc-later queue
  logs      Tail ~/.kill-switch/log.jsonl
  serve     HTTP server for relay/webhook calls

Triggered by:
  - cc-retrospect on_budget_alert (automatic)
  - CLI (manual)
  - relay webhook (remote/WhatsApp)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time as _time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

# ── Paths ─────────────────────────────────────────────────────────────────────

HOME           = Path.home()
STATE_DIR      = HOME / ".kill-switch"
STATE_FILE     = STATE_DIR / "state.json"
LOG_FILE       = STATE_DIR / "log.jsonl"
CONFIG_FILE    = STATE_DIR / "config.json"
SESSIONS_DIR   = HOME / ".claude" / "sessions"
RETRO_STATE    = HOME / ".cc-retrospect" / "state.json"
RETRO_CONFIG   = HOME / ".cc-retrospect" / "config.env"
LATER_STATE    = HOME / ".cc-later" / "state.json"
LATER_CONFIG   = HOME / ".cc-later" / "config.env"
BUDGET_STATE   = HOME / ".claude" / "cc-budget" / "state.json"

USER = os.environ.get("USER", "unknown")


# ── Config ────────────────────────────────────────────────────────────────────

DEFAULT_CONFIG = {
    "users": {},
    # Per-user example:
    # "users": {
    #   "srinivasvaddi": {
    #     "override_token": "secret",
    #     "threshold_pct": 50,        # kill when 5h window >= this %
    #     "daily_cost_limit": 200,    # kill when today_cost >= $X
    #     "resume_minutes": 60,
    #   }
    # }
    "default_threshold_pct": 50,       # 5h window % limit (null = disabled)
    "default_daily_cost_limit": None,  # $ limit (null = disabled)
    "default_resume_minutes": 60,
    "server_port": 9876,
    "server_secret": "",
    "notify": True,
}

def _get_limits(config: dict, user: str = "") -> dict:
    """Resolve limits for a user: per-user overrides > defaults."""
    ucfg = config.get("users", {}).get(user, {}) if user else {}
    return {
        "threshold_pct": ucfg.get("threshold_pct", config.get("default_threshold_pct")),
        "daily_cost_limit": ucfg.get("daily_cost_limit", config.get("default_daily_cost_limit")),
        "resume_minutes": ucfg.get("resume_minutes", config.get("default_resume_minutes", 60)),
    }

def _load_config() -> dict:
    try:
        c = json.loads(CONFIG_FILE.read_text())
        return {**DEFAULT_CONFIG, **c}
    except (FileNotFoundError, json.JSONDecodeError):
        return dict(DEFAULT_CONFIG)


# ── State helpers ─────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def _read_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {"active": False, "override_active": False}

def _write_state(state: dict):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state["ts"] = _now()
    tmp = STATE_DIR / f".state.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(state, indent=2))
    tmp.rename(STATE_FILE)

def _log(event: str, **data):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    entry = {"ts": _now(), "event": event, "user": USER, **data}
    with LOG_FILE.open("a") as f:
        f.write(json.dumps(entry) + "\n")


# ── Discovery ─────────────────────────────────────────────────────────────────

def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False

def _active_sessions() -> list[dict]:
    """Live Claude sessions from ~/.claude/sessions/*.json."""
    if not SESSIONS_DIR.exists():
        return []
    out = []
    for f in SESSIONS_DIR.glob("*.json"):
        try:
            d = json.loads(f.read_text())
            if _pid_alive(d["pid"]):
                out.append(d)
        except (KeyError, OSError, json.JSONDecodeError):
            pass
    return out

def _cc_later_agents() -> list[dict]:
    """In-flight cc-later agent entries with live PIDs."""
    agents = []
    try:
        st = json.loads(LATER_STATE.read_text())
        for repo in st.get("repos", {}).values():
            for a in repo.get("agents", []):
                if a.get("pid") and _pid_alive(a["pid"]):
                    agents.append(a)
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return agents

def _credit_snapshot() -> dict:
    """Read cost/usage from cc-retrospect + cc-budget state files."""
    snap = {}
    try:
        r = json.loads(RETRO_STATE.read_text())
        snap["today_cost"] = r.get("today_cost")
        snap["today_date"] = r.get("today_date")
        snap["projects"] = {k: v.get("today_cost") for k, v in r.get("projects", {}).items()}
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    try:
        b = json.loads(BUDGET_STATE.read_text())
        rl = b.get("rate_limits", {})
        fh = rl.get("five_hour") or {}
        sd = rl.get("seven_day") or {}
        snap["five_hour_pct"] = fh.get("pct")
        snap["seven_day_pct"] = sd.get("pct")
        snap["resets_at"] = fh.get("resets_at")
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return snap


# ── Process control ───────────────────────────────────────────────────────────

def _kill_pid(pid: int, sig: int):
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass

def _kill_pids(pids: list[int], force: bool = False):
    """SIGTERM, optional grace, SIGKILL."""
    for p in pids:
        _kill_pid(p, signal.SIGTERM)
    if not force and pids:
        _time.sleep(5)
    for p in pids:
        _kill_pid(p, signal.SIGKILL)

def _sweep_helpers():
    """SIGTERM Claude Helper renderer processes."""
    try:
        r = subprocess.run(["pgrep", "-f", "Claude Helper"],
                           capture_output=True, text=True, timeout=3)
        for line in r.stdout.strip().split("\n"):
            if line.strip():
                _kill_pid(int(line.strip()), signal.SIGTERM)
    except Exception:
        pass


# ── cc-later integration ──────────────────────────────────────────────────────

def _cc_later_set_dispatch(enabled: bool):
    """Flip DISPATCH_ENABLED in ~/.cc-later/config.env."""
    if not LATER_CONFIG.exists():
        return
    val = "true" if enabled else "false"
    text = LATER_CONFIG.read_text()
    new, found = [], False
    for line in text.splitlines():
        if line.startswith("DISPATCH_ENABLED="):
            new.append(f"DISPATCH_ENABLED={val}")
            found = True
        else:
            new.append(line)
    if not found:
        new.append(f"DISPATCH_ENABLED={val}")
    LATER_CONFIG.write_text("\n".join(new) + "\n")

def _cc_later_dispatch_enabled() -> bool | None:
    """Read current DISPATCH_ENABLED from cc-later config."""
    try:
        for line in LATER_CONFIG.read_text().splitlines():
            if line.startswith("DISPATCH_ENABLED="):
                return line.split("=", 1)[1].strip().lower() == "true"
    except FileNotFoundError:
        pass
    return None


# ── Notify ────────────────────────────────────────────────────────────────────

def _notify(msg: str):
    try:
        safe = msg.replace('"', '\\"').replace("'", "\\'")
        subprocess.run(
            ["osascript", "-e", f'display notification "{safe}" with title "kill-switch"'],
            timeout=3, capture_output=True,
        )
    except Exception:
        pass


# ── Commands ──────────────────────────────────────────────────────────────────

def cmd_kill(reason: str = "manual", resume_in: int | None = None,
             force: bool = False, triggered_by: str = "") -> dict:
    config = _load_config()
    state = _read_state()

    if state.get("active") and not state.get("override_active"):
        msg = f"Already active since {state.get('activated_at', '?')[:19]}"
        print(msg)
        return {"status": "already_active", "message": msg}

    who = triggered_by or USER
    resume_min = resume_in if resume_in is not None else config["default_resume_minutes"]
    now = datetime.now(timezone.utc)
    snap = _credit_snapshot()

    # 1. Activate — hook blocks prompts immediately
    state.update({
        "active": True,
        "activated_at": now.isoformat(timespec="seconds"),
        "activated_by": who,
        "reason": reason,
        "auto_resume_at": (now + timedelta(minutes=resume_min)).isoformat(timespec="seconds") if resume_min > 0 else None,
        "override_active": False,
        "override_until": None,
        "credit_snapshot": snap,
    })
    _write_state(state)

    # 2. Kill Claude sessions
    sessions = _active_sessions()
    s_pids = [s["pid"] for s in sessions]

    # 3. Kill cc-later in-flight agents
    agents = _cc_later_agents()
    a_pids = [a["pid"] for a in agents]

    _kill_pids(s_pids + a_pids, force=force)
    _sweep_helpers()

    # 4. Pause cc-later dispatch
    _cc_later_set_dispatch(False)

    total = len(s_pids) + len(a_pids)
    _log("kill", reason=reason, triggered_by=who,
         session_pids=s_pids, later_pids=a_pids,
         resume_in=resume_min, **snap)

    msg = f"Killed {len(s_pids)} session(s) + {len(a_pids)} agent(s). {reason}"
    if resume_min > 0:
        msg += f" Resume in {resume_min}m."
    if config.get("notify"):
        _notify(msg)
    print(msg)
    return {"status": "killed", "sessions": len(s_pids), "agents": len(a_pids)}


def cmd_resume(reason: str = "manual", triggered_by: str = "") -> dict:
    state = _read_state()
    if not state.get("active"):
        print("Not active.")
        return {"status": "not_active"}

    who = triggered_by or USER
    was_since = state.get("activated_at", "")
    state.update({
        "active": False,
        "auto_resume_at": None,
        "override_active": False,
        "override_until": None,
        "resumed_at": _now(),
        "resumed_by": who,
        "resume_reason": reason,
    })
    _write_state(state)
    _cc_later_set_dispatch(True)
    _log("resume", reason=reason, triggered_by=who, was_since=was_since)
    if _load_config().get("notify"):
        _notify("Kill switch off.")
    print(f"Resumed. Was active since {was_since[:19]}.")
    return {"status": "resumed", "was_since": was_since}


def cmd_override(token: str, duration: int = 30, triggered_by: str = "") -> dict:
    config = _load_config()
    who = triggered_by or USER

    # Validate token against config
    user_cfg = config.get("users", {}).get(who, {})
    expected = user_cfg.get("override_token") or config.get("server_secret")
    if expected and token != expected:
        print("Invalid token.", file=sys.stderr)
        return {"status": "denied"}

    state = _read_state()
    until = datetime.now(timezone.utc) + timedelta(minutes=duration)
    state.update({
        "override_active": True,
        "override_by": who,
        "override_until": until.isoformat(timespec="seconds"),
    })
    _write_state(state)
    _log("override", triggered_by=who, duration=duration, until=until.isoformat())
    print(f"Override until {until.strftime('%H:%M')} UTC ({duration}m).")
    return {"status": "override_active", "until": until.isoformat()}


def cmd_status() -> dict:
    state = _read_state()
    snap = _credit_snapshot()
    sessions = _active_sessions()
    agents = _cc_later_agents()
    dispatch = _cc_later_dispatch_enabled()

    active = state.get("active", False)
    override = state.get("override_active", False)

    # Display
    flag = "ACTIVE" if active else "inactive"
    if override:
        flag += f" [override until {state.get('override_until', '?')[:16]}]"
    print(f"Kill switch:  {flag}")
    if active:
        print(f"  by:         {state.get('activated_by', '?')}")
        print(f"  reason:     {state.get('reason', '?')}")
        ar = state.get("auto_resume_at")
        if ar:
            print(f"  resume at:  {ar[:19]}")

    cost = snap.get("today_cost")
    pct5 = snap.get("five_hour_pct")
    print(f"\nToday cost:   {'$' + f'{cost:.2f}' if cost is not None else 'N/A'}")
    print(f"5h window:    {f'{pct5:.1f}%' if pct5 is not None else 'N/A'}")
    if snap.get("resets_at"):
        r = snap["resets_at"]
        if isinstance(r, (int, float)):
            r = datetime.fromtimestamp(r, tz=timezone.utc).strftime("%H:%M UTC")
        print(f"  resets:     {r}")

    print(f"\nSessions:     {len(sessions)} active")
    for s in sessions:
        cwd = s.get("cwd", "").replace(str(HOME), "~")
        print(f"  PID {s['pid']:>6}  {cwd}")

    print(f"cc-later:     {len(agents)} in-flight  |  dispatch={'on' if dispatch else 'off' if dispatch is not None else '?'}")
    for a in agents:
        print(f"  PID {a['pid']:>6}  {a.get('section_name', '?')}")

    if snap.get("projects"):
        print("\nPer-project:")
        for proj, cost_val in sorted(snap["projects"].items(), key=lambda x: -(x[1] or 0)):
            if cost_val and cost_val > 0:
                short = proj.replace("-Users-srinivasvaddi-Projects-", "")
                print(f"  ${cost_val:>8.2f}  {short}")

    return {"state": state, "credits": snap, "sessions": len(sessions), "agents": len(agents)}


def cmd_check(user: str = "") -> dict:
    """Check thresholds, kill if breached. Primary mechanism via launchd."""
    config = _load_config()
    state = _read_state()

    # Already active — check auto-resume
    if state.get("active"):
        ar = state.get("auto_resume_at")
        if ar:
            try:
                resume_time = datetime.fromisoformat(ar)
                if resume_time.tzinfo is None:
                    resume_time = resume_time.replace(tzinfo=timezone.utc)
                if datetime.now(timezone.utc) >= resume_time:
                    # Check if still breached before resuming
                    snap = _credit_snapshot()
                    limits = _get_limits(config, state.get("activated_by", ""))
                    still_breached = _is_breached(snap, limits)
                    if not still_breached:
                        cmd_resume(reason="auto-resume: within limits", triggered_by="launchd")
                        return {"status": "auto_resumed"}
                    else:
                        # Extend timer
                        new_resume = datetime.now(timezone.utc) + timedelta(
                            minutes=limits["resume_minutes"])
                        state["auto_resume_at"] = new_resume.isoformat(timespec="seconds")
                        _write_state(state)
                        _log("resume_deferred", reason="still breached")
                        return {"status": "resume_deferred"}
            except (ValueError, TypeError):
                pass
        # Override expiry check
        if state.get("override_active") and state.get("override_until"):
            try:
                ot = datetime.fromisoformat(state["override_until"])
                if ot.tzinfo is None:
                    ot = ot.replace(tzinfo=timezone.utc)
                if datetime.now(timezone.utc) >= ot:
                    state["override_active"] = False
                    state["override_until"] = None
                    _write_state(state)
                    _log("override_expired")
            except (ValueError, TypeError):
                pass
        return {"status": "active", "reason": state.get("reason", "")}

    # Not active — check if we should kill
    snap = _credit_snapshot()
    who = user or USER

    # Check all configured users, fire on any breach
    users_to_check = config.get("users", {})
    if not users_to_check:
        users_to_check = {who: {}}  # check defaults

    for uname, _ in users_to_check.items():
        limits = _get_limits(config, uname)
        breach = _check_breach(snap, limits)
        if breach:
            cmd_kill(reason=breach, resume_in=limits["resume_minutes"],
                     triggered_by=f"launchd/{uname}")
            return {"status": "killed", "reason": breach, "user": uname}

    return {"status": "ok"}


def _is_breached(snap: dict, limits: dict) -> bool:
    return bool(_check_breach(snap, limits))


def _check_breach(snap: dict, limits: dict) -> str:
    """Return breach reason string, or empty if within limits."""
    pct = snap.get("five_hour_pct")
    cost = snap.get("today_cost")
    threshold_pct = limits.get("threshold_pct")
    cost_limit = limits.get("daily_cost_limit")

    if threshold_pct is not None and pct is not None and pct >= threshold_pct:
        return f"5h window {pct:.1f}% >= {threshold_pct}% limit"
    if cost_limit is not None and cost is not None and cost >= cost_limit:
        return f"daily cost ${cost:.2f} >= ${cost_limit:.2f} limit"
    return ""


def cmd_logs(n: int = 20, event_filter: str = ""):
    if not LOG_FILE.exists():
        print("No logs.")
        return
    lines = LOG_FILE.read_text().strip().split("\n")
    if event_filter:
        lines = [l for l in lines if f'"event": "{event_filter}"' in l]
    for line in lines[-n:]:
        try:
            e = json.loads(line)
            ts = e.get("ts", "")[:19]
            ev = e.get("event", "?")
            by = e.get("triggered_by", e.get("user", "?"))
            reason = e.get("reason", "")
            extra = ""
            if ev == "kill":
                sp = e.get("session_pids", [])
                ap = e.get("later_pids", [])
                extra = f" [{len(sp)}s+{len(ap)}a]"
            if e.get("today_cost"):
                extra += f" ${e['today_cost']:.0f}"
            print(f"{ts}  {ev:<12s}  {by:<15s}  {reason}{extra}")
        except json.JSONDecodeError:
            pass


# ── HTTP server ───────────────────────────────────────────────────────────────

class _Handler(BaseHTTPRequestHandler):
    secret: str = ""

    def log_message(self, *_): pass

    def _auth(self) -> bool:
        return (not self.secret) or self.headers.get("X-Secret-Key") == self.secret

    def _send(self, code: int, data: dict):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(n)) if n else {}

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"ok": True, "active": _read_state().get("active", False)})
        if not self._auth():
            return self._send(401, {"error": "unauthorized"})
        if self.path == "/status":
            return self._send(200, cmd_status())
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._auth():
            return self._send(401, {"error": "unauthorized"})
        b = self._body()
        if self.path == "/kill":
            r = cmd_kill(b.get("reason", "remote"), b.get("resume_in"),
                         b.get("force", False), b.get("user", "remote"))
            return self._send(200, r)
        if self.path == "/resume":
            r = cmd_resume(b.get("reason", "remote"), b.get("user", "remote"))
            return self._send(200, r)
        if self.path == "/override":
            r = cmd_override(b.get("token", ""), b.get("duration", 30), b.get("user", ""))
            return self._send(200, r)
        self._send(404, {"error": "not found"})


def cmd_serve(port: int = 9876, secret: str = ""):
    _Handler.secret = secret
    srv = HTTPServer(("0.0.0.0", port), _Handler)
    _log("serve_start", port=port)
    print(f"kill-switch serving on 0.0.0.0:{port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


# ── Launchd install ───────────────────────────────────────────────────────────

PLIST_TEMPLATE = """\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" \
"http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.kill-switch.check</string>
    <key>ProgramArguments</key>
    <array>
        <string>{python}</string>
        <string>{script}</string>
        <string>check</string>
    </array>
    <key>StartInterval</key>
    <integer>{interval}</integer>
    <key>RunAtLoad</key>
    <true/>
    <key>StandardOutPath</key>
    <string>{log_dir}/launchd.log</string>
    <key>StandardErrorPath</key>
    <string>{log_dir}/launchd.log</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/usr/local/bin:/usr/bin:/bin</string>
    </dict>
</dict>
</plist>
"""

SERVE_PLIST = """\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" \
"http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.kill-switch.serve</string>
    <key>ProgramArguments</key>
    <array>
        <string>{python}</string>
        <string>{script}</string>
        <string>serve</string>
        <string>--port</string>
        <string>{port}</string>
        <string>--secret</string>
        <string>{secret}</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>{log_dir}/serve.log</string>
    <key>StandardErrorPath</key>
    <string>{log_dir}/serve.log</string>
</dict>
</plist>
"""


def cmd_install_launchd(interval: int = 30):
    config = _load_config()
    plist_dir = HOME / "Library" / "LaunchAgents"
    plist_dir.mkdir(parents=True, exist_ok=True)
    STATE_DIR.mkdir(parents=True, exist_ok=True)

    python = sys.executable
    script = str(Path(__file__).resolve())
    log_dir = str(STATE_DIR)

    # 1. Check plist (periodic threshold monitor)
    check_path = plist_dir / "com.kill-switch.check.plist"
    check_path.write_text(PLIST_TEMPLATE.format(
        python=python, script=script, interval=interval, log_dir=log_dir))
    print(f"Wrote {check_path} (every {interval}s)")

    # 2. Serve plist (HTTP server for relay)
    serve_path = plist_dir / "com.kill-switch.serve.plist"
    port = config.get("server_port", 9876)
    secret = config.get("server_secret", "")
    serve_path.write_text(SERVE_PLIST.format(
        python=python, script=script, port=port, secret=secret, log_dir=log_dir))
    print(f"Wrote {serve_path} (port {port})")

    # Load both
    for p in [check_path, serve_path]:
        label = p.stem
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"],
                       capture_output=True)  # unload if exists
        subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(p)],
                       capture_output=True)

    print("Loaded. Verify:")
    print(f"  launchctl list | grep kill-switch")
    print(f"  tail -f {log_dir}/launchd.log")


# ── CLI ───────────────────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser(prog="kill-switch",
        description="Emergency stop for shared Claude accounts")
    sub = p.add_subparsers(dest="cmd")

    k = sub.add_parser("kill")
    k.add_argument("--reason", "-r", default="manual")
    k.add_argument("--resume-in", type=int, default=None, metavar="MINS")
    k.add_argument("--force", action="store_true")

    r = sub.add_parser("resume")
    r.add_argument("--reason", "-r", default="manual")

    o = sub.add_parser("override")
    o.add_argument("--token", "-t", required=True)
    o.add_argument("--duration", "-d", type=int, default=30, metavar="MINS")

    sub.add_parser("status")

    ch = sub.add_parser("check", help="Check thresholds, kill if breached (for launchd)")
    ch.add_argument("--user", "-u", default="")

    lg = sub.add_parser("logs")
    lg.add_argument("-n", type=int, default=20)
    lg.add_argument("--type", "-t", dest="event", default="")

    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=_load_config().get("server_port", 9876))
    s.add_argument("--secret", default=os.environ.get("KILL_SWITCH_SECRET",
                                                       _load_config().get("server_secret", "")))

    ld = sub.add_parser("install-launchd", help="Install launchd plist (runs check every Ns)")
    ld.add_argument("--interval", type=int, default=30, help="Check interval in seconds")

    args = p.parse_args()
    if not args.cmd:
        # Default to status
        cmd_status()
        return

    match args.cmd:
        case "kill":     cmd_kill(args.reason, args.resume_in, args.force)
        case "resume":   cmd_resume(args.reason)
        case "override": cmd_override(args.token, args.duration)
        case "status":   cmd_status()
        case "check":    cmd_check(getattr(args, "user", ""))
        case "logs":     cmd_logs(args.n, args.event)
        case "serve":    cmd_serve(args.port, args.secret)
        case "install-launchd": cmd_install_launchd(getattr(args, "interval", 30))


if __name__ == "__main__":
    main()
