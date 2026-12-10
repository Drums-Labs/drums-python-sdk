"""Which CA certificates the SDK trusts (certifi's bundle plus the system store, or the bundle SSL_CERT_FILE /
REQUESTS_CA_BUNDLE names), and a real handshake against a local HTTPS server with a self-signed certificate."""
import builtins
import http.server
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import certifi  # noqa: E402

import drums  # noqa: E402
from drums import _tls, console  # noqa: E402

NO_ENV = {"SSL_CERT_FILE": "", "REQUESTS_CA_BUNDLE": ""}


def first_cert(path):
    text = open(path, encoding="ascii", errors="ignore").read()
    end = "-----END CERTIFICATE-----"
    start = text.index("-----BEGIN CERTIFICATE-----")
    return text[start:text.index(end, start) + len(end)] + "\n"


class CaSource(unittest.TestCase):
    def test_certifi_by_default_and_the_environment_first(self):
        with mock.patch.dict(os.environ, NO_ENV):
            self.assertEqual(_tls.ca_source(), ("certifi", certifi.where()))
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": "", "REQUESTS_CA_BUNDLE": "/x/rq.pem"}):
            self.assertEqual(_tls.ca_source(), ("REQUESTS_CA_BUNDLE", "/x/rq.pem"))
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": "/x/ssl.pem", "REQUESTS_CA_BUNDLE": "/x/rq.pem"}):
            self.assertEqual(_tls.ca_source(), ("SSL_CERT_FILE", "/x/ssl.pem"))

    def test_without_certifi_the_system_store_alone(self):
        real = builtins.__import__

        def no_certifi(name, *a, **kw):
            if name == "certifi":
                raise ImportError(name)
            return real(name, *a, **kw)
        with mock.patch.dict(os.environ, NO_ENV), mock.patch.object(builtins, "__import__", no_certifi):
            self.assertEqual(_tls.ca_source(), ("system", None))
            self.assertIn("pip install certifi", _tls.hint())
            self.assertEqual(_tls.context().verify_mode, ssl.CERT_REQUIRED)

    def test_the_default_context_holds_every_certifi_ca(self):
        with mock.patch.dict(os.environ, NO_ENV):
            ctx = _tls.context()
        alone = ssl.create_default_context(cafile=certifi.where()).cert_store_stats()["x509_ca"]
        self.assertGreater(alone, 50)
        self.assertGreaterEqual(ctx.cert_store_stats()["x509_ca"], alone)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_a_named_bundle_is_the_only_one_trusted(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        one = os.path.join(d, "one.pem")
        with open(one, "w") as f:
            f.write(first_cert(certifi.where()))
        for var in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
            with mock.patch.dict(os.environ, {**NO_ENV, var: one}):
                self.assertEqual(_tls.context().cert_store_stats()["x509_ca"], 1)
                self.assertIn(var, _tls.hint())
        with mock.patch.dict(os.environ, {**NO_ENV, "SSL_CERT_FILE": d}):      # a directory of hashed certificates
            self.assertEqual(_tls.context().verify_mode, ssl.CERT_REQUIRED)


@unittest.skipUnless(shutil.which("openssl"), "needs the openssl command to make a certificate")
class RealHandshake(unittest.TestCase):
    """A local HTTPS server with a self-signed certificate: trusted only when SSL_CERT_FILE names it."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.cert, key = os.path.join(cls.dir, "cert.pem"), os.path.join(cls.dir, "key.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1", "-keyout", key, "-out", cls.cert],
                       check=True, capture_output=True)

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'{"ok": true, "version": "test"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        sctx.load_cert_chain(cls.cert, key)
        cls.httpd.socket = sctx.wrap_socket(cls.httpd.socket, server_side=True)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.url = f"https://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.dir)

    def test_untrusted_raises_certificate_error_and_ssl_cert_file_fixes_it(self):
        with mock.patch.dict(os.environ, NO_ENV):
            c = drums.Client(self.url, "drums_sk_test", retry_s=0)
            with self.assertRaises(drums.CertificateError) as cm:
                c.health()
            self.assertIn("127.0.0.1", str(cm.exception))
        for var in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
            with mock.patch.dict(os.environ, {**NO_ENV, var: self.cert}):
                self.assertEqual(drums.Client(self.url, "drums_sk_test").health()["ok"], True)

    def test_the_console_transport_uses_the_same_cas(self):
        with mock.patch.dict(os.environ, NO_ENV):
            with self.assertRaises(urllib.error.URLError) as cm:
                console.urllib_transport("GET", self.url + "/x", {}, None, timeout=5)
            self.assertIn("SSL_CERT_FILE", str(cm.exception))
        with mock.patch.dict(os.environ, {**NO_ENV, "SSL_CERT_FILE": self.cert}):
            status, _, body = console.urllib_transport("GET", self.url + "/x", {}, None, timeout=5)
        self.assertEqual((status, body), (200, b'{"ok": true, "version": "test"}'))


if __name__ == "__main__":
    unittest.main()
