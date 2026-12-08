"""The `drums` command.

    drums mcp [--env ID] [--url URL] [--create] [--task FILE]     # the MCP server on stdio (== python -m drums.mcp)
    drums mcp --print-config claude|claude-local|cursor|codex      # a client config snippet (placeholders, never a key)
    drums preflight --desktops N --hours H [--model-gpus 2:6] [--task-set ID] [--json]   # can this run start? (exit 1: no)
    drums version

    drums login [--base-url URL] [--workspace SLUG] [--no-browser]   # device login: approve in the browser, a scoped expiring key is stored
    drums whoami | logout
    drums projects list|get|create   tasks list|add   task-sets versions   evals open|list|get|cancel
    drums train start|list|get|cancel   models list|add
    (every command takes --json; every command that writes takes --dry-run; see drums/_commands.py)
"""
from __future__ import annotations

import argparse
import os
import sys

from . import __version__

PLACEHOLDER_URL = "<GATEWAY_URL>"
PLACEHOLDER_KEY = "drums_sk_..."
CLIENTS = ("claude", "claude-local", "cursor", "codex")


def gateway_url(url: str | None = None) -> str:
    """--url, else $DRUMS_URL, else the placeholder <GATEWAY_URL>. Never a token."""
    u = (url or os.environ.get("DRUMS_URL") or "").strip().rstrip("/")
    return u or PLACEHOLDER_URL


def print_config(client: str, url: str | None = None) -> str:
    """The config snippet for one MCP client. The key is always the placeholder `drums_sk_...`: paste your own."""
    g = gateway_url(url)
    if client == "claude":
        return (f'claude mcp add --transport http drums {g}/mcp --header "Authorization: Bearer {PLACEHOLDER_KEY}"\n')
    if client == "claude-local":
        return f"claude mcp add drums -e DRUMS_URL={g} -e DRUMS_TOKEN={PLACEHOLDER_KEY} -- drums mcp\n"
    if client == "cursor":
        return ('{"mcpServers": {"drums": {"url": "' + g + '/mcp", "headers": {"Authorization": "Bearer ' + PLACEHOLDER_KEY + '"}}}}\n')
    if client == "codex":
        return ("[mcp_servers.drums]\n"
                'command = "drums"\n'
                'args = ["mcp"]\n'
                'env = { DRUMS_URL = "' + g + '", DRUMS_TOKEN = "' + PLACEHOLDER_KEY + '" }\n')
    raise ValueError(f"unknown client {client!r}; one of {', '.join(CLIENTS)}")


def build_parser() -> argparse.ArgumentParser:
    from .mcp import add_arguments
    ap = argparse.ArgumentParser(prog="drums", description="Drums: isolated desktops for computer-use agents.")
    sub = ap.add_subparsers(dest="command", metavar="command")
    add_arguments(sub.add_parser("mcp", help="run the MCP server on stdio (or print a client config with --print-config)"))
    from ._preflight import add_arguments as preflight_arguments
    preflight_arguments(sub.add_parser("preflight", help="check that the gateway, key and workspace can carry N desktops for H hours"))
    sub.add_parser("version", help="print the SDK version")
    from ._commands import add_commands
    add_commands(sub)
    return ap


def main(argv=None) -> int:
    ap = build_parser()
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if a.command == "version":
        sys.stdout.write(f"drums {__version__}\n")
        return 0
    if a.command == "preflight":
        from ._preflight import run as preflight_run
        return preflight_run(a, sys.stdout, sys.stderr)
    if getattr(a, "func", False) is not False:
        from ._commands import run as run_command
        return run_command(a)
    if a.command == "mcp":
        from .mcp import run
        return run(a)
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
