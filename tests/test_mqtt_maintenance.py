import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from aquaclean_console_app.Maintenance import Maintenance, FILTER, DESCALE


class MaintenanceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 12
        self.publish = AsyncMock()
        self.state = {}
        self.job = Maintenance(SimpleNamespace(send_data_async=self.publish),
                               "demo", self.state, lambda: self.now)
        self.filters = AsyncMock(return_value=dict.fromkeys(FILTER, 0))
        self.descale = AsyncMock(return_value=SimpleNamespace(**dict.fromkeys(DESCALE, 0)))
        self.client = SimpleNamespace(base_client=SimpleNamespace(
            get_filter_status_async=self.filters, get_statistics_descale_async=self.descale))

    async def test_daily_across_reconnect_and_interval_changes(self):
        await self.job.refresh(self.client)
        expected = {f"demo/peripheralDevice/information/{group}/{key}"
                    for group, fields in [("filterStatus", FILTER), ("descaleStatistics", DESCALE)]
                    for key in fields.values()}
        self.assertEqual({c.args[0] for c in self.publish.await_args_list}, expected)
        for seconds in (10, 120, 86269):
            self.now += seconds
            await self.job.refresh(SimpleNamespace(base_client=self.client.base_client))
        self.assertEqual(self.publish.await_count, 11)
        self.now += 1
        await self.job.refresh(self.client)
        self.assertEqual(self.publish.await_count, 22)

    async def test_failed_filter_preserves_cache_and_only_retries_filter(self):
        self.state["filter_status"] = {"days_until_filter_change": 189}
        self.filters.side_effect = TimeoutError()
        with self.assertLogs(level="WARNING"):
            await self.job.refresh(self.client)
        self.assertEqual(self.state["filter_status"]["days_until_filter_change"], 189)
        self.filters.side_effect = None
        self.now += 1799
        await self.job.refresh(self.client)
        self.filters.assert_awaited_once()
        self.now += 1
        await self.job.refresh(self.client)
        self.assertEqual(self.filters.await_count, 2)
        self.descale.assert_awaited_once()
        self.assertEqual(self.job.due["filterStatus"], self.now + 86400)

    async def test_failed_descale_does_not_repeat_filter(self):
        self.descale.side_effect = ValueError("truncated")
        with self.assertLogs(level="WARNING"):
            await self.job.refresh(self.client)
        self.assertEqual(self.publish.await_count, 4)
        self.now += 1800
        self.descale.side_effect = None
        await self.job.refresh(self.client)
        self.filters.assert_awaited_once()
        self.assertEqual(self.descale.await_count, 2)

    def test_integration_points(self):
        source = (Path(__file__).parents[1] / "aquaclean_console_app/main.py").read_text()
        for cls in ast.parse(source).body:
            if isinstance(cls, ast.ClassDef) and cls.name in ("ServiceMode", "ApiMode"):
                methods = {m.name for m in cls.body if isinstance(m, ast.AsyncFunctionDef)
                           and "maintenance.refresh(" in ast.unparse(m)}
                expected = {"_run_service", "_on_poll_done"} if cls.name == "ServiceMode" else {
                    "_fetch_state_and_info", "_fetch_background_state"}
                self.assertEqual(methods, expected)

    async def test_partial_filter_never_replaces_valid_snapshot(self):
        old = dict.fromkeys(FILTER, 1)
        self.state["filter_status"] = old
        self.filters.return_value = {"days_until_filter_change": 189, "last_filter_reset": None}
        with self.assertLogs(level="WARNING"):
            await self.job.refresh(self.client)
        self.assertIs(self.state["filter_status"], old)
        self.assertEqual(self.job.due["filterStatus"], self.now + 1800)
        self.assertEqual(self.publish.await_count, 7)
        self.assertTrue(all("/descaleStatistics/" in c.args[0] for c in self.publish.await_args_list))

    async def test_transport_reset_aborts_session_in_both_modes(self):
        class Reconnect(Exception):
            pass
        for reconnect in (None, Reconnect):
            self.job.due["filterStatus"] = 0
            self.filters.side_effect = ConnectionResetError("write interrupted")
            with self.assertLogs(level="WARNING"), self.assertRaises(reconnect or ConnectionResetError):
                await self.job.refresh(self.client, reconnect=reconnect)
            self.descale.assert_not_awaited()
            self.assertEqual(self.job.due["filterStatus"], self.now + 1800)
            self.assertEqual(self.job.due["descaleStatistics"], 0)
        await self.job.refresh(self.client)
        self.descale.assert_awaited_once()
