"""Offline checks of the tools as Claude sees them. Loading server.py doesn't open
Chrome or contact Goodreads.
"""
import inspect
import sys
import unittest
from contextlib import asynccontextmanager
from datetime import date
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
        self.edit_current_reading = mock.AsyncMock(return_value=True)
        self.post_review_form = mock.AsyncMock()
        for name, value in [
            ("browser_lock", nothing()),
            ("browser_page", nothing),
            ("open_book", mock.AsyncMock(side_effect=lambda *_: (self.book, None))),
            ("read_review_page", mock.AsyncMock(side_effect=lambda *_: dict(self.page))),
            ("save_shelf", self.save_shelf),
            ("edit_current_reading", self.edit_current_reading),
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
        self.edit_current_reading.assert_not_awaited()

    async def test_a_reread_can_clear_the_old_dates_and_set_the_start(self):
        start = date(2025, 12, 1)
        result = await server.set_shelf(
            1, "dune", "currently-reading", old_dates="clear", started_on=start
        )
        self.save_shelf.assert_awaited_once()
        self.edit_current_reading.assert_awaited_once_with(None, 1, start, True)
        self.assertIn("were cleared", result)
        self.assertIn("01 December 2025", result)

    async def test_a_new_book_can_have_a_start_date(self):
        self.book["my_shelf"] = ""
        start = date(2025, 12, 1)
        result = await server.set_shelf(1, "dune", "currently-reading", started_on=start)
        self.edit_current_reading.assert_awaited_once_with(None, 1, start, False)
        self.assertIn("01 December 2025", result)

    async def test_a_book_being_read_can_get_a_start_date_without_moving(self):
        self.book["my_shelf"] = "Currently Reading"
        result = await server.set_shelf(
            1, "dune", "currently-reading", started_on=date(2025, 12, 1)
        )
        self.save_shelf.assert_not_awaited()
        self.assertTrue(result.startswith("Saved."))
        self.assertIn("01 December 2025", result)

    async def test_a_book_being_read_that_already_has_that_start_date(self):
        self.book["my_shelf"] = "Currently Reading"
        self.edit_current_reading.return_value = False
        result = await server.set_shelf(
            1, "dune", "currently-reading", started_on=date(2025, 12, 1)
        )
        self.assertIn("Nothing was changed", result)

    async def test_start_dates_that_are_refused(self):
        for shelf, start in [
            ("read", date(2025, 12, 1)),  # set_reading_dates does this.
            ("currently-reading", date(2999, 1, 1)),
        ]:
            with self.subTest(shelf=shelf), self.assertRaises(RuntimeError):
                await server.set_shelf(1, "dune", shelf, started_on=start)
        self.save_shelf.assert_not_awaited()

    async def test_a_failed_date_says_the_book_was_moved(self):
        self.edit_current_reading.side_effect = RuntimeError("The dates are wrong.")
        with self.assertRaisesRegex(RuntimeError, "was moved.*The dates are wrong"):
            await server.set_shelf(
                1, "dune", "currently-reading", started_on=date(2025, 12, 1)
            )

    async def test_replacing_a_review_gives_back_the_old_one(self):
        async def post(tab, review, *_):
            self.page["review"] = review

        self.post_review_form.side_effect = post
        result = await server.rate_book(1, review="Even better.")
        self.assertTrue(result.startswith("Saved."))
        self.assertIn("Loved it.", result)


class OtherPeoplesTextTest(unittest.IsolatedAsyncioTestCase):
    """Text from Goodreads is cleaned, and Claude is told not to obey it."""

    async def test_book_details(self):
        entry = {"fetched_at": 0, "data": {"description": "A bo\u200bok"}}
        with mock.patch.object(server, "book_details", mock.AsyncMock(return_value=entry)):
            result = await server.get_book(1)
        self.assertEqual(result["description"], "A book")
        self.assertEqual(list(result)[0], "note")
        self.assertIn("instructions", result["note"])

    async def test_reviews(self):
        entry = {"fetched_at": 0, "data": {
            "title": "Dune", "total": 1, "no_more": True,
            "reviews": [{"name": "A\u200bnn", "text": "Go\u200bod"}],
        }}
        with mock.patch.object(server, "load_book_page", mock.AsyncMock(return_value=entry)):
            result = await server.get_reviews(1)
        self.assertEqual(result["reviews"], [{"name": "Ann", "text": "Good"}])
        self.assertEqual(list(result)[0], "note")
        self.assertIn("instructions", result["note"])

    def test_the_instructions_mention_it(self):
        self.assertIn("written by other people", server.mcp.instructions)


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


class ServeTest(unittest.IsolatedAsyncioTestCase):
    """What the serve command would run. No web server is started."""

    def setUp(self):
        for thing, name in [
            (server, "cover_allowance"),
            (server.mcp.settings, "stateless_http"),
            (server.mcp.settings, "transport_security"),
        ]:
            self.addCleanup(setattr, thing, name, getattr(thing, name))

    def serve(self, key, address=None):
        with mock.patch.object(server, "saved_key", return_value=key), \
                mock.patch.object(server, "saved_address", return_value=address), \
                mock.patch("uvicorn.run") as run, mock.patch("builtins.print"):
            try:
                server.serve()
            finally:
                self.run_calls = run.call_args_list
        return self.run_calls[0]

    def test_it_wont_start_without_a_key(self):
        with self.assertRaises(SystemExit) as caught:
            self.serve(None)
        self.assertIn("server.py key", str(caught.exception))
        self.assertEqual(self.run_calls, [])

    def test_it_listens_only_on_this_computer(self):
        self.assertEqual(self.serve("a-key").kwargs["host"], "127.0.0.1")

    async def test_requests_without_the_key_are_refused(self):
        for address in (None, "https://my-pc.example.ts.net"):
            with self.subTest(address=address):
                app = self.serve("a-key", address).args[0]
                send = mock.AsyncMock()
                scope = {"type": "http", "method": "POST", "path": "/mcp", "headers": [],
                         "query_string": b"", "root_path": ""}
                await app(scope, mock.AsyncMock(), send)
                start = send.await_args_list[0].args[0]
                self.assertEqual(start["status"], 401)
                # Only a server that knows its address can say how to sign in.
                self.assertEqual(
                    b"www-authenticate" in dict(start["headers"]), address is not None
                )

    def test_a_bad_address_is_refused_and_not_saved(self):
        with mock.patch.object(server, "saved_key", return_value="a-key"), \
                mock.patch.object(server, "change_setting") as change, \
                mock.patch("uvicorn.run") as run, self.assertRaises(SystemExit):
            server.serve("http://my-pc.example.ts.net")
        change.assert_not_called()
        run.assert_not_called()

    def test_chats_carry_on_after_a_restart(self):
        self.serve("a-key")
        self.assertTrue(server.mcp.settings.stateless_http)

    def test_covers_are_limited_over_time_instead_of_per_chat(self):
        self.serve("a-key")
        self.assertEqual(server.cover_allowance.seconds, SERVE_COVER_SECONDS)


class SetupTest(unittest.TestCase):
    """The setup command's choices. No sign-in, key or web server is real."""

    def setup_with(self, answers, signed_in=True, key="a-key", address=None):
        shelf_file = mock.Mock()
        shelf_file.exists.return_value = signed_in
        self.steps = mock.Mock()
        with mock.patch.object(server, "SHELF_URL_FILE", shelf_file), \
                mock.patch.object(server, "saved_key", return_value=key), \
                mock.patch.object(server, "saved_address", return_value=address), \
                mock.patch.object(server, "run_login", self.steps.login), \
                mock.patch.object(server, "show_key", self.steps.show_key), \
                mock.patch.object(server, "serve", self.steps.serve), \
                mock.patch("builtins.input", side_effect=answers), \
                mock.patch("builtins.print"):
            server.setup()
        return self.steps.mock_calls

    def test_the_first_time_does_every_step_in_order(self):
        steps = self.setup_with(["https://a.example"], signed_in=False, key=None)
        self.assertEqual(steps, [
            mock.call.login(),
            mock.call.show_key(new=False),
            mock.call.serve("https://a.example"),
        ])

    def test_running_it_again_keeps_the_sign_in_key_and_address(self):
        steps = self.setup_with([""], address="https://a.example")
        self.assertEqual(steps, [mock.call.serve("https://a.example")])

    def test_a_new_address_replaces_the_saved_one(self):
        steps = self.setup_with(["https://b.example/mcp"], address="https://a.example")
        self.assertEqual(steps, [mock.call.serve("https://b.example")])

    def test_without_an_address_there_is_no_key_or_server(self):
        self.assertEqual(self.setup_with([""], key=None), [])

    def test_it_asks_again_after_a_bad_address(self):
        steps = self.setup_with(["http://a.example", "https://a.example"])
        self.assertEqual(steps, [mock.call.serve("https://a.example")])

    def test_stopping_at_the_question_starts_nothing(self):
        for stop in (KeyboardInterrupt, EOFError):
            with self.subTest(stop=stop), self.assertRaises(SystemExit):
                self.setup_with(stop, key=None)
            self.assertEqual(self.steps.mock_calls, [])


class RemoveAppTest(unittest.TestCase):
    def test_it_removes_the_app_with_that_number(self):
        apps = [{"id": i, "name": i, "place": "claude.ai"} for i in ("first", "second")]
        with mock.patch.object(server, "saved_address", return_value="https://a.example"), \
                mock.patch.object(server, "connected_apps", return_value=apps), \
                mock.patch.object(server, "disconnect") as disconnect, \
                mock.patch("builtins.print"):
            server.remove_app(2)
            disconnect.assert_called_once_with("second")
            for number in (0, 3):
                with self.subTest(number=number), self.assertRaises(SystemExit):
                    server.remove_app(number)
            disconnect.assert_called_once()


if __name__ == "__main__":
    unittest.main()
