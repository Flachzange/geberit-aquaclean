#!/usr/bin/env python3
"""Isolated AquaClean/Mera seat-heating experiment; inspect is read-only.

Usage and evidence limits: docs/developer/seat-heating-probe.md.
No production bridge code is modified. Command 19 is a hypothesis, not a
confirmed Mera heating command. Never substitute DPID 1011 for a command byte.
"""

import argparse
import asyncio
import configparser
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import signal
import struct
import sys

ROOT = Path(__file__).resolve().parent.parent
if (ROOT / "aquaclean_console_app").is_dir():
    sys.path.insert(0, str(ROOT))

# Pure parsing and experiment logic can be tested without BLE dependencies.
CANDIDATE_COMMAND = 19
STOP_COMMAND = 3
SPL_IDS = tuple(range(8))


def emit(event, **fields):
    print(json.dumps({"time": datetime.now(timezone.utc).isoformat(),
                      "event": event, **fields}), flush=True)


def decode_spl(raw):
    record_end = 1 + 5 * len(SPL_IDS)
    if len(raw) < record_end or raw[0] != len(SPL_IDS):
        raise ValueError("Incomplete or unexpected SPL response; no command sent")
    # Real Mera replies can contain a zero-filled transport tail after the
    # declared records. Accept that padding, but never ignore nonzero data.
    if any(raw[record_end:]):
        raise ValueError("Unexpected nonzero SPL trailing data; no command sent")
    values = {}
    for position, expected in enumerate(SPL_IDS):
        offset = 1 + position * 5
        if raw[offset] != expected:
            raise ValueError("SPL index mismatch; no command sent")
        values[expected] = struct.unpack_from("<I", raw, offset + 1)[0]
    return values


def require_idle(values, temperature):
    # Indices 1 and 3 have differing labels across hardware. Require BOTH idle.
    if any(values[index] for index in (0, 1, 2, 3, 4, 6, 7)):
        raise ValueError("WC occupied, function/error/service active; no command sent")
    if not 1 <= temperature <= 5:
        raise ValueError("Stored seat temperature must already be 1..5; no setting changed")


async def experiment(session, observe_seconds, stop_event):
    """Send the candidate once; always attempt Stop, including a lost response.

    Stop is a known general command; whether it stops seat heating is unproven.
    An interrupted/failed transaction is never reused for cleanup.
    """
    baseline = await session.snapshot()
    require_idle(baseline["spl"], baseline["seat_temperature"])
    emit("baseline", **baseline)
    if stop_event.is_set():
        return
    try:
        # Set the cleanup obligation BEFORE sending: a lost response is ambiguous.
        await session.command(CANDIDATE_COMMAND)
        emit("candidate_response", command=CANDIDATE_COMMAND,
             heating_confirmed=False)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=observe_seconds)
        except asyncio.TimeoutError:
            pass
    finally:
        try:
            await session.close()
        except Exception as exc:
            emit("disconnect_failed", error_type=type(exc).__name__)
        # Fresh connection: request cancellation can leave the old bridge client's
        # call_count nonzero. Do not retry the candidate or guess a second toggle.
        try:
            await session.open()
            await session.command(STOP_COMMAND)
        except Exception as exc:
            emit("stop_failed", error_type=type(exc).__name__,
                 note="Seat-heating state is unknown; use the WC power switch if heat continues")
            raise
        emit("stop_response", command=STOP_COMMAND,
             seat_heating_stop_confirmed=False)
    final = await session.snapshot()
    emit("after_stop", **final,
         stored_temperature_changed=(final["seat_temperature"] != baseline["seat_temperature"]))
    emit("result", heating_confirmed=False,
         conclusion="Compare external power/seat warmth outside proximity range; BLE response alone is inconclusive")


class MeraSession:
    def __init__(self, device, host, port, psk):
        self.device, self.host, self.port, self.psk = device, host, port, psk
        self.connector = self.base = None

    async def open(self):
        from aquaclean_console_app.bluetooth_le.LE.BluetoothLeConnector import BluetoothLeConnector
        from aquaclean_console_app.aquaclean_core.Clients.AquaCleanBaseClient import AquaCleanBaseClient
        self.connector = BluetoothLeConnector(esphome_host=self.host,
                                             esphome_port=self.port,
                                             esphome_noise_psk=self.psk)
        self.base = AquaCleanBaseClient(self.connector)
        await asyncio.wait_for(self.base.connect_async(self.device), timeout=45)
        if self.connector.is_variant_a:
            raise ValueError("Ble20/DPID device detected; this probe only uses the Mera procedure protocol")
        await asyncio.wait_for(self.base.subscribe_notifications_async(), timeout=30)

    async def close(self):
        connector, self.connector, self.base = self.connector, None, None
        if connector is not None:
            await asyncio.wait_for(connector.disconnect(), timeout=15)

    async def request(self, context, procedure, payload):
        from aquaclean_console_app.aquaclean_core.Api.Attributes.ApiCallAttribute import ApiCallAttribute

        class Call:
            def get_api_call_attribute(self):
                return ApiCallAttribute(context, procedure, 0x01)

            def get_payload(self):
                return payload

        # Do not expose arbitrary procedures/command numbers as CLI arguments.
        await asyncio.wait_for(
            self.base.send_request(Call(), send_as_first_cons=(context, procedure) == (1, 0x0D)),
            timeout=10,
        )
        response = self.base.message_context
        if response is None or (response.context, response.procedure) != (context, procedure):
            raise ValueError("Missing or mismatched procedure response")
        raw = bytes(response.result_bytes)
        emit("procedure_response", context=context, procedure=procedure, raw=raw.hex())
        return raw

    async def command(self, code):
        if code not in (CANDIDATE_COMMAND, STOP_COMMAND):
            raise ValueError("Command not allowed by this probe")
        await self.request(0x01, 0x09, bytes([code]))

    async def snapshot(self):
        temperature = await self.request(0x01, 0x53, bytes([0, 7]))
        if len(temperature) != 2:
            raise ValueError("Unexpected stored seat-temperature response")
        # Keep meaningful SPL IDs <=8, as required on RS30.0 TS206.
        payload = bytes([len(SPL_IDS), *SPL_IDS]) + bytes(4)
        raw = await self.request(0x01, 0x0D, payload)
        return {"seat_temperature": int.from_bytes(temperature, "little"),
                "spl": decode_spl(raw)}

    async def identify(self):
        raw = await self.request(0x00, 0x82, b"")
        if len(raw) < 42:
            raise ValueError("Device identification incomplete")
        decode = lambda data: data.rstrip(b"\x00").decode("ascii", errors="replace")
        info = {"sap_number": decode(raw[:12]), "serial_number": decode(raw[12:26]),
                "description": decode(raw[42:])}
        emit("identification", **info)
        return info


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--config", type=Path, help="Defaults to installed bridge package config.ini")
    result.add_argument("--device", help="Override BLE MAC from config.ini")
    result.add_argument("--esphome-host", help="Override ESPHome host from config.ini")
    result.add_argument("--observe-seconds", type=int, default=60, choices=range(5, 121),
                        metavar="5..120")
    actions = result.add_mutually_exclusive_group()
    actions.add_argument("--experimental-mera-command19", action="store_true",
                         help="Send inferred command 19 ONCE; observe, then try general Stop(3)")
    actions.add_argument("--stop", action="store_true", help="Send known general Stop(3) only")
    result.add_argument("--debug", action="store_true")
    return result


async def run(args):
    import aquaclean_console_app
    cfg_path = args.config or Path(aquaclean_console_app.__file__).parent / "config.ini"
    cfg = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=("#",))
    if not cfg.read(cfg_path):
        raise ValueError(f"Cannot read config: {cfg_path}")
    device = args.device or cfg.get("BLE", "device_id", fallback="").strip()
    host = args.esphome_host or cfg.get("ESPHOME", "host", fallback="").strip() or None
    if not device:
        raise ValueError("Missing [BLE] device_id or --device")
    session = MeraSession(device, host, cfg.getint("ESPHOME", "port", fallback=6053),
                          cfg.get("ESPHOME", "noise_psk", fallback="").strip() or None)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)
    try:
        await session.open()
        if args.stop:
            await session.command(STOP_COMMAND)
            emit("stop_response", seat_heating_stop_confirmed=False)
        else:
            identity = await session.identify()
            if args.experimental_mera_command19:
                # 146.21.../14621... is the Mera Comfort article family. Abort
                # on an unknown identity instead of guessing the device model.
                sap = "".join(c for c in identity["sap_number"] if c.isdigit())
                if not sap.startswith("14621"):
                    raise ValueError("Identity is not the expected Mera Comfort article family 146.21")
                if stop_event.is_set():
                    return 130
                emit("experiment", candidate_command=19, mapping_confirmed=False,
                     observe_seconds=args.observe_seconds)
                await experiment(session, args.observe_seconds, stop_event)
            else:
                emit("inspection", **await session.snapshot(),
                     heating_command_support="unknown",
                     note="Read-only inspection cannot enumerate Mera command capabilities")
    finally:
        await session.close()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)
    return 0


def main():
    args = parser().parse_args()
    for name, level in (("TRACE", 5), ("SILLY", 3)):
        logging.addLevelName(level, name)
        setattr(logging, name, level)
        if not hasattr(logging.Logger, name.lower()):
            setattr(logging.Logger, name.lower(),
                    lambda self, message, *a, _level=level, **kw: self.log(_level, message, *a, **kw))
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.WARNING)
    try:
        return asyncio.run(run(args))
    except Exception as exc:
        emit("failed", error_type=type(exc).__name__, detail=str(exc),
             heating_confirmed=False)
        return 1


if __name__ == "__main__":
    sys.exit(main())
