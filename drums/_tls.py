"""The CA certificates every HTTPS request of the SDK trusts.

python.org's macOS Python ships with an empty certificate store until "Install Certificates.command" runs, so the
SDK depends on certifi and verifies servers against certifi's bundle plus the system store (the system store keeps a
company's own CA working where the operating system has it). SSL_CERT_FILE or REQUESTS_CA_BUNDLE, when set, names
the only bundle trusted instead (a file, or a directory of hashed certificates), as curl and requests do.
"""
from __future__ import annotations

import os
import ssl

ENV_VARS = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE")


def ca_source() -> tuple[str, str | None]:
    """(where the trusted CAs come from, its path): an environment variable's name, "certifi", or "system"."""
    for var in ENV_VARS:
        path = os.environ.get(var, "").strip()
        if path:
            return var, path
    try:
        import certifi  # noqa: PLC0415
    except ImportError:           # a vendored install without its dependency: the system store alone
        return "system", None
    return "certifi", certifi.where()


def context() -> ssl.SSLContext:
    """A verifying client context for the current source (built per call: the environment can change)."""
    src, path = ca_source()
    if src in ENV_VARS:
        if os.path.isdir(path):
            return ssl.create_default_context(capath=path)
        return ssl.create_default_context(cafile=path)
    if src == "certifi":
        ctx = ssl.create_default_context(cafile=path)
        ctx.load_default_certs(ssl.Purpose.SERVER_AUTH)     # plus the system store, where there is one
        return ctx
    return ssl.create_default_context()


def hint() -> str:
    """What to do when a server's certificate was not verified, for the CA source in use."""
    src, path = ca_source()
    if src in ENV_VARS:
        return (f"{src} is set to {path}; that bundle alone is trusted, and it does not cover this server's certificate "
                f"(unset {src} to use certifi's bundle and the system store)")
    if src == "certifi":
        return ("neither certifi's CA bundle nor the system store trusts this server's certificate; behind a proxy that "
                "re-signs TLS, set SSL_CERT_FILE to a bundle that includes its CA")
    return "certifi is missing (pip install certifi), so only the system store was used"
