# Claude Code hooks

The hook is the last line of defense. Even if a session survives the SIGTERM/SIGKILL sequence, the hook blocks every prompt and tool call until the kill switch is deactivated.

## How it works

`hooks/kill-switch-hook.sh` is registered in `~/.claude/settings.json` under two events:
- **UserPromptSubmit** — fires before every user message is processed
- **PreToolUse** — fires before every tool call (Read, Edit, Bash, etc.)

The hook:
1. Reads `~/.kill-switch/state.json`
2. If `active: true` and no override → exit code 2 (Claude Code "block" protocol)
3. If `active: false` or override active or auto-resume expired → exit code 0 (allow)
4. On any error (file missing, parse failure) → exit code 0 (fail open)

Claude Code shows the block reason to the user:
```
[kill-switch] 5h window 52% >= 50% limit. Activated by: launchd/srinivasvaddi. Auto-resume at: 2026-04-10T13:30:00. Use kill-switch override to bypass.
```

## Install via cc-manager

```bash
ccm install kill-switch
```

This adds the hook entries to settings.json automatically. Restart open Claude Code sessions for changes to take effect.

## Manual install

Add these entries to `~/.claude/settings.json` → `hooks`:

```json
{
  "hooks": {
    "UserPromptSubmit": [
      {
        "matcher": "",
        "hooks": [
          {
            "type": "command",
            "command": "bash /Users/srinivasvaddi/Projects/cc-kill-switch/hooks/kill-switch-hook.sh",
            "timeout": 2000
          }
        ]
      }
    ],
    "PreToolUse": [
      {
        "matcher": "",
        "hooks": [
          {
            "type": "command",
            "command": "bash /Users/srinivasvaddi/Projects/cc-kill-switch/hooks/kill-switch-hook.sh",
            "timeout": 2000
          }
        ]
      }
    ]
  }
}
```

Place the kill-switch entries at index 0 (before cc-budget, cc-retrospect) so they block first.

**Important**: Restart all open Claude Code sessions after modifying settings.json. Hooks are loaded on session start.

## Why file-based, not HTTP

The hook has a 2-second timeout. An HTTP call to localhost adds latency and can fail if the `serve` process is down. A file read is microseconds and works regardless of server state.

The state file is written atomically (write to tmp, rename) by `kill_switch.py` on every state change — same pattern cc-budget uses internally.

## Fail-open design

If `~/.kill-switch/state.json` doesn't exist (kill-switch never activated, or file was deleted), the hook allows everything. This means:
- First run with no config → everything works
- Daemon not running → everything works
- File corruption → everything works (parsed JSON or exit 0)

The hook only blocks when it successfully reads a valid state file with `active: true`.
