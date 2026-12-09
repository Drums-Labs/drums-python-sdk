# Python API

Reference for the `drums` package. The hosted version, generated from the code, is the [SDK reference](https://docs.drums.run/reference/python-sdk).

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
new = client.create_run(request, idempotency_key="nightly-2026-11-13")   # request: the body the console shows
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
