# Remote access

The kill switch can be triggered from anywhere — WhatsApp, curl, any HTTP client — through the relay.

## Architecture

```
WhatsApp / curl / Slack
  → HTTPS POST to relay (Fly.io)
  → relay authenticates, maps sender to user
  → relay forwards to local daemon via Tailscale funnel
  → kill_switch.py serve handles the request
```

## Local server

`kill_switch.py serve` runs a stdlib HTTP server. If you ran `install-launchd`, it's already running as `com.kill-switch.serve`.

Endpoints:
- `GET /health` — no auth, returns `{"ok": true, "active": false}`
- `GET /status` — returns state, credits, session count (requires `X-Secret-Key`)
- `POST /kill` — `{"user": "name", "reason": "why"}` (requires `X-Secret-Key`)
- `POST /resume` — `{"user": "name", "reason": "why"}` (requires `X-Secret-Key`)
- `POST /override` — `{"user": "name", "token": "...", "duration": 30}` (requires `X-Secret-Key`)

## Expose via Tailscale funnel

Tailscale funnel gives you a stable HTTPS URL without port forwarding or dynamic DNS.

```bash
tailscale funnel 9876
# → https://your-machine.tail1234.ts.net
```

This URL is stable across reboots. Put it in the relay's `LOCAL_DAEMON_URL` env var.

The `com.kill-switch.serve` launchd plist binds to `0.0.0.0` so Tailscale can reach it.

## Deploy relay to Fly.io

```bash
cd relay
fly launch --name kill-switch-relay --region iad --no-deploy

fly secrets set \
  RELAY_AUTH_TOKEN="strong-random-token" \
  LOCAL_DAEMON_URL="https://your-machine.tail1234.ts.net:9876" \
  LOCAL_SECRET_KEY="your-server-secret" \
  KNOWN_USERS='{"15551234567": "srinivasvaddi", "15559876543": "friend"}'

fly deploy
```

`KNOWN_USERS` maps phone numbers (or any identifier) to usernames from your kill-switch config.

Verify: `curl https://kill-switch-relay.fly.dev/health`

## WhatsApp integration

Point your WhatsApp webhook (Twilio or Meta Business API) at:
```
https://kill-switch-relay.fly.dev/webhook/whatsapp
```

Send these messages to your WhatsApp number:

| Message | Action |
|---------|--------|
| `kill` / `stop` / `halt` | Kill all sessions |
| `resume` / `start` / `go` | Lift kill switch |
| `status` / `check` | Return current state |

The relay maps the sender's phone number to a username via `KNOWN_USERS`.

## Generic webhook

For any integration (Slack, n8n, Zapier, iOS Shortcuts):

```bash
curl -X POST https://kill-switch-relay.fly.dev/webhook/generic \
  -H "Content-Type: application/json" \
  -d '{"action": "kill", "user": "srinivasvaddi", "token": "relay-token", "reason": "remote"}'
```

Actions: `kill`, `resume`, `status`.

## Direct curl to local server

If you're on the same network or Tailscale:

```bash
# Kill
curl -X POST -H "X-Secret-Key: your-key" \
  http://127.0.0.1:9876/kill \
  -d '{"user": "friend", "reason": "too much spend"}'

# Status
curl -H "X-Secret-Key: your-key" http://127.0.0.1:9876/status | python3 -m json.tool
```
