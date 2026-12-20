# Local API

DMM Monitor serves HTTP on `127.0.0.1` while the desktop app is running, including when it is hidden in the system tray. The window and API share the same instruments and readings. To quit, choose **Exit DMM Monitor…** from the tray menu and confirm with **Exit**.

## Find the running app

Install the Python package as described in the [README](../README.md). This example only reads the instrument list.

```python
from dmm_monitor.engine_client import EngineClient

client = EngineClient.discover()
if client is None:
    raise SystemExit("Open DMM Monitor first.")
for device in client.request("GET", "/v1/devices")["devices"]:
    print(device["id"], device["label"], device["phase"], device["total"])
```

For other clients, read `url`, `token` and `pid` from `%LOCALAPPDATA%\DMMMonitor\Desktop\api.json`. The legacy DMM Monitor publishes its endpoint one level above, in `%LOCALAPPDATA%\DMMMonitor`. Discover the port and token again after each restart. Keep the token private.

Send `Authorization: Bearer <token>` to the advertised loopback address. Use query parameters for GET and a UTF-8 JSON object with `Content-Type: application/json` for POST. The body limit is 64 KiB. Browser-originated requests are rejected.

To bring the window back from the tray, send `POST /v1/show` with `{}`. The app returns `{"visible": true}` or HTTP 409 if it is exiting.

## Instruments

| Method and route | Request and result |
| --- | --- |
| `GET /v1/devices` | Returns an ordered `devices` array. Each entry contains `id`, `label`, `model`, `resource`, `phase`, `session_id` and `total`. |
| `POST /v1/devices` | Registers an offline instrument. Optional fields are `resource`, `model`, `profile`, `serial_settings`, `identity`, `label` and `id`. Returns the entry under `device`. |
| `POST /v1/devices/{id}/rename` | Send `session_id` and a single-line `label` of up to 120 characters. An empty string restores the model name. |
| `POST /v1/devices/{id}/move` | Send `session_id` and `direction` set to `up` or `down`. Moves the row by one position. |
| `POST /v1/devices/{id}/remove` | Send `session_id` to remove an offline secondary instrument. Saved measurement preferences and files remain on disk. |
| `POST /v1/devices/main/clear` | Send `session_id` to release the offline primary address and clear its label and in-memory readings. The primary slot keeps its measurement preferences and gets a new session ID. |

Use the returned ID to address an instrument. A custom ID must match `[a-z0-9][a-z0-9_-]{0,62}`. Short measurement routes such as `/v1/status` always target `main`, regardless of row order or GUI selection.

Both registration and connection accept an optional `identity` containing the complete tested `*IDN?` reply. Supply the matching resource and model. The desktop saves it with the connection and verifies the serial number before starting measurements whenever a usable serial number is available. If it changes, test the replacement and update the identity. An instrument already connected through another address is rejected when its model and serial match.

For a COM port, specify model `34401A` or `34970A`. Serial profiles are `34401A RS-232`, `34970A RS-232` and `34970A CDC`. A custom `serial_settings` object accepts `baudrate`, `data_bits`, `parity`, `stop_bits`, `flow`, `dtr` and `rts`.

## Measurements

Append each route below to `/v1/devices/{id}`. All POST commands in this table return a status snapshot. Include the current `session_id` in every POST. It is optional for `connect`.

| Method and route | Behavior |
| --- | --- |
| `GET /status` | Read the phase, saved connection, settings, session, statistics and `last_error`. |
| `POST /connect` | Open the saved resource or supply `resource`, `model`, `profile` and `serial_settings` as needed. Optional `label` updates the name when the connection request is accepted. Acquisition starts automatically when the selected channels are available. |
| `POST /settings` | Send a full `config` and optionally `model`. Saves the next configuration offline or starts a new series when connected. Only offline instruments can change model. |
| `POST /measure` | Start a new series from `ready` or `running`. Optionally override `range_value`, `nplc`, `autozero`, `high_impedance`, `count`, `pause` or `record_csv` for the current function. |
| `POST /hold` | Send `enabled` as a boolean while running. Wait for `held` to reflect the change. Resume continues the same series. |
| `POST /stop` | End acquisition and keep the connection open. Also cancels a queued restart while the old series is stopping. |
| `GET /readings` | Send `session_id`, a zero-based `offset` and a `limit` of 1–4096. Defaults are 0 and 256. The response includes `readings`, `offset`, `next_offset`, `total` and `session_id`. |
| `POST /disconnect` | Release the connection. Wait for `offline` before removing or reconnecting the instrument. |

Commands are asynchronous. A connection moves through `connecting` and `starting` to `running`. A completed series leaves the device `ready`. A live settings change goes through `stopping` and `starting`, preserves a requested hold and opens a new CSV if recording is enabled. Check `last_error` and wait for a new `session_id` before consuming the new series.

Use `config` as the starting point for edits. Both `settings` and `measure` accept an optional `expected` object with the original `model` and `config` to detect competing edits. During a change, `pending_config` holds the request awaiting confirmation. For the active series, `session_config` holds the request and `actual` contains instrument readbacks keyed by channel number as a string, or `""` for a bench meter.

Set `config.function` to a supported mode such as `VOLT:DC`. On a 34970A, use integer channel numbers from `ports[function]` in `config.channels`. A `count` of 0 runs continuously. The `pause` field is a delay in seconds or the scan interval on a 34970A.

The [chart controls](guide.md) only change the display. Hiding a channel leaves it in the scan list and in the readings returned by the API. A custom **Channel name** leaves the channel number unchanged.

Track a separate cursor for each instrument and session. Read the remaining samples before starting another series or removing the device. Values use base units. An overload has `overload` set to `true` and `value` set to `null`.

## Timestamp conventions

For fast 34401A GPIB DCV acquisition, the status response and recording JSON include `timestamp_source` set to `read_batch_estimated`, `batch_size` (up to 32) and `trigger_delay_s` set to zero. The meter returns a list of values without individual timestamps. For a batch of N readings, the host estimates the start time of zero-based reading i as the request start plus i/N of the request duration. Both `timestamp` and `elapsed_s` use this estimate. The `instrument_time` field remains null. A final short batch respects the requested count. Pause and stop take effect after the current response.

Starting with 0.3.2, a single blocking `READ?` uses the host time immediately before the request. The JSON sidecar marks this with `timestamp_source` set to `read_requested`. Packet-based scans and timer batches use `packet_received`. Their individual offsets are given by instrument time and the scan epoch. A receipt timestamp can apply to several samples. These estimates are subject to scheduling and transport latency.

## Read the latest samples

With the client from the first example, read up to eight samples from each instrument that has data. The requests leave the instrument settings and recordings unchanged.

```python
for device in client.request("GET", "/v1/devices")["devices"]:
    if not device["total"]:
        continue
    base = f"/v1/devices/{device['id']}"
    page = client.request(
        "GET",
        base + "/readings",
        {
            "session_id": device["session_id"],
            "offset": max(0, device["total"] - 8),
            "limit": 8,
        },
    )
    for row in page["readings"]:
        print(device["label"], row["index"], row["time_s"], row["value"], row["unit"])
```

## Handling conflicts

`EngineClientError.status` carries the HTTP error code. A 400 indicates invalid parameters. A 409 can mean a stale session, conflicting settings, a busy instrument or a duplicate resource. Refresh the list and status before deciding how to proceed. If a write times out or returns HTTP 202 with `status` set to `processing`, check the resulting state before sending another command.
