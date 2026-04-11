#!/usr/bin/env bash
# Kill-switch hook for Claude Code (UserPromptSubmit + PreToolUse)
# Reads state file — exits 0 to allow, exits 2 to block.
# The daemon writes this file atomically on every state change.

STATE_FILE="${KILL_SWITCH_STATE:-$HOME/.kill-switch/state.json}"

# No state file = allow (daemon not running or never activated)
if [ ! -f "$STATE_FILE" ]; then
    exit 0
fi

python3 -c "
import json, sys
from datetime import datetime, timezone

try:
    state = json.loads(open('$STATE_FILE').read())

    if not state.get('active'):
        sys.exit(0)

    # Override active = allow
    if state.get('override_active'):
        sys.exit(0)

    # Auto-resume expired = allow (daemon will sync state on next poll)
    auto_resume = state.get('auto_resume_at')
    if auto_resume:
        try:
            resume_time = datetime.fromisoformat(auto_resume)
            if resume_time.tzinfo is None:
                resume_time = resume_time.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) >= resume_time:
                sys.exit(0)
        except ValueError:
            pass

    # Kill switch active — block
    reason = state.get('reason', 'Kill switch active')
    resume_at = state.get('auto_resume_at', 'unknown')
    activated_by = state.get('activated_by', 'unknown')

    output = {
        'decision': 'block',
        'reason': f'[kill-switch] {reason}. Activated by: {activated_by}. Auto-resume at: {resume_at}. Use kill-switch override to bypass.'
    }
    print(json.dumps(output))
    sys.exit(2)
except Exception:
    # On any error, fail open (allow)
    sys.exit(0)
"
exit $?
