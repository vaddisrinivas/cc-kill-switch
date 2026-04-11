# Launchd

The primary enforcement mechanism. Two launchd plists keep kill-switch running outside Claude Code.

## Install

```bash
python3 kill_switch.py install-launchd --interval 30
```

This generates and loads two plists:

### com.kill-switch.check

Runs `python3 kill_switch.py check` every N seconds (default 30).

What `check` does on each run:
- If inactive: reads cc-budget + cc-retrospect state, checks all user thresholds, kills if breached
- If active: checks auto-resume timer, resumes if timer expired and within limits, extends if still breached
- If override active: checks override expiry, clears if expired

### com.kill-switch.serve

Runs `python3 kill_switch.py serve` as a persistent HTTP server. `KeepAlive: true` — launchd restarts it if it crashes.

## Plist locations

```
~/Library/LaunchAgents/com.kill-switch.check.plist
~/Library/LaunchAgents/com.kill-switch.serve.plist
```

## Logs

```bash
tail -f ~/.kill-switch/launchd.log   # check output
tail -f ~/.kill-switch/serve.log     # serve output
```

## Control

```bash
# Stop check loop
launchctl bootout gui/$(id -u)/com.kill-switch.check

# Restart serve
launchctl kickstart -k gui/$(id -u)/com.kill-switch.serve

# Reload after config change
launchctl bootout gui/$(id -u)/com.kill-switch.check
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.kill-switch.check.plist

# Verify running
launchctl list | grep kill-switch
```

## Change interval

```bash
python3 kill_switch.py install-launchd --interval 15
```

Regenerates and reloads the plist.

## Uninstall

```bash
launchctl bootout gui/$(id -u)/com.kill-switch.check
launchctl bootout gui/$(id -u)/com.kill-switch.serve
rm ~/Library/LaunchAgents/com.kill-switch.*.plist
```

## Why launchd, not a daemon

launchd is macOS-native process management. Advantages over running `kill_switch.py serve` in a terminal:
- Starts at login automatically
- Restarts on crash
- Survives terminal closes
- Visible in `launchctl list`
- Logs to known location

The `check` plist uses `StartInterval` (periodic timer) rather than `KeepAlive` — it runs, checks, exits. No long-lived process for the monitoring path. The `serve` plist uses `KeepAlive` because the HTTP server needs to be always-on for the relay.
