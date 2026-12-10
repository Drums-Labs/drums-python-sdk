"""The `drums` verbs that share the MCP catalogue, against the fake console: each verb sends the route, method and body
its MCP tool sends; --json, --dry-run, --yes, the managed-training gate, watch, keys (API and endpoint), model download
with sha256 checks, tasks validate, desktops, and `drums commands --json`."""
import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from drums import _console_tools, _verbs, cli  # noqa: E402
from fake_console import KEY, WS, Fake, Server  # noqa: E402

U = "0b5c2a52-77a0-4c0e-9a39-0a7a0f3c1d10"
E1, E2, E3 = ("e1e1e1e1-0000-4000-8000-00000000000%d" % i for i in (1, 2, 3))
V = "6f1d2c3b-0000-4000-8000-000000000001"
P = f"/api/w/{WS}/projects/inv"


class VerbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = Server().__enter__()
        cls.home = tempfile.mkdtemp()

    @classmethod
    def tearDownClass(cls):
        cls.fake.__exit__()

    def setUp(self):
        Fake.reset()
        _console_tools.SLEEP = lambda s: None
        _verbs.SLEEP = lambda s: None
        self.env = mock.patch.dict(os.environ, {"DRUMS_API_KEY": KEY, "DRUMS_BASE_URL": self.fake.url, "DRUMS_WORKSPACE": WS,
                                                "DRUMS_PROJECT": "inv", "DRUMS_CONFIG_HOME": self.home}, clear=False)
        self.env.start()
        os.environ.pop("DRUMS_TOKEN", None)

    def tearDown(self):
        self.env.stop()

    def run_cli(self, *argv, stdin_tty=False):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch("sys.stdin.isatty", return_value=stdin_tty):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def last(self):
        return Fake.log[-1]

    # every verb that maps to one route ----------------------------------------------------------------------------------
    CASES = [
        (["projects", "status"], "GET", f"{P}/readiness", None),
        (["projects", "update", "--allow-external-models", "true", "--held-out-evals-per-day", "3"], "PATCH", P,
         {"allow_external_models": True, "held_out_evals_per_day": 3}),
        (["projects", "archive"], "POST", f"{P}/archive", {}),
        (["projects", "unarchive"], "DELETE", f"{P}/archive", {}),
        (["projects", "delete", "--yes"], "DELETE", P, {}),
        (["environments", "list"], "GET", f"{P}/environments", None),
        (["environments", "create", "--name", "ubuntu", "--kind", "desktop", "--backend", "drumsd"], "POST", f"{P}/environments",
         {"name": "ubuntu", "kind": "desktop", "backend": "drumsd"}),
        (["environments", "retire", U, "--yes"], "POST", f"{P}/environments/{U}/retire", {}),
        (["verifiers", "list"], "GET", f"{P}/verifiers", None),
        (["verifiers", "create", "--name", "chk", "--kind", "state_check", "--spec", '{"runner": "osworld"}'], "POST", f"{P}/verifiers",
         {"name": "chk", "kind": "state_check", "spec": {"runner": "osworld"}}),
        (["tasks", "show", U], "GET", f"{P}/tasks/{U}", None),
        (["tasks", "recheck", U], "POST", f"{P}/tasks/{U}/check", {}),
        (["tasks", "freeze", "--name", "main", "--split", "held_out"], "POST", f"{P}/task-set-versions", {"name": "main", "split": "held_out"}),
        (["task-sets", "show", U], "GET", f"{P}/task-set-versions/{U}", None),
        (["evals", "show", U], "GET", f"{P}/eval-reports/{U}", None),
        (["evals", "attempt", U, V, "--seed", "1", "--after", "9"], "GET", f"{P}/eval-reports/{U}/attempts/{V}/1", None),
        (["train", "show", U], "GET", f"{P}/training-runs/{U}", None),
        (["train", "episodes", U, "--steps", "3"], "GET", f"{P}/training-runs/{U}/episodes", None),
        (["train", "recording", U, "--off"], "PATCH", f"{P}/training-runs/{U}/recording", {"record_episodes": False}),
        (["train", "monitor", U, "--kind", "terminal_shortcut", "--status", "open"], "GET", f"{P}/training-runs/{U}/monitor", None),
        (["train", "monitor-set", U, "--auto-fix", "notify", "--analysis-budget-usd", "2", "--notify-email", "false",
          "--cancel-at-budget-share", "none", "--terminal-allowed-family", "shell"], "PATCH", f"{P}/training-runs/{U}/monitor",
         {"auto_fix": "notify", "analysis_budget_usd": 2.0, "notify_email": False, "cancel_at_budget_share": None,
          "terminal_allowed_families": ["shell"]}),
        (["train", "ack", U, V], "POST", f"{P}/training-runs/{U}/monitor/findings/{V}/ack", {}),
        (["train", "dismiss", U, V], "POST", f"{P}/training-runs/{U}/monitor/findings/{V}/dismiss", {}),
        (["train", "apply", U, V, "--yes"], "POST", f"{P}/training-runs/{U}/monitor/findings/{V}/apply", {}),
        (["train", "report", U, "--base-report", U, "--trained-report", V], "GET", f"{P}/training-runs/{U}/report", None),
        (["evals", "monitor", U, "--kind", "endpoint_errors"], "GET", f"{P}/eval-reports/{U}/monitor", None),
        (["evals", "apply", U, "endpoint_errors", "--yes"], "POST", f"{P}/eval-reports/{U}/monitor/apply", {"key": "endpoint_errors"}),
        (["deploy", "list"], "GET", f"{P}/deployments", None),
        (["deploy", "show", U], "GET", f"{P}/deployments/{U}", None),
        (["deploy", "create", "--name", "prod", "--checkpoint", U], "POST", f"{P}/deployments",
         {"name": "prod", "source": {"kind": "checkpoint", "checkpoint_id": U}, "mode": "hosted"}),
        (["deploy", "stop", U, "--yes"], "POST", f"{P}/deployments/{U}/stop", {}),
        (["deploy", "try", U, "--version", V, "--task", U], "POST", f"{P}/deployments/{U}/try", {"task_set_version_id": V, "task_id": U}),
        (["keys", "rotate", U, "--yes"], "POST", f"/api/w/{WS}/api-keys/{U}/rotate", {}),
        (["members", "list"], "GET", f"/api/w/{WS}/members", None),
        (["secrets", "list"], "GET", f"/api/w/{WS}/secret-refs", None),
        (["secrets", "create", "--name", "openai-key", "--allowed-host", "api.openai.com"], "POST", f"/api/w/{WS}/secret-refs",
         {"name": "openai-key", "allowed_hosts": ["api.openai.com"]}),
        (["secrets", "delete", U, "--yes"], "DELETE", f"/api/w/{WS}/secret-refs/{U}", {}),
        (["usage", "--days", "7"], "GET", f"/api/w/{WS}/usage", None),
        (["limits", "show"], "GET", f"/api/w/{WS}/limits", None),
        (["limits", "set-spend-cap", "--max-usd", "200", "--period", "month"], "PATCH", f"/api/w/{WS}/limits",
         {"max_spend_usd": 200.0, "spend_period": "month"}),
        (["billing", "balance"], "GET", f"/api/w/{WS}/billing/balance", None),
        (["billing", "usage"], "GET", f"/api/w/{WS}/billing/usage", None),
        (["billing", "preferences"], "GET", f"/api/w/{WS}/billing/preferences", None),
        (["billing", "caps", "--monthly-limit-cents", "50000", "--clear", "spend_alert_cents"], "PATCH", f"/api/w/{WS}/billing/caps",
         {"monthly_limit_cents": 50000, "spend_alert_cents": None}),
        (["audit", "--action", "mcp", "--limit", "5"], "GET", f"/api/w/{WS}/audit-logs", None),
        (["train", "episode", U, V], "GET", f"{P}/training-runs/{U}/episodes/{V}", None),
        (["settings", "episodes"], "GET", f"/api/w/{WS}/settings/episodes", None),
        (["runs", "cancel", U, "--yes"], "POST", f"/api/w/{WS}/runs/{U}/cancel", {}),
        (["desktops", "restart", U, "--yes"], "POST", f"/api/w/{WS}/computers/{U}/restart", {}),
        (["tool", "list_deployments", "--args", '{"project": "inv"}'], "GET", f"{P}/deployments", None),
        (["tool", "stop_deployment", "--args", '{"project": "inv", "deployment_id": "%s"}' % U, "--yes"], "POST", f"{P}/deployments/{U}/stop", {}),
    ]

    def test_each_verb_sends_its_route(self):
        Fake.managed = True
        for argv, method, path, body in self.CASES:
            with self.subTest(argv=" ".join(argv)):
                Fake.log.clear()
                code, out, err = self.run_cli(*argv, "--json")
                self.assertEqual(code, 0, err + out)
                json.loads(out)   # --json: exactly one JSON document on stdout
                hits = [x for x in Fake.log if x["path"] == path and x["method"] == method]
                self.assertTrue(hits, f"no {method} {path}: {[(x['method'], x['path']) for x in Fake.log]}")
                if body is not None:
                    self.assertEqual(hits[-1]["body"], body)
                self.assertNotIn(KEY, out + err)

    def test_writes_take_dry_run_and_send_nothing(self):
        code, out, err = self.run_cli("deploy", "create", "--name", "prod", "--base-model", "qwen3.5-27b", "--dry-run", "--json")
        self.assertEqual(code, 0, err)
        d = json.loads(out)
        self.assertEqual(d["request"]["method"], "POST")
        self.assertEqual(d["request"]["path"], f"{P}/deployments")
        self.assertEqual(Fake.log, [])

    def test_destructive_verbs_need_yes_when_not_interactive(self):
        code, out, err = self.run_cli("deploy", "stop", U)
        self.assertEqual(code, 2)
        self.assertIn("--yes", err)
        self.assertEqual(Fake.log, [])

    def test_scope_error_names_scope_and_fix(self):
        Fake.scopes = {"projects:read"}
        code, out, err = self.run_cli("deploy", "create", "--name", "x", "--base-model", "m1")
        self.assertEqual(code, 1)
        self.assertIn("training:write", err)
        self.assertIn("Fix:", err)

    # managed training -------------------------------------------------------------------------------------------------
    def test_train_create_managed_and_the_gate(self):
        args = ["train", "create", "--managed", "--version", U, "--validation-version", V, "--heldout-version", V,
                "--base-model", "qwen3.5-27b", "--steps", "8", "--checkpoint-every", "2", "--gpu-cap-usd", "120"]
        Fake.replies["start_training_run"] = (403, {"code": "feature_disabled", "error": "off", "details": {"feature": "managed_training"}})
        code, out, err = self.run_cli(*args)
        self.assertEqual(code, 1)
        self.assertIn("pending the managed training release", err)
        Fake.replies["start_training_run"] = {"id": U, "status": "queued", "managed": {"phase": "queued", "queue_position": 1, "gpu_cap_usd": 120}}
        code, out, err = self.run_cli(*args)
        self.assertEqual(code, 0, err)
        self.assertIn("Drums GPUs", out)
        b = self.last()["body"]
        self.assertEqual(b["compute_target"], "drums_managed")
        self.assertEqual(b["managed"], {"validation_version_id": V, "heldout_version_id": V, "gpu_cap_usd": 120.0})
        self.assertEqual(b["config"]["budget"], {"unit": "steps", "amount": 8})
        # the compute block goes, without desktops: the server sizes the run to what the workspace can run at once
        self.assertEqual(b["compute"], {"hours": 8, "usd": 500})
        # no --gpu-cap-usd, no --desktops: both are the server's defaults (one source for each number)
        code, out, err = self.run_cli(*[x for x in args if x not in ("--gpu-cap-usd", "120")])
        self.assertEqual(code, 0, err)
        b = self.last()["body"]
        self.assertEqual(b["managed"], {"validation_version_id": V, "heldout_version_id": V})
        self.assertNotIn("desktops", b["compute"])
        code, out, err = self.run_cli(*args, "--desktops", "6")
        self.assertEqual(self.last()["body"]["compute"]["desktops"], 6)
        # own compute: the recipe's 128 desktops, as before
        code, out, err = self.run_cli("train", "create", "--version", U, "--base-model", "qwen3.5-27b")
        self.assertEqual(code, 0, err)
        posts = [x for x in Fake.log if x["method"] == "POST" and x["path"].endswith("/training-runs")]
        self.assertEqual(posts[-1]["body"]["compute"], {"desktops": 128, "hours": 8, "usd": 500})
        code, out, err = self.run_cli("train", "create", "--managed", "--version", U, "--base-model", "m")
        self.assertEqual(code, 2)
        self.assertIn("--validation-version", err)

    def test_train_create_adapter(self):
        Fake.managed = True
        Fake.replies["start_training_run"] = {"id": U, "status": "queued", "managed": {"phase": "queued", "queue_position": 1, "gpu_cap_usd": 300}}
        base = ["train", "create", "--managed", "--version", U, "--validation-version", V, "--heldout-version", V,
                "--base-model", "qwen3.5-0.8b", "--steps", "2"]
        code, out, err = self.run_cli(*base, "--adapter", "lora")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.last()["body"]["config"]["adapter"], "lora")
        # left out: not sent, so the server applies the model's own adapter from the catalog
        code, out, err = self.run_cli(*base)
        self.assertEqual(code, 0, err)
        self.assertNotIn("adapter", self.last()["body"]["config"])
        # a combination the server refuses comes back as the API's own error
        Fake.replies["start_training_run"] = (400, {"code": "invalid_request", "error": "invalid body: config.adapter: Drums GPUs train this model with LoRA only."})
        code, out, err = self.run_cli(*base, "--adapter", "full")
        self.assertEqual(code, 1)
        self.assertIn("config.adapter: Drums GPUs train this model with LoRA only", err)
        self.assertEqual(self.last()["body"]["config"]["adapter"], "full")
        # only full or lora
        with self.assertRaises(SystemExit) as e:
            self.run_cli(*base, "--adapter", "qlora")
        self.assertEqual(e.exception.code, 2)
        # own compute takes it too
        Fake.replies["start_training_run"] = {"id": U, "status": "queued"}
        code, out, err = self.run_cli("train", "create", "--version", U, "--base-model", "qwen3.5-27b", "--adapter", "lora")
        self.assertEqual(code, 0, err)
        posts = [x for x in Fake.log if x["method"] == "POST" and x["path"].endswith("/training-runs")]
        self.assertEqual(posts[-1]["body"]["config"]["adapter"], "lora")

    def test_train_watch_until_done(self):
        Fake.replies["watch_training_run"] = [{"id": U, "status": "running", "managed": {"phase": "training", "queue_position": 0}},
                                              {"id": U, "status": "running", "managed": {"phase": "deploying", "queue_position": 0}},
                                              {"id": U, "status": "succeeded", "managed": {"phase": "done", "queue_position": None}}]
        code, out, err = self.run_cli("train", "watch", U)
        self.assertEqual(code, 0, err)
        self.assertIn("managed_phase training", out)
        self.assertIn("status succeeded", out)

    def test_evals_watch_failed_exits_1_and_timeout_exits_3(self):
        Fake.replies["watch_eval_report"] = {"id": U, "status": "failed", "error_message": "cap"}
        code, out, err = self.run_cli("evals", "watch", U, "--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["status"], "failed")
        Fake.replies["watch_eval_report"] = {"id": U, "status": "running"}
        code, out, err = self.run_cli("evals", "watch", U, "--timeout", "0")
        self.assertEqual(code, 3)
        self.assertIn("run the same command again", err)

    def test_evals_create_resolves_the_base_model(self):
        Fake.replies["list_base_models"] = {"items": [{"id": V, "slug": "gpt-6.2-sol", "name": "GPT"}]}
        code, out, err = self.run_cli("evals", "create", "--version", U, "--base-model", "gpt-6.2-sol", "--seeds", "1", "--max-usd", "2")
        self.assertEqual(code, 0, err)
        b = [x for x in Fake.log if x["method"] == "POST"][-1]["body"]
        self.assertEqual(b, {"task_set_version_id": U, "subject": {"kind": "base_model", "base_model_id": V}, "seeds": 1, "max_usd": 2.0})

    def test_evals_compare(self):
        rep = lambda rid, rate: {"id": rid, "model_label": rid, "status": "completed", "task_set_version_id": "v", "held_out": True,  # noqa: E731
                                 "seeds": 1, "attempts_valid": 8, "attempts_success": 4, "success_rate": rate, "ci_low": rate - 0.3,
                                 "ci_high": rate + 0.2, "cost_usd": 0, "steps_total": 0, "tokens_total": 0, "rows": None,
                                 "version": {"name": "m", "version": 1, "split": "held_out", "task_count": 8}}
        Fake.replies["get_eval_report"] = lambda m: rep(m["params"]["report_id"], 0.5 if m["params"]["report_id"] == "a" else 0.6)
        code, out, err = self.run_cli("evals", "compare", "a", "b", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["comparison"]["interval_overlaps_first"], [True])

    # keys ---------------------------------------------------------------------------------------------------------------
    def test_api_keys(self):
        code, out, err = self.run_cli("keys", "list", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.last()["path"], f"/api/w/{WS}/api-keys")
        Fake.replies["keys_create"] = {"id": U, "prefix": "drums_sk_zzzz", "key": "drums_sk_zzzzzzzzzzzz_" + "Z" * 43}
        code, out, err = self.run_cli("keys", "create", "--name", "ci", "--scopes", "projects:read,evals:write", "--expires-in-days", "7")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.last()["body"], {"name": "ci", "scopes": ["projects:read", "evals:write"], "expires_in_days": 7})
        self.assertIn("drums_sk_zzzz", out)
        self.assertIn("shown once", err)
        code, out, err = self.run_cli("keys", "revoke", U)
        self.assertEqual(code, 2)
        code, out, err = self.run_cli("keys", "revoke", U, "--yes")
        self.assertEqual(code, 0, err)
        self.assertEqual((self.last()["method"], self.last()["path"]), ("POST", f"/api/w/{WS}/api-keys/{U}/revoke"))

    def test_endpoint_keys_are_gated_then_work(self):
        code, out, err = self.run_cli("keys", "create", "--deployment", U, "--name", "prod")
        self.assertEqual(code, 1)
        self.assertIn("pending the managed training release", err)
        Fake.managed = True
        Fake.replies["create_endpoint_key"] = {"id": V, "prefix": "drums_ep_abcd1234", "key": "drums_ep_abcd1234_secret", "installed_at": None}
        code, out, err = self.run_cli("keys", "create", "--deployment", U, "--name", "prod")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "drums_ep_abcd1234_secret")
        self.assertEqual(self.last()["path"], f"{P}/deployments/{U}/keys")
        code, out, err = self.run_cli("keys", "list", "--deployment", U, "--json")
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("keys", "revoke", V, "--deployment", U, "--yes")
        self.assertEqual(code, 0, err)
        self.assertEqual((self.last()["method"], self.last()["path"]), ("DELETE", f"{P}/deployments/{U}/keys/{V}"))

    # model download -----------------------------------------------------------------------------------------------------
    def test_model_download_checks_every_sha256(self):
        Fake.managed = True
        files = {"config.json": b'{"a": 1}', "model-00001.safetensors": b"weights" * 100}
        Fake.replies["list_model_exports"] = {"items": [{"id": E1, "step": 4, "status": "ready"}, {"id": E2, "step": 8, "status": "ready"},
                                                         {"id": E3, "step": 12, "status": "uploading"}]}
        Fake.replies["get_model_download"] = {"expires_at": "2026-12-09T12:00:00Z", "files": [
            {"path": k, "bytes": len(v), "sha256": hashlib.sha256(v).hexdigest(), "url": f"https://s3.example/{k}?sig=x"} for k, v in files.items()]}

        def fetch(url, path):
            name = url.split("/")[-1].split("?")[0]
            with open(path, "wb") as f:
                f.write(files[name])
            return hashlib.sha256(files[name]).hexdigest()
        out_dir = tempfile.mkdtemp()
        with mock.patch.object(_verbs, "fetch", side_effect=fetch):
            code, out, err = self.run_cli("model", "download", "--run", U, "--out", out_dir, "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["verified"], 2)
        self.assertEqual(self.last()["path"], f"{P}/model-exports/{E2}/download")   # the latest ready export
        with open(os.path.join(out_dir, "model-00001.safetensors"), "rb") as f:
            self.assertEqual(f.read(), files["model-00001.safetensors"])
        # a wrong sha256 is kept aside and the exit code says so
        bad = {"model-00001.safetensors": b"tampered"}
        with mock.patch.object(_verbs, "fetch", side_effect=lambda url, path: (open(path, "wb").write(bad["model-00001.safetensors"]),
                                                                               hashlib.sha256(b"tampered").hexdigest())[1]):
            code, out, err = self.run_cli("model", "download", "--export", E2, "--out", tempfile.mkdtemp())
        self.assertEqual(code, 1)
        self.assertIn("does not match", err)

    def test_model_download_links_only_and_unsafe_paths(self):
        Fake.managed = True
        Fake.replies["get_model_download"] = {"expires_at": "x", "files": [{"path": "../../etc/passwd", "bytes": 1, "sha256": "0", "url": "https://s3/x"}]}
        code, out, err = self.run_cli("model", "download", "--export", E1, "--out", tempfile.mkdtemp())
        self.assertEqual(code, 1)
        self.assertIn("unsafe", err)
        Fake.replies["get_model_download"] = {"expires_at": "x", "files": [{"path": "a.bin", "bytes": 1, "sha256": "0", "url": "https://s3/a"}]}
        code, out, err = self.run_cli("model", "download", "--export", E1, "--links-only")
        self.assertEqual(code, 0, err)
        self.assertIn("https://s3/a", out)
        self.assertEqual(self.last()["query"], {})          # left out: the server's default part
        code, out, err = self.run_cli("model", "download", "--export", E1, "--links-only", "--part", "merged")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.last()["path"], f"{P}/model-exports/{E1}/download")
        self.assertEqual(self.last()["query"], {"part": "merged"})
        with self.assertRaises(SystemExit) as e:
            self.run_cli("model", "download", "--export", E1, "--links-only", "--part", "weights")
        self.assertEqual(e.exception.code, 2)

    def test_model_download_gated(self):
        code, out, err = self.run_cli("model", "download", "--run", U)
        self.assertEqual(code, 1)
        self.assertIn("pending the managed training release", err)

    # tasks validate -----------------------------------------------------------------------------------------------------
    def test_tasks_validate(self):
        doc = {"environment": {"name": "ubuntu", "kind": "desktop", "backend": "drumsd"},
               "verifier": {"name": "chk", "kind": "state_check", "spec": {}},
               "tasks": [{"key": "t1", "title": "Rename", "split": "train", "expected": {"gold_actions": [{"type": "noop"}]},
                          "osworld_task": {"id": "t1", "instruction": "Rename a.txt", "evaluator": {}, "drums_rules": {"require_done": True}}},
                         {"key": "t2", "title": "No gold", "split": "held_out", "osworld_task": {"id": "t2", "instruction": "x", "evaluator": {}}},
                         {"key": "t3", "title": "Bad rule", "split": "train", "osworld_task": {"id": "t3", "instruction": "x", "evaluator": {},
                                                                                               "drums_rules": {"terminal": "maybe"}}}]}
        path = os.path.join(tempfile.mkdtemp(), "tasks.json")
        with open(path, "w") as f:
            json.dump(doc, f)
        code, out, err = self.run_cli("tasks", "validate", path, "--json")
        self.assertEqual(code, 1)
        d = json.loads(out)
        self.assertEqual([p["key"] for p in d["problems"]], ["t3"])
        self.assertEqual({w["key"] for w in d["warnings"]}, {"t2", "t3"})
        self.assertEqual(Fake.log, [])     # validate sends nothing

    def test_tasks_upload_is_add(self):
        a = cli.build_parser().parse_args(["tasks", "upload", "tasks.json", "--project", "inv"])
        from drums import _commands
        self.assertIs(a.func, _commands.cmd_tasks_add)

    # desktops ---------------------------------------------------------------------------------------------------------
    def test_desktops_need_a_gateway_url(self):
        with mock.patch.dict(os.environ, {"DRUMS_URL": ""}):
            code, out, err = self.run_cli("desktops", "list")
        self.assertEqual(code, 2)
        self.assertIn("DRUMS_URL", err)

    def test_desktops_destroy_dry_run(self):
        code, out, err = self.run_cli("desktops", "destroy", U, "--url", "http://127.0.0.1:1", "--dry-run", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["request"]["path"], f"/v1/computers/{U}")

    def test_train_frame_writes_the_image(self):
        webp = b"RIFF\0\0\0\0WEBPVP8 data"
        Fake.replies["get_training_episode_frame"] = webp
        out = os.path.join(tempfile.mkdtemp(), "f.webp")
        code, o, err = self.run_cli("train", "frame", U, V, "--index", "2", "--out", out)
        self.assertEqual(code, 0, err)
        with open(out, "rb") as f:
            self.assertEqual(f.read(), webp)
        self.assertEqual(self.last()["path"], f"{P}/training-runs/{U}/episodes/{V}/frames/2")

    def test_tool_refuses_unknown_and_unconfirmed(self):
        code, out, err = self.run_cli("tool", "no_such_tool")
        self.assertEqual(code, 2)
        code, out, err = self.run_cli("tool", "stop_deployment", "--args", '{"project": "inv", "deployment_id": "%s"}' % U)
        self.assertEqual(code, 2)
        self.assertEqual(Fake.log, [])
        code, out, err = self.run_cli("tool", "--list", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(json.loads(out)["items"]), 118)

    def test_every_console_tool_has_a_named_verb(self):
        named = {t for _, _, t, _, _ in _verbs.VERBS if t}
        custom = {"start_training_run", "list_endpoint_keys", "create_endpoint_key", "revoke_endpoint_key", "get_model_download",
                  "list_base_models", "list_custom_models", "add_custom_model", "list_project_tasks", "create_project_task",
                  "create_project", "list_eval_reports", "cancel_eval_report", "list_training_runs", "cancel_training_run",
                  "whoami", "list_task_set_versions", "list_projects", "get_project"}
        from drums import mcp as _mcp
        console = {t["name"] for t in _mcp.catalogue()["tools"] if t["layer"] == "console"}
        self.assertEqual(sorted(console - named - custom), [])

    # commands --json ----------------------------------------------------------------------------------------------------
    def test_commands_json_lists_every_verb(self):
        code, out, err = self.run_cli("commands", "--json")
        self.assertEqual(code, 0, err)
        names = {c["command"] for c in json.loads(out)["commands"]}
        for want in ("drums login", "drums whoami", "drums projects list", "drums tasks validate", "drums tasks upload",
                     "drums tasks freeze", "drums evals create", "drums evals watch", "drums evals show", "drums evals compare",
                     "drums evals cancel", "drums train create", "drums train watch", "drums train show", "drums train cancel",
                     "drums deploy list", "drums deploy show", "drums deploy stop", "drums keys create", "drums keys list",
                     "drums keys revoke", "drums model download", "drums desktops create", "drums desktops list",
                     "drums desktops screenshot", "drums desktops exec", "drums desktops destroy"):
            self.assertIn(want, names)


if __name__ == "__main__":
    unittest.main()
