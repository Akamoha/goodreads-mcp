"""Offline tests for opening pages when Goodreads is slow. A fake page stands in for
Chrome, so nothing is opened and Goodreads isn't contacted.
"""
import json
import sys
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.async_api import Error as PlaywrightError  # noqa: E402
from playwright.async_api import TimeoutError as PlaywrightTimeout  # noqa: E402

from goodreads import browser  # noqa: E402
from goodreads.locking import BrowserBusy  # noqa: E402
from goodreads.storage import CACHE_SECONDS, CACHE_VERSION  # noqa: E402

URL = "https://www.goodreads.com/"


class FakePage:
    """A page whose first few loads fail with the given errors."""

    def __init__(self, *errors):
        self.errors = list(errors)
        self.loads = 0

    async def goto(self, url, wait_until):
        self.loads += 1
        if self.errors:
            raise self.errors.pop(0)


class GoToTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = mock.patch.object(browser, "RETRY_SECONDS", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_a_page_that_loads(self):
        page = FakePage()
        await browser.go_to(page, URL)
        self.assertEqual(page.loads, 1)

    async def test_a_slow_page_is_tried_once_more(self):
        page = FakePage(PlaywrightTimeout("Page.goto: Timeout 30000ms exceeded."))
        await browser.go_to(page, URL)
        self.assertEqual(page.loads, 2)

    async def test_a_page_that_fails_twice_gives_a_clear_one_line_error(self):
        page = FakePage(
            PlaywrightTimeout("Page.goto: Timeout 30000ms exceeded.\nCall log: ..."),
            PlaywrightError("Page.goto: net::ERR_ABORTED at https://www.goodreads.com/"),
        )
        with self.assertRaises(browser.GoodreadsNotResponding) as caught:
            await browser.go_to(page, URL)
        self.assertEqual(page.loads, 2)
        message = str(caught.exception)
        self.assertIn(URL, message)
        self.assertIn("net::ERR_ABORTED", message)
        self.assertIn("try again in a few minutes", message)
        self.assertNotIn("\n", message)

    def test_tools_still_catch_it_as_a_runtime_error(self):
        self.assertTrue(issubclass(browser.GoodreadsNotResponding, RuntimeError))

    async def test_open_book_stops_instead_of_trying_the_book_page(self):
        not_responding = browser.GoodreadsNotResponding("Goodreads didn't respond")
        with mock.patch.object(
            browser, "open_search", mock.AsyncMock(side_effect=not_responding)
        ), mock.patch.object(browser, "open_page", mock.AsyncMock()) as open_page:
            with self.assertRaises(browser.GoodreadsNotResponding):
                await browser.open_book(FakePage(), 123, "a book")
        open_page.assert_not_awaited()

    async def test_open_book_tries_the_book_page_when_search_finds_nothing(self):
        no_results = RuntimeError("No results were found")
        with mock.patch.object(
            browser, "open_search", mock.AsyncMock(side_effect=no_results)
        ), mock.patch.object(browser, "open_page", mock.AsyncMock()) as open_page:
            # The fake page has no title or shelf button, so stop right after.
            with self.assertRaises(AttributeError):
                await browser.open_book(FakePage(), 123, "a book")
        open_page.assert_awaited_once()


class BusyLock:
    """Chrome is in use elsewhere, for longer than anyone waits."""

    async def __aenter__(self):
        raise BrowserBusy("Goodreads is busy.")

    async def __aexit__(self, *error):
        pass


class SavedDataWhenBusyTest(unittest.IsolatedAsyncioTestCase):
    """Saved data doesn't need Chrome, so it shouldn't wait for it."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.shelves = Path(folder.name) / "cache.json"
        self.books = Path(folder.name) / "books.json"
        for name, value in [
            ("CACHE_FILE", self.shelves),
            ("BOOKS_CACHE_FILE", self.books),
            ("browser_lock", BusyLock()),
        ]:
            patcher = mock.patch.object(browser, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def save(self, file, key, data, age=0, version=CACHE_VERSION):
        entry = {"fetched_at": time.time() - age, "data": data, "version": version}
        file.write_text(json.dumps({key: entry}), encoding="utf-8")

    async def load_book(self, **options):
        fetch = mock.AsyncMock()
        return await browser.load_book_page(
            "book:1", CACHE_SECONDS, fetch, options.pop("refresh", False), **options
        )

    async def test_a_saved_shelf_is_returned(self):
        self.save(self.shelves, "read", ["a book"])
        [entry] = await browser.load("read")
        self.assertEqual(entry["data"], ["a book"])

    async def test_a_shelf_that_must_be_fetched_waits(self):
        with self.assertRaises(BrowserBusy):  # Not saved.
            await browser.load("read")
        self.save(self.shelves, "read", [])
        with self.assertRaises(BrowserBusy):
            await browser.load("read", refresh=True)
        with self.assertRaises(BrowserBusy):  # Only one of the two is saved.
            await browser.load("read", "to-read")
        self.save(self.shelves, "read", [], age=CACHE_SECONDS + 60)
        with self.assertRaises(BrowserBusy):
            await browser.load("read")
        self.save(self.shelves, "read", [], version=CACHE_VERSION - 1)
        with self.assertRaises(BrowserBusy):
            await browser.load("read")

    async def test_a_saved_book_is_returned(self):
        self.save(self.books, "book:1", {"title": "A book"})
        self.assertEqual((await self.load_book())["data"], {"title": "A book"})

    async def test_a_book_that_must_be_fetched_waits(self):
        with self.assertRaises(BrowserBusy):  # Not saved.
            await self.load_book()
        self.save(self.books, "book:1", {})
        with self.assertRaises(BrowserBusy):
            await self.load_book(refresh=True)
        with self.assertRaises(BrowserBusy):
            await self.load_book(enough=lambda data: False)
        self.save(self.books, "book:1", {}, age=CACHE_SECONDS + 60)
        with self.assertRaises(BrowserBusy):
            await self.load_book()


def reading(started, finished=None):
    return {
        "started": started, "finished": finished, "open": finished is None,
        "text": f"{started} to {finished}",
    }


class EditCurrentReadingTest(unittest.IsolatedAsyncioTestCase):
    """The form is faked, so these check which reading is changed, and how."""

    OLD = reading(date(2025, 8, 5), date(2025, 8, 13))
    TODAY = reading(date(2025, 12, 22))
    WANTED = reading(date(2025, 12, 1))

    async def edit(self, before, after, *arguments):
        """Run it on a book whose readings go from before to after."""
        self.fill_date = mock.AsyncMock()
        self.rewrite_readings = mock.AsyncMock()
        self.post_review_form = mock.AsyncMock()
        self.tab = mock.MagicMock()
        pages = [{"sessions": before}, {"sessions": after}]
        with mock.patch.multiple(
            browser,
            read_readings_until=mock.AsyncMock(side_effect=pages),
            fill_date=self.fill_date,
            rewrite_readings=self.rewrite_readings,
            post_review_form=self.post_review_form,
            forget=mock.Mock(),
        ):
            return await browser.edit_current_reading(self.tab, 1, *arguments)

    async def test_only_the_start_date(self):
        start = date(2025, 12, 1)
        changed = await self.edit(
            [self.TODAY, self.OLD], [self.WANTED, self.OLD], start, False
        )
        self.assertTrue(changed)
        self.assertEqual(self.fill_date.await_args.args[1:], ("started", start))
        self.tab.locator.return_value.nth.assert_called_with(0)
        self.post_review_form.assert_awaited_once()
        self.rewrite_readings.assert_not_awaited()

    async def test_the_start_date_and_clearing_in_one_save(self):
        start = date(2025, 12, 1)
        await self.edit([self.TODAY, self.OLD], [self.WANTED], start, True)
        self.rewrite_readings.assert_awaited_once_with(self.tab, 0, {"started": start})
        self.post_review_form.assert_not_awaited()

    async def test_only_clearing(self):
        await self.edit([self.TODAY, self.OLD], [self.TODAY], None, True)
        self.rewrite_readings.assert_awaited_once_with(self.tab, 0, {})

    async def test_nothing_to_change(self):
        changed = await self.edit([self.WANTED], [], date(2025, 12, 1), True)
        self.assertFalse(changed)
        self.rewrite_readings.assert_not_awaited()
        self.post_review_form.assert_not_awaited()

    async def test_a_date_that_didnt_save(self):
        with self.assertRaisesRegex(RuntimeError, "readings are now"):
            await self.edit([self.TODAY], [self.TODAY], date(2025, 12, 1), False)

    async def test_no_reading_in_progress(self):
        with self.assertRaisesRegex(RuntimeError, "found 0"):
            await self.edit([self.OLD], [], date(2025, 12, 1), False)
        self.post_review_form.assert_not_awaited()


class OpenPageTest(unittest.IsolatedAsyncioTestCase):
    async def open(self, content):
        tab = mock.MagicMock(url=URL)
        tab.goto = mock.AsyncMock()
        tab.wait_for_selector = mock.AsyncMock(side_effect=PlaywrightTimeout("Timeout"))
        tab.content = mock.AsyncMock(return_value=content)
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(browser, "DEBUG_HTML", Path(folder) / "debug.html"):
            await browser.open_page(tab, URL, "#booksBody")

    async def test_a_bot_check_isnt_blamed_on_the_sign_in(self):
        with self.assertRaises(browser.GoodreadsNotResponding) as caught:
            await self.open('<div id="challenge-container"></div>')
        self.assertIn("automated", str(caught.exception))
        self.assertNotIn("login", str(caught.exception))

    async def test_a_bot_check_when_searching_isnt_called_no_results(self):
        tab = mock.MagicMock(url=URL)
        tab.goto = mock.AsyncMock()
        tab.wait_for_selector = mock.AsyncMock(side_effect=PlaywrightTimeout("Timeout"))
        tab.content = mock.AsyncMock(return_value='<div id="challenge-container"></div>')
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(browser, "DEBUG_HTML", Path(folder) / "debug.html"):
            with self.assertRaises(browser.GoodreadsNotResponding):
                await browser.open_search(tab, "dune")

    async def test_another_unreadable_page_suggests_signing_in(self):
        with self.assertRaisesRegex(RuntimeError, "server.py login"):
            await self.open("<p>Something else</p>")


class ReadReviewPageTest(unittest.IsolatedAsyncioTestCase):
    EMPTY = {"rating": None}
    LOADED = {"rating": 4.5}

    async def read(self, states, *arguments):
        tab = mock.MagicMock()
        tab.locator.return_value.wait_for = mock.AsyncMock()
        tab.wait_for_timeout = mock.AsyncMock()
        self.waited = tab.wait_for_timeout
        with mock.patch.multiple(
            browser, open_page=mock.AsyncMock(),
            review_page_now=mock.AsyncMock(side_effect=states),
        ):
            return await browser.read_review_page(tab, 1, *arguments)

    def expected(self, page):
        return page == self.LOADED

    async def test_it_stops_waiting_once_the_page_shows_what_is_expected(self):
        page = await self.read([self.EMPTY, self.LOADED], self.expected)
        self.assertEqual(page, self.LOADED)
        self.assertEqual(self.waited.await_count, 1)

    async def test_it_waits_the_full_time_if_that_never_shows(self):
        page = await self.read([self.EMPTY] * 100, self.expected)
        self.assertEqual(page, self.EMPTY)
        waited = sum(call.args[0] for call in self.waited.await_args_list)
        self.assertGreaterEqual(waited, 4_000)

    async def test_it_waits_the_full_time_when_nothing_is_expected(self):
        await self.read([self.LOADED])
        self.waited.assert_awaited_once_with(browser.STARTING_UP)


class IsReviewSaveTest(unittest.TestCase):
    def test_only_goodreads_answer_to_a_save_counts(self):
        edit_page = "https://www.goodreads.com/review/edit/123"
        for method, url, expected in [
            ("POST", edit_page, True),
            ("GET", edit_page, False),
            ("POST", "https://www.goodreads.com/logging", False),
        ]:
            with self.subTest(method=method, url=url):
                response = mock.Mock(url=url)
                response.request.method = method
                self.assertIs(browser.is_review_save(response), expected)


if __name__ == "__main__":
    unittest.main()
