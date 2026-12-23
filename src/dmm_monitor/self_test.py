"""Full self-tests, run only by the confirmed meter's idle acquisition worker."""

from dataclasses import dataclass

from dmm_monitor.instruments import InstrumentError, parse_identity


@dataclass(frozen=True)
class TestProfile:
    timeout: int
    busy_mask: int
    warning: str
    failure: str


# 34410A User's Guide, Self-Test and Factory Reset; 34401A User's Guide,
# Self-Test; 34970A/34972A Command Reference, *TST? and DATA:POINts?.
PROFILES = {
    "34410A": TestProfile(
        45,
        1 | 16 | 32,
        "Remove all leads from the front and rear inputs. The meter resets its operating "
        "settings and clears its internal readings after the test.",
        "Check the front panel for a test code and consult the 34410A Service Guide.",
    ),
    "34401A": TestProfile(
        45,
        0,
        "Remove all leads from the front and rear inputs. The meter replaces its internal "
        "reading memory with self-test results.",
        "Check the meter for a test code and consult the 34401A Service Guide.",
    ),
    "34970A": TestProfile(
        75,
        16,
        "Disconnect all field wiring and loads from every module. Relays may switch. "
        "The mainframe resets its working settings and may clear stored readings. "
        "This test does not check the 34970XE panel firmware.",
        "Check the mainframe and installed modules using the 34970A Service Guide.",
    ),
}


@dataclass(frozen=True)
class SelfTestResult:
    status: str
    detail: str
    reconnect: bool = False


def profile_for(model, identity):
    try:
        _, actual, _, _ = parse_identity(identity)
    except InstrumentError:
        return None
    return PROFILES.get(model) if actual == model else None


def _failure_detail(meter, profile, response):
    # *STB? is non-destructive. Reading the error FIFO or event register would
    # consume diagnostics, and the status byte alone cannot localize a fault.
    detail = f"*TST? returned {response}."
    try:
        status = int(meter._query("*STB?"))
        if 0 <= status <= 255:
            detail += f" Status byte 0x{status:02X}."
    except (InstrumentError, ValueError):
        detail += " Status byte unavailable."
    return SelfTestResult("FAIL", f"{detail} {profile.failure} Error queue preserved.", meter._unsynchronized)


def run_self_test(meter, expected_identity):
    profile = profile_for(meter.model, expected_identity)
    if not profile or expected_identity != meter.identity:
        return SelfTestResult("Not started", "Unverified instrument or unsupported model.")
    sent = False
    try:
        if meter._query("*IDN?") != expected_identity:
            return SelfTestResult("Not started", "Instrument identification changed.", True)
        if profile.busy_mask:
            condition = meter._number("STAT:OPER:COND?")
            if (
                not condition.is_integer()
                or not 0 <= condition <= 65535
                or int(condition) & profile.busy_mask
            ):
                return SelfTestResult("Not started", "Instrument busy or status unavailable.")
        stored = meter._buffer_count()
        if stored:
            return SelfTestResult(
                "Not started",
                f"The meter holds {stored} readings. Save them and clear the meter memory before testing.",
            )
        sent = True
        response = meter._query("*TST?", timeout=profile.timeout).strip()
        if response in ("+0", "0"):
            return SelfTestResult("PASS", f"*TST? returned {response}. All self-tests passed.")
        if response in ("+1", "1"):
            return _failure_detail(meter, profile, response)
        return SelfTestResult("Result unknown", f"Unexpected *TST? response {response[:60]!r}.", True)
    except InstrumentError as exc:
        timed_out = isinstance(exc.__cause__, TimeoutError) or any(
            word in str(exc).lower()
            for word in ("timeout", "timed out", "vi_error_tmo", "no complete response")
        )
        if not sent:
            reason = "Safety check timed out." if timed_out else f"Safety check failed. {exc}"
            return SelfTestResult("Not started", reason, meter._unsynchronized)
        reason = f"No result within {profile.timeout} s." if timed_out else "Communication failed."
        return SelfTestResult(
            "Timeout · result unknown" if timed_out else "Result unknown",
            f"{reason} The meter may still be testing. Wait for it to finish. No retry was sent.",
            True,
        )
