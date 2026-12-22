# Development, versioning and upgrades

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

Please read [CONTRIBUTING.md](../CONTRIBUTING.md) before opening a pull request.

## Versioning and changelog

Versions follow `MAJOR.MINOR.PATCH`. While the major version is 0, a minor release may change an interface and says
so in [CHANGELOG.md](../CHANGELOG.md), which lists every release with the runtime version it was built against. The
package version is `drums.__version__`; `drums version` prints it. Releases are tagged `vX.Y.Z` and published to
PyPI by the [release workflow](../.github/workflows/release.yml) with Trusted Publishing; see [RELEASE.md](../RELEASE.md).

## Status

Beta. The `Client` and `Env` methods used in this README, the error classes and the environment variables are
stable within 0.x: a change to any of them is listed in the changelog with a migration note. Stable: create, step,
observe, screenshot, save, fork, reset, verify, close; the MCP tool list and its `confirm` rule; the transport
rules. Not yet stable: `Client.runs`/`create_run` (the gateway's run endpoints are new), `HybridTools` (the browser
tools need Chrome started with a DevTools port), and `Reward.trusted` on runtimes that send no audit (it is `None`
there).

## Upgrading

No release since 0.3 removes a call or changes a signature. What you may notice is below; every release's details
are in [CHANGELOG.md](../CHANGELOG.md).

### From 0.5 to 0.6.6

- **First runtime dependency: `certifi`** (0.6.6). HTTPS is verified against certifi's bundle plus the system store,
  so python.org's macOS Python works as installed. `SSL_CERT_FILE` or `REQUESTS_CA_BUNDLE`, when set, is the only
  bundle trusted. A certificate that isn't trusted raises `CertificateError` at once, without 0.6.0's retry.
- **`drums.connect()` uses the key `drums login` stored** when neither `DRUMS_TOKEN` nor `DRUMS_API_KEY` is set (0.6.0).
- **`drums train create`:** `--gpu-cap-usd` left out is no longer 150; the server's default applies, 300 USD today
  (0.6.3). With `--managed`, the console sizes the run's desktops unless you pass `--desktops` (0.6.3). On a console
  older than 2026-12-10, a 0.8B or 2B run needs `--adapter lora` (0.6.4).
- **New:** `drums mcp` grew from 40 to 118 tools, each with a `drums` command (0.6.0 to 0.6.5), plus the run monitor
  and run report (0.6.1) and the Claude Code plugin (0.6.0).

### From 0.4 to 0.5

- **`Quarantined`**, a subclass of `Conflict`, is raised for the 409 a quarantined env gives to reset, step, save
  and fork. `except Conflict` still catches it.
- **New:** the `drums` command line drives the console (`drums login`, projects, tasks, evaluations, training runs).

### From 0.3 to 0.4

Every 0.3 call keeps its signature and meaning, and 0.4 adds no dependency. What changes when you upgrade to 0.4.0:

- **429 replies are retried** (up to 60 s of waiting per call, honouring `Retry-After`) instead of raising at once.
  If your trainer has its own backoff around `Overloaded`, keep it or set `DRUMS_RETRY_MAX_WAIT_S=0` for the 0.3
  behaviour.
- **Desktop tokens** are used by themselves when the gateway asks for them; keep passing your API key as before.
- **New:** `client.run(name, kind="training", ...)` (your training loop as a run in the console),
  `drums preflight` / `drums.preflight(...)`, `drums.RetryPolicy`, `drums.CertificateError`, `drums.RunNotSupported`,
  and in `drums mcp` custom tasks by `task_set_id` + `task_id` plus `list_task_sets` and `get_task_set`.
- `client.run(<run uuid>)` with nothing else still returns the run's record, as in 0.3.
