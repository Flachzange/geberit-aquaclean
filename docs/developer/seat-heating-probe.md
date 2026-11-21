# Isolated Mera seat-heating probe

The goal is to determine whether a Mera Comfort can heat its seat **without a
person in its proximity range**. A procedure response is not evidence of heat.
This branch adds standalone tools, with no bridge/API/MQTT changes.

## What the sources establish

The existing vendor-derived enum `bluetooth_le/LE/dp_ids.py` already contains:

| Identifier | Value | Meaning / limitation |
|---|---:|---|
| `DP_START_STOP_SEAT_HEATING` | 1011 | Firmware DPID; no proven access through Mera's procedure protocol |
| `DP_SEAT_HEATING_STATUS` | 1010 | Firmware status DPID; same limitation |
| `AC_CMD_SEAT_HEATING` | 65559 | AquaClean application identifier; model restrictions not available here |
| `AC_CMD_TOGGLE_ANAL_SHOWER` | 65540 | Known procedure command 0 |
| `AC_CMD_ORIENTATION_LIGHT` | 65560 | Known procedure command 20, Sela only |

For the known commands, subtracting 65540 gives the procedure command byte.
Applying that pattern to 65559 suggests **19**. This is an **inference**, not
verification against the manufacturer's command definition or a real capture.
The probe labels it experimental; the production Commands enum is unchanged.
It must not be presented as a confirmed heating command or capability query.

Sources inspected:

- [Local identifier enum](../../aquaclean_console_app/bluetooth_le/LE/dp_ids.py)
- [Known procedure commands](../../aquaclean_console_app/aquaclean_core/Clients/Commands.py)
- [Model restrictions](model-feature-matrix.md): profile setting 11 is Tuma-only;
  profile setting 7 is the stored Mera seat temperature, not a heating trigger.
- [dwd1 identifier list](https://github.com/dwd1/geberit_toilet/blob/main/custom_components/geberit_toilet/dpid.py)
  contains the same identifiers; it does not establish their availability on Mera.

## Run on TrueNAS / Docker

Place `seat-heating-probe.py` and `seat-heating-probe-docker.sh` together. The
runner automatically selects the bridge if exactly one running container has
`geberit` and `aquaclean` in its name. Otherwise pass the exact name as a second
argument, e.g. `bash seat-heating-probe-docker.sh inspect CONTAINER_NAME`.

Read-only inspection:

```bash
bash seat-heating-probe-docker.sh inspect
```

The runner uses the **already installed Docker image**, copies the actual
package `config.ini` to a private temporary directory, stops the bridge to avoid
competing BLE clients, and starts a separate probe container. It restarts the
bridge and removes the temporary configuration on exit. Existing settings and
image selection are preserved. The probe container uses host networking to
reach the configured ESPHome proxy. Use this runner on the TrueNAS Docker host.
It requires Bash and Docker; it does not require a checkout or a new image.

Inspection reads identification, stored profile-0 setting 7, and SPL indices
0–7. It does **not** enumerate supported commands: Mera has no implemented
command-inventory query. A successful inspection means only that these reads
worked. The probe rejects Ble20 devices rather than sending Mera procedures to
them. No write is made in inspection mode. SPL parsing accepts complete declared
records followed by zero padding (observed on HB2503EU354357); truncated records,
wrong index echoes, and nonzero trailing data are rejected.

For the actual experiment, use the normal controls to ensure seat temperature
is already above 0. Leave the proximity range and allow normal heating to cease.
Observe the idle electrical consumption if available. Then:

```bash
bash seat-heating-probe-docker.sh try
```

The probe checks the Mera Comfort article prefix 146.21, temperature 1–5, and
idle SPL state. It sends candidate command 19 **once**, waits 60 seconds, and
attempts the known general Stop command 3 over a fresh connection. Ctrl+C also
ends the wait and initiates this cleanup. A lost response does not cause a
repeat of candidate 19. There is no automatic second toggle: its meaning and
effect are not confirmed. The cleanup Stop's effect on seat heating is also
unproven; if heat continues, switch the WC off using its normal power switch.

The tool records UTC JSON lines in `aquaclean-seat-heating-*.jsonl` in the
current host directory. It includes the raw replies and before/after stored
temperature. A failed/malformed baseline prevents the candidate write.
No stored settings, calibration values, firmware, or control gains are written.

The general Stop can also be requested separately:

```bash
bash seat-heating-probe-docker.sh stop
```

## Interpretation

| Observation | Conclusion |
|---|---|
| Seat warms / sustained extra consumption while nobody is nearby | Evidence that the candidate can trigger heating; distinguish seat warmth from water heating |
| Procedure response, no observed heating | Inconclusive: could be ignored, unsupported, gated, or have another meaning |
| Timeout | Transport or application result uncertain; not proof of unsupported heating |
| Read-only inspection works | Connection/baseline works; says nothing about command 19 support |
| Stored temperature changes | A side effect; do not classify the candidate as a pure heater start |

Do not use a mock result as physical heating evidence. Real-device results are
still required. These tools have not been run against the user's WC.
