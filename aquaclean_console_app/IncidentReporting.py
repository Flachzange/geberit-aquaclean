"""MQTT incident policy. All entry points run on the bridge event loop."""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import time

from aquaclean_console_app.ErrorCodes import ErrorManager


def stamp():
    return datetime.now(timezone.utc).isoformat()


def evidence(connector, exc):
    """Snapshot the failed operation before teardown changes connection state."""
    client = getattr(connector, "client", None)
    stage = getattr(connector, "failure_stage", "unknown")
    if stage == "ble_connect" and getattr(client, "fetching_services", False):
        stage = "gatt_services"
    result = dict(getattr(connector, "observations", {}))
    result.update(stage=stage, observed_at=stamp(), exception=repr(exc))
    result["timeout"] = isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower()
    if type(exc).__name__ in ("BleakGATTProtocolError", "BluetoothGATTAPIError"):
        result["ble_response"] = repr(exc)
        # ATT read/write not permitted, unsupported request or invalid length.
        status = getattr(exc, "error_code", exc.args[0] if exc.args else None)
        result["permanent_ble_error"] = getattr(status, "value", status) in (2, 3, 6, 13)
    if getattr(client, "ble_failure", None):
        result["ble_response"] = client.ble_failure
    if getattr(connector, "esphome_host", None):
        # Only a direct socket/API error establishes a transport failure.
        # A later disconnect failure cannot reclassify the primary timeout.
        if isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)) or (
            type(exc).__module__.startswith("aioesphomeapi") and
            type(exc).__name__ in ("SocketClosedAPIError", "SocketAPIError", "ConnectionNotEstablishedAPIError")
        ):
            result["socket_failure"] = True
    if getattr(connector, "secondary", None):
        result["cleanup"] = connector.secondary
    return result


@dataclass
class Incident:
    first: dict
    latest: dict
    deadline: float
    sent: bool = False
    timer: asyncio.Task | None = None


class IncidentReporting:
    GRACE = 60

    def __init__(self, mqtt, prefix, level="WARNING", clock=time.monotonic):
        self.mqtt = mqtt
        self.prefix = prefix
        self.debug = level.strip().upper() == "DEBUG"
        self.clock = clock
        self.active = {}
        self.history = {}
        self.last_success = {}

    def close(self):
        for incident in self.active.values():
            if incident.timer:
                incident.timer.cancel()
        self.active.clear()

    async def diagnostics(self, leg):
        inc = self.active.get(leg)
        data = {"healthy": False if inc else (True if leg in self.last_success else None),
                "last_success": self.last_success.get(leg),
                "active": inc.latest if inc else None, "previous": self.history.get(leg)}
        await self.mqtt.send_data_async(f"{self.prefix}/{leg}/diagnostics", json.dumps(data))

    async def failed(self, code, observations, details=None):
        api = code.code in ("E1001", "E1002", "E2005")
        leg = "esphomeProxy" if api else "centralDevice"
        cause = "transport" if api else "unknown"
        if not api and observations.get("ble_response"):
            cause = "ble"
        payload = json.loads(ErrorManager.to_json(code, details))
        payload.update(stage=observations.get("stage", "api" if api else "unknown"),
                       cause=cause, evidence=observations)
        inc = self.active.get(leg)
        changed = inc is None or inc.latest["code"] != code.code
        if inc is None:
            inc = self.active[leg] = Incident(payload, payload, self.clock() + self.GRACE)
        inc.latest = payload
        # A specific negative GATT reply is actionable. A timeout alone isn't.
        delay = code.code in ("E0002", "E0003", "E1001") or (
            code.code == "E7002" and payload["stage"] in ("gatt_notify", "gatt_services")
            and observations.get("timeout"))
        if self.debug or not delay or observations.get("permanent_ble_error"):
            await self.escalate(leg, inc)
        elif not inc.sent and inc.timer is None:
            inc.timer = asyncio.create_task(self._wait(leg, inc))
        if changed or not api:
            await self.diagnostics(leg)

    async def _wait(self, leg, inc):
        await asyncio.sleep(max(0, inc.deadline - self.clock()))
        if self.active.get(leg) is inc:
            await self.escalate(leg, inc)

    async def escalate(self, leg, inc):
        if inc.sent or self.active.get(leg) is not inc:
            return
        inc.sent = True
        topic = f"{self.prefix}/{leg}/error"
        send = self.mqtt.send_poll_error if leg == "centralDevice" else self.mqtt.send_data_async
        # Keep richer evidence out of field-oriented active-error readings.
        active = {k: v for k, v in inc.latest.items() if k not in ("stage", "cause", "evidence")}
        await send(topic, json.dumps(active))

    async def recovered(self, leg):
        first = leg not in self.last_success
        self.last_success[leg] = stamp()
        inc = self.active.pop(leg, None)
        if inc:
            if inc.timer:
                inc.timer.cancel()
            self.history[leg] = {"first": inc.first, "last": inc.latest,
                                 "recovered_at": self.last_success[leg]}
            if inc.sent:
                if leg == "centralDevice":
                    await self.mqtt.clear_poll_error()
                else:
                    await self.mqtt.send_data_async(
                        f"{self.prefix}/{leg}/error", ErrorManager.clear_error())
        if first or inc:
            await self.diagnostics(leg)
