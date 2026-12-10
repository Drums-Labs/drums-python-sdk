"""Every MCP tool has a first-class CLI command. A new tool fails here until it gets a verb (a VERBS row, or a line in
HANDWRITTEN for a command written by hand), or a line in TOOL_ONLY that says why the shell does not need one."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from drums import _verbs, cli, mcp  # noqa: E402

TS = "5e7a0c1d-0000-4000-8000-000000000001"

# tools whose command is written by hand (not a VERBS row): tool -> the command that does the same thing
HANDWRITTEN = {
    "whoami": "drums whoami",
    "list_projects": "drums projects list",
    "get_project": "drums projects get",
    "create_project": "drums projects create",
    "list_project_tasks": "drums tasks list",
    "create_project_task": "drums tasks add",
    "list_task_set_versions": "drums task-sets versions",
    "list_eval_reports": "drums evals list",
    "cancel_eval_report": "drums evals cancel",
    "list_training_runs": "drums train list",
    "cancel_training_run": "drums train cancel",
    "list_api_keys": "drums keys list",
    "create_api_key": "drums keys create",
    "revoke_api_key": "drums keys revoke",
    "list_endpoint_keys": "drums keys list",          # --deployment
    "create_endpoint_key": "drums keys create",       # --deployment
    "revoke_endpoint_key": "drums keys revoke",       # --deployment
    "list_base_models": "drums models list",          # --base
    "list_custom_models": "drums models list",
    "add_custom_model": "drums models add",
    "get_model_download": "drums model download",
    "read_audit_log": "drums audit",
    "list_computers": "drums desktops list",
    "create_computer": "drums desktops create",
    "get_computer": "drums desktops show",
    "destroy_computer": "drums desktops destroy",
    "screenshot": "drums desktops screenshot",
    "shell": "drums desktops exec",
}

# tools the shell does not need a command for: tool -> why. Keep it short; every line is a gap someone chose.
TOOL_ONLY: dict = {}


def commands() -> set:
    return {c["command"] for c in _verbs.describe(cli.build_parser())}


def verb_commands() -> dict:
    return {t: f"drums {g}" + (f" {v}" if v else "") for g, v, t, _h, _s in _verbs.VERBS if t}


class ParityTests(unittest.TestCase):
    def test_every_tool_has_a_command_or_a_reason(self):
        tools = {t["name"] for t in mcp.catalogue()["tools"]}
        covered = set(verb_commands()) | set(HANDWRITTEN) | set(TOOL_ONLY)
        self.assertEqual(sorted(tools - covered), [], "MCP tools with no CLI command: add a VERBS row, a HANDWRITTEN line, "
                                                    "or a TOOL_ONLY line with the reason")

    def test_the_lists_name_real_tools_and_real_commands(self):
        tools = {t["name"] for t in mcp.catalogue()["tools"]}
        have = commands()
        for name, cmd in {**verb_commands(), **HANDWRITTEN}.items():
            self.assertIn(name, tools | set(_verbs.API_KEY_ROUTES), f"{name} is not in the catalogue")
            self.assertIn(cmd, have, f"{name}: no command {cmd!r}")
        self.assertEqual(sorted(set(TOOL_ONLY) - tools), [])
        self.assertEqual(sorted(set(HANDWRITTEN) & set(verb_commands())), [], "a tool is both a VERBS row and HANDWRITTEN")
        self.assertEqual(sorted(set(TOOL_ONLY) & (set(HANDWRITTEN) | set(verb_commands()))), [])
        for name, why in TOOL_ONLY.items():
            self.assertGreater(len(why.split()), 4, f"{name}: say why it has no command")


class GatewayVerbTests(unittest.TestCase):
    """Workspace and desktop tools run through the MCP server's own code, against the gateway at --url."""

    def setUp(self):
        self.calls = []
        self.reply = {"ok": True}

        def call(server, name, args):
            self.calls.append((name, dict(args)))
            return [{"type": "text", "text": json.dumps(self.reply)}]
        self.home = tempfile.mkdtemp()
        env = {"DRUMS_API_KEY": "drums_test_key", "DRUMS_BASE_URL": "http://127.0.0.1:9", "DRUMS_WORKSPACE": "ws",
               "DRUMS_URL": "http://127.0.0.1:9/gw", "DRUMS_CONFIG_HOME": self.home}
        for p in (mock.patch.object(mcp.Server, "call", call), mock.patch.object(_verbs, "_desktop_client", lambda ctx: object()),
                  mock.patch.dict(os.environ, env)):
            p.start()
            self.addCleanup(p.stop)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch("sys.stdin.isatty", return_value=False):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_reads_and_writes_reach_their_tool(self):
        spec = os.path.join(self.home, "spec.json")
        with open(spec, "w") as f:
            json.dump({"name": "r", "kind": "scripted"}, f)
        src = os.path.join(self.home, "a.txt")
        with open(src, "w") as f:
            f.write("hello")
        cases = [
            (["desktops", "templates"], "list_templates", {}),
            (["desktops", "tasks", "--domain", "os", "--limit", "5"], "list_tasks", {"domain": "os", "limit": 5}),
            (["desktops", "load", "c1", "--task-set", TS, "--task-id", "t1"], "load_task", {"computer_id": "c1", "task_set_id": TS, "task_id": "t1"}),
            (["desktops", "fork", "c1", "--n", "3"], "fork", {"computer_id": "c1", "n": 3}),
            (["desktops", "write-file", "c1", "/tmp/a.txt", "--from", src], "write_file", {"computer_id": "c1", "path": "/tmp/a.txt", "content": "hello"}),
            (["desktops", "open-url", "c1", "https://example.com"], "browser_open", {"computer_id": "c1", "url": "https://example.com"}),
            (["snapshots", "create", "c1", "--name", "s"], "create_snapshot", {"computer_id": "c1", "name": "s"}),
            (["runs", "create", "--spec", "@" + spec], "create_run", {"spec": {"name": "r", "kind": "scripted"}}),
            (["runs", "eval-show", "r1"], "get_evaluation", {"run_id": "r1"}),
            (["app-accounts", "request-managed", "--app", "notion"], "request_managed_account", {"app": "notion"}),
        ]
        for argv, tool, args in cases:
            self.calls.clear()
            code, out, err = self.run_cli(*argv, "--json")
            self.assertEqual(code, 0, f"{argv}: {err}")
            self.assertEqual(self.calls, [(tool, args)], argv)
            self.assertEqual(json.loads(out), {"ok": True})

    def test_destructive_needs_yes_and_dry_run_sends_nothing(self):
        code, out, err = self.run_cli("snapshots", "delete", "s1")
        self.assertEqual(code, 2)
        self.assertIn("--yes", err)
        self.assertEqual(self.calls, [])
        code, out, err = self.run_cli("snapshots", "create", "c1", "--dry-run", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.calls, [])
        code, out, err = self.run_cli("snapshots", "delete", "s1", "--yes")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.calls, [("delete_snapshot", {"snapshot_id": "s1", "confirm": True})])

    def test_a_tool_error_is_the_tools_own_message(self):
        def fail(server, name, args):
            raise mcp.ToolError("no such computer c9")
        with mock.patch.object(mcp.Server, "call", fail):
            code, out, err = self.run_cli("desktops", "verify", "c9")
        self.assertEqual(code, 1)
        self.assertIn("no such computer c9", err)


if __name__ == "__main__":
    unittest.main()
