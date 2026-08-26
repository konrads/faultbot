# Trying it out

A full local run: a Slack app talking to the bot, a Prometheus and a Splunk
holding a seeded incident, and an alert message to start it.

Everything is optional except Slack. Without Splunk and Prometheus the bot
still runs — the tools fail loudly and the agent reports UNKNOWN rather than
guessing, worth seeing once on purpose.

---

## 1. Slack

### Create the app

Go to <https://api.slack.com/apps> → **Create New App** → **From an app
manifest**, and paste [`demo/slack-app-manifest.yaml`](demo/slack-app-manifest.yaml).

That sets Socket Mode, the scopes and the event subscriptions in one go. The
scopes:

| Scope              | Why                                      |
|--------------------|------------------------------------------|
| `channels:history` | read the thread, for follow-up context   |
| `groups:history`   | the same in private channels             |
| `chat:write`       | post its message and edit it as it works |
| `users:read`       | learn its own id, so it ignores itself   |

### Get the two tokens

They are different things and both are needed.

* **Bot token** (`xoxb-…`) — *OAuth & Permissions* → *Install to Workspace*.
  Authenticates the outgoing Web API calls the bot makes.
* **App-level token** (`xapp-…`) — *Basic Information* → *App-Level Tokens* →
  *Generate*, scope `connections:write`. Opens the WebSocket.

### Invite it

In the channel you want to use: `/invite @faultbot`. A bot only receives
events for channels it is in.

### How the two directions work

* **Slack → bot**: the bot dials out over a WebSocket and holds it open — no
  public URL, no inbound firewall rule, nothing to TLS terminate. Slack pushes
  events down it; the bot echoes back an envelope id to say "received".
* **Bot → Slack**: ordinary HTTPS calls to the Web API — `chat.postMessage` to
  create its message, `chat.update` to edit it as the investigation moves.

---

## 2. Observability

```bash
python3 demo/mock_prometheus.py &      # :9090
python3 demo/mock_splunk.py &          # :8089, TLS with a throwaway cert
```

Both print each scenario's alert time on startup. They serve two, described in
[demo/README.md](demo/README.md): an rpc-gateway deploy that shrinks its
connection pool, and a solana-node instance that falls behind. Both are served
at once, so either alert can be raised at any time.

The baselines are what make the demo worth anything. The `logs` tool asks for
the alert window **and** the same clock window 1 and 7 days back, scoring each
signature by the difference. The mocks serve routine traffic for the baseline
windows, so the new errors score ~0.9 and everything else 0.

Check it:

```bash
cp demo/services.toml services.toml
SPLUNK_HOST=localhost SPLUNK_TOKEN=demo SPLUNK_VERIFY_SSL=0 python3 -c "
import asyncio, sys; sys.path.insert(0, 'demo')
from scenarios import pool_exhaustion
from faultbot.tools.server import logs
print(asyncio.run(logs.handler({'service': 'rpc-gateway',
      'at': pool_exhaustion.ALERT.isoformat(), 'minutes': 120}))['content'][0]['text'])"
```

## 3. Run the bot

```bash
pip install -e .                        # if you have not already
cp demo/services.toml services.toml     # the demo topology

export SLACK_BOT_TOKEN=xoxb-... SLACK_APP_TOKEN=xapp-...
export ANTHROPIC_API_KEY=sk-...          # or an `ant auth login` profile

export PROMETHEUS_URL=http://localhost:9090
export SPLUNK_HOST=localhost SPLUNK_PORT=8089 SPLUNK_VERIFY_SSL=0
export SPLUNK_TOKEN=demo                 # mocks; for real Splunk use the
                                         # API token, not the HEC one

faultbot
```

Everything else has a default — see the environment table in
[README.md](README.md#environment).

Run it from the repository root: `services.toml` and `ai-prompts/` are read
from the working directory, and a missing prompt file stops startup.

Startup logs `connected as U…` once the socket is up.

---

## 4. The alert message

One hard requirement: **it must tag the bot.** Everything else is a hint that
aims the investigation better.

```
<@faultbot> [FIRING] block-ingestor has stopped ingesting blocks — 2026-08-24T14:04:00+00:00
```

```
<@faultbot> [FIRING] rpc-gateway upstream timeouts elevated — 2026-08-27T09:20:00+00:00
```

Post either verbatim. The scenarios are pinned to fixed dates, so a bare time
like `14:04Z` would be read as today and the mocks would return nothing.

Each alerts on the service that noticed rather than the one at fault: the
first should land on rpc-gateway's deploy, the second on solana-node with the
cause UNKNOWN, and a confidence capped below the top band to match.

| Part             | Required | What it does                             |
|------------------|----------|------------------------------------------|
| `<@bot>` mention | **yes**  | The only trigger                         |
| A service name   | no       | Decides what gets staged and swept       |
| A time           | no       | Centres the window every tool query uses |
| Symptom text     | no       | Read by the agent, parsed by nothing     |

* **The service name** is matched against `services.toml`. Without one,
  every repo is staged and the agent works the service out itself.
* **The time** may be `2026-08-23T14:04:00Z`, `14:04Z` or `14:04 UTC`.
  Without one, the time the message was posted is used.

Tag whoever else you like — other mentions are ignored.

A bare time is dated from the posting day and assumed to be just before it, so
`23:50Z` posted at `00:05` means yesterday.

### What happens next

1. The bot replies in a thread on your message within a second.
2. That one message is edited as it works: the parsed window, then a line per
   tool call (`logs: rpc-gateway`, `deploys: rpc-gateway`, `grep: pool exhausted`).
3. It is replaced by the diagnosis when done.

### Following up

Reply **in that thread**, tagging the bot again:

```
<@faultbot> why not the parser?
```

It re-reads the whole thread, so a terse question still carries the
conversation. Untagged replies are ignored, so the team can talk undisturbed.

---

## 5. Deployments

The deploy record is this repository itself:

```bash
export DEPLOYMENTS_REPO=.
```

`deployments.toml` at the root names which commit of `demo/rpc-gateway/` was
running. Its history holds the 14:00 release and the 15:30 rollback, so the
bot stages the source at the commit that was live when the alert fired — not
the rolled-back one at HEAD. The `node_lag` alert, three days later, stages
the good commit and finds no release in its window.

Without this the demo still runs; you lose deploy correlation and the agent
reads the branch tip, which `FAULTBOT-SOURCES.md` says out loud.
