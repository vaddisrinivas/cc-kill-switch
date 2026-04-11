# Integrations

kill-switch reads from and writes to four other tools in the Claude Code ecosystem.

## cc-retrospect (cc-sentinel)

**Direction**: cc-retrospect triggers kill-switch on budget alerts.

cc-retrospect's Stop hook runs on every session end. It computes `today_cost` from session JSONL files, checks budget tiers, and fires custom scripts when thresholds are crossed.

**How it's wired** (`~/.cc-retrospect/config.env`):
```
SCRIPTS__ON_BUDGET_ALERT=["notify:$CC_DAILY_COST spent today (tier: $CC_BUDGET_TIER)","python3 /Users/srinivasvaddi/Projects/cc-kill-switch/kill_switch.py kill --reason 'Budget $CC_DAILY_COST ($CC_BUDGET_TIER)'"]
```

cc-retrospect passes these env vars to the script:
- `CC_DAILY_COST` — today's total spend (e.g. `"73.81"`)
- `CC_BUDGET_TIER` — which tier was crossed (`"warning"`, `"critical"`, `"severe"`)
- `CC_THRESHOLD` — the tier's dollar threshold (e.g. `"75.00"`)
- `CC_PROJECT` — project name of the session that triggered it

Budget tiers are configured in cc-retrospect:
```
BUDGET__WARNING__THRESHOLD=75.0
BUDGET__CRITICAL__THRESHOLD=200.0
BUDGET__SEVERE__THRESHOLD=400.0
```

**What kill-switch reads from cc-retrospect**:
- `~/.cc-retrospect/state.json` → `today_cost`, `today_date`, `projects` (per-project costs)
- Used by `check` and `status` commands

**Why both cc-retrospect AND launchd?**

cc-retrospect fires on session *stop*. If a session is running and burning credits, cc-retrospect won't know until it ends. launchd's `check` polls every 30 seconds regardless, catching runaway sessions in real-time via cc-budget's `state.json`. They complement each other:
- launchd → catches active sessions (reads rate limit %)
- cc-retrospect → catches completed sessions (computes dollar cost)

## cc-budget

**Direction**: kill-switch reads cc-budget state.

cc-budget is a UserPromptSubmit hook that tracks the 5-hour and 7-day rate limit windows. After every prompt, it writes:

`~/.claude/cc-budget/state.json`:
```json
{
  "rate_limits": {
    "five_hour": {"pct": 52.0, "resets_at": 1775786400},
    "seven_day": {"pct": 45.2}
  }
}
```

kill-switch's `check` command reads `rate_limits.five_hour.pct` and compares against each user's `threshold_pct`. This is the primary signal for the launchd trigger path — it's updated after every prompt, not just on session stop.

## cc-later

**Direction**: kill-switch controls cc-later.

When kill fires:
1. **Kills in-flight agents** — reads `~/.cc-later/state.json`, finds `repos[*].agents[*].pid`, sends SIGTERM+SIGKILL. These are Claude Code subprocesses that don't appear in `~/.claude/sessions/`.
2. **Pauses dispatch** — writes `DISPATCH_ENABLED=false` to `~/.cc-later/config.env`. This prevents cc-later's Stop hook (which fires when sessions die) from immediately spawning new agents.

When resume fires:
1. **Re-enables dispatch** — writes `DISPATCH_ENABLED=true` back to cc-later config.

cc-later's own budget gate (`LIMITS_BACKOFF_AT_PCT`) still applies independently. kill-switch is a harder stop — it kills running agents, not just prevents new dispatch.

## cc-manager

**Direction**: cc-manager installs kill-switch.

kill-switch is registered in cc-manager's tool registry (`registry/tools.json`). Running `ccm install kill-switch` wires the prompt-blocking hook into `~/.claude/settings.json` for `UserPromptSubmit` and `PreToolUse` events.

The registry entry specifies:
- `detect.command`: `python3 ~/Projects/cc-kill-switch/kill_switch.py status`
- `integration.type`: `hook`
- Hook events: `UserPromptSubmit`, `PreToolUse`
- Hook command: `bash ~/Projects/cc-kill-switch/hooks/kill-switch-hook.sh`

## Data flow summary

```
~/.claude/cc-budget/state.json ──── five_hour_pct ──────┐
                                                         │
~/.cc-retrospect/state.json ─────── today_cost ──────────┤
                                                         ▼
                                                   kill_switch.py check
                                                         │
                    ┌────────────────────────────────────┬┘
                    ▼                                    ▼
          ~/.kill-switch/state.json            ~/.cc-later/config.env
          (hook reads → blocks prompts)       (DISPATCH_ENABLED=false)
                                                         │
                                                         ▼
                                              ~/.cc-later/state.json
                                              (in-flight agent PIDs killed)
```
