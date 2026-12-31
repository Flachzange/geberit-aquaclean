"""Run the request code with a fake frame transport and no BLE adapter."""
import ast
import asyncio
from binascii import hexlify
from pathlib import Path
import pprint
import unittest
from unittest.mock import AsyncMock, Mock


def client():
    path = Path(__file__).parents[1] / "aquaclean_console_app/aquaclean_core/Clients/AquaCleanBaseClient.py"
    tree = ast.parse(path.read_text())
    methods = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)
               and n.name in ("send_request", "_exchange")]
    namespace = dict(asyncio=asyncio, hexlify=hexlify, logger=Mock(), utils=Mock(),
                     pprint=pprint, BLEPeripheralTimeoutError=TimeoutError)
    exec(compile(ast.Module(methods, []), str(path), "exec"), namespace)
    obj = type("Client", (), {m.name: namespace[m.name] for m in methods})()
    obj._request_lock = asyncio.Lock()
    obj._transaction_event = asyncio.Event()
    obj._threads = lambda: []
    obj.build_payload = lambda call: b"x"
    obj.message_service = Mock()
    obj.message_service.build_message.return_value.serialize.return_value = bytes(38)
    obj.frame_factory = Mock()
    frame = obj.frame_factory.BuildSingleFrame.return_value
    frame.Payload = b"x"
    frame.serialize.return_value = b"x"
    obj.frame_service = AsyncMock()
    obj.bluetooth_le_connector = AsyncMock()
    return obj


class Transactions(unittest.IsolatedAsyncioTestCase):
    async def test_failed_write_does_not_block_next_request(self):
        for continuation in (False, True):
            obj = client()
            writer = (obj.bluetooth_le_connector.send_message_cons if continuation
                      else obj.frame_service.send_frame_async)
            writer.side_effect = ConnectionResetError("BLE write")
            with self.assertRaises(ConnectionResetError):
                await obj.send_request("first", continuation)
            obj.frame_service.send_frame_async.side_effect = lambda _: obj._transaction_event.set()
            result = await asyncio.wait_for(obj.send_request("second"), 1)
            self.assertEqual(result, "second")

    async def test_cancel_releases_waiter_and_preserves_serialization(self):
        obj = client()
        started = asyncio.Event()

        async def send(frame):
            if not started.is_set():
                started.set()
                await asyncio.Event().wait()
            obj._transaction_event.set()

        obj.frame_service.send_frame_async.side_effect = send
        first = asyncio.create_task(obj.send_request("first"))
        await asyncio.wait_for(started.wait(), 1)
        second = asyncio.create_task(obj.send_request("second"))
        await asyncio.sleep(0)
        obj.frame_service.send_frame_async.assert_awaited_once()
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        self.assertEqual(await asyncio.wait_for(second, 1), "second")
