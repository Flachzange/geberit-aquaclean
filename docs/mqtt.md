# MQTT Reference

MQTT is used in **service mode** and **api mode** (when `mqtt_enabled = true` in `config.ini`).

All topics are prefixed with the value of `[MQTT] topic` in `config.ini` (default: `Geberit/AquaClean`).  In the tables below the prefix is written as `{prefix}`.

---

## Connection and recovery

The MQTT broker does not need to be running when the bridge starts. MQTT uses
Paho's background network loop to retry initial connections and reconnect after
broker or network outages, with an exponential backoff from 1 to 30 seconds
and no overall retry limit. BLE polling and the REST API continue independently.

After a successful connection the bridge subscribes again and republishes the
latest retained value it has produced for each outgoing topic (including
discovery and startup-only information). Intermediate offline values are not
queued. Retained action messages on control topics and profile/common setting
write topics are ignored on subscription; retained runtime configuration
(`bleConnection`, `pollInterval`, `apiConnection`) remains supported.

If MQTT is unavailable, check the configured broker address, port, credentials
and network connectivity. The REST `/version` endpoint only indicates HTTP
availability, not MQTT connectivity. No container restart or startup delay
is required when the broker becomes available again.

## Published topics (outgoing)

The application publishes to these topics.  State messages are retained. Command failures are transient events.

### Connection status

| Topic | Values | Description |
|-------|--------|-------------|
| `{prefix}/centralDevice/connected` | `Connecting to <addr> ...` → `True` → `False` | BLE connection lifecycle |
| `{prefix}/centralDevice/error` | JSON (see below) | Active poll error. A complete successful poll clears a published alert with `E0000` |
| `{prefix}/centralDevice/timings` | JSON | Connect timing breakdown: `{"connect_ms":N,"esphome_api_ms":N,"ble_ms":N}` |
| `{prefix}/centralDevice/systemInfo` | JSON | App version, OS, libraries, BLE adapter details — published once on startup |
| `{prefix}/centralDevice/performanceStats` | JSON | Per-mode timing statistics — published after every poll |

### Poll timing

Published immediately before each poll cycle so clients can compute a countdown.

| Topic | Values | Description |
|-------|--------|-------------|
| `{prefix}/centralDevice/pollEpoch` | ISO 8601 timestamp | When the current poll cycle started (UTC) |
| `{prefix}/centralDevice/pollInterval` | float (seconds) | Current poll interval; `0` = polling disabled |

**Error JSON format:**
```json
{
  "code": "E7002",
  "message": "No response from BLE peripheral ...",
  "hint": "Check the failed operation and the accompanying transport diagnostics.",
  "timestamp": "2026-02-21T10:26:15.158749Z"
}
```

### Background error reporting

Set `mqttLogLevel = WARNING` (default) or `DEBUG` in `[MQTT]`. This setting
does not change Python logging, operational telemetry or the API watchdog.
At WARNING an API timeout (E1001) escalates after 60 seconds of continuous
unavailability. Transient BLE background faults require both 60 seconds and
at least two failed polls. In on-demand mode the first failure brings the
next poll forward to at most 15 seconds. The configured interval stays
unchanged. A successful poll restores the normal schedule. Pausing polling
cancels pending BLE escalation without claiming recovery.

Alternating discovery and communication timeouts keep their original
deadline even during a circuit-breaker pause. An overlapping API outage
defers unconfirmed BLE alerts until a fresh poll can provide evidence.
An independent confirmed BLE failure stays visible. Unexpected poll errors
can supersede a published transient alert. A newer unrelated error on the
same MQTT topic wins over both delayed escalation and recovery.
Specific permanent GATT rejections and unexpected loop errors are immediate.
A GATT notification timeout can retain E7002 without becoming a second
immediate generic alarm. DEBUG reports even the first transient failure.

After startup initialization, only a reported incident produces a matching
E0000 on recovery. API recovery cannot clear a BLE poll incident. Empty text
fields clear obsolete MQTT metadata, including the firmware check error.
`centralDevice/diagnostics` and `esphomeProxy/diagnostics` are retained JSON
snapshots below the topic prefix. They include health, last success at the
time of publication, active details and the previous incident with recovery
time. Snapshots update on transitions, failed polls and the first success at least
60 seconds after the last snapshot. The previous
incident is held in memory for the current process lifetime.

Inspect `stage`, `cause` and `evidence` in the diagnostic snapshot. An API
transport failure need not be a Wi-Fi fault. A timeout without supporting
evidence remains unknown, even if a later cleanup fails. Scan counts are
packets, not unique devices. REST commands return errors immediately.
In API mode MQTT handler failures also publish a non-retained JSON event
with `command` and `detail` on `{prefix}/centralDevice/commandFailure`.

### ESP32 proxy status (when `[ESPHOME] host` is configured)

| Topic | Values | Description |
|-------|--------|-------------|
| `{prefix}/esphomeProxy/enabled` | `true` / `false` | Whether the ESPHome proxy is configured |
| `{prefix}/esphomeProxy/connected` | `True` / `False` | Whether the TCP connection to the ESP32 is alive |
| `{prefix}/esphomeProxy/error` | JSON (same format as above) | Last ESP32 API error |

### Device state (monitor)

Published every poll cycle and after each relevant command.

| Topic | Values | Description |
|-------|--------|-------------|
| `{prefix}/peripheralDevice/monitor/isUserSitting` | `True` / `False` | Seat occupancy sensor |
| `{prefix}/peripheralDevice/monitor/isAnalShowerRunning` | `True` / `False` | Anal shower active |
| `{prefix}/peripheralDevice/monitor/isLadyShowerRunning` | `True` / `False` | Lady shower active |
| `{prefix}/peripheralDevice/monitor/isDryerRunning` | `True` / `False` | Dryer active |

### Device information

Published on connect (when identification data is fetched).

| Topic | Example value | Description |
|-------|---------------|-------------|
| `{prefix}/peripheralDevice/information/Identification/SapNumber` | `966.848.00.0` | SAP article number |
| `{prefix}/peripheralDevice/information/Identification/SerialNumber` | `HB23XXEUXXXXXX` | Serial number |
| `{prefix}/peripheralDevice/information/Identification/ProductionDate` | `11.04.2023` | Production date |
| `{prefix}/peripheralDevice/information/Identification/Description` | `AquaClean Mera Comfort` | Model name |
| `{prefix}/peripheralDevice/information/initialOperationDate` | `31.05.2024` | Date first put into service |
| `{prefix}/peripheralDevice/information/SocVersions` | version string | SOC firmware version |

### Descale statistics

In both BLE modes the bridge reads filter status and descaling statistics in the first background session and refreshes each after 24 hours on the next scheduled poll. Failures keep the previous MQTT values and retry after 30 minutes on the next poll. No extra connection is opened. Paused polling delays refresh until polling resumes. Manual reads via `/data/filter-status` and `/data/statistics-descale` remain available. Filter fields under `{prefix}/peripheralDevice/information/filterStatus/` are `daysUntilFilterChange`, `lastFilterReset`, `filterResetCount` and `nextFilterChange`.

| Topic | Example value | Description |
|-------|---------------|-------------|
| `{prefix}/peripheralDevice/information/descaleStatistics/daysUntilNextDescale` | `61` | Days until next scheduled descale |
| `{prefix}/peripheralDevice/information/descaleStatistics/daysUntilShowerRestricted` | `14` | Days until shower function is restricted |
| `{prefix}/peripheralDevice/information/descaleStatistics/showerCyclesUntilConfirmation` | `1` | Shower cycles remaining before confirmation required |
| `{prefix}/peripheralDevice/information/descaleStatistics/numberOfDescaleCycles` | `2` | Total number of completed descale cycles |
| `{prefix}/peripheralDevice/information/descaleStatistics/dateTimeAtLastDescale` | `1745932224` | Unix timestamp of last descale (0 = never) |
| `{prefix}/peripheralDevice/information/descaleStatistics/unpostedShowerCycles` | `1` | Shower cycles not yet synced to the device counter |

---

## Subscribed topics (incoming)

The application subscribes to these topics and reacts to incoming messages.

### Commands

| Topic | Payload | Effect |
|-------|---------|--------|
| `{prefix}/peripheralDevice/control/toggleLidPosition` | any | Toggle lid open/closed |
| `{prefix}/peripheralDevice/control/toggleAnal` | any | Toggle anal shower on/off |

### Connection control

| Topic | Payload | Effect |
|-------|---------|--------|
| `{prefix}/centralDevice/control/connect` | any | Request BLE connect |
| `{prefix}/centralDevice/control/disconnect` | any | Request BLE disconnect (persistent mode) |

### ESP32 proxy control (when `[ESPHOME] host` is configured)

| Topic | Payload | Effect |
|-------|---------|--------|
| `{prefix}/esphomeProxy/control/connect` | any | Connect/reconnect the ESP32 API TCP connection |
| `{prefix}/esphomeProxy/control/disconnect` | any | Disconnect the ESP32 API TCP connection |
| `{prefix}/esphomeProxy/control/restart` | any | Reboot the ESP32 (requires `button: platform: restart` in ESPHome YAML) |

### Runtime configuration

| Topic | Payload | Effect |
|-------|---------|--------|
| `{prefix}/centralDevice/config/bleConnection` | `persistent` or `on-demand` | Switch BLE connection mode without restart |
| `{prefix}/centralDevice/config/pollInterval` | float (seconds) | Set poll interval; `0` disables background polling |
| `{prefix}/esphomeProxy/config/apiConnection` | `persistent` or `on-demand` | Switch ESP32 API TCP connection mode without restart |

---

## Example: monitor with MQTT Explorer

Subscribe to `Geberit/AquaClean/#` to see all published values in real time.

## Example: trigger lid toggle

```bash
mosquitto_pub -h YOUR_BROKER -t "Geberit/AquaClean/peripheralDevice/control/toggleLidPosition" -m "1"
```

## Example: switch to on-demand mode

```bash
mosquitto_pub -h YOUR_BROKER -t "Geberit/AquaClean/centralDevice/config/bleConnection" -m "on-demand"
```

## Example: set poll interval to 30 seconds

```bash
mosquitto_pub -h YOUR_BROKER -t "Geberit/AquaClean/centralDevice/config/pollInterval" -m "30"
```
