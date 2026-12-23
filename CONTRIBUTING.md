# Contributing to DMM Monitor

## Local checks

Use a Windows checkout with 64-bit Python 3.12, 3.13 or 3.14. Run these commands in PowerShell from the repository root.

```powershell
python -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -e ".[dev]"
& $python -m ruff check src tests tools
& $python -m ruff format --check src tests tools
$env:QT_QPA_PLATFORM = "offscreen"
try {
    & $python -m pytest -q
} finally {
    Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
}
& $python -m dmm_monitor
```

The automated suite uses temporary settings and test transports. Hardware substitutes and input data live under `tests/` and are excluded from the Windows application and wheel.

```powershell
.\build.ps1 -Python $python
```

PyInstaller builds a single-process Windows application in `--onedir` mode. The script runs the packaged `--check-install` command, which loads Qt, the icon and the instrument libraries without starting a measurement or reading a desktop profile. Run `dist\DMM Monitor\DMM Monitor.exe` and keep the entire application folder intact.

The script stops if the destination already contains a `DMM Monitor` folder. For a fresh build, run `.\build.ps1 -Python $python -OutputDirectory build/release-current` to create `build\release-current\DMM Monitor\DMM Monitor.exe`.

## Release builds

Update the version in `pyproject.toml`, `src/dmm_monitor/__init__.py`, the [guide](docs/guide.md) and the [changelog](CHANGELOG.md). Check [third-party notices](THIRD_PARTY.md) and their matching files under `tools/licenses` after dependency changes.

From a clean Git checkout with the development dependencies installed, choose a new output directory and run

```powershell
.\build.ps1 -Python $python -OutputDirectory dist/release -Release
```

This builds the Windows ZIP, a source ZIP from `git archive HEAD`, the wheel and `SHA256SUMS.txt`. The [Windows workflow](.github/workflows/windows.yml) tests three Python versions and uploads the same four files from the Python 3.14 job. Check the [hardware checklist](#hardware-checklist) and verify the downloads against the checksums. Publish the release from the same commit as the tested build.

## Where to make changes

| Area | Modules under `src/dmm_monitor` |
| --- | --- |
| Desktop lifetime, single instance and tray | `app.py`, `tray.py`, `desktop_settings.py` |
| Instrument list, persistent profiles and session transitions | `registry.py`, `device_names.py`, `device_profiles.py`, `device_engine.py`, `measurement_preferences.py` |
| Desktop commands and views | `engine_gui.py`, `device_view.py`, `instrument_dock.py`, `measurement_window.py`, `connection_dialog.py`, `dialogs.py` |
| Readouts, plots and quick controls | `frontpanel.py`, `panel_controls.py`, `plots.py`, `meter_card.py`, `measurement_controls.py` |
| Channel selection, Overview, Lanes, Overlay and time cursor | `trace_signals.py`, `trace_workspace.py`, `trace_canvas.py`, `trace_renderer.py` |
| Instrument information and self-tests | `instrument_info.py`, `information_dialog.py`, `self_test.py`, `self_test_dialog.py` |
| X–Y source selection, pairing, fitting and export | `axis_controls.py`, `xy.py`, `xy_plot.py`, `xy_export.py` |
| Hardware and transports | `instruments.py`, `acquisition.py`, `transport.py`, `scpi.py`, `instrument_driver.py`, `capabilities.py`, `timed_acquisition.py` |
| Recording, display data and analysis | `session_data.py`, `sample_store.py`, `series_presentation.py`, `spectrum.py` |
| [Local API](docs/api.md) | `local_api.py`, `monitor_api.py`, `engine_client.py` |

Keep instrument I/O in the acquisition worker for that connection. A test probe runs on the Qt thread pool and closes its own transport before returning the identity. The Qt thread owns the instrument registry, applies worker events and handles desktop and API commands. Use stable device and session IDs when applying changes from a dialog. A different instrument may be selected or a new series may have started while the dialog was open.

For a new measurement function, cover range validation, transport commands, response parsing, test transport behavior and a CSV round trip. For a lifecycle change, test two meters together and check that changing one leaves the other running. Keep examples synthetic and remove real addresses, identifiers and local API credentials from reports.

Keep the interface, tray menu and confirmation prompts in English across Windows display languages. When controls change, update the [user guide](docs/guide.md) and [README](README.md) with the labels shown in the application.

## Hardware checklist

Use this list to record what was tested on a bench before a release. Include the model, firmware, interface, driver version and outcome in the test report. Mark any unavailable combinations as untested.

- [ ] Connect each supported model and interface listed in the [README](README.md). Check identification, readback of applied settings, display units and overload handling.
- [ ] Compare known readings with the front panel across supported functions and ranges. On a 34410A, check timed acquisition, timestamps and pause/resume.
- [ ] With a 34970A, check module detection, channel selection and the mapping of channels to CSV rows.
- [ ] Select channels in **Overview**, click **Compare** and switch between **Lanes** and **Overlay**. Check **At cursor** against the recorded samples. Verify that changing the display leaves all scanned channels in the CSV.
- [ ] Record two meters at once. Reorder and rename them, pause one and change its settings. Check for separate files and uninterrupted readings on the other meter.
- [ ] Plot a slowly varying known relationship using two devices with different sample rates. Check axis order, scaling, timestamps and pair counts against the exported CSV. Compare the fitted slope to the reference.
- [ ] Disconnect one interface during acquisition. Verify an actionable error, continued recording on the other meter and a successful reconnect.
- [ ] Hide the window, then launch the app again from a different working directory in the same Windows user session. Verify that the same window returns, one desktop process remains, recordings continue and paused series stay paused. Repeat with two simultaneous launches after a full exit.
- [ ] Cancel an exit from the tray and check that the same series continue. Confirm exit and reopen each CSV with its JSON file. Verify that the application has released the interfaces.
- [ ] Restart the packaged application on a Windows machine without Python. Confirm that the saved list returns offline and the tray remains accessible.
