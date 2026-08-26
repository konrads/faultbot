# Trying it out

A full local run: a Slack app, mock Prometheus and Splunk holding a seeded
incident, and an alert message to start it.

Everything is optional except Slack: without Splunk and Prometheus the tools
fail loudly and the agent reports UNKNOWN rather than guessing.

---

## 1. Slack

**Create the app.** <https://api.slack.com/apps> → **Create New App** → **From
an app manifest**, and paste
[`demo/slack-app-manifest.yaml`](demo/slack-app-manifest.yaml). That sets
Socket Mode, the scopes and the event subscriptions in one go.

| Scope              | Why                                      |
|--------------------|------------------------------------------|
| `channels:history` | read the thread, for follow-up context   |
| `groups:history`   | the same in private channels             |
| `chat:write`       | post its message and edit it as it works |
| `users:read`       | learn its own id, so it ignores itself   |

**Get the two tokens.** They are different things and both are needed.

* **Bot token** (`xoxb-…`) — *OAuth & Permissions* → *Install to Workspace*,
  which authenticates the outgoing Web API calls.
* **App-level token** (`xapp-…`) — *Basic Information* → *App-Level Tokens* →
  *Generate*, scope `connections:write`, which opens the WebSocket.

**Invite it.** In the channel you want to use: `/invite @faultbot`, since a bot
only receives events for channels it is in.

---

## 2. Observability

```bash
python3 demo/mock_prometheus.py &      # :9090
python3 demo/mock_splunk.py &          # :8089, TLS with a throwaway cert
```

Both serve two scenarios at once, described in
[demo/README.md](demo/README.md), and print each alert time on startup. They
also serve routine traffic for the baseline windows, so the new errors score
~0.9 and everything else 0.

Check it:

```bash
cp demo/services.toml services.toml
SPLUNK_URL=https://localhost:8089 SPLUNK_TOKEN=demo SPLUNK_VERIFY_SSL=0 python3 -c "
import asyncio, sys; sys.path.insert(0, 'demo')
from scenarios import pool_exhaustion
from faultbot.tools.server import logs
print(asyncio.run(logs.handler({'service': 'rpc-gateway',
      'at': pool_exhaustion.ALERT.isoformat(), 'minutes': 120}))['content'][0]['text'])"
```

---

## 3. Run the bot

```bash
pip install -e .                        # if you have not already
cp demo/services.toml services.toml     # the demo topology

export SLACK_BOT_TOKEN=xoxb-... SLACK_APP_TOKEN=xapp-...
export ANTHROPIC_API_KEY=sk-...          # or an `ant auth login` profile

export PROMETHEUS_URL=http://localhost:9090
export SPLUNK_URL=https://localhost:8089 SPLUNK_VERIFY_SSL=0
export SPLUNK_TOKEN=demo                 # mocks; for real Splunk use the
                                         # API token, not the HEC one

export DEPLOYMENTS_REPO=.                # this repository is the deploy record

faultbot
```

Everything else has a default — see the environment table in
[README.md](README.md#environment). Run from the repository root:
`services.toml` is read from the working directory, and a missing prompt file
stops startup.

Startup logs `connected as U…` once the socket is up.

---

## 4. The alert message

One hard requirement: **it must tag the bot.** Post either of these verbatim:

```
<@faultbot> [FIRING] block-ingestor has stopped ingesting blocks — 2026-08-24T14:04:00+00:00
```

```
<@faultbot> [FIRING] rpc-gateway upstream timeouts elevated — 2026-08-27T09:20:00+00:00
```

| Part             | Required | What it does                             |
|------------------|----------|------------------------------------------|
| `<@bot>` mention | **yes**  | The only trigger                         |
| A service name   | no       | Decides what gets staged and swept       |
| A time           | no       | Centres the window every tool query uses |
| Symptom text     | no       | Read by the agent, parsed by nothing     |

* **The service name** is matched against `services.toml`; without one, every
  repo is staged and the agent works the service out itself.
* **The time** may be `2026-08-23T14:04:00Z`, `14:04Z` or `14:04 UTC`, and
  without one the time the message was posted is used. A bare time is dated
  from the posting day and assumed to be just before it, so `23:50Z` posted at
  `00:05` means yesterday.
* Tag whoever else you like — other mentions are ignored.

The timestamps above are not optional: the scenarios are pinned to fixed
dates, so a bare `14:04Z` would be read as today and the mocks would return
nothing.

Each alerts on the service that noticed rather than the one at fault: the
first should land on rpc-gateway's deploy, the second on solana-node with the
cause UNKNOWN and a confidence capped below the top band.

**What happens next.**

1. The bot replies in a thread on your message within a second.
2. That one message is edited as it works: the parsed window, then a line per
   tool call (`logs: rpc-gateway`, `deploys: rpc-gateway`, `grep: pool exhausted`).
3. It is replaced by the diagnosis when done.

**Following up.** Reply in that thread, tagging the bot again:

```
<@faultbot> why not the parser?
```

It re-reads the whole thread, so a terse question still carries the
conversation, and untagged replies are ignored.

---

## 5. Deployments

`DEPLOYMENTS_REPO=.` in step 3 makes this repository the deploy record.
`deployments.toml` at the root names which commit of `demo/rpc-gateway/` was
running. Its history holds the 14:00 release and the 15:30 rollback, so the bot
stages the source at the commit that was live when the alert fired, not the
rolled-back one at HEAD. The `node_lag` alert, three days later, stages the
good commit and finds no release in its window.

Without it the demo still runs; you lose deploy correlation and the agent
reads the branch tip, which `FAULTBOT-SOURCES.md` says out loud.
