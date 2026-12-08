"""The console commands of `drums` (login, logout, whoami, projects, tasks, task-sets, evals, train, models) against a
localhost fake console: the device flow, the credentials file, DRUMS_API_KEY, --json, --dry-run, the error hints and
exit codes, the http refusal, tasks add from the cookbook's file format, and no key in any output."""
import contextlib
import copy
import io
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from drums import _commands, cli, console  # noqa: E402

KEY = "drums_sk_abcdefghijkl_" + "Q" * 43
NEW_KEY = "drums_sk_mnopqrstuvwx_" + "R" * 43
VERSION = "0b5c2a52-77a0-4c0e-9a39-0a7a0f3c1d10"
BASE_MODEL = "6f1d2c3b-0000-4000-8000-000000000001"
RUN_ID = "7a7a7a7a-0000-4000-8000-000000000002"

TASKS_JSON = {
    "environment": {"name": "notes-desktop", "kind": "desktop", "backend": "drumsd",
                    "recipe": {"image": "osworld-ubuntu", "task_format": "osworld"}, "network": {"mode": "off"}},
    "verifier": {"name": "documents-state", "kind": "state_check", "spec": {"verifier": "drums_t6", "function": "check"}},
    "tasks": [
        {"key": "shopping-list", "title": "Notes 1", "split": "train", "family": "notes-write",
         "osworld_task": {"id": "shopping-list", "instruction": "Write milk, bread, coffee to ~/Documents/shopping.txt.",
                          "config": [], "evaluator": {"func": "drums_verifier"}},
         "expected": {"lines": ["milk", "bread", "coffee"]}},
        {"key": "orders-open", "title": "Orders 1", "split": "train",
         "osworld_task": {"id": "orders-open", "instruction": "Count open orders – café ✓", "config": [], "evaluator": {"func": "drums_verifier"}}},
        {"key": "notes-rename", "title": "Rename", "split": "held_out",
         "osworld_task": {"id": "notes-rename", "instruction": "Rename notes.txt to done.txt", "config": [], "evaluator": {"func": "x"}}},
    ],
}
COOKBOOK_TASKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "drums-cookbook", "examples",
                              "custom-desktop-task", "tasks.json")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def load(path):
    return json.loads(read(path))


def own_compute():
    return {"toml": "[run]\nmax_steps = 64\n", "steps": [{"title": "Install the templates", "code": "git clone x\ncd x", "text": None},
                                                       {"title": "Watch it", "code": None, "text": "The run stays queued."}],
            "tasks": {"ok": True, "href": "/api/...", "file": "train-tasks-0b5c2a52.jsonl", "count": 2}, "reporting_note": "no reporting yet"}


class Fake(BaseHTTPRequestHandler):
    st = {}

    def log_message(self, *a):
        pass

    def _reply(self, code, obj, headers=None, raw=None):
        b = raw if raw is not None else json.dumps(obj).encode()
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _err(self, code, err, msg, details=None, headers=None):
        return self._reply(code, {"error": msg, "code": err, "request_id": "req_123", "details": details}, headers)

    def _handle(self, method):
        st = Fake.st
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"null") if n else None
        u = urlsplit(self.path)
        path, q = u.path, parse_qs(u.query)
        st.setdefault("log", []).append((method, self.path, body, self.headers.get("Content-Type"), self.headers.get("Authorization")))
        if path in st.get("fail", {}):
            spec = st["fail"][path]
            if isinstance(spec, list):
                spec = spec.pop(0) if spec else None
            if spec:
                return self._err(spec[0], spec[1], spec[2], spec[3] if len(spec) > 3 else None, spec[4] if len(spec) > 4 else None)
        if path == "/api/device/code" and method == "POST":
            st["device_start"] = body
            return self._reply(201, {"device_code": "dev-secret", "user_code": "BCDF-GHJK", "verification_uri": "http://x/device",
                                     "verification_uri_complete": "http://x/device?code=BCDF-GHJK", "expires_in": 600, "interval": 5})
        if path == "/api/device/token" and method == "POST":
            nxt = st["device_seq"].pop(0)
            return self._reply(200, nxt)
        if path.startswith("/api/w/ws1/billing/"):
            if self.headers.get("Authorization") != f"Bearer {st.get('valid_key', KEY)}":
                return self._err(401, "unauthenticated", "invalid API key")
            what = path[len("/api/w/ws1/billing/"):]
            if what == "balance":
                return self._reply(200, {"billing_policy": "standard", "balance_cents": 1234, "balance_micros": 12_340_000, "can_start": True,
                                         "payment_method": {"label": "Visa ending 4242, expires 04/31"}, "auto_reload_active": False, "payment_hold": False})
            if what == "usage":
                st["usage_q"] = q
                return self._reply(200, {"from": "2026-11-09T00:00:00Z", "total_micros": 2000, "services": [{"service": "desktops", "micros": 2000, "quantity": 60}],
                                         "runs": [{"kind": "eval", "name": "baseline", "micros": 2000}], "days": []})
            if what == "purchases":
                return self._reply(200, {"purchases": [{"id": "bp1", "kind": "checkout", "amount_cents": 2500, "status": "succeeded", "method": "Visa ending 4242", "created_at": "t"}]})
            if what == "payment-method":
                return self._reply(200, {"card": {"brand": "visa", "last4": "4242"}, "label": "Visa ending 4242"})
            if what == "preferences":
                return self._reply(200, {"auto_reload": False, "state": "off"})
            return self._err(404, "not_found", "not found")
        if not path.startswith("/api/w/ws1/projects"):
            return self._err(404, "not_found", "not found")
        if self.headers.get("Authorization") != f"Bearer {st.get('valid_key', KEY)}":
            return self._err(401, "unauthenticated", "invalid API key")
        if method != "GET" and self.headers.get("Content-Type") != "application/json":
            return self._err(400, "invalid_request", "Content-Type must be application/json")
        rest = path[len("/api/w/ws1/projects"):]
        if rest == "/-/key":
            if method == "DELETE":
                st["revoked"] = True
                return self._reply(200, {"id": "k1", "revoked_at": "2026-12-07T00:00:00Z"})
            return self._reply(200, {"workspace": {"id": "w", "slug": "ws1", "name": "Lab"}, "role": "owner", "via": "api_key", "user_id": "u",
                                     "key": {"id": "k1", "prefix": "abcdefghijkl", "scopes": ["projects:read"], "expires_at": "2027-01-06T00:00:00Z"}})
        if rest == "":
            if method == "POST":
                return self._reply(201, {"id": "p-new", "slug": body.get("slug") or "new", **body})
            return self._reply(200, {"items": [{"slug": "p1", "name": "Ledger", "status": "active", "created_at": "t"}]})
        if rest == "/-/base-models":
            return self._reply(200, {"items": [{"id": BASE_MODEL, "slug": "qwen3.5-27b", "display_name": "Qwen3.5 27B", "own": False}]})
        if rest == "/-/custom-models":
            if method == "POST":
                return self._reply(200, {"created": True, "model": {"id": "cm1", "repo": body["repo"], "revision": "abc123"}})
            return self._reply(200, {"items": [{"id": "cm1", "repo": "org/model", "revision": "abc123"}]})
        if rest == "/p1":
            return self._reply(200, {"project": {"slug": "p1", "status": st.get("project_status", "active")}, "counts": {"environments": len(st["envs"])}})
        if rest in ("/p1/environments", "/p1/verifiers"):
            rows = st["envs"] if "environments" in rest else st["vers"]
            if method == "POST":
                row = {**body, "id": str(uuid.uuid4()), "version": 1 + max([r["version"] for r in rows if r["name"] == body["name"]] or [0]), "status": "draft"}
                rows.append(row)
                return self._reply(201, row)
            return self._reply(200, {"items": rows})
        if rest == "/p1/tasks":
            if method == "POST":
                if any(t["key"] == body["key"] for t in st["tasks"]):
                    st["held_out_refusals"] = st.get("held_out_refusals", 0) + 1
                    return self._err(409, "invalid_state", "This task was not created: it crosses the project's held-out line.")
                row = {"id": str(uuid.uuid4()), "status": "draft", **{k: body[k] for k in ("key", "split", "environment_id", "verifier_id")},
                       "body_sha256": None if body["split"] == "held_out" else console.task_body_sha256(body["body"])}
                st["tasks"].append(row)
                return self._reply(201, row)
            # like the console (D29): a held-out task's key and content hash are sealed in every list
            items = [{**t, "key": None, "body_sha256": None, "sealed": True} if t["split"] == "held_out" else t for t in st["tasks"]]
            start = int((q.get("cursor") or ["0"])[0])
            page = items[start:start + 2]
            return self._reply(200, {"items": page, "next_cursor": str(start + 2) if start + 2 < len(items) else None})
        if rest == "/p1/task-set-versions":
            return self._reply(200, {"items": [{"id": VERSION, "name": "train-set", "version": 1, "split": "train", "status": "frozen", "task_count": 2}]})
        if rest == f"/p1/task-set-versions/{VERSION}/train-export":
            return self._reply(200, None, {"Content-Type": "application/x-ndjson"}, raw=b'{"id":"a"}\n{"id":"b"}\n')
        if rest == "/p1/eval-reports":
            if method == "POST":
                return self._reply(201, {"id": "er1", "status": "queued", "model_label": "Qwen3.5 27B", **body})
            return self._reply(200, {"items": [{"id": "er1", "status": "queued"}]})
        if rest == "/p1/eval-reports/er1":
            return self._reply(200, {"id": "er1", "status": "succeeded", "success_rate": 0.5, "rows": [{}, {}]})
        if rest == "/p1/eval-reports/er1/cancel":
            return self._reply(200, {"id": "er1", "status": "cancelled"})
        if rest == "/p1/training-runs":
            if method == "POST":
                st["train_body"] = body
                return self._reply(201, {"id": RUN_ID, "name": body["name"], "status": "queued", "own_compute": own_compute()})
            return self._reply(200, {"items": [{"id": RUN_ID, "name": "r", "status": "queued"}]})
        if rest == f"/p1/training-runs/{RUN_ID}":
            return self._reply(200, {"id": RUN_ID, "name": "r", "status": "queued", "task_set_version_id": VERSION, "own_compute": own_compute()})
        if rest == f"/p1/training-runs/{RUN_ID}/cancel":
            return self._reply(200, {"id": RUN_ID, "status": "cancelled"})
        return self._err(404, "not_found", "not found")

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_DELETE(self):
        self._handle("DELETE")


ENV_VARS = ("DRUMS_API_KEY", "DRUMS_BASE_URL", "DRUMS_WORKSPACE", "DRUMS_PROJECT", "DRUMS_CONFIG_HOME", "DRUMS_ALLOW_INSECURE_HTTP")


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        Fake.st = {"envs": [], "vers": [], "tasks": [], "fail": {}}
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = os.path.join(self.tmp.name, "cfg")
        self.sleeps = []
        self._sleep = _commands.SLEEP
        _commands.SLEEP = self.sleeps.append

    def tearDown(self):
        _commands.SLEEP = self._sleep
        self.tmp.cleanup()

    def run_cli(self, argv, env=None, key=True):
        out, err = io.StringIO(), io.StringIO()
        saved = {k: os.environ.get(k) for k in ENV_VARS}
        for k in ENV_VARS:
            os.environ.pop(k, None)
        os.environ["DRUMS_CONFIG_HOME"] = self.cfg
        os.environ["DRUMS_BASE_URL"] = self.url
        if key:
            os.environ["DRUMS_API_KEY"] = KEY
            os.environ["DRUMS_WORKSPACE"] = "ws1"
        os.environ.update(env or {})
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    rc = cli.main(argv)
                except SystemExit as e:
                    rc = e.code
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        o, e = out.getvalue(), err.getvalue()
        self.assertNotIn(KEY, o + e)
        self.assertNotIn(NEW_KEY, o + e)
        self.assertNotIn("Q" * 20, o + e)
        return rc, o, e

    def writes(self):
        return [x for x in Fake.st.get("log", []) if x[0] != "GET"]


class Login(Base):
    def approved(self):
        return {"status": "approved", "key": NEW_KEY, "key_id": "k9", "prefix": "mnopqrstuvwx", "expires_at": "2027-01-06T00:00:00Z",
                "scopes": ["projects:read", "projects:write", "evals:write", "training:write"], "workspace": {"id": "w", "slug": "ws1", "name": "Lab"}}

    def test_device_flow_pending_slow_down_approved_saves_a_0600_credential(self):
        Fake.st["device_seq"] = [{"status": "authorization_pending"}, {"status": "slow_down"}, self.approved()]
        rc, out, err = self.run_cli(["login", "--no-browser", "--workspace", "ws1"], key=False)
        self.assertEqual(rc, 0, err)
        self.assertIn("BCDF-GHJK", err)
        self.assertIn("http://x/device?code=BCDF-GHJK", err)
        self.assertEqual(self.sleeps, [5.0, 5.0, 10.0])          # slow_down adds 5 s
        start = Fake.st["device_start"]
        self.assertEqual(start["client_name"], "drums-cli")
        self.assertEqual(start["workspace"], "ws1")
        self.assertEqual(start["scopes"], list(console.DEFAULT_SCOPES))
        self.assertEqual(start["expires_in_days"], 30)
        path = os.path.join(self.cfg, "credentials.json")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.cfg).st_mode), 0o700)
        doc = load(path)
        prof = doc["profiles"][doc["current"]]
        self.assertEqual((prof["key"], prof["workspace"], prof["prefix"]), (NEW_KEY, "ws1", "mnopqrstuvwx"))
        # the stored key and workspace are used next; no DRUMS_API_KEY / DRUMS_WORKSPACE needed
        Fake.st["valid_key"] = NEW_KEY
        rc, out, err = self.run_cli(["projects", "list"], key=False)
        self.assertEqual(rc, 0, err)
        self.assertIn("p1", out)

    def test_login_json_never_holds_the_key(self):
        Fake.st["device_seq"] = [self.approved()]
        rc, out, err = self.run_cli(["login", "--no-browser", "--json", "--scopes", "projects:read", "--expires-in-days", "7"], key=False)
        self.assertEqual(rc, 0, err)
        doc = json.loads(out)
        self.assertEqual(doc["prefix"], "mnopqrstuvwx")
        self.assertNotIn("key", doc)
        self.assertEqual(Fake.st["device_start"]["scopes"], ["projects:read"])
        self.assertEqual(Fake.st["device_start"]["expires_in_days"], 7)

    def test_denied_and_expired_exit_1_and_save_nothing(self):
        for status, word in (("access_denied", "denied"), ("expired_token", "expired")):
            Fake.st["device_seq"] = [{"status": "authorization_pending"}, {"status": status}]
            rc, out, err = self.run_cli(["login", "--no-browser"], key=False)
            self.assertEqual(rc, 1, status)
            self.assertIn(word, err)
            self.assertNotIn("your role", err)
            self.assertFalse(os.path.exists(os.path.join(self.cfg, "credentials.json")))

    def test_login_never_expires_is_refused(self):
        rc, _, err = self.run_cli(["login", "--no-browser", "--expires-in-days", "0"], key=False)
        self.assertEqual(rc, 2)
        self.assertIn("always expires", err)

    def test_login_against_a_console_without_the_route(self):
        Fake.st["fail"]["/api/device/code"] = (404, "not_found", "not found")
        rc, _, err = self.run_cli(["login", "--no-browser"], key=False)
        self.assertEqual(rc, 1)
        self.assertIn("404", err)
        self.assertIn("no device login yet", err)

    def test_env_key_overrides_and_login_says_so(self):
        Fake.st["device_seq"] = [self.approved()]
        rc, _, err = self.run_cli(["login", "--no-browser"], key=True)
        self.assertEqual(rc, 0)
        self.assertIn("DRUMS_API_KEY is set and overrides", err)

    def test_logout_revokes_then_removes(self):
        Fake.st["device_seq"] = [self.approved()]
        self.run_cli(["login", "--no-browser"], key=False)
        Fake.st["valid_key"] = NEW_KEY
        rc, out, err = self.run_cli(["logout"], key=False)
        self.assertEqual(rc, 0, err)
        self.assertTrue(Fake.st.get("revoked"))
        self.assertEqual(load(os.path.join(self.cfg, "credentials.json"))["profiles"], {})
        rc, out, _ = self.run_cli(["logout"], key=False)
        self.assertEqual(rc, 0)
        self.assertIn("not logged in", out)

    def test_logout_removes_the_credential_even_when_revoke_fails(self):
        Fake.st["device_seq"] = [self.approved()]
        self.run_cli(["login", "--no-browser"], key=False)
        Fake.st["valid_key"] = NEW_KEY
        Fake.st["fail"]["/api/w/ws1/projects/-/key"] = (503, "retryable_infrastructure_failure", "down")
        rc, out, err = self.run_cli(["logout"], key=False)
        self.assertEqual(rc, 1)
        self.assertIn("did not revoke", out)
        self.assertEqual(load(os.path.join(self.cfg, "credentials.json"))["profiles"], {})

    def test_config_dir_per_platform(self):
        self.assertEqual(console.config_dir({"DRUMS_CONFIG_HOME": "/c"}), "/c")
        self.assertEqual(console.config_dir({"XDG_CONFIG_HOME": "/x"}, "linux"), "/x/drums")
        self.assertTrue(console.config_dir({}, "darwin").endswith(os.path.join("Library", "Application Support", "drums")))
        self.assertEqual(console.config_dir({"APPDATA": "C:/a"}, "win32"), os.path.join("C:/a", "drums"))


class Commands(Base):
    def test_whoami_and_json(self):
        rc, out, _ = self.run_cli(["whoami", "--json"])
        self.assertEqual(rc, 0)
        doc = json.loads(out)
        self.assertEqual(doc["workspace"]["slug"], "ws1")
        self.assertEqual(doc["key_source"], "env")
        rc, out, _ = self.run_cli(["whoami"])
        self.assertIn("abcdefghijkl", out)

    def test_billing_reads(self):
        rc, out, err = self.run_cli(["billing", "balance"])
        self.assertEqual(rc, 0, err)
        self.assertIn("$12.34", out)
        self.assertIn("Visa ending 4242", out)
        rc, out, _ = self.run_cli(["billing", "usage", "--days", "7", "--by", "run"])
        self.assertEqual(rc, 0)
        self.assertEqual(Fake.st["usage_q"], {"days": ["7"]})
        self.assertIn("baseline", out)
        self.assertIn("$0.0020", out)
        rc, out, _ = self.run_cli(["billing", "purchases", "--json"])
        self.assertEqual(json.loads(out)["purchases"][0]["amount_cents"], 2500)
        self.assertEqual(self.writes(), [])

    def test_billing_client_and_credits_required_hint(self):
        c = console.ConsoleClient(self.url, KEY)
        self.assertEqual(c.billing("ws1").payment_method()["card"]["last4"], "4242")
        self.assertEqual(c.billing("ws1").preferences()["state"], "off")
        with self.assertRaises(ValueError):
            c.billing("ws1").usage(91)
        e = console.ConsoleError(402, "Add credits to continue", "credits_required")
        self.assertIn("Settings, Billing", e.hint())

    def test_projects(self):
        rc, out, _ = self.run_cli(["projects", "list", "--json"])
        self.assertEqual(json.loads(out)["items"][0]["slug"], "p1")
        rc, out, _ = self.run_cli(["projects", "get", "p1"])
        self.assertEqual(rc, 0)
        self.assertIn("environments", out)
        rc, out, _ = self.run_cli(["projects", "create", "--name", "N", "--job", "Enter rows", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn("would send POST /api/w/ws1/projects", out)
        self.assertEqual(self.writes(), [])
        rc, out, _ = self.run_cli(["projects", "create", "--name", "N", "--job", "Enter rows", "--target", "device", "--device", "Mac", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.writes()[0][2]["target"], {"kind": "device", "device": "Mac"})
        self.assertEqual(self.writes()[0][3], "application/json")

    def test_evals_open_resolves_a_slug_and_dry_run_sends_nothing(self):
        rc, out, err = self.run_cli(["evals", "open", "--project", "p1", "--version", VERSION, "--base-model", "qwen3.5-27b", "--seeds", "2", "--dry-run", "--json"])
        self.assertEqual(rc, 0, err)
        doc = json.loads(out)
        self.assertEqual(doc["request"]["body"], {"task_set_version_id": VERSION, "subject": {"kind": "base_model", "base_model_id": BASE_MODEL}, "seeds": 2})
        self.assertEqual(self.writes(), [])
        rc, out, _ = self.run_cli(["evals", "open", "--project", "p1", "--version", VERSION, "--base-model", BASE_MODEL])
        self.assertEqual(rc, 0)
        self.assertIn("opened eval er1", out)
        rc, out, _ = self.run_cli(["evals", "get", "er1", "--project", "p1"])
        self.assertIn("rows: 2", out)
        rc, out, _ = self.run_cli(["evals", "cancel", "er1", "--project", "p1"])
        self.assertIn("cancelled", out)
        self.assertEqual(self.writes()[-1][3], "application/json")
        rc, _, err = self.run_cli(["evals", "open", "--project", "p1", "--version", VERSION, "--base-model", "nope"])
        self.assertEqual(rc, 2)

    def test_train_start_prints_the_config_and_commands(self):
        rc, out, err = self.run_cli(["train", "start", "--project", "p1", "--version", VERSION, "--base-model", "qwen3.5-27b-instruct", "--steps", "10", "--checkpoint-every", "5", "--name", "r1"])
        self.assertEqual(rc, 0, err)
        b = Fake.st["train_body"]
        self.assertEqual(b["config"], {"algorithm": "grpo", "budget": {"unit": "steps", "amount": 10}, "max_turns_per_attempt": 15, "seeds": 1, "checkpoint_every_steps": 5})
        self.assertEqual((b["compute_target"], b["desktop_runtime"], b["compute"]), ("own_modal", "drums_cloud", {"desktops": 128, "hours": 8, "usd": 500}))
        self.assertIn("max_steps = 64", out)
        self.assertIn("1. Install the templates", out)
        self.assertIn("    git clone x", out)
        self.assertIn("The run stays queued.", out)
        rc, out, err = self.run_cli(["train", "start", "--project", "p1", "--version", VERSION, "--custom-model", "org/model", "--dry-run", "--json"])
        self.assertEqual(json.loads(out)["request"]["body"]["custom_model_id"], "cm1")
        rc, _, err = self.run_cli(["train", "start", "--project", "p1", "--version", VERSION])
        self.assertEqual(rc, 2)

    def test_train_get_json_and_download(self):
        rc, out, _ = self.run_cli(["train", "get", RUN_ID, "--project", "p1", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["own_compute"]["tasks"]["count"], 2)
        dest = os.path.join(self.tmp.name, "t.jsonl")
        rc, out, err = self.run_cli(["train", "get", RUN_ID, "--project", "p1", "--download-tasks", dest])
        self.assertEqual(rc, 0, err)
        self.assertEqual(read(dest).count("\n"), 2)
        rc, out, _ = self.run_cli(["train", "list", "--project", "p1"])
        self.assertIn(RUN_ID, out)

    def test_models_and_versions(self):
        rc, out, _ = self.run_cli(["models", "list"])
        self.assertIn("org/model", out)
        rc, out, _ = self.run_cli(["models", "list", "--base"])
        self.assertIn("qwen3.5-27b", out)
        rc, out, _ = self.run_cli(["models", "add", "org/m2", "--revision", "v1", "--dry-run"])
        self.assertEqual(self.writes(), [])
        rc, out, _ = self.run_cli(["models", "add", "org/m2"])
        self.assertIn("added org/m2", out)
        rc, out, _ = self.run_cli(["task-sets", "versions", "--project", "p1", "--json"])
        self.assertEqual(json.loads(out)["items"][0]["id"], VERSION)


class TasksAdd(Base):
    def write_file(self, doc):
        p = os.path.join(self.tmp.name, "tasks.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False)
        return p

    def test_create_then_unchanged_then_conflict(self):
        f = self.write_file(TASKS_JSON)
        rc, out, err = self.run_cli(["tasks", "add", f, "--project", "p1", "--dry-run"])
        self.assertEqual(rc, 0, err)
        self.assertIn("would create 3", out)
        self.assertEqual(self.writes(), [])
        rc, out, err = self.run_cli(["tasks", "add", f, "--project", "p1", "--json"])
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["counts"], {"created": 3, "unchanged": 0, "conflict": 0, "skipped": 0, "held_back": 0})
        self.assertEqual(len(Fake.st["envs"]), 1)
        rc, out, err = self.run_cli(["tasks", "add", f, "--project", "p1"])
        self.assertEqual(rc, 0, err)
        # the held-out task is sealed in the list, so it is not sent again (a re-post would count toward the pause)
        self.assertIn("created 0, unchanged 2, conflicts 0, skipped 0, held-out not sent 1", out)
        self.assertEqual(Fake.st.get("held_out_refusals", 0), 0)
        rc, out, _ = self.run_cli(["tasks", "add", f, "--project", "p1", "--held-out"])
        self.assertEqual(rc, 1)
        self.assertEqual(Fake.st["held_out_refusals"], 1)
        changed = copy.deepcopy(TASKS_JSON)
        changed["tasks"][0]["osworld_task"]["instruction"] = "Something else."
        changed["verifier"]["spec"] = {"verifier": "drums_t6", "function": "check2"}
        rc, out, err = self.run_cli(["tasks", "add", self.write_file(changed), "--project", "p1"])
        self.assertEqual(rc, 1)
        self.assertIn("conflict", out)
        self.assertIn("documents-state v2", out)
        rc, out, _ = self.run_cli(["tasks", "list", "--project", "p1"])
        self.assertIn("shopping-list", out)

    def test_bad_file_and_skipped(self):
        rc, _, err = self.run_cli(["tasks", "add", os.path.join(self.tmp.name, "missing.json"), "--project", "p1"])
        self.assertEqual(rc, 2)
        bad = copy.deepcopy(TASKS_JSON)
        bad["tasks"][0]["key"] = "has space"
        rc, out, _ = self.run_cli(["tasks", "add", self.write_file(bad), "--project", "p1"])
        self.assertEqual(rc, 1)
        self.assertIn("skipped", out)

    @unittest.skipUnless(os.path.exists(COOKBOOK_TASKS), "the cookbook is not checked out beside this repo")
    def test_the_cookbook_file_parses(self):
        rc, out, err = self.run_cli(["tasks", "add", COOKBOOK_TASKS, "--project", "p1", "--dry-run"])
        self.assertEqual(rc, 0, err)
        self.assertIn("would create 4", out)

    def test_hash_matches_the_cookbook_canonical_form(self):
        self.assertEqual(console.canonical_json({"b": 1.5, "a": [True, None, "é"], "c": 1e21}), '{"a":[true,null,"\\u00e9"],"b":1.5,"c":1e+21}')


class Errors(Base):
    def test_401_403_404_429_hints_and_exit_1(self):
        rc, _, err = self.run_cli(["projects", "list"], env={"DRUMS_API_KEY": "drums_sk_zzzzzzzzzzzz_" + "Z" * 43})
        self.assertEqual(rc, 1)
        self.assertIn("drums login", err)
        self.assertIn("req_123", err)
        Fake.st["fail"]["/api/w/ws1/projects/p1/eval-reports"] = (403, "forbidden", "this API key does not have the scope evals:write", {"scope": "evals:write"})
        rc, out, err = self.run_cli(["evals", "open", "--project", "p1", "--version", VERSION, "--base-model", BASE_MODEL, "--json"])
        self.assertEqual(rc, 1)
        self.assertIn("lacks the scope evals:write", err)
        self.assertEqual(json.loads(out)["error"]["code"], "forbidden")
        rc, _, err = self.run_cli(["projects", "get", "nope"])
        self.assertEqual(rc, 1)
        self.assertIn("check --workspace and --project", err)
        Fake.st["fail"]["/api/w/ws1/projects"] = [(429, "rate_limited", "slow", None, {"Retry-After": "61"})]
        rc, _, err = self.run_cli(["projects", "list"])
        self.assertEqual(rc, 1)
        self.assertIn("rate limited: retry after 61 s", err)

    def test_get_retries_a_503(self):
        Fake.st["fail"]["/api/w/ws1/projects"] = [(503, "retryable_infrastructure_failure", "down", None, {"Retry-After": "0"})]
        rc, out, _ = self.run_cli(["projects", "list"])
        self.assertEqual(rc, 0)
        self.assertIn("p1", out)

    def test_no_credentials_and_no_workspace_exit_2(self):
        rc, _, err = self.run_cli(["projects", "list"], key=False)
        self.assertEqual(rc, 2)
        self.assertIn("drums login", err)
        rc, _, err = self.run_cli(["projects", "list"], env={"DRUMS_API_KEY": KEY}, key=False)
        self.assertEqual(rc, 2)
        self.assertIn("--workspace", err)
        rc, _, _ = self.run_cli(["projects"])
        self.assertEqual(rc, 2)

    def test_plain_http_off_loopback_is_refused_before_any_request(self):
        rc, _, err = self.run_cli(["projects", "list", "--base-url", "http://example.com"])
        self.assertEqual(rc, 2)
        self.assertIn("--allow-insecure-http", err)
        rc, _, err = self.run_cli(["login", "--base-url", "http://example.com", "--no-browser"], key=False)
        self.assertEqual(rc, 2)

    def test_redirect_is_not_followed(self):
        class Redirect(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "https://evil.example/steal")
                self.send_header("Content-Length", "0")
                self.end_headers()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            rc, _, err = self.run_cli(["projects", "list", "--base-url", f"http://127.0.0.1:{srv.server_address[1]}"])
        finally:
            srv.shutdown()
        self.assertEqual(rc, 1)
        self.assertIn("not followed", err)

    def test_expired_stored_key_warns(self):
        store = console.CredentialStore(self.cfg)
        store.save({"base_url": self.url, "workspace": "ws1", "key": KEY, "prefix": "abcdefghijkl", "expires_at": "2020-01-01T00:00:00Z"})
        rc, _, err = self.run_cli(["projects", "list"], key=False)
        self.assertEqual(rc, 0)
        self.assertIn("expired", err)


if __name__ == "__main__":
    unittest.main()
