# MCP server and Claude Code plugin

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

## Claude Code plugin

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
