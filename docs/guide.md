# DMM Monitor for Windows

Version 0.5.4 · [Local API](api.md) · [Project and build instructions](../README.md)

DMM Monitor shows readings from several multimeters in one window. Each instrument has its own measurement settings, pause control and recording folder.

[Getting started](#getting-started) · [Instruments](#connecting-and-managing-instruments) · [Recording](#measurement-settings-and-recording) · [Comparing signals](#comparing-signals) · [X–Y plots](#plotting-one-reading-against-another) · [System tray](#system-tray-and-exit) · [Upgrading](#upgrading)

## Getting started

Extract the entire Windows archive. Open the `DMM Monitor` folder and run `DMM Monitor.exe`. Keep the `_internal` folder next to the executable. For desktop access, create a shortcut to the executable. To move the application, copy the entire `DMM Monitor` folder.

## Connecting and managing instruments

1. Click **+ Add** or press **Ctrl+Shift+L**. Under **Interface**, choose **Serial · RS-232 / USB CDC** for a COM port, **GPIB**, **USB · VISA** or **LAN · TCP/IP**. For VISA connections, install a VISA runtime and the driver for your interface.
2. Select a detected address or enter one manually. For **Serial**, match the port and communications settings to your instrument. For example, use `COM9` at 115200 baud if that matches your setup. Choose a **Preset** to fill in the serial settings automatically.
3. Click **Test**. DMM Monitor sends the SCPI identification query `*IDN?` and shows the manufacturer, model, serial number and firmware version, or an error. It closes the connection after the test. Repeat the test if you change the interface, address or port settings.
4. After a successful test, check **Display name**. The suggested name is the model, with a number for additional meters of the same model, such as `34401A #2`. You can enter a name of your own, such as `Bench supply`. The name stays on the card when you change measurement functions.
5. Click **Add**. If the instrument now reports a different serial number, DMM Monitor stops the connection before taking any measurements. To replace a meter, choose **Edit connection…**, run **Test** again and click **Save & connect**.

| Before the test | After a successful test |
| --- | --- |
| ![COM port and serial settings](serial.png) | ![Instrument identification and display name](connection.png) |

| Instrument | Connection |
| --- | --- |
| 34410A | USB, GPIB or LAN via VISA |
| 34401A | GPIB via VISA or the **34401A RS-232** preset |
| 34970A | GPIB via VISA or the **34970A RS-232** preset |
| 34970A with a 34970XE panel | **USB · VISA** for USBTMC or the **34970A CDC** preset for a COM port |

### Connecting a 34401A through a USB–GPIB adapter

1. Install the adapter's Windows driver and VISA runtime. For a Keysight 82357B, select **IO Interfaces → USB-GPIB** in Keysight IO Libraries Suite setup. If the suite is already installed, use **Repair** and keep your other interfaces selected. Check that the adapter is ready in Device Manager and that Keysight Connection Expert shows a GPIB interface.
2. On the meter, open **E: I/O MENU**. Check **INTERFACE** (GPIB), **LANGUAGE** (SCPI) and **HP-IB ADDR**. Confirm changes with **Auto/Man (Enter)**. Use the meter's address, which must differ from the controller address. Address 31 is reserved for talk-only operation. Save any Math results before turning Math off.
3. In **+ Add**, choose **GPIB · VISA / USB–GPIB adapter** and click **Refresh**. Select the meter or enter its address. If VISA lists one bus, entering `22` uses that bus. With multiple buses, enter the full address, for example `GPIB1::22::INSTR`. Check the target shown under **Test**.
4. Click **Test** and check the returned model and firmware. Click **Add** to monitor readings. **Disconnect** releases the instrument and asks that meter to return to local control.

If no bus appears, check the adapter driver and the active VISA provider. A Windows driver error such as Code 28 must be resolved before discovery can work. If the bus appears without the meter, check the cable, power, interface and address. You can enter a full VISA address even when automatic discovery is unavailable.

### Front panel display on the 34401A

When you connect a 34401A over GPIB or RS-232, DMM Monitor turns off its front panel display to increase throughput. The **Test** button only identifies the meter. Pausing, stopping a series, switching settings and hiding the app in the system tray keep the display off while the connection remains open.

**Disconnect** or **Exit DMM Monitor** restores the previous display state and any custom message before releasing the instrument. If the connection is lost while the display is off, use **Local** and select **SYS MENU → DISPLAY → ON** on the meter. **ERROR** and **Shift** can still light up with the display off.

### Fast DC voltage measurements on the 34401A

For GPIB, choose **DCV**, a fixed range and **0.02 PLC**. Leave the pause between readings at zero. DMM Monitor then requests up to 32 readings at a time with zero trigger delay and the autozero mode you selected. Stop restores the original trigger delay and sample count. Autorange, a single reading, slower integration and RS-232 use individual requests.

The status bar shows recent throughput in readings per second. The 34401A sends values without timestamps. DMM Monitor estimates individual times by spacing each batch evenly over its request interval. Pauses between batches remain visible. Allow for this timing uncertainty when interpreting spectra and X–Y plots. The 0.02 PLC setting controls integration time, which is only part of the total time per reading.

### Using the 34970XE panel

In USBTMC mode, select VISA device `303A:4020`, interface 0. In USB Composite mode, select `303A:4022`, interface 1. VISA may still list the old address after a mode change. Use **Test** to verify the address. The identification and firmware version come from the HP 34970A. Click **Disconnect** to return control to the 34970XE panel.

Before starting a scan over USBTMC, DMM Monitor checks for readings left in the 34970A memory. It saves any such readings to a separate `.before-scan.txt` file in the recording folder, even when CSV recording is off. If the backup fails, the scan does not start.

If a USB request times out, save the current series with **Ctrl+S** before reconnecting. The panel may still show USBTMC after the desktop reports **Disconnected**. An interrupted scan can leave readings in instrument memory. DMM Monitor avoids repeating a read that might already have removed data. Check the backup file for remaining samples. A new measurement starts a separate series.

### Measuring temperature with the 34970A

For a 10 kΩ thermistor, choose **Temperature** as the function, **Thermistor** under **Temperature sensor** and **10 kΩ** under **Sensor type**. Select the channel connected to the sensor. To plot voltage against temperature, open an [X–Y plot](#plotting-one-reading-against-another) and choose the scanner for X and a meter measuring DC voltage for Y.

The 34970A temperature readout, statistics and charts show three decimal places, for example `24.850 °C`. Calculations and CSV exports retain the original precision.

### Using instrument cards

For RS-232, check that the port settings match the instrument. Once connected, DMM Monitor starts measuring with the saved settings. The available 34970A channels depend on the installed module and measurement function. If the scanner needs a channel, select one in **Measurement settings…**.

Select a card on the right to expand its controls and show its reading and statistics on the left. Click the color swatch to change the instrument color. The **…** menu includes **Rename…**, **Move up**, **Move down** and connection controls.

| Command | Effect on the selected instrument |
| --- | --- |
| **Pause / Resume** | Pause or continue the same series in the same file. |
| **Stop** | End the series, close its CSV file and keep the instrument connected. The readings remain available for review. |
| **Start** | Start a new series on a connected instrument in the Ready state. |
| **Record / Stop REC** | Start or stop CSV recording. Measurements continue in a new series. |
| **Disconnect** | End the series and release the instrument interface. |
| **Reconnect** | Connect using the saved address. |
| **Information…** | Show identity, firmware, address and calibration details for this card. |
| **Self-Test…** | Review the safety requirements and run a full test on a Ready instrument. |
| **Edit connection…** | Change the connection settings of a disconnected instrument and reconnect. |
| **Remove…** | Remove the card after disconnecting and confirming. Files on disk stay intact. |

DMM Monitor saves the instrument list, order, names, colors and settings. On the next launch, saved instruments stay offline until you click **Reconnect**. If an address is already in the list, select its card and reconnect there.

### Instrument information

Select the card and choose **… → Information…**. The manufacturer, model, serial number and firmware come from the instrument identification reply. The VISA address may contain the serial number of a USB bridge. A missing instrument serial number is shown as **Unavailable**.

- **Ready** reads the calibration count, stored message and protection state on the existing connection. **Refresh** repeats this read.
- **Live**, **Recording** and **Paused** show the available identification and any calibration details read during this connection. The dialog sends no commands while a series is active.
- **Offline** shows saved details. For a tested 34410A on direct USB, **Refresh** checks the serial number and reads the idle instrument without starting a series. Other interfaces require a connected instrument in **Ready**.

The count tracks individual calibration points. A single service can add many counts. The stored message is free text. These models do not supply a separate verified date or certificate through these queries. On a 34970A, calibration information applies to the instrument across all channels.

Operating details are queried only in **Ready**. Open **Information…** after a series ends, or click **Refresh** when the instrument is ready. Stored details are marked with the time of the last read.

| Field | Supported instruments |
| --- | --- |
| Input terminals | Front or Rear on 34410A and 34401A |
| ADC line reference | 34410A and 34970A. This is the nominal 50 or 60 Hz reference for integration. |
| Elapsed Time Hours | 34410A with verified firmware `2.43-2.35-0.09-46-09` or `2.43-2.40-0.09-46-09`. The diagnostic query is undocumented and disabled for other revisions. |
| Internal temperature | Unavailable. No verified query for the current electronics temperature on these models. |

### Self-Test

Choose **… → Self-Test…** on the intended **Ready** card. Check the name, identity and address. A paused series is still active. The app never ends a series to run the test.

**De-energize the circuit and disconnect all signals before testing.** Disconnect leads from both front and rear inputs on a bench meter. Disconnect field wiring and loads on every scanner module. Observe the instrument manual and the warning for your model. Confirm the conditions in the dialog and choose **Run Self-Test**. The app checks identification and internal reading count before sending a single `*TST?`. If readings are present, the test is blocked.

| Model | Effects of the full test | Reply timeout |
| --- | --- | --- |
| [34410A](https://www.keysight.com/qa/en/assets/9018-05586/user-manuals/9018-05586.pdf#page=86) | The instrument resets working settings and clears its internal readings. | 45 s |
| [34401A](https://www.rftesolutions.com/pdf/meters/multimeters/34401A--Users_Guide.pdf#page=92) | Test results replace the internal reading memory. | 45 s |
| [34970A](https://documentation.help/Keysight-34970A-34972A/documentation.pdf#page=522) | Relays may switch. The mainframe resets working settings. The test does not verify 34970XE panel firmware. | 75 s |

**PASS** and **FAIL** reflect responses 0 and 1. On failure the dialog includes the status byte when available. It leaves the error queue intact for troubleshooting. A timeout means the result is unknown. The instrument may still be testing. Keep signals disconnected until the test finishes and check the instrument before reconnecting. The app never retries a test automatically.

## Measurement settings and recording

![Instrument cards and channel settings for the 34970A](settings.png)

The screenshots in this guide use test data.

Double-click the large readout on the left or press **Ctrl+M**. In **Measurement settings**, choose the measurement parameters and set **Record to CSV**. For quick changes to the function, range or integration time, use the controls on the instrument card.

**Changing measurement settings starts a new series for the selected instrument only.** Both **Record** and **Stop REC** start a new series. **Record** turns CSV recording on. **Stop REC** continues measuring with recording off. DMM Monitor closes the previous file and creates a separate file for each recorded series.

**Save readings you want to keep with Ctrl+S** if recording is off. Do this before changing settings, starting a new series, removing the instrument or exiting.

To change the 34970A scan list, select the scanner, press **Ctrl+M** and check the inputs under **Installed module channels**. Click **Apply changes** during a scan or **Start measurement** when the scanner is connected and idle. All channels in one scan share the same function and measurement settings. In the **Channel** menu, **View channel** displays a channel already in the scan. **Measure channel** switches the scanner to a single input.

- **Live** means the instrument is measuring with CSV recording off. **Recording** means DMM Monitor is writing readings to disk.
- Choose **Settings → Recording folder…** to set the destination for future series. The default is `DMM Monitor\Recordings` in your Windows Documents folder.
- Keep each CSV and its matching JSON file together. The JSON file contains details about the series. Check both files for serial numbers and instrument addresses before sharing them.
- To open a saved recording, stop measurements on the selected instrument and press **Ctrl+O**. Large CSV files load in the background. Selecting another card or starting a measurement cancels the pending load.

## Comparing signals

[Overview](channels-overview.png) · [Lanes](channels-lanes.png) · [Overlay](channels-overlay.png)

The first time you open **Chart**, it shows **Overview**. DMM Monitor remembers the last layout you used. You can compare quantities with different units on one time axis, such as temperatures from several 34970A channels and voltage from a 34410A.

1. Choose signals in **Instruments**. Click a meter checkbox or scanner channel number to include or exclude a signal from all three layouts. Hold **Ctrl** and click to show just that signal. At least one signal stays selected. **These choices leave the scan list, current series and recording unchanged.**
2. **On chart** counts the signals shown out of the total available in the current layout. **All** selects every signal. **Active only** follows the selected instrument card. Select a different card to show its channels in Overview, Lanes or Overlay. Choose **All**, **First 10** or change a checkbox or channel number to stop following the card. **First 10** selects the first ten available signals. To name a channel, right-click its number on the card and enter a **Channel name**. Clear the name to restore the default.
3. Switch layouts above the chart. **Overview** shows a tile for each checked channel of a connected instrument or an open CSV file. Disconnecting hides its tiles until you reconnect. **Lanes** shows separate plots and **Overlay** combines curves with independent Y scales. Both can also display readings from disconnected instruments. Two curves at the same height can represent different readings.
4. Clicking an Overview tile leaves the selection unchanged. In Lanes and Overlay, click the plot to position the time cursor. Use a signal name below the chart, the label to the left of a lane or **Focus signal** to choose a channel for statistics or scale adjustments.
5. Set **Y scale** to **Auto** or choose a value per division, such as 1 V/div. **Y offset (div)** moves the curve up or down by up to half a division in steps of 0.1. Double-click the slider to reset the offset. In **Overlay**, `0 =` gives the value at the center line for each curve. Scale and offset affect only the display.

Traces keep their line width and smoothing as you change the time window or display scale. During fast acquisition, the chart can reduce repeated strokes within each screen column while retaining peaks. Recording, statistics and cursor lookup use the original readings.

### Measurement statistics

In **Chart → Lanes**, both **Reset** and **Reset statistics** recenter all visible lanes vertically and set their Y offsets to zero. Each lane keeps **Auto** or its selected units per division. A manual scale centers once on the visible range, or on the latest valid reading if the range exceeds four divisions. An empty lane waits for valid data. Hidden channels keep their settings.

**Reset** starts the selected channel's graph and statistics again. **Reset statistics** leaves the graph history in place. Both keep recorded samples and the other channels' statistics.

The table follows the selected instrument in every plot mode. **Shared Y** and **Histogram** use the common time axis. **X–Y** uses the selected instrument's original readings within the chosen interval, including readings without a matching pair. **Spectrum** has its own **Time** setting. Its table covers readings in that interval, even if the spectrum uses a shorter stretch of usable timestamps.

Overview, Lanes and Overlay share the same statistics table, smoothing interval and active guide. If the active instrument is unchecked, the table uses its own latest time window. Its guide returns when you include it again.

Select an instrument or channel, then choose a **Time** window. The table uses the original valid readings in that interval, even when the graph combines points for display. **N** counts those readings. **Duration** is the actual time from the first to the last. A statistics reset excludes earlier readings. **REL** shifts the level values and guides by the same reference as the plot. **NS** is a separate streaming measurement.

In **Chart**, click a cell or focus it and press **Enter** or **Space**. A border in the signal color identifies the active guide. Choose another cell to replace it, or press the same one again to switch it off. Other plot types show the values and restore the guide when you return to **Chart**. Guides leave the scale, acquisition and recording unchanged.

| Statistic | Displayed value and guide |
| --- | --- |
| Min, Avg, Max | The lowest reading, arithmetic mean or highest reading. A horizontal line marks the level. Min and Max also mark the first occurrence of that extreme. |
| Drift span | Highest minus lowest value of the smoothed trend. The guide shows this curve. |
| Peak-to-Peak | Maximum minus minimum of the original readings. The band covers this full range. |
| Trend Δ | Final minus initial value of the smoothed trend. Two markers identify those endpoints. |
| Residual RMS | Root mean square of the differences between the readings and their smoothed levels. The band extends one residual RMS above and below the curve. |
| NS | Band-limited RMS noise for DC voltage. The display scales the noise independently of the DC level, so a 10 V reading can show 1.234 µV of noise. The plot displays the frequency range and RMS, or the remaining warm-up time. When both NS and the moving median are available, the shaded band extends one NS reading above and below that median. Changing the chart window or smoothing interval leaves this streaming filter running. |

**Smoothed trend** uses a centered moving median. At every original timestamp the app uses all valid readings within half the selected interval on either side, stopping at interruptions and the edges of the chart window. The app computes the three trend statistics before reducing the curve for display. Long gaps appear as breaks.

**Auto** uses the actual coverage and sample spacing to choose an interval. With sufficient readings it selects about 20 seconds for a five-minute window and 30 minutes for a day. The dropdown shows the current interval. Select a different interval to adjust all three trend measurements together. Large windows update in the background. A dash means a result is unavailable.

### Reading values at a shared time

Click the chart or drag with the left mouse button to place the time cursor. The **Reading** column changes to **At cursor**. Use **←** and **→** to move the cursor. Hold **Shift** to move ten times as far. **Home** and **End** jump to the edges of the chart. Press **Esc** or right-click to clear the cursor and show the latest readings again.

For each channel, DMM Monitor finds the nearest actual sample without interpolation. The marker time can differ from the cursor time. A dash appears outside the series, in a gap between timed bursts or when the nearest sample is an overload. A lane shows **No data** if the selected interval contains no readings. Each instrument has its own clock.

### Time window and other charts

**Time** sets the viewing interval. A fixed interval fills from left to right. With **1 h** selected, the first 15 minutes occupy a quarter of the plot. After one hour the chart scrolls to show the latest hour. **All data** fits the available history to the full width. In the **Chart** menu, choose **Shared Y** to use a common **Scale** for instruments measuring in the same base unit. The menu also offers **X–Y**, **Histogram** and **Spectrum** for amplitude spectral density.

**Spectrum** follows the selected card. Other running instruments can appear alongside it if they have the same unit and their channels are visible. Choose **Active only** in the chart to see just the selected instrument. Select a stopped instrument's card to review its last spectrum.

The frequency axis ends at the highest calculated frequency across the visible spectra. **Nyquist** indicates half the measured sample rate for regular readings. With irregular timing, **Band limit** shows the last usable frequency of the selected instrument. A dashed line in its color marks that limit if another spectrum extends further. The app keeps the grid spacing stable through small timing changes, so the right edge can move without shifting the other frequency marks.

In live **Spectrum**, **Reset statistics** clears the selected channel's statistics and restarts the displayed spectra without hiding the time history. **Reset** also restarts the selected time plot. Both keep recorded samples and leave the other instruments' statistics intact. The plot waits for at least 32 new usable readings from the selected instrument before drawing spectra again.

Dense time plots preserve peaks and dips even when many samples fall within one pixel. Statistics and CSV exports use all original samples. After a long pause between timed 34410A bursts, the chart leaves a gap in the line. A gap does not imply zero voltage.

## Plotting one reading against another

The example shows four instruments. One 34410A measures temperature, two 34401A meters measure resistance and a second 34410A measures voltage. To see how both quantities vary with temperature, use the first 34410A for X and the other three instruments for Y.

![Two resistance curves and one voltage curve plotted against temperature](xy.png)

1. Open **Chart → X–Y**. In **X**, select one instrument by name. In **Y**, check the other instruments you want and click **Done**. Selections take effect immediately. You can also use **Space** or **Enter** to toggle a selection and **Esc** to close the list.
2. The plot shows each instrument's function and units. The two resistance curves share a scale and a common unit prefix. Voltage appears in a separate plot with the same X limits. Changing a function updates the scales.
3. Click **⇄** to swap X and Y. With several curves, choose which instrument becomes the new X. The other curves stay selected. Selecting a card, renaming a meter or reordering the list preserves the axis assignments. On a narrow display, press **Ctrl+I** to hide the instrument list and make room for **Time**.
4. Each point pairs two readings that are each other's nearest neighbors in time. DMM Monitor matches each curve separately and skips overloads. Each X reading can appear once per curve. **Δt → Auto** sets the maximum time difference to half the faster sampling period, capped at 250 ms. You can also set a manual tolerance. The pair count and current limit appear above the plot.
5. Hover over a point to read X, Y and the time difference. **Fit** uses the visible points of each curve to draw a least-squares line *Y = aX + b*. It reports the slope *a*, intercept *b* and coefficient of determination R². If every X value is the same, the slope is undefined.
6. Click the export icon next to **Fit** to save the pairs from all curves to one new CSV. The file includes instrument names, functions, both measurement times, their difference in seconds, display units, raw readings and REL reference values. **Ctrl+S** exports the selected instrument's series separately.

X–Y plots use up to the latest 8,192 samples from each source within the selected time window. Record long series separately to keep the full data.

For individual queries, DMM Monitor timestamps each reading just before sending `READ?`. For a scanner, it uses the start of the scan and the instrument's timestamps. Instruments have independent clocks. Interface latency can affect the pairs, especially with fast signals. A close match on the plot does not establish hardware synchronization.

## System tray and exit

DMM Monitor runs one instance per Windows user session. **Closing the main window or pressing Alt+F4 hides it in the system tray.** Launching DMM Monitor again restores the same window. Measurements and recordings continue, and paused series stay paused.

Hover over the DMM Monitor icon by the clock to see the number of instruments measuring, the number paused and the number of open CSV recordings. If the icon is hidden, click the arrow next to the clock.

- Left-click the icon to restore the window.
- To quit, right-click the icon, select **Exit DMM Monitor…** and confirm with **Exit**. The app stops measurements on all instruments, closes the files and releases the connections. Unsaved readings are lost.
- Choose **Cancel** or press **Esc** to keep measuring and recording. **Cancel** is the default.

The tray menu and confirmation dialog use English on all systems. If the Windows notification area is unavailable, closing the window opens the same menu and keeps the window accessible.

The desktop application handles all acquisition in its own process. The [local API](api.md) remains available while DMM Monitor is running, including in the tray.

## Upgrading

Since version 0.3.1, the instrument list contains only physical instruments. Upgrading removes virtual instrument cards. Existing recordings stay on disk and can be opened with **Ctrl+O**.

On first launch with an empty profile, DMM Monitor copies settings from DMM Meter 0.1 and leaves the original settings intact. If you used the legacy DMM Monitor with a separate acquisition process, release the instruments in that application first, then add them manually here. Open previous recordings with **Ctrl+O**.

[Project and build instructions](../README.md) · [Local API](api.md)
