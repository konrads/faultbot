# faultbot

[![build](../../workflows/build/badge.svg)](../../actions/workflows/build.yml)

Slack bot that investigates fault alerts. The agent reads the real source of the services involved, checked out at the deployed revision, and queries logs and metrics through read-only tools.

[SETUP.md](SETUP.md) walks through a first run; this file is the reference.

## Setup

    python3 -m venv .venv        # 3.12 or newer
    source .venv/bin/activate
    pip install -e .             # `-e` is editable mode: source edits take effect immediately

## Run

    faultbot

### Environment

| Variable               | Required | Purpose                                                           |
| ---------------------- | -------- | ----------------------------------------------------------------- |
| `SLACK_BOT_TOKEN`      | yes      | `xoxb-…`, authenticates Web API calls                             |
| `SLACK_APP_TOKEN`      | yes      | `xapp-…`, opens the socket connection                             |
| `ANTHROPIC_API_KEY`    | yes\*    | \*or an `ant auth login` profile                                  |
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

Only the tokens have no default. An unset `SPLUNK_HOST`, `PROMETHEUS_URL` or `DEPLOYMENTS_REPO` means that capability is simply off.

`LOOKBACK_WINDOW_MINS` is attention worthy - every query is anchored to this time window — an alert at 14:04 looks back at logs in 12:04–14:09 by default, as well as 1 and 7 days earlier.

### Configuration files

Both are read from the working directory, so run the bot from the repository root.

`services.toml` (copy from `services.example.toml`) - describes the services, their topology, the log levels and patterns worth clustering, named PromQL metrics, and what the service depends on. The alerting service's dependency walk decides which repos get staged. Each repo is mirrored locally, and a worktree per investigation pins it to the commit `DEPLOYMENTS_REPO` says was deployed. Locally created `FAULTBOT-SOURCES.md` records this.

`ai-prompts/footer.md` holds what the team knows — see [AI prompts](#ai-prompts).

Example:

    export SLACK_BOT_TOKEN=xoxb-... SLACK_APP_TOKEN=xapp-...
    export MIRRORS=/var/lib/faultbot/mirrors WORKTREES=/var/lib/faultbot/worktrees

An observability MCP tool which errors (eg. misconfiguration) is omitted from investigation, and warning about this is displayed to the user.

Also required, but not through the environment:

- **Git read access** to every repo named in `services.toml`, and to the deployments repo. Mirrors are cloned as the bot's own user, so an ssh key (or a credential helper, for https) must be in place and unattended. `ssh-agent` forwarding will not survive a restart; use a deploy key.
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

- An incident message tagging `@bot` (alongside whoever else) starts an investigation, in a thread hanging off that message.
- A reply in that thread tagging `@bot` is a follow-up, answered against the same source tree.
- Anything untagged is the team talking to each other, and is left alone — including in the bot's own threads.

Its own messages are dropped by user id and bot id, so it never answers itself. A `bot_message` from anyone else is treated normally, so an alerting integration can raise the incident.

## Why tools rather than bash

The agent has `Bash`, so it could in principle curl Splunk itself. It cannot, deliberately.

**Credentials.** Allowing `curl` would let the agent reach anything, not just your observability stack, and the token would have to sit somewhere it could read — so a prompt injection in a log line could exfiltrate it. The tools are a narrow aperture: the credential stays in the bot process, and only a query and its results cross. The guard refuses `curl` and every other network command.

**Ranking.** `logs` is not "run this SPL". It runs three windows — the incident and the same clock window 1 and 7 days back — clusters the lines and scores them by novelty. That arithmetic decides what the agent looks at first, and should not be the model's job to get right. `splunk_search` and `promql` are there for going past it, writing its own queries.

**Service definitions.** `logs(service="rpc-gateway")` resolves to an index, sourcetype, log levels and hot patterns. Otherwise the agent would need the whole of `services.toml` in context to ask one question.

Git is the exception that shows the rule: the source is already on local disk because `git.py` staged it, and `git log` is read-only and local. So the agent runs its own `git diff` through `Bash`, and the guard allows only read-only subcommands. Nothing crosses the network, and there is no credential to protect.

## What the agent cannot do

The agent can only read the staged source and call the observability tools.

- **No writes.** Write/Edit refused, `git` limited to read-only subcommands, bash matched against a read-only allowlist — no redirects, no network, no command substitution.
- **Nothing outside the tree.** `Read`, `Grep` and bash paths are confined to that investigation's worktree, so `.env`, ssh keys and other investigations are out of reach.
- **No credentials.** The CLI subprocess sees `PATH`, `HOME` and Anthropic auth. `SPLUNK_TOKEN` and the Slack tokens stay in the bot process.

## Deployments

`DEPLOYMENTS_REPO` is a git repo whose history records what is running. One TOML file, one table per service, holding only what a deploy is:

    [block-ingestor]
    repo   = "git@github.com:acme/block-ingestor.git"
    commit = "4f2a1c9d3e..."

It is read **as of the alert time**, not now — the tip would show the state after any rollback, code that was not running when the fault happened. Worktrees are pinned to the commit it names, and `FAULTBOT-SOURCES.md` says whether each service is at its deployed revision or fell back to the branch tip.

Its history is also the deploy history: the `deploys` tool reads commits that changed a service's entry, so the release before the window is something to diff against.

## Confidence

The agent answers as JSON — a summary plus ranked hypotheses, each with sources and `file:line` references — and its confidence is not taken at face value. `claude/report.py` lowers it to match the work: a hypothesis resting on nothing is capped at speculation, one that never read code is capped below certainty, and every code reference is resolved against the worktree, so a citation of a file that does not exist is discarded along with the confidence it supported. Nothing reaches 1.0.

A reply that is not valid JSON is shown as prose rather than failing.

## AI prompts

Everything the agent is told is markdown under `ai-prompts/`, read fresh each run from the working directory, so edits need no restart. The briefing is assembled in this order:

| File               | Included       | Owner            |
|--------------------|----------------|------------------|
| `header.md`        | every run      | the bot          |
| `investigation.md` | investigations | the bot          |
| `followup.md`      | follow-ups     | the bot          |
| `footer.md`        | every run      | the service team |

`header.md` is the role and the method. The middle is how to answer that flow. `footer.md` is what the team knows — traps hit before, and the house postmortem format; extend it as you learn.

Handle `investigation.md` with more care than the rest — it describes the exact JSON `report.py` parses, so changing one means changing the other. A missing file is a hard error rather than a quietly different bot.

The request itself is built in code, not here — the alert's fields have to match the template's placeholders, so it lives in `prompts.py` where a mismatch is visible.

Deliberately not the SDK's skill mechanism, which discovers skills through settings sources. The only settings within reach of an investigation are those of the service repos being staged, and foreign code must never steer the agent.

## Sessions

Worktrees are staged per thread and reaped once idle. Nothing is persisted: thread ownership is decided by looking for the bot's own messages in it, and a reaped tree is rebuilt from the alert on the next follow-up. A restart costs a re-checkout, not an investigation.
