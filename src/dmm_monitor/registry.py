"""Ordered instrument registry and routing for the local acquisition API."""

import json
from uuid import uuid4

from PySide6.QtCore import QObject, Signal

from dmm_monitor.desktop_settings import desktop_settings
from dmm_monitor.device_engine import Engine
from dmm_monitor.device_profiles import (
    MAIN_DEVICE,
    DevicePreferences,
    connection_options,
    is_virtual_resource,
    load_connection,
    normalized_resource,
    resource_id,
    save_connection,
    serial_number,
    valid_id,
)
from dmm_monitor.local_api import ApiError
from dmm_monitor.monitor_api import _fields, dispatch_request


def _label(value):
    if not isinstance(value, str) or not value.isprintable() or len(value) > 120:
        raise ApiError(400, "Use a single-line instrument label of up to 120 characters.")
    return value.strip()


class EngineHub(QObject):
    """Single API owner, with one asynchronous acquisition worker per instrument."""

    shutdown_complete = Signal()

    def __init__(self, preferences=None, *, link_factory=None):
        super().__init__()
        self.preferences = preferences if preferences is not None else desktop_settings()
        self.link_factory = link_factory
        self.devices = {}
        self.labels = {}
        self.want_close = False
        self._shutdown_announced = False
        self._load_roster()

    def _remove_virtual_profiles(self, entries):
        """Discard obsolete software-only slots, keeping physical profiles and files intact."""
        removed = set()
        prefs = self.preferences
        for path in prefs.allKeys():
            if not path.endswith("link/resource") or not is_virtual_resource(prefs.value(path)):
                continue
            if path == "link/resource":
                # The primary profile shares its root with global preferences.
                prefs.remove("link")
                entries[MAIN_DEVICE] = ""
                removed.add(MAIN_DEVICE)
            else:
                parts = path.split("/")
                if len(parts) != 4 or parts[0] != "devices" or not valid_id(parts[1]):
                    continue
                key = parts[1]
                prefs.remove(f"devices/{key}")
                entries.pop(key, None)
                removed.add(key)
        for key in removed:
            prefs.remove(f"deviceColors/{key}")
        if prefs.value("selectedDevice", "") in removed:
            prefs.setValue("selectedDevice", next((k for k in entries if k != MAIN_DEVICE), MAIN_DEVICE))
        if prefs.contains("migration/demoNames03"):
            prefs.remove("migration/demoNames03")
        return bool(removed)

    def _load_roster(self):
        try:
            roster = json.loads(self.preferences.value("deviceRoster", "[]"))
        except (ValueError, TypeError, RecursionError):
            roster = []
        entries = {}
        if isinstance(roster, list):
            for entry in roster:
                if not isinstance(entry, dict) or not valid_id(entry.get("id")):
                    continue
                try:
                    label = _label(entry.get("label", ""))
                except ApiError:
                    label = ""
                entries.setdefault(entry["id"], label)
        changed = self._remove_virtual_profiles(entries)
        # Older rosters only stored secondary devices.
        if MAIN_DEVICE not in entries:
            self._create(MAIN_DEVICE, "")
        for key, label in entries.items():
            self._create(key, label)
        if changed:
            self._save_roster()

    def _create(self, device_id, label):
        profile = DevicePreferences(self.preferences, device_id)
        node = Engine(profile, link_factory=self.link_factory, hub=self, device_id=device_id)
        node.setParent(self)
        node.shutdown_complete.connect(self._device_closed)
        self.devices[device_id] = node
        self.labels[device_id] = label
        return node

    def _save_roster(self):
        roster = [{"id": key, "label": self.labels[key]} for key in self.devices]
        self.preferences.setValue("deviceRoster", json.dumps(roster, ensure_ascii=False))
        self.preferences.sync()

    def check_resource(self, device_id, resource):
        target = normalized_resource(resource)
        for key, node in self.devices.items():
            saved = node.preferences.value("link/resource", "")
            if key != device_id and isinstance(saved, str) and saved and normalized_resource(saved) == target:
                raise ApiError(409, f"This instrument resource belongs to {key}.")

    def identity_owner(self, model, identity, exclude=None):
        serial = serial_number(identity)
        if serial:
            for key, other in self.devices.items():
                if key != exclude and other.worker is not None and other.model == model:
                    identity = other.identity or other.saved_connection().get("identity", "")
                    if serial_number(identity) == serial:
                        return key
        return None

    def summary(self, key):
        node = self.devices[key]
        resource = node.preferences.value("link/resource", "") or None
        return {
            "id": key,
            "label": self.labels[key] or node.model,
            "model": node.model,
            "resource": resource,
            "phase": node.phase,
            "session_id": node.session.session_id,
            "total": len(node.session.samples),
        }

    def _add(self, data):
        _fields(data, ("id", "label", "resource", "model", "profile", "serial_settings", "identity"))
        selection = connection_options(data, require_resource=False)
        resource, model = selection["resource"], selection["model"]
        label = _label(data.get("label", ""))
        if resource:
            self.check_resource(None, resource)
        if "id" in data:
            key = data["id"]
        elif resource:
            # A saved device may have moved to another port. Its stable ID must
            # not prevent a new device from using the now available address.
            base = key = resource_id(resource)
            suffix = 2
            while key in self.devices:
                key = f"{base}-{suffix}"
                suffix += 1
        else:
            key = "dmm-" + uuid4().hex
        if not valid_id(key):
            raise ApiError(400, "Invalid instrument ID.")
        if key in self.devices:
            raise ApiError(409, f"Instrument {key} is already registered.")
        prefs = DevicePreferences(self.preferences, key)
        if resource and "profile" not in data and "serial_settings" not in data:
            previous = load_connection(prefs)
            if previous.get("model") == model and normalized_resource(
                previous["resource"]
            ) == normalized_resource(resource):
                selection = connection_options({**previous, **data}, require_resource=False)
        if owner := self.identity_owner(model, selection.get("identity", "")):
            raise ApiError(409, f"This instrument is already connected as {self.summary(owner)['label']}.")
        if prefs.value("recordCsv", None) is None:
            prefs.setValue("recordCsv", self.preferences.value("recordCsv", True, type=bool))
        if prefs.value("directory", None) is None and self.preferences.value("directory", None):
            prefs.setValue("directory", self.preferences.value("directory"))
        save_connection(prefs, selection)
        if model:
            prefs.setValue("measurement/lastModel", model)
        self._create(key, label)
        self._save_roster()
        return {"device": self.summary(key)}

    def _move(self, key, direction):
        if direction not in ("up", "down"):
            raise ApiError(400, "Direction must be 'up' or 'down'.")
        order = list(self.devices)
        index = order.index(key)
        target = index + (-1 if direction == "up" else 1)
        if not 0 <= target < len(order):
            raise ApiError(409, "The instrument is already at the edge of the list.")
        order[index], order[target] = order[target], order[index]
        self.devices = {device_id: self.devices[device_id] for device_id in order}

    def _edit(self, key, route, data):
        node = self.devices[key]
        if route in ("clear", "remove") and node.information_pending:
            raise ApiError(409, "Wait for the information read to finish.")
        if data.get("session_id") != node.session.session_id:
            raise ApiError(409, "Supply the current instrument session_id.")
        if route == "rename":
            _fields(data, ("session_id", "label"))
            self.labels[key] = _label(data.get("label"))
        elif route == "move":
            _fields(data, ("session_id", "direction"))
            self._move(key, data.get("direction"))
        elif route == "clear":
            _fields(data, ("session_id",))
            if key != MAIN_DEVICE or node.phase != "offline":
                raise ApiError(409, "Only the disconnected primary instrument can be cleared.")
            # Keep unqualified API routes valid and put the empty slot before the
            # visible rows, so it cannot interrupt a move between two devices.
            save_connection(node.preferences, {"model": node.model})
            node.preferences.setValue("lastFile", "")
            self._create(key, "")
            self.devices = {MAIN_DEVICE: self.devices[MAIN_DEVICE], **self.devices}
            node.deleteLater()
        else:
            _fields(data, ("session_id",))
            if key == MAIN_DEVICE or node.phase != "offline":
                raise ApiError(409, "Only a disconnected secondary instrument can be removed.")
            del self.devices[key], self.labels[key]
            node.deleteLater()
            self._save_roster()
            return {"removed": key}
        self._save_roster()
        return {"device": self.summary(key)}

    def dispatch(self, method, path, data):
        if method == "POST" and self.want_close:
            raise ApiError(409, "The application is closing.")
        if path == "/v1/devices" and method == "GET":
            _fields(data, ())
            return {"devices": [self.summary(key) for key in self.devices]}
        if path == "/v1/devices" and method == "POST":
            return self._add(data)
        parts = path.split("/")
        if len(parts) == 5 and parts[1:3] == ["v1", "devices"]:
            key, route = parts[3:]
            if key not in self.devices:
                raise ApiError(404, "Unknown instrument ID.")
            if method == "POST" and route in ("rename", "move", "clear", "remove"):
                return self._edit(key, route, data)
            path = "/v1/" + route
        else:
            key = MAIN_DEVICE
        if method == "POST" and path == "/v1/connect" and "label" in data:
            options = dict(data)
            label = _label(options.pop("label"))
            result = dispatch_request(self.devices[key], method, path, options)
            self.labels[key] = label
            self._save_roster()
            return result
        return dispatch_request(self.devices[key], method, path, data)

    def close(self):
        if self.want_close:
            return
        self.want_close = True
        for node in self.devices.values():
            node.close()

    def _device_closed(self):
        if (
            self.want_close
            and not self._shutdown_announced
            and all(node.worker is None for node in self.devices.values())
        ):
            self._shutdown_announced = True
            self.shutdown_complete.emit()

    def finish_shutdown(self):
        self.want_close = True
        for node in self.devices.values():
            node.disconnect()
        for node in self.devices.values():
            node.finish_shutdown()
