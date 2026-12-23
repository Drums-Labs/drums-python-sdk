# drums-sdk

[![PyPI](https://img.shields.io/pypi/v/drums-sdk)](https://pypi.org/project/drums-sdk/)
[![CI](https://github.com/Drums-Labs/drums-python-sdk/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Drums-Labs/drums-python-sdk/actions/workflows/ci.yml)

The Python client for [Drums](https://drums.run), which runs isolated Linux desktops for training and evaluating
computer-use agents. Use it to create a desktop, act on it, fork or reset it, and score it with the task's checker.
The same package installs the `drums` command line tool and an MCP server.

It works with Drums Cloud or with a [drumsd](https://github.com/Drums-Labs/drumsd) host you run yourself. It needs
Python 3.9+; its one dependency is certifi, for TLS certificates that work on every Python (python.org's
macOS Python ships without them).

## Install

```bash
pip install drums-sdk
```

The import name is `drums`.

## Quickstart

Drums Cloud is invite-only until January 2027 ([request access](https://console.drums.run/request-access)). With an
invite, create an API key under **API Keys** in the [console](https://console.drums.run):

```bash
export DRUMS_URL=https://beta.drums.run/gw
export DRUMS_TOKEN=drums_sk_...
```

This starts a desktop on OSWorld task `e0df059f` (rename a folder on the Desktop), solves it with a shell command,
and checks the result:

```python
import drums

with drums.connect() as client:                            # reads DRUMS_URL and DRUMS_TOKEN
    with client.create(task="e0df059f", ttl=900) as env:   # ttl: lifetime in seconds
        env.wait_valid()
        open("screen.png", "wb").write(env.screenshot())
        env.step("pyautogui.click(960, 540)")              # a string is pyautogui code
        env.step({"type": "execute", "shell": True,
                  "command": "mv ~/Desktop/todo_list_Jan_1 ~/Desktop/todo_list_Jan_2"})
        reward = env.verify(strict=False)
        print("score", reward.score, "valid", reward.valid)
```

```text
score 1 valid True
```

Only train on a score when `valid` is `True`. An invalid episode means the desktop itself broke (a failed restore,
a crashed app), not that the agent failed. With the default `strict=True`, `verify()` raises
`drums.InvalidEpisode` instead of returning that score. The desktop is destroyed when the `with` block ends.

## What else it does

- **Fork, save and reset.** `env.fork(4)` makes four copies of a running desktop, for group rollouts.
  [Python API](https://github.com/Drums-Labs/drums-python-sdk/blob/main/docs/python-api.md) ·
  [snapshots and forks](https://console.drums.run/docs/concepts/snapshots-and-forks)
- **Async.** `drums.aio` has the same calls as coroutines, for driving many desktops at once.
- **Command line.** `drums login`, then manage projects, tasks, evaluations and training runs from a terminal.
  `drums preflight` checks that your key and workspace can carry a run before you start one.
  [CLI](https://github.com/Drums-Labs/drums-python-sdk/blob/main/docs/cli.md) ·
  [CLI guide](https://console.drums.run/docs/guides/cli)
- **MCP.** `drums mcp` gives Claude Code, Cursor, Codex and other MCP clients the same tools as the console.
  This repo is also a Claude Code plugin.
  [MCP](https://github.com/Drums-Labs/drums-python-sdk/blob/main/docs/mcp.md) ·
  [MCP guide](https://console.drums.run/docs/guides/mcp)
- **Train with River or Tinker.** `drums.trainers` turns a Drums task set into an environment for
  `river_client.rl` (`pip install "drums-sdk[river]"`) or tinker-cookbook (`pip install "drums-sdk[tinker]"`): one
  desktop per attempt, the task's checker as the reward, and rewards the audit does not trust left out of training.
  `python examples/trainers/scripted_rollout.py --fake` runs both without an account.
- **Errors.** Every failure is a typed exception under `drums.DrumsError`.
  [Errors reference](https://console.drums.run/docs/reference/errors)

Full SDK reference: [console.drums.run/docs/reference/python-sdk](https://console.drums.run/docs/reference/python-sdk).

## Development

```bash
python3 -m unittest discover -s tests -v
```

The tests run against a local fake server and need no account or network. Before opening a pull request, read
[CONTRIBUTING.md](https://github.com/Drums-Labs/drums-python-sdk/blob/main/CONTRIBUTING.md). Release notes are in
[CHANGELOG.md](https://github.com/Drums-Labs/drums-python-sdk/blob/main/CHANGELOG.md); versioning and upgrade notes
are in [docs/development.md](https://github.com/Drums-Labs/drums-python-sdk/blob/main/docs/development.md).

Report security issues privately, as described in
[SECURITY.md](https://github.com/Drums-Labs/drums-python-sdk/blob/main/SECURITY.md).

## License

[Apache-2.0](https://github.com/Drums-Labs/drums-python-sdk/blob/main/LICENSE)
