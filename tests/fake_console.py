"""A fake Drums console on localhost for the MCP console tools and the CLI verbs.

Every route of a `layer: console` tool in drums/mcp_tools.json is answered: the request is matched to the tool's path
template, logged as (method, path, query, body, authorization) and answered with `Fake.replies[tool]` (a value, a list
popped one per call, or a callable(match) -> (status, body)). Without a reply it answers 200 with a small record that
echoes the path parameters. Scopes are enforced per key like the console: 403 forbidden with details.scope. A tool
with `gate: managed_training` answers 403 feature_disabled unless `Fake.managed` is true.
"""
from __future__ import annotations

import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
# the catalogue of the drums package these tests import (the checkout, or the installed wheel in the release job)
import drums as _drums  # noqa: E402

CATALOGUE = os.path.join(os.path.dirname(os.path.abspath(_drums.__file__)), "mcp_tools.json")
KEY = "drums_sk_abcdefghijkl_" + "Q" * 43
WS = "acme"
ALL_SCOPES = ["computers:read", "computers:write", "runs:read", "runs:write", "templates:read", "usage:read", "audit:read",
              "projects:read", "projects:write", "evals:write", "training:write", "keys:admin", "billing:read",
              "billing:write_caps", "members:read", "secrets:read", "secrets:write"]

# the routes behind the gateway-served project read tools (the SDK calls the console for them)
EXTRA = [("list_projects", "GET", "/api/w/{workspace}/projects", "projects:read"),
         ("get_project", "GET", "/api/w/{workspace}/projects/{project}", "projects:read"),
         ("list_task_set_versions", "GET", "/api/w/{workspace}/projects/{project}/task-set-versions", "projects:read"),
         ("list_eval_reports", "GET", "/api/w/{workspace}/projects/{project}/eval-reports", "projects:read"),
         ("get_eval_report", "GET", "/api/w/{workspace}/projects/{project}/eval-reports/{report_id}", "projects:read"),
         ("list_training_runs", "GET", "/api/w/{workspace}/projects/{project}/training-runs", "projects:read"),
         # CLI-only routes
         ("cli_tasks_post", "POST", "/api/w/{workspace}/projects/{project}/tasks", "projects:write"),
         ("cli_envs_get", "GET", "/api/w/{workspace}/projects/{project}/environments", "projects:read"),
         ("cli_verifiers_get", "GET", "/api/w/{workspace}/projects/{project}/verifiers", "projects:read"),
         ("keys_list", "GET", "/api/w/{workspace}/api-keys", "keys:admin"),
         ("keys_create", "POST", "/api/w/{workspace}/api-keys", "keys:admin"),
         ("keys_revoke", "POST", "/api/w/{workspace}/api-keys/{key_id}/revoke", "keys:admin"),
         ("audit", "GET", "/api/w/{workspace}/audit-logs", "audit:read")]


def routes():
    with open(CATALOGUE, encoding="utf-8") as f:
        cat = json.load(f)["tools"]
    out = []
    for t in cat:
        if t.get("layer") == "console":
            out.append((t["name"], t["http"]["method"], t["http"]["path"], t.get("scope"), t.get("gate")))
    for name, m, p, s in EXTRA:
        out.append((name, m, p, s, None))
    compiled = []
    for name, m, p, s, g in out:
        rx = "^" + re.sub(r"\\\{([a-z_]+)\\\}", r"(?P<\1>[^/]+)", re.escape(p)) + "$"
        compiled.append((name, m, re.compile(rx), s, g, p))
    # most specific first: a literal segment beats a parameter ("-/key" before "{project}")
    compiled.sort(key=lambda r: (r[5].count("{"), -len(r[5])))
    return compiled


ROUTES = routes()


class Fake(BaseHTTPRequestHandler):
    log: list = []
    replies: dict = {}
    scopes: set = set(ALL_SCOPES)
    managed = False
    workspace = WS

    @classmethod
    def reset(cls):
        cls.log, cls.replies, cls.scopes, cls.managed, cls.workspace = [], {}, set(ALL_SCOPES), False, WS

    def log_message(self, *a):
        pass

    def _send(self, code, obj=None, raw=None, ctype="application/json"):
        b = raw if raw is not None else (b"" if obj is None else json.dumps(obj).encode())
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _err(self, code, err, msg, details=None):
        self._send(code, {"error": msg, "code": err, "request_id": "req_fake", "details": details})

    def _handle(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        body = json.loads(raw) if raw else None
        u = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        auth = self.headers.get("Authorization")
        hit, names = None, []
        for name, m, rx, scope, gate, tmpl in ROUTES:
            mm = rx.match(u.path)
            if mm and m == method and (hit is None or tmpl == hit[4]):
                names.append(name)
                if hit is None:
                    hit = (name, mm.groupdict(), scope, gate, tmpl)
        Fake.log.append({"method": method, "path": u.path, "query": q, "body": body, "auth": auth, "tool": hit and hit[0], "tools": names})
        if auth != f"Bearer {KEY}":
            return self._err(401, "unauthenticated", "invalid API key")
        if hit is None:
            return self._err(404, "not_found", "no such route")
        name, params, scope, gate, _ = hit
        ws = params.get("workspace")
        if ws is not None and ws not in (Fake.workspace, "-"):
            return self._err(404, "not_found", "not found")
        if scope and scope not in Fake.scopes:
            return self._err(403, "forbidden", f"this API key does not have the scope {scope}", {"scope": scope})
        if gate == "managed_training" and not Fake.managed:
            return self._err(403, "feature_disabled", "managed training is not enabled for this workspace", {"feature": "managed_training"})
        rep = next((Fake.replies[n] for n in names if n in Fake.replies), None)
        if isinstance(rep, list):
            rep = rep.pop(0) if len(rep) > 1 else rep[0]
        if callable(rep):
            rep = rep({"params": params, "query": q, "body": body})
        if rep is None:
            if name == "whoami":
                rep = {"workspace": {"slug": Fake.workspace}, "role": "owner", "key": {"prefix": KEY[:21], "scopes": sorted(Fake.scopes)}}
            else:
                rep = {"ok": True, "tool": name, **{k: v for k, v in params.items() if k != "workspace"}}
                if name.startswith("list_") or name.startswith("cli_"):
                    rep = {"items": [{"id": f"{name}-{i}", "n": i} for i in range(3)]}
        if isinstance(rep, tuple):
            code, rep = rep
        else:
            code = 201 if method == "POST" and name.startswith(("create_", "freeze_", "start_", "request_", "add_")) else 200
        if isinstance(rep, bytes):
            return self._send(code, raw=rep, ctype="application/octet-stream")
        if code >= 400:
            return self._err(code, rep.get("code", "invalid_request"), rep.get("error", "refused"), rep.get("details"))
        self._send(code, rep)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PATCH(self):
        self._handle("PATCH")

    def do_DELETE(self):
        self._handle("DELETE")


class Server:
    def __enter__(self):
        Fake.reset()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *a):
        self.httpd.shutdown()
        self.httpd.server_close()
