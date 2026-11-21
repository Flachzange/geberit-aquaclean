"""Verify experiment guards and Docker recovery, without claiming physical heat."""

import asyncio
from contextlib import redirect_stdout
import importlib.util
import io
import os
from pathlib import Path
import struct
import subprocess
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("seat_heating_probe", ROOT / "tools/seat-heating-probe.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class FakeSession:
    def __init__(self, busy=False, lost_response=False, disconnect_error=False):
        self.commands = []
        self.connections = []
        self.lost_response = lost_response
        self.disconnect_error = disconnect_error
        self.values = dict.fromkeys(range(8), 0)
        self.values[0] = int(busy)

    async def snapshot(self):
        return {"spl": self.values, "seat_temperature": 3}

    async def command(self, code):
        self.commands.append(code)
        if code == 19 and self.lost_response:
            raise TimeoutError("reply lost")

    async def close(self):
        self.connections.append("close")
        if self.disconnect_error:
            raise TimeoutError("disconnect failed")

    async def open(self):
        self.connections.append("open")


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    def test_spl_requires_complete_correct_indices(self):
        raw = bytes([8]) + b"".join(bytes([i]) + struct.pack("<I", i * 10) for i in range(8))
        self.assertEqual(probe.decode_spl(raw)[7], 70)
        self.assertEqual(probe.decode_spl(raw + bytes(23)), probe.decode_spl(raw))
        for invalid in (b"", raw[:-1], raw + b"\x01", bytes([7]) + raw[1:], raw[:6] + b"\x00" + raw[7:]):
            with self.assertRaises(ValueError):
                probe.decode_spl(invalid)

    def test_real_mera_padded_idle_response(self):
        raw = bytes.fromhex(
            "080000000000010000000002000000000300000000040000000005000000000600000000"
            "07000000000000000000000000000000000000000000000000"
        )
        self.assertGreater(len(raw), 41)
        values = probe.decode_spl(raw)
        self.assertEqual(values, dict.fromkeys(range(8), 0))
        probe.require_idle(values, 3)

    def test_default_action_is_read_only(self):
        args = probe.parser().parse_args([])
        self.assertFalse(args.experimental_mera_command19)
        self.assertFalse(args.stop)

    def test_guards_reject_occupied_active_or_error_state(self):
        for index in (0, 1, 2, 3, 4, 6, 7):
            values = dict.fromkeys(range(8), 0)
            values[index] = 1
            with self.assertRaises(ValueError):
                probe.require_idle(values, 3)
        for temperature in (0, 6, 65535):
            with self.assertRaises(ValueError):
                probe.require_idle(dict.fromkeys(range(8), 0), temperature)

    async def test_occupied_device_never_gets_candidate(self):
        session = FakeSession(busy=True)
        with self.assertRaises(ValueError):
            await probe.experiment(session, 0, asyncio.Event())
        self.assertEqual(session.commands, [])

    async def test_candidate_once_then_fresh_connection_stop(self):
        session = FakeSession()
        with redirect_stdout(io.StringIO()):
            await probe.experiment(session, 0, asyncio.Event())
        self.assertEqual(session.commands, [19, 3])
        self.assertEqual(session.connections, ["close", "open"])

    async def test_lost_candidate_reply_still_stops_without_retry(self):
        session = FakeSession(lost_response=True)
        with redirect_stdout(io.StringIO()), self.assertRaises(TimeoutError):
            await probe.experiment(session, 0, asyncio.Event())
        self.assertEqual(session.commands, [19, 3])
        self.assertEqual(session.connections, ["close", "open"])

    async def test_disconnect_failure_does_not_skip_stop_attempt(self):
        session = FakeSession(disconnect_error=True)
        with redirect_stdout(io.StringIO()):
            await probe.experiment(session, 0, asyncio.Event())
        self.assertEqual(session.commands, [19, 3])

    async def test_interrupt_before_candidate_does_not_write(self):
        event = asyncio.Event()
        event.set()
        session = FakeSession()
        with redirect_stdout(io.StringIO()):
            await probe.experiment(session, 0, event)
        self.assertEqual(session.commands, [])

    async def test_interrupt_during_observation_runs_stop(self):
        event = asyncio.Event()
        session = FakeSession()
        task = asyncio.create_task(probe.experiment(session, 60, event))
        with redirect_stdout(io.StringIO()):
            await asyncio.sleep(0)
            event.set()
            await asyncio.wait_for(task, 1)
        self.assertEqual(session.commands, [19, 3])

    async def test_command_rejects_arbitrary_codes_and_encodes_one_byte(self):
        session = probe.MeraSession("unused", None, 6053, None)
        calls = []

        async def request(ctx, proc, data):
            calls.append((ctx, proc, data))

        session.request = request
        await session.command(19)
        await session.command(3)
        self.assertEqual(calls, [(1, 9, b"\x13"), (1, 9, b"\x03")])
        with self.assertRaises(ValueError):
            await session.command(1011)

    async def test_spl_uses_production_first_cons_framing(self):
        session = probe.MeraSession("unused", None, 6053, None)
        calls = []

        async def send(call, **options):
            calls.append((call.get_payload(), options))

        session.base = SimpleNamespace(
            send_request=send,
            message_context=SimpleNamespace(context=1, procedure=0x0D, result_bytes=b"test"),
        )
        payload = bytes([8, *range(8), 0, 0, 0, 0])
        with redirect_stdout(io.StringIO()):
            await session.request(1, 0x0D, payload)
        self.assertEqual(calls, [(payload, {"send_as_first_cons": True})])


class DockerRunnerTests(unittest.TestCase):
    def test_runner_restores_bridge_after_probe_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            docker = directory / "docker"
            docker.write_text('''#!/bin/bash
printf '%s\\n' "$*" >> "$DOCKER_CALLS"
case "$1" in
  ps) echo ix-geberit-aquaclean-test-aquaclean-1 ;;
  inspect)
    if [[ "$*" == *State.Running* ]]; then echo true
    elif [[ "$*" == *Image* ]]; then echo sha256:existing-image
    else exit 1
    fi ;;
  exec) echo /installed/aquaclean_console_app/config.ini ;;
  cp) printf '[BLE]\\ndevice_id = test\\n' > "${@: -1}" ;;
  stop|start) exit 0 ;;
  run) exit 7 ;;
  *) exit 99 ;;
esac
''')
            docker.chmod(0o755)
            calls = directory / "calls"
            env = {**os.environ, "PATH": str(directory) + os.pathsep + os.environ["PATH"],
                   "DOCKER_CALLS": str(calls)}
            result = subprocess.run(["bash", str(ROOT / "tools/seat-heating-probe-docker.sh"), "inspect"],
                                    cwd=directory, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 7, result.stderr)
            history = calls.read_text()
            self.assertIn("stop --time 30 ix-geberit-aquaclean-test-aquaclean-1", history)
            self.assertIn("start ix-geberit-aquaclean-test-aquaclean-1", history)
            self.assertNotIn("--experimental-mera-command19", history)
            self.assertIn("sha256:existing-image", history)


if __name__ == "__main__":
    unittest.main()
