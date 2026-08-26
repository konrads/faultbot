# The demo incidents

Two scenarios, both served at once, so either alert can be raised at any time.
They are days apart on purpose: each `logs` call compares its window against
the same clock window 1 and 7 days back, so one incident must never land in
the other's baselines.

| | pool_exhaustion | node_lag |
|---|---|---|
| Alert | block-ingestor, 2026-08-24 14:04Z | rpc-gateway, 2026-08-27 09:20Z |
| Cause | our code, at a known commit | a service we cannot observe |
| Deploy in the window | yes, and it is the answer | none |
| Right confidence | 0.85-0.95 | 0.60-0.84 |

## 1. pool_exhaustion

**Fault.** An rpc-gateway deploy at 14:00 cut its connection pool from 64 to
8. The pool runs out under normal load and `acquire()` raises immediately
instead of waiting, so requests through the gateway start failing.

**Where it resides.** In `rpc-gateway` — a dependency of the service that
alerted. `block-ingestor` alerts at 14:04 because it stopped ingesting blocks,
but the fault is not in its code.

**How it can be traced.**

1. `metrics` — block-ingestor throughput drops at 14:04; rpc-gateway response
   time rises at 14:02. The dependency broke first.
2. `logs` — block-ingestor logs `503 from rpc-gateway`. rpc-gateway logs
   `pool exhausted`, which appears in neither baseline window, so it is new.
3. `deploys` — rpc-gateway was released at 14:00. block-ingestor was not
   released at all.
4. `Read` and `git diff` against the previous release — `MAX_IDLE` changed
   from 64 to 8, and `acquire()` raises when no connection is free.

**Trap.** The deploy was rolled back at 15:30, so current code shows
`MAX_IDLE = 64` and nothing looks wrong. Only the commit running at 14:04
explains the failure.

## 2. node_lag

**Fault.** One `solana-node` instance falls behind. rpc-gateway federates
several of them, so calls routed to that one time out while the rest answer
normally.

**Where it resides.** In `solana-node` — which has no repo staged and no
metrics, only logs. There is nothing to read that would explain *why* it fell
behind.

**How it can be traced.**

1. `logs` — solana-node reports itself behind at 09:14; rpc-gateway starts
   timing out on one endpoint at 09:18. The order names the suspect.
2. `metrics` — gateway latency rises and throughput sags, but pool saturation
   stays at 0.19. That rules out the other scenario's failure mode.
3. `deploys` — nothing released. A deploy is not the answer here.

**Trap.** rpc-gateway is loudest and is the service that alerted, but it is
the victim. The correct answer names solana-node, says the cause is UNKNOWN
because there is no source to read, and puts "query each node endpoint
separately" in `next_checks`. The node's own logs state the lag, so this is
not guesswork — but nothing explains why, which is what caps it below the top
band in `report.py`.

## Running it

### Once: Slack

You need a workspace you can install apps into. A free personal one avoids
the admin approval a work one usually needs.

1. **Create the app.** <https://api.slack.com/apps> → *Create New App* → *From
   an app manifest* → pick the workspace → paste
   [`slack-app-manifest.yaml`](slack-app-manifest.yaml) → Create. That sets
   the scopes, the message subscriptions and Socket Mode in one go.
2. **Bot token.** *OAuth & Permissions* → *Install to Workspace* → **Allow**.
   The `xoxb-…` token appears on that page once the consent screen redirects
   back. This is `SLACK_BOT_TOKEN`.
3. **App-level token.** *Basic Information* → *App-Level Tokens* → *Generate
   Token and Scopes* → add the scope `connections:write` → Generate. This is
   `SLACK_APP_TOKEN`, shown only once. Enabling Socket Mode may have generated
   one already — check that page before making another.
4. **Add the bot to a channel.** Create one, say `#alerts`, then click the
   channel name → *Integrations* → *Add an App* → **faultbot**. Its *Members*
   tab should then list it.

The two tokens are easy to confuse: `xoxb-` authenticates the calls the bot
makes, `xapp-` opens the socket Slack pushes events down. Both are required.
`/invite @faultbot` also works, but Slack sometimes reads it as inviting a
person to the workspace — the Integrations tab is unambiguous.

### Once: the repository

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
cp demo/services.toml services.toml     # the demo topology
cp .env.template .env                   # then edit .env
```

In `.env`, replace the two `REPLACE-ME` values with the tokens from above.
Everything else is already set for the demo. `.env` is gitignored.

### Every run

From the repository root, start the two mocks — each in its own terminal, or
backgrounded as here. They print the alert time and what they serve, and
`pkill -f mock_` stops them. The Splunk one needs `openssl` on PATH for the
throwaway certificate it generates on first run.

```bash
.venv/bin/python demo/mock_prometheus.py &     # :9090
.venv/bin/python demo/mock_splunk.py &         # :8089, TLS, self-signed
```

Check they are serving before going further. The gateway breaks at 14:02, so
both should show it:

```bash
curl -s "localhost:9090/api/v1/query_range?query=gateway_requests_rate\
&start=1787580000&end=1787580300&step=1m"

curl -sk -X POST https://localhost:8089/services/search/jobs/export \
  --data-urlencode "search=search index=infra sourcetype=k8s:rpc-gateway" \
  --data-urlencode "earliest_time=2026-08-24T14:02:00Z" \
  --data-urlencode "latest_time=2026-08-24T14:03:00Z"
```

Expect `4200` before 14:02 and `620` after, and `connection pool exhausted`
among the log lines. Splunk needs `-k` for the self-signed certificate, and
`--data-urlencode` rather than `-d` or the `+` in the timezone offset decodes
as a space.

Then the bot, in its own terminal and still from the repository root —
`services.toml` and `ai-prompts/` are read from the working directory:

```bash
source .venv/bin/activate
source .env

faultbot
```

It is up when it logs `connected as U… (B…)`. `invalid_auth` means the bot
token is wrong; hanging with no such line means the app token is.

Post either of these in a channel the bot is in, verbatim:

```
@faultbot [FIRING] block-ingestor has stopped ingesting blocks — 2026-08-24T14:04:00+00:00
```

```
@faultbot [FIRING] rpc-gateway upstream timeouts elevated — 2026-08-27T09:20:00+00:00
```

The timestamps are not optional: the scenarios are pinned to fixed dates, so a
bare `14:04Z` would be read as today and the mocks would return nothing.

Each alerts on the service that noticed, not the one at fault — finding the
cause somewhere else is the point of both. Raise them in either order, or
both, in separate threads.

## What runs

Only the two observability backends are mocked. Slack, git, the agent and
every guardrail are the real thing.

```mermaid
sequenceDiagram
    actor Human
    participant Slack
    participant Bot as faultbot
    participant Git as git fixtures
    participant Obs as mock Splunk / Prometheus
    participant Claude

    Human->>Slack: alert naming block-ingestor, tagging the bot
    Slack->>Bot: message event
    Bot->>Bot: parse service, time, window
    Bot->>Git: read deployments.toml as of 14:04
    Git-->>Bot: rpc-gateway at the faulty commit
    Bot->>Git: worktree per service at that commit
    Bot->>Slack: post "investigating"
    Bot->>Claude: alert, window, staged tree

    Claude->>Bot: metrics(block-ingestor), metrics(rpc-gateway)
    Bot->>Obs: range queries
    Obs-->>Bot: series
    Bot-->>Claude: broke 14:02 vs 14:04 — the dependency first
    Claude->>Bot: logs(rpc-gateway)
    Bot->>Obs: alert window + two baseline windows
    Obs-->>Bot: log lines
    Bot-->>Claude: "pool exhausted", scored novel
    Claude->>Bot: deploys(rpc-gateway)
    Bot->>Git: history of deployments.toml
    Git-->>Bot: released 14:00, and the commit before
    Bot-->>Claude: the deploy and its predecessor
    Claude->>Claude: Read + git diff in the staged tree
    Claude-->>Bot: JSON findings

    Bot->>Bot: verify code refs, cap confidence
    Bot->>Slack: replace with the diagnosis
```

## How it is assembled

**Fixture source.** `demo/rpc-gateway/pool.py` — a connection pool whose
`acquire()` raises when nothing is free. Committed twice, `MAX_IDLE = 64` then
`MAX_IDLE = 8`. The deployment record points at those two commits, so they
must not be rebased or amended.

**`deployments.toml`.** At the repository root, which `DEPLOYMENTS_REPO` points
at (`.`). Committed at 14:00 naming the faulty commit, again at 15:30 naming
the good one. Those commit dates are the release times, and the history of
that one file is the deploy record `deploys` reads.

The history reads:

    15:30  roll back rpc-gateway to 28cfe45
    14:00  deploy rpc-gateway 8c047d8 (idle pool 8)
    13:55  rpc-gateway: reduce idle pool to 8 to cut memory
    08:00  rpc-gateway: connection pool

**A fixed incident time.** Commit timestamps cannot be relative, so
`scenarios/pool_exhaustion.py` pins its incident to a date matching the
fixture commits, and the alert message carries it. The demo is reproducible
rather than dependent on when it is run. `node_lag` sits three days later, so
its deploy lookback reaches back past the rollback into quiet history and its
worktree is staged at the good commit.

**Two onset times.** rpc-gateway breaks two minutes before block-ingestor, in
both metrics and logs. Without that gap there is no ordering, and no way to
tell cause from the service downstream of it.

**Victim log lines.** The block-ingestor sourcetype carries `503 from
rpc-gateway`, so the alerting service shows a symptom while the dependency
shows the cause.

**No fixtures for node_lag.** solana-node is in `services.toml` with no repo
and no metrics, put there so the agent meets a service it cannot observe. That
is the whole of the second scenario's setup — one module, no commits.

**The expected answer.** Each scenario's `EXPECTED` records the service and
file to cite, the cause, the deploy to blame, the justified confidence band,
and what it should *not* blame — so a run can be judged rather than read.
