"""The console tools of `drums mcp` against a fake console: every `layer: console` tool reaches its route with the right
method, path, query and body; scopes, the managed-training gate, confirm, watches, paging, billing caps, the project
read tools, compare_reports, resources and prompts. The catalogue is the same file the gateway serves."""
import base64
import io
import json
import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from drums import _console_tools, mcp  # noqa: E402
from drums.console import ConsoleClient  # noqa: E402
from fake_console import KEY, WS, Fake, Server  # noqa: E402

UUID = "0b5c2a52-77a0-4c0e-9a39-0a7a0f3c1d10"
UUID_RX = re.compile(r"^\^\[0-9a-fA-F\]")


def sample(schema: dict, name: str):
    """A value that satisfies `schema` (the subset mcp_tools.json uses)."""
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    t = schema.get("type")
    if t == "string":
        pat = schema.get("pattern") or ""
        if "0-9a-fA-F" in pat:
            return UUID
        if name == "repo":
            return "Qwen/Qwen3.5-0.8B"
        if name == "family":
            return "files_rename"
        if name == "key":
            return "endpoint_errors"
        if name == "name" and "a-z0-9_-" in pat:
            return "openai-key"
        if pat:
            return "abc-1"
        return "invoices" if name == "project" else "x"
    if t == "integer":
        return max(schema.get("minimum", 1), 1) if name != "seed" else 0
    if t == "number":
        return max(schema.get("minimum", 1), 1)
    if t == "boolean":
        return True
    if t == "array":
        return [sample(schema.get("items", {"type": "string"}), name)]
    if t == "object":
        return {"kind": "hosted"}
    return "x"


def required_args(tool: dict) -> dict:
    s = tool["inputSchema"]
    return {k: sample(s["properties"][k], k) for k in s.get("required", [])}


class ConsoleToolsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = Server().__enter__()
        cls.tools = {t["name"]: t for t in mcp.load_tools()}
        cls.cat_dir = tempfile.mkdtemp()

    @classmethod
    def tearDownClass(cls):
        cls.fake.__exit__()

    def setUp(self):
        Fake.reset()
        self.slept = []
        _console_tools.SLEEP = lambda s: self.slept.append(s)
        clock = [0.0]

        def tick():
            clock[0] += 1.0
            return clock[0]
        _console_tools.CLOCK = tick
        self.ct = _console_tools.ConsoleTools(client_factory=lambda: ConsoleClient(self.fake.url, KEY), workspace=WS)
        self.srv = mcp.Server(None, console=self.ct)

    def call(self, name, args):
        r = self.srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})["result"]
        c = r["content"][0]
        if r["isError"]:
            return True, c["text"]
        return False, (json.loads(c["text"]) if c["type"] == "text" else c)

    # every console tool -----------------------------------------------------------------------------------------------
    def test_every_console_tool_reaches_its_route(self):
        Fake.managed = True
        console = [t for t in self.tools.values() if t["layer"] == "console"]
        self.assertGreaterEqual(len(console), 60)
        for t in console:
            with self.subTest(tool=t["name"]):
                Fake.log.clear()
                if t.get("handler") == "billing_caps":
                    args = {"monthly_limit_cents": 5000}
                elif t["name"] == "start_training_run":
                    args = dict(required_args(t), compute_target="own_modal", base_model="qwen3.5-27b")
                else:
                    args = required_args(t)
                if t.get("handler") == "image":
                    Fake.replies[t["name"]] = b"\x89PNG\r\n\x1a\n" + b"0" * 16
                if t.get("handler") == "text":
                    Fake.replies[t["name"]] = b'{"a":1}\n{"b":2}\n'
                err, out = self.call(t["name"], args)
                self.assertFalse(err, out)
                req = [x for x in Fake.log if t["name"] in x["tools"]]
                self.assertTrue(req, f"{t['name']} sent no request to its route: {Fake.log}")
                r = req[-1]
                self.assertEqual(r["method"], t["http"]["method"])
                want = t["http"]["path"].replace("{workspace}", WS if "/-/projects/-/key" not in t["http"]["path"] else "-")
                for k, v in args.items():
                    want = want.replace("{" + k + "}", str(v))
                self.assertEqual(r["path"], want)
                self.assertEqual(r["auth"], f"Bearer {KEY}")
                for k in t["http"].get("query", []):
                    if k in args:
                        self.assertEqual(r["query"].get(k), str(args[k]))
                if t["http"]["method"] in ("POST", "PATCH", "DELETE"):
                    self.assertIsInstance(r["body"], dict, "writes always send a JSON body")
                    self.assertNotIn("confirm", r["body"])
                    self.assertNotIn("project", r["body"])
                    for k in t["http"].get("body", []):
                        if k in args:
                            self.assertEqual(r["body"][k], args[k])

    def test_destructive_tools_refuse_without_confirm_and_send_nothing(self):
        for t in self.tools.values():
            if not t.get("destructive") or t["layer"] != "console":
                continue
            with self.subTest(tool=t["name"]):
                Fake.log.clear()
                args = {k: v for k, v in required_args(t).items() if k != "confirm"}
                err, text = self.call(t["name"], args)
                self.assertTrue(err)
                self.assertIn("confirm: true", text)
                self.assertEqual(Fake.log, [])

    def test_every_tool_declares_scope_and_strict_schema(self):
        for t in self.tools.values():
            with self.subTest(tool=t["name"]):
                self.assertIn("scope", t)
                self.assertFalse(t["inputSchema"].get("additionalProperties", True))
                self.assertGreater(len(t["description"]), 40)
                if t["layer"] == "console" and t["scope"] is None:
                    self.assertEqual(t["name"], "whoami")

    def test_a_missing_scope_names_the_scope_and_the_fix(self):
        Fake.scopes = {"projects:read"}
        err, text = self.call("create_eval_report", {"project": "invoices", "task_set_version_id": UUID, "subject": {"kind": "base_model", "base_model_id": UUID}})
        self.assertTrue(err)
        self.assertIn("evals:write", text)
        self.assertIn("Fix:", text)
        self.assertIn("req_fake", text)

    # managed training gate --------------------------------------------------------------------------------------------
    def test_gated_tools_say_pending_until_the_workspace_has_managed_training(self):
        for name in ("create_endpoint_key", "list_model_exports", "get_model_download", "request_task_family"):
            t = self.tools[name]
            err, text = self.call(name, required_args(t))
            self.assertTrue(err, name)
            self.assertIn("pending the managed training release", text)
        Fake.managed = True
        err, out = self.call("create_endpoint_key", {"project": "p", "deployment_id": UUID, "name": "prod"})
        self.assertFalse(err, out)

    def test_gated_tool_on_a_console_without_the_route_says_pending(self):
        Fake.managed = True
        Fake.replies["get_model_download"] = (404, {"code": "not_found", "error": "no such route"})
        err, text = self.call("get_model_download", {"project": "p", "export_id": UUID})
        self.assertTrue(err)
        self.assertIn("pending the managed training release", text)

    def test_start_training_run_managed_gate(self):
        base = {"project": "p", "name": "r1", "task_set_version_id": UUID, "base_model": "qwen3.5-27b",
                "config": {"algorithm": "grpo"}, "compute_target": "drums_managed",
                "managed": {"validation_version_id": UUID, "heldout_version_id": UUID, "gpu_cap_usd": 150}}
        Fake.replies["start_training_run"] = (403, {"code": "feature_disabled", "error": "off", "details": {"feature": "managed_training"}})
        err, text = self.call("start_training_run", base)
        self.assertTrue(err)
        self.assertIn("pending the managed training release", text)
        # a console from before the managed release refuses the unknown field
        Fake.replies["start_training_run"] = (400, {"code": "invalid_request", "error": "invalid body: managed Unrecognized key"})
        err, text = self.call("start_training_run", base)
        self.assertIn("pending the managed training release", text)
        # own compute: the error is the console's own, not the gate
        Fake.replies["start_training_run"] = (400, {"code": "invalid_request", "error": "config.budget required"})
        err, text = self.call("start_training_run", dict(base, compute_target="own_modal", managed=None))
        self.assertTrue(err)
        self.assertNotIn("pending", text)
        err, text = self.call("start_training_run", dict(base, compute_target="own_modal"))
        self.assertIn("only for compute_target drums_managed", text)
        Fake.replies["start_training_run"] = {"id": UUID, "status": "queued", "managed": {"phase": "queued", "queue_position": 2}}
        err, out = self.call("start_training_run", base)
        self.assertFalse(err, out)
        self.assertEqual(Fake.log[-1]["body"]["managed"]["gpu_cap_usd"], 150)

    # watches ----------------------------------------------------------------------------------------------------------
    def test_watch_eval_report_returns_on_change_and_on_the_end(self):
        Fake.replies["watch_eval_report"] = [{"id": UUID, "status": "running", "attempts_valid": 1},
                                             {"id": UUID, "status": "running", "attempts_valid": 1},
                                             {"id": UUID, "status": "running", "attempts_valid": 3},
                                             {"id": UUID, "status": "completed", "attempts_valid": 6, "success_rate": 0.5, "ci_low": 0.2, "ci_high": 0.8}]
        err, out = self.call("watch_eval_report", {"project": "p", "report_id": UUID, "timeout_s": 30})
        self.assertFalse(out["done"])
        self.assertTrue(out["changed"])
        self.assertEqual(out["attempts_valid"], 3)
        self.assertIn("again", out["next"])
        err, out = self.call("watch_eval_report", {"project": "p", "report_id": UUID})
        self.assertTrue(out["done"])
        self.assertEqual(out["success_rate"], 0.5)
        self.assertNotIn("next", out)

    def test_watch_times_out_without_change(self):
        Fake.replies["watch_training_run"] = [{"id": UUID, "status": "running", "managed": {"phase": "training", "queue_position": 0}}]
        err, out = self.call("watch_training_run", {"project": "p", "run_id": UUID, "timeout_s": 5})
        self.assertFalse(err, out)
        self.assertFalse(out["done"])
        self.assertFalse(out["changed"])
        self.assertEqual(out["managed_phase"], "training")
        self.assertTrue(self.slept)

    def test_watch_deployment_done_when_live(self):
        Fake.replies["watch_deployment"] = {"id": UUID, "status": "live", "endpoint_url": "https://m.drums.run/v1", "served_by_drums": True}
        err, out = self.call("watch_deployment", {"project": "p", "deployment_id": UUID})
        self.assertTrue(out["done"])
        self.assertEqual(out["endpoint_url"], "https://m.drums.run/v1")

    # paging, text, image, caps ----------------------------------------------------------------------------------------
    def test_client_paging(self):
        Fake.replies["list_deployments"] = {"items": [{"id": i} for i in range(7)]}
        err, out = self.call("list_deployments", {"project": "p", "limit": 3})
        self.assertEqual([x["id"] for x in out["items"]], [0, 1, 2])
        self.assertEqual(out["next_cursor"], "o:3")
        self.assertEqual(out["total"], 7)
        err, out = self.call("list_deployments", {"project": "p", "limit": 3, "cursor": "o:6"})
        self.assertEqual([x["id"] for x in out["items"]], [6])
        self.assertIsNone(out["next_cursor"])
        err, text = self.call("list_deployments", {"project": "p", "cursor": "bogus"})
        self.assertTrue(err)

    def test_server_paging_passes_limit_and_cursor(self):
        Fake.replies["list_project_tasks"] = {"items": [], "next_cursor": "c2"}
        err, out = self.call("list_project_tasks", {"project": "p", "split": "train", "limit": 10, "cursor": "c1"})
        self.assertEqual(Fake.log[-1]["query"], {"split": "train", "limit": "10", "cursor": "c1"})
        self.assertEqual(out["next_cursor"], "c2")

    def test_export_is_text_and_frame_is_an_image(self):
        Fake.replies["export_task_set_version"] = b'{"a":1}\n{"b":2}\n'
        err, out = self.call("export_task_set_version", {"project": "p", "version_id": UUID})
        self.assertEqual(out["lines"], 2)
        webp = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"0" * 8
        Fake.replies["get_training_episode_frame"] = webp
        err, out = self.call("get_training_episode_frame", {"project": "p", "run_id": UUID, "episode_id": UUID, "index": 0})
        self.assertEqual(out["type"], "image")
        self.assertEqual(out["mimeType"], "image/webp")
        self.assertEqual(base64.b64decode(out["data"]), webp)

    def test_billing_caps_set_and_clear_and_never_touch_reload(self):
        err, out = self.call("set_billing_caps", {"monthly_limit_cents": 50000, "clear": ["spend_alert_cents"]})
        self.assertFalse(err, out)
        self.assertEqual(Fake.log[-1]["body"], {"monthly_limit_cents": 50000, "spend_alert_cents": None})
        err, text = self.call("set_billing_caps", {})
        self.assertTrue(err)
        err, text = self.call("set_billing_caps", {"auto_reload": True})
        self.assertTrue(err)
        self.assertIn("unknown field 'auto_reload'", text)

    def test_secret_value_cannot_be_passed(self):
        err, text = self.call("create_secret_ref", {"name": "openai-key", "allowed_hosts": ["api.openai.com"], "value": "sk-..."})
        self.assertTrue(err)
        self.assertIn("unknown field 'value'", text)

    # workspace resolution -----------------------------------------------------------------------------------------------
    def test_workspace_comes_from_whoami_when_unset(self):
        Fake.workspace = "qa-newclient"
        ct = _console_tools.ConsoleTools(client_factory=lambda: ConsoleClient(self.fake.url, KEY))
        ct._workspace = None
        srv = mcp.Server(None, console=ct)
        r = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_members", "arguments": {}}})["result"]
        self.assertFalse(r["isError"], r)
        self.assertEqual([x["path"] for x in Fake.log], ["/api/w/-/projects/-/key", "/api/w/qa-newclient/members"])

    def test_connection_reads_env_and_never_needs_the_gateway(self):
        ct = _console_tools.ConsoleTools(env={"DRUMS_API_KEY": KEY, "DRUMS_BASE_URL": self.fake.url, "DRUMS_WORKSPACE": WS,
                                               "DRUMS_CONFIG_HOME": self.cat_dir})
        os.environ["DRUMS_CONFIG_HOME"] = self.cat_dir
        try:
            base, key = ct.connection()
        finally:
            del os.environ["DRUMS_CONFIG_HOME"]
        self.assertEqual((base, key, ct._workspace), (self.fake.url, KEY, WS))

    def test_no_key_says_how_to_get_one(self):
        os.environ["DRUMS_CONFIG_HOME"] = self.cat_dir
        try:
            ct = _console_tools.ConsoleTools(env={})
            srv = mcp.Server(None, console=ct)
            r = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "whoami", "arguments": {}}})["result"]
        finally:
            del os.environ["DRUMS_CONFIG_HOME"]
        self.assertTrue(r["isError"])
        self.assertIn("drums login", r["content"][0]["text"])

    # project read tools and compare -------------------------------------------------------------------------------------
    def test_project_read_tools_go_to_the_console(self):
        for name, args, key in (("list_projects", {}, "projects"), ("list_training_runs", {"project": "p"}, "training_runs"),
                                ("list_eval_reports", {"project": "p"}, "eval_reports"),
                                ("list_task_set_versions", {"project": "p"}, "task_set_versions")):
            err, out = self.call(name, args)
            self.assertFalse(err, out)
            self.assertEqual(len(out[key]), 3)
        err, out = self.call("get_project", {"project": "p"})
        self.assertEqual(Fake.log[-1]["path"], f"/api/w/{WS}/projects/p")

    def report(self, rid, version, rate, lo, hi, rows):
        return {"id": rid, "model_label": rid, "status": "completed", "task_set_version_id": version, "held_out": rows is None,
                "seeds": 1, "attempts_valid": 2, "attempts_success": 1, "success_rate": rate, "ci_low": lo, "ci_high": hi,
                "cost_usd": 0.1, "steps_total": 9, "tokens_total": 99,
                "version": {"name": "main", "version": 1, "split": "held_out", "task_count": 2}, "rows": rows}

    def test_compare_reports(self):
        a = self.report("a", "v1", 0.25, 0.1, 0.5, [{"task_id": "t1", "valid": True, "success": False}, {"task_id": "t2", "valid": True, "success": True}])
        b = self.report("b", "v1", 0.75, 0.55, 0.9, [{"task_id": "t1", "valid": True, "success": True}, {"task_id": "t2", "valid": True, "success": True}])
        Fake.replies["get_eval_report"] = lambda m: a if m["params"]["report_id"] == "a" else b
        err, out = self.call("compare_reports", {"project": "p", "report_ids": ["a", "b"]})
        self.assertFalse(err, out)
        c = out["comparison"]
        self.assertEqual(c["success_rate_delta_vs_first"], [0.5])
        self.assertEqual(c["interval_overlaps_first"], [False])
        self.assertEqual(c["tasks_that_differ"], [{"task_id": "t1", "successes": [0, 1], "attempts": [1, 1]}])
        b2 = dict(b, task_set_version_id="v2")
        Fake.replies["get_eval_report"] = lambda m: a if m["params"]["report_id"] == "a" else b2
        err, text = self.call("compare_reports", {"project": "p", "report_ids": ["a", "b"]})
        self.assertTrue(err)
        self.assertIn("different task-set versions", text)
        h = self.report("h", "v1", 0.3, 0.1, 0.6, None)
        Fake.replies["get_eval_report"] = lambda m: a if m["params"]["report_id"] == "a" else h
        err, out = self.call("compare_reports", {"project": "p", "report_ids": ["a", "h"]})
        self.assertIsNone(out["comparison"]["tasks_that_differ"])
        self.assertEqual(out["comparison"]["interval_overlaps_first"], [True])

    # resources and prompts -------------------------------------------------------------------------------------------------
    def rpc(self, method, params=None):
        return self.srv.handle({"jsonrpc": "2.0", "id": 9, "method": method, "params": params or {}})

    def test_resources(self):
        res = self.rpc("resources/list")["result"]["resources"]
        uris = [r["uri"] for r in res]
        self.assertIn("drums://docs/task-format", uris)
        self.assertIn("drums://docs/training-lessons", uris)
        got = self.rpc("resources/read", {"uri": "drums://docs/training-lessons"})["result"]["contents"][0]
        self.assertIn("held-out", got["text"])
        self.assertEqual(self.rpc("resources/read", {"uri": "drums://nope"})["error"]["code"], -32002)
        scopes = self.rpc("resources/read", {"uri": "drums://docs/scopes"})["result"]["contents"][0]["text"]
        for name in self.tools:
            self.assertIn(f"| {name} |", scopes)

    def test_prompts(self):
        names = [p["name"] for p in self.rpc("prompts/list")["result"]["prompts"]]
        self.assertEqual(names, ["eval_a_model", "train_and_deploy", "write_a_task"])
        got = self.rpc("prompts/get", {"name": "write_a_task", "arguments": {"project": "inv", "task": "rename a file"}})["result"]
        text = got["messages"][0]["content"]["text"]
        self.assertIn("inv", text)
        self.assertIn("near misses", text)
        self.assertEqual(self.rpc("prompts/get", {"name": "write_a_task", "arguments": {"project": "inv"}})["error"]["code"], -32602)
        self.assertEqual(self.rpc("prompts/get", {"name": "nope"})["error"]["code"], -32602)
        # every tool a prompt or resource names exists
        cat = mcp.catalogue()
        text = json.dumps(cat["prompts"]) + json.dumps([r["text"] for r in cat["resources"]])
        for name in set(re.findall(r"`?\b([a-z]+_[a-z_]+)\b`?", text)):
            if name.startswith(("list_", "get_", "create_", "watch_", "start_", "freeze_", "compare_")):
                self.assertIn(name, self.tools, name)


class ExplainTests(unittest.TestCase):
    def test_session_only_and_missing_route_hints(self):
        from drums._console_tools import explain
        from drums.console import ConsoleError
        t = {"name": "list_members"}
        self.assertIn("signed-in session only", explain(ConsoleError(401, "sign in required", "unauthenticated"), t))
        self.assertIn("make a new one", explain(ConsoleError(401, "invalid API key", "unauthenticated"), t))
        self.assertIn("does not serve this route yet", explain(ConsoleError(404, "No such API route.", "not_found"), t))
        self.assertIn("project slug", explain(ConsoleError(404, "project not found", "not_found"), t))

    def test_a_refusal_that_says_its_fix_says_it_once(self):
        from drums._console_tools import explain
        from drums.console import ConsoleError
        msg = "this API key lacks members:read; make a key with it in Settings > API keys or run `drums login --scopes members:read`."
        e = ConsoleError(403, msg, "forbidden", details={"scope": "members:read"})
        line = explain(e, {"name": "list_members"})
        self.assertNotIn("Fix:", line)
        self.assertEqual(line.count("make a key"), 1)
        e2 = ConsoleError(403, "forbidden", "forbidden", details={"scope": "members:read"})
        self.assertIn("Fix: this key lacks the scope members:read", explain(e2, {"name": "list_members"}))


if __name__ == "__main__":
    unittest.main()
