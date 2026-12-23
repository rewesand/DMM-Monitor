# DMM Monitor

[![Windows build and tests](https://github.com/rewesand/DMM-Monitor/actions/workflows/windows.yml/badge.svg)](https://github.com/rewesand/DMM-Monitor/actions/workflows/windows.yml)
[![Latest release](https://img.shields.io/github/v/release/rewesand/DMM-Monitor)](https://github.com/rewesand/DMM-Monitor/releases/latest)
[![License](https://img.shields.io/badge/license-MIT-2ca58d)](LICENSE)

Monitor, compare and record several bench multimeters in one Windows application. Watch two supply voltages alongside a rack of temperature sensors, or plot resistance against temperature as a device warms up.

**[Download for Windows x64](https://github.com/rewesand/DMM-Monitor/releases/latest)** · [User guide](docs/guide.md) · [Local API](docs/api.md) · [Changelog](CHANGELOG.md)

![DMM Monitor showing two voltmeters and twenty scanner channels, with the first ten signals selected](docs/channels-overview.png)

*Overview with synthetic readings and First 10 selected. Each instrument has its own controls and recording. The scanner uses one connection for all twenty channels.*

## First measurement

1. Download the `DMM-Monitor-…-windows-x64.zip` asset from [Releases](https://github.com/rewesand/DMM-Monitor/releases). Extract the entire archive and open **DMM Monitor.exe**. Keep the adjacent `_internal` and `licenses` folders together. Python is included.
2. Install a VISA runtime and the appropriate interface driver for VISA connections. For serial instruments, check the COM port, baud rate and other settings on the meter.
3. Click **+ Add**, choose the interface and address, then click **Test**. Check the returned instrument identity, give it a name and click **Add**. Connecting starts acquisition. You can also open a saved CSV with **Ctrl+O**.
4. Select a card to change settings or press **Ctrl+M** for the full measurement dialog. **Record** saves a CSV with a companion JSON file. Save unsaved readings with **Ctrl+S** before changing measurement settings or toggling recording. These changes start a new series on that instrument.

**Closing the window keeps measurements running in the system tray.** To stop all measurements, right-click the tray icon, select **Exit DMM Monitor…** and confirm. Saved instruments start offline the next time you open the app.

## Supported instruments

| Model | Interface | Notes |
| --- | --- | --- |
| Agilent / Keysight 34410A | USB, LAN or GPIB via VISA | Includes timed DC voltage acquisition |
| HP / Agilent 34401A | GPIB via VISA or RS-232 | Choose **GPIB** for a [USB–GPIB adapter](docs/guide.md#connecting-a-34401a-through-a-usbgpib-adapter) or **34401A RS-232** for a COM port |
| HP / Agilent 34970A | GPIB via VISA or RS-232 | Channels depend on the installed module and function |
| 34970A with a 34970XE panel | USBTMC via VISA or USB CDC | Reports the underlying 34970A identity. See [panel setup](docs/guide.md#using-the-34970xe-panel) |

To add inputs on a 34970A, select the existing scanner card, press **Ctrl+M** and check **Installed module channels**. Choose **Apply changes** during a scan or **Start measurement** when idle. All inputs in a scan share one measurement configuration. Right-click a channel number on the card to name it.

Open **… → [Information…](docs/guide.md#instrument-information)** on a card to check its identity, firmware and supported calibration details. With the instrument in **Ready**, you can refresh operating details or open **[Self-Test…](docs/guide.md#self-test)**. Read the model-specific warnings before confirming a self-test.

## Comparing signals

| [Lanes](docs/channels-lanes.png) | [Overlay](docs/channels-overlay.png) |
| --- | --- |
| ![Separate plots on a shared time axis](docs/channels-lanes.png) | ![Voltage and temperature on one chart](docs/channels-overlay.png) |
| Compare timing with one plot per signal and a shared cursor. | Adjust the scale and offset of each trace to compare different units. |

Choose signals in **Instruments** using the checkboxes or channel numbers. Switch between **Overview**, **Lanes** and **Overlay** above the chart. Changing the visible signals leaves acquisition and recording untouched. The cursor shows the nearest original sample for each trace. The **Chart** menu also offers **Shared Y**, **Histogram** and **Spectrum**.

### Plot one reading against another

![Two resistance curves and a voltage curve plotted against one temperature source](docs/xy.png)

Select **Chart → X–Y** and choose one instrument for X and one or more for Y. Compatible units share a scale. **Fit** displays a straight-line fit and R². Export the pairs with their timestamps and time differences.

Instruments run on independent clocks. DMM Monitor matches mutually nearest readings within a time tolerance. See [X–Y matching and limits](docs/guide.md#plotting-one-reading-against-another) before interpreting fast changes.

## Run from source

Use 64-bit Python 3.12–3.14 on Windows. Run these commands in PowerShell from the repository root.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe -m dmm_monitor
```

The package also installs the `dmm-monitor` desktop entry point. To open a CSV on startup, pass its path as the first argument.

## Development

[Contributing](CONTRIBUTING.md) covers the test suite, Windows builds and hardware checklist. The tests use simulated instruments and synthetic recordings. Remove instrument addresses, serial numbers, local paths and API credentials before [reporting an issue](https://github.com/rewesand/DMM-Monitor/issues).

## License

DMM Monitor is available under the [MIT License](LICENSE). The Windows distribution includes [third-party notices](THIRD_PARTY.md) and the corresponding license files.
