"""Use real HTTP clients and an offscreen Qt application, without a VISA device."""

import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from dmm_monitor.local_api import ApiError, LocalApi


class LocalApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pool = self.enterContext(ThreadPoolExecutor(max_workers=4))
        self.calls = []
        self.api = self.make_api()
        self.info = self.api.start()

    def make_api(self, dispatch=None, timeout=1.5):
        instance = LocalApi(dispatch or self.dispatch, timeout=timeout, directory=self.directory)
        self.addCleanup(instance.close)
        return instance

    def dispatch(self, method, path, data):
        self.calls.append((method, path, data, threading.get_ident()))
        if path == "/v1/missing":
            raise ApiError(404, "Unknown endpoint.")
        if path == "/v1/internal":
            raise RuntimeError("private application error")
        return {"received": data}

    def read(self, filename="api.json"):
        return json.loads((self.directory / filename).read_text(encoding="utf-8"))

    @staticmethod
    def request(info, method, path, body=None, headers=None):
        endpoint = urlsplit(info["url"])
        conn = http.client.HTTPConnection(endpoint.hostname, endpoint.port, timeout=4)
        final_headers = {"Authorization": "Bearer " + info["token"], "Content-Type": "application/json"}
        final_headers.update(headers or {})
        try:
            conn.request(method, path, body=body, headers=final_headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def call(self, method, path, **kwargs):
        waiting = self.pool.submit(self.request, self.info, method, path, **kwargs)
        deadline = time.monotonic() + 4
        while not waiting.done() and time.monotonic() < deadline:
            self.qt.processEvents()
            time.sleep(0.005)
        return waiting.result(timeout=0.25)

    def test_real_http_and_gui_thread(self):
        self.assertEqual(self.info, self.read())
        self.assertEqual(self.api.start(), self.info)
        self.assertEqual(urlsplit(self.info["url"]).hostname, "127.0.0.1")
        self.assertEqual(self.info["pid"], os.getpid())
        self.assertGreaterEqual(len(self.info["token"]), 40)
        self.assertEqual(
            self.call("GET", "/v1/status?mode=DC+V&count=12"),
            (200, {"received": {"mode": "DC V", "count": "12"}}),
        )
        self.assertEqual(
            self.call("POST", "/v1/settings", body='{"nplc":0.2}'), (200, {"received": {"nplc": 0.2}})
        )
        self.assertEqual(self.call("POST", "/v1/stop"), (200, {"received": {}}))
        self.assertEqual(
            self.calls[0], ("GET", "/v1/status", {"mode": "DC V", "count": "12"}, threading.get_ident())
        )
        self.assertTrue(all(call[3] == threading.get_ident() for call in self.calls))

    def test_credentials_dns_rebinding_browser_and_bad_inputs(self):
        for headers, status in [
            ({"Authorization": ""}, 401),
            ({"Authorization": "Bearer wrong"}, 401),
            ({"Host": "example.test"}, 403),
            ({"Origin": "null"}, 403),
            ({"Origin": "http://localhost"}, 403),
            ({"Sec-Fetch-Site": "cross-site"}, 403),
        ]:
            with self.subTest(headers=list(headers)):
                self.assertEqual(self.call("POST", "/v1/start", headers=headers)[0], status)
        for method, path, body, headers, status in [
            ("GET", "/other", None, {}, 404),
            ("GET", "/v1/status?a=1&a=2", None, {}, 400),
            ("GET", "/v1/status", "x", {}, 400),
            ("POST", "/v1/start?a=1", None, {}, 400),
            ("POST", "/v1/start", "x", {"Content-Type": "text/plain"}, 415),
            ("POST", "/v1/start", "{", {}, 400),
            ("POST", "/v1/start", "[]", {}, 400),
            ("POST", "/v1/start", '{"nplc":NaN}', {}, 400),
            ("POST", "/v1/start", None, {"Content-Length": "1048576"}, 413),
        ]:
            with self.subTest(method=method, path=path, status=status):
                self.assertEqual(self.call(method, path, body=body, headers=headers)[0], status)
        self.assertFalse(self.calls)
        self.assertEqual(self.call("GET", "/v1/missing"), (404, {"error": "Unknown endpoint."}))
        self.assertEqual(
            self.call("GET", "/v1/internal"),
            (500, {"error": "The application could not complete the request."}),
        )

    def test_timed_out_write_is_never_delivered(self):
        api = self.make_api(timeout=0.1)
        info = api.start()
        pending = self.pool.submit(self.request, info, "POST", "/v1/start")
        status, _ = pending.result(timeout=3)  # Leave the Qt event queue untouched.
        self.assertEqual(status, 504)
        self.qt.processEvents()
        self.assertFalse(self.calls)

    def test_started_slow_action_is_reported_as_in_progress(self):
        def action(*args):
            time.sleep(0.3)
            return self.dispatch(*args)

        api = self.make_api(action, timeout=0.12)
        info = api.start()
        posted = threading.Event()
        api._queued.connect(lambda task: posted.set(), Qt.ConnectionType.DirectConnection)
        pending = self.pool.submit(self.request, info, "POST", "/v1/start")
        self.assertTrue(posted.wait(1))
        self.qt.processEvents()
        status, data = pending.result(timeout=2)
        self.assertEqual((status, data["status"]), (202, "processing"))
        self.assertEqual(len(self.calls), 1)

    def test_close_cancels_waiters_and_discovery_promotes_another_instance(self):
        other = self.make_api()
        second = other.start()
        self.assertNotEqual(second["token"], self.info["token"])
        self.assertEqual(self.read(), self.info)
        records = [self.read(path.name) for path in self.directory.glob("api-*-*.json")]
        self.assertCountEqual(records, [self.info, second])
        posted = threading.Event()
        self.api._queued.connect(lambda task: posted.set(), Qt.ConnectionType.DirectConnection)
        waiting = self.pool.submit(self.request, self.info, "POST", "/v1/start")
        self.assertTrue(posted.wait(1))
        self.api.close()
        self.assertEqual(waiting.result(timeout=2)[0], 503)
        self.qt.processEvents()
        self.assertFalse(self.calls)
        self.assertEqual(self.read(), second)
        other.close()
        self.assertFalse((self.directory / "api.json").exists())
        self.assertFalse(list(self.directory.glob("api-*-*.json")))

    def test_stale_records_are_reclaimed(self):
        self.api.close()
        orphan = self.directory / "api-1234-5000.json"
        orphan.write_text(json.dumps({"pid": 1234, "url": "http://127.0.0.1:5000", "token": "old"}))
        (self.directory / "api.json").write_bytes(orphan.read_bytes())
        info = self.api.start()
        self.assertFalse(orphan.exists())
        self.assertEqual(info, self.read())


if __name__ == "__main__":
    unittest.main()
