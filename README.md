# faultbot

[![build](../../workflows/build/badge.svg)](../../actions/workflows/build.yml)

Slack bot that investigates fault alerts: the agent reads the source of the services involved, checked out at the deployed revision, and queries logs and metrics through read-only tools.

[SETUP.md](SETUP.md) walks through a first run; this file is the reference.

## Setup

    python3 -m venv .venv        # 3.12 or newer
    source .venv/bin/activate
    pip install -e .

## Run

    faultbot

Run it from the repository root: `services.toml` is read from the working directory.

## Environment

| Variable               | Required | Purpose                                                          |
| ---------------------- | -------- | ---------------------------------------------------------------- |
| `SLACK_BOT_TOKEN`      | yes      | `xoxb-…`, authenticates Web API calls                            |
| `SLACK_APP_TOKEN`      | yes      | `xapp-…`, opens the socket connection                            |
| `ANTHROPIC_API_KEY`    | yes\*    | \*or an `ant auth login` profile. Read by the CLI, not by the bot |
| `SPLUNK_URL`           | no       | Log search API base, scheme included. No url, no `logs` tool     |
| `SPLUNK_TOKEN`         | no       | Log search bearer token. Without it, no `logs` tool either       |
| `SPLUNK_VERIFY_SSL`    | no       | `0` to accept a self-signed cert. Default `1`                    |
| `SPLUNK_WEB_URL`       | no       | Search UI base, for links. A different host from the API         |
| `PROMETHEUS_URL`       | no       | Metrics base url. No url, no `metrics` tool                      |
| `HTTP_TIMEOUT`         | no       | Seconds per Splunk or Prometheus query. Default `60`             |
| `DEPLOYMENTS_REPO`     | no       | GitOps repo recording what is deployed. Unset disables `deploys` |
| `DEPLOYMENTS_FILE`     | no       | Path within it. Default `deployments.toml`                       |
| `STATE_DIR`            | no       | Holds `mirrors/` and `worktrees/`. Default `/tmp/faultbot`       |
| `PROMPTS_DIR`          | no       | Default `ai-prompts/` beside the package                         |
| `CLAUDE_MODEL`         | no       | Default `claude-opus-5`                                          |
| `CLAUDE_MAX_TURNS`     | no       | Cost ceiling per investigation. Default `30`                     |
| `LOOKBACK_WINDOW_MINS` | no       | How far back from the alert to investigate. Default `120`        |
| `DEPENDENCY_DEPTH`     | no       | How far to walk the graph. Default `2`                           |
| `SESSION_TTL`          | no       | Seconds to keep an idle worktree. Default `3600`                 |
| `MAX_CONCURRENT`       | no       | Investigations running at once; the rest queue. Default `10`     |

All of it is read in [`src/faultbot/config.py`](src/faultbot/config.py); nothing else calls `os.getenv`. The required two are checked at startup:

    $ faultbot
    faultbot: not set: SLACK_BOT_TOKEN, SLACK_APP_TOKEN

An unset `SPLUNK_URL`, `PROMETHEUS_URL` or `DEPLOYMENTS_REPO` means that capability is off, and a tool that errors is omitted from the investigation with a warning to the user.

`LOOKBACK_WINDOW_MINS` anchors every query: an alert at 14:04 looks back at 12:04–14:09, and at the same window 1 and 7 days earlier.

## Configuration files

- `services.toml` (copy from `services.example.toml`), read from the working directory — the services, their topology, the log levels and patterns worth clustering, named PromQL metrics, and what each depends on. The alerting service's dependency walk decides which repos get staged; each is pinned to the commit `DEPLOYMENTS_REPO` says was deployed, and `FAULTBOT-SOURCES.md` records this.
- `ai-prompts/footer.md` — what the team knows; see [AI prompts](#ai-prompts).

Also required, but not through the environment:

- **Git read access** to every repo named in `services.toml`, and to the deployments repo. Mirrors are cloned as the bot's own user, so an ssh key or a credential helper must be in place and unattended. Use a deploy key; `ssh-agent` forwarding will not survive a restart.
- **Slack scopes and event subscriptions** — see [SETUP.md](SETUP.md#1-slack), or paste `demo/slack-app-manifest.yaml`.
- **The Claude Code CLI on PATH** — the Agent SDK drives it.

## Layout

    src/faultbot/             parsing, topology and source staging: what an
    |                         investigation needs before the agent starts
    +-- slack/                the socket, the two flows, and everything the
    |                         bot says
    +-- claude/               what the agent is asked, what it may do, and
    |                         how its answer is checked
    +-- tools/                what the agent can query, one module per backend

    ai-prompts/               everything the agent is told, as markdown

    tests/                    the parts that judge rather than fetch
    demo/                     two scenarios, mock backends, Slack manifest

Each package's `__init__.py` only re-exports; the code lives in named modules.

## What it responds to

One rule: the bot acts only when tagged.

- An incident message tagging `@bot` starts an investigation, in a thread on that message.
- A reply in that thread tagging `@bot` is a follow-up, answered against the same source tree.
- Anything untagged is left alone, including in the bot's own threads.

Its own messages are dropped by user id and bot id, while a `bot_message` from anyone else is treated normally, so an alerting integration can raise the incident.

## What the agent cannot do

It can only read the staged source and call the observability tools.

- **No writes.** Write/Edit refused, `git` limited to read-only subcommands, bash matched against a read-only allowlist — no redirects, no network, no command substitution.
- **Nothing outside the tree.** `Read`, `Grep` and bash paths are confined to that investigation's worktree, so `.env`, ssh keys and other investigations are out of reach.
- **No credentials.** The CLI subprocess sees `PATH`, `HOME` and Anthropic auth. `SPLUNK_TOKEN` and the Slack tokens stay in the bot process.

## Why tools rather than bash

The agent has `Bash`, so it could in principle curl Splunk itself.

- **Credentials.** The token would have to sit somewhere the agent could read, so a prompt injection in a log line could exfiltrate it. With tools, the credential stays in the bot process and only a query and its results cross.
- **Ranking.** `logs` is not "run this SPL": it runs three windows — the incident and the same clock window 1 and 7 days back — clusters the lines and scores them by novelty, and `splunk_search` and `promql` are there for going past it.
- **Service definitions.** `logs(service="rpc-gateway")` resolves to an index, sourcetype, log levels and hot patterns, so `services.toml` need not be in context.

Git is the exception: the source is already on local disk, `git log` is read-only and local, and there is no credential to protect, so the agent runs its own `git diff` through `Bash`.

## Deployments

`DEPLOYMENTS_REPO` is a git repo whose history records what is running. One TOML file, one table per service:

    [block-ingestor]
    repo   = "git@github.com:acme/block-ingestor.git"
    commit = "4f2a1c9d3e..."

Read **as of the alert time**, not now, since the tip would show the state after any rollback. Worktrees are pinned to the commit it names, and `FAULTBOT-SOURCES.md` says whether each service is at its deployed revision or fell back to the branch tip.

Its history is the deploy history: the `deploys` tool reads commits that changed a service's entry, so the release before the window is something to diff against.

## Confidence

The agent answers as JSON — a summary plus ranked hypotheses, each with sources and `file:line` references. `claude/report.py` lowers the confidence to match the work:

- resting on nothing — capped at speculation
- never read code — capped below certainty
- a `file:line` that does not resolve against the worktree — discarded, with the confidence it supported

Nothing reaches 1.0, and a reply that is not valid JSON is shown as prose rather than failing.

## AI prompts

Everything the agent is told is markdown under `ai-prompts/`, beside the package unless `PROMPTS_DIR` says otherwise. Every file is read once at import, so editing one takes a restart. The briefing is assembled in this order:

| File               | Included       | Owner            |
|--------------------|----------------|------------------|
| `header.md`        | every run      | the bot          |
| `investigation.md` | investigations | the bot          |
| `followup.md`      | follow-ups     | the bot          |
| `footer.md`        | every run      | the service team |

`header.md` is the role and the method, the middle is how to answer that flow, and `footer.md` is what the team knows — traps hit before, and the house postmortem format; extend it as you learn.

`investigation.md` describes the exact JSON `report.py` parses, so changing one means changing the other, and a missing file stops startup. The request itself is built in `prompts.py`, not here, because the alert's fields have to match the template's placeholders.

Not the SDK's skill mechanism, which discovers skills through settings sources — the only settings within reach of an investigation are those of the staged service repos, and foreign code must never steer the agent.

## Sessions

Worktrees are staged per thread and reaped once idle. Nothing is persisted: thread ownership is decided by looking for the bot's own messages in it, and a reaped tree is rebuilt from the alert on the next follow-up, so a restart costs a re-checkout rather than an investigation.
