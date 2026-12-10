"""Drums SDK: isolated desktop environments for computer-use RL (standard library only).

    import drums
    with drums.connect("http://127.0.0.1:7070", token) as client:              # closes the envs it made on exit
        with client.create(image="osworld-ubuntu", task="035f41ba") as env:  # OSWorld task id, path or JSON dict
            env.step("pyautogui.click(100, 200)")                             # pyautogui code, or an action dict
            obs = env.observe()                                               # PNG + metadata
            with env.fork(8, keep_state=False) as kids:                       # 8 independent copies of this state
                print(kids.state)                                             # the saved state the fork made
                r = kids[0].verify()                                          # task checker -> Reward (raises if invalid)
            state = env.save()                                                # a saved state; client.create(from_state=state)
            print(r.score, r.valid, env.metrics()["usage"])

Names: the SDK says env, saved state, fork and save; the HTTP API and raw records say slot (`/v1/slots`,
`"slot": "s104"`), checkpoint (`/v1/checkpoints`), branch (`/branch`) and capture (`/capture`). They are the same things.

Validity: every create/reset/fork child starts an episode with a gate report (isolation, mount table, network,
cgroup limits, state hash, processes alive after resume, ...). An episode is valid only when every gate passed and
the env was never quarantined (`Reward.valid`; the reasons are in `Reward.invalid_reasons`). `verify()` always
carries the verdict; by default it raises InvalidEpisode instead of returning a reward from an invalid episode.
Retries: drumsd itself retries only failures that happened before any restored process ran. The SDK retries GET
requests while drumsd is unreachable, and any request (step, screenshot, verify, create, ...) the server refused with
429 (rate limited, or no capacity right now: nothing was started), waiting at least the reply's Retry-After, with
jittered backoff, within `RetryPolicy.max_wait_s` (default 60 s; `retry=RetryPolicy(max_wait_s=0)` or
$DRUMS_RETRY_MAX_WAIT_S=0 turns it off). Everything else is raised with the gate report.

TLS: when the system certificate store cannot verify the server (python.org's macOS Python ships without root
certificates until "Install Certificates.command" runs), the client retries the handshake once with certifi's CA
bundle if certifi is installed, and says so in one line on stderr; without certifi it raises CertificateError with
the fix.

Cleanup: envs and saved states have leases on the server (default: reaped after 30 min unused; `idle_timeout=` and
`ttl=` on create/fork/save change that, 0 = never), so a crashed trainer does not hold the host forever. The client
also closes the envs it created when the process exits (atexit, and SIGTERM/SIGHUP when their handlers were the
default); `connect(..., close_on_exit=False)` turns that off.
"""
from __future__ import annotations

import base64
import concurrent.futures as cf
import email.utils
import ipaddress
import json
import os
import random
import ssl
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import atexit
import signal
import threading
import warnings

from .errors import (ActionFailed, AuthError, BadRequest, BatchError, CertificateError, CheckerError, CheckpointStale, Conflict, DaemonUnavailable, DrumsError, EnvFailed,  # noqa: F401
                     EnvGone, ForkError, GateFailed, GuestError, InsecureTransport, InvalidEpisode, NotFound, NotQuiescent, Overloaded, Quarantined, RedirectRefused, RestoreFailed,
                     TaskSetupFailed, TaskUnsupported)
from . import runs as _runs
from .runs import Run, RunNotSupported

__version__ = "0.6.4"
LOCAL_URL = "http://127.0.0.1:7070"
DEFAULT_URL = os.environ.get("DRUMS_URL") or os.environ.get("DRUMSD_URL") or LOCAL_URL
_NO_SERVER_HINT = ("no server answers at " + LOCAL_URL + " and DRUMS_URL is not set. Set DRUMS_URL to your gateway "
                   "(Drums Cloud: https://beta.drums.run/gw, invite-only until January 2027, request access at "
                   "https://console.drums.run/request-access) or start a drumsd on this machine")
DEFAULT_IMAGE = "osworld-ubuntu"

__all__ = ["ActionFailed", "connect", "Client", "Env", "Reward", "Observation", "StepResult", "State", "ForkResult", "env", "__version__",
           "DrumsError", "AuthError", "BadRequest", "NotFound", "EnvGone", "Conflict", "DaemonUnavailable", "GuestError", "EnvFailed",
           "RestoreFailed", "GateFailed", "TaskSetupFailed", "ForkError", "BatchError", "InvalidEpisode", "CheckerError", "NotQuiescent", "Overloaded",
           "CheckpointStale", "Quarantined", "TaskUnsupported", "InsecureTransport", "RedirectRefused", "check_transport"]

__all__ += ["Run", "RunNotSupported"]

_STATUS = {400: BadRequest, 401: AuthError, 404: NotFound, 409: Conflict, 410: EnvGone, 422: BadRequest, 429: Overloaded, 502: GuestError,
           503: DaemonUnavailable}


def _is_loopback(host: str | None) -> bool:
    """localhost, 127.0.0.0/8 or ::1 (the only hosts a token may reach over plain HTTP by default)."""
    if not host:
        return False
    h = host.lower().rstrip(".")
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def check_transport(url: str, token: str | None, allow_insecure_http: bool | None = None) -> None:
    """Refuse (InsecureTransport) to pair `token` with a plain-HTTP `url` whose host is not loopback. No token, an
    https URL, localhost / 127.0.0.0/8 / ::1, or the opt-in (`allow_insecure_http=True`, else
    $DRUMS_ALLOW_INSECURE_HTTP=1) pass. Runs before any request; the error names the host, never the token."""
    if not token:
        return
    if allow_insecure_http is None:
        allow_insecure_http = os.environ.get("DRUMS_ALLOW_INSECURE_HTTP", "").strip().lower() in ("1", "true", "yes")
    if allow_insecure_http:
        return
    u = urllib.parse.urlsplit(url)
    if u.scheme.lower() == "https":
        return
    try:
        host = u.hostname
    except ValueError:
        host = None
    if _is_loopback(host):
        return
    raise InsecureTransport(host or "<no host>", u.scheme.lower())


MAX_REDIRECTS = 5


def _origin(url: str) -> tuple:
    """(scheme, host, port) of a URL, the port explicit (80 / 443 when the URL leaves it out)."""
    u = urllib.parse.urlsplit(url)
    scheme = u.scheme.lower()
    try:
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        host, port = "", None
    if port is None:
        port = 443 if scheme == "https" else 80 if scheme == "http" else None
    return scheme, host, port


def _origin_text(url: str) -> str:
    """scheme://host:port of a URL, for messages: no userinfo, path or query."""
    scheme, host, port = _origin(url)
    return f"{scheme or '?'}://{host or '<no host>'}{'' if port is None else f':{port}'}"


class _RedirectPolicy(urllib.request.HTTPRedirectHandler):
    """urllib follows redirects and re-sends every header, Authorization included. This handler follows a redirect only
    to the SAME origin (scheme, host, port) as the request it answers, at most MAX_REDIRECTS hops per call, and runs
    check_transport on the target first; any other hop raises RedirectRefused before a request is made, so the token
    never reaches another origin or plain http off loopback by way of a Location header."""
    max_redirections = MAX_REDIRECTS + 1    # the stdlib caps never fire first: hops are counted and refused below
    max_repeats = MAX_REDIRECTS + 1
    http_error_308 = urllib.request.HTTPRedirectHandler.http_error_302   # Python < 3.11 has no 308 handler

    def __init__(self, token: str | None, allow_insecure_http: bool):
        self.token, self.allow_insecure_http = token, allow_insecure_http

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        hops = sum((getattr(req, "redirect_dict", None) or {}).values())
        if hops >= MAX_REDIRECTS:
            fp.close()
            raise RedirectRefused(f"refusing to follow more than {MAX_REDIRECTS} redirects from {_origin_text(req.full_url)} "
                                  f"(HTTP {code}, next hop {_origin_text(newurl)})", _origin_text(newurl))
        if _origin(newurl) != _origin(req.full_url):
            fp.close()
            raise RedirectRefused(f"refusing to follow the HTTP {code} redirect from {_origin_text(req.full_url)} to "
                                  f"{_origin_text(newurl)}: the Drums token is only sent to the origin it was given",
                                  _origin_text(newurl))
        check_transport(newurl, self.token, self.allow_insecure_http)       # same origin, so this is defence in depth
        # 308 keeps the method like 307; the stdlib's redirect_request learnt 308 in 3.11, so hand it 307 on older Pythons
        return super().redirect_request(req, fp, 307 if code == 308 else code, msg, headers, newurl)


class RetryPolicy:
    """How a Client retries a request the server refused with 429: the gateway's per-key rate limit (`rate_limited`),
    or no capacity right now (`overloaded`: host full, memory admission, too many creates in flight). A 429 means
    nothing was started, so every method is retried, POSTs included (step, verify, create, fork, ...).

    Each wait is at least the reply's Retry-After (seconds or an HTTP date), else `base_s * 2**attempt`, capped at
    `cap_s`, plus up to `jitter` (a fraction) of random extra so many desktops do not retry in lockstep. The client
    gives up (raises the 429's error, e.g. Overloaded, with `.retry_after`) after `max_attempts` retries or when the
    next wait would take the call past `max_wait_s` seconds of waiting. `max_wait_s=0` turns retries off (the 0.3.0
    behaviour). The default budget is 60 s, or $DRUMS_RETRY_MAX_WAIT_S when set."""

    def __init__(self, max_wait_s: float = 60.0, max_attempts: int = 20, base_s: float = 0.5, cap_s: float = 30.0,
                 jitter: float = 0.25):
        self.max_wait_s, self.max_attempts, self.base_s, self.cap_s, self.jitter = max_wait_s, max_attempts, base_s, cap_s, jitter

    @classmethod
    def from_env(cls) -> "RetryPolicy":
        v = os.environ.get("DRUMS_RETRY_MAX_WAIT_S", "").strip()
        try:
            return cls(max_wait_s=max(0.0, float(v))) if v else cls()
        except ValueError:
            return cls()

    def wait(self, attempt: int, retry_after: float | None) -> float:
        """Seconds to wait before retry number `attempt` (0-based)."""
        base = min(self.cap_s, self.base_s * (2 ** attempt))
        if retry_after is not None:
            base = max(retry_after, min(base, retry_after + self.base_s))  # the server's number, not our backoff, leads
        return base + random.uniform(0, self.jitter * max(base, self.base_s))

    def __repr__(self):
        return (f"RetryPolicy(max_wait_s={self.max_wait_s}, max_attempts={self.max_attempts}, base_s={self.base_s}, "
                f"cap_s={self.cap_s}, jitter={self.jitter})")


__all__ += ["RetryPolicy", "CertificateError"]


def _retry_after(headers) -> float | None:
    """A Retry-After header in seconds (delta-seconds or an HTTP date), None when absent or not understood."""
    v = headers.get("Retry-After") if headers is not None else None
    if not v:
        return None
    v = v.strip()
    try:
        return max(0.0, float(v))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(v)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    return max(0.0, when.timestamp() - time.time())


def _is_cert_failure(e: BaseException) -> bool:
    reason = getattr(e, "reason", e)
    return isinstance(reason, ssl.SSLCertVerificationError) or isinstance(e, ssl.SSLCertVerificationError)


def _certifi_context():
    """An SSL context with certifi's CA bundle, or None when certifi is not installed."""
    try:
        import certifi  # noqa: PLC0415
    except ImportError:
        return None
    return ssl.create_default_context(cafile=certifi.where())


_CERT_HINT = ("python.org's macOS Python has no root certificates until you run \"Install Certificates.command\" "
              "(in /Applications/Python 3.x/); or `pip install certifi` and the SDK uses it automatically")
API_KEY_PREFIX = "drums_sk_"
TOKEN_RENEW_BEFORE_S = 300.0


class _Credentials:
    """The credential the caller passed and, when the gateway advertises desktop tokens, the token exchanged for it.

    A Drums API key (`drums_sk_...`) given to a gateway in `token` or `both` mode (GET <url>/auth) is sent once to
    the console's token URL; the gateway then gets only the short-lived desktop token, renewed before it expires (at
    the console's `renew_after_s`, else 5 min before `expires_in`) and once after a 401. Any other credential (a drumsd
    token) is sent as it is and nothing is discovered. Neither value is ever part of a repr, a log line or an error
    message: errors name the origin and the HTTP status only.

    The exchange (and every renewal) uses the client's transport: the certifi fallback when the system certificate
    store cannot verify the console, and the client's RetryPolicy for a 429 (waiting at least its Retry-After). In
    `token` mode, where there is no fallback, a 5xx or a dropped connection is retried within the same budget too;
    asking for a token twice only mints a second token, so it is always safe to repeat."""

    def __init__(self, key: str | None):
        self._key = key
        self._lock = threading.Lock()
        self._mode = None if key and key.startswith(API_KEY_PREFIX) else "plain"
        self._token_url = None
        self._token = None
        self._renew_at = 0.0
        self._expires_at = 0.0
        self._next_try = 0.0          # `both` mode with the console away: try the exchange again after this
        self.last_error: str | None = None   # why the last exchange failed (origin and status only), for preflight

    def __repr__(self):
        return f"<drums credentials: {self.kind}>"

    __str__ = __repr__

    @property
    def kind(self) -> str:
        if not self._key:
            return "none"
        if self._mode == "plain":
            return "token"
        if self._mode in ("token", "both"):
            return "desktop token" if self._token else "api key (token exchange pending)"
        return "api key"

    @property
    def using_token(self) -> bool:
        return self._token is not None

    @property
    def mode(self) -> str | None:
        """`plain` (a drumsd token), `api_key`, `token`, `both`, or None while the gateway's mode is not known yet."""
        return self._mode

    @property
    def token_url(self) -> str | None:
        return self._token_url

    @property
    def undiscovered(self) -> bool:
        """An API key whose gateway mode is not known yet (the discovery request did not get an answer)."""
        return bool(self._key) and self._mode is None

    def invalidate(self):
        with self._lock:
            self._token, self._renew_at, self._expires_at = None, 0.0, 0.0

    def bearer(self, client) -> str | None:
        """The value for `Authorization: Bearer`, exchanging or renewing the desktop token when needed."""
        if not self._key:
            return None
        if self._mode == "plain":
            return self._key
        if self._mode is None:
            self._discover(client)
        if self._mode not in ("token", "both"):
            return self._key
        with self._lock:
            now = time.time()
            if self._token and now < self._renew_at:
                return self._token
            if not self._token and self._mode == "both" and now < self._next_try:
                return self._key
            # a renewal while the old token is still good, or `both` mode (the key still works), need not wait long
            has_fallback = (self._token is not None and now < self._expires_at - 30) or self._mode == "both"
            try:
                self._exchange(client, now, patient=not has_fallback)
            except (AuthError, InsecureTransport, RedirectRefused):
                raise
            except DrumsError as e:
                self.last_error = e.message
                # renewal failed while the old token is still valid: keep using it until it expires
                if self._token and now < self._expires_at - 30:
                    return self._token
                if self._mode == "both":        # the gateway still takes the API key; retry the exchange in a minute
                    self._next_try = now + 60.0
                    return self._key
                raise
            self.last_error = None
            return self._token

    def _discover(self, client):
        """GET <url>/auth once (no credential). A definite answer is remembered; a network failure is not."""
        req = urllib.request.Request(client.url + "/auth", method="GET", headers={"Accept": "application/json"})
        try:
            with client._opener.open(req, timeout=min(client.timeout, 15.0)) as r:
                info = json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            e.close()
            self._mode = "api_key"              # drumsd, or a gateway without token support
            return
        except (RedirectRefused, urllib.error.URLError, ConnectionError, TimeoutError, OSError, ValueError) as e:
            if _is_cert_failure(e) and client._use_certifi():
                return self._discover(client)    # once: _use_certifi is False the second time
            return                              # unknown for now; the request itself will report the transport problem
        mode = info.get("auth_mode") if isinstance(info, dict) else None
        url = info.get("token_url") if isinstance(info, dict) else None
        if mode in ("token", "both") and isinstance(url, str) and url:
            check_transport(url, self._key, client.allow_insecure_http)
            self._mode, self._token_url = mode, url
        else:
            self._mode = "api_key"

    def _exchange(self, client, now: float, patient: bool = True):
        """POST the key to the token URL. A 429 is retried under the client's RetryPolicy (at least its Retry-After);
        with `patient` (token mode and no valid token: nothing else would work) a 5xx or a dropped connection is too.
        A failed certificate check switches the client to certifi's bundle once, as for the gateway."""
        url = self._token_url
        origin = _origin_text(url)
        policy = client.retry
        waited, attempt = 0.0, 0

        def backoff(ra) -> bool:
            nonlocal waited, attempt
            if policy is None or attempt >= policy.max_attempts:
                return False
            w = policy.wait(attempt, ra)
            if waited + w > policy.max_wait_s:
                return False
            attempt += 1
            waited += w
            time.sleep(w)
            return True

        while True:
            opener = client._build_opener(self._key)
            req = urllib.request.Request(url, data=b"", method="POST",
                                         headers={"Authorization": f"Bearer {self._key}", "Accept": "application/json", "Content-Length": "0"})
            try:
                with opener.open(req, timeout=min(client.timeout, 30.0)) as r:
                    body = json.loads(r.read() or b"null")
                break
            except urllib.error.HTTPError as e:
                status = e.code
                ra = _retry_after(e.headers)
                e.close()
                if status == 401:
                    raise AuthError(401, f"the console at {origin} refused the API key (missing, invalid, revoked or expired)") from None
                if (status == 429 or (patient and status >= 500)) and backoff(ra):
                    continue
                err = DaemonUnavailable(status, f"could not exchange the API key for a desktop token at {origin} (HTTP {status})")
                err.retry_after = ra
                raise err from None
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
                if _is_cert_failure(e):
                    if client._use_certifi(origin):
                        continue
                    raise CertificateError(origin, str(getattr(e, "reason", e)),
                                           "certifi's bundle could not verify it either" if client._certifi else _CERT_HINT) from None
                if patient and backoff(None):
                    continue
                raise DaemonUnavailable(0, f"could not exchange the API key for a desktop token at {origin}: {type(e).__name__}") from None
            except ValueError:
                raise DaemonUnavailable(0, f"the token reply from {origin} was not JSON") from None
        tok = body.get("token") if isinstance(body, dict) else None
        if not isinstance(tok, str) or not tok:
            raise DaemonUnavailable(0, f"the token reply from {origin} had no token")
        life = float(body.get("expires_in") or 3600)
        renew_after = body.get("renew_after_s")
        renew_after = float(renew_after) if isinstance(renew_after, (int, float)) else max(life - TOKEN_RENEW_BEFORE_S, life / 2)
        self._token, self._renew_at, self._expires_at = tok, now + max(0.0, min(renew_after, life)), now + life


def connect(url: str | None = None, token: str | None = None, *, timeout: float = 900.0, retry_s: float = 60.0, check: bool = True,
            close_on_exit: bool = True, handle_signals: bool = True, allow_insecure_http: bool | None = None,
            retry: "RetryPolicy | None" = None) -> "Client":
    """A client for one drumsd. `url` defaults to $DRUMS_URL; `token` to $DRUMS_TOKEN, then $DRUMS_API_KEY, then the key
    `drums login` stored. With check=True the token is tried
    at once (AuthError / DaemonUnavailable here rather than on the first create).
    A token is only sent over https, or over plain http to localhost / 127.0.0.0/8 / ::1; any other http URL raises
    InsecureTransport before a request unless allow_insecure_http=True (or $DRUMS_ALLOW_INSECURE_HTTP=1).
    close_on_exit=True: the envs this client created and did not close are closed when the process exits (atexit) or
    when the client is used as a context manager and the block ends. handle_signals=True: SIGTERM and SIGHUP exit
    through that cleanup too, when their handler is still the default one (never replaces a handler you installed;
    main thread only). A `kill -9` cannot be caught: the server-side leases reap those envs.
    retry: how 429 replies are retried on every call (RetryPolicy; default RetryPolicy.from_env())."""
    c = Client(url or DEFAULT_URL, token if token is not None else default_token(), timeout=timeout, retry_s=retry_s,
               close_on_exit=close_on_exit, handle_signals=handle_signals, allow_insecure_http=allow_insecure_http, retry=retry)
    if check:
        c.health()
    return c


def default_token() -> str | None:
    """$DRUMS_TOKEN, else $DRUMS_API_KEY, else the key `drums login` stored (the current profile), else None."""
    for name in ("DRUMS_TOKEN", "DRUMS_API_KEY"):
        v = (os.environ.get(name) or "").strip()
        if v:
            return v
    try:
        from .console import CredentialStore, expired  # noqa: PLC0415
        p = CredentialStore().profile()
    except Exception:  # noqa: BLE001 - an unreadable credentials file is the same as none
        return None
    if p and p.get("key") and not expired(p.get("expires_at")):
        return p["key"]
    return None


def _exit_on_signal(signum, frame):  # noqa: ARG001
    raise SystemExit(128 + signum)


def _install_signal_exit():
    """SIGTERM/SIGHUP -> SystemExit, so `finally`, context managers and atexit run (only over default handlers)."""
    if threading.current_thread() is not threading.main_thread():
        return
    for name in ("SIGTERM", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is not None and signal.getsignal(sig) == signal.SIG_DFL:
            try:
                signal.signal(sig, _exit_on_signal)
            except (ValueError, OSError):
                pass


class Client:
    """A connection to one drumsd (use drums.connect). Creates envs, lists them, and reads health and metrics."""

    def __init__(self, url: str = DEFAULT_URL, token: str | None = None, timeout: float = 900.0, retry_s: float = 60.0,
                 close_on_exit: bool = False, handle_signals: bool = False, allow_insecure_http: bool | None = None,
                 retry: RetryPolicy | None = None):
        self.url, self.timeout, self.retry_s = url.rstrip("/"), timeout, retry_s
        self.retry = retry if retry is not None else RetryPolicy.from_env()
        self.token = token if token is not None else os.environ.get("DRUMS_TOKEN")
        check_transport(self.url, self.token, allow_insecure_http)   # InsecureTransport: a token over plain http off-loopback
        if allow_insecure_http is None:
            allow_insecure_http = os.environ.get("DRUMS_ALLOW_INSECURE_HTTP", "").strip().lower() in ("1", "true", "yes")
        self.allow_insecure_http = bool(allow_insecure_http)
        # redirects: same origin only, MAX_REDIRECTS hops, check_transport on every hop (RedirectRefused otherwise)
        self._opener = urllib.request.build_opener(_RedirectPolicy(self.token, self.allow_insecure_http))
        self._certifi = False          # True once the system store failed and certifi's bundle is in use
        self._certifi_ctx = None
        self._cred = _Credentials(self.token)    # API key -> desktop token exchange when the gateway asks for it
        self._owned: dict[str, None] = {}          # ids of envs this client created and has not closed (insertion order)
        self._owned_lock = threading.Lock()
        # Nobody chose a server: the URL is the loopback default and no env var named one. If nothing answers there on
        # the very first request, say so at once instead of retrying a daemon the user may not have.
        self._implicit_local = self.url == LOCAL_URL and not (os.environ.get("DRUMS_URL") or os.environ.get("DRUMSD_URL"))
        self._answered = False
        self._runs: list = []                      # open Run objects, innermost last: creates carry its label
        self.close_on_exit = close_on_exit
        self._at_exit = False                      # _close_at_exit is registered with atexit (it holds this client)
        if close_on_exit:
            atexit.register(self._close_at_exit)
            self._at_exit = True
        if handle_signals:
            _install_signal_exit()

    def __repr__(self):
        return f"<drums.Client {_origin_text(self.url)} auth={self._cred.kind}>"   # never the key or the token

    # cleanup ----------------------------------------------------------------------------------------------------------
    def _own(self, env_id):
        if env_id:
            with self._owned_lock:
                self._owned[env_id] = None
                if self.close_on_exit and not self._at_exit:     # used again after close(): close this env at exit too
                    atexit.register(self._close_at_exit)
                    self._at_exit = True

    def _disown(self, env_id):
        with self._owned_lock:
            self._owned.pop(env_id, None)

    def owned_envs(self) -> list:
        """Ids of the envs this client created and has not closed."""
        with self._owned_lock:
            return list(self._owned)

    def close(self, timeout: float = 30.0) -> list:
        """Close every env this client created and has not closed (in parallel). Envs that are already gone are
        skipped. Returns [(env_id, error or None)]. Saved states are not deleted here (their leases, or
        fork(keep_state=False), or client.delete_state, take care of them)."""
        try:
            return self._close_owned(timeout)
        finally:
            # nothing left to close at exit: drop the atexit hook, which holds this client until the process ends
            with self._owned_lock:
                if self._at_exit and not self._owned:
                    atexit.unregister(self._close_at_exit)
                    self._at_exit = False

    def _close_owned(self, timeout: float) -> list:
        ids = self.owned_envs()
        if not ids:
            return []

        def one(i):
            try:
                self.call("DELETE", f"/v1/slots/{urllib.parse.quote(i)}", timeout=timeout)
            except (EnvGone, NotFound):
                pass
            except Exception as e:  # noqa: BLE001
                return i, e
            finally:
                self._disown(i)
            return i, None
        try:
            with cf.ThreadPoolExecutor(min(16, len(ids))) as ex:
                return list(ex.map(one, ids))
        except RuntimeError:          # at interpreter shutdown no new thread can start: one by one, within a budget
            deadline = time.monotonic() + max(timeout, 1.0)
            out = []
            for i in self.owned_envs():
                if time.monotonic() > deadline:
                    out.append((i, DrumsError(0, "not closed: the close budget ran out (its lease will reap it)")))
                    continue
                out.append(one(i))
            return out

    def _close_at_exit(self):
        # bounded: an unreachable drumsd must not hang the exit (the envs' leases reap whatever is left)
        if self.close_on_exit:
            try:
                self.close(timeout=10.0)
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # transport --------------------------------------------------------------------------------------------------------
    def _use_certifi(self, origin: str | None = None) -> bool:
        """Switch this client to certifi's CA bundle (once; the gateway and the token exchange share it). False when
        certifi is missing or already in use. `origin` is the server whose certificate failed (default: the gateway)."""
        if self._certifi:
            return False
        ctx = _certifi_context()
        if ctx is None:
            return False
        self._certifi_ctx = ctx
        self._opener = self._build_opener(self.token)
        self._certifi = True
        sys.stderr.write(f"drums: the system certificate store could not verify {origin or _origin_text(self.url)}; using certifi's CA bundle "
                         "(to fix Python's own store on macOS, run \"Install Certificates.command\")\n")
        return True

    def _build_opener(self, token: str | None):
        """An opener with the same-origin redirect policy for `token`, and certifi's bundle once the client uses it."""
        handlers = [_RedirectPolicy(token, self.allow_insecure_http)]
        if self._certifi_ctx is not None:
            handlers.append(urllib.request.HTTPSHandler(context=self._certifi_ctx))
        return urllib.request.build_opener(*handlers)

    def call(self, method: str, path: str, body=None, raw: bool = False, timeout: float | None = None, headers: dict | None = None):
        """One request. GETs are retried while drumsd is unreachable (up to retry_s: a restarting drumsd comes back and
        reconciles); other methods are not retried after a dropped connection, since their outcome is unknown.
        A 429 (rate limited, or no capacity right now: nothing was started) is retried for every method by
        `self.retry` (RetryPolicy), waiting at least the reply's Retry-After. A failed TLS certificate check is
        retried once with certifi's CA bundle when certifi is installed (the handshake failed before anything was
        sent), else raises CertificateError with the fix.
        `headers` are added to the request (e.g. Idempotency-Key). A redirect is followed only to the same origin
        (scheme, host, port), at most MAX_REDIRECTS hops; any other redirect raises RedirectRefused unfollowed."""
        data = None if body is None else json.dumps(body).encode()
        headers = {"Content-Type": "application/json", **(headers or {})}
        deadline = time.monotonic() + (self.retry_s if method == "GET" else 0.0)
        delay = 0.25
        policy = self.retry
        waited_429, attempt_429 = 0.0, 0
        renewed = False
        while True:
            bearer = self._cred.bearer(self)
            if bearer:
                headers["Authorization"] = f"Bearer {bearer}"
            req = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
            pause = delay
            try:
                with self._opener.open(req, timeout=timeout or self.timeout) as r:
                    b = r.read()
                    self._answered = True
                    return b if raw else json.loads(b or b"null")
            except urllib.error.HTTPError as e:
                self._answered = True
                text = e.read().decode(errors="replace")
                try:
                    body_j = json.loads(text)
                    msg = body_j.get("error", text) if isinstance(body_j, dict) else text
                except ValueError:
                    body_j, msg = None, text
                ra = _retry_after(e.headers)
                if e.code == 429 and policy is not None and attempt_429 < policy.max_attempts:
                    w = policy.wait(attempt_429, ra)
                    if waited_429 + w <= policy.max_wait_s:
                        attempt_429 += 1
                        waited_429 += w
                        time.sleep(w)
                        continue
                if e.code == 401 and (self._cred.using_token or self._cred.undiscovered) and not renewed:
                    # the token expired, was revoked or its signing key rotated, or the key went out before the
                    # gateway's auth mode was known (a token-mode gateway refuses keys): discover and exchange once
                    # more (a 401 is refused before anything ran, so even a POST is safe to send again)
                    renewed = True
                    self._cred.invalidate()
                    continue
                if e.code == 503 and time.monotonic() < deadline:
                    pause = max(delay, min(ra, max(0.0, deadline - time.monotonic()))) if ra is not None else delay
                else:
                    cls = _STATUS.get(e.code, DrumsError)
                    if e.code == 409 and isinstance(body_j, dict) and body_j.get("code") == "not_quiescent":
                        cls = NotQuiescent
                    if e.code == 409 and isinstance(body_j, dict) and body_j.get("code") == "checkpoint_stale":
                        cls = CheckpointStale
                    if e.code == 409 and isinstance(body_j, dict) and body_j.get("code") == "wrong_state" and body_j.get("state") == "quarantined":
                        cls = Quarantined
                    if e.code == 422 and isinstance(body_j, dict) and body_j.get("code") == "task_unsupported":
                        cls = TaskUnsupported
                    if e.code == 409 and "slot is destroyed" in str(msg):      # drumsd < 0.4.2
                        cls = EnvGone
                    err = cls(e.code, msg, body_j)
                    err.retry_after = ra
                    if e.code == 429:
                        err.retries = attempt_429
                    raise err from None
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
                if _is_cert_failure(e):
                    if self._use_certifi():
                        continue
                    raise CertificateError(_origin_text(self.url), str(getattr(e, "reason", e)),
                                           "certifi's bundle could not verify it either" if self._certifi else _CERT_HINT) from None
                if self._implicit_local and not self._answered and isinstance(getattr(e, "reason", e), ConnectionRefusedError):
                    raise DaemonUnavailable(0, _NO_SERVER_HINT) from None
                if time.monotonic() >= deadline:
                    what = "the outcome is unknown; call env.refresh()" if method != "GET" else f"retried for {self.retry_s:.0f} s"
                    raise DaemonUnavailable(0, f"drumsd at {self.url} unreachable on {method} {path} ({what}): {getattr(e, 'reason', e)}") from None
            time.sleep(pause)
            delay = min(delay * 2, 2.0)

    # daemon -----------------------------------------------------------------------------------------------------------
    def health(self) -> dict:
        return self.call("GET", "/v1/health")

    def metrics(self) -> dict:
        """Aggregate metrics of the current window: op latency (create/reset/fork/step/verify/...), episodes by verdict,
        failures and retries by cause, rewards, and cost (host price x wall time, per valid episode / verified reward).
        The cost counts the whole window's wall time, idle time included: the window starts when drumsd started or at
        the last reset_metrics(), so call reset_metrics() at the start of a run to measure that run."""
        return self.call("GET", "/v1/metrics")

    def reset_metrics(self) -> dict:
        """Close the current metrics window (its ledger goes to drumsd's event log) and start a new one."""
        return self.call("POST", "/v1/metrics/reset", {})

    def images(self) -> list:
        """What envs can be created from: installed images and saved states (API: GET /v1/checkpoints)."""
        return self.call("GET", "/v1/checkpoints")

    def delete_state(self, state) -> dict:
        """Delete a saved state (from save() or fork(); API: checkpoint): its template server stops and its images are
        freed. Refused (Conflict) while an env made from it still exists. drumsd also deletes a state by itself when
        its lease runs out (default: 30 min with no env made from it) or, for fork(keep_state=False), when its last
        env closes."""
        return self.call("DELETE", f"/v1/checkpoints/{urllib.parse.quote(str(state))}")

    def tasks(self, domain: str | None = None) -> list:
        q = "?" + urllib.parse.urlencode({"domain": domain}) if domain else ""
        return self.call("GET", "/v1/tasks" + q)

    def task(self, task_id: str) -> dict:
        """An OSWorld task JSON from the host's pinned checkout, by id or unique prefix (>= 8 characters)."""
        return self.call("GET", f"/v1/tasks/{urllib.parse.quote(task_id)}")

    def envs(self) -> list:
        """The live envs on the host (drumsd >= 0.4 lists only those; older ones list every env, so destroyed ones are
        dropped here). These Env objects are not owned by this client: close_on_exit does not close them."""
        return [Env(self, r) for r in self.call("GET", "/v1/slots") if r.get("state") != "destroyed"]

    def env_records(self, include_destroyed: bool = False, page_size: int = 500):
        """Every env record, live ones only or with the destroyed ones (their records are kept), as a generator over
        pages of `page_size` (GET /v1/slots?limit=&after=&include_destroyed=). An older drumsd answers with one list."""
        after = None
        while True:
            q = {"include_destroyed": "true" if include_destroyed else "false", "limit": str(page_size)}
            if after:
                q["after"] = after
            r = self.call("GET", "/v1/slots?" + urllib.parse.urlencode(q))
            if isinstance(r, list):              # drumsd < 0.4: no paging, every env
                yield from (x for x in r if include_destroyed or x.get("state") != "destroyed")
                return
            yield from r.get("items") or []
            after = r.get("next_after")
            if not after:
                return

    # gateway: runs, API keys, audit log ---------------------------------------------------------------------------------
    # These routes exist on the Drums gateway only; a plain drumsd answers 404 (NotFound).
    def runs(self, kind: str | None = None, status: str | None = None, limit: int = 50) -> dict:
        """The workspace's runs, newest first (GET /v1/runs): {"items": [run rows], "next_cursor"}. `kind` filters
        (e.g. "evaluation"), `status` too (queued, running, completed, failed, cancelled)."""
        q = {k: v for k, v in (("kind", kind), ("status", status), ("limit", limit)) if v is not None}
        return self.call("GET", "/v1/runs?" + urllib.parse.urlencode(q))

    def create_run(self, spec: dict, idempotency_key: str | None = None) -> dict:
        """Submit a RunSpec (POST /v1/runs): {"run_id", "operation_id", "status", "created"}. With `idempotency_key`
        (the Idempotency-Key header) the same key with the same spec returns the same run."""
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return self.call("POST", "/v1/runs", spec, headers=headers)

    def get_run(self, run_id: str) -> dict:
        """One run (GET /v1/runs/{id}): its row, the attempts summary and the last events."""
        return self.call("GET", f"/v1/runs/{urllib.parse.quote(str(run_id))}")

    def open_run(self, name: str, kind: str = "training", *, task_set=None, config=None, flush_s: float = 30.0,
                 strict: bool = False, label: str | None = None, desktops_provisioned: int | None = None,
                 training_run_id: str | None = None) -> "Run":
        """A Run (drums.runs.Run): `with client.open_run(name, kind="training", task_set=..., config=...) as run:` opens
        it on the gateway, `run.step(step, reward=..., zero_advantage_share=..., rollouts=..., desktops_busy=...)`
        records a point (sent at most once per `flush_s` s), and the block's end closes it (failed when the block
        raised). Desktops created while it is open carry its label (the one the gateway's open reply names).
        `desktops_provisioned` is sent on open (and step() takes its own). On a gateway without run routes it is a
        no-op with one warning (strict=True raises instead); a 409 on a heartbeat or close means the run ended on
        the gateway, and the SDK stops sending for it.
        `training_run_id` links this trainer run to a project's training run queued for your own compute (its id from
        the console, `drums train list` or `drums train start`): opening moves that run to running, every step is
        carried to it and the close ends it. A refused link (no such run in the workspace, or one that cannot be
        attached) raises instead of being skipped."""
        return Run(self, name, kind, task_set=task_set, config=config, flush_s=flush_s, strict=strict, label=label,
                   desktops_provisioned=desktops_provisioned, training_run_id=training_run_id)

    def run(self, name_or_id: str, kind: str | None = None, **kw):
        """`client.run(name, kind="training", task_set=..., config=..., training_run_id=...)` -> a Run to use as a context manager
        (see open_run). `client.run(run_id)` with a run UUID and nothing else is the 0.3 call: the run's record
        (GET /v1/runs/{id}, also `get_run`)."""
        if kind is None and not kw and _runs.is_uuid(name_or_id):
            return self.get_run(name_or_id)
        return self.open_run(name_or_id, kind or "training", **kw)

    def _push_run(self, run):
        self._runs.append(run)

    def _pop_run(self, run):
        try:
            self._runs.remove(run)
        except ValueError:
            pass

    def _run_headers(self) -> dict | None:
        runs = self._runs
        return runs[-1].headers() if runs else None

    def api_keys(self) -> dict:
        """The workspace's API keys, metadata only (GET /v1/api-keys): {"items": [{id, name, prefix, scopes, ...}]}."""
        return self.call("GET", "/v1/api-keys")

    def create_api_key(self, name: str, scopes: list, expires_in_days: int | None = None) -> dict:
        """A new API key (POST /v1/api-keys): {"id", "prefix", "key", "expires_at"}. `key` is the plaintext, shown
        once; the scopes cannot exceed this client's own."""
        body = {"name": name, "scopes": list(scopes)}
        if expires_in_days is not None:
            body["expires_in_days"] = expires_in_days
        return self.call("POST", "/v1/api-keys", body)

    def revoke_api_key(self, key_id: str) -> dict:
        """Revoke an API key (DELETE /v1/api-keys/{id}): {"id", "revoked_at"}. A key cannot revoke itself."""
        return self.call("DELETE", f"/v1/api-keys/{urllib.parse.quote(str(key_id))}")

    def audit(self, action: str | None = None, limit: int = 50, cursor: str | None = None) -> dict:
        """The workspace's audit log, newest first (GET /v1/audit): {"items": [events], "next_cursor"}. `action`
        filters by prefix (e.g. "mcp", "computer.create")."""
        q = {k: v for k, v in (("action", action), ("limit", limit), ("cursor", cursor)) if v is not None}
        return self.call("GET", "/v1/audit?" + urllib.parse.urlencode(q))

    def _task(self, task):
        if task is None or isinstance(task, dict):
            return task
        if isinstance(task, str) and os.path.exists(task):
            with open(task) as f:
                return json.load(f)
        if isinstance(task, str):
            return self.task(task)
        raise BadRequest(400, f"task must be an OSWorld JSON dict, a path, or a task id; got {type(task).__name__}")

    # envs -------------------------------------------------------------------------------------------------------------
    def create(self, image: str = DEFAULT_IMAGE, task=None, *, from_state=None, setup: bool | None = None,
               idle_timeout: float | None = None, ttl: float | None = None) -> "Env":
        """A new env from an image (or from a saved state), with an optional OSWorld task whose setup runs now and after
        every reset. Raises RestoreFailed / GateFailed / TaskSetupFailed if it did not come up ready (the env still
        exists on the server, down or quarantined: close it, or let its lease reap it).
        idle_timeout / ttl (seconds): the env's lease. drumsd destroys it after `idle_timeout` s with no request naming
        it, or `ttl` s after it was created. None = the server's default (30 min idle, no TTL); 0 = no limit."""
        ck = str(from_state) if from_state is not None else image
        body = {"checkpoint": ck, "task": self._task(task)}
        if setup is not None:
            body["setup"] = setup
        if idle_timeout is not None:
            body["idle_timeout_s"] = idle_timeout
        if ttl is not None:
            body["ttl_s"] = ttl
        e = Env(self, self.call("POST", "/v1/slots", body, headers=self._run_headers()))
        self._own(e.record.get("id"))
        e._check_up()
        return e

    def create_many(self, n: int, image: str = DEFAULT_IMAGE, task=None, *, from_state=None, workers: int = 8,
                    idle_timeout: float | None = None, ttl: float | None = None) -> list:
        """n envs created concurrently. All ready -> the list; otherwise BatchError(ok=[ready envs], failed=[(i, error)])."""
        t = self._task(task)
        res = self.map(lambda i: self.create(image, t, from_state=from_state, idle_timeout=idle_timeout, ttl=ttl), range(n), workers=workers)
        ok = [r for r in res if isinstance(r, Env)]
        failed = [(i, r) for i, r in enumerate(res) if not isinstance(r, Env)]
        if failed:
            raise BatchError(ok, failed)
        return ok

    @staticmethod
    def map(fn, items, workers: int = 8) -> list:
        """fn over items in threads; each result is the return value or the exception it raised (never dropped)."""
        items = list(items)

        def run(x):
            try:
                return fn(x)
            except Exception as e:  # noqa: BLE001
                return e
        with cf.ThreadPoolExecutor(max(1, min(workers, len(items) or 1))) as ex:
            return list(ex.map(run, items))


def _action(a):
    if isinstance(a, str):
        return {"type": "pyautogui", "code": a}
    return a


def _png_size(png: bytes):
    if len(png) >= 24 and png[12:16] == b"IHDR":
        return struct.unpack(">II", png[16:24])
    return None, None


class State(str):
    """A saved state (API: checkpoint id). Pass to client.create(from_state=...); free it with client.delete_state()."""


class ForkResult(list):
    """What fork() returns: the ready children, as the plain list fork() always returned, plus the fork's saved state.

    `state` is the saved state the fork made (a State). With fork(..., keep_state=False) drumsd deletes it once its
    last env is closed; otherwise it stays until client.delete_state(state) or its lease (default 30 min with no env
    made from it). `checkpoint` is the server's full record of it, `failed` the children that did not come up
    (strict=False only), `seconds` the fork's time. As a context manager it closes the children at the end."""

    def __init__(self, children, state=None, checkpoint=None, failed=None, seconds=None, client=None):
        super().__init__(children)
        self.state = State(state) if state else None
        self.checkpoint = checkpoint or {}
        self.failed = failed or []
        self.seconds = seconds
        self._client = client

    def close(self) -> None:
        """Close every child (already closed ones are skipped)."""
        for k in self:
            try:
                getattr(k, "sync", k).close()      # an aio AsyncEnv is closed through its sync Env
            except DrumsError:
                pass

    def delete_state(self) -> dict | None:
        """Close the children, then delete the saved state now (NotFound/EnvGone-safe)."""
        self.close()
        if self.state and self._client is not None:
            try:
                return self._client.delete_state(self.state)
            except NotFound:
                return None
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class StepResult(dict):
    """The guest's reply to an action ('result'), the episode's validity at that moment, and the step's seconds.
    `observation` is set when the step asked for a screenshot."""

    @property
    def result(self):
        return self.get("result")

    @property
    def seconds(self):
        return self.get("seconds")

    @property
    def observation(self):
        return self.get("observation")


class Observation:
    def __init__(self, png: bytes, meta: dict):
        self.png, self.meta = png, meta
        self.width, self.height = _png_size(png)

    def __repr__(self):
        return f"<drums.Observation {self.width}x{self.height} env={self.meta.get('env')} episode={self.meta.get('episode')} {self.meta.get('verdict')}>"


class Reward:
    """A checker result with the episode's gate verdict. Use `score` for training only when `valid` is True."""

    def __init__(self, d: dict):
        self.raw = d
        self.env_id = d.get("slot")
        self.episode = d.get("episode")
        self.task_id = d.get("task_id")
        self.score = d.get("score")
        self.valid = bool(d.get("valid"))
        self.validity = d.get("validity") or {}
        self.verdict = self.validity.get("verdict")
        self.bad_gates = self.validity.get("gates", [])
        self.checker_error = d.get("checker_error")
        self.checker_skipped = d.get("checker_skipped")     # e.g. "quarantined: client": the checker did not run
        self.gates = d.get("gates")
        self.seconds = d.get("seconds")
        # the reward audit (drumsd 0.4.2 and later): recheck, redundant checker, scope (reward-hacking signal), checker
        # timeout/crash. `trusted` is True only for a valid episode with a score and no audit flag; an older drumsd
        # sends no audit, so `trusted` is None (unknown), never True.
        self.audit = d.get("audit") or {}
        self.audit_flags = list(self.audit.get("flags") or [])
        self.trusted = self.audit.get("trusted") if self.audit else None
        # why the episode is not valid, in words (empty when valid). drumsd >= 0.4.2 sends them; for an older one
        # they are derived, and a quarantined env's "valid" verdict (the old inconsistency) is reported as invalid.
        self.invalid_reasons = list(d.get("invalid_reasons") or [])
        if not self.valid and not self.invalid_reasons:
            if d.get("state") not in (None, "ready"):
                self.invalid_reasons.append(f"env is {d.get('state')}")
            self.invalid_reasons += [f"gate {g} {'pending' if self.verdict == 'pending' else 'failed'}" for g in self.bad_gates]
        if not self.valid and self.verdict == "valid":
            self.verdict = "invalid"

    def __repr__(self):
        return f"<drums.Reward env={self.env_id} ep={self.episode} score={self.score} valid={self.valid}{' ERR' if self.checker_error else ''}>"


class Env:
    """One isolated desktop environment (API: a slot, `/v1/slots/{id}`)."""

    def __init__(self, client: Client, record: dict):
        self.client, self.record = client, record
        self.steps = 0
        self._last_fork = None
        self.last_state = None     # the saved state the last fork() of this env made (a State), or None

    @property
    def last_fork(self):
        """Deprecated (0.2.4): the last fork()'s raw server reply. Use the ForkResult fork() returns (`.state`,
        `.checkpoint`) or `env.last_state`."""
        warnings.warn("Env.last_fork is deprecated; use the ForkResult fork() returns (.state, .checkpoint) or env.last_state",
                      DeprecationWarning, stacklevel=2)
        return self._last_fork

    @last_fork.setter
    def last_fork(self, v):
        self._last_fork = v

    # identity ---------------------------------------------------------------------------------------------------------
    id = property(lambda self: self.record["id"])
    episode = property(lambda self: self.record.get("episode"))
    state = property(lambda self: self.record.get("state"))
    validity = property(lambda self: self.record.get("validity") or {})
    task = property(lambda self: self.record.get("task"))
    from_state = property(lambda self: State(self.record.get("checkpoint")))     # the checkpoint this env restores to

    def refresh(self) -> dict:
        self.record = self.client.call("GET", f"/v1/slots/{self.id}")
        return self.record

    def _check_up(self):
        if self.record.get("state") == "ready":
            return
        st, err = self.record.get("state"), (self.record.get("last_error") or self.record.get("reason") or "")
        if st == "quarantined":
            raise GateFailed(self.record)
        if "task setup" in err:
            raise TaskSetupFailed(self.record)
        raise RestoreFailed(self.record)

    # episode ----------------------------------------------------------------------------------------------------------
    def reset(self) -> "Env":
        """New episode from the image or saved state this env was made from (and the task's setup, for an env created
        with a task). Raises RestoreFailed / GateFailed / TaskSetupFailed if it did not come up ready, and Quarantined
        if the env was quarantined already: release() it first, or close it and create a new env."""
        self.record = self.client.call("POST", f"/v1/slots/{self.id}/reset")
        self.steps = 0
        self._last_fork = None
        self._check_up()
        return self

    def step(self, action, screenshot: bool = False, check: bool = True) -> StepResult:
        """pyautogui code (str) or an action dict: {"type": "pyautogui", "code"}, {"type": "execute", "command", "shell"},
        {"type": "launch", "command", "shell"}, {"type": "sleep", "seconds"}. Screen 1920x1080, origin top left, pixels.
        pyautogui and execute run inside the env as its desktop user `user` (not root), with OSWorld's prefix
        (`import pyautogui, time`). See https://docs.drums.run/concepts/computers-and-templates#actions.
        check=True (default): an action that ran and exited non-zero raises ActionFailed with its exit status, output
        and error; check=False returns the result as is. A guest that does not answer or times out (120 s) raises
        GuestError either way."""
        a = _action(action)
        r = self.client.call("POST", f"/v1/slots/{self.id}/step", {"action": a, "screenshot": screenshot})
        self.steps += 1
        res = r.get("result")
        if check and isinstance(res, dict) and res.get("returncode") not in (None, 0):
            raise ActionFailed(res, a)
        if r.get("screenshot_png_b64"):
            png = base64.b64decode(r.pop("screenshot_png_b64"))
            r["screenshot_png"] = png
            r["observation"] = Observation(png, {"env": self.id, "episode": r.get("episode"), "verdict": (r.get("validity") or {}).get("verdict")})
        return StepResult(r)

    def observe(self) -> Observation:
        png = self.screenshot()
        rec = self.refresh()
        t = rec.get("task") or {}
        return Observation(png, {"env": self.id, "episode": rec.get("episode"), "state": rec.get("state"),
                                 "verdict": (rec.get("validity") or {}).get("verdict"), "task_id": t.get("id"),
                                 "instruction": t.get("instruction"), "steps": self.steps, "t": time.time()})

    def screenshot(self) -> bytes:
        return self.client.call("GET", f"/v1/slots/{self.id}/screenshot", raw=True)

    def gates(self) -> dict:
        return self.client.call("GET", f"/v1/slots/{self.id}/gates")

    def valid(self, timeout: float = 30.0) -> bool:
        """Wait until the episode's verdict is no longer pending; True only when every gate passed."""
        t0 = time.monotonic()
        while True:
            v = self.gates()["validity"]["verdict"]
            if v != "pending":
                return v == "valid"
            if time.monotonic() - t0 > timeout:
                return False
            time.sleep(0.25)

    def wait_valid(self, timeout: float = 60.0) -> "Env":
        """Block until this episode's last gate (processes alive 5 s after resume) has resolved. Raises GateFailed if the
        episode is invalid. Act after this when your first actions may end processes: a process that exits in the first
        seconds after a restore cannot be told apart from a bad restore, so the episode would be flagged invalid."""
        t0 = time.monotonic()
        while True:
            g = self.gates()
            v = g["validity"]["verdict"]
            if v == "valid":
                return self
            if v == "invalid":
                raise GateFailed(self.refresh())
            if time.monotonic() - t0 > timeout:
                raise DrumsError(0, f"env {self.id}: verdict still pending after {timeout} s")
            time.sleep(0.25)

    def verify(self, strict: bool = True) -> Reward:
        """Run the task's checker on the current state. The server waits for the episode's last gate first.
        strict=True: raises InvalidEpisode (reward attached, flagged, with `.invalid_reasons`) if the episode is not
        valid, CheckerError if the checker failed. strict=False: returns the Reward; use `.score` only when `.valid`.
        On a quarantined env the checker is not run: score None, valid False, reason "quarantined: <why>".
        Note: OSWorld checkers may run a postconfig (save, close a window) that changes the desktop."""
        r = Reward(self.client.call("POST", f"/v1/slots/{self.id}/verify", {}))
        if strict and r.checker_error is not None:
            raise CheckerError(r)
        if strict and not r.valid:
            raise InvalidEpisode(r)
        return r

    def load_task(self, task) -> "Env":
        """Load an OSWorld task into this ready env (setup runs now and after every reset)."""
        self.record = self.client.call("POST", f"/v1/slots/{self.id}/task", {"task": self.client._task(task)})
        return self

    def metrics(self) -> dict:
        """This env's metrics: op latency (reset/step/fork/verify/...), episodes by verdict, failures and retries by
        cause, rewards, lifetime, and its share of the host cost by env-seconds (API field: slot_seconds)."""
        return self.client.call("GET", f"/v1/slots/{self.id}/metrics")

    # branching --------------------------------------------------------------------------------------------------------
    def wait_quiescent(self, timeout: float | None = None, window: float | None = None) -> dict:
        """Block until this env's process tree is safe to capture: no process or thread starting or exiting for
        `window` seconds (server default 1 s), no task exiting, no unreaped zombie. fork() and save() already do this
        themselves, so calling it is optional (useful to time it, or to wait without capturing). Returns the wait
        record; raises NotQuiescent after `timeout` seconds (server default 30 s)."""
        body = {k: v for k, v in (("timeout_s", timeout), ("window_s", window)) if v is not None}
        return self.client.call("POST", f"/v1/slots/{self.id}/quiescent", body)

    def save(self, name: str | None = None, quiesce_timeout: float | None = None, *, idle_timeout: float | None = None,
             ttl: float | None = None) -> State:
        """Save the current state (API: capture; this env keeps running). client.create(from_state=...) starts from it.
        Safe right after an action: drumsd waits until the tree is quiescent and checks that the dump is that tree
        (NotQuiescent if it cannot within `quiesce_timeout`, server default 30 s; nothing is captured then).
        idle_timeout / ttl (seconds): the state's lease. drumsd deletes it after `idle_timeout` s with no env made from
        it (counted from its creation or its last env's close), or `ttl` s after it was made once no env uses it.
        None = the server's default (30 min idle, no TTL); 0 = no limit."""
        body = {"id": name} if name else {}
        if quiesce_timeout is not None:
            body["quiesce_timeout_s"] = quiesce_timeout
        if idle_timeout is not None:
            body["idle_timeout_s"] = idle_timeout
        if ttl is not None:
            body["ttl_s"] = ttl
        return State(self.client.call("POST", f"/v1/slots/{self.id}/capture", body)["id"])

    def prefork(self, n: int, quiesce_timeout: float | None = None, *, keep_state: bool = True,
                idle_timeout: float | None = None, ttl: float | None = None, state_idle_timeout: float | None = None,
                state_ttl: float | None = None) -> dict:
        """Prepare fork(n) now, in the background (API: prefork), and return at once. Call it right after an action;
        the next fork(n) with the same keep_state then gets these children if the env took no input since, no
        process started or exited in it, and its desktop state hash is unchanged (else it is discarded and the fork
        runs as usual). Any input (step, reset) discards it; so does a prefork nobody claims within the daemon's
        prefork_max_age_s (default 120 s). The children are the env as it was when it went quiet after the action."""
        body = {"n": n}
        if quiesce_timeout is not None:
            body["quiesce_timeout_s"] = quiesce_timeout
        if not keep_state:
            body["delete_state_with_children"] = True
        for k, v in (("idle_timeout_s", idle_timeout), ("ttl_s", ttl), ("state_idle_timeout_s", state_idle_timeout), ("state_ttl_s", state_ttl)):
            if v is not None:
                body[k] = v
        return self.client.call("POST", f"/v1/slots/{self.id}/prefork", body)

    def fork(self, n: int, strict: bool = True, quiesce_timeout: float | None = None, *, keep_state: bool = True,
             idle_timeout: float | None = None, ttl: float | None = None, state_idle_timeout: float | None = None,
             state_ttl: float | None = None) -> ForkResult:
        """Save this state and start n independent children from it, concurrently (API: branch); this env keeps
        running. Safe right after an action (no sleep needed): the capture waits for a quiescent tree, see save().
        Returns a ForkResult: the ready children (a list, as before) with `.state`, the saved state the fork made
        (also `env.last_state`). keep_state=False: drumsd deletes that state as soon as its last env is closed, so a
        loop does not leak one state (~600 MB of RAM) per fork; keep_state=True (default): it stays until
        client.delete_state(state) or its lease. idle_timeout/ttl: the children's leases (see create);
        state_idle_timeout/state_ttl: the state's (see save).
        strict=True: if any child failed, raises ForkError(ok=[ready children], failed=[EnvFailed...], state)."""
        body = {"n": n}
        if quiesce_timeout is not None:
            body["quiesce_timeout_s"] = quiesce_timeout
        if not keep_state:
            body["delete_state_with_children"] = True
        for k, v in (("idle_timeout_s", idle_timeout), ("ttl_s", ttl), ("state_idle_timeout_s", state_idle_timeout), ("state_ttl_s", state_ttl)):
            if v is not None:
                body[k] = v
        r = self.client.call("POST", f"/v1/slots/{self.id}/branch", body)
        self._last_fork = r
        ck = r.get("checkpoint") or {}
        self.last_state = State(ck["id"]) if ck.get("id") else None
        ok, failed = [], []
        for c in r["children"]:
            if "error" in c:
                failed.append(DrumsError(0, c["error"]))
                continue
            self.client._own(c.get("id"))
            e = Env(self.client, c)
            try:
                e._check_up()
                ok.append(e)
            except EnvFailed as x:
                failed.append(x)
                if not strict:
                    ok.append(e)
        if failed and strict:
            raise ForkError(ok, failed, ck.get("id"))
        return ForkResult(ok, ck.get("id"), ck, failed, r.get("seconds"), self.client)

    branch = fork      # 0.1 name

    # lifecycle --------------------------------------------------------------------------------------------------------
    def quarantine(self, reason: str = "client") -> dict:
        self.record = self.client.call("POST", f"/v1/slots/{self.id}/quarantine", {"reason": reason})
        return self.record

    def release(self) -> dict:
        """Kill a quarantined env's processes; it becomes down and a reset restores it."""
        self.record = self.client.call("POST", f"/v1/slots/{self.id}/release", {})
        return self.record

    def close(self) -> dict:
        """Destroy this env (its records are kept on the host). A no-op on an env that is already gone (closed here or
        elsewhere, or reaped by its lease)."""
        if self.record.get("state") in ("destroyed",):
            self.client._disown(self.id)
            return self.record
        try:
            self.record = self.client.call("DELETE", f"/v1/slots/{self.id}")
        except (EnvGone, NotFound) as e:
            self.record = {**self.record, "state": "destroyed", "closed_reason": getattr(e, "closed_reason", None) or str(e)}
        self.client._disown(self.id)
        return self.record

    def guest(self) -> "GuestClient":
        """An OSWorld guest-server-like transport (execute, launch, screenshot, screen_size, platform) over the API."""
        return GuestClient(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            self.close()
        except DrumsError:
            pass

    def __repr__(self):
        return f"<drums.Env {self.id} {self.state} episode={self.episode} {self.validity.get('verdict')}>"


class GuestClient:
    """The GuestClient protocol (execute/launch/screenshot/screen_size/platform) that RL backends use, through drumsd."""

    def __init__(self, env: Env):
        self.env, self.base, self.timeout = env, f"{env.client.url}/v1/slots/{env.id}", env.client.timeout

    def execute(self, command, shell: bool = False, allow_rc=(0,), timeout=None) -> dict:
        r = self.env.step({"type": "execute", "command": command, "shell": shell}, check=False)["result"]
        if allow_rc is not None and r.get("returncode") not in allow_rc:
            raise GuestError(0, f"guest command rc={r.get('returncode')} err={str(r.get('error'))[:300]!r}")
        return r

    def launch(self, command, shell: bool = False) -> None:
        self.env.step({"type": "launch", "command": command, "shell": shell})

    def screenshot(self) -> bytes:
        return self.env.screenshot()

    def screen_size(self):
        w, h = _png_size(self.screenshot())
        return w, h

    def platform(self, timeout=10) -> str:
        return "Linux" if self.env.refresh().get("state") == "ready" else "unavailable"


# ---- 0.1 compatibility ----------------------------------------------------------------------------------------------
def env(task: dict | None = None, *, from_state: str | None = None, checkpoint: str = DEFAULT_IMAGE, url: str = DEFAULT_URL,
        token: str | None = None) -> Env:
    """0.1 entry point: a new env (`from_state` wins over `checkpoint`, default the installed image "osworld-ubuntu";
    before 0.2.4 the default was "clean", which no install has). Prefer drums.connect(...).create(...)."""
    c = Client(url, token if token is not None else os.environ.get("DRUMS_TOKEN"))
    rec = c.call("POST", "/v1/slots", {"checkpoint": from_state or checkpoint, "task": task})
    e = Env(c, rec)
    e._check_up()
    return e


from ._preflight import PreflightReport, preflight  # noqa: E402  (needs Client defined above)

__all__ += ["preflight", "PreflightReport"]
