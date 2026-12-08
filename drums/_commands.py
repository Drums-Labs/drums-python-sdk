"""The console commands of `drums`: login, logout, whoami, projects, tasks, task-sets, evals, train, models.

    drums login [--base-url URL] [--workspace SLUG] [--scopes a,b] [--expires-in-days N] [--no-browser]
    drums whoami | drums logout
    drums projects list | get SLUG | create --name N --job J [--target hosted|download|device]
    drums tasks list --project P [--split S] | add FILE --project P [--task KEY] [--split S]
    drums task-sets versions --project P
    drums evals open --project P --version ID (--base-model ID|SLUG | --endpoint-host H --model M --label L) [--seeds N]
    drums evals list|get ID|cancel ID --project P
    drums train start --project P --version ID (--base-model ID | --custom-model ID|REPO) [--compute-target own_modal|own_gpu_box]
    drums train list|get ID [--download-tasks PATH]|cancel ID --project P
    drums models list [--base] | add REPO [--revision REV]

Every command takes --json (one JSON document on stdout; messages go to stderr) and every command that writes takes
--dry-run (print the request it would send and send no write). Exit codes: 0 done; 1 the API refused, could not be
reached, or the operation did not fully succeed (tasks add with conflicts or skipped tasks); 2 bad arguments, a bad
file or no credentials.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import platform as _platform
import re
import socket
import sys
import time
import urllib.parse

from .console import (DEFAULT_BASE_URL, DEFAULT_KEY_DAYS, DEFAULT_SCOPES, ConsoleClient, ConsoleError, CredentialStore,
                      allow_insecure_from_env, expired, key_prefix, normalize_base_url, task_body_sha256, JS_WHITESPACE)
from .errors import InsecureTransport

#: Replaced by tests so the device poll does not wait in real time.
SLEEP = time.sleep
SPLITS = ("train", "validation", "held_out")
COMPUTE_TARGETS = ("own_modal", "own_gpu_box")
DESKTOP_RUNTIMES = ("drums_cloud", "own_host")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
KEY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,200}$")
NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
INSTRUCTION_MAX, TITLE_MAX, TASK_JSON_BYTES_MAX = 20_000, 200, 262_144
DRAFT_NOTE = ('Tasks are saved as "draft"; a task set version can be frozen from them once their verifier checks '
              "pass (drums task-sets versions shows what is frozen).")


class UsageError(ValueError):
    """Bad arguments or a bad local file: exit 2."""


# ---- context ----------------------------------------------------------------------------------------------------

class Ctx:
    def __init__(self, a, out, err, env=None):
        self.a, self.out, self.err = a, out, err
        self.env = os.environ if env is None else env
        self.store = CredentialStore()
        self.json = bool(getattr(a, "json", False))
        self.dry_run = bool(getattr(a, "dry_run", False))
        self.allow_insecure = bool(getattr(a, "allow_insecure_http", False)) or allow_insecure_from_env()
        self._profile = None
        self._profile_read = False

    # resolution -------------------------------------------------------------------------------------------------
    def base_url(self) -> str:
        explicit = getattr(self.a, "base_url", None) or self.env.get("DRUMS_BASE_URL")
        if explicit:
            return normalize_base_url(explicit)
        p = self.store.profile()
        return normalize_base_url(p["base_url"]) if p and p.get("base_url") else DEFAULT_BASE_URL

    def profile(self) -> dict | None:
        if not self._profile_read:
            self._profile = self.store.profile(self.base_url())
            self._profile_read = True
        return self._profile

    def key(self) -> tuple:
        """-> (key, source) where source is 'env' or 'stored'. UsageError when there is none."""
        env_key = (self.env.get("DRUMS_API_KEY") or "").strip()
        if env_key:
            return env_key, "env"
        p = self.profile()
        if p and p.get("key"):
            if expired(p.get("expires_at")):
                self.warn(f"the stored key {p.get('prefix') or ''} expired at {p.get('expires_at')}: run `drums login`")
            return p["key"], "stored"
        raise UsageError(f"not logged in to {self.base_url()}: run `drums login` (or set DRUMS_API_KEY)")

    def workspace(self) -> str:
        ws = getattr(self.a, "workspace", None) or self.env.get("DRUMS_WORKSPACE") or (self.profile() or {}).get("workspace")
        if not ws:
            raise UsageError("no workspace: pass --workspace SLUG or set DRUMS_WORKSPACE (or run `drums login`)")
        return ws

    def project(self) -> str:
        p = getattr(self.a, "project", None) or self.env.get("DRUMS_PROJECT")
        if not p:
            raise UsageError("no project: pass --project SLUG or set DRUMS_PROJECT")
        return p

    def client(self, key: str | None = None, auth: bool = True) -> ConsoleClient:
        if auth and key is None:
            key, _ = self.key()
        return ConsoleClient(self.base_url(), key, allow_insecure_http=self.allow_insecure)

    def w(self, rest: str = "") -> str:
        return f"/api/w/{urllib.parse.quote(self.workspace(), safe='')}/projects{rest}"

    def p(self, rest: str = "") -> str:
        return self.w(f"/{urllib.parse.quote(self.project(), safe='')}{rest}")

    # output -----------------------------------------------------------------------------------------------------
    def warn(self, msg: str) -> None:
        self.err.write(f"drums: {msg}\n")

    def say(self, msg: str = "") -> None:
        """Human output: stdout, or stderr under --json (stdout then holds only the JSON document)."""
        (self.err if self.json else self.out).write(msg + "\n")

    def emit(self, data, human=None) -> None:
        if self.json:
            self.out.write(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n")
        elif human is not None:
            human(data)

    def dry(self, method: str, path: str, body=None) -> int:
        if self.json:
            self.emit({"dry_run": True, "request": {"method": method, "path": path, "body": body}})
        else:
            self.out.write(f"dry run: would send {method} {path}\n")
            if body is not None:
                self.out.write(json.dumps(body, indent=2, sort_keys=True) + "\n")
        return 0


def table(ctx: Ctx, rows: list, cols: list, empty: str = "none") -> None:
    if not rows:
        ctx.out.write(f"{empty}\n")
        return
    cells = [[("" if r.get(c) is None else str(r.get(c))) for c in cols] for r in rows]
    widths = [max(len(c), *(len(row[i]) for row in cells)) for i, c in enumerate(cols)]
    ctx.out.write("  ".join(c.upper().ljust(widths[i]) for i, c in enumerate(cols)).rstrip() + "\n")
    for row in cells:
        ctx.out.write("  ".join(v.ljust(widths[i]) for i, v in enumerate(row)).rstrip() + "\n")


def fields(ctx: Ctx, obj: dict, keys: list) -> None:
    width = max(len(k) for k in keys)
    for k in keys:
        if k in obj:
            v = obj[k]
            ctx.out.write(f"{k.ljust(width)}  {json.dumps(v) if isinstance(v, (dict, list)) else ('-' if v is None else v)}\n")


# ---- login / logout / whoami ------------------------------------------------------------------------------------

def cmd_login(ctx: Ctx) -> int:
    a = ctx.a
    base = ctx.base_url()
    scopes = [s.strip() for s in (a.scopes.split(",") if a.scopes else DEFAULT_SCOPES) if s.strip()]
    if not 1 <= a.expires_in_days <= 365:
        raise UsageError("--expires-in-days must be 1 to 365: a key from `drums login` always expires")
    from . import __version__
    client = ConsoleClient(base, None, allow_insecure_http=ctx.allow_insecure)
    req = dict(client_version=__version__, hostname=socket.gethostname(), platform=f"{_platform.system()} {_platform.machine()}".strip(),
               workspace=a.workspace or ctx.env.get("DRUMS_WORKSPACE"), scopes=scopes, expires_in_days=a.expires_in_days)
    if ctx.dry_run:
        return ctx.dry("POST", "/api/device/code", {"client_name": "drums-cli", **{k: v for k, v in req.items() if v}})
    client._sleep = SLEEP
    start = client.device_start(**req)
    uri, code = start.get("verification_uri"), start.get("user_code")
    complete = start.get("verification_uri_complete") or uri
    ctx.err.write(f"To log in, open this page in a browser where you are signed in to Drums:\n\n    {complete}\n\n"
                  f"and check that it shows the code  {code}\n"
                  f"(or open {uri} and enter the code). Waiting for approval; the request expires in "
                  f"{int(start.get('expires_in') or 600) // 60} minutes.\n")
    if not a.no_browser:
        try:
            import webbrowser
            webbrowser.open(complete, new=2)
        except Exception:  # noqa: BLE001 - a missing browser is not an error; the URL is printed
            pass
    got = client.wait_for_approval(start)
    key = got.get("key")
    if not isinstance(key, str) or not key:
        raise ConsoleError(200, "the approved reply carried no key")
    ws = got.get("workspace") or {}
    profile = {
        "base_url": base,
        "workspace": ws.get("slug"),
        "workspace_name": ws.get("name"),
        "key": key,
        "key_id": got.get("key_id"),
        "prefix": got.get("prefix") or key_prefix(key),
        "scopes": got.get("scopes") or [],
        "expires_at": got.get("expires_at"),
        "saved_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
    }
    ctx.store.save(profile)
    public = {k: v for k, v in profile.items() if k != "key"}
    public["credentials_file"] = ctx.store.path
    if ctx.env.get("DRUMS_API_KEY"):
        ctx.warn("DRUMS_API_KEY is set and overrides the key just saved; unset it to use the new key")

    def human(_):
        ctx.out.write(f"Logged in to {ws.get('name') or ws.get('slug')} ({ws.get('slug')}) at {base}\n"
                      f"key {profile['prefix']}  scopes {', '.join(profile['scopes'])}  expires {profile['expires_at']}\n"
                      f"saved to {ctx.store.path}\n")
    ctx.emit(public, human)
    return 0


def cmd_logout(ctx: Ctx) -> int:
    base = ctx.base_url()
    p = ctx.profile()
    if not p:
        note = " (DRUMS_API_KEY is set; logout does not touch it)" if ctx.env.get("DRUMS_API_KEY") else ""
        ctx.emit({"logged_out": False, "base_url": base, "reason": "not logged in"}, lambda _: ctx.out.write(f"not logged in to {base}{note}\n"))
        return 0
    path = f"/api/w/{urllib.parse.quote(p.get('workspace') or '-', safe='')}/projects/-/key"
    if ctx.dry_run:
        return ctx.dry("DELETE", path)
    revoked, problem = None, None
    try:
        revoked = ConsoleClient(base, p["key"], allow_insecure_http=ctx.allow_insecure).call("DELETE", path)
    except ConsoleError as e:
        if e.status != 401:
            problem = e
    ctx.store.delete(base)
    out = {"logged_out": True, "base_url": base, "prefix": p.get("prefix"), "revoked": revoked is not None,
           "error": None if problem is None else str(problem)}

    def human(_):
        if revoked is not None:
            ctx.out.write(f"revoked key {p.get('prefix')} and removed it from {ctx.store.path}\n")
        elif problem is None:
            ctx.out.write(f"key {p.get('prefix')} was already revoked or expired; removed it from {ctx.store.path}\n")
        else:
            ctx.out.write(f"removed key {p.get('prefix')} from {ctx.store.path}, but the server did not revoke it: {problem}\n"
                          "it stays valid until it expires; revoke it on the workspace's API keys page\n")
    ctx.emit(out, human)
    if ctx.env.get("DRUMS_API_KEY"):
        ctx.warn("DRUMS_API_KEY is still set; logout does not touch it")
    return 1 if problem is not None else 0


def cmd_whoami(ctx: Ctx) -> int:
    key, source = ctx.key()
    me = ctx.client(key).call("GET", ctx.w("/-/key"))
    me = dict(me or {})
    me["base_url"], me["key_source"] = ctx.base_url(), source

    def human(m):
        ws, k = m.get("workspace") or {}, m.get("key") or {}
        ctx.out.write(f"workspace  {ws.get('name')} ({ws.get('slug')})\nrole       {m.get('role')}\nconsole    {m['base_url']}\n")
        if k:
            ctx.out.write(f"key        {k.get('prefix')} ({source})\nscopes     {', '.join(k.get('scopes') or [])}\nexpires    {k.get('expires_at') or 'never'}\n")
    ctx.emit(me, human)
    return 0


# ---- projects ---------------------------------------------------------------------------------------------------

def cmd_projects_list(ctx: Ctx) -> int:
    items = (ctx.client().call("GET", ctx.w()) or {}).get("items", [])
    ctx.emit({"items": items}, lambda d: table(ctx, d["items"], ["slug", "name", "status", "created_at"], "no projects"))
    return 0


def cmd_projects_get(ctx: Ctx) -> int:
    if ctx.a.slug:
        ctx.a.project = ctx.a.slug
    got = ctx.client().call("GET", ctx.p())

    def human(d):
        fields(ctx, d.get("project") or {}, ["slug", "name", "job", "status", "target", "allow_external_models", "held_out_evals_per_day", "id", "created_at"])
        for k, v in (d.get("counts") or {}).items():
            ctx.out.write(f"{k}: {json.dumps(v, sort_keys=True) if isinstance(v, dict) else v}\n")
    ctx.emit(got, human)
    return 0


def cmd_projects_create(ctx: Ctx) -> int:
    a = ctx.a
    target = {"kind": a.target}
    if a.target == "download" and a.format:
        target["format"] = a.format
    if a.target == "device":
        if not a.device:
            raise UsageError("--target device needs --device NAME")
        target["device"] = a.device
        if a.memory_gb:
            target["memory_gb"] = a.memory_gb
    body = {"name": a.name, "job": a.job, "target": target}
    if a.slug:
        body["slug"] = a.slug
    if ctx.dry_run:
        return ctx.dry("POST", ctx.w(), body)
    made = ctx.client().call("POST", ctx.w(), body)
    ctx.emit(made, lambda d: ctx.out.write(f"created project {d.get('slug')} ({d.get('id')})\n"))
    return 0


# ---- tasks ------------------------------------------------------------------------------------------------------

def all_tasks(ctx: Ctx, client, split: str | None = None, status: str | None = None, limit: int | None = None) -> list:
    out, cursor = [], None
    while True:
        q = {"limit": "200"}
        if cursor:
            q["cursor"] = cursor
        if split:
            q["split"] = split
        if status:
            q["status"] = status
        page = client.call("GET", ctx.p("/tasks?" + urllib.parse.urlencode(q))) or {}
        out += page.get("items", [])
        cursor = page.get("next_cursor")
        if not cursor or (limit and len(out) >= limit):
            return out[:limit] if limit else out


def cmd_tasks_list(ctx: Ctx) -> int:
    items = all_tasks(ctx, ctx.client(), ctx.a.split, ctx.a.status, ctx.a.limit)
    ctx.emit({"items": items}, lambda d: table(ctx, d["items"], ["key", "split", "status", "title", "id"], "no tasks"))
    return 0


def load_task_file(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except OSError as e:
        raise UsageError(f"{path}: {e.strerror or e}") from None
    except ValueError as e:
        raise UsageError(f"{path}: not JSON ({e})") from None
    if not isinstance(doc, dict):
        raise UsageError(f"{path}: expected an object with environment, verifier and tasks")
    for part in ("environment", "verifier", "tasks"):
        if part not in doc:
            raise UsageError(f"{path}: missing {part!r}")
    if not isinstance(doc["tasks"], list) or not doc["tasks"]:
        raise UsageError(f"{path}: tasks must be a list with at least one task")
    return doc


def task_from_entry(entry: dict) -> dict:
    """One entry of a task file -> the task the API takes. A desktop task (`osworld_task`) goes into body.setup whole,
    and its instruction is the body's instruction. An entry may also carry `body` directly."""
    if not isinstance(entry, dict):
        raise UsageError("every task must be an object")
    for f in ("key", "title", "split"):
        if f not in entry:
            raise UsageError(f"task {entry.get('key', '?')!r}: missing {f!r}")
    if "body" in entry:
        body = entry["body"]
        if not isinstance(body, dict) or "instruction" not in body:
            raise UsageError(f"task {entry['key']!r}: body needs an instruction")
        body = {"instruction": body["instruction"], "setup": body.get("setup") or {}, "expected": body.get("expected") or {}}
    elif "osworld_task" in entry:
        t = entry["osworld_task"]
        for f in ("id", "instruction", "evaluator"):
            if f not in t:
                raise UsageError(f"task {entry['key']!r}: osworld_task is missing {f!r}")
        body = {"instruction": t["instruction"], "setup": {"osworld_task": t}, "expected": entry.get("expected") or {}}
    else:
        raise UsageError(f"task {entry['key']!r}: needs osworld_task or body")
    return {"key": entry["key"], "title": entry["title"], "split": entry["split"], "family": entry.get("family"),
            "seed": entry.get("seed"), "body": body}


def build_plan(doc: dict, only_keys=(), only_split=None) -> dict:
    tasks = [task_from_entry(e) for e in doc["tasks"]]
    known = {t["key"] for t in tasks}
    unknown = [k for k in only_keys if k not in known]
    if unknown:
        raise UsageError(f"--task {', '.join(unknown)}: not in the task file")
    if only_keys:
        tasks = [t for t in tasks if t["key"] in set(only_keys)]
    if only_split:
        tasks = [t for t in tasks if t["split"] == only_split]
    env, ver = doc["environment"], doc["verifier"]
    for what, d, req in (("environment", env, ("name", "kind", "backend")), ("verifier", ver, ("name", "kind", "spec"))):
        for f in req:
            if f not in d:
                raise UsageError(f"{what}: missing {f!r}")
        if not NAME_PATTERN.match(str(d["name"])):
            raise UsageError(f"{what} name {d['name']!r}: lower-case letters, digits and hyphens, at most 64")
    seen = set()
    for t in tasks:
        if t["key"] in seen:
            raise UsageError(f"task key {t['key']!r} appears twice")
        seen.add(t["key"])
    return {
        "environment": {"name": env["name"], "kind": env["kind"], "backend": env["backend"], "recipe": env.get("recipe") or {}, "network": env.get("network") or {"mode": "off"}},
        "verifier": {"name": ver["name"], "kind": ver["kind"], "spec": ver["spec"]},
        "tasks": tasks,
    }


def task_problem(task: dict) -> str | None:
    if not KEY_PATTERN.match(str(task["key"])):
        return "key must be 1 to 200 characters from letters, digits and . _ : -"
    if not 1 <= len(str(task["title"]).strip()) <= TITLE_MAX:
        return f"title must be 1 to {TITLE_MAX} characters"
    if task["split"] not in SPLITS:
        return f"split must be one of {', '.join(SPLITS)}"
    n = len(str(task["body"]["instruction"]).strip(JS_WHITESPACE))
    if not 1 <= n <= INSTRUCTION_MAX:
        return f"instruction must be 1 to {INSTRUCTION_MAX} characters (it has {n})"
    for part in ("setup", "expected"):
        size = len(json.dumps(task["body"].get(part) or {}, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        if size > TASK_JSON_BYTES_MAX:
            return f"{part} is {size} bytes of JSON; the limit is {TASK_JSON_BYTES_MAX}"
    return None


def classify_task(existing, task, env_id, ver_id) -> tuple:
    if existing is None:
        return "create", ""
    if existing.get("split") != task["split"]:
        return "conflict", f"key exists in split {existing.get('split')}; a split cannot be changed"
    if task["split"] == "held_out":
        # a held-out task's content and hash are sealed: an existing key cannot be compared, only reported
        return "unchanged", "held-out: sealed, content not compared"
    if existing.get("body_sha256") != task_body_sha256(task["body"]):
        return "conflict", "key exists with different content; the API cannot edit a task"
    if env_id is not None and (existing.get("environment_id") != env_id or existing.get("verifier_id") != ver_id):
        return "conflict", "key exists with this content but is bound to another environment or verifier version"
    return "unchanged", ""


def _latest(rows: list, name: str):
    live = [r for r in rows if r.get("name") == name and r.get("status") not in ("retired", "failed")]
    return max(live, key=lambda r: r.get("version") or 0) if live else None


def cmd_tasks_add(ctx: Ctx) -> int:
    a = ctx.a
    plan = build_plan(load_task_file(a.file), a.task or (), a.split)
    if not plan["tasks"]:
        raise UsageError("no task is left after --task and --split")
    client = ctx.client()
    records: list = []

    def line(rec: dict) -> None:
        records.append(rec)
        ctx.say("  ".join(str(rec[k]) for k in ("kind", "name", "action", "detail", "id") if rec.get(k) not in (None, "")))

    got = client.call("GET", ctx.p()) or {}
    proj = got.get("project") or {}
    if proj.get("status") not in (None, "active"):
        raise ConsoleError(409, f"project {proj.get('slug')} is {proj.get('status')}; nothing can be added to it", "invalid_state")

    ids = {}
    for what, matches in (("environment", ("kind", "backend", "recipe", "network")), ("verifier", ("kind", "spec"))):
        want = plan[what]
        row = _latest((client.call("GET", ctx.p(f"/{what}s")) or {}).get("items", []), want["name"])
        if row is not None and all(row.get(f) == want[f] for f in matches):
            ids[what] = row["id"]
            line({"kind": what, "name": f"{want['name']} v{row.get('version')}", "action": "unchanged", "id": row["id"]})
            continue
        why = "" if row is None else f"v{row.get('version')} differs"
        nxt = (row.get("version") or 0) + 1 if row else 1
        if ctx.dry_run:
            ids[what] = None
            line({"kind": what, "name": f"{want['name']} v{nxt}", "action": "would create", "detail": why})
            continue
        made = client.call("POST", ctx.p(f"/{what}s"), want)
        ids[what] = made["id"]
        line({"kind": what, "name": f"{made.get('name')} v{made.get('version')}", "action": "created", "detail": why, "id": made["id"]})

    rows = all_tasks(ctx, client)
    by_key = {t.get("key"): t for t in rows if t.get("key")}
    # The console seals a held-out task's key and content (D29), so whether a held-out task of the file is already in
    # the project cannot be seen. Posting one that exists is refused and counts toward the project's pause on task
    # creation, so held-out tasks are sent only while the project has none, or when --held-out says to.
    sealed = sum(1 for t in rows if t.get("split") == "held_out" and not t.get("key"))
    hold_held_out = sealed > 0 and not getattr(a, "held_out", False)
    counts = {"created": 0, "unchanged": 0, "conflict": 0, "skipped": 0, "held_back": 0}
    env_id, ver_id = ids.get("environment"), ids.get("verifier")
    bound = env_id is not None and ver_id is not None
    for task in plan["tasks"]:
        name = f"{task['key']} ({task['split']})"
        problem = task_problem(task)
        if problem:
            counts["skipped"] += 1
            line({"kind": "task", "name": name, "action": "skipped", "detail": problem})
            continue
        existing = by_key.get(task["key"])
        if existing is None and task["split"] == "held_out" and hold_held_out:
            counts["held_back"] += 1
            line({"kind": "task", "name": name, "action": "not sent",
                  "detail": f"the project has {sealed} sealed held-out task(s) and cannot show whether this one is among them; pass --held-out to send it"})
            continue
        action, reason = classify_task(existing, task, env_id if bound else None, ver_id if bound else None)
        if action != "create":
            counts["conflict" if action == "conflict" else "unchanged"] += 1
            line({"kind": "task", "name": name, "action": action, "detail": reason, "id": existing.get("id")})
            continue
        body = {k: task[k] for k in ("key", "title", "split", "family", "seed", "body") if task.get(k) is not None}
        if ctx.dry_run:
            counts["created"] += 1
            line({"kind": "task", "name": name, "action": "would create"})
            continue
        try:
            made = client.call("POST", ctx.p("/tasks"), {**body, "environment_id": env_id, "verifier_id": ver_id})
        except ConsoleError as e:
            if e.status in (409, 429):
                counts["conflict"] += 1
                line({"kind": "task", "name": name, "action": "conflict", "detail": f"{e.code}: {e.message}"})
                continue
            raise
        if task["split"] != "held_out" and made.get("body_sha256") not in (None, task_body_sha256(task["body"])):
            counts["conflict"] += 1
            line({"kind": "task", "name": name, "action": "conflict", "detail": "created, but the stored hash differs from the local one", "id": made.get("id")})
            continue
        counts["created"] += 1
        line({"kind": "task", "name": name, "action": "created", "detail": made.get("status"), "id": made.get("id")})
    verb = "would create" if ctx.dry_run else "created"
    ctx.say(f"summary  {verb} {counts['created']}, unchanged {counts['unchanged']}, conflicts {counts['conflict']}, skipped {counts['skipped']}"
            + (f", held-out not sent {counts['held_back']}" if counts["held_back"] else ""))
    if counts["created"] and not ctx.dry_run:
        ctx.say(f"note  {DRAFT_NOTE}")
    ctx.emit({"dry_run": ctx.dry_run, "counts": counts, "records": records})
    return 1 if counts["conflict"] or counts["skipped"] else 0


def cmd_task_set_versions(ctx: Ctx) -> int:
    items = (ctx.client().call("GET", ctx.p("/task-set-versions")) or {}).get("items", [])
    if ctx.a.split:
        items = [v for v in items if v.get("split") == ctx.a.split]
    ctx.emit({"items": items}, lambda d: table(ctx, d["items"], ["name", "version", "split", "status", "task_count", "frozen_at", "id"], "no task set versions"))
    return 0


# ---- evals ------------------------------------------------------------------------------------------------------

def resolve_base_model(ctx: Ctx, client, ref: str) -> str:
    if _UUID.match(ref):
        return ref
    items = (client.call("GET", ctx.w("/-/base-models")) or {}).get("items", [])
    low = ref.lower()
    hits = [m for m in items if low in (str(m.get("slug", "")).lower(), str(m.get("display_name", "")).lower(), str(m.get("source_repo") or "").lower())]
    if len(hits) == 1:
        return hits[0]["id"]
    known = ", ".join(sorted(str(m.get("slug")) for m in items)) or "none"
    raise UsageError(f"--base-model {ref!r}: {'more than one' if hits else 'no'} base model matches (known: {known}); `drums models list --base` lists them")


def cmd_evals_open(ctx: Ctx) -> int:
    a = ctx.a
    client = ctx.client()
    if a.base_model and (a.endpoint_host or a.model):
        raise UsageError("give --base-model, or --endpoint-host with --model and --label, not both")
    if a.base_model:
        subject = {"kind": "base_model", "base_model_id": resolve_base_model(ctx, client, a.base_model)}
    elif a.endpoint_host and a.model:
        subject = {"kind": "external_endpoint", "label": a.label or a.model, "endpoint_host": a.endpoint_host, "model": a.model}
        if a.secret_ref:
            subject["secret_ref_id"] = a.secret_ref
    else:
        raise UsageError("give --base-model ID|SLUG, or --endpoint-host HOST --model NAME [--label L]")
    body = {"task_set_version_id": a.version, "subject": subject, "seeds": a.seeds}
    if ctx.dry_run:
        return ctx.dry("POST", ctx.p("/eval-reports"), body)
    made = client.call("POST", ctx.p("/eval-reports"), body)
    ctx.emit(made, lambda d: ctx.out.write(f"opened eval {d.get('id')}  {d.get('model_label')}  status {d.get('status')}\n"
                                           f"follow it: drums evals get {d.get('id')} --project {ctx.project()}\n"))
    return 0


def cmd_evals_list(ctx: Ctx) -> int:
    items = (ctx.client().call("GET", ctx.p("/eval-reports")) or {}).get("items", [])
    ctx.emit({"items": items}, lambda d: table(ctx, d["items"], ["id", "model_label", "status", "held_out", "success_rate", "attempts_valid", "created_at"], "no evals"))
    return 0


def cmd_evals_get(ctx: Ctx) -> int:
    got = ctx.client().call("GET", ctx.p(f"/eval-reports/{urllib.parse.quote(ctx.a.id, safe='')}")) or {}

    def human(d):
        fields(ctx, d, ["id", "model_label", "status", "held_out", "seeds", "attempts_total", "attempts_valid", "attempts_success",
                        "success_rate", "ci_low", "ci_high", "task_set_version_id", "created_at", "ended_at"])
        rows = d.get("rows")
        if isinstance(rows, list):
            ctx.out.write(f"rows: {len(rows)}\n")
        elif d.get("held_out"):
            ctx.out.write("rows: sealed (held-out: aggregates only)\n")
    ctx.emit(got, human)
    return 0


def cmd_evals_cancel(ctx: Ctx) -> int:
    path = ctx.p(f"/eval-reports/{urllib.parse.quote(ctx.a.id, safe='')}/cancel")
    if ctx.dry_run:
        return ctx.dry("POST", path, {})
    got = ctx.client().call("POST", path, {})
    ctx.emit(got, lambda d: ctx.out.write(f"eval {d.get('id')} is {d.get('status')}\n"))
    return 0


# ---- training ---------------------------------------------------------------------------------------------------

def resolve_custom_model(ctx: Ctx, client, ref: str) -> str:
    if _UUID.match(ref):
        return ref
    items = (client.call("GET", ctx.w("/-/custom-models")) or {}).get("items", [])
    hits = [m for m in items if ref in (m.get("repo"), m.get("slug"))]
    if hits:
        return hits[0]["id"]  # newest first
    raise UsageError(f"--custom-model {ref!r}: not in this workspace's models; add it with `drums models add {ref}`")


def print_own_compute(ctx: Ctx, oc, run_id: str | None = None) -> None:
    if not oc:
        return
    w = ctx.say
    w("")
    w("Run it on your compute (the same steps the console shows)")
    w("")
    w("rl-config.toml:")
    for ln in str(oc.get("toml") or "").rstrip("\n").split("\n"):
        w("    " + ln)
    for i, s in enumerate(oc.get("steps") or [], 1):
        w("")
        w(f"{i}. {s.get('title')}")
        if s.get("text"):
            w("   " + str(s["text"]))
        if s.get("code"):
            for ln in str(s["code"]).rstrip("\n").split("\n"):
                w("    " + ln)
    t = oc.get("tasks") or {}
    w("")
    if t.get("ok"):
        w(f"tasks: {t.get('count')} in {t.get('file')}; save them with: drums train get {run_id or '<run id>'} --project {ctx.project()} --download-tasks {t.get('file')}")
    elif t:
        w(f"tasks: cannot be exported: {t.get('message') or ''} {json.dumps(t.get('problems') or [])[:500]}")
    if oc.get("reporting_note"):
        w("")
        w("note: " + str(oc["reporting_note"]))


def cmd_train_start(ctx: Ctx) -> int:
    a = ctx.a
    if bool(a.base_model) == bool(a.custom_model):
        raise UsageError("give exactly one of --base-model (a catalogue id) or --custom-model (an id or Hugging Face repo you added)")
    if a.checkpoint_every > a.steps:
        raise UsageError("--checkpoint-every must not be more than --steps")
    client = ctx.client()
    body = {
        "name": a.name or f"run-{_dt.datetime.now().strftime('%Y%m%d-%H%M')}",
        "task_set_version_id": a.version,
        "config": {"algorithm": "grpo", "budget": {"unit": "steps", "amount": a.steps}, "max_turns_per_attempt": 15, "seeds": 1,
                   "checkpoint_every_steps": a.checkpoint_every},
        "compute_target": a.compute_target,
        "desktop_runtime": a.desktop_runtime,
        "compute": {"desktops": a.desktops, "hours": a.hours, "usd": a.usd},
    }
    if a.base_model:
        body["base_model"] = a.base_model
    else:
        body["custom_model_id"] = resolve_custom_model(ctx, client, a.custom_model)
    if ctx.dry_run:
        return ctx.dry("POST", ctx.p("/training-runs"), body)
    made = client.call("POST", ctx.p("/training-runs"), body) or {}
    if "own_compute" not in made and made.get("id"):
        made = client.call("GET", ctx.p(f"/training-runs/{made['id']}")) or made
    if ctx.json:
        ctx.emit(made)
    else:
        ctx.out.write(f"queued training run {made.get('name')} ({made.get('id')})  status {made.get('status')}\n")
    print_own_compute(ctx, made.get("own_compute"), made.get("id"))
    return 0


def cmd_train_list(ctx: Ctx) -> int:
    items = (ctx.client().call("GET", ctx.p("/training-runs")) or {}).get("items", [])
    ctx.emit({"items": items}, lambda d: table(ctx, d["items"], ["id", "name", "base_model_label", "status", "compute_target", "created_at"], "no training runs"))
    return 0


def cmd_train_get(ctx: Ctx) -> int:
    client = ctx.client()
    got = client.call("GET", ctx.p(f"/training-runs/{urllib.parse.quote(ctx.a.id, safe='')}")) or {}
    if ctx.json:
        ctx.emit(got)
    else:
        fields(ctx, got, ["id", "name", "status", "status_reason", "base_model_label", "model_repo", "model_revision", "compute_target",
                          "desktop_runtime", "compute_config", "config", "task_set_version_id", "steps_total", "created_at", "ended_at"])
        if got.get("trainer"):
            ctx.out.write(f"trainer: {json.dumps(got['trainer'], sort_keys=True)}\n")
        if isinstance(got.get("checkpoints"), list):
            ctx.out.write(f"checkpoints: {len(got['checkpoints'])}\n")
    print_own_compute(ctx, got.get("own_compute"), got.get("id"))
    if ctx.a.download_tasks:
        raw = client.call("GET", ctx.p(f"/task-set-versions/{urllib.parse.quote(str(got.get('task_set_version_id')), safe='')}/train-export"), raw=True)
        with open(ctx.a.download_tasks, "wb") as f:
            f.write(raw)
        n = raw.count(b"\n")
        ctx.say(f"saved {n} tasks to {ctx.a.download_tasks}")
    return 0


def cmd_train_cancel(ctx: Ctx) -> int:
    path = ctx.p(f"/training-runs/{urllib.parse.quote(ctx.a.id, safe='')}/cancel")
    if ctx.dry_run:
        return ctx.dry("POST", path, {})
    got = ctx.client().call("POST", path, {})
    ctx.emit(got, lambda d: ctx.out.write(f"training run {d.get('id')} is {d.get('status')}\n"))
    return 0


# ---- models -----------------------------------------------------------------------------------------------------

def cmd_models_list(ctx: Ctx) -> int:
    if ctx.a.base:
        items = (ctx.client().call("GET", ctx.w("/-/base-models")) or {}).get("items", [])
        ctx.emit({"items": items}, lambda d: table(ctx, d["items"], ["slug", "display_name", "own", "training_use_allowed", "id"], "no base models"))
    else:
        items = (ctx.client().call("GET", ctx.w("/-/custom-models")) or {}).get("items", [])
        ctx.emit({"items": items}, lambda d: table(ctx, d["items"], ["repo", "revision", "display_name", "gated", "id"], "no models added yet"))
    return 0


def cmd_models_add(ctx: Ctx) -> int:
    body = {"repo": ctx.a.repo}
    if ctx.a.revision:
        body["revision"] = ctx.a.revision
    if ctx.dry_run:
        return ctx.dry("POST", ctx.w("/-/custom-models"), body)
    got = ctx.client().call("POST", ctx.w("/-/custom-models"), body) or {}
    m = got.get("model") or {}
    ctx.emit(got, lambda d: ctx.out.write(f"{'added' if d.get('created') else 'already added'} {m.get('repo')} at {m.get('revision')} ({m.get('id')})\n"))
    for w in m.get("warnings") or []:
        ctx.warn(str(w))
    return 0


# ---- billing (prepaid credits) ----------------------------------------------------------------------------------

def _usd(cents):
    if cents is None:
        return "-"
    return f"{'-' if cents < 0 else ''}${abs(cents) / 100:,.2f}"


def _usd_micros(m):
    if m is None:
        return "-"
    usd = abs(m) / 1_000_000
    text = f"{usd:,.2f}" if usd >= 0.01 or usd == 0 else f"{usd:,.4f}"
    return f"{'-' if m < 0 else ''}${text}"


def cmd_billing_balance(ctx: Ctx) -> int:
    b = ctx.client().billing(ctx.workspace()).balance()

    def human(d):
        ctx.out.write(f"balance      {_usd(d.get('balance_cents'))}\n")
        ctx.out.write(f"policy       {d.get('billing_policy')}\n")
        ctx.out.write(f"can start    {'yes' if d.get('can_start') else 'no: add credits in the console, Settings, Billing'}\n")
        pm = d.get("payment_method") or {}
        ctx.out.write(f"payment      {pm.get('label') or 'none saved'}\n")
        ctx.out.write(f"auto reload  {'on' if d.get('auto_reload_active') else 'off'}\n")
        if d.get("payment_hold"):
            ctx.out.write("hold         card charges are paused until the payment method is updated\n")
    ctx.emit(b, human)
    return 0


def cmd_billing_usage(ctx: Ctx) -> int:
    u = ctx.client().billing(ctx.workspace()).usage(ctx.a.days)

    def human(d):
        ctx.out.write(f"since {d.get('from')}: {_usd_micros(d.get('total_micros'))} at list price\n")
        if ctx.a.by == "run":
            table(ctx, [{"kind": r.get("kind"), "name": r.get("name"), "usd": _usd_micros(r.get("micros"))} for r in d.get("runs") or []],
                  ["kind", "name", "usd"], "no usage")
        else:
            table(ctx, [{"service": s.get("service"), "usd": _usd_micros(s.get("micros"))} for s in d.get("services") or []],
                  ["service", "usd"], "no usage")
    ctx.emit(u, human)
    return 0


def cmd_billing_purchases(ctx: Ctx) -> int:
    rows = ctx.client().billing(ctx.workspace()).purchases()
    ctx.emit({"purchases": rows}, lambda d: table(
        ctx, [{"created_at": r.get("created_at"), "kind": r.get("kind"), "amount": _usd(r.get("amount_cents")), "status": r.get("status"),
               "method": r.get("method")} for r in d["purchases"]], ["created_at", "kind", "amount", "status", "method"], "no purchases"))
    return 0


# ---- parser -----------------------------------------------------------------------------------------------------

def _parents():
    conn = argparse.ArgumentParser(add_help=False)
    g = conn.add_argument_group("connection")
    g.add_argument("--base-url", help=f"the Drums console (default: the logged-in one, DRUMS_BASE_URL, or {DEFAULT_BASE_URL})")
    g.add_argument("--workspace", help="workspace slug (default: DRUMS_WORKSPACE, else the logged-in workspace)")
    g.add_argument("--json", action="store_true", help="print one JSON document on stdout; messages go to stderr")
    g.add_argument("--allow-insecure-http", action="store_true", help="allow sending the key over plain http to a host that is not this machine")
    proj = argparse.ArgumentParser(add_help=False)
    proj.add_argument("--project", help="project slug (default: DRUMS_PROJECT)")
    write = argparse.ArgumentParser(add_help=False)
    write.add_argument("--dry-run", action="store_true", help="print the request that would be sent; send no write")
    return conn, proj, write


def _group(sub, name, help_):
    p = sub.add_parser(name, help=help_)
    p.set_defaults(func=None, group=p)
    return p, p.add_subparsers(dest=f"{name}_command", metavar="command")


def add_commands(sub) -> None:
    conn, proj, write = _parents()

    p = sub.add_parser("login", parents=[conn, write], help="log in with your browser (device flow); stores a scoped, expiring key")
    p.add_argument("--scopes", help=f"comma-separated scopes to request (default {','.join(DEFAULT_SCOPES)})")
    p.add_argument("--expires-in-days", type=int, default=DEFAULT_KEY_DAYS, help=f"key lifetime to request, 1 to 365 (default {DEFAULT_KEY_DAYS})")
    p.add_argument("--no-browser", action="store_true", help="print the URL only; do not open a browser")
    p.set_defaults(func=cmd_login)
    sub.add_parser("logout", parents=[conn, write], help="revoke the stored key and remove it").set_defaults(func=cmd_logout)
    sub.add_parser("whoami", parents=[conn], help="the workspace, role and key in use").set_defaults(func=cmd_whoami)

    _, s = _group(sub, "projects", "list, show and create projects")
    s.add_parser("list", parents=[conn]).set_defaults(func=cmd_projects_list)
    p = s.add_parser("get", parents=[conn, proj])
    p.add_argument("slug", nargs="?")
    p.set_defaults(func=cmd_projects_get)
    p = s.add_parser("create", parents=[conn, write])
    p.add_argument("--name", required=True)
    p.add_argument("--job", required=True, help="what the agent should do, in a sentence")
    p.add_argument("--slug")
    p.add_argument("--target", choices=("hosted", "download", "device"), default="hosted", help="where the trained model will run")
    p.add_argument("--format", choices=("safetensors", "gguf"))
    p.add_argument("--device")
    p.add_argument("--memory-gb", type=float)
    p.set_defaults(func=cmd_projects_create)

    _, s = _group(sub, "tasks", "list tasks, add tasks from a file")
    p = s.add_parser("list", parents=[conn, proj])
    p.add_argument("--split", choices=SPLITS)
    p.add_argument("--status")
    p.add_argument("--limit", type=int)
    p.set_defaults(func=cmd_tasks_list)
    p = s.add_parser("add", parents=[conn, proj, write], help="create what a task file has and the project lacks (safe to run again)")
    p.add_argument("file", help="tasks.json: {environment, verifier, tasks:[{key, title, split, family?, seed?, osworld_task|body, expected?}]}")
    p.add_argument("--task", action="append", metavar="KEY", help="only this task key (repeatable)")
    p.add_argument("--split", choices=SPLITS)
    p.add_argument("--held-out", action="store_true",
                   help="send held-out tasks even though the project already has sealed ones (a key that exists is refused and counts toward the pause on task creation)")
    p.set_defaults(func=cmd_tasks_add)

    _, s = _group(sub, "task-sets", "task set versions")
    p = s.add_parser("versions", parents=[conn, proj])
    p.add_argument("--split", choices=SPLITS)
    p.set_defaults(func=cmd_task_set_versions)

    _, s = _group(sub, "evals", "open, list and read evals")
    p = s.add_parser("open", parents=[conn, proj, write])
    p.add_argument("--version", required=True, help="frozen task set version id")
    p.add_argument("--base-model", help="base model id or slug (drums models list --base)")
    p.add_argument("--endpoint-host", help="an external model's API host")
    p.add_argument("--model", help="the external model's name")
    p.add_argument("--label")
    p.add_argument("--secret-ref", help="a model key reference id (recorded only)")
    p.add_argument("--seeds", type=int, default=3)
    p.set_defaults(func=cmd_evals_open)
    s.add_parser("list", parents=[conn, proj]).set_defaults(func=cmd_evals_list)
    for name, fn, parents in (("get", cmd_evals_get, [conn, proj]), ("cancel", cmd_evals_cancel, [conn, proj, write])):
        p = s.add_parser(name, parents=parents)
        p.add_argument("id")
        p.set_defaults(func=fn)

    _, s = _group(sub, "train", "queue and follow training runs on your own compute")
    p = s.add_parser("start", parents=[conn, proj, write])
    p.add_argument("--version", required=True, help="frozen train task set version id")
    p.add_argument("--base-model", help="a catalogue model id")
    p.add_argument("--custom-model", help="a model you added (id, or its Hugging Face repo)")
    p.add_argument("--name")
    p.add_argument("--compute-target", choices=COMPUTE_TARGETS, default="own_modal")
    p.add_argument("--desktop-runtime", choices=DESKTOP_RUNTIMES, default="drums_cloud")
    p.add_argument("--steps", type=int, default=64)
    p.add_argument("--checkpoint-every", type=int, default=1)
    p.add_argument("--desktops", type=int, default=128)
    p.add_argument("--hours", type=int, default=8)
    p.add_argument("--usd", type=int, default=500)
    p.set_defaults(func=cmd_train_start)
    s.add_parser("list", parents=[conn, proj]).set_defaults(func=cmd_train_list)
    p = s.add_parser("get", parents=[conn, proj])
    p.add_argument("id")
    p.add_argument("--download-tasks", metavar="PATH", help="save the run's train tasks (tasks.jsonl) here")
    p.set_defaults(func=cmd_train_get)
    p = s.add_parser("cancel", parents=[conn, proj, write])
    p.add_argument("id")
    p.set_defaults(func=cmd_train_cancel)

    _, s = _group(sub, "models", "the workspace's own models from Hugging Face")
    p = s.add_parser("list", parents=[conn])
    p.add_argument("--base", action="store_true", help="list every base model evals can use (platform and own)")
    p.set_defaults(func=cmd_models_list)
    p = s.add_parser("add", parents=[conn, write])
    p.add_argument("repo", help="org/name on Hugging Face")
    p.add_argument("--revision", help="branch, tag or commit (default main; stored pinned to its commit)")
    p.set_defaults(func=cmd_models_add)

    _, s = _group(sub, "billing", "the workspace's prepaid credits (where billing is switched on)")
    s.add_parser("balance", parents=[conn], help="the balance and whether new work can start").set_defaults(func=cmd_billing_balance)
    p = s.add_parser("usage", parents=[conn], help="usage at list price by service or by run")
    p.add_argument("--days", type=int, default=30, help="1 to 90 (default 30)")
    p.add_argument("--by", choices=("service", "run"), default="service")
    p.set_defaults(func=cmd_billing_usage)
    s.add_parser("purchases", parents=[conn], help="purchases and auto reloads").set_defaults(func=cmd_billing_purchases)


COMMANDS = ("login", "logout", "whoami", "projects", "tasks", "task-sets", "evals", "train", "models", "billing")


def run(a, out=None, err=None, env=None) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    if a.func is None:
        a.group.print_help(out)
        return 2
    ctx = Ctx(a, out, err, env)
    try:
        return a.func(ctx)
    except ConsoleError as e:
        err.write(f"drums: {e}\n")
        h = e.hint()
        if h:
            err.write(f"hint: {h}\n")
        if e.details and e.status not in (0,):
            detail = {k: v for k, v in e.details.items() if k != "scope"}
            if detail:
                err.write(f"details: {json.dumps(detail, sort_keys=True)[:2000]}\n")
        if ctx.json:
            out.write(json.dumps({"error": {"status": e.status, "code": e.code, "message": e.message, "request_id": e.request_id,
                                            "details": e.details, "hint": h}}, indent=2, sort_keys=True) + "\n")
        return 1
    except (UsageError, InsecureTransport) as e:
        msg = e.message if isinstance(e, InsecureTransport) else str(e)
        if isinstance(e, InsecureTransport):
            msg = f"refusing to send the key over plain http to {e.host}: use https, or --allow-insecure-http"
        err.write(f"drums: {msg}\n")
        if ctx.json:
            out.write(json.dumps({"error": {"status": 0, "code": "usage", "message": msg}}, sort_keys=True) + "\n")
        return 2
    except ValueError as e:
        err.write(f"drums: {e}\n")
        return 2
    except KeyboardInterrupt:
        err.write("drums: interrupted\n")
        return 130
