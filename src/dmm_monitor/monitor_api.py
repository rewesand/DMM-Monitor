"""Local automation of the same acquisition and session used by the desktop UI."""

from dataclasses import asdict
from datetime import datetime

from dmm_monitor.device_profiles import connection_options, normalized_resource
from dmm_monitor.instruments import FUNCTIONS, MODELS
from dmm_monitor.local_api import ApiError
from dmm_monitor.measurement_controls import change_setting
from dmm_monitor.measurement_preferences import _request, autozero_forced_off


def _fields(data, allowed):
    unknown = data.keys() - set(allowed)
    if unknown:
        raise ApiError(400, "Unknown field: " + ", ".join(sorted(unknown)))


def _status(window):
    session = window.session
    active = window.is_live_series and not window.awaiting_new_series
    key = window.visible_series
    result = {
        "version": 1,
        "phase": window.phase,
        "identity": window.identity if window.link else None,
        "model": window.model,
        "resource": window.selection.get("resource") if window.link else None,
        "config": dict(window.current),
        "actual": window.actual if active else {},
        "pending_config": window.pending_config,
        "session_config": window.config if active else {},
        "session_id": session.session_id,
        "total": len(session.samples),
        "series": key._asdict() if key else None,
        "stats": asdict(session.stats(key)) if key else None,
        "held": window.held,
        "pause_requested": bool(window.link and window.link.pause_requested.is_set()),
        "ports": window.ports,
        "is_live_series": window.is_live_series,
        "awaiting_new_series": window.awaiting_new_series,
        "last_error": window.last_link_error,
        "csv_path": str(window.source) if window.source else None,
    }
    if getattr(window, "hub", None) is not None:
        saved = window.saved_connection()
        if saved.get("serial_settings") is not None:
            saved["serial_settings"] = asdict(saved["serial_settings"])
        result.update(multi_device=True, device_id=window.device_id, saved_connection=saved)
    if session.metadata.get("timestamp_source") == "read_batch_estimated":
        for field in ("timestamp_source", "batch_size", "trigger_delay_s"):
            result[field] = session.metadata.get(field)
    return result


def _index(data, name, default, upper):
    value = data.get(name, str(default))
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal() or len(value) > 16:
        raise ApiError(400, f"Invalid {name}.")
    value = int(value)
    if value > upper or (name == "limit" and value == 0):
        raise ApiError(400, f"{name} is outside the supported range.")
    return value


def _readings(window, data):
    _fields(data, ("session_id", "offset", "limit"))
    session = window.session
    if data.get("session_id") != session.session_id:
        raise ApiError(409, "Supply the current session_id from /v1/status.")
    total = len(session.samples)
    offset = _index(data, "offset", 0, total)
    limit = _index(data, "limit", 256, 4096)
    rows = []
    for index, sample in enumerate(session.samples[offset : offset + limit], offset):
        stamp = sample.timestamp
        rows.append(
            {
                "index": index,
                "time_s": sample.time_seconds,
                "timestamp": stamp.isoformat() if isinstance(stamp, datetime) else stamp,
                "value": sample.value if not sample.overload else None,
                "overload": sample.overload,
                "unit": sample.unit,
                "function": sample.mode,
                "channel": sample.channel,
                "model": sample.model,
                "range_label": sample.range_label,
                "nplc": sample.nplc,
                "autozero": sample.autozero,
                "instrument_time": sample.instrument_time,
                "elapsed_s": sample.elapsed_s,
                "scan_epoch_s": sample.scan_epoch_s,
                "auto_rearm": sample.auto_rearm,
                "overload_latched": sample.overload_latched,
            }
        )
    return {
        "session_id": session.session_id,
        "offset": offset,
        "next_offset": offset + len(rows),
        "total": total,
        "readings": rows,
    }


def _check_expected(window, data):
    if "expected" not in data:
        return
    expected = data["expected"]
    if (
        not isinstance(expected, dict)
        or set(expected) != {"model", "config"}
        or not isinstance(expected["config"], dict)
        or not isinstance(expected["model"], str)
    ):
        raise ApiError(400, "Invalid expected configuration.")
    if expected["model"] != window.model or expected["config"] != window.current:
        raise ApiError(409, "Settings changed while you were editing. Reopen the settings and try again.")


def _connect(window, data):
    _fields(data, ("resource", "model", "profile", "serial_settings", "session_id", "identity"))
    if window.phase != "offline":
        raise ApiError(409, "The instrument is already connecting or connected.")
    if "session_id" in data and data["session_id"] != window.session.session_id:
        raise ApiError(409, "The instrument has changed. Refresh its session before connecting.")
    saved = window.saved_connection()
    if (
        "resource" in data
        and isinstance(data["resource"], str)
        and normalized_resource(data["resource"]) != normalized_resource(saved.get("resource", ""))
    ):
        saved.pop("identity", None)
    if "model" in data and data["model"] != saved.get("model"):
        saved.pop("identity", None)
        saved.pop("profile", None)
        saved.pop("serial_settings", None)
    if "profile" in data:
        # A newly selected profile supersedes the last port's explicit overrides.
        saved.pop("serial_settings", None)
    if "resource" not in data and not saved.get("resource"):
        raise ApiError(409, "Select and connect an instrument in the desktop app first.")
    window.connect_selection(connection_options({**saved, **data}))


def _settings(window, data):
    _fields(data, ("session_id", "model", "config", "expected"))
    if window.phase not in ("offline", "ready", "running"):
        raise ApiError(409, "Wait until the instrument is ready.")
    _check_expected(window, data)
    model = data.get("model", window.model)
    if not isinstance(model, str) or model not in MODELS or (window.link and model != window.model):
        raise ApiError(400, "Invalid instrument model.")
    config = data.get("config")
    if (
        not isinstance(config, dict)
        or not isinstance(config.get("function"), str)
        or config["function"] not in MODELS[model].ranges
    ):
        raise ApiError(400, "Invalid measurement function.")
    ports = window.ports if model == window.model else window.measurements.known_ports(model)
    draft = _request(model, config["function"], config, ports)
    _fields(config, {*draft, "channels", "count", "pause", "record_csv"})
    for name in ("extra", "channels", "range_value", "nplc", "high_impedance", "threshold", "autozero"):
        if name in config and config[name] != draft.get(name):
            raise ApiError(400, f"Unsupported {name} for this mode.")
    count, pause, record = config.get("count", 0), config.get("pause", 0), config.get("record_csv", False)
    if (
        type(count) is not int
        or not 0 <= count <= 1_000_000_000
        or type(pause) not in (float, int)
        or not 0 <= pause <= 3600
        or type(record) is not bool
    ):
        raise ApiError(400, "Invalid recording settings.")
    if window.link and MODELS[model].has_channels and not draft.get("channels"):
        raise ApiError(400, "A valid channel is required.")
    window.apply_configuration({**draft, "count": count, "pause": pause, "record_csv": record}, model=model)


def _measure(window, data):
    # Apply the same model-specific value/compatibility checks as the softkeys.
    _fields(
        data,
        (
            "session_id",
            "expected",
            "range_value",
            "nplc",
            "autozero",
            "high_impedance",
            "count",
            "pause",
            "record_csv",
        ),
    )
    _check_expected(window, data)
    model, config, ports = window.model, dict(window.current), window.ports
    for field, tile in (
        ("range_value", "range"),
        ("nplc", "nplc"),
        ("high_impedance", "impedance"),
        ("autozero", "autozero"),
    ):
        if field not in data:
            continue
        value = data[field]
        if field == "autozero":
            valid = isinstance(value, bool) or value == "ONCE"
        elif field == "high_impedance":
            valid = isinstance(value, bool)
        else:
            valid = (type(value) in (float, int) and 0 < value < 1e15) or (
                field == "range_value" and value == "AUTO"
            )
        if not valid:
            raise ApiError(400, f"Invalid {field}.")
        if (
            field == "autozero"
            and value is False
            and autozero_forced_off(model, config["function"], config.get("nplc"))
        ):
            # The panel has no selectable options for a fixed setting.
            config["autozero"] = False
            continue
        if (field == "nplc" and not FUNCTIONS[config["function"]].integration) or (
            field == "range_value" and not MODELS[model].ranges[config["function"]]
        ):
            raise ApiError(400, f"{field} is unavailable for this function.")
        try:
            config = change_setting(model, config, ports, tile, value)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from exc
    if "count" in data and not (type(data["count"]) is int and 0 <= data["count"] <= 1_000_000_000):
        raise ApiError(400, "Invalid count.")
    if "pause" in data and not (type(data["pause"]) in (int, float) and 0 <= data["pause"] <= 3600):
        raise ApiError(400, "Invalid pause.")
    if "record_csv" in data and type(data["record_csv"]) is not bool:
        raise ApiError(400, "record_csv must be a boolean.")
    config.update({k: data[k] for k in ("count", "pause", "record_csv") if k in data})
    if MODELS[model].has_channels and not config.get("channels"):
        raise ApiError(409, "Select a channel in the desktop app first.")
    window.apply_configuration(config)


def dispatch_request(window, method, path, data):
    if method == "GET" and path == "/v1/status":
        _fields(data, ())
        return _status(window)
    if method == "GET" and path == "/v1/readings":
        return _readings(window, data)
    if method != "POST" or path not in (
        "/v1/connect",
        "/v1/measure",
        "/v1/settings",
        "/v1/hold",
        "/v1/stop",
        "/v1/disconnect",
    ):
        raise ApiError(404, "Unknown endpoint.")
    if window.want_close:
        raise ApiError(409, "The application is closing.")
    if path == "/v1/connect":
        _connect(window, data)
    else:
        if data.get("session_id") != window.session.session_id:
            raise ApiError(409, "Supply the current session_id from /v1/status.")
        if path == "/v1/hold":
            _fields(data, ("session_id", "enabled"))
            if window.phase != "running" or type(data.get("enabled")) is not bool:
                raise ApiError(409, "Supply enabled while the instrument is running.")
            window.hold(data["enabled"])
        elif path == "/v1/settings":
            _settings(window, data)
        elif path == "/v1/measure":
            if window.phase not in ("ready", "running"):
                raise ApiError(409, "The instrument is not ready to start a series.")
            _measure(window, data)
        else:
            _fields(data, ("session_id",))
            if path == "/v1/stop" and (
                window.phase in ("starting", "running")
                or (window.phase == "stopping" and window.pending_config is not None)
            ):
                window.stop()
            elif (
                path == "/v1/disconnect" and window.link and window.phase not in ("disconnecting", "testing")
            ):
                window.disconnect()
            else:
                raise ApiError(409, "The instrument is not in the required state.")
    return _status(window)
