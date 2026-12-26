import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from src.jobs import link_expiry_worker


class LinkExpiryWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_scheduler_polls_database_and_logs_purged_links(self) -> None:
        async def stop_after_poll(delay: int) -> None:
            self.assertEqual(delay, link_expiry_worker.SCHEDULE_POLL_SECONDS)
            raise asyncio.CancelledError

        to_thread = AsyncMock(return_value=2)
        with (
            patch("src.jobs.link_expiry_worker.asyncio.to_thread", to_thread),
            patch(
                "src.jobs.link_expiry_worker.asyncio.sleep",
                AsyncMock(side_effect=stop_after_poll),
            ),
        ):
            with self.assertLogs("src.jobs.link_expiry_worker", level="INFO") as logs:
                with self.assertRaises(asyncio.CancelledError):
                    await link_expiry_worker.run_schedule_worker()

        to_thread.assert_awaited_once_with(link_expiry_worker._purge_due_schedules)
        self.assertTrue(any("Database expiry scheduler started" in line for line in logs.output))
        self.assertTrue(any("Purged 2 expired trashed link(s)" in line for line in logs.output))
        self.assertTrue(any("Database expiry scheduler stopped" in line for line in logs.output))
