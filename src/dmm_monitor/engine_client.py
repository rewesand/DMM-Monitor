"""Client for the DMM Monitor desktop API. This module has no Qt or VISA dependency."""

import http.client
import json
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from dmm_monitor import api_directory


class EngineClientError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def device_route(device_id, path):
    """Keep the original API routes attached to the original instrument."""
    if not isinstance(device_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", device_id):
        raise ValueError("Invalid instrument ID.")
    if device_id == "main" or path == "/v1/devices" or path.startswith("/v1/devices/"):
        return path
    if not path.startswith("/v1/"):
        raise ValueError("Invalid API path.")
    return f"/v1/devices/{device_id}/{path[4:]}"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A redirect must never forward the local bearer credential.
        return None


class EngineClient:
    def __init__(self, url, token, pid):
        address = (
            re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})", url) if isinstance(url, str) else None
        )
        if not address or int(address[1]) > 65535:
            raise ValueError("Invalid engine loopback address.")
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", token):
            raise ValueError("Invalid engine credential.")
        if type(pid) is not int or pid <= 0:
            raise ValueError("Invalid engine process ID.")
        self.url = url
        self.pid = pid
        self._token = token
        self._http = build_opener(ProxyHandler({}), _NoRedirect())

    @classmethod
    def discover(cls, directory=None):
        """Find the desktop instance and verify that it accepts its credential."""
        if directory is None:
            directory = api_directory()
        try:
            record = json.loads((Path(directory) / "api.json").read_text(encoding="utf-8"))
            if not isinstance(record, dict):
                return None
            client = cls(record.get("url"), record.get("token"), record.get("pid"))
            client.request("GET", "/v1/status")
        except (OSError, ValueError, RecursionError, EngineClientError):
            return None
        return client

    def request(self, method, path, data=None):
        """Return a JSON object; data supplies query fields for GET and a JSON object for POST."""
        if method not in ("GET", "POST") or (data is not None and not isinstance(data, dict)):
            raise EngineClientError(400, "Invalid engine request method or parameters.")
        if not isinstance(path, str) or not path.startswith("/v1/") or "#" in path or not path.isascii():
            raise EngineClientError(400, "Invalid engine API path.")
        headers = {"Accept": "application/json", "Authorization": "Bearer " + self._token}
        body = None
        try:
            if method == "POST":
                headers["Content-Type"] = "application/json"
                body = json.dumps(data or {}, allow_nan=False).encode("utf-8")
            elif data:
                path += ("&" if urlsplit(path).query else "?") + urlencode(data)
            req = Request(self.url + path, data=body, headers=headers, method=method)
            with self._http.open(req, timeout=2.0) as response:
                payload = response.read()
        except HTTPError as exc:
            message = f"Engine request failed (HTTP {exc.code})."
            with exc:
                try:
                    info = json.loads(exc.read())
                    if isinstance(info, dict) and isinstance(info.get("error"), str):
                        message = info["error"].replace(self._token, "[redacted]")
                except (ValueError, RecursionError, OSError, http.client.HTTPException):
                    pass
            raise EngineClientError(exc.code, message) from None
        except (URLError, OSError, http.client.HTTPException):
            raise EngineClientError(503, "The measurement engine is unavailable.") from None
        except (ValueError, TypeError, RecursionError):
            raise EngineClientError(400, "Invalid engine request parameters.") from None
        try:
            result = json.loads(payload)
        except (ValueError, RecursionError):
            result = None
        if not isinstance(result, dict):
            raise EngineClientError(502, "The measurement engine returned an invalid response.")
        return result
