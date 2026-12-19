"""Offline tests for opening pages when Goodreads is slow. A fake page stands in for
Chrome, so nothing is opened and Goodreads isn't contacted.
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.async_api import Error as PlaywrightError  # noqa: E402
from playwright.async_api import TimeoutError as PlaywrightTimeout  # noqa: E402

from goodreads import browser  # noqa: E402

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


if __name__ == "__main__":
    unittest.main()
