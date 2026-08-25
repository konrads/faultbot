# faultbot

[![build](../../workflows/build/badge.svg)](../../actions/workflows/build.yml)

Slack bot that investigates fault alerts. The agent reads the real source of
the services involved, checked out at a given revision, and queries logs and
metrics through read-only tools.

[SETUP.md](SETUP.md) is the walkthrough: creating the Slack app, running the
mock backends, and the alert message format. This file is the reference.

## Setup

    python3 -m venv .venv        # 3.12 or newer
    source .venv/bin/activate
    pip install -e .

`-e` installs in editable mode, so source edits take effect immediately; only
dependency changes need a reinstall.

Before committing — the same four steps CI runs:

    pip install -e ".[dev]"
    ruff format --check src tests demo && ruff check src tests demo && mypy && pytest

Tests cover the parts that judge rather than fetch — timestamp parsing, log
novelty scoring, onset detection, the confidence caps, message rendering and
the tool guard. The guard is security policy expressed as regex, so its
allowed and refused cases are pinned there.

## Run

    faultbot

### Environment

| Variable               | Required | Purpose                                                           |
|------------------------|----------|-------------------------------------------------------------------|
| `SLACK_BOT_TOKEN`      | yes      | `xoxb-…`, authenticates Web API calls                             |
| `SLACK_APP_TOKEN`      | yes      | `xapp-…`, opens the socket connection                             |
| `ANTHROPIC_API_KEY`    | yes*     | *or an `ant auth login` profile                                   |
| `CLAUDE_MODEL`         | no       | Default `claude-opus-5`                                           |
| `CLAUDE_MAX_TURNS`     | no       | Cost ceiling per investigation. Default `30`                      |
| `LOOKBACK_WINDOW_MINS` | no       | How far back from the alert to investigate. Default `120`         |
| `DEPENDENCY_DEPTH`     | no       | How far to walk the graph. Default `2`                            |
| `MIRRORS`              | no       | Bare clones, one per repo. Default `/tmp/faultbot/mirrors`        |
| `WORKTREES`            | no       | One checkout per investigation. Default `/tmp/faultbot/worktrees` |
| `SESSION_TTL`          | no       | Seconds to keep an idle worktree. Default `3600`                  |
| `MAX_CONCURRENT`       | no       | Investigations running at once; the rest queue. Default `10`      |
| `DEPLOYMENTS_REPO`     | no       | GitOps repo recording what is deployed                            |
| `DEPLOYMENTS_FILE`     | no       | Path within it. Default `deployments.toml`                        |
| `SPLUNK_HOST`          | no       | Log search host. No host, no `logs` tool                          |
| `SPLUNK_TOKEN`         | no       | Log search bearer token                                           |
| `SPLUNK_PORT`          | no       | Default `8089`                                                    |
| `SPLUNK_VERIFY_SSL`    | no       | `0` to accept a self-signed cert                                  |
| `SPLUNK_TIMEOUT`       | no       | Seconds per search. Default `60`                                  |
| `SPLUNK_WEB_URL`       | no       | Search UI base, for links. Different host from the API            |
| `PROMETHEUS_URL`       | no       | Metrics base url. No url, no `metrics` tool                       |
| `PROMETHEUS_TIMEOUT`   | no       | Seconds per query. Default `30`                                   |

Only the tokens have no default. An unset `SPLUNK_HOST`, `PROMETHEUS_URL`
or `DEPLOYMENTS_REPO` means that capability is simply off.

`LOOKBACK_WINDOW_MINS` is the one most worth tuning. An alert at 14:04 with
the default gives a window of 12:04–14:09, and every log search, metric query
and deploy lookup is anchored to it — including the baselines, which re-run
the same window 1 and 7 days earlier. Too narrow and an alert that fired late
puts the onset outside it; too wide and a busy service drowns the log
clustering.

### Configuration files

Both are read from the working directory, so run the bot from the repository
root.

`services.toml` is the important one — copy `services.example.toml` and edit.
Per service it names the repo, which log levels and patterns are worth
clustering, a map of named PromQL metrics, and what the service depends on.
The alerting service's dependency walk decides which repos get staged, so the
agent can follow a call across a service boundary. Each repo is mirrored
locally, and a worktree per investigation pins it to the commit
`DEPLOYMENTS_REPO` says was deployed — or to the branch tip if nothing knows,
which `SOURCES.md` then says out loud.

`knowledge/*.md` holds the runbooks — see [Knowledge](#knowledge).

Example:

    export SLACK_BOT_TOKEN=xoxb-... SLACK_APP_TOKEN=xapp-...
    export MIRRORS=/var/lib/faultbot/mirrors WORKTREES=/var/lib/faultbot/worktrees

An observability tool whose backend is unconfigured fails loudly when called,
and the agent is told to treat that as UNKNOWN rather than as a clean result.

Also required, but not through the environment:

* **Git read access** to every repo named in `services.toml`, and to the
  deployments repo. Mirrors are cloned and fetched as the bot's own user, so
  an ssh key (or a credential helper, for https) must be in place and
  unattended. `ssh-agent` forwarding will not survive a service restart; use
  a deploy key.
* **Slack scopes and event subscriptions** — see
  [SETUP.md](SETUP.md#1-slack), or paste `demo/slack-app-manifest.yaml`.
* **The Claude Code CLI on PATH** — the Agent SDK drives it.

## Layout

    src/faultbot/
      alert.py                alert text -> service, time, window
      services.py             what each service is and where to observe it
      git.py                  bare mirrors + a worktree per investigation
      slack/                  the Slack side
        app.py                socket, event routing, the two flows
        sessions.py           the source tree a thread works in, and its expiry
        progress.py           the in-flight message
        render.py             everything the bot says, and how it looks
      claude/                 the agent side
        agent.py              the SDK query loop
        prompts.py            assembles the prompts from knowledge/
        report.py             the output contract and the confidence caps
        tool_guard.py         which tool calls the agent may make
      tools/                  the MCP tools the agent can call
        server.py             the MCP tools and the server they assemble into
        deployments.py        what was deployed, as of the alert
        splunk.py             log signatures scored against their baselines
        prometheus.py         range queries and onset (knee) detection

    tests/                    the parts that judge rather than fetch
    knowledge/                everything the agent is told, as markdown
      runbook.md              known failure modes
      postmortem.md           the house write-up format
      prompts/
        alert.md              the parsed alert, as the agent is given it
        method.md             how to investigate; always applies
        contract.md           the JSON shape and confidence rubric
        prose.md              how to answer a follow-up
    demo/                     the scenario, mock backends, Slack manifest

Each package's `__init__.py` only re-exports; the code lives in named
modules.

## What it responds to

One rule: the bot acts only when tagged.

* An incident message tagging `@bot` (alongside whoever else) starts an
  investigation, in a thread hanging off that message.
* A reply in that thread tagging `@bot` is a follow-up, answered against the
  same source tree.
* Anything untagged is the team talking to each other, and is left alone —
  including in the bot's own threads.

Its own messages are dropped by user id and bot id, so it never answers
itself. A `bot_message` from anyone else is treated normally, so an alerting
integration can raise the incident.

## Why tools rather than bash

The agent has `Bash`, so it could in principle curl Splunk itself. It cannot,
and that is deliberate.

**Credentials.** Reaching Splunk or Prometheus means an authenticated network
call. Allowing `curl` would let the agent reach anything rather than just your
observability stack, and the token would have to sit somewhere it could read —
so a prompt injection in a log line could exfiltrate it. The tools are a narrow
aperture: the credential stays in the bot process, and only a query and its
results cross. `curl` and every other network command are refused by the guard.

**Ranking.** `logs` is not "run this SPL". It runs three windows — the incident
and the same clock window 1 and 7 days back — clusters the lines and scores
them by novelty. That arithmetic decides what the agent looks at first, and it
should not be the model's job to get right. `splunk_search` and `promql` exist
for when it wants to go past that, and there it writes the queries itself.

**Service definitions.** `logs(service="rpc-gateway")` resolves to an index,
sourcetype, log levels and hot patterns. Without that the agent would need the
whole of `services.toml` in its context to ask a single question.

Git is the exception that shows the rule: the source is already on local disk
because `git.py` staged it, and `git log` is a read-only local operation. So
the agent runs its own `git diff` through `Bash`, and the guard allows only
read-only subcommands. Nothing crosses the network, and there is no credential
to protect.

## What the agent cannot do

Three layers, because `allowed_tools` is a pre-approval list rather than a
sandbox — it means "do not prompt me", not "you may only do these".

* **No writes.** Write/Edit are refused outright, `git` is limited to
  read-only subcommands, and bash must match a read-only allowlist with no
  redirects, no network commands and no command substitution. Each command in
  a chain is judged separately, so a permitted first word does not license
  the rest of the line.
* **Nothing outside the source tree.** `Read`, `Grep` and bash paths are
  confined to the worktree staged for that investigation, so `.env`, an ssh
  key or another investigation's tree are all out of reach. The confinement
  is built per run rather than shared, because two investigations have
  different trees.
* **No credentials.** The CLI subprocess gets a scrubbed environment —
  `PATH`, `HOME` and Anthropic auth. `SPLUNK_TOKEN` and the Slack tokens stay
  in the bot process, which uses them on the agent's behalf.

Run it in a container with the worktrees mounted read-only for a fourth.

## Deployments

`DEPLOYMENTS_REPO` is a git repo whose history records what is running. One
TOML file, one table per service, holding only what a deploy is:

    [block-ingestor]
    repo   = "git@github.com:acme/block-ingestor.git"
    commit = "4f2a1c9d3e..."

It is read **as of the alert time**, not now — reading the tip would show the
state after any rollback, and the agent would investigate code that was not
running when the fault happened. Worktrees are pinned to the commit it names,
and `SOURCES.md` says whether each service is at its deployed revision or has
fallen back to the branch tip.

Its history is also the deploy history: the `deploys` tool reads commits that
changed a service's entry, so the release before the window gives the agent
something to diff against.

## Confidence

The agent answers an investigation as JSON — a summary plus ranked hypotheses,
each with sources and `file:line` references — and its own confidence is not
taken at face value. `claude/report.py` lowers it to match the work: a
hypothesis resting on nothing is capped at speculation, one that never read
code is
capped below certainty, and every code reference is resolved against the
worktree so a citation of a file that does not exist is discarded along with
the confidence it was supporting. Nothing ever reaches 1.0.

A reply that is not valid JSON is shown as prose rather than failing.

## Knowledge

Everything the agent is told is markdown under `knowledge/`, read fresh each
run from the working directory, so edits need no restart.

`knowledge/*.md` are the runbooks — known failure modes and the house
postmortem format. Extend these as you learn; they are owned by whoever owns
the service.

`knowledge/prompts/` is the bot's own behaviour: `method.md` always applies,
then `contract.md` for an investigation or `prose.md` for a follow-up. Treat
`contract.md` with more care than the runbooks — it describes the exact JSON
`report.py` parses, so changing one means changing the other. A missing prompt
file is a hard error rather than a quietly different bot.

This is deliberately not the SDK's skill mechanism, which discovers skills
through settings sources. The only settings within reach of an investigation
are those of the service repos being staged, and foreign code must never be
able to steer the agent.

## Sessions

Worktrees are staged per thread and reaped once idle. Nothing is persisted:
whether a thread is the bot's is decided by looking for its own messages in
that thread, and a reaped tree is rebuilt from the alert on the next
follow-up. A restart therefore costs a re-checkout, not an investigation.
