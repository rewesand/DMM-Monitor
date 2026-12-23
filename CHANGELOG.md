# Changelog

## 0.5.4

- Keep live traces antialiased at two logical pixels across window lengths and display scales. Overview, Lanes, Overlay, Shared Y and Spectrum share a renderer that limits repeated strokes under load using active acquisition rates and measured drawing time. Raw samples, statistics and recordings are unchanged.
- Preserve visible peaks at the edge of a long chart window when a larger peak has just scrolled out of view, including when meters update at different rates.

## 0.5.3

- **Information…** now reads operating hours on the 34410A with firmware `2.43-2.35-0.09-46-09` as well as `2.43-2.40-0.09-46-09`. The query still requires an idle, connected instrument.

## 0.5.2

- **Information…** shows terminal selection, ADC line reference and elapsed hours when supported by the selected meter and firmware.
- **Self-Test…** adds an explicit safety confirmation and background diagnostics for Ready instruments. The dialog warns about each model's reset or memory effects and blocks a test if readings are stored in the instrument.

## 0.5.1

- Open **Information…** from an instrument card to see identification, interface, address and read-only calibration details. An active or paused series continues without additional SCPI traffic. A verified USB 34410A also supports an offline refresh.

## 0.5.0

- Update the measurement interface, including readout fonts, chart controls, and noise and trend statistics.
- Improve instrument acquisition and GPIB handling. The development changes included in this release are listed below.

### Development build 0.4.14

- In Chart → Lanes, Reset and Reset statistics recenter visible signals vertically. Each lane keeps its selected Y scale and returns to zero offset. Manual scales lock onto the new level once valid readings arrive.

### Development build 0.4.13

- Switch measurement displays to Bahnschrift Regular with an open, unslashed zero and equal-width digits. Readings, units, statistics, plot scales and tooltips share the same typeface.

### Development build 0.4.12

- Use the Overview graph's regular Consolas typeface for readings, statistics, units, cursor values and plot scales. Narrow instrument cards keep the sign, digits and unit visible.
- Display NS in units appropriate to the noise level. A 10 V reading can now show 1.234 µV of noise in both the table and chart annotation.

### Development build 0.4.11

- End the frequency axis at the highest calculated frequency. A dashed marker identifies the selected instrument's limit when another spectrum extends further.
- Keep the eight statistics, reading count and duration visible in Shared Y, X–Y, Histogram and Spectrum. The table follows the selected card and the time window for the current plot.

### Development build 0.4.10

- Each instrument card now has a dedicated Stop button between Pause and Record. Stop ends the measurement and closes its CSV file while keeping the instrument connected.
- Reset and Reset statistics in Spectrum clear the displayed live spectra and cursor immediately. The next spectrum uses fresh readings. Stopped instruments no longer leave curves on another instrument's spectrum.

### Development build 0.4.9

- Fixed time windows fill from left to right and scroll only after the interval is full. All data continues to fit the recorded history.
- Active only now follows the selected instrument and its channels across all chart layouts. Choose All, First 10 or a manual channel selection to stop following the card.

### Development build 0.4.8

- Control visible channels from Instruments in all three chart layouts. Overview skips disconnected instruments and excludes hidden signals from the time axis.
- Remove the Compare button. Select the layout above the chart.
- Keep trace colours and line widths stable. Overview tiles are read-only. Clicking a comparison plot moves the cursor without changing the active instrument.

### Development build 0.4.7

- Keep chart backgrounds black when selecting, hovering or focusing a channel.
- Share the statistics table and its active guide across Overview, Lanes and Overlay.
- Draw Residual RMS and NS around the moving median using the same fill and dashed edges as Peak-to-Peak. NS keeps its streaming filter, frequency range and warm-up countdown.

### Development build 0.4.6

- Overview now hides disconnected instruments, keeps open CSV files visible and restores tiles on reconnect. Comparison selections and measurement history are preserved.
- Show Min, Avg, Max, Drift span, Peak-to-Peak, Trend Δ, Residual RMS and NS in Overview. Select a cell for a guide. The three trend statistics share a centered moving median. NS uses the existing streaming noise filter.

### Development build 0.4.5

- Turn off the 34401A front panel display during GPIB and RS-232 connections. Disconnecting or quitting restores its previous state and text. Testing an address leaves the display alone.

### Development build 0.4.4

- Read up to 32 DC voltage samples per GPIB request on the 34401A at 0.02 PLC with a fixed range and no pause. The trigger delay is zero during the series. The display is left unchanged.
- Show recent throughput and identify estimated batch timing in the desktop, recording metadata and local API.

### Development build 0.4.3

- Show GPIB buses separately from meter addresses in the connection dialog. Recognize USB–GPIB controllers on nonzero bus numbers and preview the target address before testing.
- Report Windows driver errors for Keysight 82357B adapters when VISA lists no GPIB bus.
- Enable remote control after a successful GPIB identification on connect. This fixes a first-reading timeout on a 34401A when the 82357B starts with REN off.
- Send an addressed Go To Local command after a GPIB identification test or disconnect. Other instruments on the bus keep their remote state.
- Preserve the 34401A's infinite trigger count and protect stored Math results when starting a measurement.

### Development build 0.4.2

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
