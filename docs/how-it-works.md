# How it works

## The kill sequence

When kill-switch fires (via `check`, `kill`, or remote webhook), five things happen in order:

**1. State file written** (`~/.kill-switch/state.json`)

```json
{"active": true, "reason": "5h window 52.0% >= 50% limit", "activated_by": "launchd/srinivasvaddi", ...}
```

This is written atomically (tmp file + rename) before anything else. The Claude Code hook reads this file on every prompt — so new prompts are blocked within milliseconds, before any process is actually killed.

**2. Claude sessions killed**

Reads `~/.claude/sessions/*.json` for PIDs of all active sessions. Each file contains:
```json
{"pid": 42132, "sessionId": "1ada...", "cwd": "/Users/...", "kind": "interactive", "entrypoint": "claude-desktop"}
```

SIGTERM is sent first (lets Claude Code run its SessionStop hooks — cc-retrospect saves session cost data, cc-budget takes a final snapshot). After a 5-second grace period, SIGKILL finishes any survivors. `--force` skips the grace period.

**3. cc-later agents killed**

Reads `~/.cc-later/state.json` for in-flight agent PIDs:
```json
{"repos": {"path": {"agents": [{"pid": 12345, "section_name": "task-1", ...}]}}}
```

Same SIGTERM → wait → SIGKILL sequence. These are Claude Code subprocesses spawned by cc-later's Stop hook dispatcher — they don't appear in `~/.claude/sessions/` so they need separate handling.

**4. cc-later dispatch paused**

Flips `DISPATCH_ENABLED=false` in `~/.cc-later/config.env`. Without this, cc-later's Stop hook (which fires when sessions die in step 2) would immediately try to dispatch new agents into the dead window.

**5. Claude Helper processes swept**

`pgrep -f "Claude Helper"` catches any remaining Electron renderer processes from the Desktop app that weren't covered by the session PID files.

## The hook mechanism

`hooks/kill-switch-hook.sh` is registered in `~/.claude/settings.json` for two events:
- `UserPromptSubmit` — fires before every user prompt
- `PreToolUse` — fires before every tool call

The hook reads `~/.kill-switch/state.json` and returns exit code 2 (Claude Code's "block" protocol) if:
- `active` is `true`
- `override_active` is `false` (or missing)
- `auto_resume_at` hasn't passed yet

The hook reads a file, not HTTP. Reasons:
- Claude Code hooks have a 2-second timeout. File read is microseconds.
- Works even if the `serve` process is down.
- Works even if the daemon crashed after writing state.

## The check loop

`kill_switch.py check` is the primary enforcement mechanism. launchd runs it every 30 seconds.

Each check:

1. **If kill switch is active**: check auto-resume.
   - `auto_resume_at` passed? Read credit snapshot.
   - Still breached? Extend timer by `resume_minutes`. Log `resume_deferred`.
   - Within limits? Call `resume()`. Log `auto_resumed`.
   - Override expired? Clear it.

2. **If kill switch is inactive**: check all user thresholds.
   - For each user in config, resolve their limits (per-user or defaults).
   - Read `~/.claude/cc-budget/state.json` → `rate_limits.five_hour.pct`
   - Read `~/.cc-retrospect/state.json` → `today_cost`
   - If `five_hour_pct >= threshold_pct` or `today_cost >= daily_cost_limit` → kill.
   - Uses the most restrictive user's limit as trigger.

3. **If nothing breached**: exit silently.

## Auto-resume

Auto-resume is conditional. When the timer expires, `check` re-reads the credit snapshot. If the 5h window has reset or daily cost is below limits, it resumes. If still breached (window hasn't reset yet), it extends the timer by another `resume_minutes` and logs why.

This prevents the cycle of: resume → new session starts → immediately breaches again → kill → resume → ...

Setting `resume_minutes: 0` in config disables auto-resume entirely. Sessions stay blocked until someone calls `resume` manually.

## Override

`override --token TOKEN --duration 30` sets `override_active: true` and `override_until` in state.json. The hook sees this and allows prompts through even though `active` is still `true`.

After the duration expires, the next `check` run clears the override. The kill switch is still active underneath, so prompts are blocked again.

Overrides don't re-enable cc-later dispatch. They're for "I need to finish this one thing" — not for general use.

## State file format

`~/.kill-switch/state.json`:
```json
{
  "active": true,
  "activated_at": "2026-04-10T12:30:00+00:00",
  "activated_by": "launchd/srinivasvaddi",
  "reason": "5h window 52.0% >= 50% limit",
  "auto_resume_at": "2026-04-10T13:30:00+00:00",
  "override_active": false,
  "override_until": null,
  "credit_snapshot": {
    "today_cost": 73.81,
    "five_hour_pct": 52.0,
    "seven_day_pct": 45.2
  },
  "ts": "2026-04-10T12:30:00+00:00"
}
```

## Log format

`~/.kill-switch/log.jsonl` — one JSON object per line, append-only:
```
{"ts":"2026-04-10T12:30:00+00:00","event":"kill","user":"srinivasvaddi","reason":"5h window 52.0% >= 50%","session_pids":[42132,43959],"later_pids":[],"resume_in":60,"today_cost":73.81,"five_hour_pct":52.0}
{"ts":"2026-04-10T13:30:00+00:00","event":"resume","user":"srinivasvaddi","reason":"auto-resume: within limits","triggered_by":"launchd","was_since":"2026-04-10T12:30:00+00:00"}
```

Query with grep/jq:
```bash
# All kills today
grep '"event":"kill"' ~/.kill-switch/log.jsonl

# Last 5 events
tail -5 ~/.kill-switch/log.jsonl | python3 -m json.tool
```
