"""Offline tests for goodreads/locking.py, using a temporary folder.

Two BrowserLocks stand in for two copies of the server. Chrome is never opened.
"""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from goodreads import locking  # noqa: E402


class BrowserLockTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for name, value in [
            # Inside a folder that doesn't exist yet, as before the first login.
            ("LOCK_FILE", Path(folder.name) / "new" / "browser.lock"),
            ("WAIT_SECONDS", 0.2),
            ("CHECK_SECONDS", 0.01),
        ]:
            patcher = mock.patch.object(locking, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.one, self.other = locking.BrowserLock(), locking.BrowserLock()

    async def test_another_copy_gives_up_with_a_clear_one_line_error(self):
        async with self.one:
            with self.assertRaises(locking.BrowserBusy) as caught:
                async with self.other:
                    self.fail("Both copies had the lock.")
        message = str(caught.exception)
        self.assertIn("Nothing was changed", message)
        self.assertNotIn("\n", message)

    async def test_another_copy_goes_ahead_once_the_first_is_done(self):
        order = []

        async def wait_for_turn():
            async with self.other:
                order.append("other")

        with mock.patch.object(locking, "WAIT_SECONDS", 10):
            async with self.one:
                waiting = asyncio.create_task(wait_for_turn())
                await asyncio.sleep(0.05)
                order.append("one")
            await waiting
        self.assertEqual(order, ["one", "other"])

    async def test_calls_in_the_same_copy_wait_as_long_as_it_takes(self):
        async def call():
            async with self.one:
                await asyncio.sleep(0.15)  # Together, longer than WAIT_SECONDS.

        await asyncio.gather(call(), call(), call())

    async def test_an_error_or_giving_up_leaves_it_usable(self):
        with self.assertRaises(ValueError):
            async with self.one:
                raise ValueError
        async with self.one:
            with self.assertRaises(locking.BrowserBusy):
                async with self.other:
                    pass
        async with self.other:
            pass

    async def test_being_cancelled_while_waiting_leaves_it_usable(self):
        async def wait_for_turn():
            async with self.other:
                pass

        async with self.one:
            waiting = asyncio.create_task(wait_for_turn())
            await asyncio.sleep(0.05)
            waiting.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await waiting
        async with self.other:
            pass

    def test_tools_still_catch_it_as_a_runtime_error(self):
        self.assertTrue(issubclass(locking.BrowserBusy, RuntimeError))


if __name__ == "__main__":
    unittest.main()
