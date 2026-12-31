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
    revision: int
    attempts: int = 0
    published: str = ""
    timer: asyncio.Task | None = None
    transport_overlap: bool = False
    confirmed_ble: bool = False

    def stop_timer(self):
        if self.timer:
            self.timer.cancel()
        self.timer = None


class IncidentReporting:
    GRACE = 60
    RETRY = 15
    HEARTBEAT = 60

    def __init__(self, mqtt, prefix, level="WARNING", clock=time.monotonic):
        self.mqtt = mqtt
        self.prefix = prefix
        self.debug = level.strip().upper() == "DEBUG"
        self.clock = clock
        self.active = {}
        self.history = {}
        self.last_success = {}
        self.last_snapshot = {}
        self.polling_enabled = True

    def close(self):
        for incident in self.active.values():
            incident.stop_timer()
        self.active.clear()

    def set_polling(self, enabled):
        self.polling_enabled = enabled
        inc = self.active.get("centralDevice")
        if not enabled and inc and not inc.published:
            inc.stop_timer()
            # A pause is not proof of recovery. Require fresh evidence on resume.
            inc.attempts = 0

    def next_poll_delay(self, interval):
        inc = self.active.get("centralDevice")
        if self.polling_enabled and interval > 0 and inc and inc.attempts == 1 and not inc.published:
            retry_at = inc.deadline - self.GRACE + self.RETRY
            return min(interval, max(0.01, retry_at - self.clock()))
        return interval

    async def diagnostics(self, leg):
        inc = self.active.get(leg)
        data = {"healthy": False if inc else (True if leg in self.last_success else None),
                "last_success": self.last_success.get(leg),
                "active": inc.latest if inc else None, "previous": self.history.get(leg)}
        if inc:
            data.update(attempts=inc.attempts, transport_overlap=inc.transport_overlap)
        await self.mqtt.send_data_async(f"{self.prefix}/{leg}/diagnostics", json.dumps(data))
        self.last_snapshot[leg] = self.clock()

    def _revision(self, leg):
        return self.mqtt.error_revision(f"{self.prefix}/{leg}/error")

    async def failed(self, code, observations, details=None):
        api = code.code in ("E1001", "E1002", "E2005")
        leg = "esphomeProxy" if api else "centralDevice"
        cause = "transport" if api else ("ble" if observations.get("ble_response") else "unknown")
        payload = json.loads(ErrorManager.to_json(code, details))
        payload.update(stage=observations.get("stage", "api" if api else "unknown"),
                       cause=cause, evidence=observations)
        inc = self.active.get(leg)
        changed = inc is None or inc.latest["code"] != code.code
        if inc is None or not inc.attempts:
            inc = self.active[leg] = Incident(payload, payload, self.clock() + self.GRACE,
                                             self._revision(leg))
        inc.latest = payload
        inc.attempts += 1
        inc.confirmed_ble |= cause == "ble"
        if inc.confirmed_ble:
            inc.transport_overlap = False
        # Overlap groups notifications only. Keep the original cause and the
        # pending poll until a full poll succeeds or fails on a healthy API.
        poll = self.active.get("centralDevice")
        if poll and not poll.confirmed_ble:
            overlap = "esphomeProxy" in self.active
            if overlap and not poll.transport_overlap:
                poll.transport_overlap = True
                poll.stop_timer()
                if api:
                    await self.diagnostics("centralDevice")
            elif not api and not overlap:
                poll.transport_overlap = False

        transient = code.code in ("E0002", "E0003", "E1001") or (
            code.code == "E7002" and payload["stage"] in ("gatt_notify", "gatt_services")
            and observations.get("timeout"))
        urgent = not transient or observations.get("permanent_ble_error")
        if self.debug or urgent:
            await self.escalate(leg, inc, replace=urgent)
        elif not inc.published and not inc.transport_overlap and (api or self.polling_enabled):
            if self.clock() >= inc.deadline and (api or inc.attempts >= 2):
                await self.escalate(leg, inc)
            elif inc.timer is None:
                inc.timer = asyncio.create_task(self._wait(leg, inc))
        if changed or not api:
            await self.diagnostics(leg)

    async def _wait(self, leg, inc):
        await asyncio.sleep(max(0, inc.deadline - self.clock()))
        inc.timer = None
        if leg == "centralDevice" and (inc.attempts < 2 or inc.transport_overlap
                                        or not self.polling_enabled):
            return
        await self.escalate(leg, inc)

    async def escalate(self, leg, inc, replace=False):
        code = inc.latest["code"]
        if self.active.get(leg) is not inc or (inc.published and (not replace or inc.published == code)):
            return
        inc.stop_timer()
        if self._revision(leg) != inc.revision:
            return  # A newer independent publication owns this retained topic.
        topic = f"{self.prefix}/{leg}/error"
        send = self.mqtt.send_poll_error if leg == "centralDevice" else self.mqtt.send_data_async
        active = {k: v for k, v in inc.latest.items() if k not in ("stage", "cause", "evidence")}
        await send(topic, json.dumps(active))
        inc.published = code
        inc.revision = self._revision(leg)

    async def recovered(self, leg):
        first = leg not in self.last_success
        self.last_success[leg] = stamp()
        inc = self.active.pop(leg, None)
        if inc:
            inc.stop_timer()
            self.history[leg] = {"first": inc.first, "last": inc.latest,
                                 "recovered_at": self.last_success[leg]}
            if inc.published and self._revision(leg) == inc.revision:
                if leg == "centralDevice":
                    await self.mqtt.clear_poll_error()
                else:
                    await self.mqtt.send_data_async(
                        f"{self.prefix}/{leg}/error", ErrorManager.clear_error())
        if first or inc or self.clock() - self.last_snapshot.get(leg, 0) >= self.HEARTBEAT:
            await self.diagnostics(leg)
