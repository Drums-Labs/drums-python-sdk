"""The Drums console API, for the `drums` command line: device login, the stored credential, and one HTTP client.

The console (default https://console.drums.run) serves the project routes `/api/w/<workspace>/projects/**` that the
command line drives: projects, tasks, task set versions, evals, training runs and the workspace's own models. A key
request sends `Authorization: Bearer drums_sk_...` and nothing else that identifies the caller.

    POST /api/device/code     start a device login: a user code and a URL to approve it in the browser
    POST /api/device/token    poll; once approved, a new scoped, expiring key is returned exactly once

Credentials live in one file, `credentials.json`, in the platform's config directory (DRUMS_CONFIG_HOME overrides):
the directory is mode 0700 and the file 0600, written atomically. Profiles are keyed by the console's origin.
`DRUMS_API_KEY` overrides the stored key.

Transport rules (the same as the desktop client's): a key never travels over plain http to a host that is not this
machine unless `allow_insecure_http` (or DRUMS_ALLOW_INSECURE_HTTP=1); redirects are never followed, so the key is
never resent to another URL; only the key's prefix is ever printed.
"""
from __future__ import annotations

import datetime as _dt
import decimal
import hashlib
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from .errors import InsecureTransport

DEFAULT_BASE_URL = "https://console.drums.run"
DEFAULT_SCOPES = ("projects:read", "projects:write", "evals:write", "training:write")
DEFAULT_KEY_DAYS = 30
CREDENTIALS_FILE = "credentials.json"
USER_AGENT_PRODUCT = "drums-cli"
_KEY = re.compile(r"^drums_sk_([a-z2-7]{12})_")


class ConsoleError(Exception):
    """A reply that was not 2xx, or no reply. `status` is 0 when the server could not be reached. `code`,
    `request_id` and `details` come from the API's JSON error body; `retry_after` from its Retry-After header."""

    def __init__(self, status: int, message: str, code: str | None = None, request_id: str | None = None, details=None,
                 method: str = "", path: str = "", retry_after: float | None = None):
        super().__init__(message)
        self.status, self.message, self.code, self.request_id = status, message, code, request_id
        self.details = details if isinstance(details, dict) else ({} if details is None else {"value": details})
        self.method, self.path, self.retry_after = method, path, retry_after

    def __str__(self) -> str:
        head = f"{self.method} {self.path}: " if self.method else ""
        code = f"{self.status} {self.code}" if self.code else (str(self.status) if self.status else "no reply")
        tail = f" (request_id {self.request_id})" if self.request_id else ""
        return f"{head}{code}: {self.message}{tail}"

    def hint(self) -> str | None:
        """One line saying what to do about it, or None."""
        scope = self.details.get("scope") if isinstance(self.details, dict) else None
        if self.status == 0:
            return "check --base-url (or DRUMS_BASE_URL) and your network"
        if self.status == 401:
            return "the key is wrong, revoked or expired: run `drums login`"
        if self.code == "access_denied":
            return "no key was made; run `drums login` again to make a new request"
        if self.code == "expired_token":
            return None
        if self.status == 403 and scope:
            return f"this key lacks the scope {scope}: run `drums login` again and approve that scope"
        if self.code == "credits_required" or self.status == 402:
            return "the workspace's prepaid credits are used up (or card charges are paused): an owner or admin adds credits in the console, Settings, Billing"
        if self.code in ("quota_exceeded", "budget_exceeded"):
            return "a workspace or project limit refused this; an owner or admin can change it in the console"
        if self.status == 403:
            return "your role or this key does not allow this"
        if self.status == 404 and self.path.startswith("/api/device/"):
            return "this console has no device login yet: use a newer console, or create a key in the console and set DRUMS_API_KEY"
        if self.status == 404:
            return "check --workspace and --project (both are slugs) and that the key belongs to this workspace"
        if self.status == 429:
            return f"rate limited: retry after {int(self.retry_after or 60)} s"
        if self.status in (502, 503, 504):
            return "the console is unavailable right now; try again shortly"
        return None


# ---- transport --------------------------------------------------------------------------------------------------

def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    h = host.lower().rstrip(".").strip("[]")
    if h == "localhost":
        return True
    import ipaddress
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def allow_insecure_from_env() -> bool:
    return os.environ.get("DRUMS_ALLOW_INSECURE_HTTP", "").strip().lower() in ("1", "true", "yes")


def normalize_base_url(url: str) -> str:
    """http(s)://host[:port][/path] without a trailing slash; ValueError otherwise."""
    u = urllib.parse.urlsplit((url or "").strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError(f"base URL {url!r}: expected http(s)://host[:port]")
    if u.username or u.password or u.query or u.fragment:
        raise ValueError(f"base URL {url!r}: no user, query or fragment")
    return urllib.parse.urlunsplit((u.scheme, u.netloc, u.path.rstrip("/"), "", ""))


def origin_of(url: str) -> str:
    """scheme://host:port with the port explicit: the key of a credential profile."""
    u = urllib.parse.urlsplit(url)
    port = u.port or (443 if u.scheme == "https" else 80)
    return f"{u.scheme}://{(u.hostname or '').lower()}:{port}"


def check_transport(base_url: str, allow_insecure_http: bool = False) -> None:
    """Refuse plain http to a host that is not loopback: a key travels in each request (and comes back on login)."""
    u = urllib.parse.urlsplit(base_url)
    if u.scheme == "https" or allow_insecure_http or _is_loopback(u.hostname):
        return
    raise InsecureTransport(u.hostname or "<no host>", u.scheme)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is not followed: it would resend the key to a URL the user did not name."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def urllib_transport(method: str, url: str, headers: dict, data: bytes | None, timeout: float = 60.0):
    """-> (status, headers, body bytes). Raises OSError/URLError when there is no reply."""
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as r:
            return r.status, dict(r.headers.items()), r.read()
    except urllib.error.HTTPError as e:
        try:
            return e.code, dict((e.headers or {}).items()), e.read()
        finally:
            e.close()


def _retry_after(headers: dict) -> float | None:
    for k, v in (headers or {}).items():
        if k.lower() == "retry-after":
            try:
                return max(0.0, float(v))
            except (TypeError, ValueError):
                return None
    return None


def key_prefix(key: str | None) -> str | None:
    m = _KEY.match(key or "")
    return m.group(1) if m else None


class ConsoleClient:
    """One console. `key` may be None (device login). `transport(method, url, headers, data) -> (status, headers,
    bytes)` and `sleep` are replaceable for tests. Only GETs are retried (502/503/504, no reply, and 429 within
    `max_wait_s`); a write whose reply was lost is reported, never resent."""

    def __init__(self, base_url: str, key: str | None = None, *, allow_insecure_http: bool = False, transport=urllib_transport,
                 sleep=time.sleep, max_wait_s: float = 60.0, user_agent: str | None = None):
        self.base_url = normalize_base_url(base_url)
        check_transport(self.base_url, allow_insecure_http)
        self.key = key
        self._transport, self._sleep, self.max_wait_s = transport, sleep, max_wait_s
        from . import __version__
        self.user_agent = user_agent or f"{USER_AGENT_PRODUCT}/{__version__} python/{sys.version_info[0]}.{sys.version_info[1]}"

    def call(self, method: str, path: str, body=None, *, auth: bool = True, raw: bool = False):
        headers = {"Accept": "application/json", "User-Agent": self.user_agent}
        if auth:
            if not self.key:
                raise ConsoleError(401, "no API key: run `drums login` or set DRUMS_API_KEY", "unauthenticated", method=method, path=path)
            headers["Authorization"] = f"Bearer {self.key}"
        data = None
        if body is not None or method in ("POST", "PUT", "PATCH", "DELETE"):
            data = json.dumps({} if body is None else body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        url = self.base_url + path
        waited, attempt = 0.0, 0
        while True:
            try:
                status, rheaders, payload = self._transport(method, url, headers, data)
            except (urllib.error.URLError, OSError) as e:
                if method == "GET" and attempt < 3:
                    attempt += 1
                    self._sleep(2 ** (attempt - 1))
                    continue
                what = "" if method == "GET" else " (the outcome is unknown: list before you retry)"
                raise ConsoleError(0, f"could not reach {self.base_url}: {getattr(e, 'reason', e)}{what}", method=method, path=path) from None
            ra = _retry_after(rheaders)
            if method == "GET" and status in (502, 503, 504) and attempt < 3:
                attempt += 1
                self._sleep(ra if ra is not None else 2 ** (attempt - 1))
                continue
            if method == "GET" and status == 429:
                w = ra if ra is not None else 2.0
                if waited + w <= self.max_wait_s:
                    waited += w
                    self._sleep(w)
                    continue
            break
        if 200 <= status < 300:
            if raw:
                return payload
            try:
                return json.loads(payload) if payload else None
            except ValueError:
                raise ConsoleError(status, "the server's reply is not JSON", method=method, path=path) from None
        if 300 <= status < 400:
            loc = next((v for k, v in rheaders.items() if k.lower() == "location"), "")
            target = origin_of(loc) if loc.startswith("http") else "the same server"
            raise ConsoleError(status, f"the server redirected to {target}; not followed (the key is never resent). Check --base-url",
                               method=method, path=path)
        try:
            doc = json.loads(payload) if payload else None
        except ValueError:
            doc = None
        doc = doc if isinstance(doc, dict) else {}
        msg = str(doc.get("error") or doc.get("message") or f"HTTP {status} with no JSON error")
        raise ConsoleError(status, msg, doc.get("code"), doc.get("request_id"), doc.get("details"), method, path, ra)

    # ---- prepaid credits ----------------------------------------------------------------------------------------
    def billing(self, workspace: str) -> "Billing":
        """The workspace's prepaid credits (read only with a key): `client.billing("ws").balance()`."""
        return Billing(self, workspace)

    # ---- device login -------------------------------------------------------------------------------------------
    def device_start(self, *, client_version: str, hostname: str | None, platform: str | None, workspace: str | None,
                     scopes, expires_in_days: int | None) -> dict:
        body = {"client_name": USER_AGENT_PRODUCT, "client_version": client_version}
        if hostname:
            body["hostname"] = hostname[:128]
        if platform:
            body["platform"] = platform[:64]
        if workspace:
            body["workspace"] = workspace
        if scopes:
            body["scopes"] = list(scopes)
        if expires_in_days:
            body["expires_in_days"] = int(expires_in_days)
        return self.call("POST", "/api/device/code", body, auth=False)

    def device_poll(self, device_code: str) -> dict:
        return self.call("POST", "/api/device/token", {"device_code": device_code}, auth=False)

    def wait_for_approval(self, start: dict, *, clock=time.monotonic, on_wait=None) -> dict:
        """Poll until the request is approved, denied or expired. -> the approved reply. Raises ConsoleError with
        code access_denied / expired_token, or the API's error."""
        interval = max(1.0, float(start.get("interval") or 5))
        deadline = clock() + float(start.get("expires_in") or 600)
        while True:
            if clock() >= deadline:
                raise ConsoleError(400, "the login request expired before it was approved; run `drums login` again", "expired_token")
            self._sleep(interval)
            try:
                r = self.device_poll(start["device_code"])
            except ConsoleError as e:
                if e.status == 429:
                    interval += max(5.0, float(e.retry_after or 0))
                    continue
                if e.status in (0, 502, 503, 504):
                    continue
                raise
            status = (r or {}).get("status")
            if status == "approved":
                return r
            if status == "authorization_pending":
                if on_wait:
                    on_wait()
                continue
            if status == "slow_down":
                interval = max(interval + 5.0, float(r.get("interval") or 0))
                continue
            if status == "access_denied":
                raise ConsoleError(403, "the login request was denied in the browser", "access_denied")
            if status == "expired_token":
                raise ConsoleError(400, "the login request expired or was already used; run `drums login` again", "expired_token")
            raise ConsoleError(200, f"unexpected device status {status!r}")


# ---- credentials ------------------------------------------------------------------------------------------------

def config_dir(env=None, platform: str | None = None) -> str:
    """DRUMS_CONFIG_HOME, else the platform's config directory + /drums."""
    env = os.environ if env is None else env
    platform = platform or sys.platform
    if env.get("DRUMS_CONFIG_HOME"):
        return env["DRUMS_CONFIG_HOME"]
    home = os.path.expanduser("~")
    if platform.startswith("win"):
        return os.path.join(env.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "drums")
    if platform == "darwin":
        return os.path.join(home, "Library", "Application Support", "drums")
    return os.path.join(env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "drums")


class CredentialStore:
    """`credentials.json`: {"version": 1, "current": <origin>, "profiles": {<origin>: {base_url, workspace, key, key_id,
    prefix, scopes, expires_at, saved_at}}}. The directory is created 0700 and the file written 0600, atomically."""

    def __init__(self, directory: str | None = None):
        self.dir = directory or config_dir()
        self.path = os.path.join(self.dir, CREDENTIALS_FILE)

    def load(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as f:
                doc = json.load(f)
        except FileNotFoundError:
            return {"version": 1, "current": None, "profiles": {}}
        except (OSError, ValueError) as e:
            raise ValueError(f"{self.path}: cannot read ({e}); delete it and run `drums login`") from None
        if not isinstance(doc, dict) or not isinstance(doc.get("profiles"), dict):
            raise ValueError(f"{self.path}: not a Drums credentials file; delete it and run `drums login`")
        return doc

    def _write(self, doc: dict) -> None:
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        try:
            os.chmod(self.dir, 0o700)
        except OSError:
            pass
        tmp = f"{self.path}.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(doc, f, indent=2, sort_keys=True)
                f.write("\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def profile(self, base_url: str | None = None) -> dict | None:
        doc = self.load()
        key = origin_of(base_url) if base_url else doc.get("current")
        p = doc["profiles"].get(key) if key else None
        return dict(p) if isinstance(p, dict) else None

    def save(self, profile: dict) -> None:
        doc = self.load()
        o = origin_of(profile["base_url"])
        doc["profiles"][o] = dict(profile)
        doc["current"] = o
        doc["version"] = 1
        self._write(doc)

    def delete(self, base_url: str) -> bool:
        doc = self.load()
        o = origin_of(base_url)
        if o not in doc["profiles"]:
            return False
        del doc["profiles"][o]
        if doc.get("current") == o:
            doc["current"] = next(iter(doc["profiles"]), None)
        self._write(doc)
        return True


def expired(expires_at: str | None, now: _dt.datetime | None = None) -> bool:
    if not expires_at:
        return False
    try:
        t = _dt.datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if t.tzinfo is None:
        t = t.replace(tzinfo=_dt.timezone.utc)
    return t <= (now or _dt.datetime.now(_dt.timezone.utc))


# ---- task body hash (the API's canonical JSON; the same as the cookbook's shared block) -------------------------

#: What JavaScript's String.prototype.trim removes; the API trims an instruction before it hashes it.
JS_WHITESPACE = ("\t\n\x0b\x0c\r \xa0            "
                 "    　﻿")


def _js_number(x) -> str:
    if isinstance(x, bool):
        raise ValueError("bool is not a number")
    if isinstance(x, int):
        if abs(x) > 2 ** 53 - 1:
            raise ValueError(f"integer {x} is outside JavaScript's safe range and cannot be hashed reliably")
        return str(x)
    if not math.isfinite(x):
        raise ValueError("NaN and Infinity are not JSON")
    if x == 0:
        return "0"
    sign, digits, exp = decimal.Decimal(repr(x)).as_tuple()
    digits = list(digits)
    while len(digits) > 1 and digits[-1] == 0:
        digits.pop()
        exp += 1
    s = "".join(map(str, digits))
    k, n = len(s), len(s) + exp
    if k <= n <= 21:
        out = s + "0" * (n - k)
    elif 0 < n <= 21:
        out = s[:n] + "." + s[n:]
    elif -6 < n <= 0:
        out = "0." + "0" * (-n) + s
    else:
        e = n - 1
        out = (s if k == 1 else s[0] + "." + s[1:]) + "e" + ("+" if e >= 0 else "-") + str(abs(e))
    return ("-" if sign else "") + out


def _js_string(s: str) -> str:
    def units(m):
        raw = m.group(0).encode("utf-16-be", "surrogatepass")
        return "".join(f"\\u{int.from_bytes(raw[i:i + 2], 'big'):04x}" for i in range(0, len(raw), 2))

    return re.sub(r"[^\x00-\x7f]", units, json.dumps(s, ensure_ascii=False))


def canonical_json(value) -> str:
    """The canonical JSON the Drums API hashes: keys sorted by UTF-16 code unit, no whitespace, non-ASCII as \\uXXXX,
    numbers in JavaScript's form."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return _js_string(value)
    if isinstance(value, (int, float)):
        return _js_number(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonical_json(v) for v in value) + "]"
    if isinstance(value, dict):
        for k in value:
            if not isinstance(k, str):
                raise ValueError(f"object key {k!r} is not a string")
        keys = sorted(value, key=lambda k: k.encode("utf-16-be", "surrogatepass"))
        return "{" + ",".join(_js_string(k) + ":" + canonical_json(value[k]) for k in keys) + "}"
    raise ValueError(f"{type(value).__name__} is not JSON")


def task_body_sha256(body: dict) -> str:
    """`tasks.body_sha256`: sha256 of the canonical JSON of {instruction, setup, expected}, instruction trimmed."""
    doc = {"instruction": body["instruction"].strip(JS_WHITESPACE), "setup": body.get("setup") or {}, "expected": body.get("expected") or {}}
    return hashlib.sha256(canonical_json(doc).encode("utf-8")).hexdigest()


class Billing:
    """Read the prepaid credits of one workspace, where its billing is switched on (a workspace without it answers
    404). A key with `projects:read` is enough. Buying credits, the payment portal and auto reload are in the console:
    they need a signed-in owner or admin, never a key. Money is in integer cents (`*_cents`) or millionths of a USD
    (`*_micros`)."""

    def __init__(self, client: "ConsoleClient", workspace: str):
        self._c, self._ws = client, workspace

    def _path(self, rest: str) -> str:
        return f"/api/w/{urllib.parse.quote(self._ws, safe='')}/billing/{rest}"

    def balance(self) -> dict:
        """The balance, the policy, whether new work can start (`can_start`), the saved payment method and auto reload."""
        return self._c.call("GET", self._path("balance")) or {}

    def usage(self, days: int = 30) -> dict:
        """Usage at list price by day, by service and by run, over the last `days` (1 to 90)."""
        if not 1 <= int(days) <= 90:
            raise ValueError("days is 1 to 90")
        return self._c.call("GET", self._path(f"usage?days={int(days)}")) or {}

    def purchases(self) -> list:
        """Purchases and auto reloads, newest first, with receipt links."""
        return (self._c.call("GET", self._path("purchases")) or {}).get("purchases", [])

    def payment_method(self) -> dict:
        """The saved payment method's display fields (no card number), or `{"card": None, "label": None}`."""
        return self._c.call("GET", self._path("payment-method")) or {}

    def preferences(self) -> dict:
        """Auto reload (target or fixed, threshold, amount, monthly limit) and its state."""
        return self._c.call("GET", self._path("preferences")) or {}

