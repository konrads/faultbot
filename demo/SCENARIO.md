# The demo incident

**Fault.** An rpc-gateway deploy at 14:00 reduced its connection pool from 64
to 8. The pool runs out under normal load, and `acquire()` raises an error
immediately instead of waiting, so requests through the gateway start failing.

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

**Trap.** The deploy was rolled back at 15:30, so the current code shows
`MAX_IDLE = 64` and nothing looks wrong. Only the commit that was running at
14:04, the moment of the alert, explains the failure.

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

**Fixture source.** A service directory holding the faulty code — a connection
pool whose `acquire()` raises when nothing is free. Committed twice:
`MAX_IDLE = 64`, then `MAX_IDLE = 8`. Those two commits of this repository are
what the deployment record points at, so they must not be rebased or amended.

**`deployments.toml`.** Lives in this repository, which `DEPLOYMENTS_REPO`
points at. It names `rpc-gateway` at the faulty commit, and in a later commit
back at the good one. Its git history is the deploy record `deploys` reads.

**A fixed incident time.** Commit timestamps cannot be relative, so
`incident.py` pins the incident to a date matching the fixture commits, and
the alert message carries that timestamp. The demo is therefore reproducible
rather than dependent on when it is run.

**Two onset times.** rpc-gateway breaks two minutes before block-ingestor, in
both its metrics and its logs. Without that gap there is no ordering, and no
way to tell the cause from the service downstream of it.

**Victim log lines.** The block-ingestor sourcetype carries `503 from
rpc-gateway`, so the alerting service shows a symptom while the dependency
shows the cause.

**The expected answer.** `incident.EXPECTED` records the service and file that
should be cited, the mechanism, the deploy that should be blamed, the
confidence band that is justified, and what it should *not* blame — so a run
can be judged rather than read.
