import asyncio
import logging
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
