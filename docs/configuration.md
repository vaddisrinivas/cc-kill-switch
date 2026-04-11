# Configuration

Config lives at `~/.kill-switch/config.json`. All fields optional — defaults apply for anything missing.

## Full example

```json
{
  "users": {
    "srinivasvaddi": {
      "override_token": "srinivas-secret-123",
      "threshold_pct": 50,
      "daily_cost_limit": 200,
      "resume_minutes": 60
    },
    "friend": {
      "override_token": "friend-secret-456",
      "threshold_pct": 40,
      "daily_cost_limit": 100,
      "resume_minutes": 30
    }
  },
  "default_threshold_pct": 50,
  "default_daily_cost_limit": null,
  "default_resume_minutes": 60,
  "server_port": 9876,
  "server_secret": "your-shared-server-key",
  "notify": true
}
```

## Per-user limits

Each key under `users` is a macOS username (or any identifier — used in logs and override auth).

| Key | Type | Default | What it does |
|-----|------|---------|-------------|
| `threshold_pct` | float | `50` | Kill when cc-budget 5h window >= this %. `null` disables. |
| `daily_cost_limit` | float | `null` | Kill when cc-retrospect today_cost >= $X. `null` disables. |
| `resume_minutes` | int | `60` | Auto-resume after N minutes if within limits. `0` = manual only. |
| `override_token` | string | `""` | Token for `override` command. Falls back to `server_secret`. |

Either threshold can trigger a kill independently. If both are set, whichever is hit first fires.

### Choosing threshold_pct

The 5-hour rate limit window is what Anthropic throttles on. When it hits 100%, you're locked out for the rest of the window.

| Value | Behavior |
|-------|----------|
| `30` | Aggressive. Kills early, maximizes headroom for other users. |
| `50` | Balanced. Each of 2 users gets roughly half the window. |
| `70` | Permissive. Only fires when most of the window is consumed. |
| `null` | Disabled. Only daily_cost_limit applies (if set). |

### Choosing daily_cost_limit

Based on cc-retrospect's `today_cost` field (computed from session JSONL token counts and model pricing). Useful if you want dollar-based limits regardless of rate-limit window state.

## Global defaults

| Key | Default | What it does |
|-----|---------|-------------|
| `default_threshold_pct` | `50` | Used when a user has no per-user `threshold_pct` |
| `default_daily_cost_limit` | `null` | Used when a user has no per-user `daily_cost_limit` |
| `default_resume_minutes` | `60` | Used when a user has no per-user `resume_minutes` |

## Server config

| Key | Default | What it does |
|-----|---------|-------------|
| `server_port` | `9876` | Port for `serve` command and launchd serve plist |
| `server_secret` | `""` | `X-Secret-Key` header for all HTTP endpoints. Empty = no auth. |
| `notify` | `true` | macOS notifications on kill/resume events |

## Environment variables

| Var | Equivalent |
|-----|-----------|
| `KILL_SWITCH_SECRET` | `server_secret` (CLI `--secret` flag) |

## No config at all

Without `~/.kill-switch/config.json`, kill-switch uses defaults: 50% threshold, no cost limit, 60m auto-resume. The `kill` and `resume` commands work regardless. Only `check` uses thresholds.
