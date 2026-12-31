"""Exercise the actual MQTT cache without requiring a broker or BLE stack."""
import asyncio
import json
import unittest
from unittest.mock import Mock, patch

from aquaclean_console_app.ErrorCodes import ErrorManager, E0003, E7002


def mqtt_service():
    # Keep optional transport dependencies local to this test.
    import sys
    paho = Mock()
    paho.mqtt.client.MQTT_ERR_SUCCESS = 0
    with patch.dict(sys.modules, {"paho": paho, "paho.mqtt": paho.mqtt,
                                  "paho.mqtt.client": paho.mqtt.client}):
        from aquaclean_console_app.MqttService import MqttService
    service = MqttService.__new__(MqttService)
    service._stopping = asyncio.Event()
    service._poll_error = None
    service._retained_state = {}
    service._error_revisions = {}
    service.mqttc = Mock()
    service.mqttc.publish.return_value.rc = 0
    return service


class Recovery(unittest.IsolatedAsyncioTestCase):
    def test_firmware_success_explicitly_clears_error(self):
        result = {"error": None, "update_available": False}
        before = {"error": "curl failed"}
        self.assertEqual(json.loads(ErrorManager.firmware_mqtt_payload(before)), before)
        self.assertEqual(json.loads(ErrorManager.firmware_mqtt_payload(result)),
                         {"error": "", "update_available": False})
        self.assertIsNone(result["error"])

    async def test_recovery_replay_and_new_failure(self):
        mqtt = mqtt_service()
        topic = "test/centralDevice/error"
        for code in (E0003, E7002):
            mqtt.mqttc.reset_mock()
            await mqtt.send_poll_error(topic, ErrorManager.to_json(code))
            await mqtt.clear_poll_error()
            await mqtt.clear_poll_error()
            self.assertEqual(mqtt.mqttc.publish.call_count, 2)
            mqtt._republish_state()
            call = mqtt.mqttc.publish.call_args
            self.assertTrue(call.kwargs["retain"])
            data = json.loads(call.args[1])
            self.assertEqual(data["code"], "E0000")
            for key in ("timestamp", "hint", "doc_url"):
                self.assertEqual(data[key], "")

    async def test_never_clear_newer_publication_or_proxy(self):
        mqtt = mqtt_service()
        topic = "test/centralDevice/error"
        await mqtt.send_poll_error(topic, ErrorManager.to_json(E0003))
        await mqtt.send_data_async(topic, "another error")
        await mqtt.send_data_async("test/esphomeProxy/error", "offline")
        await mqtt.clear_poll_error()
        self.assertEqual(mqtt._retained_state, {
            topic: "another error", "test/esphomeProxy/error": "offline"})

    async def test_pending_poll_cannot_overwrite_newer_fault(self):
        from aquaclean_console_app.ErrorCodes import E0010
        from aquaclean_console_app.IncidentReporting import IncidentReporting
        mqtt = mqtt_service()
        now = 0
        report = IncidentReporting(mqtt, "test", clock=lambda: now)
        await report.failed(E0003, {})
        await report.failed(E0003, {})
        topic = "test/centralDevice/error"
        await mqtt.send_data_async(topic, ErrorManager.to_json(E0010))
        now = 60
        await report.active["centralDevice"].timer
        await report.recovered("centralDevice")
        self.assertEqual(json.loads(mqtt._retained_state[topic])["code"], "E0010")

    async def test_unexpected_error_replaces_previous_poll_error_once(self):
        from aquaclean_console_app.IncidentReporting import IncidentReporting
        mqtt = mqtt_service()
        now = 0
        report = IncidentReporting(mqtt, "test", clock=lambda: now)
        await report.failed(E0003, {})
        await report.failed(E0003, {})
        now = 60
        await report.active["centralDevice"].timer
        await report.failed(E7002, {"stage": "poll"})
        await report.failed(E7002, {"stage": "poll"})
        await report.recovered("centralDevice")
        codes = [json.loads(c.args[1])["code"] for c in mqtt.mqttc.publish.call_args_list
                 if c.args[0].endswith("/error")]
        self.assertEqual(codes, ["E0003", "E7002", "E0000"])

    async def test_persistent_poll_completion_clears_published_error(self):
        import ast
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        tree = ast.parse((Path(__file__).parents[1] / "aquaclean_console_app/main.py").read_text())
        methods = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)}
        self.assertNotIn("ErrorManager.clear_error()", ast.unparse(methods["_run_service"]))
        ns = {"esphome_host": None, "ManualReconnectRequested": RuntimeError}
        exec(compile(ast.Module([methods["_on_poll_done"]], []), "main.py", "exec"), ns)
        mqtt = mqtt_service()
        topic = "test/centralDevice/error"
        from aquaclean_console_app.IncidentReporting import IncidentReporting
        incidents = IncidentReporting(mqtt, "test", "DEBUG")
        service = SimpleNamespace(incidents=incidents, device_state={}, mqtt_service=mqtt, client=Mock(),
                                  maintenance=AsyncMock(), record_poll_stats=None, on_state_updated=None)
        await incidents.failed(E0003, {"stage": "device_response"})
        await ns["_on_poll_done"](service, 30)
        self.assertEqual(json.loads(mqtt._retained_state[topic])["code"], "E0000")
