"""Numeric readout for the Windows monitor and the 34410A upper display."""

import math
import re

DISPLAY_POSITIONS = 9
_PREFIXES = ((1e9, "G"), (1e6, "M"), (1e3, "k"), (1, ""), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n"))
_VOLTAGE_DECIMALS = {prefix + "V": 9 + round(math.log10(divisor)) for divisor, prefix in _PREFIXES}
_DISPLAY_NUMBER = re.compile(r"([+-]?)([0-9]+)(?:\.([0-9]*))?([eE][+-]?[0-9]+)?")
_RANGE_LABEL = re.compile(r"([+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)([^\s\d]*)")
_SI_FACTORS = {prefix: divisor for divisor, prefix in _PREFIXES}


def group_digits(text: str) -> str:
    """Space digit groups outwards from the decimal point, preserving precision."""
    match = _DISPLAY_NUMBER.fullmatch(text)
    if not match:
        return text
    sign, whole, fraction, exponent = match.groups()
    first = len(whole) % 3 or 3
    groups = [whole[:first]]
    groups.extend(whole[i : i + 3] for i in range(first, len(whole), 3))
    result = sign + " ".join(groups)
    if fraction is not None:
        result += "." + " ".join(fraction[i : i + 3] for i in range(0, len(fraction), 3))
    return result + (exponent or "")


def engineering(magnitude, unit):
    if unit not in {"V", "A", "Ω", "Hz", "s", "F"} or magnitude == 0:
        return 1, unit
    for divisor, prefix in _PREFIXES:
        if magnitude >= divisor or divisor == 1e-9:
            return divisor, prefix + unit


def range_display_unit(magnitude, unit):
    """Choose the measurement unit for a DMM's selected full-scale range."""
    if unit == "V":
        return (1e-3, "mV") if 0 < magnitude < 1 else (1, "V")
    if unit == "A":
        return engineering(max(magnitude, 1e-6), unit)
    if unit == "Ω":
        return engineering(max(magnitude, 1), unit)
    if unit == "F":
        return engineering(max(magnitude, 1e-9), unit)
    if unit == "s":
        return engineering(magnitude, unit)
    return 1, unit


def parse_range_limit(label, unit):
    """Read an SI range such as 0.1, 100 mV or 1.0E-07 F in base units."""
    compact = "".join(str(label).split()).replace(",", ".")
    match = _RANGE_LABEL.fullmatch(compact)
    if not match:
        return None
    number, suffix = match.groups()
    suffix = re.sub("ohms?$", "Ω", suffix, flags=re.IGNORECASE)
    suffix = suffix.replace("Ω", "Ω").replace("μ", "µ").replace("u", "µ")
    if suffix and (not unit or not suffix.endswith(unit)):
        return None
    prefix = suffix[: -len(unit)] if suffix else ""
    if prefix == "K":
        prefix = "k"
    factor = _SI_FACTORS.get(prefix)
    if factor is None:
        return None
    limit = float(number) * factor
    return limit if math.isfinite(limit) and limit > 0 else None


def voltage_display_quantum(unit):
    """Return one nanovolt in the given voltage unit."""
    decimals = _VOLTAGE_DECIMALS.get(unit)
    return 10.0**-decimals if decimals is not None else None


def temperature_decimals(model: str | None, unit: str) -> int | None:
    """Fixed temperature precision for readings, statistics and plot axes."""
    return 3 if model == "34970A" and unit in {"°C", "°F", "K"} else None


def temperature_bounds(low, high, decimals, divisions, *, zero=False):
    """Align the origin and each tick to whole increments of the display."""
    scale = 10**decimals
    # Leave room for 8% padding on both sides and rounding the origin to the grid.
    step = math.ceil(((high - low) * 1.16 * scale + 1) / divisions)
    width = divisions * step
    if zero and low == 0 < high:
        return 0.0, width / scale
    if zero and low < 0 == high:
        return -width / scale, 0.0
    origin = round(((low + high) * scale - width) / 2)
    return origin / scale, (origin + width) / scale


def format_display_number(
    value, unit, digits=DISPLAY_POSITIONS, *, positive_limit=False, precision_reference=None, model=None
):
    """Format for display only. A shared reference aligns voltage columns."""
    if value is None:
        return "—"
    places = temperature_decimals(model, unit)
    if places is not None and math.isfinite(value):
        if positive_limit and value > 0 and round(value, places) == 0:
            return f"<{10.0**-places:.{places}f}"
        return group_digits(f"{value:z.{places}f}")
    decimals = _VOLTAGE_DECIMALS.get(unit)
    if decimals is None or not math.isfinite(value):
        return group_digits(f"{value:.{digits}g}")
    if value == 0 and precision_reference is None:
        return "0"
    below_limit = positive_limit and 0 < value < 10.0**-decimals
    if below_limit:
        value = 10.0**-decimals
    magnitude = max(abs(value), abs(precision_reference or 0))
    places = min(decimals, digits - 1 - math.floor(math.log10(magnitude))) if magnitude else decimals
    factor = 10.0**places
    rounded = round(value * factor) / factor
    text = f"{rounded:.{max(0, places)}f}"
    if places > 0 and precision_reference is None:
        text = text.rstrip("0").rstrip(".")
    number = group_digits(text)
    return ("<" if below_limit else "") + number


def format_reading(value, positions=DISPLAY_POSITIONS, nominal_range=None):
    """Keep the decimal point fixed for a known range, including at zero."""
    if value is None or not math.isfinite(value):
        return "OL"
    magnitude = max(abs(value), nominal_range or 0)
    exponent = math.floor(math.log10(magnitude)) if magnitude else 0
    places = positions - exponent - 1
    if places < 0 or places > positions + 2:
        return group_digits(f"{value:.{positions - 1}E}")
    whole_width = max(exponent + 1, 1)
    whole, _, fraction = f"{abs(value):.{places}f}".partition(".")
    if len(whole) > whole_width and places > 0:
        # Rounding just below the next decade can add an integer digit.
        whole, _, fraction = f"{abs(value):.{places - 1}f}".partition(".")
    result = ("-" if value < 0 else "") + whole.zfill(whole_width)
    if fraction:
        result += "." + fraction
    return group_digits(result)


def measurement_readout(value, unit, nominal_range=None, *, model=None):
    """Return a grouped reading using the instrument range or an adaptive unit."""
    if temperature_decimals(model, unit) is not None:
        if value is None or not math.isfinite(value):
            return "OL", unit
        return format_display_number(value, unit, model=model), unit
    if unit == "Hz":
        return format_reading(value, nominal_range=1), unit
    if unit == "V" and nominal_range is None:
        # A tiny result on the lowest supported range still uses 100 mV full scale.
        nominal_range = 0.1 if abs(value or 0) <= 0.1 else max(1.0, abs(value))
    if unit in {"°C", "°F", "K"}:
        nominal_range = 1
    divisor, display_unit = range_display_unit(nominal_range or abs(value or 0), unit)
    scaled = None if value is None else value / divisor
    full_scale = nominal_range / divisor if nominal_range else None
    text = format_reading(scaled, nominal_range=full_scale)
    if text.startswith("-") and not text.strip("-0. "):
        text = text[1:]
    return text, display_unit


def format_upper_reading(value, unit, nominal_range=None):
    """Fit the nine-position measurement into the upper VFD's twelve cells."""
    if value is None or not math.isfinite(value):
        return "OL"
    minimum_range = {"A": 1e-4, "Ω": 100, "s": 1e-9, "F": 1e-9}.get(unit)
    if nominal_range is None and minimum_range is not None:
        nominal_range = max(minimum_range, abs(value))
    if unit == "V" and (nominal_range or abs(value)) < 1:
        # The 100 mV range gets nine digits without a non-significant integer zero.
        full_scale = max(0.1, nominal_range or abs(value))
        reading = format_reading(value * 1000, nominal_range=full_scale * 1000)
        suffix = "mV"
    elif unit == "V":
        reading, suffix = format_reading(value, nominal_range=nominal_range), unit
    else:
        reading, suffix = measurement_readout(value, unit, nominal_range)
    suffix = suffix.replace("µ", "u").replace("Ω", "R").replace("°", "")
    # A comma or decimal point shares the preceding cell. A blank takes a cell.
    reading = reading.replace(" ", ",")
    cells = len(reading.replace(",", "").replace(".", "")) + len(suffix)
    gap = " " if cells < 12 else ""
    return reading + gap + suffix
