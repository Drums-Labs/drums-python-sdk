# The `drums` command

`pip install drums-sdk` installs the `drums` command. Besides `drums mcp` and `drums preflight` it drives the console:
projects, tasks, task sets, evals, training and your own models, through the console's project API.

## Log in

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

## Commands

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
