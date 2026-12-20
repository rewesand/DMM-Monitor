"""Read-only Windows diagnostics for USB–GPIB adapters missing from VISA."""

import ctypes
import os
from ctypes import byref, c_ulong, create_unicode_buffer


def _usb_gpib_devices():
    """Yield the 82357B USB state and Windows problem code, without opening the bus."""
    if os.name != "nt":
        return
    cm = ctypes.WinDLL("cfgmgr32.dll")
    flags = 0x00000001 | 0x00000100  # CM_GETIDLIST_FILTER_ENUMERATOR | CM_GETIDLIST_FILTER_PRESENT
    size = c_ulong()
    if cm.CM_Get_Device_ID_List_SizeW(byref(size), "USB", flags) or not size.value:
        return
    ids = create_unicode_buffer(size.value)
    if cm.CM_Get_Device_ID_ListW("USB", ids, size, flags):
        return
    for instance in ids[:].split("\0"):
        key = instance.upper().split("\\", 2)
        if len(key) != 3 or key[1] not in ("VID_0957&PID_0518", "VID_0957&PID_0718"):
            continue
        node, status, problem = c_ulong(), c_ulong(), c_ulong()
        if cm.CM_Locate_DevNodeW(byref(node), instance, 0):
            continue
        if not cm.CM_Get_DevNode_Status(byref(status), byref(problem), node, 0):
            yield key[1].endswith("0718"), problem.value


def gpib_adapter_hint():
    """Optional help when no GPIB interface was enumerated by VISA."""
    try:
        devices = list(_usb_gpib_devices())
    except (OSError, AttributeError):
        return ""
    if not devices:
        return ""
    for _, code in devices:
        if code == 28:
            return (
                "Windows detected a Keysight 82357B (Code 28).\n"
                "Install the adapter driver, then click Refresh."
            )
        if code:
            return f"Keysight 82357B reported Windows Code {code}.\nCheck the adapter in Device Manager."
    if any(ready for ready, _ in devices):
        return "Windows sees a Keysight 82357B. No GPIB bus listed.\nCheck your VISA configuration, then click Refresh."
    return "Keysight 82357B is initializing. Click Refresh when ready."
