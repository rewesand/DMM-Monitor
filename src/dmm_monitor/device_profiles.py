"""Persistent instrument slot preferences and USB/VISA resource identities."""

import hashlib
import json
import re
from dataclasses import asdict

from dmm_monitor.capabilities import validate_serial_settings as _serial_settings
from dmm_monitor.instruments import MODELS, SERIAL_PROFILES, InstrumentError, _serial_port, parse_identity
from dmm_monitor.instruments import SerialSettings as SerialSettings
from dmm_monitor.local_api import ApiError

MAIN_DEVICE = "main"


class DevicePreferences:
    """Keep the original main profile at the root and isolate additional profiles."""

    def __init__(self, base, device_id):
        self.base = base
        self.prefix = "" if device_id == MAIN_DEVICE else f"devices/{device_id}/"

    def value(self, key, *args, **kwargs):
        return self.base.value(self.prefix + key, *args, **kwargs)

    def setValue(self, key, value):
        self.base.setValue(self.prefix + key, value)

    def sync(self):
        self.base.sync()


def is_virtual_resource(resource):
    """Recognize retired software-only addresses before they can reach VISA."""
    return isinstance(resource, str) and resource.partition("::")[0].strip().upper() == "DEMO"


def connection_options(data, *, require_resource=True):
    """Validate before reserving an address, changing preferences or starting a worker."""
    resource = data.get("resource", "")
    if not isinstance(resource, str) or not resource.isprintable():
        raise ApiError(400, "Invalid instrument address.")
    resource = resource.strip()
    if is_virtual_resource(resource):
        raise ApiError(400, "Select a physical instrument address.")
    if require_resource and not resource:
        raise ApiError(400, "Select an instrument resource.")
    model = data.get("model")
    if model == "":
        model = None
    if model is not None and (not isinstance(model, str) or model not in MODELS):
        raise ApiError(400, "Unknown instrument model.")
    profile = data.get("profile")
    if profile is not None and (not isinstance(profile, str) or not profile.isprintable()):
        raise ApiError(400, "Invalid connection profile.")
    if _serial_port(resource):
        if require_resource and (not model or not MODELS[model].serial_profile):
            raise ApiError(400, "Select 34401A or 34970A explicitly for a COM port.")
        if profile and profile not in SERIAL_PROFILES:
            raise ApiError(400, "Unknown serial profile.")
    serial = data.get("serial_settings")
    if serial is None:
        serial = SERIAL_PROFILES.get(profile)
    if serial is not None:
        try:
            serial = _serial_settings(serial)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from exc
    result = {"resource": resource, "model": model, "profile": profile, "serial_settings": serial}
    if "identity" in data:
        identity = data["identity"]
        if not isinstance(identity, str) or len(identity) > 1024:
            raise ApiError(400, "Invalid instrument identification.")
        try:
            _, detected, _, _ = parse_identity(identity)
        except InstrumentError as exc:
            raise ApiError(400, "Invalid instrument identification.") from exc
        if not resource or model != detected:
            raise ApiError(400, "The tested instrument does not match the selected model.")
        result["identity"] = identity
    return result


def serial_number(identity):
    """Treat placeholder serial numbers as unavailable, even across different ports."""
    fields = identity.split(",")
    value = fields[2].strip().upper() if len(fields) >= 3 else ""
    return "" if value in ("0", "NONE", "UNKNOWN", "N/A") else value


def load_connection(preferences):
    result = {k: preferences.value("link/" + k, "") for k in ("resource", "model", "profile")}
    if identity := preferences.value("link/identity", ""):
        result["identity"] = identity
    serial = preferences.value("link/serial", "")
    if serial:
        try:
            result["serial_settings"] = _serial_settings(json.loads(serial))
        except (TypeError, ValueError):
            pass
    return result


def save_connection(preferences, selection):
    for key in ("resource", "model", "profile", "identity"):
        preferences.setValue("link/" + key, selection.get(key) or "")
    serial = selection.get("serial_settings")
    preferences.setValue("link/serial", json.dumps(asdict(serial)) if serial else "")
    preferences.sync()


def normalized_resource(resource):
    resource = resource.strip().upper()
    port = _serial_port(resource)
    if port:
        return port
    fields = [part.strip() for part in resource.split("::")]
    if len(fields) > 1:
        if fields[0] in ("USB", "GPIB", "TCPIP", "VXI"):
            fields[0] += "0"
        if fields[0].startswith("USB") and len(fields) >= 4:
            for index in (1, 2):
                try:
                    fields[index] = str(int(fields[index], 16 if fields[index].startswith("0X") else 10))
                except ValueError:
                    pass
            if fields[4:] in ([], ["INSTR"]):
                fields[4:] = ["0", "INSTR"]
            elif len(fields) == 5 and fields[4].isdecimal():
                fields.append("INSTR")
        if fields[0].startswith("GPIB"):
            if len(fields) == 2:
                fields.append("INSTR")
            for index in range(1, min(len(fields), 3)):
                if fields[index].isascii() and fields[index].isdecimal():
                    fields[index] = fields[index].lstrip("0") or "0"
            if len(fields) == 3 and fields[2].isdecimal():
                fields.append("INSTR")
        if fields[0].startswith("TCPIP"):
            if fields[2:] in ([], ["INSTR"]):
                fields[2:] = ["INST0", "INSTR"]
            elif len(fields) == 3 and fields[2].startswith("INST"):
                fields.append("INSTR")
    return "::".join(fields)


def resource_id(resource):
    return "dmm-" + hashlib.sha256(normalized_resource(resource).encode()).hexdigest()[:20]


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", value) is not None
