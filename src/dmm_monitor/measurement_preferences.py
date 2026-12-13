"""Remember acquisition requests separately from instrument and archive readbacks."""

import json

from dmm_monitor.instruments import (
    AC_BANDS,
    FREQUENCY_GATES,
    FUNCTIONS,
    MODELS,
    InstrumentError,
    _bench_probe,
    normalize_function,
    supports_autozero,
    temperature_sensors,
)


def _function(model, name):
    if not isinstance(name, str):
        return None
    name = normalize_function(name)
    if name == "DCV":
        name = "VOLT:DC"
    return name if name in MODELS[model].ranges else None


def _choice(value, choices):
    # bool is an int in Python, but it is never a range, integration time or channel.
    return value if type(value) in (int, float, str) and value in choices else None


def _probe(model, value):
    if not isinstance(value, str):
        return None
    if model == "34410A":
        try:
            _bench_probe(value)
        except InstrumentError:
            return None
        return value
    return value if value in temperature_sensors(model) else None


def _channel_list(function, values):
    if not isinstance(values, (tuple, list)):
        return []
    # 34901A current inputs are 21/22; the 34908A has up to 40 mux channels.
    inputs = (21, 22) if function.startswith("CURR:") else range(1, 11 if function == "FRES" else 41)
    return list(
        dict.fromkeys(ch for ch in values if type(ch) is int and 1 <= ch // 100 <= 3 and ch % 100 in inputs)
    )


def autozero_forced_off(model, function, nplc):
    """Keep rapid 34970A scan settings consistent across the panel, dialog and API."""
    return (
        model == "34970A"
        and function != "TEMP"
        and supports_autozero(model, function)
        and nplc is not None
        and nplc < 1
    )


def _request(model, function, source, ports, *, readback=False):
    profile = MODELS[model]
    ranges = profile.ranges[function]
    auto_range = ranges and not (profile.has_channels and function in ("FREQ", "PER"))
    allowed = (*ranges, "AUTO") if auto_range else ranges
    selected_range = source.get("range_value")
    if selected_range is None and auto_range and readback and "aperture_seconds" in source:
        # settings() returns None for a range in AUTO. A user request uses "AUTO"
        # for autorange and None for "Use instrument setting".
        selected_range = "AUTO"
    nplc = _choice(source.get("nplc"), profile.nplc) if FUNCTIONS[function].integration else None
    if model == "34970A" and function == "TEMP" and nplc in (0.1, 50):
        nplc = None
    extra = source.get("extra")
    fields = extra if isinstance(extra, dict) else source
    if function == "TEMP":
        settings = {"temperature_sensor": _probe(model, fields.get("temperature_sensor"))}
    elif function in ("VOLT:AC", "CURR:AC"):
        settings = {"ac_band": _choice(fields.get("ac_band"), AC_BANDS)}
    elif function in ("FREQ", "PER"):
        settings = {"gate": _choice(fields.get("gate"), FREQUENCY_GATES[model])}
    else:
        settings = {}
    az = source.get("autozero")
    if (type(az) is not bool and az != "ONCE") or not supports_autozero(
        model, function, settings.get("temperature_sensor")
    ):
        az = None
    if az is not None and autozero_forced_off(model, function, nplc):
        az = False
    impedance = source.get("high_impedance")
    result = {
        "function": function,
        "range_value": _choice(selected_range, allowed),
        "nplc": nplc,
        "autozero": az,
        "high_impedance": impedance if function == "VOLT:DC" and type(impedance) is bool else None,
        "threshold": _choice(source.get("threshold"), (1, 5, 10, 50, 100)) if function == "CONT" else None,
        "extra": {name: value for name, value in settings.items() if value is not None},
    }
    if profile.has_channels:
        requested = source.get("channels")
        if requested is None and source.get("channel") is not None:
            requested = [source["channel"]]
        if requested is not None or ports is not None:
            available = ports.get(function, ()) if ports is not None else None
            if requested is None:
                # The first available channel is an initial dialog choice only.
                requested = available[:1]
            result["channels"] = [
                ch for ch in _channel_list(function, requested) if available is None or ch in available
            ]
    else:
        result["channels"] = []
    return result


class MeasurementPreferences:
    def __init__(self, settings):
        self.settings = settings

    def last_model(self):
        for key in ("measurement/lastModel", "link/model"):
            model = self.settings.value(key)
            if isinstance(model, str) and model in MODELS:
                return model
        return None

    def set_last_model(self, model, ports=None):
        if model not in MODELS:
            return
        self.settings.setValue("measurement/lastModel", model)
        if MODELS[model].has_channels and isinstance(ports, dict):
            mapping = {
                function: _channel_list(function, ports.get(function)) for function in MODELS[model].ranges
            }
            self.settings.setValue(f"measurement/{model}/channelMap", json.dumps(mapping))
        self.settings.sync()

    def _read_json(self, key):
        stored = self.settings.value(key)
        if isinstance(stored, str):
            try:
                parsed = json.loads(stored)
            except ValueError:
                return None
            if isinstance(parsed, dict):
                return parsed
        return None

    def known_ports(self, model):
        if model not in MODELS or not MODELS[model].has_channels:
            return None
        mapping = self._read_json(f"measurement/{model}/channelMap")
        if mapping is None:
            return None
        return {function: _channel_list(function, mapping.get(function)) for function in MODELS[model].ranges}

    def restore(self, model, current=None, ports=None, *, function=None):
        """Return a draft. None for ports means the installed modules are unknown."""
        current = current or {}
        observed = _function(model, current.get("function"))
        selected = (
            function if function is not None else self.settings.value(f"measurement/{model}/lastFunction")
        )
        selected = _function(model, selected) or observed or "VOLT:DC"
        saved = self._read_json(f"measurement/{model}/{selected}")
        source = saved if saved is not None else (current if observed == selected else {})
        config = _request(model, selected, source, ports, readback=saved is None)
        for name, cast, maximum in (("count", int, 1_000_000_000), ("pause", float, 3600)):
            raw = self.settings.value(f"measurement/{name}", current.get(name, 0))
            try:
                value = cast(raw) if type(raw) in (str, int, float) else 0
                valid = 0 <= value <= maximum and (cast is float or type(raw) is not float or raw == value)
            except (TypeError, ValueError, OverflowError):
                valid = False
            config[name] = value if valid else 0
        config["record_csv"] = self.settings.value("recordCsv", current.get("record_csv", True), type=bool)
        return config

    def remember(self, model, config, ports=None):
        """Persist a confirmed draft or an accepted run, never an opened archive."""
        function = _function(model, config.get("function"))
        if function is None:
            return
        request = _request(model, function, config, ports)
        self.settings.setValue(f"measurement/{model}/{function}", json.dumps(request, allow_nan=False))
        self.settings.setValue(f"measurement/{model}/lastFunction", function)
        count, pause = config.get("count"), config.get("pause")
        if type(count) is int and 0 <= count <= 1_000_000_000:
            self.settings.setValue("measurement/count", count)
        if type(pause) in (int, float) and 0 <= pause <= 3600:
            self.settings.setValue("measurement/pause", pause)
        if type(config.get("record_csv")) is bool:
            self.settings.setValue("recordCsv", config["record_csv"])
        self.set_last_model(model, ports)
