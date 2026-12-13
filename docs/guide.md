# DMM Monitor for Windows

Version 0.4.2 · [Local API](api.md) · [Project and build instructions](../README.md)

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
| **Stop / Start** | End the series and keep the connection open. Starting again creates a new series. |
| **Disconnect** | End the series and release the instrument interface. |
| **Reconnect** | Connect using the saved address. |
| **Edit connection…** | Change the connection settings of a disconnected instrument and reconnect. |
| **Remove…** | Remove the card after disconnecting and confirming. Files on disk stay intact. |

DMM Monitor saves the instrument list, order, names, colors and settings. On the next launch, saved instruments stay offline until you click **Reconnect**. If an address is already in the list, select its card and reconnect there.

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

1. Each **Overview** tile shows the latest reading and a small chart. Click a tile, a meter checkbox or a scanner channel number to include or exclude a signal. **These choices leave the scan list, current series and recording unchanged.** Hold **Ctrl** and click to select just one signal, then click others to add them. At least one signal stays selected.
2. **On chart** shows how many signals are selected out of the total available. **All** selects every signal. **Active only** selects the channels of the active instrument. **First 10** selects the first ten signals in the list. To name a channel, right-click its number on the card and enter a **Channel name**. DMM Monitor saves the name. Clear the field to restore the default.
3. Click **Compare** to open **Lanes**, with a separate plot for each signal. **Overlay** draws the curves together, each with its own Y scale. Two curves at the same height can represent different readings. Click **Overview** to return to the tiles.
4. Click a lane, a curve or a signal name below the chart to highlight the channel and select its instrument. When many signals are visible or space is limited, use **Focus signal** to choose which curve to adjust below the chart.
5. Set **Y scale** to **Auto** or choose a value per division, such as 1 V/div. **Y offset (div)** moves the curve up or down by up to half a division in steps of 0.1. Double-click the slider to reset the offset. In **Overlay**, `0 =` gives the value at the center line for each curve. Scale and offset affect only the display.

### Reading values at a shared time

Click the chart or drag with the left mouse button to place the time cursor. The **Reading** column changes to **At cursor**. Use **←** and **→** to move the cursor. Hold **Shift** to move ten times as far. **Home** and **End** jump to the edges of the chart. Press **Esc** or right-click to clear the cursor and show the latest readings again.

For each channel, DMM Monitor finds the nearest actual sample without interpolation. The marker time can differ from the cursor time. A dash appears outside the series, in a gap between timed bursts or when the nearest sample is an overload. A lane shows **No data** if the selected interval contains no readings. Each instrument has its own clock.

### Time window and other charts

**Time** sets the viewing interval. In the **Chart** menu, choose **Shared Y** to use a common **Scale** for instruments measuring in the same base unit. The menu also offers **X–Y**, **Histogram** and **Spectrum** for amplitude spectral density.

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
