"""Offline checks of the tools as Claude sees them. Loading server.py doesn't open
Chrome or contact Goodreads.
"""
import inspect
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server  # noqa: E402
from goodreads.approvals import PREVIEW_SECONDS  # noqa: E402
from goodreads.covers import SERVE_COVER_SECONDS, CoverAllowance  # noqa: E402
from goodreads.locking import BrowserBusy  # noqa: E402


def tools():
    """Every tool, by name."""
    return {
        name: function for name, function in vars(server).items()
        if inspect.iscoroutinefunction(function)
        and function.__module__ == "server"
        and name in server.mcp._tool_manager._tools
    }


class ToolDescriptionsTest(unittest.TestCase):
    def test_every_tool_that_previews_explains_when_it_saves(self):
        previewing = {
            name: tool for name, tool in tools().items()
            if "confirmed" in inspect.signature(tool).parameters
        }
        self.assertEqual(
            set(previewing),
            {"update_progress", "finish_book", "rate_book", "set_reading_dates",
             "set_shelf"},
        )
        for name, tool in previewing.items():
            with self.subTest(tool=name):
                self.assertIn("NOT SAVED YET", tool.__doc__)
                self.assertIn("starts with Saved", tool.__doc__)
                self.assertNotIn("usually saves nothing", tool.__doc__)

    def test_the_instructions_give_the_asking_setting(self):
        instructions = server.mcp.instructions
        self.assertIn("asking before changes turned", instructions)
        self.assertIn("NOT SAVED YET", instructions)


class RemovalShownTest(unittest.TestCase):
    def shown(self, seconds_ago):
        entry = {123: ("rating: 4, review: none", time.time() - seconds_ago)}
        with mock.patch.dict(server.removals_to_approve, entry, clear=True):
            return server.removal_shown(123)

    def test_a_removal_can_be_approved_until_it_is_old(self):
        self.assertEqual(self.shown(60), "rating: 4, review: none")
        self.assertIsNone(self.shown(PREVIEW_SECONDS + 1))

    def test_a_removal_that_was_never_shown(self):
        with mock.patch.dict(server.removals_to_approve, clear=True):
            self.assertIsNone(server.removal_shown(123))


class CoversWhenBusyTest(unittest.IsolatedAsyncioTestCase):
    async def test_covers_stop_instead_of_waiting_again_for_each_book(self):
        details = mock.AsyncMock(side_effect=BrowserBusy("Goodreads is busy."))
        with mock.patch.object(server, "book_details", details), \
                mock.patch.object(server, "saved_cover", return_value=None), \
                mock.patch.object(server, "saved_title", return_value=None), \
                mock.patch.object(server, "cover_allowance", CoverAllowance()):
            results = await server.get_covers([1, 2, 3])
        details.assert_awaited_once()
        self.assertEqual(results, ["Stopped: Goodreads is busy. No covers for 1, 2, 3."])


class ServeTest(unittest.TestCase):
    """The settings the serve command uses. Nothing is started."""

    def setUp(self):
        for thing, name in [
            (server, "cover_allowance"),
            (server.mcp.settings, "port"),
            (server.mcp.settings, "stateless_http"),
        ]:
            self.addCleanup(setattr, thing, name, getattr(thing, name))
        server.prepare_to_serve()

    def test_only_this_computer_can_connect(self):
        self.assertEqual(server.mcp.settings.host, "127.0.0.1")
        security = server.mcp.settings.transport_security
        self.assertTrue(security.enable_dns_rebinding_protection)
        for host in security.allowed_hosts:
            self.assertRegex(host, r"^(127\.0\.0\.1|localhost|\[::1\]):")

    def test_chats_carry_on_after_a_restart(self):
        self.assertTrue(server.mcp.settings.stateless_http)

    def test_covers_are_limited_over_time_instead_of_per_chat(self):
        self.assertEqual(server.cover_allowance.seconds, SERVE_COVER_SECONDS)


if __name__ == "__main__":
    unittest.main()
