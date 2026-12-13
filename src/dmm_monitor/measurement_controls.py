"""Model-aware choices and configuration changes for the instrument card selectors."""

from dmm_monitor.instruments import (
    AC_BANDS,
    FREQUENCY_GATES,
    FUNCTIONS,
    MODELS,
    normalize_function,
    supports_autozero,
    temperature_sensors,
)
from dmm_monitor.measurement_preferences import autozero_forced_off
from dmm_monitor.readout import group_digits, range_display_unit

_FUNCTIONS = {
    "VOLT:DC": "DC V",
    "VOLT:AC": "AC V",
    "RES": "Ω 2W",
    "FRES": "Ω 4W",
    "CONT": "Continuity",
    "DIOD": "Diode",
    "FREQ": "Frequency",
    "PER": "Period",
    "TEMP:TC": "Thermocouple",
    "TEMP:RTD": "RTD",
    "TEMP:NTC": "Thermistor",
    "CURR:DC": "DC A",
    "CURR:AC": "AC A",
    "CAP": "Capacitance",
}
_SENSORS = {"TEMP:TC": "TC", "TEMP:RTD": "PT", "TEMP:NTC": "NTC"}
_AC = ("VOLT:AC", "CURR:AC")
_GATE = ("FREQ", "PER")
_THRESHOLDS = (1, 5, 10, 50, 100)


def _function(config):
    name = normalize_function(config.get("function") or "VOLT:DC")
    return "VOLT:DC" if name == "DCV" else name


def _extra(config, field):
    return (config.get("extra") or {}).get(field, config.get(field))


def _function_choice(model, config):
    function = _function(config)
    if function == "TEMP":
        sensor = (_extra(config, "temperature_sensor") or "").removeprefix("4W ")
        return next(
            (kind for kind, prefix in _SENSORS.items() if sensor.startswith(prefix)),
            "TEMP:RTD" if model == "34410A" else "TEMP:TC",
        )
    return function


def _range_label(value, unit):
    divisor, suffix = range_display_unit(value, unit)
    return f"{group_digits(f'{value / divisor:g}')} {suffix}"


def _channels(config):
    if "channels" in config:
        return list(config["channels"] or ())
    return [config["channel"]] if config.get("channel") is not None else []


def _channel_label(channel, function, channels_by_function):
    if function == "FRES" and channels_by_function:
        # A 34901A uses pairs n/n+10; a 34902A uses n/n+8. The driver
        # enumerates all selectable sense pairs per installed slot.
        slot = channel // 100
        count = sum(ch // 100 == slot for ch in channels_by_function.get("FRES", ()))
        if count in (8, 10):
            return f"{channel} / {channel + count}"
    return str(channel)


def control_labels(function):
    return {
        "function": "Function",
        "channel": "Channel",
        "impedance": "Input impedance",
        "autozero": "Auto zero",
        "range": {"TEMP": "Sensor", "CONT": "Threshold"}.get(function, "Range"),
        "nplc": "Filter" if function in _AC else "Gate time" if function in _GATE else "Aperture",
    }


def _parameter(model, config, key):
    """Return config field, observed value and available (caption, value) choices."""
    function = _function(config)
    ranges = MODELS[model].ranges[function]
    if key == "range":
        if function == "TEMP":
            prefix = _SENSORS[_function_choice(model, config)]
            current = _extra(config, "temperature_sensor")
            sensors = [s for s in temperature_sensors(model) if s.removeprefix("4W ").startswith(prefix)]
            if model == "34410A" and current and current not in sensors and prefix == "PT":
                sensors.append(current)
            return "temperature_sensor", current, [(s, s) for s in sensors]
        if function == "CONT":
            return "threshold", config.get("threshold") or 10, [(f"{v} Ω", v) for v in _THRESHOLDS]
        unit = "V" if function in _GATE else FUNCTIONS[function].unit
        choices = [(_range_label(v, unit), v) for v in ranges]
        if ranges and not (model == "34970A" and function in _GATE):
            choices.insert(0, ("Auto", "AUTO"))
        actual = config.get("range_value")
        if actual is None and "aperture_seconds" in config and ranges:
            actual = "AUTO"
        return "range_value", actual, choices
    if key == "nplc":
        if function in _AC:
            return "ac_band", _extra(config, "ac_band"), [(f"{v} Hz", v) for v in AC_BANDS]
        if function in _GATE:
            return "gate", _extra(config, "gate"), [(f"{v:g} s", v) for v in FREQUENCY_GATES[model]]
        if FUNCTIONS[function].integration:
            choices = [
                (f"{v:g} PLC", v)
                for v in MODELS[model].nplc
                if not (model == "34970A" and function == "TEMP" and v in (0.1, 50))
            ]
            return "nplc", config.get("nplc"), choices
        return "nplc", config.get("nplc"), []
    if key == "impedance":
        opts = [("10 MΩ", False), ("AUTO", True)] if function == "VOLT:DC" else []
        return "high_impedance", config.get("high_impedance"), opts
    if key == "autozero":
        enabled = supports_autozero(model, function, _extra(config, "temperature_sensor"))
        plc = config.get("nplc")
        if autozero_forced_off(model, function, plc):
            enabled = False
        opts = [("Off", False), ("Once", "ONCE"), ("On", True)] if enabled else []
        return "autozero", config.get("autozero"), opts
    raise KeyError(key)


def control_options(model, config, channels_by_function, key):
    profile = MODELS[model]
    function = _function(config)
    title = control_labels(function)[key]
    if key == "channel":
        if not profile.has_channels:
            return title, []
        selected = _channels(config)
        options = selected if channels_by_function is None else channels_by_function.get(function, ())
        return title, [
            (_channel_label(ch, function, channels_by_function), ch, ch in selected) for ch in options
        ]
    if key == "function":
        current = _function_choice(model, config)
        entries = []
        for choice, label in _FUNCTIONS.items():
            native = "TEMP" if choice in _SENSORS else choice
            if choice in _SENSORS and not any(
                s.startswith(_SENSORS[choice]) for s in temperature_sensors(model)
            ):
                continue
            if native not in profile.ranges:
                continue
            if (
                profile.has_channels
                and channels_by_function is not None
                and native in channels_by_function
                and not channels_by_function[native]
            ):
                continue
            entries.append((label, choice, choice == current))
        return title, entries
    _, current, options = _parameter(model, config, key)
    return title, [(label, value, value == current) for label, value in options]


def change_setting(model, config, channels_by_function, key, value):
    """Return only fields accepted by Link.begin, keeping the input config intact."""
    _, choices = control_options(model, config, channels_by_function, key)
    if not any(choice == value for _, choice, _ in choices):
        raise ValueError(
            f"{model} does not support this setting for {control_labels(_function(config))[key]}."
        )
    profile = MODELS[model]
    original = _function(config)
    function = ("TEMP" if value in _SENSORS else value) if key == "function" else original
    channels_unset = "channels" not in config and config.get("channel") is None
    selected = _channels(config)
    if profile.has_channels:
        if channels_by_function is not None:
            available = channels_by_function.get(function, ())
            selected = [ch for ch in selected if ch in available]
            if not selected and (channels_unset or original != function):
                selected = list(available[:1])
        if key == "channel":
            selected = [value]
    else:
        selected = []
    result = {
        "function": function,
        "count": config.get("count") or 0,
        "record_csv": bool(config.get("record_csv", True)),
        "pause": config.get("pause") or 0,
        "range_value": None,
        "nplc": None,
        "autozero": None,
        "high_impedance": None,
        "threshold": None,
        "extra": {},
    }
    if not profile.has_channels or not channels_unset or channels_by_function is not None or key == "channel":
        result["channels"] = selected
    # Keep settings belonging to this function. When switching functions the
    # instrument can supply its own existing settings for the newly selected mode.
    if original == function:
        for field in ("range_value", "nplc", "autozero", "high_impedance", "threshold"):
            result[field] = config.get(field)
        if not profile.ranges[function] or result["range_value"] not in (*profile.ranges[function], "AUTO"):
            result["range_value"] = None
        if not FUNCTIONS[function].integration or result["nplc"] not in profile.nplc:
            result["nplc"] = None
        if model == "34970A" and function == "TEMP" and result["nplc"] in (0.1, 50):
            result["nplc"] = None
        if not supports_autozero(model, function):
            result["autozero"] = None
        if function != "VOLT:DC":
            result["high_impedance"] = None
        for field, modes in (("ac_band", _AC), ("gate", _GATE), ("temperature_sensor", ("TEMP",))):
            if function in modes and _extra(config, field) is not None:
                result["extra"][field] = _extra(config, field)
    if function == "CONT":
        result["threshold"] = result["threshold"] or 10
    if key == "function" and value in _SENSORS:
        sensor = _extra(config, "temperature_sensor")
        prefix = _SENSORS[value]
        if not (sensor or "").removeprefix("4W ").startswith(prefix):
            sensor = (
                "TC K"
                if value == "TEMP:TC"
                else next(s for s in temperature_sensors(model) if s.startswith(prefix))
            )
        result["extra"]["temperature_sensor"] = sensor
    elif key not in ("function", "channel"):
        field, _, _ = _parameter(model, config, key)
        target = result["extra"] if field in ("ac_band", "gate", "temperature_sensor") else result
        target[field] = value
        if field == "nplc" and autozero_forced_off(model, function, value):
            result["autozero"] = False
    if not supports_autozero(model, function, result["extra"].get("temperature_sensor")):
        result["autozero"] = None
    return result


def control_values(model, config, channels_by_function=None):
    function = _function(config)
    selected = _channels(config)
    channel_label = "—" if MODELS[model].has_channels else "Input"
    if selected:
        channel_label = _channel_label(selected[0], function, channels_by_function)
        if len(selected) > 1:
            channel_label += f" +{len(selected) - 1}"
    values = {"function": _FUNCTIONS.get(_function_choice(model, config), function), "channel": channel_label}
    for key in ("range", "nplc", "impedance", "autozero"):
        _, current, choices = _parameter(model, config, key)
        values[key] = next((label for label, choice in choices if choice == current), "—")
    if function == "TEMP" and config.get("nplc") is not None:
        values["nplc"] = f"{config['nplc']:g} PLC"
    if (
        model == "34410A"
        and function == "TEMP"
        and (_extra(config, "temperature_sensor") or "").startswith("4W ")
    ):
        values["autozero"] = "On"
    if model == "34970A":
        if autozero_forced_off(model, function, config.get("nplc")):
            values["autozero"] = "Off"
        elif function == "CONT":
            values["nplc"] = "0.02 PLC"
        elif function == "FRES":
            values["autozero"] = "On"
        elif function == "VOLT:AC":
            values["impedance"] = "1 MΩ"
    return values
