import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from dmm_monitor.engine_client import EngineClient, EngineClientError


class FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def handle_request(self):
        path = urlsplit(self.path)
        code = 200
        token = self.server.token
        if self.headers.get("Authorization") != "Bearer " + token:
            code, result = 401, {"error": "Login required."}
        elif path.path == "/v1/status":
            result = {"phase": "disconnected"}
        elif path.path == "/v1/echo":
            result = (
                {"query": parse_qs(path.query)}
                if self.command == "GET"
                else json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            )
        elif path.path == "/v1/redirect":
            self.send_response(302)
            self.send_header("Location", "/v1/echo")
            self.end_headers()
            return
        elif path.path == "/v1/conflict":
            code, result = 409, {"error": "Session changed."}
        else:
            result = []
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())

    do_GET = handle_request
    do_POST = handle_request


class EngineClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        cls.server.token = "local-test-key"
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.worker.join()
        cls.server.server_close()

    def test_discovery_auth_query_body_and_http_error(self):
        with tempfile.TemporaryDirectory() as work:
            record = Path(work) / "api.json"
            record.write_text(json.dumps({"url": self.url, "pid": 42, "token": self.server.token}))
            client = EngineClient.discover(work)
            self.assertEqual(client.pid, 42)
            self.assertNotIn(self.server.token, repr(client))
            self.assertEqual(
                client.request("GET", "/v1/echo", {"session_id": "a/b c"})["query"], {"session_id": ["a/b c"]}
            )
            self.assertEqual(client.request("POST", "/v1/echo", {"count": 1000}), {"count": 1000})
            with self.assertRaisesRegex(EngineClientError, "Session changed") as ex:
                client.request("POST", "/v1/conflict", {})
            self.assertEqual(ex.exception.status, 409)
            with self.assertRaises(EngineClientError) as ex:
                client.request("GET", "/v1/redirect")
            self.assertEqual(ex.exception.status, 302)
            with self.assertRaises(EngineClientError) as ex:
                client.request("GET", "/v1/not-an-object")
            self.assertEqual(ex.exception.status, 502)
            record.write_text(json.dumps({"url": self.url, "pid": 42, "token": "expired"}))
            self.assertIsNone(EngineClient.discover(work))

    def test_default_discovery_ignores_legacy_api_files(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, {"LOCALAPPDATA": work}):
            root = Path(work)
            info = {"url": self.url, "pid": 42, "token": self.server.token}
            for name in ("DMMMonitor", "DMMMeter"):
                (root / name).mkdir()
                (root / name / "api.json").write_text(json.dumps(info), encoding="utf-8")
            self.assertIsNone(EngineClient.discover())
            desktop = root / "DMMMonitor" / "Desktop"
            desktop.mkdir()
            (desktop / "api.json").write_text(json.dumps(dict(info, pid=43)), encoding="utf-8")
            self.assertEqual(EngineClient.discover().pid, 43)

    def test_invalid_discovery_never_sends_a_token(self):
        with tempfile.TemporaryDirectory() as work, patch.object(EngineClient, "request") as http:
            path = Path(work) / "api.json"
            self.assertIsNone(EngineClient.discover(work))
            path.write_text("{")
            self.assertIsNone(EngineClient.discover(work))
            for url in (
                "http://example.test:443",
                self.url + "@elsewhere",
                self.url + "/v1/",
                "http://127.0.0.1:65536",
            ):
                path.write_text(json.dumps({"url": url, "pid": 42, "token": self.server.token}))
                self.assertIsNone(EngineClient.discover(work))
            http.assert_not_called()


if __name__ == "__main__":
    unittest.main()
