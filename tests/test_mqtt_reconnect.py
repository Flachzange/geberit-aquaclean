import asyncio
import logging
import shutil
import socket
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import paho.mqtt.client as mqtt
import pytest

from aquaclean_console_app.MqttService import MqttService


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(logging.Logger, "trace", logging.Logger.debug, raising=False)
    client = Mock()
    client.loop_start.return_value = mqtt.MQTT_ERR_SUCCESS
    client.publish.return_value.rc = mqtt.MQTT_ERR_SUCCESS
    client.is_connected.return_value = False
    monkeypatch.setattr(mqtt, "Client", Mock(return_value=client))
    instance = MqttService({
        "client": "test", "server": "localhost", "port": "1883", "topic": "test",
    })
    return instance, client


@pytest.mark.asyncio
async def test_start_does_not_require_reachable_broker(service):
    instance, client = service
    client.connect.side_effect = OSError("connection refused")
    await instance.start_async(asyncio.get_running_loop())
    client.connect.assert_not_called()
    client.connect_async.assert_called_once_with("localhost", 1883, 60)
    client.reconnect_delay_set.assert_called_once_with(min_delay=1, max_delay=30)
    client.loop_start.assert_called_once()
    assert client.on_disconnect == instance.on_disconnect
    client.on_connect_fail(client, None)
    client.on_disconnect(client, None, None, "network lost", None)
    client.reconnect.assert_not_called()


@pytest.mark.asyncio
async def test_reconnect_replays_only_latest_retained_values(service):
    instance, client = service
    await instance.start_async(asyncio.get_running_loop())
    await instance.send_data_async("test/info", "startup")
    await instance.send_data_async("test/state", "old")
    await instance.send_data_async("test/state", "latest")
    await instance.send_data_async("test/obsolete", "")
    client.publish.assert_not_called()
    client.is_connected.return_value = True
    ok = SimpleNamespace(is_failure=False)
    instance.on_connect(client, None, None, ok, None)
    await asyncio.sleep(0)
    assert client.subscribe.called
    assert {call.args for call in client.publish.call_args_list} == {
        ("test/info", "startup"), ("test/state", "latest"), ("test/obsolete", ""),
    }
    assert all(call.kwargs == {"retain": True} for call in client.publish.call_args_list)

    client.publish.reset_mock()
    client.subscribe.reset_mock()
    client.is_connected.return_value = False
    instance.on_disconnect(client, None, None, "network lost", None)
    await instance.send_data_async("test/state", "offline")
    client.publish.assert_not_called()
    client.is_connected.return_value = True
    instance.on_connect(client, None, None, ok, None)
    # A new value arrives before the scheduled replay.
    await instance.send_data_async("test/state", "newest")
    await asyncio.sleep(0)
    assert client.subscribe.called
    state_values = [c.args[1] for c in client.publish.call_args_list if c.args[0] == "test/state"]
    assert state_values == ["newest", "newest"]
    assert ("test/info", "startup") in [c.args for c in client.publish.call_args_list]


@pytest.mark.asyncio
async def test_rejected_connack_does_not_subscribe_or_replay(service):
    instance, client = service
    await instance.start_async(asyncio.get_running_loop())
    await instance.send_data_async("test/state", "value")
    instance.on_connect(client, None, None, SimpleNamespace(is_failure=True), None)
    await asyncio.sleep(0)
    client.subscribe.assert_not_called()
    client.publish.assert_not_called()


def test_retained_actions_are_not_executed_but_runtime_config_is(service):
    instance, _ = service
    instance.handle_toggleLidPositionMessage = Mock()
    instance.handle_set_profile_setting_message = Mock()
    instance.handle_set_poll_interval_message = Mock()
    instance.on_message(None, None, SimpleNamespace(
        topic="test/peripheralDevice/control/toggleLidPosition", retain=True, payload=b"",
    ))
    instance.on_message(None, None, SimpleNamespace(
        topic="test/peripheralDevice/config/profileSetting", retain=True, payload=b"{}",
    ))
    instance.handle_toggleLidPositionMessage.assert_not_called()
    instance.handle_set_profile_setting_message.assert_not_called()
    instance.on_message(None, None, SimpleNamespace(
        topic="test/centralDevice/config/pollInterval", retain=True, payload=b"5",
        qos=0,
    ))
    instance.handle_set_poll_interval_message.assert_called_once_with("5")
    instance.on_message(None, None, SimpleNamespace(
        topic="test/peripheralDevice/control/toggleLidPosition", retain=False,
        payload=b"", qos=0,
    ))
    instance.handle_toggleLidPositionMessage.assert_called_once()


@pytest.mark.asyncio
async def test_stop_disconnects_before_join_and_disables_replay(service):
    instance, client = service
    await instance.start_async(asyncio.get_running_loop())
    await instance.send_data_async("test/state", "value")
    await instance.stop()
    names = [call[0] for call in client.mock_calls]
    assert names.index("disconnect") < names.index("loop_stop")
    client.is_connected.return_value = True
    instance.on_connect(client, None, None, SimpleNamespace(is_failure=False), None)
    instance._republish_state()
    await instance.send_data_async("test/state", "after stop")
    client.subscribe.assert_not_called()
    client.publish.assert_not_called()
    client.reconnect.assert_not_called()


async def _until(predicate, timeout=40, description="MQTT condition"):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            pytest.fail(f"Timed out waiting for {description}")
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("mosquitto") is None, reason="requires mosquitto")
async def test_real_broker_late_start_and_restart(tmp_path, monkeypatch):
    """Exercise real Paho networking without BLE hardware or FHEM."""
    monkeypatch.setattr(logging.Logger, "trace", logging.Logger.debug, raising=False)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    broker_log = tmp_path / "mosquitto.log"
    instance = MqttService({
        "client": "bridge-test", "server": "127.0.0.1",
        "port": str(port), "topic": "test",
    })
    connection_failed = asyncio.Event()
    original_on_connect_fail = instance.on_connect_fail
    loop = asyncio.get_running_loop()

    def on_connect_fail(client, userdata):
        original_on_connect_fail(client, userdata)
        loop.call_soon_threadsafe(connection_failed.set)

    instance.on_connect_fail = on_connect_fail
    instance.handle_toggleLidPositionMessage = Mock()
    broker = None

    async def start_broker():
        nonlocal broker
        # Without a config file, Mosquitto 2.x uses a local-only listener,
        # permits anonymous local clients and disables persistence. Avoid
        # config-file access issues under distro AppArmor profiles.
        with broker_log.open("ab") as output:
            broker = subprocess.Popen(
                [shutil.which("mosquitto"), "-p", str(port), "-v"],
                stdout=output, stderr=subprocess.STDOUT,
            )

        def broker_ready():
            if broker.poll() is not None:
                pytest.fail(
                    f"Mosquitto exited with status {broker.returncode}:\n"
                    + broker_log.read_text(errors="replace")
                )
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    return True
            except OSError:
                return False

        await _until(broker_ready, timeout=5, description="Mosquitto TCP listener")
        return broker

    async def stop_broker(process):
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                await asyncio.to_thread(process.wait, 5)
            except subprocess.TimeoutExpired:
                process.kill()
                await asyncio.to_thread(process.wait, 5)

    async def verify_retained(expected):
        received = {}
        observer = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        def on_connect(client, userdata, flags, reason_code, properties):
            if not reason_code.is_failure:
                client.subscribe("test/#")

        def on_message(client, userdata, message):
            loop.call_soon_threadsafe(
                received.__setitem__, message.topic, message.payload.decode()
            )

        observer.on_connect = on_connect
        observer.on_message = on_message
        observer.connect_async("127.0.0.1", port, 60)
        observer.loop_start()
        try:
            await _until(lambda: all(received.get(k) == v for k, v in expected.items()))
            observer.publish("test/peripheralDevice/control/toggleLidPosition", "1")
            await _until(lambda: instance.handle_toggleLidPositionMessage.called)
            instance.handle_toggleLidPositionMessage.reset_mock()
        finally:
            observer.disconnect()
            await asyncio.to_thread(observer.loop_stop)

    try:
        await instance.start_async(loop)
        # The actual network thread must attempt a connection while no broker exists.
        await asyncio.wait_for(connection_failed.wait(), timeout=10)
        await instance.send_data_async("test/info", "startup")
        await instance.send_data_async("test/state", "obsolete")
        await instance.send_data_async("test/state", "latest")
        broker = await start_broker()
        await _until(instance.mqttc.is_connected, description="bridge MQTT connection")
        await verify_retained({"test/info": "startup", "test/state": "latest"})

        # The broker has no persistence, so reconnect must restore retained state.
        for value in ("recovered-once", "recovered-twice"):
            await stop_broker(broker)
            broker = None
            await _until(lambda: not instance.mqttc.is_connected(), description="bridge disconnect")
            await instance.send_data_async("test/state", value)
            broker = await start_broker()
            await _until(instance.mqttc.is_connected, description="bridge MQTT connection")
            await verify_retained({"test/info": "startup", "test/state": value})

        await stop_broker(broker)
        broker = None
        await _until(lambda: not instance.mqttc.is_connected(), description="bridge disconnect")
    finally:
        try:
            await instance.stop()
        finally:
            await stop_broker(broker)
            if broker_log.exists():
                print("Mosquitto log:\n" + broker_log.read_text(errors="replace"))
