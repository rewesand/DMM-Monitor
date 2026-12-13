# Changelog

## 0.4.2 — Unreleased

- Reduce empty buffer queries during slow 34970XE USBTMC scans. At 100 PLC and 50 Hz the polling delay is 200 ms. Scan queries allow up to 12 seconds for a 100 PLC temperature reading.
- Show which USB transaction failed and how long it took. A failed transfer ends the series without automatically repeating the command.

## 0.4.1 — Initial Windows release

### Measuring and recording

- Monitor multiple instruments in one window. Each has its own settings, pause control and CSV recording with JSON metadata.
- Select signals in **Overview** and compare them in **Lanes** or **Overlay**. Each trace has its own Y scale and offset. A shared time cursor shows the nearest reading from each signal.
- Plot one reading against another, fit a straight line and export matched X–Y pairs.
- Keep measuring in the Windows system tray. The [local API](docs/api.md) remains available while the app runs.

### Connections

| Instrument | Interfaces |
| --- | --- |
| 34410A | USB, LAN or GPIB via VISA |
| 34401A and 34970A | GPIB via VISA or RS-232 |
| 34970A with a 34970XE panel | USBTMC via VISA or USB CDC with the **34970A CDC** preset |

VISA connections require a VISA runtime and the interface driver. Use **Test** to verify the instrument before adding it. Saved instruments start offline on the next launch.

### Operating limits

- Changing measurement settings or toggling recording starts a new series on that instrument. Save any unrecorded readings first with **Ctrl+S**.
- All channels in a 34970A scan share one measurement configuration.
- X–Y plots consider the latest 8,192 samples per source for timestamp matching. Independent clocks and interface delays can affect which readings match.

See the [user guide](docs/guide.md) for setup and examples.
