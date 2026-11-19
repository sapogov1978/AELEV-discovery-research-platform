"""Real loopback TLS/mTLS and strict operator response contracts."""

from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest

import platform_readiness as subject


class ReadinessProbeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name).resolve()
        cls.root.chmod(0o700)
        openssl = shutil.which("openssl")
        if openssl is None:
            raise AssertionError("OpenSSL is required for real TLS qualification")

        def command(*arguments: str) -> None:
            subprocess.run(
                [openssl, *arguments], check=True, capture_output=True, cwd=cls.root
            )

        command(
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-sha256",
            "-days",
            "1",
            "-subj",
            "/CN=readiness-test-ca",
            "-keyout",
            "ca.key",
            "-out",
            "ca.crt",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
            "-addext",
            "subjectKeyIdentifier=hash",
        )
        for name, usage, sans in (
            (
                "server",
                "serverAuth",
                "IP:127.0.0.1,URI:spiffe://qualification.test/service/api",
            ),
            ("client", "clientAuth", "URI:spiffe://qualification.test/operator"),
            (
                "ambiguous",
                "serverAuth",
                "IP:127.0.0.1,URI:spiffe://qualification.test/service/api,URI:spiffe://qualification.test/other",
            ),
        ):
            command(
                "req",
                "-new",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-subj",
                "/CN=" + name,
                "-keyout",
                name + ".key",
                "-out",
                name + ".csr",
            )
            (cls.root / (name + ".ext")).write_text(
                "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
                "extendedKeyUsage=" + usage + "\nsubjectAltName=" + sans + "\n"
                "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n"
            )
            command(
                "x509",
                "-req",
                "-in",
                name + ".csr",
                "-CA",
                "ca.crt",
                "-CAkey",
                "ca.key",
                "-CAcreateserial",
                "-days",
                "1",
                "-sha256",
                "-extfile",
                name + ".ext",
                "-out",
                name + ".crt",
            )
        for path in cls.root.iterdir():
            path.chmod(0o600)

    def pin(self, name: str) -> dict:
        path = self.root / name
        return {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }

    def server(
        self,
        *,
        tls: bool = False,
        client_required: bool = False,
        status: int = 200,
        body: bytes = b'{"status":"ready"}',
        content_type: str = "application/json",
        certificate: str = "server",
    ) -> dict:
        state = {"requests": 0}

        class Handler(BaseHTTPRequestHandler):
            def handle(self) -> None:
                try:
                    super().handle()
                except (ConnectionResetError, BrokenPipeError):
                    pass

            def do_GET(self) -> None:
                state["requests"] += 1
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                if status == 302:
                    self.send_header("Location", "/readyz")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_arguments: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        if tls:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(
                str(self.root / (certificate + ".crt")),
                str(self.root / (certificate + ".key")),
            )
            if client_required:
                context.load_verify_locations(str(self.root / "ca.crt"))
                context.verify_mode = ssl.CERT_REQUIRED
            server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.requests = state
        origin = (
            ("https" if tls else "http")
            + "://127.0.0.1:"
            + str(server.server_port)
            + "/"
        )
        self.instance = {
            "endpoints": [
                {
                    "name": "operator",
                    "protocol": "https" if tls else "http",
                    "url": origin,
                }
            ]
        }
        gate = {
            "kind": "http",
            "timeout_seconds": 5,
            "interval_seconds": 1,
            "request_timeout_seconds": 2,
            "endpoint": "operator",
            "path": "/readyz",
            "body": {"kind": "json", "expected": {"status": "ready"}},
            "tls": None,
        }
        if tls:
            gate["tls"] = {
                "ca": self.pin("ca.crt"),
                "client": None,
                "peer_uri": "spiffe://qualification.test/service/api",
            }
        self.gate = gate
        return subject.validate(gate, self.instance, "local")

    def test_real_loopback_http_requires_exact_readiness_body(self) -> None:
        self.assertEqual(subject.probe(self.server())["status"], "READY")
        self.assertEqual(self.requests["requests"], 1)

    def test_redirect_is_not_followed(self) -> None:
        reply = subject.probe(self.server(status=302))
        self.assertEqual(reply["status"], "BLOCKED")
        self.assertEqual(self.requests["requests"], 1)

    def test_dependency_unavailable_is_not_ready(self) -> None:
        reply = subject.probe(self.server(status=503))
        self.assertEqual(reply["status"], "NOT_READY")
        self.assertEqual(reply["response_status"], 503)

    def test_wrong_canonical_body_is_not_readiness(self) -> None:
        reply = subject.probe(self.server(body=b'{"status":"ready","extra":"wrong"}'))
        self.assertEqual(reply["status"], "BLOCKED")

    def test_tls_hostname_and_exact_uri_are_verified_before_http(self) -> None:
        request = self.server(tls=True)
        self.assertEqual(subject.probe(request)["status"], "READY")
        request["tls"]["peer_uri"] = "spiffe://qualification.test/other"
        with self.assertRaisesRegex(subject.ReadinessError, "PEER_IDENTITY_MISMATCH"):
            subject.probe(request)
        self.assertEqual(self.requests["requests"], 1)
        request["origin"] = request["origin"].replace("127.0.0.1", "localhost")
        with self.assertRaises(ssl.SSLCertVerificationError):
            subject.probe(request)
        self.assertEqual(self.requests["requests"], 1)

    def test_mtls_requires_an_approved_client_pair(self) -> None:
        request = self.server(tls=True, client_required=True)
        with self.assertRaises((ssl.SSLError, ConnectionResetError)):
            subject.probe(request)
        self.assertEqual(self.requests["requests"], 0)
        request["tls"]["client"] = {
            "certificate": self.pin("client.crt"),
            "key": self.pin("client.key"),
        }
        self.assertEqual(subject.probe(request)["status"], "READY")
        self.assertEqual(self.requests["requests"], 1)

    def test_cli_reports_mtls_rejection_without_an_unhandled_transport_traceback(
        self,
    ) -> None:
        request = self.server(tls=True, client_required=True)
        completed = subprocess.run(
            [sys.executable, "-I", "-S", "-B", str(Path(subject.__file__))],
            input=json.dumps(request).encode(),
            capture_output=True,
            timeout=5,
            check=False,
        )
        self.assertEqual(completed.returncode, 0)
        result = json.loads(completed.stdout)
        self.assertIn(
            (result["status"], result["code"]),
            {
                ("BLOCKED", "PLATFORM_GATE_TLS_FAILED"),
                ("NOT_READY", "PLATFORM_GATE_TRANSPORT_NOT_READY"),
            },
        )
        self.assertNotIn(b"Traceback", completed.stderr)
        self.assertEqual(self.requests["requests"], 0)

    def test_wrong_ca_cannot_verify_server(self) -> None:
        request = self.server(tls=True)
        request["tls"]["ca"] = self.pin("client.crt")
        with self.assertRaises(ssl.SSLCertVerificationError):
            subject.probe(request)
        self.assertEqual(self.requests["requests"], 0)

    def test_multiple_uri_sans_are_rejected_before_http(self) -> None:
        request = self.server(tls=True, certificate="ambiguous")
        with self.assertRaisesRegex(subject.ReadinessError, "PEER_IDENTITY_MISMATCH"):
            subject.probe(request)
        self.assertEqual(self.requests["requests"], 0)

    def test_plaintext_is_only_explicit_local_loopback(self) -> None:
        self.server()
        with self.assertRaisesRegex(subject.ReadinessError, "PLAINTEXT_REFUSED"):
            subject.validate(self.gate, self.instance, "distributed")
        self.instance["endpoints"][0]["url"] = "http://remote.example:18080/"
        with self.assertRaisesRegex(subject.ReadinessError, "PLAINTEXT_REFUSED"):
            subject.validate(self.gate, self.instance, "local")

    def test_endpoint_path_and_canonical_expectation_are_closed(self) -> None:
        self.server()
        for field, value, code in (
            ("endpoint", "unrelated", "ENDPOINT_INVALID"),
            ("path", "/policies", "ENDPOINT_INVALID"),
            (
                "body",
                {"kind": "json-fields", "expected": {"status": "ready"}},
                "CANONICAL_BODY_REQUIRED",
            ),
            ("timeout_seconds", True, "TIMEOUT_INVALID"),
        ):
            gate = {**self.gate, field: value}
            with self.assertRaisesRegex(subject.ReadinessError, code):
                subject.validate(gate, self.instance, "local")

    def test_body_limits_types_duplicate_keys_and_nan_are_rejected(self) -> None:
        exact = {"kind": "json", "expected": {"status": "ready"}}
        for body in (
            b'{"status":"ready","status":"ready"}',
            b'{"status":NaN}',
            b"x" * (subject.LIMIT + 1),
        ):
            with self.assertRaises(subject.ReadinessError):
                subject.match_body(exact, "application/json", body)
        fields = {"kind": "json-fields", "expected": {"database": "ok"}}
        self.assertTrue(
            subject.match_body(
                fields, "application/json", b'{"database":"ok","version":"pinned"}'
            )
        )
        self.assertFalse(
            subject.match_body(
                {"kind": "json-fields", "expected": {"ready": 1}},
                "application/json",
                b'{"ready":true}',
            )
        )
        with self.assertRaisesRegex(subject.ReadinessError, "CONTENT_TYPE_INVALID"):
            subject.match_body(exact, "text/html", b'{"status":"ready"}')

    def test_helper_reply_never_contains_remote_error_body(self) -> None:
        request = self.server(
            status=401, body=b"private-remote-diagnostic-must-stay-private"
        )
        completed = subprocess.run(
            [subject.sys.executable, "-I", "-S", "-B", subject.__file__],
            input=json.dumps(request).encode(),
            capture_output=True,
            timeout=5,
        )
        reply = json.loads(completed.stdout)
        self.assertEqual(reply["status"], "BLOCKED")
        self.assertNotIn(b"private-remote", completed.stdout + completed.stderr)
        self.assertEqual(set(reply), {"status", "code", "response_status"})


if __name__ == "__main__":
    unittest.main()
