<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Drums-Labs/drums-python-sdk/main/docs/assets/drums-symbol-light.svg">
    <img src="https://raw.githubusercontent.com/Drums-Labs/drums-python-sdk/main/docs/assets/drums-symbol.svg" alt="Drums" width="88">
  </picture>
</p>

<h1 align="center">drums-python-sdk</h1>

<p align="center">
  Python SDK and MCP server for <a href="https://drums.run">Drums</a>: create, act on, fork, reset and verify isolated desktops for computer-use agents.
</p>

<p align="center">
  <a href="https://pypi.org/project/drums-sdk/"><img src="https://img.shields.io/pypi/v/drums-sdk" alt="PyPI version"></a>
  <a href="https://pypi.org/project/drums-sdk/"><img src="https://img.shields.io/pypi/pyversions/drums-sdk" alt="Python versions"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/Drums-Labs/drums-python-sdk" alt="License"></a>
  <a href="https://github.com/Drums-Labs/drums-python-sdk/actions/workflows/ci.yml"><img src="https://github.com/Drums-Labs/drums-python-sdk/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="https://github.com/Drums-Labs/drums-python-sdk/actions/workflows/release.yml"><img src="https://github.com/Drums-Labs/drums-python-sdk/actions/workflows/release.yml/badge.svg" alt="Release"></a>
  <a href="https://docs.drums.run"><img src="https://img.shields.io/badge/docs-docs.drums.run-blue" alt="Docs"></a>
</p>

<p align="center">
  <a href="https://drums.run">Website</a> ·
  <a href="https://docs.drums.run">Docs</a> ·
  <a href="https://bench.drums.run">Benchmarks</a> ·
  <a href="https://console.drums.run">Console</a> ·
  <a href="https://docs.drums.run/reference/python-sdk">SDK reference</a> ·
  <a href="CHANGELOG.md">Changelog</a>
</p>

## What it is

Drums runs many isolated desktops on one host by sharing one running operating system and its applications while
keeping each desktop's mutable state separate. A desktop (a *computer*) can be created from a template in seconds,
acted on with GUI, shell and file actions, saved, forked into N copies of the same state, reset, and scored with a
task's checker. Every episode carries a validity verdict, so a score from a broken environment never reaches training.

This repository is the Python client for that runtime and the `drums` command. The package on PyPI is `drums-sdk`;
the import name is `drums`. It uses only the standard library and supports Python 3.9 and later. It talks to Drums
Cloud (`https://beta.drums.run/gw`, the gateway for invited teams) or to a `drumsd` you run yourself, over the same HTTP
API.

## Install

```bash
pip install drums-sdk
```

## Quickstart

> **Drums Cloud is invite-only until January 2027.** [Request access](https://console.drums.run/request-access). Without an invite you can still install
> the SDK, read the API below and run the test suite (`python -m unittest`, no account needed); the tests run every
> call against a local fake server.

With an invite, sign in at [console.drums.run](https://console.drums.run), open **API Keys** and create a key. It starts with
`drums_sk_` and is shown once. Then, in a terminal:

```bash
export DRUMS_URL=https://beta.drums.run/gw
export DRUMS_TOKEN=drums_sk_...
```

Save this as `quickstart.py` and run it with `python quickstart.py`. It starts a desktop with OSWorld task
`e0df059f` (rename a folder on the Desktop), saves a screenshot, performs one GUI action and one shell action, runs
the task's checker and closes the desktop.

```python
import drums

with drums.connect() as client:                                   # reads DRUMS_URL and DRUMS_TOKEN
    with client.create(task="e0df059f", ttl=900) as env:         # OSWorld task id; ttl: lifetime in seconds
        env.wait_valid()                                          # every gate of this episode passed
        open("screen.png", "wb").write(env.screenshot())          # PNG, 1920x1080
        env.step("pyautogui.click(960, 540)")                     # GUI: pyautogui code runs inside the desktop
        env.step({"type": "execute", "shell": True,
                  "command": "mv ~/Desktop/todo_list_Jan_1 ~/Desktop/todo_list_Jan_2"})
        reward = env.verify(strict=False)                         # the task's checker plus the episode's validity
        print("score", reward.score, "valid", reward.valid, reward.invalid_reasons)
    print("computers left:", len(client.envs()))                  # 0: the with-block destroyed it
```

Expected output:

```text
score 1 valid True []
computers left: 0
```

Use a score only when `valid` is `True`. With the default `strict=True`, `verify()` raises `drums.InvalidEpisode`
for an invalid episode instead of returning a reward. A `401` raises `drums.AuthError`: the key is mistyped,
revoked or expired. The full walkthrough is the [docs quickstart](https://docs.drums.run/quickstart).

## Preflight: can this run start?

Before you pay for GPUs, check that the gateway, your key and your workspace can carry the run:

```bash
drums preflight --desktops 128 --hours 3 --task-set <task set id or name> [--model-gpus 2:6] [--json]
```

```python
report = drums.preflight(desktops=128, hours=3, task_set=task_set_id)
print(report.table()); assert report.ok
```

| Check | Passes when |
|---|---|
| gateway | `GET /v1/health` answers, in under 2 s (over 20 s fails: the control plane is overloaded) |
| console | the console answers (by default the console that issues desktop tokens, else `console.drums.run`) |
| auth | the key is accepted, not revoked, and does not expire before the run ends; on a gateway in desktop-token mode, the console issued a token for it (`both` mode on the key alone is a warning) |
| scopes | `computers:read` and `computers:write` (required; `computers:write` also opens runs); `usage:read` (warned: `GET /v1/limits` needs it) |
| host capacity, admission | the bound host has N free desktops, drumsd is ok, the host takes creates and no image checkpoint is stale |
| rate limit | the per-key limit is at least N x 0.5 requests/s with a burst of N (a rule of thumb from our own training runs: about 0.5 requests per second per active desktop, `drums._preflight.REQUESTS_PER_DESKTOP_S`) |
| quota | the workspace's live-desktop limit leaves room for N |
| spend cap | spent + N x H x the desktop-hour price stays under the cap |
| task set | registered for the workspace and validated on a host (oracle accepted, none rejected) |

Every row that is not a pass says how to fix it and links the console page (`--workspace <slug>` or `DRUMS_WORKSPACE`
fills in the workspace). The exit status is 1 when a check failed, 0 otherwise; `--strict` also fails on a warning or
on a row that could not be checked. Rate limit, quota and spend cap come from the gateway's `GET /v1/limits` summary
(scope `usage:read`); a gateway that does not serve it yet says so on those rows ("not checked") instead of guessing,
and `--desktop-hour-usd` supplies the price for the cost projection. Preflight only reads; it creates nothing.

## How it works

```mermaid
flowchart LR
    code["Your code<br/>drums, drums.aio, drums mcp"]
    gw["Drums gateway<br/>beta.drums.run/gw"]
    d["drumsd on a host<br/>one running OS"]
    c1["computer"]
    c2["computer"]
    k1["child"]
    k2["child"]
    code -- "HTTPS + API key" --> gw
    gw --> d
    d --> c1
    d --> c2
    c1 -. "fork(2)" .-> k1
    c1 -.-> k2
```

The SDK is a thin client of the gateway's `/v1` routes ([HTTP API](https://docs.drums.run/reference/http-api)).
A `Client` creates computers and lists them; an `Env` is one computer: it steps, screenshots, saves, forks, resets
and verifies. Names differ between the SDK and the raw API: a computer is a *slot*, a saved state a *checkpoint*,
save is *capture* and fork is *branch*. They are the same things.

- **Cleanup.** `with drums.connect() as client:` closes every computer the client created when the block ends, and so
  do process exit and SIGTERM/SIGHUP. Computers and saved states also have server-side leases (default: reaped after
  30 minutes unused), so a crashed trainer does not hold a host.
- **Validity.** Every episode starts with a gate report (isolation, mounts, network, limits, state hash, processes
  alive after resume). `Reward.valid` is `True` only when every gate passed and the computer was never quarantined.
- **Retries.** GET requests are retried while the server is unreachable (up to `retry_s`, default 60 s). After a
  lost reply to a POST or DELETE the outcome is unknown, so those are not retried; check `client.envs()` before
  trying again. A 429 (the per-key rate limit, or no capacity right now) means nothing was started, so every call
  (step, screenshot, verify, create, fork, ...) is retried, waiting at least the reply's `Retry-After` with jittered
  backoff, for at most 60 s of waiting per call: `drums.RetryPolicy(max_wait_s=..., max_attempts=..., base_s=...,
  cap_s=..., jitter=...)`, passed as `connect(..., retry=...)`. `RetryPolicy(max_wait_s=0)` or
  `DRUMS_RETRY_MAX_WAIT_S=0` turns it off. `drums mcp` waits at most 10 s, so a chat turn does not hang.
- **Certificates.** python.org's macOS Python has no root certificates until you run `Install Certificates.command`
  (in `/Applications/Python 3.x/`), so the first HTTPS call fails with `CERTIFICATE_VERIFY_FAILED` even though
  `curl` works. When the system store cannot verify the server and `certifi` is installed (`pip install certifi`),
  the client retries once with certifi's CA bundle and prints one line saying so; without certifi it raises
  `CertificateError` with the same fix. The token exchange below shares the fallback.
- **Desktop tokens.** `drums.connect(url, key)` is unchanged. With a Drums API key (`drums_sk_...`) the client asks
  the gateway once how it authenticates (`GET <url>/auth`, no credential sent). When the gateway says `token` or
  `both`, the key goes once to the console's token URL and the gateway only ever receives the short-lived desktop
  token, so the data path does not need the control-plane database. The token is renewed before it expires and once
  after a 401. The exchange uses the same retry policy (a 429 waits for its `Retry-After`; in `token` mode a 5xx or a
  dropped connection is retried too) and the same HTTPS and redirect rules as every other call. In `both` mode a
  console that does not answer falls back to the key; in `token` mode it raises `DaemonUnavailable` naming the
  console. A plain `drumsd`, a drumsd token or a gateway in `api_key` mode work exactly as before. Neither the key
  nor the token appears in a repr or an error.

## Computers

```python
import drums

client = drums.connect()

env = client.create(task="e0df059f", ttl=900)      # from the default template, with an OSWorld task
env = client.create(image="osworld-ubuntu")        # a template, no task; env.load_task(...) later
envs = client.create_many(8, task="e0df059f")      # 8 computers created concurrently

state = env.save()                                 # a saved state; the computer keeps running
again = client.create(from_state=state)            # a new computer from that state
client.delete_state(state)                         # once no computer uses it

kids = env.fork(4, keep_state=False)               # 4 children from this exact state; the parent keeps running
print(kids.state, [k.id for k in kids])            # the state the fork made, and the children
kids.close()                                       # close all children

env.reset()                                        # back to the template or saved state; the task's setup runs again
env.close()                                        # destroy; a no-op if it is already gone
```

`create` takes `idle_timeout` and `ttl` (seconds) for the computer's lease; `fork` and `save` take the same for
the children and the state. `fork` captures the state right after an action without a sleep: it waits until the
process tree is quiescent and raises `drums.NotQuiescent` if it cannot within `quiesce_timeout`. `env.prefork(n)`
prepares the next fork in the background. Guides: [snapshots and forks](https://docs.drums.run/concepts/snapshots-and-forks),
[group rollouts with fork](https://docs.drums.run/guides/group-rollouts-with-fork).

## Actions

`env.step(action)` runs one action inside the desktop as its user (not root) and returns a `StepResult`. The screen
is 1920x1080 with the origin top left.

```python
env.step("pyautogui.click(100, 200)")                                 # a str is pyautogui code
env.step("pyautogui.write('hello'); pyautogui.hotkey('ctrl', 's')")
env.step({"type": "execute", "shell": True, "command": "ls ~/Desktop"})  # a shell command, waits for it
env.step({"type": "launch", "shell": True, "command": "gedit &"})       # start a program, do not wait
env.step({"type": "sleep", "seconds": 2})

r = env.step("pyautogui.click(960, 540)", screenshot=True)            # the screenshot after the action
r.observation.png                                                     # PNG bytes
r = env.step({"type": "execute", "command": "test -f ~/x", "shell": True}, check=False)
r.result["returncode"]                                                # 1 here; check=True would raise ActionFailed
```

An action that ran and exited non-zero raises `drums.ActionFailed` (with `returncode`, `output`, `error`);
`check=False` returns the result instead. `env.observe()` returns an `Observation` (PNG plus task, episode and
verdict metadata). `drums.hybrid.HybridTools(env)` adds `shell`, `read_file`, `write_file`, `list_dir`,
`office_convert`, `spreadsheet_read`, `browser_tabs` and `browser_open` over the same computer, with `TOOLS` as
their JSON schema. Reference: [actions](https://docs.drums.run/concepts/computers-and-templates#actions).

## Verify and the `trusted` flag

```python
reward = env.verify(strict=False)
reward.score            # the checker's score (1 or 0 for OSWorld tasks), None if the checker did not run
reward.valid            # True only when every gate of the episode passed and the computer was never quarantined
reward.invalid_reasons  # why not, in words (empty when valid)
reward.trusted          # True, False or None (see below)
reward.audit_flags      # e.g. ["scope"], ["checker_timeout"]
```

`valid` is about the environment; `trusted` is about the reward. After the checker runs, drumsd audits the result
(a recheck, a redundant checker where one exists, a scope check that flags reward hacking, checker timeout or crash).
`trusted` is `True` only for a valid episode with a score and no audit flag. It is `False` when a flag was raised and
`None` when the server sent no audit (an older runtime), never `True` by default. Train on `score` when `valid` is
`True`; prefer `trusted` when it is available.

With `strict=True` (the default), `verify()` raises `drums.InvalidEpisode` for an invalid episode and
`drums.CheckerError` when the checker failed; both carry the `Reward`. Tasks and checkers:
[tasks and verifiers](https://docs.drums.run/concepts/tasks-and-verifiers).

## Runs

A run is a managed batch on the Drums gateway: a set of tasks played on desktops, every attempt verified and
recorded, stopped at a spend or time cap. Runs are created in the console (**Runs > New run**); the SDK reads them
and can submit the same request the wizard's review step shows.

```python
page = client.runs(kind="scripted_test", status="completed", limit=20)
for run in page["items"]:
    print(run["id"], run["status"], run.get("stop_reason"))

run = client.get_run(page["items"][0]["id"])        # status, counts and events of one run (also client.run(<uuid>))
new = client.create_run(spec, idempotency_key="nightly-2026-11-13")   # spec: the request the console shows
```

### Your own training loop as a run

A trainer that drives desktops itself (prime-rl, verifiers, your own loop) opens a run object, so the console shows
the run (task set, config hash, steps, reward, zero-advantage share, rollouts, desktops busy, cost) instead of a list
of anonymous computers:

```python
with client.run("my-grpo-run", kind="training", task_set=task_set_id, config=cfg, desktops_provisioned=128) as run:
    for step in range(num_steps):
        ...                                                         # your rollouts and optimizer step
        run.step(step, reward=mean_reward, zero_advantage_share=zero_adv, rollouts=n, desktops_busy=busy)
```

- `kind` is `training` (or `rl`) or `evaluation` (or `eval`). `desktops_provisioned` is shown against
  `desktops_busy` on the run page, so idle desktops are visible; `run.step()` takes its own `desktops_provisioned=`
  too.

- `run.step()` only records the point; the points are sent at most once per 30 s (`flush_s=`) and once more on close.
- The block's end closes the run: `completed`, `failed` with the exception's text if the block raised, `cancelled`
  on Ctrl-C. A process that exits with the run still open closes it as `failed` (bounded to 10 s).
- Desktops created while the run is open carry its label (`X-Drums-Run-Label`, and `X-Drums-Run-Id`; fork children
  inherit it), so the Computers page can filter them by run. The label is the run's name, or the one the gateway's
  open reply names (`run.label`) when another running run already holds that name.
- `config` goes up as is when it is a JSON object of at most 16 KiB. Otherwise only its `config_hash` (sha256 of
  its canonical JSON) and a `config_summary` (its scalar top-level values) are sent, with one warning.
- A 400 on open is the gateway refusing that body: one warning with the gateway's message, `run.id` stays None, and
  training goes on (`strict=True` raises `BadRequest`). Only a 404 or 405 means the gateway has no run routes.
- A 409 on a heartbeat or on close means the run has ended on the gateway (closed elsewhere, or marked lost after
  30 min without a heartbeat). The SDK stops sending for it with one warning (`run.ended` says why); training goes on.
- On a gateway without the run routes (`POST /v1/runs` for training runs, `PATCH /v1/runs/{id}`,
  `POST /v1/runs/{id}/close`), or with a key that has neither `runs:write` nor `computers:write`, the run is a no-op
  with one warning and training goes on; `strict=True` raises `drums.RunNotSupported` instead. The labels still apply.

Runs, evaluations, API keys and the audit log exist on the Drums gateway only; against a plain `drumsd` these
methods raise `drums.NotFound`. Concepts: [runs and evaluations](https://docs.drums.run/concepts/runs-and-evaluations).

## Command line

`pip install drums-sdk` installs the `drums` command. Besides `drums mcp` and `drums preflight` it drives the console:
projects, tasks, task sets, evals, training and your own models, through the console's project API.

### Log in

```bash
drums login                      # prints a URL and a code, opens the browser, waits
drums login --no-browser         # print the URL only (a remote machine, SSH)
drums login --base-url https://console.drums.run --workspace my-lab --expires-in-days 7
drums whoami                     # workspace, role, key prefix, scopes, expiry
drums logout                     # revokes the key on the server, then removes it here
```

There is no key to copy and paste. `drums login` starts a device login: open the URL in a browser where you are
signed in to Drums, check that the page shows the same code as your terminal, pick the workspace, the scopes and how
long the key lives (30 days by default; a key from `drums login` always expires), and approve. The command then
receives a new API key made for this login, scoped to that workspace, and stores it. It asks for
`projects:read`, `projects:write`, `evals:write` and `training:write` unless you pass `--scopes a,b`; you can grant
fewer in the browser. The request expires after 10 minutes and works once.

Credentials live in `credentials.json` in the platform's config directory: `~/Library/Application Support/drums` on
macOS, `$XDG_CONFIG_HOME/drums` (or `~/.config/drums`) on Linux, `%APPDATA%\drums` on Windows, or `DRUMS_CONFIG_HOME`.
The directory is mode 0700 and the file 0600. There is one login per console. Only the key's prefix is ever printed.

`DRUMS_API_KEY` overrides the stored key (CI, scripts); set `DRUMS_WORKSPACE` with it, or pass `--workspace`.

### Commands

```bash
drums projects list
drums projects get my-project
drums projects create --name "Ledger entry" --job "Enter invoices into the ledger" [--target hosted|download|device]

drums tasks list --project my-project [--split train|validation|held_out]
drums tasks add tasks.json --project my-project [--task KEY] [--split S]   # safe to run again
drums task-sets versions --project my-project

drums evals open --project my-project --version <task set version id> --base-model qwen3.5-27b [--seeds 3]
drums evals open --project my-project --version <id> --endpoint-host api.example.com --model my-model --label "My model"
drums evals list|get <id>|cancel <id> --project my-project

drums train start --project my-project --version <train version id> --base-model <catalogue id> \
    [--custom-model org/name] [--compute-target own_modal|own_gpu_box] [--desktop-runtime drums_cloud|own_host] \
    [--steps 64] [--checkpoint-every 1] [--desktops 128] [--hours 8] [--usd 500]
drums train list|get <id>|cancel <id> --project my-project
drums train get <id> --project my-project --download-tasks train-tasks.jsonl

drums models list [--base]       # your Hugging Face models; --base: every model evals can use
drums models add org/name [--revision main]
```

The rest of the console, one verb per MCP tool (each sends the same request as its tool; `drums commands --json`
lists every command with its arguments):

```bash
drums projects status|update|archive|unarchive|delete
drums environments list|create|retire        drums verifiers list|create
drums tasks validate tasks.json              # local checks, nothing sent
drums tasks upload tasks.json                # = tasks add
drums tasks show|recheck|export <id>         drums tasks freeze --name main --split held_out
drums task-sets show <version>

drums evals create --version V --base-model SLUG --seeds 3 --max-usd 5
drums evals watch|show|attempt <id>          drums evals compare <base report> <trained report>

drums train create --managed --version TRAIN --validation-version VAL --heldout-version HELD --base-model M [--gpu-cap-usd 150]
drums train create ...                       # without --managed: = train start (your compute)
drums train watch|show|episodes|recording <run>
drums train monitor <run> [--kind K] [--status S]  # what the run monitor found, with evidence and proposals
drums train monitor-set <run> --auto-fix off|notify|safe [--analysis-budget-usd N] [--cancel-at-budget-share 0.5-1|none]
drums train ack|dismiss <run> <finding>      drums train apply <run> <finding> --yes   # safe proposals only
drums train report <run> [--base-report B --trained-report T]   # Markdown; --json for all of it
drums evals monitor <report> [--kind K]      # what the monitor finds in an evaluation
drums evals apply <report> <key> --yes       # apply its safe proposal (lower concurrency, wait for the endpoint, retry)

drums deploy list|show|create|watch|stop|try
drums keys list|create|revoke                # API keys (needs keys:admin)
drums keys list|create|revoke --deployment D # endpoint keys of a deployment
drums keys rotate <key id>
drums model exports --run R                  drums model download --run R --out ./model   # checks every sha256
drums task-families request|list|show

drums members list                           drums secrets list|create|delete   # references only, never values
drums usage                                  drums limits show|set-spend-cap
drums billing balance|usage|preferences|caps drums audit [--action mcp]
drums desktops list|create|show|screenshot|exec|destroy   # the gateway at DRUMS_URL
drums desktops restart <id>                  drums runs cancel <run>
drums train episode|frame <run> <episode>    drums settings episodes
drums tool --list                            # every MCP tool, its layer and scope
drums tool NAME --args '{"project": "p"}'    # call any MCP tool by name, through the same code as drums mcp
```

`watch` verbs print one line per change and exit `0` when the run, report or deployment ends well, `1` when it
fails or is cancelled, `3` on `--timeout` (run the same command again). Destructive verbs (stop, cancel, revoke,
delete, retire, rotate) ask on a terminal and need `--yes` otherwise. Steps that need Drums GPUs (managed training,
endpoint keys, model downloads, task families) say "pending the managed training release" until the workspace has
them.

Workspace administration by key needs scopes that no default key carries: `keys:admin`, `members:read`,
`secrets:read`, `secrets:write`, `billing:read`, `billing:write_caps` (`audit:read` for the audit log). Ask for them by
name, for example `drums login --scopes projects:read,keys:admin`. A key never creates a key with scopes it does not
hold, or one that outlives it. Members are read-only by key, secrets are references only, and billing by key is read
plus the caps; nothing charges a card.

`--project` defaults to `DRUMS_PROJECT`. `tasks add` reads the task file format of the cookbook's
[custom desktop task](https://github.com/Drums-Labs/drums-cookbook/tree/main/examples/custom-desktop-task) recipe
(one environment, one verifier, tasks with an OSWorld `osworld_task` or a `body`): it reuses an environment or verifier
version that matches and adds the next version otherwise, creates the tasks the project lacks, leaves a task with the
same key and content alone, and reports a task whose key exists with other content as a conflict (the API cannot edit
a task). A held-out task's key is sealed by the console, so once the project has held-out tasks, the held-out tasks of
the file are not sent again unless you pass `--held-out` (a held-out key that exists is refused, and refusals pause
task creation in the project). Training runs on your own compute: `train start` and `train get` print the run's `rl-config.toml` and the
commands to run, the same the console shows on the run's page.

Every command takes `--json`: stdout then holds one JSON document (errors too, as `{"error": {...}}`) and messages go
to stderr. Every command that writes takes `--dry-run`: it prints the request it would send (method, path, body) and
sends no write; `tasks add --dry-run` reads the project and lists what it would create.

Exit codes: `0` done; `1` the API refused or could not be reached, or the operation did not fully succeed (`tasks add`
with conflicts or skipped tasks, a `logout` whose revoke failed); `2` bad arguments, a bad task file, or no
credentials. An error names the API's code and request id and adds one line on what to do (`drums login` on a 401, the
missing scope on a 403, `--workspace`/`--project` on a 404, the wait on a 429).

The key is never sent over plain http to a host that is not this machine (`--allow-insecure-http` or
`DRUMS_ALLOW_INSECURE_HTTP=1` to opt in), and redirects are not followed, so the key is never resent elsewhere.

## MCP

Drums publishes one MCP server with 118 tools in three layers: the console (projects, environments, verifiers, tasks,
task set versions, evaluations, training on your compute or Drums GPUs, the run monitor and run report, deployments, endpoint keys, model downloads,
task families, members, secret references, usage, limits, billing caps), the workspace (computers, snapshots,
tasks, task sets, runs, API keys, audit log, app accounts) and the desktop itself (GUI, screenshot, shell, files,
verify, fork, reset). Anything you can do in the console, an agent can do through these tools. It also serves four
resources (`drums://docs/agent-flow`, `drums://docs/task-format`, `drums://docs/training-lessons`,
`drums://docs/scopes`) and three prompts (`eval_a_model`, `train_and_deploy`, `write_a_task`). `create_computer` and
`load_task` take your own tasks too: `task` (a whole task document, as an object or a JSON string), `task_set_id` +
`task_id` (a task of a set registered in the console or with `POST /v1/task-sets`; `list_task_sets` and
`get_task_set` find them), or `task_id` alone (an OSWorld task). `verify` on a computer with no task says so. Two ways
to reach it:

| Transport | Where it runs | Address |
|---|---|---|
| Remote (Streamable HTTP) | inside the gateway | `https://beta.drums.run/gw/mcp` |
| Local (stdio) | `drums mcp` from this package | your machine, talking to `DRUMS_URL` with `DRUMS_TOKEN` |

Both list exactly the same tools with the same schemas (`drums/mcp_tools.json`). Authentication is the workspace
API key in either case; there is no OAuth flow. `drums mcp --print-config` prints the snippet for each client with
a placeholder key, never a real one:

```bash
export DRUMS_URL=https://beta.drums.run/gw
drums mcp --print-config claude
```

```text
claude mcp add --transport http drums https://beta.drums.run/gw/mcp --header "Authorization: Bearer drums_sk_..."
```

```bash
drums mcp --print-config cursor      # ~/.cursor/mcp.json or .cursor/mcp.json
```

```json
{"mcpServers": {"drums": {"url": "https://beta.drums.run/gw/mcp", "headers": {"Authorization": "Bearer drums_sk_..."}}}}
```

```bash
drums mcp --print-config codex       # ~/.codex/config.toml; Codex starts the local server
```

```toml
[mcp_servers.drums]
command = "drums"
args = ["mcp"]
env = { DRUMS_URL = "https://beta.drums.run/gw", DRUMS_TOKEN = "drums_sk_..." }
```

`drums mcp --print-config claude-local` prints the Claude Code line for the local server. Replace `drums_sk_...`
with your key. Treat the client's configuration file like a secret.

The local server:

```bash
drums mcp                        # all tools; desktop tools take computer_id
drums mcp --env COMPUTER_ID      # desktop tools default to this computer
drums mcp --create               # create one computer, bind it, close it on exit (--task FILE loads a task)
```

`drums mcp` is the same as `python -m drums.mcp`. The token comes from `DRUMS_TOKEN`, else `DRUMS_API_KEY`, else the
file named by `DRUMS_TOKEN_FILE`, else `/etc/drums/token`, else the key `drums login` stored; it is never printed and
never appears in an error message. Console tools reach the console at `DRUMS_BASE_URL` (default: the stored login's,
else `https://console.drums.run`) in the workspace `DRUMS_WORKSPACE` (default: the key's own).

Every tool declares its scope; list tools take `limit` and `cursor` and return `next_cursor`; long operations return
an id at once and have a `watch_` tool that waits up to 50 s and says `done: true` at the end; an error names what to
fix (the missing scope on a 403, for example).

### Claude Code plugin

This repository is a Claude Code plugin and its own marketplace:

```text
/plugin marketplace add Drums-Labs/drums-python-sdk
/plugin install drums@drums-labs
```

(or `claude plugin marketplace add Drums-Labs/drums-python-sdk` and `claude plugin install drums@drums-labs` in a
shell). The plugin starts `drums mcp` (install the SDK first: `pip install drums-sdk`, then `drums login`) and adds
four skills: `drums-train-and-deploy` (require a done action, watch for terminal shortcuts, never claim a gain the
held-out intervals do not support), `drums-evals`, `drums-tasks` (checkers proven with near misses) and
`drums-workflow` (desktops). Set `DRUMS_URL` too if you want the desktop tools.

Two rules:

- **`confirm: true`.** The tools marked `destructive` in `mcp_tools.json` (`destroy_computer`, `delete_snapshot`,
  `revoke_api_key`, `cancel_training_run`, `stop_deployment`, `revoke_endpoint_key`, `delete_project` and the other
  cancel, stop, revoke, delete, retire, rotate and restart tools) are refused before any request is sent unless the tool arguments carry `confirm: true`. The
  caller (the agent) supplies that argument; Drums does not prompt anyone. Whether a person approves the call is the
  MCP client's job (Claude Code, Cursor and Codex each have tool-approval settings). `reset` discards a computer's
  desktop state too, but it is not gated.
- **HTTPS only.** The token travels over HTTPS, or over plain HTTP to loopback only (`localhost`, `127.0.0.0/8`,
  `::1`, where a local `drumsd` listens). Any other `http://` URL in `--url` or `DRUMS_URL` is refused before a
  request is sent (`drums.InsecureTransport`; exit 2 from `drums mcp`), with a message naming the host and the
  opt-ins, never the token. To opt in: `drums mcp --allow-insecure-http`, `DRUMS_ALLOW_INSECURE_HTTP=1`, or
  `drums.connect(url, token, allow_insecure_http=True)`. Redirects are followed only to the same origin, at most 5
  hops, with the same check on every hop (`drums.RedirectRefused` otherwise).

Tool list, scopes and examples: [MCP guide](https://docs.drums.run/guides/mcp).

## Async client

`drums.aio` offers the same calls as coroutines. Each `AsyncClient` has its own thread pool (default 1024 threads,
started on demand), so N computers driven with `asyncio.gather` really run N calls at once.

```python
import asyncio

import drums.aio


async def main():
    async with await drums.aio.connect() as client:
        envs = await asyncio.gather(*[client.create(task="e0df059f") for _ in range(8)])
        await asyncio.gather(*[e.step("pyautogui.click(960, 540)") for e in envs])
        rewards = await asyncio.gather(*[e.verify(strict=False) for e in envs])
        print([r.score for r in rewards if r.valid])


asyncio.run(main())
```

## Errors

Every failure is a typed exception under `drums.DrumsError` with `status` (the HTTP status, `0` when there was no
reply), `message` and `body`. Errors about a computer carry its record and gate report.

| Exception | When |
|---|---|
| `AuthError` | 401: missing, wrong, revoked or expired key |
| `InsecureTransport` | refused before any request: a token would travel over plain HTTP off loopback |
| `RedirectRefused` | refused: a redirect to another origin, or more than 5 hops |
| `BadRequest` | 400 or 422: bad task JSON, bad id, `n` out of range |
| `TaskUnsupported` | 422: the task needs the agent itself to act as root; nothing was started |
| `NotFound` | 404: no such computer, template, state or task |
| `EnvGone` | 410: the computer was destroyed (closed, or reaped by its lease); a subclass of `NotFound` |
| `Conflict` | 409: the computer's state does not allow this operation |
| `Quarantined` | 409: the computer is quarantined, so reset, step, save and fork are refused until you `release()` then `reset()` it, or close it (`reason`, `next`); a subclass of `Conflict` |
| `NotQuiescent` | 409: fork or save found no safe moment to capture; nothing was captured |
| `CheckpointStale` | 409: the template's checkpoint predates this runtime; the installer must run again |
| `Overloaded` | 429: rate limited, host full or near its memory limit; nothing was started. Raised after the retries ran out (`retry_after`, `retries`) |
| `DaemonUnavailable` | the server did not answer; after a POST, call `env.refresh()` |
| `CertificateError` | the server's TLS certificate could not be verified (`hint` says how to fix it); a subclass of `DaemonUnavailable` |
| `GuestError` | 502: the desktop's guest did not answer or refused the action |
| `ActionFailed` | the action ran and exited non-zero (`returncode`, `output`, `error`) |
| `EnvFailed` | a create, reset or fork child did not come up ready (`record`, `gates`, `cause`) |
| `RestoreFailed`, `GateFailed`, `TaskSetupFailed` | subclasses of `EnvFailed`: restore failed, a gate failed (quarantined), the task's setup failed |
| `ForkError` | some children failed (`ok`, `failed`, `state`) |
| `BatchError` | some of `create_many` failed (`ok`, `failed`) |
| `InvalidEpisode` | `verify()` on an invalid episode (`reward` attached); do not train on it |
| `CheckerError` | the checker raised or could not run (`reward` attached) |

Every gateway error reply carries a `request_id` (`gw_...`); include it when you report a problem. Full table with
causes and fixes: [errors](https://docs.drums.run/reference/errors).

## Configuration

| Variable | Read by | Meaning |
|---|---|---|
| `DRUMS_URL` | SDK, `drums mcp` | the gateway or `drumsd` URL. Default `http://127.0.0.1:7070` |
| `DRUMS_TOKEN` | SDK, `drums mcp` | the API key (`drums_sk_...`); sent as `Authorization: Bearer` |
| `DRUMS_TOKEN_FILE` | `drums mcp` | a file holding the token, read when `DRUMS_TOKEN` is unset; then `/etc/drums/token` |
| `DRUMS_ALLOW_INSECURE_HTTP` | SDK, `drums mcp` | `1` sends the token over plain HTTP to a host that is not loopback |
| `DRUMS_RETRY_MAX_WAIT_S` | SDK, `drums mcp` | seconds a call may spend waiting out 429 replies (default 60; `drums mcp` 10); `0` turns the retries off |
| `DRUMSD_URL` | SDK | older name for `DRUMS_URL`, read when `DRUMS_URL` is unset |
| `DRUMS_API_KEY` | `drums` console commands | an API key; overrides the key `drums login` stored |
| `DRUMS_BASE_URL` | `drums` console commands | the console. Default: the logged-in one, else `https://console.drums.run` |
| `DRUMS_WORKSPACE`, `DRUMS_PROJECT` | `drums` console commands | default `--workspace` and `--project` |
| `DRUMS_CONFIG_HOME` | `drums` console commands | where `credentials.json` lives |

`drums.connect(url, token, timeout=900, retry_s=60, check=True, close_on_exit=True, handle_signals=True,
allow_insecure_http=None, retry=None)` takes the same values as arguments. In CI, store the key in the secret store and expose
it only as `DRUMS_TOKEN` to the job that needs it ([API keys guide](https://docs.drums.run/guides/api-keys)).

## Development

```bash
git clone https://github.com/Drums-Labs/drums-python-sdk.git
cd drums-python-sdk
python3 -m unittest discover -s tests -v
```

The tests run against a fake gateway on `127.0.0.1` and need no account or network. CI runs them on Python 3.9,
3.10, 3.11, 3.12 and 3.13 on every push and pull request, then builds the package and runs `twine check --strict`;
the release workflow installs the built wheel into a clean venv on the same five versions and runs the suite against
it. To do the same locally:

```bash
python3 -m pip install --upgrade build twine
python3 -m build
python3 -m twine check --strict dist/*
```

Please read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.

## Upgrading from 0.3

Nothing breaks: every 0.3 call keeps its signature and meaning, and no dependency is added. What changes when you
upgrade to 0.4.0:

- **429 replies are retried** (up to 60 s of waiting per call, honouring `Retry-After`) instead of raising at once.
  If your trainer has its own backoff around `Overloaded`, keep it or set `DRUMS_RETRY_MAX_WAIT_S=0` for the 0.3
  behaviour.
- **Desktop tokens** are used by themselves when the gateway asks for them; keep passing your API key as before.
- **New:** `client.run(name, kind="training", ...)` (your training loop as a run in the console),
  `drums preflight` / `drums.preflight(...)`, `drums.RetryPolicy`, `drums.CertificateError`, `drums.RunNotSupported`,
  and in `drums mcp` custom tasks by `task_set_id` + `task_id` plus `list_task_sets` and `get_task_set`.
- `client.run(<run uuid>)` with nothing else still returns the run's record, as in 0.3.

Details per change: [CHANGELOG.md](CHANGELOG.md).

## Versioning and changelog

Versions follow `MAJOR.MINOR.PATCH`. While the major version is 0, a minor release may change an interface and says
so in [CHANGELOG.md](CHANGELOG.md), which lists every release with the runtime version it was built against. The
package version is `drums.__version__`; `drums version` prints it. Releases are tagged `vX.Y.Z` and published to
PyPI by the [release workflow](.github/workflows/release.yml) with Trusted Publishing; see [RELEASE.md](RELEASE.md).

## Security

Report a vulnerability privately through
[GitHub's private reporting form](https://github.com/Drums-Labs/drums-python-sdk/security/advisories/new) or to
security@drums.run, not in a public issue. [SECURITY.md](SECURITY.md) has the supported versions, the response time
and the known limitations of the runtime the SDK talks to.

## Contributing

Bug reports and pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) covers the setup, the tests, the
sign-off and what a pull request needs. The project follows the [Contributor Covenant](CODE_OF_CONDUCT.md).

## License

[Apache License 2.0](LICENSE).

## Status

Beta. The `Client` and `Env` methods used in this README, the error classes and the environment variables are
stable within 0.x: a change to any of them is listed in the changelog with a migration note. Stable: create, step,
observe, screenshot, save, fork, reset, verify, close; the MCP tool list and its `confirm` rule; the transport
rules. Not yet stable: `Client.runs`/`create_run` (the gateway's run endpoints are new), `HybridTools` (the browser
tools need Chrome started with a DevTools port), and `Reward.trusted` on runtimes that send no audit (it is `None`
there).
