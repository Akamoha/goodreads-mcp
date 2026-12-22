"""Offline checks of the tools as Claude sees them. Loading server.py doesn't open
Chrome or contact Goodreads.
"""
import inspect
import sys
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server  # noqa: E402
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
    def test_no_tool_asks_for_confirmation(self):
        self.assertIn("set_shelf", tools())
        self.assertNotIn("remove_rated_book", tools())
        for name, tool in tools().items():
            with self.subTest(tool=name):
                self.assertNotIn("confirmed", inspect.signature(tool).parameters)
                self.assertNotIn("NOT SAVED YET", tool.__doc__)

    def test_the_instructions_say_changes_are_saved_straight_away(self):
        self.assertIn("saved straight away", server.mcp.instructions)


@asynccontextmanager
async def nothing():
    yield None


class ChangesTest(unittest.IsolatedAsyncioTestCase):
    """Changes are made on the first call. Fakes stand in for Chrome and Goodreads."""

    def setUp(self):
        self.book = {"title": "Dune", "author": "Frank Herbert", "my_shelf": "Read"}
        self.page = {
            "title": "Dune", "shelf": "Read", "rating": 4.5, "review": "Loved it.",
            "sessions": [],
        }
        self.save_shelf = mock.AsyncMock()
        self.clear_old_readings = mock.AsyncMock()
        self.post_review_form = mock.AsyncMock()
        for name, value in [
            ("browser_lock", nothing()),
            ("browser_page", nothing),
            ("open_book", mock.AsyncMock(side_effect=lambda *_: (self.book, None))),
            ("read_review_page", mock.AsyncMock(side_effect=lambda *_: dict(self.page))),
            ("save_shelf", self.save_shelf),
            ("clear_old_readings", self.clear_old_readings),
            ("post_review_form", self.post_review_form),
            ("forget", mock.Mock()),
        ]:
            patcher = mock.patch.object(server, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_removing_a_rated_book_says_what_was_deleted(self):
        result = await server.remove_from_shelves(1, "dune")
        self.save_shelf.assert_awaited_once()
        self.assertTrue(result.startswith("Removed."))
        self.assertIn("4.5", result)
        self.assertIn("Loved it.", result)

    async def test_removing_a_book_on_no_shelf_changes_nothing(self):
        self.book["my_shelf"] = ""
        self.assertIn("Nothing was changed", await server.remove_from_shelves(1, "dune"))
        self.save_shelf.assert_not_awaited()

    async def test_moving_a_book_off_read(self):
        result = await server.set_shelf(1, "dune", "to-read")
        self.save_shelf.assert_awaited_once()
        self.assertTrue(result.startswith("Saved."))

    async def test_moving_a_book_to_its_own_shelf_changes_nothing(self):
        self.assertIn("Nothing was changed", await server.set_shelf(1, "dune", "read"))
        self.save_shelf.assert_not_awaited()

    async def test_a_reread_keeps_the_old_dates_unless_told_to_clear_them(self):
        self.assertIn("were kept", await server.set_shelf(1, "dune", "currently-reading"))
        self.clear_old_readings.assert_not_awaited()

    async def test_a_reread_can_clear_the_old_dates(self):
        result = await server.set_shelf(1, "dune", "currently-reading", old_dates="clear")
        self.clear_old_readings.assert_awaited_once()
        self.assertIn("were cleared", result)

    async def test_replacing_a_review_gives_back_the_old_one(self):
        async def post(tab, review, *_):
            self.page["review"] = review

        self.post_review_form.side_effect = post
        result = await server.rate_book(1, review="Even better.")
        self.assertTrue(result.startswith("Saved."))
        self.assertIn("Loved it.", result)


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
