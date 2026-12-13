"""Authenticated loopback HTTP transport for the desktop application's Qt thread."""

import json
import os
import re
import secrets
import socket
import tempfile
import threading
import time
from concurrent.futures import CancelledError, Future
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from PySide6.QtCore import QLockFile, QObject, Qt, QTimer, Signal, Slot

from dmm_monitor import api_directory


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _read_record(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_record(path, data):
    # mkstemp uses mode 0600 on POSIX. On Windows the LocalAppData directory
    # supplies the current user's ACL. Readers never see a partially written token.
    fd, filename = tempfile.mkstemp(dir=path.parent, prefix=".dmm-api-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        os.replace(filename, path)
    finally:
        Path(filename).unlink(missing_ok=True)


def _lock_file(path):
    lock = QLockFile(str(path))
    # Live monitors may hold their lease for days. QLockFile still detects a
    # lock left by a dead process when time-based expiry is disabled.
    lock.setStaleLockTime(0)
    return lock


class _Discovery:
    def __init__(self, directory, info, port):
        self.directory = directory
        self.info = info
        self.record = directory / f"api-{os.getpid()}-{port}.json"
        self.lease = _lock_file(self.record.with_suffix(".lock"))

    def update(self, action=None):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        mutex = _lock_file(self.directory / "api-registry.lock")
        if not mutex.tryLock(1000 if action else 0):
            if action:
                raise OSError("The local API discovery directory is busy.")
            return
        try:
            if action == "join":
                if not self.lease.tryLock(0):
                    raise OSError("The local API instance could not register.")
                _write_record(self.record, self.info)
            elif action == "leave" and self.lease.isLocked():
                self.record.unlink(missing_ok=True)
                self.lease.unlock()
            self._elect()
        finally:
            mutex.unlock()

    def _elect(self):
        canonical = self.directory / "api.json"
        previous = _read_record(canonical)
        active = []
        for path in sorted(self.directory.glob("api-*-*.json")):
            if not re.fullmatch(r"api-[0-9]+-[0-9]+\.json", path.name):
                continue
            # A crashed process leaves its record, but no live lease.
            if path != self.record or not self.lease.isLocked():
                probe = _lock_file(path.with_suffix(".lock"))
                if probe.tryLock(0):
                    probe.unlock()
                    path.unlink(missing_ok=True)
                    continue
                if probe.error() != QLockFile.LockError.LockFailedError:
                    continue
            data = _read_record(path)
            if data:
                active.append(data)
        if not active:
            canonical.unlink(missing_ok=True)
        elif previous not in active:
            _write_record(canonical, active[0])


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False

    def __init__(self, owner):
        self.owner = owner
        self.token = secrets.token_urlsafe(32)
        self.slots = threading.BoundedSemaphore(16)
        super().__init__(("127.0.0.1", 0), _Handler)
        self.host_header = f"127.0.0.1:{self.server_port}"

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(5)
        return sock, address

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # A local client can disconnect before its response is delivered.
        pass


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _check_access(self):
        if self.headers.get_all("Host") != [self.server.host_header]:
            raise ApiError(403, "Use the advertised loopback address.")
        if "Origin" in self.headers or "Sec-Fetch-Site" in self.headers:
            raise ApiError(403, "Browser requests are disabled.")
        authorization = self.headers.get_all("Authorization", [])
        expected = ("Bearer " + self.server.token).encode("ascii")
        if len(authorization) != 1 or not secrets.compare_digest(
            authorization[0].encode("latin-1"), expected
        ):
            raise ApiError(401, "A valid bearer token is required.")

    def _request_data(self):
        parsed = urlsplit(self.path)
        if (
            parsed.scheme
            or parsed.netloc
            or parsed.fragment
            or not re.fullmatch(r"/v1/[a-zA-Z0-9_/-]+", parsed.path)
        ):
            raise ApiError(404, "Unknown API path.")
        if "Transfer-Encoding" in self.headers:
            raise ApiError(400, "Transfer encoding is unsupported.")
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) > 1 or (lengths and not re.fullmatch(r"[0-9]{1,10}", lengths[0])):
            raise ApiError(400, "Invalid content length.")
        size = int(lengths[0]) if lengths else 0
        if size > 65536:
            raise ApiError(413, "Request body exceeds 64 KiB.")
        if self.command == "GET":
            if size:
                raise ApiError(400, "GET requests cannot include a body.")
            fields = parse_qsl(
                parsed.query,
                keep_blank_values=True,
                strict_parsing=True,
                encoding="utf-8",
                errors="strict",
                max_num_fields=100,
            )
            data = dict(fields)
            if len(data) != len(fields):
                raise ApiError(400, "Repeated query parameters are unsupported.")
        else:
            if parsed.query:
                raise ApiError(400, "Supply POST parameters in the JSON body.")
            data = {}
            if size:
                if self.headers.get_content_type() != "application/json":
                    raise ApiError(415, "Use application/json.")
                raw = self.rfile.read(size)
                if len(raw) != size:
                    raise ApiError(400, "Incomplete request body.")
                data = json.loads(raw.decode("utf-8"), parse_constant=self._invalid_number)
                if not isinstance(data, dict):
                    raise ApiError(400, "The JSON body must be an object.")
        return parsed.path, data

    @staticmethod
    def _invalid_number(value):
        raise ValueError("Invalid JSON number.")

    def _handle(self):
        try:
            self._check_access()
            path, data = self._request_data()
            status, result = self.server.owner._submit(self.server, self.command, path, data)
            try:
                payload = json.dumps(result, allow_nan=False, separators=(",", ":")).encode("utf-8")
            except (TypeError, ValueError, RecursionError):
                raise ApiError(500, "The application returned an invalid response.") from None
        except ApiError as exc:
            status, payload = exc.status, json.dumps({"error": str(exc)}).encode("utf-8")
        except (ValueError, RecursionError):
            status, payload = 400, b'{"error":"Invalid request parameters or JSON."}'
        except TimeoutError:
            status, payload = 408, b'{"error":"Timed out reading the request."}'
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        self.end_headers()
        self.wfile.write(payload)

    do_GET = _handle
    do_POST = _handle


class LocalApi(QObject):
    """Create on the GUI thread. dispatch(method, '/v1/...', dict) returns a dict."""

    _queued = Signal(object)

    def __init__(self, dispatch, parent=None, *, directory=None, timeout=5.0):
        super().__init__(parent)
        if timeout <= 0:
            raise ValueError("The API timeout must be positive.")
        self.directory = api_directory() if directory is None else Path(directory)
        self._dispatch = dispatch
        self._timeout = timeout
        self._server = None
        self._discovery = None
        self._lock = threading.Lock()
        self._pending = set()
        self._queued.connect(self._execute, Qt.ConnectionType.QueuedConnection)
        self._refresh = QTimer(self)
        self._refresh.setInterval(3000)
        self._refresh.timeout.connect(self._refresh_directory)

    def start(self):
        if self._server is not None:
            return dict(self._discovery.info)
        server = _Server(self)
        info = {"url": f"http://{server.host_header}", "token": server.token, "pid": os.getpid()}
        self._discovery = _Discovery(self.directory, info, server.server_port)
        self._server = server
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, name="DMM local API", daemon=True
        )
        try:
            thread.start()
        except Exception:
            self._server = self._discovery = None
            server.server_close()
            raise
        try:
            self._discovery.update("join")
        except Exception:
            self.close()
            raise
        self._refresh.start()
        return dict(info)

    @Slot()
    def _refresh_directory(self):
        try:
            if self._discovery is not None:
                self._discovery.update()
        except OSError:
            # A concurrent reader or temporary filesystem failure can be retried.
            pass

    def _submit(self, server, method, path, data):
        future = Future()
        deadline = time.monotonic() + self._timeout
        with self._lock:
            if self._server is not server:
                raise ApiError(503, "The local API is closing.")
            self._pending.add(future)
            self._queued.emit((future, deadline, method, path, data))
        try:
            try:
                return 200, future.result(timeout=max(0, deadline - time.monotonic()))
            except TimeoutError:
                if future.cancel():
                    raise ApiError(504, "The GUI did not receive the request in time.")
                if future.done():
                    return 200, future.result()
                # The GUI has already claimed this operation. It is unsafe to
                # report cancellation or encourage the caller to repeat a write.
                return 202, {"status": "processing", "message": "Check application state before retrying."}
        except CancelledError:
            raise ApiError(503, "The local API is closing.") from None
        finally:
            with self._lock:
                self._pending.discard(future)

    @Slot(object)
    def _execute(self, task):
        future, deadline, method, path, data = task
        if not future.set_running_or_notify_cancel():
            return
        if time.monotonic() >= deadline:
            future.set_exception(ApiError(504, "The GUI did not receive the request in time."))
            return
        try:
            result = self._dispatch(method, path, data)
            if not isinstance(result, dict):
                raise TypeError("Invalid application response.")
        except ApiError as exc:
            future.set_exception(exc)
        except Exception:
            future.set_exception(ApiError(500, "The application could not complete the request."))
        else:
            future.set_result(result)

    @Slot()
    def close(self):
        self._refresh.stop()
        with self._lock:
            server, self._server = self._server, None
            for future in self._pending:
                future.cancel()
        if server is None:
            return
        try:
            self._discovery.update("leave")
        except OSError:
            # A surviving or subsequently launched monitor cleans stale records.
            pass
        finally:
            if self._discovery.lease.isLocked():
                self._discovery.lease.unlock()
            self._discovery = None
            server.shutdown()
            server.server_close()
