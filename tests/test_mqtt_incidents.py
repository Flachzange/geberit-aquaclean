import asyncio
import ast
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from aquaclean_console_app.ErrorCodes import E0002, E0003, E1001, E1002, E7002
from aquaclean_console_app.IncidentReporting import IncidentReporting, evidence


class Incidents(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.mqtt = AsyncMock()
        self.mqtt.error_revision = Mock(return_value=0)
        self.now = 0
        self.report = IncidentReporting(self.mqtt, "test", clock=lambda: self.now)
        self.addCleanup(self.report.close)

    def errors(self):
        return [json.loads(c.args[1]) for c in self.mqtt.send_data_async.await_args_list
                if c.args[0].endswith("/error")]

    async def test_short_api_outage(self):
        await self.report.failed(E1001, {})
        await self.report.recovered("esphomeProxy")
        self.assertEqual(self.errors(), [])

    async def test_watchdog_escalates_without_ble_activity(self):
        await self.report.failed(E1001, {})
        self.now = 60
        await self.report.active["esphomeProxy"].timer
        await self.report.failed(E1001, {})
        await self.report.recovered("esphomeProxy")
        await self.report.recovered("esphomeProxy")
        self.assertEqual([e["code"] for e in self.errors()], ["E1001", "E0000"])

    async def test_debug_and_independent_recovery(self):
        self.report.debug = True
        await self.report.failed(E0003, {"stage": "device_response"})
        await self.report.failed(E1001, {})
        await self.report.recovered("esphomeProxy")
        self.mqtt.clear_poll_error.assert_not_awaited()
        self.mqtt.send_poll_error.assert_awaited_once()
        self.assertEqual([e["code"] for e in self.errors()], ["E1001", "E0000"])
        await self.report.recovered("centralDevice")
        self.mqtt.clear_poll_error.assert_awaited_once()

    async def test_alternating_failures_while_circuit_open(self):
        await self.report.failed(E0002, {"stage": "ble_scan"})
        timer = self.report.active["centralDevice"].timer
        self.now = 55
        await self.report.failed(E0003, {"stage": "ble_connect"})
        self.assertIs(timer, self.report.active["centralDevice"].timer)
        self.now = 60
        await timer
        await self.report.failed(E0002, {"stage": "ble_scan"})
        self.mqtt.send_poll_error.assert_awaited_once()
        self.assertEqual(json.loads(self.mqtt.send_poll_error.await_args.args[1])["code"], "E0003")
        await self.report.recovered("centralDevice")
        await self.report.recovered("centralDevice")
        self.mqtt.clear_poll_error.assert_awaited_once()
        self.assertIn("recovered_at", self.report.history["centralDevice"])

    async def test_discovery_no_spurious_clear(self):
        for count in (0, 9):
            await self.report.failed(E0002, {"stage": "ble_scan", "packets": count,
                                             "scan_seconds": 10, "target_match": False})
            await self.report.recovered("centralDevice")
            event = self.report.history["centralDevice"]["last"]
            self.assertEqual(event["cause"], "unknown")
            self.assertEqual(event["evidence"]["packets"], count)
        self.mqtt.send_poll_error.assert_not_awaited()
        self.mqtt.clear_poll_error.assert_not_awaited()

    async def test_notification_timeout_during_transport_interruption(self):
        # Exercise the actual registration boundary without loading BlueZ.
        path = Path(__file__).parents[1] / "aquaclean_console_app/bluetooth_le/LE/BluetoothLeConnector.py"
        fn = next(n for n in ast.walk(ast.parse(path.read_text()))
                  if isinstance(n, ast.AsyncFunctionDef) and n.name == "_register_notify")
        namespace = {}
        exec(compile(ast.Module([fn], []), str(path), "exec"), namespace)
        client = SimpleNamespace(start_notify=AsyncMock(side_effect=TimeoutError("handle 27")))
        connector = SimpleNamespace(client=client, observations={}, esphome_host="proxy",
                                    _subscribed_characteristics=[15, 19, 23], _on_data_received=Mock())
        with self.assertRaises(TimeoutError) as caught:
            await namespace["_register_notify"](connector, "27")
        obs = evidence(connector, caught.exception)
        obs["cleanup"] = [{"stage": "disconnect", "exception": "Connection reset by peer"}]
        await self.report.failed(E7002, obs)
        await self.report.recovered("esphomeProxy")
        event = self.report.active["centralDevice"].latest
        self.assertEqual((event["stage"], event["cause"]), ("gatt_notify", "unknown"))
        self.assertEqual(event["evidence"]["registered"], 3)
        self.assertIn("handle 27", event["evidence"]["exception"])
        self.assertIn("reset", event["evidence"]["cleanup"][0]["exception"])
        await self.report.recovered("centralDevice")
        self.mqtt.send_poll_error.assert_not_awaited()
        client.start_notify.side_effect = None
        await namespace["_register_notify"](connector, "27")
        self.assertEqual(connector.failure_stage, "device_response")

    async def test_immediate_generic_failure_and_confirmed_gatt_error(self):
        await self.report.failed(E7002, {"stage": "poll"})
        await self.report.recovered("centralDevice")
        await self.report.failed(E0003, {"stage": "gatt_notify", "ble_response": "invalid handle",
                                         "permanent_ble_error": True})
        self.assertEqual(self.mqtt.send_poll_error.await_count, 2)
        self.assertEqual(self.report.active["centralDevice"].latest["cause"], "ble")

    async def test_transport_interruption_at_ble_connect(self):
        connector = SimpleNamespace(failure_stage="ble_connect", esphome_host="proxy")
        obs = evidence(connector, ConnectionResetError("reset"))
        self.assertTrue(obs["socket_failure"])
        await self.report.failed(E1002, obs)
        self.assertEqual(self.report.active["esphomeProxy"].latest["cause"], "transport")
        self.mqtt.send_poll_error.assert_not_awaited()
        self.assertEqual(len(self.errors()), 1)

    async def test_unavailable_poll_does_not_open_an_incident(self):
        await self.report.diagnostics("centralDevice")
        payload = json.loads(self.mqtt.send_data_async.await_args.args[1])
        self.assertIsNone(payload["healthy"])
        self.assertFalse(self.report.active)
        self.mqtt.send_poll_error.assert_not_awaited()

    async def test_explicit_mqtt_failure_is_immediate_and_not_retained(self):
        path = Path(__file__).parents[1] / "aquaclean_console_app/MqttService.py"
        fn = next(n for n in ast.walk(ast.parse(path.read_text()))
                  if isinstance(n, ast.FunctionDef) and n.name == "command_failure")
        namespace = {"json": json}
        exec(compile(ast.Module([fn], []), str(path), "exec"), namespace)
        mqtt = SimpleNamespace(_stopping=asyncio.Event(), mqttConfig={"topic": "test"}, mqttc=Mock())
        namespace["command_failure"](mqtt, "toggle-lid", TimeoutError("no response"))
        mqtt.mqttc.publish.assert_called_once_with("test/centralDevice/commandFailure",
            json.dumps({"command": "toggle-lid", "detail": "no response"}), retain=False)

    async def test_api_healthy_with_negative_ble_callback(self):
        connector = SimpleNamespace(client=SimpleNamespace(ble_failure={"status": 19}),
                                    failure_stage="ble_connect", esphome_host="proxy")
        await self.report.recovered("esphomeProxy")
        await self.report.failed(E0003, evidence(connector, Exception("connection rejected")))
        self.assertEqual(self.report.active["centralDevice"].latest["cause"], "ble")
        self.assertNotIn("esphomeProxy", self.report.active)

    async def test_isolated_failure_at_120_seconds_requires_confirmation(self):
        await self.report.failed(E0003, {"stage": "device_response"})
        self.assertEqual(self.report.next_poll_delay(120), 15)
        self.assertEqual(self.report.next_poll_delay(10), 10)
        self.assertEqual(self.report.next_poll_delay(0), 0)
        self.now = 60
        await self.report.active["centralDevice"].timer
        self.mqtt.send_poll_error.assert_not_awaited()
        await self.report.recovered("centralDevice")
        self.assertEqual(self.report.next_poll_delay(120), 120)
        self.mqtt.clear_poll_error.assert_not_awaited()

    async def test_second_failure_after_deadline_is_reported_once(self):
        await self.report.failed(E0002, {})
        self.now = 60
        await self.report.active["centralDevice"].timer
        await self.report.failed(E0003, {})
        await self.report.failed(E0002, {})
        self.mqtt.send_poll_error.assert_awaited_once()

    async def test_paused_polling_cancels_pending_alarm(self):
        await self.report.failed(E0002, {})
        await self.report.failed(E0003, {})
        self.report.set_polling(False)
        self.now = 120
        await asyncio.sleep(0)
        self.report.set_polling(True)
        await self.report.failed(E0003, {})
        self.assertEqual(self.report.next_poll_delay(120), 15)
        self.mqtt.send_poll_error.assert_not_awaited()

    async def test_notify_timeout_then_api_outage_is_one_alarm(self):
        for _ in range(2):
            await self.report.failed(E7002, {"stage": "gatt_notify", "timeout": True,
                                              "cleanup": [{"exception": "connection reset"}]})
        await self.report.failed(E1001, {})
        self.now = 60
        await self.report.active["esphomeProxy"].timer
        self.assertEqual([x["code"] for x in self.errors()], ["E1001"])
        self.assertEqual(self.report.active["centralDevice"].latest["cause"], "unknown")
        await self.report.recovered("esphomeProxy")
        self.assertIn("centralDevice", self.report.active)
        await self.report.recovered("centralDevice")
        self.mqtt.send_poll_error.assert_not_awaited()
        self.mqtt.clear_poll_error.assert_not_awaited()

    async def test_confirmed_ble_rejection_survives_proxy_outage(self):
        await self.report.failed(E1001, {})
        await self.report.failed(E0003, {"ble_response": "invalid length", "permanent_ble_error": True})
        self.mqtt.send_poll_error.assert_awaited_once()

    async def test_snapshot_heartbeat(self):
        await self.report.recovered("centralDevice")
        self.now = 59
        await self.report.recovered("centralDevice")
        self.mqtt.send_data_async.assert_awaited_once()
        self.now = 60
        await self.report.recovered("centralDevice")
        self.assertEqual(self.mqtt.send_data_async.await_count, 2)

    async def test_real_poll_loop_retries_once_then_resumes_120_seconds(self):
        import time
        from aquaclean_console_app.IncidentReporting import stamp

        path = Path(__file__).parents[1] / "aquaclean_console_app/main.py"
        fn = next(n for n in ast.walk(ast.parse(path.read_text()))
                  if isinstance(n, ast.AsyncFunctionDef) and n.name == "_polling_loop")
        delays = []

        async def advance(waiter, timeout):
            waiter.close()
            delays.append(timeout)
            self.now += timeout
            if len(delays) == 1:
                raise TimeoutError
            raise asyncio.CancelledError

        ns = dict(time=time, logger=Mock(), esphome_host=None, E0003=E0003, stamp=stamp,
                  UnsupportedDeviceError=ValueError, ESPHomeConnectionError=ConnectionError,
                  ESPHomeDeviceNotFoundError=LookupError, BleakError=RuntimeError,
                  asyncio=SimpleNamespace(wait_for=advance, TimeoutError=TimeoutError,
                                          CancelledError=asyncio.CancelledError))
        exec(compile(ast.Module([fn], []), str(path), "exec"), ns)
        service = SimpleNamespace(incidents=self.report, mqttConfig={"topic": "test"},
                                  mqtt_service=self.mqtt, device_state={},
                                  _publish_poll_timing=AsyncMock())
        api = SimpleNamespace(service=service, _poll_interval=120, ble_connection="on-demand",
                              _shutdown_event=asyncio.Event(), _poll_wakeup=asyncio.Event(),
                              _fetch_state_and_info=Mock(), _publish_identification_to_mqtt=AsyncMock(),
                              _on_demand=AsyncMock(side_effect=[TimeoutError(), {}]),
                              rest_api=AsyncMock(), _poll_stats=Mock(),
                              _publish_performance_stats_mqtt=AsyncMock())
        await ns["_polling_loop"](api)
        self.assertEqual(delays, [15, 120])
        self.assertEqual(api._poll_interval, 120)
        self.assertEqual(api._on_demand.await_count, 2)
        self.mqtt.send_poll_error.assert_not_awaited()
        self.mqtt.clear_poll_error.assert_not_awaited()
