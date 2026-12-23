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

    def serve(self, key, address="https://my-pc.example.ts.net", taken=False):
        with mock.patch.object(server, "saved_key", return_value=key), \
                mock.patch.object(server, "saved_address", return_value=address), \
                mock.patch.object(server.background, "port_taken", return_value=taken), \
                mock.patch.object(server, "STOP_FILE"), \
                mock.patch.object(server.threading, "Thread"), \
                mock.patch("uvicorn.Server") as web_server, mock.patch("builtins.print"):
            try:
                server.serve()
            finally:
                self.web_servers = web_server.call_args_list
        return self.web_servers[0].args[0]

    def test_it_wont_start_without_a_key(self):
        with self.assertRaises(SystemExit) as caught:
            self.serve(None)
        self.assertIn("server.py setup", str(caught.exception))
        self.assertEqual(self.web_servers, [])

    def test_it_wont_start_without_an_address(self):
        with self.assertRaises(SystemExit) as caught:
            self.serve("a-key", None)
        self.assertIn("server.py setup", str(caught.exception))
        self.assertEqual(self.web_servers, [])

    def test_it_listens_only_on_this_computer(self):
        self.assertEqual(self.serve("a-key").host, "127.0.0.1")

    async def test_requests_without_a_sign_in_are_refused_and_told_how(self):
        app = self.serve("a-key").app
        send = mock.AsyncMock()
        scope = {"type": "http", "method": "POST", "path": "/mcp", "headers": [],
                 "query_string": b"", "root_path": ""}
        await app(scope, mock.AsyncMock(), send)
        start = send.await_args_list[0].args[0]
        self.assertEqual(start["status"], 401)
        self.assertIn(b"www-authenticate", dict(start["headers"]))

    def test_a_bad_address_is_refused_and_not_saved(self):
        with mock.patch.object(server, "saved_key", return_value="a-key"), \
                mock.patch.object(server, "change_setting") as change, \
                mock.patch("uvicorn.Server") as web_server, self.assertRaises(SystemExit):
            server.serve("http://my-pc.example.ts.net")
        change.assert_not_called()
        web_server.assert_not_called()

    def test_it_wont_start_beside_another_copy(self):
        with self.assertRaises(SystemExit) as caught:
            self.serve("a-key", taken=True)
        self.assertIn("in use", str(caught.exception))
        self.assertEqual(self.web_servers, [])

    def test_chats_carry_on_after_a_restart(self):
        self.serve("a-key")
        self.assertTrue(server.mcp.settings.stateless_http)

    def test_covers_are_limited_over_time_instead_of_per_chat(self):
        self.serve("a-key")
        self.assertEqual(server.cover_allowance.seconds, SERVE_COVER_SECONDS)


A, B = "https://a.example", "https://b.example"


class SetupTest(unittest.TestCase):
    """The setup command's choices. Nothing it would sign in to, start or open is real."""

    def setup_with(
        self, answers, signed_in=True, key="a-key", saved=None, tailscale=None,
        funnel=("closed", "open"), windows=False, at_sign_in=False, running=None,
        chrome=True,
    ):
        shelf_file = mock.Mock()
        shelf_file.exists.return_value = signed_in
        self.steps = steps = mock.Mock()
        self.input = mock.Mock(side_effect=answers)
        background, tunnel = server.background, server.tunnel
        with mock.patch.multiple(
            server, SHELF_URL_FILE=shelf_file, saved_key=lambda: key,
            saved_address=lambda: saved, chrome_installed=lambda: chrome,
            change_setting=steps.change_setting, run_login=steps.login,
            show_key=steps.show_key, serve=steps.serve, finish_setup=steps.finish_setup,
            start_in_background=steps.start_in_background, threading=mock.Mock(),
        ), mock.patch.multiple(
            background, available=lambda: windows, starts_at_sign_in=lambda: at_sign_in,
            served_address=lambda at=None: running,
            start_at_sign_in=steps.start_at_sign_in,
        ), mock.patch.multiple(
            tunnel, tailscale_address=lambda: tailscale,
            funnel_state=mock.Mock(side_effect=funnel), open_funnel=steps.open_funnel,
        ), mock.patch("builtins.input", self.input), mock.patch("builtins.print"):
            server.setup()
        return steps.mock_calls

    def test_the_first_time_does_every_step_in_order(self):
        # For the public address, the tunnel and the background.
        steps = self.setup_with(
            ["", "", ""], signed_in=False, key=None, tailscale=A, windows=True,
        )
        self.assertEqual(steps, [
            mock.call.login(),
            mock.call.open_funnel(),
            mock.call.change_setting("address", A),
            mock.call.show_key(new=False),
            mock.call.start_in_background(A),
            mock.call.finish_setup(A),
        ])

    def test_running_it_again_when_all_is_done_asks_and_changes_nothing(self):
        steps = self.setup_with(
            [], saved=A, tailscale=A, funnel=["open"], windows=True, at_sign_in=True,
            running=A,
        )
        self.input.assert_not_called()
        self.assertEqual(steps, [
            mock.call.change_setting("address", A),
            mock.call.start_at_sign_in(True),
            mock.call.finish_setup(A),
        ])

    def test_without_a_public_address_there_is_no_key_or_server(self):
        self.assertEqual(self.setup_with(["n"], key=None), [])

    def test_the_tunnel_is_only_opened_with_a_yes(self):
        steps = self.setup_with(["y", "n", "skip"], tailscale=A)
        self.assertEqual(steps, [])

    def test_an_address_used_for_something_else_is_left_alone(self):
        steps = self.setup_with(["y", "skip"], tailscale=A, funnel=["other"])
        self.assertEqual(steps, [])

    def test_a_tunnel_that_didnt_open_isnt_used(self):
        steps = self.setup_with(["y", "y", "skip"], tailscale=A, funnel=["closed", "closed"])
        self.assertEqual(steps, [mock.call.open_funnel()])

    def test_another_tunnels_address_can_be_pasted(self):
        steps = self.setup_with(["y", "http://b.example", B + "/mcp"])
        self.assertEqual(
            steps, [mock.call.change_setting("address", B), mock.call.serve(B)]
        )

    def test_a_saved_address_that_isnt_tailscales_is_kept(self):
        steps = self.setup_with([""], saved=B, tailscale=A)
        self.assertEqual(
            steps, [mock.call.change_setting("address", B), mock.call.serve(B)]
        )

    def test_it_can_stay_in_the_terminal_on_windows(self):
        steps = self.setup_with(["n"], saved=A, tailscale=A, funnel=["open"], windows=True)
        self.assertEqual(steps[-1], mock.call.serve(A))

    def test_without_chrome_it_goes_no_further(self):
        with self.assertRaises(SystemExit) as caught:
            self.setup_with([], signed_in=False, chrome=False)
        self.assertIn("Chrome", str(caught.exception))
        self.assertEqual(self.steps.mock_calls, [])

    def test_stopping_at_a_question_starts_nothing(self):
        for stop in (KeyboardInterrupt, EOFError):
            with self.subTest(stop=stop), self.assertRaises(SystemExit):
                self.setup_with(stop, key=None)
            self.assertEqual(self.steps.mock_calls, [])


class FinishSetupTest(unittest.TestCase):
    def finish(self, public):
        """What it prints when the public address is answered by the server at public."""
        def served_address(at=None):
            return public if at else A

        with mock.patch.object(server.background, "served_address", served_address), \
                mock.patch.object(server.background, "START_SECONDS", 0), \
                mock.patch("builtins.print") as printed:
            server.finish_setup(A)
        return " ".join(call.args[0] for call in printed.call_args_list)

    def test_it_gives_the_url_for_apps(self):
        self.assertIn(A + "/mcp", self.finish(A))

    def test_not_when_the_address_doesnt_reach_this_server(self):
        for public in (None, B):
            with self.subTest(public=public):
                self.assertNotIn("/mcp", self.finish(public))


class StartInBackgroundTest(unittest.TestCase):
    def start(self, taken=False, running=None, stops=True, starts=True):
        self.background = mock.Mock()
        self.background.port_taken.return_value = taken
        self.background.served_address.return_value = running
        self.background.stop.return_value = stops
        self.background.start.return_value = starts
        with mock.patch.object(server, "background", self.background), \
                mock.patch("builtins.print"):
            server.start_in_background(A)

    def test_it_starts_now_and_at_sign_in(self):
        self.start()
        self.background.stop.assert_not_called()
        self.background.start.assert_called_once_with(A)
        self.background.start_at_sign_in.assert_called_once_with(True)

    def test_it_replaces_a_running_copy(self):
        self.start(taken=True, running=B)
        self.background.stop.assert_called_once_with()
        self.background.start.assert_called_once_with(A)

    def test_problems(self):
        for problem in (
            {"taken": True}, {"taken": True, "running": A, "stops": False}, {"starts": False}
        ):
            with self.subTest(problem=problem), self.assertRaises(SystemExit):
                self.start(**problem)
            self.background.start_at_sign_in.assert_not_called()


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
