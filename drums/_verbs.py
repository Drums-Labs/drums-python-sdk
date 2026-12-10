"""The `drums` verbs that share the MCP catalogue: each one calls the same console route, with the same arguments and
the same error text, as the MCP tool it names (drums/_console_tools.py). So the command line and an agent's MCP client
can do the same things, and a change to a route changes both.

    drums projects status|update|archive|unarchive|delete
    drums environments list|create|retire        drums verifiers list|create
    drums tasks show|validate|upload|recheck|freeze|export
    drums task-sets show VERSION
    drums evals create|show|watch|compare|attempt
    drums train create|show|watch|episodes|recording
    drums deploy list|show|create|watch|stop|try
    drums keys list|create|revoke|rotate      (API keys; with --deployment: the deployment's endpoint keys)
    drums model exports|download
    drums task-families request|list|show
    drums members list   secrets list|create|delete   usage   limits show|set-spend-cap
    drums billing balance|usage|preferences|caps   audit
    drums desktops create|list|show|screenshot|exec|destroy   (the desktop gateway, DRUMS_URL)
    drums commands --json                         (every command and its options, for docs)

Every verb takes --json. A verb that writes takes --dry-run; one that stops, revokes or deletes asks first, or takes
--yes (an agent passes --yes after the user agreed).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.parse
import urllib.request

from ._console_tools import PENDING_MANAGED, PROJECT_READ_TOOLS, ConsoleToolError, ConsoleTools, page  # noqa: F401
from .console import CERT_HINT, ConsoleError

#: Replaced by tests.
SLEEP = time.sleep
_CATALOGUE = None


def catalogue() -> dict:
    global _CATALOGUE
    if _CATALOGUE is None:
        from .mcp import load_tools  # noqa: PLC0415
        _CATALOGUE = {t["name"]: t for t in load_tools()}
    return _CATALOGUE


# routes the CLI needs that the MCP serves from the gateway (/v1/api-keys): the console's own API key routes
API_KEY_ROUTES = {
    "keys_list": {"name": "keys_list", "scope": "keys:admin", "http": {"method": "GET", "path": "/api/w/{workspace}/api-keys", "paginate": "client"}},
    "keys_create": {"name": "keys_create", "scope": "keys:admin",
                    "http": {"method": "POST", "path": "/api/w/{workspace}/api-keys", "body": ["name", "scopes", "expires_in_days"]}},
    "keys_revoke": {"name": "keys_revoke", "scope": "keys:admin",
                    "http": {"method": "POST", "path": "/api/w/{workspace}/api-keys/{key_id}/revoke"}},
}


def spec(name: str) -> dict:
    return API_KEY_ROUTES.get(name) or catalogue()[name]


# ---- the verb table -------------------------------------------------------------------------------------------------
# (group, verb, tool, help, [argument specs]); an argument spec is (flags, dest, kwargs). `dest` is the tool argument.
P = (("--project",), "project", {"help": "project slug (default: DRUMS_PROJECT)"})
ID = lambda dest, help_: ((dest.replace("_", "-"),), dest, {"metavar": dest.split("_")[0].upper(), "help": help_})  # noqa: E731
OPT = lambda flag, dest, **kw: ((flag,), dest, kw)  # noqa: E731
JSONARG = lambda flag, dest, help_: ((flag,), dest, {"type": json.loads, "metavar": "JSON", "help": help_})  # noqa: E731
LIMIT = [OPT("--limit", "limit", type=int), OPT("--cursor", "cursor")]


def _json_doc(v: str):
    """A JSON object given inline, or @FILE to read it from a file."""
    try:
        if v.startswith("@"):
            with open(v[1:], encoding="utf-8") as f:
                return json.load(f)
        return json.loads(v)
    except (OSError, ValueError) as e:
        raise argparse.ArgumentTypeError(f"not a JSON object or @FILE: {e}") from None


JSONDOC = lambda flag, dest, help_, **kw: ((flag,), dest, {"type": _json_doc, "metavar": "JSON|@FILE", "help": help_, **kw})  # noqa: E731
CID = ID("computer_id", "desktop (computer) id")

_KINDS = ("reward_val_divergence", "turn_cap_jump", "terminal_shortcut", "actions_after_success", "endpoint_errors", "desktop_setup_failure", "checker_disagreement", "budget_burn")


def _bool(v: str) -> bool:
    if v.lower() in ("true", "yes", "on", "1"):
        return True
    if v.lower() in ("false", "no", "off", "0"):
        return False
    raise argparse.ArgumentTypeError("true or false")


class _Null:
    """An option value that sends JSON null (argparse's None means "not given")."""


NULL = _Null()


def _share(v: str):
    if v.lower() in ("none", "null", "off"):
        return NULL
    return float(v)


VERBS = [
    ("projects", "status", "get_training_readiness", "where the project stands and the next step (as Tempo says it)", [P]),
    ("projects", "update", "update_project", "change a project's settings (owners and admins)",
     [P, OPT("--name", "name"), OPT("--job", "job"), JSONARG("--target", "target", "{\"kind\": \"hosted\"}"),
      OPT("--allow-external-models", "allow_external_models", metavar="true|false"),
      OPT("--budget-usd", "budget_usd", type=float), OPT("--held-out-evals-per-day", "held_out_evals_per_day", type=int)]),
    ("projects", "archive", "archive_project", "archive a project (read-only, hidden)", [P]),
    ("projects", "unarchive", "unarchive_project", "unarchive a project", [P]),
    ("projects", "delete", "delete_project", "delete a project (owners and admins)", [P]),

    ("environments", "list", "list_environments", "a project's environments", [P] + LIMIT),
    ("environments", "create", "create_environment", "add an environment (or its next version)",
     [P, OPT("--name", "name", required=True), OPT("--kind", "kind", required=True, choices=("desktop", "browser", "api", "custom")),
      OPT("--backend", "backend", required=True, choices=("drumsd", "modal", "daytona", "e2b", "ssh")),
      JSONARG("--recipe", "recipe", "backend settings"), JSONARG("--network", "network", "{\"mode\": \"off\"}")]),
    ("environments", "retire", "retire_environment", "retire an environment no live task uses", [P, ID("environment_id", "environment id")]),
    ("verifiers", "list", "list_verifiers", "a project's verifiers", [P] + LIMIT),
    ("verifiers", "create", "create_verifier", "add a verifier (or its next version)",
     [P, OPT("--name", "name", required=True), OPT("--kind", "kind", required=True, choices=("state_check", "reference_match", "rubric_judge", "composite")),
      JSONARG("--spec", "spec", "the checker spec")]),

    ("tasks", "show", "get_project_task", "one task with its verifier check", [P, ID("task_id", "task id")]),
    ("tasks", "recheck", "recheck_task", "run a draft task's verifier check again", [P, ID("task_id", "task id")]),
    ("tasks", "freeze", "freeze_task_set_version", "freeze ready tasks of one split as the next version",
     [P, OPT("--name", "name", required=True), OPT("--split", "split", required=True, choices=("train", "validation", "held_out")),
      OPT("--task-id", "task_ids", action="append", help="only these ready tasks (repeatable)")]),
    ("tasks", "export", "export_task_set_version", "a frozen train version as tasks.jsonl", [P, ID("version_id", "version id"),
                                                                                         OPT("--out", "_out", help="write here (default stdout)")]),
    ("task-sets", "show", "get_task_set_version", "one frozen version with its tasks", [P, ID("version_id", "version id")]),

    ("evals", "create", "create_eval_report", "open an evaluation of a model on a frozen version",
     [P, OPT("--version", "task_set_version_id", required=True), OPT("--base-model", "_base_model", help="base model id or slug"),
      OPT("--endpoint-host", "_endpoint_host"), OPT("--model", "_model"), OPT("--label", "_label"), OPT("--secret-ref", "_secret_ref"),
      OPT("--seeds", "seeds", type=int), OPT("--max-usd", "max_usd", type=float)]),
    ("evals", "show", "get_eval_report", "one report (per-task rows unless held-out)", [P, ID("report_id", "report id")]),
    ("evals", "watch", "watch_eval_report", "follow a report until it ends", [P, ID("report_id", "report id"),
                                                                          OPT("--timeout", "_timeout", type=float, help="give up after this many seconds")]),
    ("evals", "compare", "compare_reports", "compare 2 to 5 reports on the same version",
     [P, (("report_ids",), "report_ids", {"nargs": "+", "metavar": "REPORT"})]),
    ("evals", "attempt", "get_eval_attempt", "one attempt's result and steps",
     [P, ID("report_id", "report id"), ID("task_id", "task id"), OPT("--seed", "seed", type=int, default=0), OPT("--after", "after", type=int)]),

    ("train", "create", "start_training_run", "queue a training run (Drums GPUs with --managed)", None),
    ("train", "show", "get_training_run", "one run with its checkpoints, managed phase and commands", [P, ID("run_id", "run id")]),
    ("train", "watch", "watch_training_run", "follow a run until it ends", [P, ID("run_id", "run id"),
                                                                        OPT("--timeout", "_timeout", type=float, help="give up after this many seconds")]),
    ("train", "episodes", "list_training_episodes", "recorded episodes of the latest steps",
     [P, ID("run_id", "run id"), OPT("--steps", "steps", type=int)]),
    ("train", "recording", "set_training_recording", "turn episode recording on or off",
     [P, ID("run_id", "run id"), OPT("--on", "record_episodes", action="store_const", const=True),
      OPT("--off", "record_episodes", action="store_const", const=False)]),

    ("train", "episode", "get_training_episode", "one recorded episode: its steps, actions and reward", [P, ID("run_id", "run id"), ID("episode_id", "episode id")]),
    ("train", "frame", "get_training_episode_frame", "one screenshot of a recorded episode, written to --out",
     [P, ID("run_id", "run id"), ID("episode_id", "episode id"), OPT("--index", "index", type=int, default=0),
      OPT("--out", "_out", required=True, help="image file to write")]),
    ("train", "monitor", "get_training_run_monitor", "what the run monitor found: settings, findings with evidence and proposals",
     [P, ID("run_id", "run id"), OPT("--kind", "kind", choices=_KINDS), OPT("--status", "status", choices=("open", "acked", "applied", "dismissed"))]),
    ("train", "monitor-set", "update_training_run_monitor", "change the run monitor's auto-fix mode, analysis budget and notifications",
     [P, ID("run_id", "run id"), OPT("--auto-fix", "auto_fix", choices=("off", "notify", "safe")),
      OPT("--analysis-budget-usd", "analysis_budget_usd", type=float), OPT("--notify-banner", "notify_banner", type=_bool, metavar="true|false"),
      OPT("--notify-email", "notify_email", type=_bool, metavar="true|false"),
      OPT("--cancel-at-budget-share", "cancel_at_budget_share", type=_share, metavar="0.5-1|none"),
      OPT("--terminal-allowed-family", "terminal_allowed_families", action="append", metavar="FAMILY",
          help="a task family where solving through a terminal is fine (repeat for more)")]),
    ("train", "ack", "ack_monitor_finding", "mark a monitor finding as seen", [P, ID("run_id", "run id"), ID("finding_id", "finding id")]),
    ("train", "dismiss", "dismiss_monitor_finding", "dismiss a monitor finding", [P, ID("run_id", "run id"), ID("finding_id", "finding id")]),
    ("train", "apply", "apply_monitor_finding", "apply a finding's safe proposal (a config change is refused: make it yourself)",
     [P, ID("run_id", "run id"), ID("finding_id", "finding id")]),
    ("train", "report", "get_training_run_report", "the run report in plain language (Markdown; --json for all of it)",
     [P, ID("run_id", "run id"), OPT("--base-report", "base_report", help="the base model's held-out report id"),
      OPT("--trained-report", "trained_report", help="the trained model's held-out report id")]),
    ("evals", "monitor", "get_eval_report_monitor", "what the monitor finds in an evaluation",
     [P, ID("report_id", "report id"), OPT("--kind", "kind", choices=_KINDS)]),
    ("evals", "apply", "apply_eval_monitor_finding", "apply the safe action the monitor proposes for a running evaluation",
     [P, ID("report_id", "report id"), (("key",), "key", {"metavar": "KEY", "help": "the finding's key, e.g. endpoint_errors"})]),
    ("settings", "episodes", "get_episode_settings", "the workspace's episode recording settings", []),
    ("desktops", "restart", "restart_computer", "restart a desktop that stopped answering (keeps its disk)", [ID("computer_id", "computer id")]),
    ("runs", "cancel", "cancel_run", "cancel a gateway run (an evaluation or training run on desktops)", [ID("run_id", "run id")]),

    ("deploy", "list", "list_deployments", "a project's deployments", [P] + LIMIT),
    ("deploy", "show", "get_deployment", "one deployment", [P, ID("deployment_id", "deployment id")]),
    ("deploy", "create", "create_deployment", "deploy a checkpoint or an open-weights base model",
     [P, OPT("--name", "name", required=True), OPT("--checkpoint", "_checkpoint"), OPT("--base-model", "_base_model"),
      OPT("--mode", "mode", choices=("hosted", "self_hosted"), default="hosted")]),
    ("deploy", "watch", "watch_deployment", "follow a deployment until it is live, stopped or failed",
     [P, ID("deployment_id", "deployment id"), OPT("--timeout", "_timeout", type=float)]),
    ("deploy", "stop", "stop_deployment", "stop a deployment", [P, ID("deployment_id", "deployment id")]),
    ("deploy", "try", "try_deployment", "try a live deployment on one task",
     [P, ID("deployment_id", "deployment id"), OPT("--version", "task_set_version_id", required=True), OPT("--task", "task_id", required=True),
      OPT("--secret-ref", "secret_ref_id")]),

    ("keys", "list", None, "API keys, or a deployment's endpoint keys with --deployment", None),
    ("keys", "create", None, "make an API key, or an endpoint key with --deployment (shown once)", None),
    ("keys", "revoke", None, "revoke an API key, or an endpoint key with --deployment", None),
    ("keys", "rotate", "rotate_api_key", "replace an API key with a new one (the old one stops working)", [ID("key_id", "API key id")]),

    ("model", "exports", "list_model_exports", "a training run's exported weights", [P, OPT("--run", "run_id", required=True)] + LIMIT),
    ("model", "download", None, "download a run's exported weights and check every sha256", None),

    ("task-families", "request", "request_task_family", "ask Drums to generate a task family",
     [P, OPT("--family", "family", required=True), JSONARG("--counts", "counts", "{\"train\": 40, \"validation\": 10, \"heldout\": 20}"),
      JSONARG("--rules", "rules", "{\"require_done\": true, \"terminal\": \"blocked\"}")]),
    ("task-families", "list", "list_task_family_requests", "a project's task family requests", [P] + LIMIT),
    ("task-families", "show", "get_task_family_request", "one task family request", [P, ID("request_id", "request id")]),

    ("members", "list", "list_members", "the workspace's members (read-only)", LIMIT),
    ("secrets", "list", "list_secret_refs", "secret refs (never values)", LIMIT),
    ("secrets", "create", "create_secret_ref", "a named ref with no value (enter the value in the console)",
     [OPT("--name", "name", required=True), OPT("--allowed-host", "allowed_hosts", action="append", required=True)]),
    ("secrets", "delete", "delete_secret_ref", "delete a secret ref", [ID("secret_ref_id", "secret ref id")]),
    ("usage", None, "get_usage", "metered usage by day and service", [OPT("--days", "days", type=int)]),
    ("limits", "show", "get_limits", "the workspace's limits", []),
    ("limits", "set-spend-cap", "set_spend_cap", "set the spend cap (owners)",
     [OPT("--max-usd", "max_spend_usd", type=float, required=True), OPT("--period", "spend_period", choices=("day", "month"))]),
    ("billing", "balance", "get_billing_balance", "credit balance", []),
    ("billing", "usage", "get_billing_usage", "charges by service", [OPT("--days", "days", type=int)]),
    ("billing", "preferences", "get_billing_preferences", "auto reload, limits and alerts (read-only)", []),
    ("billing", "caps", "set_billing_caps", "set the monthly limit and the spend alert (never charges a card)",
     [OPT("--monthly-limit-cents", "monthly_limit_cents", type=int), OPT("--spend-alert-cents", "spend_alert_cents", type=int),
      OPT("--clear", "clear", action="append", choices=("monthly_limit_cents", "spend_alert_cents"))]),
    ("audit", None, None, "the workspace's audit log", None),

    # the desktop gateway (--url / DRUMS_URL): templates, host tasks, snapshots, desktop actions
    ("desktops", "templates", "list_templates", "templates a desktop can start from", []),
    ("desktops", "tasks", "list_tasks", "verified tasks on this host (load one with `desktops load`)",
     [OPT("--domain", "domain"), OPT("--limit", "limit", type=int)]),
    ("desktops", "task", "get_task", "one host task document (instruction, setup, checker)", [ID("task_id", "task id")]),
    ("desktops", "task-sets", "list_task_sets", "task sets this workspace can run on desktops", [OPT("--limit", "limit", type=int)]),
    ("desktops", "task-set", "get_task_set", "one task set with its items", [ID("task_set_id", "task set id")]),
    ("desktops", "load", "load_task", "load a task into a running desktop and start a new episode",
     [CID, OPT("--task-id", "task_id"), OPT("--task-set", "task_set_id"), JSONDOC("--task", "task", "a whole task document")]),
    ("desktops", "verify", "verify", "score the desktop's state with the loaded task's checker", [CID]),
    ("desktops", "fork", "fork", "fork a running desktop into n children from this exact state", [CID, OPT("--n", "n", type=int)]),
    ("desktops", "reset", "reset", "reset a desktop to its template and start a new episode", [CID]),
    ("desktops", "gui", "gui", "run pyautogui code on the desktop", [CID, (("code",), "code", {"help": "pyautogui code"})]),
    ("desktops", "read-file", "read_file", "read a file on the desktop", [CID, (("path",), "path", {})]),
    ("desktops", "write-file", "write_file", "write a file on the desktop (--content, or --from a local file)",
     [CID, (("path",), "path", {}), OPT("--content", "content"), OPT("--from", "_from", metavar="FILE", help="local file to send")]),
    ("desktops", "ls", "list_dir", "list a directory on the desktop", [CID, (("path",), "path", {})]),
    ("desktops", "convert", "office_convert", "convert an office file on the desktop (LibreOffice)",
     [CID, (("path",), "path", {}), OPT("--format", "format", required=True), OPT("--outdir", "outdir")]),
    ("desktops", "sheet", "spreadsheet_read", "read a spreadsheet's cells on the desktop", [CID, (("path",), "path", {})]),
    ("desktops", "tabs", "browser_tabs", "the desktop browser's open tabs", [CID]),
    ("desktops", "open-url", "browser_open", "open a URL in the desktop browser", [CID, (("url",), "url", {})]),
    ("snapshots", "list", "list_snapshots", "saved desktop states", []),
    ("snapshots", "create", "create_snapshot", "save a desktop's current state (it keeps running)", [CID, OPT("--name", "name")]),
    ("snapshots", "delete", "delete_snapshot", "delete a snapshot", [ID("snapshot_id", "snapshot id")]),
    ("runs", "list", "list_runs", "gateway runs, newest first", [OPT("--status", "status"), OPT("--limit", "limit", type=int)]),
    ("runs", "create", "create_run", "submit a gateway run (a RunSpec)",
     [JSONDOC("--spec", "spec", "the RunSpec", required=True), OPT("--idempotency-key", "idempotency_key")]),
    ("runs", "show", "get_run", "one gateway run's status and results", [ID("run_id", "run id")]),
    ("runs", "evals", "list_evaluations", "gateway evaluation runs, newest first", [OPT("--status", "status"), OPT("--limit", "limit", type=int)]),
    ("runs", "eval-create", "create_evaluation", "submit a gateway evaluation (a RunSpec; kind is set to evaluation)",
     [JSONDOC("--spec", "spec", "the RunSpec", required=True), OPT("--idempotency-key", "idempotency_key")]),
    ("runs", "eval-show", "get_evaluation", "one gateway evaluation's per-task results", [ID("run_id", "run id")]),

    ("app-accounts", "list", "list_app_accounts", "logins for apps behind a sign-in (never a secret)", []),
    ("app-accounts", "request-credentials", "request_app_credentials",
     "a single-use link where an owner or admin enters an app account's credentials",
     [OPT("--app", "app"), OPT("--label", "label"), OPT("--account", "account_id", help="an existing account to update")]),
    ("app-accounts", "credentials-status", "get_app_credentials_request", "the state of a credentials link", [ID("link_id", "link id")]),
    ("app-accounts", "request-managed", "request_managed_account", "ask for a Drums-managed account of an app (owners and admins)",
     [OPT("--app", "app", required=True), OPT("--note", "note")]),
]


def _truthy(v: str) -> bool:
    if v.lower() in ("1", "true", "yes", "on"):
        return True
    if v.lower() in ("0", "false", "no", "off"):
        return False
    raise argparse.ArgumentTypeError("true or false")


# ---- running a tool verb --------------------------------------------------------------------------------------------
def tools_for(ctx) -> ConsoleTools:
    return ConsoleTools(client_factory=ctx.client, workspace=ctx.workspace())


def tool_args(ctx, specs) -> dict:
    a = {}
    for flags, dest, _kw in specs or ():
        if dest.startswith("_"):
            continue
        v = getattr(ctx.a, dest, None)
        if dest == "project":
            v = ctx.project()
        if v is NULL:
            a[dest] = None
        elif v is not None:
            a[dest] = v
    return a


def confirm(ctx, what: str) -> bool:
    if getattr(ctx.a, "yes", False):
        return True
    if not sys.stdin.isatty():
        raise _usage(f"{what}: pass --yes to confirm (nothing was sent)")
    ctx.err.write(f"{what}? type yes to go on: ")
    ctx.err.flush()
    return sys.stdin.readline().strip().lower() == "yes"


def _usage(msg):
    from ._commands import UsageError  # noqa: PLC0415
    return UsageError(msg)


def _call_gateway(ctx, name: str, t: dict, args: dict, ct):
    """A workspace or desktop tool: the desktop gateway at --url / DRUMS_URL, through the code `drums mcp` runs."""
    from . import mcp as _mcp  # noqa: PLC0415
    writes = str(t.get("scope") or "").endswith(":write")
    if t.get("destructive") and not ctx.dry_run and not confirm(ctx, f"{name.replace('_', ' ')} {' '.join(str(v) for k, v in args.items() if k != 'confirm')}"):
        raise _usage("not confirmed; nothing was sent")
    if ctx.dry_run and writes:
        return ctx.dry("TOOL", name, args), None
    try:
        content = _mcp.Server(client=_desktop_client(ctx), console=ct).call(name, args)
    except _mcp.ToolError as e:
        raise VerbError(str(e)) from None
    c = content[0] if content else {"type": "text", "text": "null"}
    if c.get("type") == "image":
        import base64  # noqa: PLC0415
        return None, base64.b64decode(c["data"])
    try:
        return None, json.loads(c.get("text") or "null")
    except ValueError:
        return None, c.get("text")


def call_tool(ctx, name: str, args: dict, *, tool: dict | None = None):
    """Validate like the MCP server, honour --dry-run and --yes, call the route, raise ConsoleError-like failures."""
    from .mcp import validate  # noqa: PLC0415
    t = tool or spec(name)
    if "inputSchema" in t:
        if t.get("destructive"):
            args = dict(args, confirm=True)
        problem = validate(t["inputSchema"], args)
        if problem:
            raise _usage(problem)
    ct = tools_for(ctx)
    if t.get("layer") in ("workspace", "desktop") and name not in PROJECT_READ_TOOLS:
        return _call_gateway(ctx, name, t, args, ct)
    if "http" not in t:            # a project read tool the gateway serves from its database: the console's routes here
        try:
            return None, getattr(ct, name)(args)
        except ConsoleToolError as e:
            raise VerbError(str(e)) from None
    if t.get("destructive") and not ctx.dry_run and not confirm(ctx, f"{name.replace('_', ' ')} {' '.join(str(v) for k, v in args.items() if k != 'confirm')}"):
        raise _usage("not confirmed; nothing was sent")
    if ctx.dry_run and t["http"]["method"] != "GET":
        body = ct.body(t, args) if t.get("handler") != "billing_caps" else _caps_body(args)
        return ctx.dry(t["http"]["method"], ct.path(t, args), body), None
    try:
        return None, ct.call(t, args)
    except ConsoleToolError as e:
        raise VerbError(str(e)) from None


def _caps_body(a):
    b = {k: a[k] for k in ("monthly_limit_cents", "spend_alert_cents") if a.get(k) is not None}
    for k in a.get("clear") or ():
        b[k] = None
    return b


class VerbError(Exception):
    """The console refused, or the route is not there: exit 1 with the tool's one-line explanation."""


def show(ctx, data, cols=None):
    """--json: the document. Otherwise a table for {items: [...]}-like replies, fields for a record."""
    if ctx.json:
        ctx.emit(data)
        return
    if isinstance(data, dict):
        rows = data.get("items")
        if rows is None:
            rows = next((v for v in data.values() if isinstance(v, list) and v and isinstance(v[0], dict)), None)
        if isinstance(rows, list) and (cols or rows):
            from ._commands import table  # noqa: PLC0415
            cols = cols or [c for c in ("id", "name", "slug", "status", "split", "step", "created_at") if any(c in r for r in rows)] or list(rows[0])[:6]
            table(ctx, rows, cols)
            if data.get("next_cursor"):
                ctx.out.write(f"more: --cursor {data['next_cursor']}\n")
            return
        for k, v in data.items():
            ctx.out.write(f"{k}  {json.dumps(v) if isinstance(v, (dict, list)) else ('-' if v is None else v)}\n")
        return
    ctx.out.write(f"{data}\n")


def run_tool_verb(ctx) -> int:
    a = ctx.a
    name = a.tool
    args = tool_args(ctx, a.specs)
    # verb-specific argument shaping
    if name == "create_eval_report":
        args["subject"] = _eval_subject(ctx, a)
    if name == "create_deployment":
        if bool(a._checkpoint) == bool(a._base_model):
            raise _usage("give --checkpoint or --base-model")
        args["source"] = {"kind": "checkpoint", "checkpoint_id": a._checkpoint} if a._checkpoint else {"kind": "base_model", "base_model": a._base_model}
    if name == "write_file" and getattr(a, "_from", None):
        if "content" in args:
            raise _usage("give --content or --from, not both")
        with open(a._from, encoding="utf-8") as f:
            args["content"] = f.read()
    if name == "set_training_recording" and "record_episodes" not in args:
        raise _usage("give --on or --off")
    if name.startswith("watch_"):
        return _watch(ctx, name, args)
    dry, out = call_tool(ctx, name, args)
    if dry is not None:
        return dry
    if name == "get_training_episode_frame":
        with open(a._out, "wb") as f:
            f.write(out if isinstance(out, (bytes, bytearray)) else b"")
        ctx.say(f"wrote {len(out)} bytes to {a._out}")
        if ctx.json:
            ctx.emit({"path": a._out, "bytes": len(out)})
        return 0
    if name == "export_task_set_version":
        text = out.get("text", "")
        if getattr(a, "_out", None):
            with open(a._out, "w", encoding="utf-8") as f:
                f.write(text)
            ctx.say(f"wrote {out.get('lines')} tasks to {a._out}")
            if ctx.json:
                ctx.emit({"path": a._out, "lines": out.get("lines")})
        else:
            ctx.out.write(text)
        return 0
    if name == "get_training_run_report" and not ctx.json and isinstance(out, dict) and out.get("markdown"):
        ctx.out.write(out["markdown"].rstrip("\n") + "\n")
        return 0
    if name == "rotate_api_key" and not ctx.json:
        ctx.err.write("drums: the new key is printed once; store it now\n")
    show(ctx, out)
    return 0


def _eval_subject(ctx, a):
    if a._base_model:
        from ._commands import resolve_base_model  # noqa: PLC0415
        return {"kind": "base_model", "base_model_id": resolve_base_model(ctx, ctx.client(), a._base_model)}
    if a._endpoint_host and a._model and a._label:
        s = {"kind": "external_endpoint", "endpoint_host": a._endpoint_host, "model": a._model, "label": a._label}
        if a._secret_ref:
            s["secret_ref_id"] = a._secret_ref
        return s
    raise _usage("give --base-model, or --endpoint-host, --model and --label")


def _watch(ctx, name, args):
    """Call the watch tool until done (or --timeout); one line per change on stderr under --json, stdout otherwise."""
    deadline = None if ctx.a._timeout is None else time.monotonic() + ctx.a._timeout
    last = None
    ct, tool = tools_for(ctx), spec(name)
    wait = 0                      # the first call answers at once with the current state
    while True:
        args = dict(args, timeout_s=wait if deadline is None else max(0, min(wait, int(deadline - time.monotonic()))))
        try:
            out = ct.call(tool, args)
        except ConsoleToolError as e:
            raise VerbError(str(e)) from None
        wait = 25
        line = _progress(out)
        if line != last:
            ctx.say(line)
            last = line
        if out.get("done"):
            break
        if deadline is not None and time.monotonic() >= deadline:
            if ctx.json:
                ctx.emit(out)
            ctx.warn("still not done; run the same command again to keep watching")
            return 3
    if ctx.json:
        ctx.emit(out)
    status = out.get("status")
    return 0 if status in ("completed", "succeeded", "live") else 1


def _progress(o: dict) -> str:
    parts = [f"status {o.get('status')}"]
    for k in ("attempts_valid", "attempts_success", "attempts_total", "success_rate", "managed_phase", "queue_position",
              "checkpoints", "endpoint_url", "status_reason", "error_message"):
        if o.get(k) is not None:
            v = o[k]
            parts.append(f"{k} {round(v, 4) if isinstance(v, float) else v}")
    if o.get("success_rate") is not None and o.get("ci_low") is not None:
        parts.append(f"interval {round(o['ci_low'], 3)} to {round(o['ci_high'], 3)}")
    return "  ".join(parts)


# ---- train create (own compute or Drums GPUs) ------------------------------------------------------------------------
def cmd_train_create(ctx) -> int:
    a = ctx.a
    if not a.managed:
        from ._commands import cmd_train_start  # noqa: PLC0415
        return cmd_train_start(ctx)
    if not (a.validation_version and a.heldout_version):
        raise _usage("--managed needs --validation-version and --heldout-version (held-out is measured base vs trained)")
    if not (a.base_model or a.custom_model):
        raise _usage("give --base-model or --custom-model")
    args = {"project": ctx.project(), "name": a.name or f"{a.base_model or 'custom'} {time.strftime('%Y-%m-%d')}",
            "task_set_version_id": a.version, "compute_target": "drums_managed",
            "config": {"algorithm": "grpo", "budget": {"unit": "steps", "amount": a.steps}, "max_turns_per_attempt": a.max_turns,
                       "seeds": 1, "checkpoint_every_steps": a.checkpoint_every},
            "managed": {"validation_version_id": a.validation_version, "heldout_version_id": a.heldout_version},
            # the desktops are left to the server unless asked for: it sizes the run to what the workspace can run at once
            "compute": {"hours": a.hours, "usd": a.usd}}
    if a.gpu_cap_usd is not None:            # left out: the server's default cap (one source for the number)
        args["managed"]["gpu_cap_usd"] = a.gpu_cap_usd
    if a.adapter is not None:                # left out: the catalog's for the model (LoRA for 0.8B and 2B, full for 27B)
        args["config"]["adapter"] = a.adapter
    if a.desktops is not None:
        args["compute"]["desktops"] = a.desktops
    if a.base_model:
        args["base_model"] = a.base_model
    else:
        from ._commands import resolve_custom_model  # noqa: PLC0415
        args["custom_model_id"] = resolve_custom_model(ctx, ctx.client(), a.custom_model)
    dry, out = call_tool(ctx, "start_training_run", args)
    if dry is not None:
        return dry
    if ctx.json:
        ctx.emit(out)
        return 0
    m = out.get("managed") or {}
    ctx.out.write(f"queued {out.get('id')} on Drums GPUs: phase {m.get('phase')}, place in queue {m.get('queue_position')}, "
                  f"GPU cap ${m.get('gpu_cap_usd')}\nfollow it: drums train watch {out.get('id')} --project {ctx.project()}\n")
    return 0


# ---- keys: API keys and endpoint keys -------------------------------------------------------------------------------
def cmd_keys(ctx) -> int:
    a = ctx.a
    verb = a.keys_command
    if a.deployment:
        base = {"project": ctx.project(), "deployment_id": a.deployment}
        if verb == "list":
            _, out = call_tool(ctx, "list_endpoint_keys", base)
            show(ctx, out, ["id", "name", "prefix", "installed_at", "revoked_at"])
            return 0
        if verb == "create":
            dry, out = call_tool(ctx, "create_endpoint_key", dict(base, **({"name": a.name} if a.name else {})))
            if dry is not None:
                return dry
            return _print_secret(ctx, out, "endpoint key", "it works once installed_at is set (about a minute)")
        dry, out = call_tool(ctx, "revoke_endpoint_key", dict(base, key_id=a.key_id))
        if dry is not None:
            return dry
        show(ctx, out)
        return 0
    if verb == "list":
        _, out = call_tool(ctx, "keys_list", {"limit": a.limit or 200})
        show(ctx, out, ["id", "name", "prefix", "scopes", "expires_at", "last_used_at", "revoked_at"])
        return 0
    if verb == "create":
        if not a.name or not a.scopes:
            raise _usage("give --name and --scopes")
        body = {"name": a.name, "scopes": [s.strip() for s in a.scopes.split(",") if s.strip()]}
        if a.expires_in_days:
            body["expires_in_days"] = a.expires_in_days
        dry, out = call_tool(ctx, "keys_create", body)
        if dry is not None:
            return dry
        return _print_secret(ctx, out, "API key", "it cannot have more scopes or a later expiry than the key that made it")
    if not a.key_id:
        raise _usage("give the key id")
    if not ctx.dry_run and not confirm(ctx, f"revoke API key {a.key_id}"):
        raise _usage("not confirmed; nothing was sent")
    dry, out = call_tool(ctx, "keys_revoke", {"key_id": a.key_id})
    if dry is not None:
        return dry
    show(ctx, out)
    return 0


def _print_secret(ctx, out, what, note):
    if ctx.json:
        ctx.emit(out)
    else:
        ctx.out.write(f"{out.get('key')}\n")
        ctx.err.write(f"drums: this {what} is shown once ({out.get('prefix')}); store it now. {note}.\n")
    return 0


# ---- model download -------------------------------------------------------------------------------------------------
def fetch(url: str, path: str) -> str:
    """Download url to path (streamed) and return its sha256. Replaced by tests."""
    h = hashlib.sha256()
    req = urllib.request.Request(url, headers={"User-Agent": "drums-cli"})
    from . import _tls  # noqa: PLC0415
    with urllib.request.urlopen(req, timeout=600, context=_tls.context()) as r, open(path + ".part", "wb") as f:  # noqa: S310 - presigned https link
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
            f.write(chunk)
    os.replace(path + ".part", path)
    return h.hexdigest()


def cmd_model_download(ctx) -> int:
    a = ctx.a
    project = ctx.project()
    export_id = a.export
    if not export_id:
        if not a.run:
            raise _usage("give --run (the training run) or --export")
        _, ex = call_tool(ctx, "list_model_exports", {"project": project, "run_id": a.run, "limit": 200})
        ready = [x for x in ex.get("items", []) if x.get("status") == "ready"]
        if not ready:
            raise VerbError(f"no ready export for run {a.run} yet ({len(ex.get('items', []))} export(s)); "
                            "watch the run with `drums train watch` and try again")
        export_id = max(ready, key=lambda x: x.get("step") or 0)["id"]
    req = {"project": project, "export_id": export_id}
    if a.part:                                # left out: the server's default, the adapter of a LoRA run
        req["part"] = a.part
    _, links = call_tool(ctx, "get_model_download", req)
    if a.links_only:
        if ctx.json:
            ctx.emit(links)
        else:
            for f in links.get("files", []):
                ctx.out.write(f"{f.get('path')}  {f.get('bytes')}  sha256 {f.get('sha256')}\n  {f.get('url')}\n")
            ctx.err.write(f"drums: links expire at {links.get('expires_at')}; do not share them\n")
        return 0
    out_dir = a.out or f"drums-model-{export_id[:8]}"
    files = links.get("files", [])
    done, bad = [], []
    for f in files:
        rel = str(f.get("path") or "").lstrip("/")
        if not rel or ".." in rel.split("/"):
            raise VerbError(f"refusing an unsafe file path in the export: {rel!r}")
        dest = os.path.join(out_dir, rel)
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        if os.path.exists(dest) and f.get("sha256") and _sha256(dest) == f["sha256"]:
            ctx.say(f"have {rel}")
            done.append(rel)
            continue
        ctx.say(f"get  {rel} ({f.get('bytes')} bytes)")
        got = fetch(f["url"], dest)
        if f.get("sha256") and got != f["sha256"]:
            bad.append(rel)
            os.replace(dest, dest + ".bad")
            ctx.warn(f"{rel}: sha256 {got} does not match {f['sha256']}; kept as {rel}.bad")
        else:
            done.append(rel)
    result = {"export_id": export_id, "dir": out_dir, "files": len(files), "verified": len(done), "mismatched": bad}
    if ctx.json:
        ctx.emit(result)
    else:
        ctx.out.write(f"{len(done)} of {len(files)} files in {out_dir}, every sha256 checked\n" if not bad else
                      f"{len(bad)} file(s) did not match their sha256: {', '.join(bad)}\n")
    return 0 if not bad else 1


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---- tasks validate / upload ----------------------------------------------------------------------------------------
def cmd_tasks_validate(ctx) -> int:
    """Check a task file locally: the format, every task's fields and sizes, duplicate keys, and that each task has a
    reference solution (expected.gold_actions) the worker's check needs. Sends nothing."""
    from ._commands import build_plan, load_task_file, task_problem  # noqa: PLC0415
    doc = load_task_file(ctx.a.file)
    plan = build_plan(doc)
    problems, warnings = [], []
    for t in plan["tasks"]:
        p = task_problem(t)
        if p:
            problems.append({"key": t["key"], "problem": p})
        exp = t["body"].get("expected") or {}
        if not exp.get("gold_actions"):
            warnings.append({"key": t["key"], "warning": "no expected.gold_actions: the verifier check cannot run its reference "
                                                         "solution, so the task stays draft"})
        rules = ((t["body"].get("setup") or {}).get("osworld_task") or {}).get("drums_rules")
        if rules is not None and not (isinstance(rules, dict) and set(rules) <= {"require_done", "terminal"}
                                      and rules.get("terminal", "allowed") in ("allowed", "blocked")):
            problems.append({"key": t["key"], "problem": "drums_rules takes require_done (true/false) and terminal (allowed or blocked)"})
    splits = {}
    for t in plan["tasks"]:
        splits[t["split"]] = splits.get(t["split"], 0) + 1
    out = {"file": ctx.a.file, "tasks": len(plan["tasks"]), "splits": splits, "problems": problems, "warnings": warnings,
           "ok": not problems}
    if ctx.json:
        ctx.emit(out)
    else:
        ctx.out.write(f"{ctx.a.file}: {len(plan['tasks'])} tasks ({', '.join(f'{k} {v}' for k, v in sorted(splits.items()))})\n")
        for p in problems:
            ctx.out.write(f"  problem  {p['key']}: {p['problem']}\n")
        for w in warnings:
            ctx.out.write(f"  warning  {w['key']}: {w['warning']}\n")
        ctx.out.write("ok\n" if not problems else f"{len(problems)} problem(s)\n")
    return 0 if not problems else 1


# ---- audit ----------------------------------------------------------------------------------------------------------
def cmd_audit(ctx) -> int:
    q = {k: v for k, v in (("action", ctx.a.action), ("limit", ctx.a.limit), ("cursor", ctx.a.cursor)) if v is not None}
    path = f"/api/w/{urllib.parse.quote(ctx.workspace(), safe='')}/audit-logs" + ("?" + urllib.parse.urlencode(q) if q else "")
    out = ctx.client().call("GET", path) or {}
    show(ctx, out, ["created_at", "action", "outcome", "actor_kind", "target_type", "target_id"])
    return 0


# ---- desktops (the gateway) -----------------------------------------------------------------------------------------
def _desktop_client(ctx):
    from . import connect  # noqa: PLC0415
    url = getattr(ctx.a, "url", None) or ctx.env.get("DRUMS_URL")
    if not url:
        raise _usage("no desktop gateway: pass --url or set DRUMS_URL (for example https://beta.drums.run/gw)")
    return connect(url, None, check=False, close_on_exit=False, handle_signals=False,
                   allow_insecure_http=True if ctx.allow_insecure else None)


def cmd_desktops(ctx) -> int:
    from . import Env  # noqa: PLC0415
    a = ctx.a
    verb = a.desktops_command
    c = _desktop_client(ctx)
    if verb == "list":
        rows = [r for r in c.env_records(include_destroyed=a.all)]
        show(ctx, {"items": rows}, ["id", "state", "checkpoint", "created_at"])
        return 0
    if verb == "create":
        if ctx.dry_run:
            return ctx.dry("POST", "/v1/computers", {"checkpoint": a.template})
        task = None
        if a.task:
            with open(a.task, encoding="utf-8") as f:
                task = json.load(f)
        env = c.create(a.template, task)
        show(ctx, {k: v for k, v in env.refresh().items() if k != "gates"})
        return 0
    env = Env(c, {"id": a.computer_id})
    if verb == "show":
        show(ctx, {k: v for k, v in env.refresh().items() if k != "gates"})
        return 0
    if verb == "screenshot":
        png = env.screenshot()
        out = a.out or f"{a.computer_id[:8]}.png"
        with open(out, "wb") as f:
            f.write(png)
        ctx.say(f"wrote {out} ({len(png)} bytes)")
        if ctx.json:
            ctx.emit({"path": out, "bytes": len(png)})
        return 0
    if verb == "exec":
        from .hybrid import HybridTools  # noqa: PLC0415
        r = HybridTools(env).call("shell", {"command": a.command, **({"timeout_s": a.timeout} if a.timeout else {})})
        if ctx.json:
            ctx.emit(r)
        else:
            if isinstance(r, dict):
                ctx.out.write(str(r.get("stdout") or ""))
                if r.get("stderr"):
                    ctx.err.write(str(r["stderr"]))
        rc = r.get("returncode", r.get("rc", 0)) if isinstance(r, dict) else 0
        return 0 if rc in (0, None) else 1
    if verb == "destroy":
        if not ctx.dry_run and not confirm(ctx, f"destroy desktop {a.computer_id}"):
            raise _usage("not confirmed; nothing was sent")
        if ctx.dry_run:
            return ctx.dry("DELETE", f"/v1/computers/{a.computer_id}")
        r = env.close()
        show(ctx, {k: v for k, v in (r or {}).items() if k != "gates"} if isinstance(r, dict) else {"closed": a.computer_id})
        return 0
    raise _usage(f"unknown desktops command {verb}")


# ---- tool: any MCP tool by name -------------------------------------------------------------------------------------
def cmd_tool(ctx) -> int:
    """Call any tool of the MCP catalogue by name, through the same code `drums mcp` runs: the console tools with the
    console key, the workspace and desktop tools with the gateway at --url / DRUMS_URL."""
    import base64  # noqa: PLC0415
    from . import mcp as _mcp  # noqa: PLC0415
    a = ctx.a
    tool = _mcp.tool_by_name().get(a.name)
    if tool is None:
        raise _usage(f"unknown tool {a.name!r}; `drums tool --list` names them")
    try:
        args = json.loads(a.args) if a.args else {}
    except ValueError as e:
        raise _usage(f"--args is not JSON: {e}") from None
    if not isinstance(args, dict):
        raise _usage("--args must be a JSON object")
    if tool.get("destructive"):
        if ctx.dry_run:
            return ctx.dry("TOOL", a.name, args)
        if not confirm(ctx, f"{a.name} {json.dumps(args)}"):
            raise _usage("not confirmed; nothing was sent (pass --yes when the user already agreed)")
        args["confirm"] = True
    if ctx.dry_run:
        return ctx.dry("TOOL", a.name, args)
    client = None
    if tool["layer"] != "console" and a.name not in _mcp.PROJECT_READ_TOOLS:
        client = _desktop_client(ctx)
    server = _mcp.Server(client=client, console=tools_for(ctx))
    try:
        content = server.call(a.name, args)
    except _mcp.ToolError as e:
        raise VerbError(str(e)) from None
    for c in content:
        if c.get("type") == "image":
            data = base64.b64decode(c["data"])
            out = a.out or f"{a.name}.{c.get('mimeType', 'image/png').split('/')[-1]}"
            with open(out, "wb") as f:
                f.write(data)
            ctx.say(f"wrote {out} ({len(data)} bytes)")
            if ctx.json:
                ctx.emit({"path": out, "bytes": len(data)})
        else:
            text = c.get("text", "")
            if ctx.json:
                try:
                    ctx.emit(json.loads(text))
                except ValueError:
                    ctx.emit({"text": text})
            else:
                ctx.out.write(text + ("" if text.endswith("\n") else "\n"))
    return 0


def cmd_tool_list(ctx) -> int:
    from . import mcp as _mcp  # noqa: PLC0415
    rows = [{"name": t["name"], "layer": t["layer"], "scope": t.get("scope") or "any key",
             "destructive": bool(t.get("destructive"))} for t in _mcp.catalogue()["tools"]]
    show(ctx, {"items": rows}, ["name", "layer", "scope", "destructive"])
    return 0


# ---- commands --json -----------------------------------------------------------------------------------------------
def describe(parser) -> list:
    """Every command of the parser: its path, help and options, for docs generated from source."""
    out = []

    def walk(p, path):
        subs = [a for a in p._actions if isinstance(a, argparse._SubParsersAction)]
        if not subs:
            opts = []
            for act in p._actions:
                if isinstance(act, argparse._HelpAction):
                    continue
                opts.append({"flags": act.option_strings or [act.dest], "dest": act.dest, "required": bool(act.required),
                             "help": act.help, "choices": list(act.choices) if act.choices else None,
                             "default": act.default if act.default not in (None, argparse.SUPPRESS, False) else None})
            out.append({"command": " ".join(path), "help": p.description or "", "options": opts})
            return
        for s in subs:
            helps = {c.dest: c.help for c in s._choices_actions}
            for name, sp in s.choices.items():
                sp.description = sp.description or helps.get(name) or ""
                walk(sp, path + [name])
    walk(parser, ["drums"])
    return out


def cmd_commands(ctx) -> int:
    from .cli import build_parser  # noqa: PLC0415
    cmds = describe(build_parser())
    if ctx.json:
        ctx.emit({"commands": cmds})
    else:
        for c in cmds:
            ctx.out.write(f"{c['command']:<40} {c['help']}\n")
    return 0


# ---- registration ---------------------------------------------------------------------------------------------------
def add_verbs(sub, groups: dict, parents) -> None:
    conn, proj, write = parents
    yes = argparse.ArgumentParser(add_help=False)
    yes.add_argument("--yes", "-y", action="store_true", help="do not ask; the user already agreed")
    gw = argparse.ArgumentParser(add_help=False)
    gw.add_argument("--url", help="the desktop gateway (default DRUMS_URL)")

    def group(name, help_):
        if name not in groups:
            p = sub.add_parser(name, help=help_)
            p.set_defaults(func=None, group=p)
            groups[name] = p.add_subparsers(dest=f"{name.replace('-', '_')}_command", metavar="command")
        return groups[name]

    helps = {"environments": "a project's environments", "verifiers": "a project's verifiers", "deploy": "deployments of trained models",
             "keys": "API keys and endpoint keys", "model": "download trained weights", "task-families": "Drums-generated task families",
             "members": "workspace members (read-only)", "secrets": "secret refs (never values)", "limits": "workspace limits and the spend cap",
             "billing": "credits, usage and caps (never charges a card)", "desktops": "isolated desktops on the gateway",
             "settings": "workspace settings", "runs": "gateway runs (evaluations and training on desktops)",
             "snapshots": "saved desktop states", "app-accounts": "logins for apps behind a sign-in"}
    for grp, verb, tool, help_, specs in VERBS:
        if specs is None:
            continue
        t = spec(tool)
        on_gateway = t.get("layer") in ("workspace", "desktop") and tool not in PROJECT_READ_TOOLS
        writes = t["http"]["method"] != "GET" if "http" in t else on_gateway and str(t.get("scope") or "").endswith(":write")
        ps = [conn] + ([gw] if on_gateway else []) + ([write] if writes else []) + ([yes] if t.get("destructive") else [])
        if verb is None:
            p = sub.add_parser(grp, parents=ps, help=help_)
        else:
            p = group(grp, helps.get(grp, help_)).add_parser(verb, parents=ps, help=help_, description=help_)
        for flags, dest, kw in specs:
            kw = dict(kw)
            if flags[0].startswith("-"):
                if dest == "allow_external_models":
                    kw["type"] = _truthy
                p.add_argument(*flags, dest=dest, **{k: v for k, v in kw.items() if v is not None})
            else:
                kw.pop("metavar", None) if kw.get("nargs") else None
                p.add_argument(dest, **{k: v for k, v in kw.items() if k != "help" or v})
        p.set_defaults(func=run_tool_verb, tool=tool, specs=specs)

    # tasks validate / upload
    s = group("tasks", "")
    p = s.add_parser("validate", parents=[conn], help="check a task file locally (sends nothing)")
    p.add_argument("file")
    p.set_defaults(func=cmd_tasks_validate)

    # train create (alias of start that also knows Drums GPUs)
    s = group("train", "")
    p = s.add_parser("create", parents=[conn, proj, write], help="queue a training run (--managed: on Drums GPUs)")
    p.add_argument("--version", required=True, help="frozen train task set version id")
    p.add_argument("--base-model")
    p.add_argument("--custom-model")
    p.add_argument("--name")
    p.add_argument("--managed", action="store_true", help="Drums GPUs: Drums trains, picks the best checkpoint, deploys and measures it")
    p.add_argument("--validation-version", help="--managed: the frozen validation version that picks the checkpoint")
    p.add_argument("--heldout-version", help="--managed: the frozen held-out version base and trained are measured on")
    p.add_argument("--gpu-cap-usd", type=float, help="--managed: GPU spend cap (default: the server's, 300 USD)")
    p.add_argument("--adapter", choices=("full", "lora"),
                   help="full weights or a LoRA adapter (default: the model's own; on Drums GPUs LoRA for qwen3.5-0.8b and "
                        "qwen3.5-2b, full for qwen3.5-27b; another is refused by the server)")
    p.add_argument("--max-turns", type=int, default=15)
    p.add_argument("--compute-target", choices=("own_modal", "own_gpu_box"), default="own_modal")
    p.add_argument("--desktop-runtime", choices=("drums_cloud", "own_host"), default="drums_cloud")
    p.add_argument("--steps", type=int, default=64)
    p.add_argument("--checkpoint-every", type=int, default=1)
    p.add_argument("--desktops", type=int, help="desktops at once (default: on Drums GPUs as many as the workspace can run, else 128)")
    p.add_argument("--hours", type=int, default=8)
    p.add_argument("--usd", type=int, default=500)
    p.set_defaults(func=cmd_train_create)

    # keys
    s = group("keys", helps["keys"])
    for verb, help_ in (("list", "API keys (keys:admin), or --deployment's endpoint keys"),
                        ("create", "make an API key (--name, --scopes) or an endpoint key (--deployment); shown once"),
                        ("revoke", "revoke an API key, or an endpoint key with --deployment")):
        ps = [conn, proj] + ([write] if verb != "list" else []) + ([yes] if verb == "revoke" else [])
        p = s.add_parser(verb, parents=ps, help=help_, description=help_)
        if verb == "revoke":
            p.add_argument("key_id")
        p.add_argument("--deployment", help="a Drums-served deployment: its endpoint keys (drums_ep_...)")
        if verb == "create":
            p.add_argument("--name")
            p.add_argument("--scopes", help="API key: comma-separated scopes (never more than the calling key's)")
            p.add_argument("--expires-in-days", type=int, help="API key: at most the calling key's own remaining life")
        if verb == "list":
            p.add_argument("--limit", type=int)
        p.set_defaults(func=cmd_keys, keys_command=verb)

    # model download
    s = group("model", helps["model"])
    p = s.add_parser("download", parents=[conn, proj], help="download a run's exported weights and check every sha256")
    p.add_argument("--run", help="training run id: its latest ready export")
    p.add_argument("--export", help="a model export id")
    p.add_argument("--out", help="directory (default drums-model-<export>)")
    p.add_argument("--part", choices=("adapter", "merged"),
                   help="a LoRA run's export: adapter (default, small) or merged (adapter merged into the base, full size)")
    p.add_argument("--links-only", action="store_true", help="print the one-hour links instead of downloading")
    p.set_defaults(func=cmd_model_download)

    # audit
    p = sub.add_parser("audit", parents=[conn], help="the workspace's audit log (audit:read)")
    p.add_argument("--action")
    p.add_argument("--limit", type=int)
    p.add_argument("--cursor")
    p.set_defaults(func=cmd_audit)

    # desktops
    # tool: any MCP tool by name
    p = sub.add_parser("tool", parents=[conn, write, yes], help="call any MCP tool by name (`drums tool --list` names them)",
                       description="call any MCP tool by name, through the same code `drums mcp` runs")
    p.add_argument("name", nargs="?", help="tool name, as in the MCP catalogue")
    p.add_argument("--args", help="the tool's arguments as a JSON object")
    p.add_argument("--url", help="the desktop gateway, for workspace and desktop tools (default DRUMS_URL)")
    p.add_argument("--out", help="where an image result is written")
    p.add_argument("--list", action="store_true", help="list every tool with its layer and scope")
    p.set_defaults(func=lambda ctx: cmd_tool_list(ctx) if ctx.a.list or not ctx.a.name else cmd_tool(ctx))

    s = group("desktops", helps["desktops"])
    dconn = argparse.ArgumentParser(add_help=False)
    dconn.add_argument("--url", help="the desktop gateway (default DRUMS_URL)")
    dconn.add_argument("--json", action="store_true")
    dconn.add_argument("--allow-insecure-http", action="store_true")
    p = s.add_parser("list", parents=[dconn], help="live desktops")
    p.add_argument("--all", action="store_true", help="include destroyed ones")
    p = s.add_parser("create", parents=[dconn, write], help="start a desktop from a template")
    p.add_argument("--template", default="osworld-ubuntu")
    p.add_argument("--task", help="a task document (JSON file) to load")
    for verb in ("show", "screenshot", "exec", "destroy"):
        ps = [dconn] + ([write, yes] if verb == "destroy" else [])
        p = s.add_parser(verb, parents=ps)
        p.add_argument("computer_id")
        if verb == "screenshot":
            p.add_argument("--out")
        if verb == "exec":
            p.add_argument("command")
            p.add_argument("--timeout", type=int)
    for verb in ("list", "create", "show", "screenshot", "exec", "destroy"):     # the rest are VERBS rows
        s.choices[verb].set_defaults(func=cmd_desktops, desktops_command=verb)

    p = sub.add_parser("commands", parents=[conn], help="every command and option (with --json, for docs)")
    p.set_defaults(func=cmd_commands)


__all__ = ["add_verbs", "VerbError", "VERBS", "PENDING_MANAGED", "CERT_HINT", "page", "ConsoleError"]
