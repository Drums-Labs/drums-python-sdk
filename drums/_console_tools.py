"""The console layer of the MCP tools: every tool of drums/mcp_tools.json with `layer: console` (and the seven project
read tools the gateway serves from its database), called on the console API with the same key.

A console tool's `http` block says the route: path parameters in braces come from the arguments, `{workspace}` from
the key (DRUMS_WORKSPACE, the stored login, or `GET /api/w/-/projects/-/key`), `query` and `body` name the arguments
sent. `paginate` is `server` (limit and cursor go to the route) or `client` (the route's items are paged here with an
offset cursor `o:<n>`). Tools with a `handler` have code below: the watch tools, text and image replies, the managed
training gate and the billing caps.

The gateway's server (services/gateway/src/mcp/console.ts in Drums-Labs/drums) implements the same rules over HTTP to
the console with the caller's key, so both servers answer the same way.
"""
from __future__ import annotations

import base64
import os
import re
import time
import urllib.parse

from .console import DEFAULT_BASE_URL, ConsoleClient, ConsoleError, CredentialStore, allow_insecure_from_env, normalize_base_url

#: Replaced by tests so a watch does not wait in real time.
SLEEP = time.sleep
CLOCK = time.monotonic
POLL_S = 3.0
PENDING_MANAGED = ("Drums GPUs (managed training) is not enabled for this workspace yet: this step is pending the managed "
                   "training release. Train on your own compute instead (compute_target own_modal or own_gpu_box), or ask "
                   "Drums to switch it on for the workspace.")
EVAL_END = ("completed", "failed", "cancelled")
RUN_END = ("succeeded", "failed", "cancelled")
DEPLOY_END = ("live", "stopped", "failed")


class ConsoleToolError(Exception):
    """A tool failure: one line saying what went wrong and how to fix it."""


def _items(reply) -> list:
    if isinstance(reply, list):
        return reply
    if isinstance(reply, dict):
        for v in reply.values():
            if isinstance(v, list):
                return v if "items" not in reply else reply["items"]
    return []


def explain(e: ConsoleError, tool: dict) -> str:
    """A console error as one line an agent can act on: what failed, the code, the fix, the request id."""
    hint = None
    scope = e.details.get("scope") if isinstance(e.details, dict) else None
    if e.status == 403 and scope:
        hint = (f"this key lacks the scope {scope}; make a key that has it (Settings > API keys, or "
                f"`drums login --scopes ...,{scope}`)")
    elif e.status == 401 and "sign in" in (e.message or "").lower():
        hint = ("this console route takes a signed-in session only, not an API key: the console you reach does not open it "
                "to keys yet. Do this step in the console, or wait for the console release that opens it")
    elif e.status == 401:
        hint = "the key is wrong, revoked or expired; make a new one with `drums login`"
    elif e.status == 404 and "no such api route" in (e.message or "").lower():
        hint = "the console you reach does not serve this route yet (it ships with a later console release); do this step in the console"
    elif e.status == 404:
        hint = "check the project slug and ids (list_projects and the list_ tools give them) and that the key is of this workspace"
    elif e.status == 409:
        hint = "the record is not in a state that allows this; read it again (get_ tools) to see its status"
    elif e.status == 429:
        hint = f"rate limited; wait {int(e.retry_after or 5)} s and call again"
    elif e.status == 0:
        hint = "the console could not be reached; check DRUMS_BASE_URL and the network"
    else:
        hint = e.hint()
    # the console's own message may already say how to fix it (a 403 naming the scope does): say it once
    if hint and re.search(r"make a key|drums login", e.message or "", re.I):
        hint = None
    head = f"{tool['name']}: {e.status or 'no reply'}{' ' + e.code if e.code else ''}: {e.message}"
    tail = f" (request_id {e.request_id})" if e.request_id else ""
    return head + (f". Fix: {hint}" if hint else "") + tail


class ConsoleTools:
    """The console tools over one key. `client_factory()` returns a ConsoleClient; tests pass one over a fake transport."""

    def __init__(self, client_factory=None, workspace: str | None = None, env=None):
        self.env = os.environ if env is None else env
        self._factory = client_factory
        self._client = None
        self._workspace = workspace

    # connection ---------------------------------------------------------------------------------------------------
    def client(self) -> ConsoleClient:
        if self._client is None:
            if self._factory is not None:
                self._client = self._factory()
            else:
                base, key = self.connection()
                self._client = ConsoleClient(base, key, allow_insecure_http=allow_insecure_from_env())
        return self._client

    def connection(self) -> tuple:
        """-> (console base URL, key). The key is DRUMS_API_KEY, else DRUMS_TOKEN, else the stored login."""
        store = CredentialStore()
        explicit = self.env.get("DRUMS_BASE_URL")
        base = normalize_base_url(explicit) if explicit else None
        prof = store.profile(base) if base else store.profile()
        if base is None:
            base = normalize_base_url(prof["base_url"]) if prof and prof.get("base_url") else DEFAULT_BASE_URL
        key = (self.env.get("DRUMS_API_KEY") or self.env.get("DRUMS_TOKEN") or "").strip() or (prof or {}).get("key")
        if not key:
            raise ConsoleToolError("no API key: set DRUMS_API_KEY (or DRUMS_TOKEN), or run `drums login`")
        if self._workspace is None:
            self._workspace = (self.env.get("DRUMS_WORKSPACE") or "").strip() or (prof or {}).get("workspace") or None
        return base, key

    def workspace(self) -> str:
        if self._workspace is None:
            self.client()
        if self._workspace is None:
            try:
                me = self.client().call("GET", "/api/w/-/projects/-/key") or {}
            except ConsoleError as e:
                raise ConsoleToolError("the key's workspace is unknown: set DRUMS_WORKSPACE to its slug "
                                       f"(the console could not say: {e.status} {e.code or ''})") from None
            ws = me.get("workspace")
            self._workspace = (ws.get("slug") if isinstance(ws, dict) else ws) or None
            if not self._workspace:
                raise ConsoleToolError("the key's workspace is unknown: set DRUMS_WORKSPACE to its slug")
        return self._workspace

    # the generic call -----------------------------------------------------------------------------------------------
    def path(self, tool: dict, args: dict) -> str:
        p = tool["http"]["path"]
        out, i = [], 0
        while i < len(p):
            if p[i] == "{":
                j = p.index("}", i)
                name = p[i + 1:j]
                v = self.workspace() if name == "workspace" else args.get(name)
                if v is None or v == "":
                    raise ConsoleToolError(f"{tool['name']}: {name} is required")
                out.append(urllib.parse.quote(str(v), safe=""))
                i = j + 1
            else:
                out.append(p[i])
                i += 1
        path = "".join(out)
        http = tool["http"]
        q = {k: args[k] for k in http.get("query", ()) if args.get(k) is not None}
        if http.get("paginate") == "server":
            q.update({k: args[k] for k in ("limit", "cursor") if args.get(k) is not None})
        if q:
            path += "?" + urllib.parse.urlencode({k: ("true" if v is True else "false" if v is False else v) for k, v in q.items()})
        return path

    def body(self, tool: dict, args: dict):
        names = tool["http"].get("body")
        if names is None:
            return {} if tool["http"]["method"] in ("POST", "PATCH", "DELETE", "PUT") else None
        # null is sent only for a field whose schema allows it (null there clears a setting); otherwise it means "not given"
        props = (tool.get("inputSchema") or {}).get("properties") or {}

        def nullable(k):
            t = (props.get(k) or {}).get("type")
            return isinstance(t, list) and "null" in t
        return {k: args[k] for k in names if k in args and (args[k] is not None or nullable(k))}

    def request(self, tool: dict, args: dict, *, raw: bool = False, body=None):
        http = tool["http"]
        try:
            return self.client().call(http["method"], self.path(tool, args), self.body(tool, args) if body is None else body, raw=raw)
        except ConsoleError as e:
            if tool.get("gate") == "managed_training" and (e.code == "feature_disabled" or e.status == 404):
                raise ConsoleToolError(f"{tool['name']}: {PENDING_MANAGED}") from None
            raise ConsoleToolError(explain(e, tool)) from None

    def call(self, tool: dict, args: dict):
        handler = tool.get("handler")
        if handler:
            return getattr(self, "h_" + handler)(tool, args)
        out = self.request(tool, args)
        if tool["http"].get("paginate") == "client":
            return page(_items(out), args)
        return out

    # handlers -------------------------------------------------------------------------------------------------------
    def h_text(self, tool, args):
        raw = self.request(tool, args, raw=True)
        text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        lines = [ln for ln in text.splitlines() if ln.strip()]
        return {"lines": len(lines), "text": text if len(text) <= 200_000 else text[:200_000], "truncated": len(text) > 200_000}

    def h_image(self, tool, args):
        raw = self.request(tool, args, raw=True)
        return bytes(raw) if isinstance(raw, (bytes, bytearray)) else raw

    def h_start_training_run(self, tool, args):
        managed = args.get("compute_target") == "drums_managed"
        if args.get("managed") is not None and not managed:
            raise ConsoleToolError("start_training_run: managed is only for compute_target drums_managed")
        try:
            return self.client().call("POST", self.path(tool, args), self.body(tool, args))
        except ConsoleError as e:
            unknown_managed = e.status == 400 and "managed" in (e.message or "")
            if managed and (e.code == "feature_disabled" or unknown_managed
                            or (e.status == 400 and "compute_target" in (e.message or "") and "drums_managed" in (e.message or ""))):
                raise ConsoleToolError(f"start_training_run: {PENDING_MANAGED}") from None
            raise ConsoleToolError(explain(e, tool)) from None

    def h_billing_caps(self, tool, args):
        body = {k: args[k] for k in ("monthly_limit_cents", "spend_alert_cents") if args.get(k) is not None}
        for k in args.get("clear") or ():
            if k in body:
                raise ConsoleToolError(f"set_billing_caps: {k} is both set and cleared")
            body[k] = None
        if not body:
            raise ConsoleToolError("set_billing_caps: give monthly_limit_cents, spend_alert_cents or clear")
        return self.request(tool, args, body=body)

    def _watch(self, tool, args, summarize, ended):
        timeout = min(int(args["timeout_s"]) if args.get("timeout_s") is not None else 25, 50)
        t0 = CLOCK()
        rec = self.request(tool, args)
        first = summarize(rec)
        cur = first
        while not ended(cur) and CLOCK() - t0 < timeout:
            SLEEP(min(POLL_S, max(0.0, timeout - (CLOCK() - t0))))
            rec = self.request(tool, args)
            cur = summarize(rec)
            if cur != first:
                break
        done = ended(cur)
        out = dict(cur, done=done, changed=cur != first, waited_s=round(CLOCK() - t0, 1))
        if not done:
            out["next"] = f"call {tool['name']} again with the same id to keep watching"
        out["record"] = rec
        return out

    def h_watch_eval_report(self, tool, args):
        def s(r):
            r = r or {}
            return {"id": r.get("id"), "status": r.get("status"), "attempts_total": r.get("attempts_total"),
                    "attempts_valid": r.get("attempts_valid"), "attempts_success": r.get("attempts_success"),
                    "success_rate": r.get("success_rate"), "ci_low": r.get("ci_low"), "ci_high": r.get("ci_high"),
                    "cost_usd": r.get("cost_usd"), "error_message": r.get("error_message")}
        return self._watch(tool, args, s, lambda c: c["status"] in EVAL_END)

    def h_watch_training_run(self, tool, args):
        def s(r):
            r = r or {}
            m = r.get("managed") if isinstance(r.get("managed"), dict) else None
            cps = r.get("checkpoints") if isinstance(r.get("checkpoints"), list) else []
            last = cps[-1] if cps else None
            return {"id": r.get("id"), "status": r.get("status"), "status_reason": r.get("status_reason"),
                    "steps_done": r.get("steps_done", r.get("steps")), "checkpoints": len(cps),
                    "latest_checkpoint": {k: last.get(k) for k in ("id", "step", "metrics") if k in last} if isinstance(last, dict) else None,
                    "managed_phase": m.get("phase") if m else None, "queue_position": m.get("queue_position") if m else None,
                    "gpu_spent_usd": m.get("gpu_spent_usd") if m else None}
        return self._watch(tool, args, s, lambda c: c["status"] in RUN_END)

    def h_watch_deployment(self, tool, args):
        def s(r):
            r = r or {}
            return {"id": r.get("id"), "status": r.get("status"), "status_reason": r.get("status_reason"),
                    "endpoint_url": r.get("endpoint_url"), "served_by_drums": r.get("served_by_drums")}
        return self._watch(tool, args, s, lambda c: c["status"] in DEPLOY_END)

    # the project read tools the gateway serves from its database ---------------------------------------------------
    def _p(self, project: str, rest: str = "") -> str:
        q = urllib.parse.quote
        return f"/api/w/{q(self.workspace(), safe='')}/projects/{q(project, safe='')}{rest}"

    def _get(self, name, path):
        try:
            return self.client().call("GET", path)
        except ConsoleError as e:
            raise ConsoleToolError(explain(e, {"name": name})) from None

    def list_projects(self, a):
        q = urllib.parse.quote
        return {"projects": _items(self._get("list_projects", f"/api/w/{q(self.workspace(), safe='')}/projects"))}

    def get_project(self, a):
        return self._get("get_project", self._p(a["project"]))

    def list_task_set_versions(self, a):
        return {"task_set_versions": _items(self._get("list_task_set_versions", self._p(a["project"], "/task-set-versions")))}

    def list_eval_reports(self, a):
        return {"eval_reports": _items(self._get("list_eval_reports", self._p(a["project"], "/eval-reports")))}

    def get_eval_report(self, a):
        return self._get("get_eval_report", self._p(a["project"], f"/eval-reports/{urllib.parse.quote(a['report_id'], safe='')}"))

    def list_training_runs(self, a):
        return {"training_runs": _items(self._get("list_training_runs", self._p(a["project"], "/training-runs")))}

    def compare_reports(self, a):
        ids = list(dict.fromkeys(a["report_ids"]))
        if len(ids) < 2:
            raise ConsoleToolError("give at least two different reports")
        details = [self.get_eval_report({"project": a["project"], "report_id": i}) for i in ids]
        if len({d.get("task_set_version_id") for d in details}) > 1:
            raise ConsoleToolError("these reports are on different task-set versions and cannot be compared directly; evaluate the "
                                   "models on the same frozen version first")
        return {"comparison": compare_reports(details), "summaries": [summarize_report(d) for d in details]}


PROJECT_READ_TOOLS = ("list_projects", "get_project", "list_task_set_versions", "list_eval_reports", "get_eval_report",
                      "compare_reports", "list_training_runs")


def page(items: list, args: dict) -> dict:
    """Client-side paging of a route that returns every item: limit (default 50) and an offset cursor `o:<n>`."""
    limit = int(args.get("limit") or 50)
    cur = args.get("cursor")
    start = 0
    if cur:
        if not (isinstance(cur, str) and cur.startswith("o:") and cur[2:].isdigit()):
            raise ConsoleToolError("cursor is not one this tool gave; omit it for the first page")
        start = int(cur[2:])
    chunk = items[start:start + limit]
    nxt = start + limit
    return {"items": chunk, "next_cursor": f"o:{nxt}" if nxt < len(items) else None, "total": len(items)}


# ---- compare (a port of apps/console/features/tempo/compare.ts) --------------------------------------------------------
def summarize_report(r: dict) -> dict:
    v = r.get("version") or {}
    return {"id": r.get("id"), "model": r.get("model_label"), "status": r.get("status"),
            "task_set": f"{v.get('name')} v{v.get('version')} ({v.get('split')}, {v.get('task_count')} tasks)",
            "task_set_version_id": r.get("task_set_version_id"), "held_out": r.get("held_out"), "repeats": r.get("seeds"),
            "attempts_valid": r.get("attempts_valid"), "attempts_success": r.get("attempts_success"),
            "success_rate": r.get("success_rate"), "ci_low": r.get("ci_low"), "ci_high": r.get("ci_high"),
            "cost_usd": r.get("cost_usd"), "steps_total": r.get("steps_total"), "tokens_total": r.get("tokens_total")}


def _per_task(r: dict):
    rows = r.get("rows")
    if rows is None:
        return None
    m: dict = {}
    for row in rows:
        if not row.get("valid"):
            continue
        cur = m.setdefault(row["task_id"], [0, 0])
        cur[1] += 1
        if row.get("success"):
            cur[0] += 1
    return m


def compare_reports(reports: list) -> dict:
    notes = []
    s = [summarize_report(r) for r in reports]
    first = s[0]
    same = all(x["task_set_version_id"] == first["task_set_version_id"] for x in s)
    if not same:
        notes.append("The reports ran on different task set versions, so their success rates are not directly comparable.")
    for x in s:
        if x["status"] != "completed":
            notes.append(f"Report {x['id']} is {x['status']}, not completed: its figures are partial or empty.")
        elif x["success_rate"] is None:
            notes.append(f"Report {x['id']} has no success rate: it has no valid attempts.")
    rest = s[1:]
    delta = [x["success_rate"] - first["success_rate"] if first["success_rate"] is not None and x["success_rate"] is not None else None
             for x in rest]
    have = lambda x: x["ci_low"] is not None and x["ci_high"] is not None  # noqa: E731
    overlap = [(x["ci_low"] <= first["ci_high"] and first["ci_low"] <= x["ci_high"]) if have(first) and have(x) else None for x in rest]
    tasks = None
    if not same:
        notes.append("Per-task differences are only listed for reports on the same task set version.")
    else:
        maps = [_per_task(r) for r in reports]
        if any(m is None for m in maps):
            notes.append("Per-task results are not shown for a held-out task set, so the tasks that differ cannot be listed.")
        else:
            tasks = []
            for tid in sorted({k for m in maps for k in m}):
                succ = [m.get(tid, [0, 0])[0] for m in maps]
                att = [m.get(tid, [0, 0])[1] for m in maps]
                if len(set(succ)) > 1:
                    tasks.append({"task_id": tid, "successes": succ, "attempts": att})
            if len(tasks) > 50:
                notes.append(f"{len(tasks)} tasks differ; the first 50 are listed.")
                tasks = tasks[:50]
    return {"reports": s, "same_task_set_version": same, "success_rate_delta_vs_first": delta, "interval_overlaps_first": overlap,
            "tasks_that_differ": tasks, "notes": notes}


def image_b64(data: bytes) -> str:
    return base64.b64encode(data).decode()
