
import asyncio
import json
import logging

import paho.mqtt.client as mqtt_client
# sudo apt install python3-paho-mqtt
from concurrent.futures import TimeoutError as FutureTimeoutError
import threading
import time

from aquaclean_console_app.myEvent import myEvent   

logger = logging.getLogger(__name__)

class MqttService:
    def __init__(self, mqttConfig):
        self.mqttConfig = mqttConfig
        self.aquaclean_loop = None
        self._stopping = threading.Event()
        # Only the application loop owns this latest-value-per-topic snapshot.
        self._retained_state = {}
        self._error_revisions = {}
        self._poll_error = None
        logger.trace(f"self.mqttConfig['topic']: {self.mqttConfig['topic']}")

        self.mqttc = mqtt_client.Client(mqtt_client.CallbackAPIVersion.VERSION2, self.mqttConfig['client'] + str(int(time.time())))
        self.mqttc.enable_logger()

        self.ToggleLidPosition       = myEvent.EventHandler()
        self.Connect                 = myEvent.EventHandler()
        self.ToggleAnal              = myEvent.EventHandler()
        self.ToggleLadyShower        = myEvent.EventHandler()
        self.ToggleDryer             = myEvent.EventHandler()
        self.ToggleOrientationLight  = myEvent.EventHandler()
        self.OrientationLightOff              = myEvent.EventHandler()
        self.OrientationLightOn               = myEvent.EventHandler()
        self.OrientationLightWhenApproached   = myEvent.EventHandler()
        self.ToggleOdourExtraction            = myEvent.EventHandler()
        self.OdourExtractionRunOn             = myEvent.EventHandler()
        self.Stop                             = myEvent.EventHandler()
        self.TriggerFlushManually    = myEvent.EventHandler()
        self.PrepareDescaling        = myEvent.EventHandler()
        self.ConfirmDescaling        = myEvent.EventHandler()
        self.CancelDescaling         = myEvent.EventHandler()
        self.PostponeDescaling       = myEvent.EventHandler()
        self.StartCleaningDevice     = myEvent.EventHandler()
        self.ExecuteNextCleaningStep = myEvent.EventHandler()
        self.StartLidPositionCalibration  = myEvent.EventHandler()
        self.LidPositionOffsetSave        = myEvent.EventHandler()
        self.LidPositionOffsetIncrement   = myEvent.EventHandler()
        self.LidPositionOffsetDecrement   = myEvent.EventHandler()
        self.SetBleConnection        = myEvent.EventHandler()
        self.SetEsphomeApiConnection = myEvent.EventHandler()
        self.SetPollInterval         = myEvent.EventHandler()
        self.Disconnect              = myEvent.EventHandler()
        self.ConnectESP32            = myEvent.EventHandler()
        self.DisconnectESP32         = myEvent.EventHandler()
        self.RestartESP32            = myEvent.EventHandler()
        self.ResetFilterCounter      = myEvent.EventHandler()
        self.SetProfileSetting       = myEvent.EventHandler()
        self.SetCommonSetting        = myEvent.EventHandler()


    async def start_async(self, aquaclean_loop):
        self.aquaclean_loop = aquaclean_loop
        self.mqttc.on_connect = self.on_connect
        self.mqttc.on_connect_fail = self.on_connect_fail
        self.mqttc.on_disconnect = self.on_disconnect
        self.mqttc.on_message = self.on_message
        self.mqttc.on_subscribe = self.on_subscribe
        self.mqttc.on_unsubscribe = self.on_unsubscribe
        self.mqttc.on_publish = self.on_publish
        self.mqttc.username_pw_set(
            self.mqttConfig.get("username"), self.mqttConfig.get("password")
        )
        try:
            self.mqttc.reconnect_delay_set(min_delay=1, max_delay=30)
            self.mqttc.connect_async(
                self.mqttConfig["server"], int(self.mqttConfig["port"]), 60
            )
            # Paho owns all connection attempts, including the very first one.
            result = self.mqttc.loop_start()
            if result != mqtt_client.MQTT_ERR_SUCCESS:
                logger.error("MQTT network loop could not start: %s", result)
        except Exception:
            logger.exception("MQTT initialization failed")

    def on_connect_fail(self, client, userdata):
        if not self._stopping.is_set():
            logger.warning("MQTT connection attempt failed; retrying")

    def on_subscribe(self, client, userdata, mid, reason_code_list, properties):
        for reason_code in reason_code_list:
            if reason_code.is_failure:
                logger.warning("Broker rejected MQTT subscription: %s", reason_code)
            else:
                logger.debug("Broker granted MQTT subscription QoS: %s", reason_code.value)

    def on_unsubscribe(self, client, userdata, mid, reason_code_list, properties):
        for reason_code in reason_code_list:
            if reason_code.is_failure:
                logger.warning("Broker rejected MQTT unsubscribe: %s", reason_code)

    def on_disconnect(self, client, userdata, disconnect_flags, reason_code, properties):
        if not self._stopping.is_set():
            logger.warning("MQTT disconnected (%s); retrying", reason_code)
        # Paho's network loop reconnects automatically.

    def on_connect(self, client, userdata, flags, reason_code, properties):
        if self._stopping.is_set():
            return
        if reason_code.is_failure:
            logger.warning("MQTT connection rejected: %s", reason_code)
            return
        logger.trace("mqtt, on_connect, reason_code: %s", reason_code)
        logger.trace("mqtt, on_connect, flags: %s", flags)
        logger.trace("mqtt, on_connect, userdata: %s", userdata)
        logger.trace("mqtt, on_connect, client: %s", client)
        logger.trace("mqtt, on_connect, properties: %s", properties)
        logger.info("### CONNECTED WITH SERVER ###")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/toggleLidPosition")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/toggleAnal")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/centralDevice/control/connect")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/centralDevice/control/disconnect")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/centralDevice/config/bleConnection")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/centralDevice/config/pollInterval")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/esphomeProxy/config/apiConnection")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/esphomeProxy/control/connect")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/esphomeProxy/control/disconnect")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/esphomeProxy/control/restart")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/toggleLadyShower")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/toggleDryer")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/toggleOrientationLight")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/orientationLightOff")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/orientationLightOn")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/orientationLightWhenApproached")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/toggleOdourExtraction")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/odourExtractionRunOn")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/stop")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/triggerFlushManually")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/prepareDescaling")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/confirmDescaling")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/cancelDescaling")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/postponeDescaling")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/startCleaningDevice")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/executeNextCleaningStep")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/startLidPositionCalibration")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/lidPositionOffsetSave")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/lidPositionOffsetIncrement")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/lidPositionOffsetDecrement")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/control/resetFilterCounter")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/config/profileSetting")
        self.mqttc.subscribe(f"{self.mqttConfig['topic']}/peripheralDevice/config/commonSetting")
        logger.info("MQTT subscriptions requested")
        # Serialize replay with regular publications on the application loop,
        # so an older snapshot cannot overwrite a newer value.
        if self.aquaclean_loop and not self.aquaclean_loop.is_closed():
            try:
                self.aquaclean_loop.call_soon_threadsafe(self._republish_state)
            except RuntimeError:
                if not self._stopping.is_set():
                    logger.warning("MQTT state replay could not be scheduled")

    def on_message(self, client, userdata, msg):
        if self._stopping.is_set():
            return
        # A retained action delivered on (re)subscription must not actuate
        # the device. Retained runtime configuration remains supported.
        action_prefix = self.mqttConfig["topic"] + "/"
        if msg.retain and msg.topic.startswith(action_prefix):
            suffix = msg.topic[len(action_prefix):]
            if "/control/" in suffix or suffix in (
                "peripheralDevice/config/profileSetting",
                "peripheralDevice/config/commonSetting",
            ):
                logger.warning("Ignoring retained MQTT action: %s", msg.topic)
                return
        logger.info("### RECEIVED APPLICATION MESSAGE ###")
        logger.trace(f"+ Topic = {msg.topic}")
        logger.trace(f"+ Payload = {msg.payload.decode()}")
        logger.trace(f"+ QoS = {msg.qos}")
        logger.trace(f"+ Retain = {msg.retain}")

        if msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/toggleLidPosition":
            self.handle_toggleLidPositionMessage()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/toggleAnal":
            self.handle_toggle_anal_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/toggleLadyShower":
            self.handle_toggle_lady_shower_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/toggleDryer":
            self.handle_toggle_dryer_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/toggleOrientationLight":
            self.handle_toggle_orientation_light_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/orientationLightOff":
            self._handle_event(self.OrientationLightOff)
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/orientationLightOn":
            self._handle_event(self.OrientationLightOn)
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/orientationLightWhenApproached":
            self._handle_event(self.OrientationLightWhenApproached)
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/toggleOdourExtraction":
            self._handle_event(self.ToggleOdourExtraction)
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/odourExtractionRunOn":
            self._handle_event(self.OdourExtractionRunOn)
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/stop":
            self._handle_event(self.Stop)
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/triggerFlushManually":
            self.handle_trigger_flush_manually_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/prepareDescaling":
            self.handle_prepare_descaling_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/confirmDescaling":
            self.handle_confirm_descaling_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/cancelDescaling":
            self.handle_cancel_descaling_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/postponeDescaling":
            self.handle_postpone_descaling_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/startCleaningDevice":
            self.handle_start_cleaning_device_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/executeNextCleaningStep":
            self.handle_execute_next_cleaning_step_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/startLidPositionCalibration":
            self.handle_start_lid_position_calibration_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/lidPositionOffsetSave":
            self.handle_lid_position_offset_save_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/lidPositionOffsetIncrement":
            self.handle_lid_position_offset_increment_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/lidPositionOffsetDecrement":
            self.handle_lid_position_offset_decrement_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/centralDevice/control/connect":
            self.handle_connect_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/centralDevice/control/disconnect":
            self.handle_disconnect_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/centralDevice/config/bleConnection":
            self.handle_set_ble_connection_message(msg.payload.decode().strip())
        elif msg.topic == f"{self.mqttConfig['topic']}/centralDevice/config/pollInterval":
            self.handle_set_poll_interval_message(msg.payload.decode().strip())
        elif msg.topic == f"{self.mqttConfig['topic']}/esphomeProxy/config/apiConnection":
            self.handle_set_esphome_api_connection_message(msg.payload.decode().strip())
        elif msg.topic == f"{self.mqttConfig['topic']}/esphomeProxy/control/connect":
            self.handle_esp32_connect_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/esphomeProxy/control/disconnect":
            self.handle_esp32_disconnect_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/esphomeProxy/control/restart":
            self.handle_esp32_restart_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/control/resetFilterCounter":
            self.handle_reset_filter_counter_message()
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/config/profileSetting":
            self.handle_set_profile_setting_message(msg.payload.decode().strip())
        elif msg.topic == f"{self.mqttConfig['topic']}/peripheralDevice/config/commonSetting":
            self.handle_set_common_setting_message(msg.payload.decode().strip())


    def _handle_event(self, event_handler):
        """Fire an event handler on the asyncio loop (shared pattern for all control messages)."""
        for handler in event_handler.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_toggleLidPositionMessage(self):
        logger.trace("in handle_toggleLidPositionMessage")

        for handler in self.ToggleLidPosition.get_handlers():
            # https://stackoverflow.com/questions/57329801/python-asyncio-runtimeerror-non-thread-safe-operation-invoked-on-an-event-loop
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_connect_message(self):
        logger.trace("in handle_connect_message")
        for handler in self.Connect.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_toggle_anal_message(self):
        logger.trace("in handle_toggle_anal_message")
        for handler in self.ToggleAnal.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_toggle_dryer_message(self):
        logger.trace("in handle_toggle_dryer_message")
        for handler in self.ToggleDryer.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_toggle_lady_shower_message(self):
        logger.trace("in handle_toggle_lady_shower_message")
        for handler in self.ToggleLadyShower.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_toggle_orientation_light_message(self):
        logger.trace("in handle_toggle_orientation_light_message")
        for handler in self.ToggleOrientationLight.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_trigger_flush_manually_message(self):
        logger.trace("in handle_trigger_flush_manually_message")
        for handler in self.TriggerFlushManually.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_prepare_descaling_message(self):
        logger.trace("in handle_prepare_descaling_message")
        for handler in self.PrepareDescaling.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_confirm_descaling_message(self):
        logger.trace("in handle_confirm_descaling_message")
        for handler in self.ConfirmDescaling.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_cancel_descaling_message(self):
        logger.trace("in handle_cancel_descaling_message")
        for handler in self.CancelDescaling.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_postpone_descaling_message(self):
        logger.trace("in handle_postpone_descaling_message")
        for handler in self.PostponeDescaling.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_start_cleaning_device_message(self):
        logger.trace("in handle_start_cleaning_device_message")
        for handler in self.StartCleaningDevice.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_execute_next_cleaning_step_message(self):
        logger.trace("in handle_execute_next_cleaning_step_message")
        for handler in self.ExecuteNextCleaningStep.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_start_lid_position_calibration_message(self):
        logger.trace("in handle_start_lid_position_calibration_message")
        for handler in self.StartLidPositionCalibration.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_lid_position_offset_save_message(self):
        logger.trace("in handle_lid_position_offset_save_message")
        for handler in self.LidPositionOffsetSave.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_lid_position_offset_increment_message(self):
        logger.trace("in handle_lid_position_offset_increment_message")
        for handler in self.LidPositionOffsetIncrement.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_lid_position_offset_decrement_message(self):
        logger.trace("in handle_lid_position_offset_decrement_message")
        for handler in self.LidPositionOffsetDecrement.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_disconnect_message(self):
        logger.trace("in handle_disconnect_message")
        for handler in self.Disconnect.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_set_ble_connection_message(self, value: str):
        logger.trace(f"in handle_set_ble_connection_message: {value!r}")
        for handler in self.SetBleConnection.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(value), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_set_esphome_api_connection_message(self, value: str):
        logger.trace(f"in handle_set_esphome_api_connection_message: {value!r}")
        for handler in self.SetEsphomeApiConnection.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(value), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_esp32_connect_message(self):
        logger.trace("in handle_esp32_connect_message")
        for handler in self.ConnectESP32.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_esp32_disconnect_message(self):
        logger.trace("in handle_esp32_disconnect_message")
        for handler in self.DisconnectESP32.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_esp32_restart_message(self):
        logger.trace("in handle_esp32_restart_message")
        for handler in self.RestartESP32.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_reset_filter_counter_message(self):
        logger.trace("in handle_reset_filter_counter_message")
        for handler in self.ResetFilterCounter.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_set_profile_setting_message(self, payload: str):
        """Payload: JSON {"setting_id": <int>, "value": <int>}"""
        import json
        logger.trace(f"in handle_set_profile_setting_message: {payload!r}")
        try:
            data = json.loads(payload)
            setting_id = int(data["setting_id"])
            value = int(data["value"])
        except (json.JSONDecodeError, KeyError, ValueError, TypeError) as e:
            logger.warning(f"Invalid profile setting MQTT payload {payload!r}: {e}")
            return
        for handler in self.SetProfileSetting.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(setting_id, value), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_set_common_setting_message(self, payload: str):
        """Payload: JSON {"setting_id": <int>, "value": <int>}"""
        import json
        logger.trace(f"in handle_set_common_setting_message: {payload!r}")
        try:
            data = json.loads(payload)
            setting_id = int(data["setting_id"])
            value = int(data["value"])
        except (json.JSONDecodeError, KeyError, ValueError, TypeError) as e:
            logger.warning(f"Invalid common setting MQTT payload {payload!r}: {e}")
            return
        for handler in self.SetCommonSetting.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(setting_id, value), self.aquaclean_loop)
            self._wait_for_handler(future)

    def handle_set_poll_interval_message(self, value: str):
        logger.trace(f"in handle_set_poll_interval_message: {value!r}")
        try:
            interval = float(value)
        except ValueError:
            logger.warning(f"Invalid poll interval from MQTT: {value!r}")
            return
        for handler in self.SetPollInterval.get_handlers():
            if self._stopping.is_set():
                return
            future = asyncio.run_coroutine_threadsafe(handler(interval), self.aquaclean_loop)
            self._wait_for_handler(future)


    def _wait_for_handler(self, future):
        """Preserve command ordering without blocking MQTT shutdown."""
        while not self._stopping.is_set():
            try:
                future.result(timeout=0.2)
                return
            except FutureTimeoutError:
                if future.done():
                    # The handler itself raised TimeoutError.
                    logger.warning("MQTT command timed out")
                    return
            except Exception:
                logger.exception("MQTT command handler failed")
                return
        future.cancel()

    async def stop(self):
        """Disconnect and join the network thread off the application loop."""
        self._stopping.set()
        await asyncio.to_thread(self._stop_network)

    def _stop_network(self):
        try:
            self.mqttc.disconnect()
        except Exception:
            logger.exception("MQTT disconnect failed during shutdown")
        finally:
            self.mqttc.loop_stop()
        logger.info("### MQTT STOPPED ###")

    def _publish_retained(self, topic, value):
        if self._stopping.is_set() or not self.mqttc.is_connected():
            return
        try:
            result = self.mqttc.publish(topic, value, retain=True)
            if result.rc != mqtt_client.MQTT_ERR_SUCCESS:
                logger.debug("MQTT publish failed for %s: %s", topic, result.rc)
        except Exception:
            logger.exception("MQTT publish failed for %s", topic)

    def _republish_state(self):
        if self._stopping.is_set() or not self.mqttc.is_connected():
            return
        for topic, value in self._retained_state.items():
            self._publish_retained(topic, value)
        logger.info("MQTT retained state replay requested (%d topics)", len(self._retained_state))

    def command_failure(self, command, error):
        """One-shot response. Never replay a command failure as current state."""
        if self._stopping.is_set() or not self.mqttc.is_connected():
            return
        try:
            self.mqttc.publish(f"{self.mqttConfig['topic']}/centralDevice/commandFailure",
                               json.dumps({"command": command, "detail": getattr(error, "detail", str(error))},
                                          default=str), retain=False)
        except Exception:
            logger.exception("Could not report MQTT command failure")

    def error_revision(self, topic):
        return self._error_revisions.get(topic, 0)

    async def send_poll_error(self, topic, payload):
        """Remember the exact publication so recovery cannot clear another fault."""
        await self.send_data_async(topic, payload)
        self._poll_error = (topic, payload)

    async def clear_poll_error(self):
        if self._poll_error is None:
            return
        topic, payload = self._poll_error
        self._poll_error = None
        if self._retained_state.get(topic) is payload:
            from aquaclean_console_app.ErrorCodes import ErrorManager
            await self.send_data_async(topic, ErrorManager.clear_error())

    async def send_data_async(self, topic, value):
        # All callers publish retained state/discovery (not commands). Keep
        # only the latest value per topic, including empty retained deletions.
        if self._stopping.is_set():
            return
        if topic.endswith("/error"):
            self._error_revisions[topic] = self.error_revision(topic) + 1
        self._retained_state[topic] = value
        self._publish_retained(topic, value)

    def on_publish(self, client, userdata, mid, reason_code, properties):
        # reason_code and properties will only be present in MQTTv5. It's always unset in MQTTv3
        logger.trace("Publishing...")


