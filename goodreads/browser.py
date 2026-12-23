"""Driving Chrome on Goodreads: opening pages, reading them and clicking buttons."""
import asyncio
import html
import json
import math
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout
from playwright.async_api import async_playwright

from goodreads import COMMAND
from goodreads.locking import BrowserLock
from goodreads.parsing import (
    FIRST_REVIEW_JS, HOME_JS, HOME_URL, REVIEWS_JS, REVIEWS_MAX, SEARCH_JS,
    SESSIONS_JS, SHELF_COUNT_JS, SHELF_JS, STAR_FILL_JS, describe, find,
    query_result, shorten, to_reading,
)
from goodreads.storage import (
    BOOK_SECONDS, BOOKS_CACHE_FILE, CACHE_FILE, CACHE_SECONDS, CACHE_VERSION,
    DEBUG_HTML, HOME, PROFILE_DIR, SETTINGS_FILE, SHELF_URL_FILE, forget, read_json,
    save_to_cache,
)

MY_BOOKS_URL = "https://www.goodreads.com/review/list"
BOOKS_PER_PAGE = 100


# Goodreads' pages arrive with the user's shelves, rating and dates already in them, but
# their buttons only work once the page's scripts have started. When timed in December
# 2026, those were already running about 0.3 seconds after the page loaded.
STARTING_UP = 1_500  # Milliseconds.


# Chrome can't open the same profile twice, so calls take turns, in every chat.
browser_lock = BrowserLock()


def chrome_installed():
    """Whether Chrome is in one of the places where Playwright looks for it."""
    if sys.platform == "win32":
        folders = [
            os.environ.get(name)
            for name in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)")
        ]
        places = [
            Path(folder, "Google", "Chrome", "Application", "chrome.exe")
            for folder in folders if folder
        ]
    elif sys.platform == "darwin":
        places = [Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")]
    else:
        places = [Path("/opt/google/chrome/chrome")]
    return any(place.exists() for place in places)


def open_browser(p, show_window):
    # Goodreads returns an empty page to headless Chrome, so this is always a normal
    # window. Unless it's needed, it opens beyond the edge of the screen.
    position = "60,60" if show_window else "-32000,-32000"
    return p.chromium.launch_persistent_context(
        PROFILE_DIR,
        channel="chrome",
        headless=False,
        args=[f"--window-position={position}"],
    )


@asynccontextmanager
async def browser_page(show_window=False):
    show_window = show_window or read_json(SETTINGS_FILE).get("show_window") is True
    async with async_playwright() as p:
        context = await open_browser(p, show_window)
        try:
            yield await context.new_page()
        finally:
            await context.close()


def shelf_address(shelf, page_number=1):
    if not SHELF_URL_FILE.exists():
        raise RuntimeError(f"Not set up yet. The user must run '{COMMAND} login'.")
    user_id = re.search(r"/list/(\d+)", SHELF_URL_FILE.read_text(encoding="utf-8"))[1]
    query = {"shelf": shelf, "per_page": BOOKS_PER_PAGE, "page": page_number}
    return f"{MY_BOOKS_URL}/{user_id}?{urlencode(query)}"


# When Goodreads doesn't respond, a page is tried once more after this long.
RETRY_SECONDS = 5


class GoodreadsNotResponding(RuntimeError):
    """A page didn't load, twice. Unlike other errors, trying another page won't help."""


async def go_to(page, url):
    """Open url, trying once more if Goodreads doesn't respond."""
    for attempt in range(2):
        try:
            await page.goto(url, wait_until="domcontentloaded")
            return
        except PlaywrightError as error:  # Timeouts are PlaywrightErrors too.
            reason = str(error).splitlines()[0]
            if attempt == 0:
                await asyncio.sleep(RETRY_SECONDS)
    # One line, because callers that already changed something quote the first line.
    raise GoodreadsNotResponding(
        f"Goodreads didn't respond to {url}, even after a second try ({reason}). It "
        "may be slow or busy right now, so try again in a few minutes."
    )


async def save_unreadable_page(page):
    """Save the page to DEBUG_HTML. Raises an error if it's Goodreads' bot check."""
    content = await page.content()
    DEBUG_HTML.write_text(content, encoding="utf-8")
    if 'id="challenge-container"' in content:
        raise GoodreadsNotResponding(
            "Goodreads is checking for automated use and didn't show the page. Don't "
            "try again right away. Tell the user, and suggest waiting a few minutes."
        ) from None


async def open_page(page, url, ready):
    """Go to url and wait for the ready selector, or explain what went wrong."""
    await go_to(page, url)
    try:
        await page.wait_for_selector(ready, state="attached", timeout=15_000)
    except PlaywrightTimeout:
        await save_unreadable_page(page)
        raise RuntimeError(
            f"Could not read {page.url}. The user may need to run "
            f"'{COMMAND} login', or the page layout has changed. "
            f"The page was saved to {DEBUG_HTML}."
        ) from None


async def find_did_not_finish(page):
    """Get the name Goodreads uses for Did Not Finish, from the list of shelves."""
    await open_page(page, shelf_address("read"), "#booksBody")
    name = await page.evaluate(r"""() => {
        const link = [...document.querySelectorAll("a[href*='shelf=']")].find(
            a => /^\s*did[ -]not[ -]finish/i.test(a.textContent)
        );
        return link ? new URL(link.href).searchParams.get("shelf") : null;
    }""")
    if not name:
        DEBUG_HTML.write_text(await page.content(), encoding="utf-8")
        raise RuntimeError(
            "No Did Not Finish shelf was found. The user may not have any books on it. "
            f"The page was saved to {DEBUG_HTML}."
        )
    return name


async def fetch_rows(page, name):
    """Read every page of a shelf. Returns the books and Goodreads' own count."""
    books = {}
    count = None
    page_number = 1
    while True:
        await open_page(page, shelf_address(name, page_number), "#booksBody")
        if page_number == 1:
            count = await page.evaluate(SHELF_COUNT_JS, name)
        rows = await page.locator("#booksBody tr.bookalike").evaluate_all(SHELF_JS)
        before = len(books)
        books.update({row["book_id"]: row for row in rows})
        if len(rows) < BOOKS_PER_PAGE or len(books) == before:
            return list(books.values()), count
        page_number += 1


async def fetch_shelf(page, shelf):
    """Get every book on a shelf, or raise an error if any could be missing."""
    name = await find_did_not_finish(page) if shelf == "did-not-finish" else shelf
    # A list that doesn't match Goodreads' count is never saved. Try once more first.
    for _ in range(2):
        books, count = await fetch_rows(page, name)
        if len(books) == count:
            return books
        if count is None:
            break
    DEBUG_HTML.write_text(await page.content(), encoding="utf-8")
    if count is None:
        raise RuntimeError(
            f"Couldn't find how many books Goodreads says are on {shelf}, so the list "
            f"wasn't saved. The page layout may have changed, and was saved to "
            f"{DEBUG_HTML}."
        )
    if len(books) != count:
        raise RuntimeError(
            f"Goodreads says {shelf} has {count} books, but only {len(books)} could be "
            f"read, so the list wasn't saved. Try again later. The page was saved to "
            f"{DEBUG_HTML}."
        )
    return books


async def open_home(page):
    """Open the homepage and show every book in its Currently Reading panel."""
    await open_page(page, HOME_URL, ".currentlyReadingShelf")
    books = page.locator(".currentlyReadingShelf .gr-book")
    see_more = page.locator(
        "div:has(> .currentlyReadingShelf) > footer button"
    ).filter(has_text=re.compile(r"^\s*See more\s*$"))

    # The panel shows three books at first. A click can be ignored while the page
    # is still starting up, so try again a few times.
    for _ in range(5):
        if not await see_more.count():
            break
        shown = await books.count()
        await see_more.first.click()
        try:
            await books.nth(shown).wait_for(timeout=3_000)
        except PlaywrightTimeout:
            continue


async def fetch_home(page):
    """Get reading progress and the Reading Challenge, which are both on the homepage."""
    await open_home(page)
    return await page.evaluate(HOME_JS)


async def load(*keys, refresh=False):
    """Return the saved entry for each key, fetching those that are missing or old."""
    def to_fetch(cache):
        oldest = time.time() - CACHE_SECONDS
        return [
            key for key in keys
            if refresh or key not in cache or cache[key]["fetched_at"] < oldest
            # Older saved data may be incomplete, or lack newer columns.
            or cache[key].get("version") != CACHE_VERSION
        ]

    # Saved data doesn't need Chrome, so don't wait for it.
    cache = read_json(CACHE_FILE)
    if not to_fetch(cache):
        return [cache[key] for key in keys]
    async with browser_lock:
        cache = read_json(CACHE_FILE)  # Another call may have just fetched it.
        needed = to_fetch(cache)
        if needed:
            async with browser_page() as page:
                for key in needed:
                    data = await (
                        fetch_home(page) if key == HOME else fetch_shelf(page, key)
                    )
                    save_to_cache(key, data)
            cache = read_json(CACHE_FILE)
        return [cache[key] for key in keys]


async def open_search(tab, query):
    """Search Goodreads and return the results, in the order they are on the page."""
    await go_to(tab, f"{HOME_URL}search?{urlencode({'q': query})}")
    try:
        await tab.wait_for_selector("li .Book", timeout=15_000)
    except PlaywrightTimeout:
        await save_unreadable_page(tab)
        raise RuntimeError(
            f"No results were found for '{query}', or the page couldn't be read. "
            f"Try other words. The page was saved to {DEBUG_HTML}."
        ) from None
    return await tab.evaluate(SEARCH_JS)


async def load_book_page(key, max_age, fetch, refresh, enough=lambda data: True):
    """Return the saved entry for key, or fetch it with fetch(tab) and save it."""
    def usable_entry():
        saved = read_json(BOOKS_CACHE_FILE).get(key)
        if (
            saved and not refresh
            and saved.get("version") == CACHE_VERSION
            and saved["fetched_at"] > time.time() - max_age
            and enough(saved["data"])
        ):
            return saved
        return None

    # Saved data doesn't need Chrome, so don't wait for it.
    if saved := usable_entry():
        return saved
    async with browser_lock:
        if saved := usable_entry():  # Another call may have just fetched it.
            return saved
        async with browser_page() as tab:
            data = await fetch(tab)
        entry = {"fetched_at": time.time(), "data": data, "version": CACHE_VERSION}
        oldest = time.time() - BOOK_SECONDS
        books = {
            k: v for k, v in read_json(BOOKS_CACHE_FILE).items()
            if v.get("fetched_at", 0) > oldest  # So the file doesn't keep growing.
        }
        books[key] = entry
        BOOKS_CACHE_FILE.write_text(json.dumps(books), encoding="utf-8")
        return entry


async def read_page_data(tab, url):
    """Open a book page and return the data Goodreads builds it from, by record."""
    await open_page(tab, url, "#__NEXT_DATA__")
    raw = await tab.evaluate(
        '() => document.getElementById("__NEXT_DATA__")?.textContent ?? ""'
    )
    try:
        return json.loads(raw)["props"]["pageProps"]["apolloState"]
    except (ValueError, KeyError, TypeError):
        DEBUG_HTML.write_text(await tab.content(), encoding="utf-8")
        raise RuntimeError(
            f"Could not read the data in {tab.url}. The page layout may have changed. "
            f"The page was saved to {DEBUG_HTML}."
        ) from None


async def fetch_reviews(tab, book_id, wanted):
    records = await read_page_data(tab, f"{HOME_URL}book/show/{book_id}/reviews")
    total = (query_result(records, "getReviews") or {}).get("totalCount") or 0
    book = find(records, query_result(records, "getBookByLegacyId"))
    title = book.get("titleComplete") or book.get("title") or f"Book {book_id}"
    cards = tab.locator("article.ReviewCard")
    if total:
        try:
            await cards.first.wait_for(timeout=15_000)
        except PlaywrightTimeout:
            DEBUG_HTML.write_text(await tab.content(), encoding="utf-8")
            raise RuntimeError(
                f"No reviews could be read on {tab.url}. The page layout may have "
                f"changed. The page was saved to {DEBUG_HTML}."
            ) from None

    # "Show more reviews" replaces the reviews on the page with the next ones, so
    # they're collected after each click.
    more = tab.locator("button", has=tab.locator('[data-testid="loadMore"]'))
    reviews, seen = [], set()
    while True:
        shown = await tab.evaluate(REVIEWS_JS)
        for review in shown:
            key = review.pop("id") or (review["name"], review["date"])
            if key not in seen:
                seen.add(key)
                reviews.append({
                    **review,
                    "name": html.unescape(review["name"]),
                    "text": shorten(review["text"]),
                })
        if len(reviews) >= wanted or not shown or not await more.count():
            break
        first_link = await tab.evaluate(FIRST_REVIEW_JS)
        await more.first.click()
        try:
            await tab.wait_for_function(
                f"""([link, count]) => {{
                    const now = ({FIRST_REVIEW_JS})();
                    const cards = document.querySelectorAll("article.ReviewCard");
                    return cards.length > count || (now && now !== link);
                }}""",
                arg=[first_link, len(shown)], timeout=15_000,
            )
        except PlaywrightTimeout:
            break  # Return what has loaded rather than fail.
    return {
        "title": title,
        "total": total,
        "reviews": reviews[:REVIEWS_MAX],
        "no_more": not await more.count(),
    }


async def find_current_book(page, book_id):
    """Find a book in the homepage's Currently Reading panel."""
    books = page.locator(".currentlyReadingShelf .gr-book")
    for i in range(await books.count()):
        link = books.nth(i).locator("a[href*='/book/show/']").first
        href = await link.get_attribute("href")
        if re.search(r"/book/show/(\d+)", href)[1] == str(book_id):
            return books.nth(i)
    raise RuntimeError(
        f"Book {book_id} isn't in Currently Reading on the Goodreads homepage. "
        "Nothing was changed."
    )


async def open_progress_form(book):
    form = book.locator(".longTextPopupForm")
    # Leaves out the form's own button of the same name, so a retry can't submit it.
    button = book.locator("button:not(.longTextPopupForm__submitButton)").filter(
        has_text=re.compile(r"^\s*Update progress\s*$")
    )
    # A click can be ignored while the page is still starting up.
    for _ in range(5):
        try:
            await button.click(timeout=3_000)
            await form.wait_for(timeout=3_000)
        except PlaywrightTimeout:
            pass
        if await form.count():
            return form
    raise RuntimeError("The update form didn't open. Nothing was changed.")


async def read_review_page(tab, book_id, expected=None):
    """Open a book's review page and return what it shows.

    Give expected, a test of the result, to stop waiting as soon as the page passes it.
    Only do that when nothing will be clicked, as the page may still be starting up.
    """
    await open_page(tab, f"{HOME_URL}review/edit/{book_id}", ".ReviewForm textarea")
    await tab.locator(".BookRatingStars [role=slider]").wait_for(timeout=15_000)
    if not expected:
        await tab.wait_for_timeout(STARTING_UP)
        return await review_page_now(tab)
    for _ in range(16):
        page = await review_page_now(tab)
        if expected(page):
            return page
        await tab.wait_for_timeout(250)
    return await review_page_now(tab)


async def review_page_now(tab):
    slider = tab.locator(".BookRatingStars [role=slider]")
    rated = "--rated" in (await slider.get_attribute("class") or "")
    shelf = tab.locator(".ReviewShelvingGroup__wtr button").first
    review = tab.locator(".ReviewTextEditor textarea")
    return {
        "title": (await tab.locator(".ReviewBookCard__title").inner_text()).strip(),
        "shelf": (await shelf.inner_text()).strip(),
        "rating": float(await slider.get_attribute("aria-valuenow")) if rated else None,
        "review": (await review.input_value()).strip(),
        "sessions": [to_reading(parts) for parts in await tab.evaluate(SESSIONS_JS)],
    }


async def read_readings_until(tab, book_id, done, tries=4):
    """Read the review page until its readings pass done, or give up and return it.

    For a short while after a change, Goodreads can show the readings from before it,
    so look again a few times before deciding a change didn't save.
    """
    for attempt in range(tries):
        if attempt:
            await tab.wait_for_timeout(5_000)
        page = await read_review_page(tab, book_id)
        if done(page["sessions"]):
            break
    return page


async def click_rating(tab, rating):
    """Click the stars. Goodreads saves the rating at once."""
    star_number = math.ceil(rating)
    star = tab.locator(".BookRatingStars [role=slider] > span").nth(star_number - 1)
    await star.scroll_into_view_if_needed(timeout=5_000)
    box = await star.bounding_box()
    y = box["y"] + box["height"] / 2

    # Move across the star without clicking, to see where each quarter begins.
    places = {}
    for offset in range(1, int(box["width"]), 2):
        await tab.mouse.move(box["x"] + offset, y)
        await tab.wait_for_timeout(50)
        fill = await star.evaluate(STAR_FILL_JS)
        if fill:
            places.setdefault(fill, []).append(box["x"] + offset)
    fills = list(places)
    if len(fills) != 4 or fills[-1] != "full":
        raise RuntimeError(f"The stars work differently than expected ({fills}).")

    quarter = round((rating - (star_number - 1)) * 4)
    wanted = fills[quarter - 1]
    x = places[wanted][len(places[wanted]) // 2]
    await tab.mouse.move(x, y)
    await tab.wait_for_timeout(300)
    if await star.evaluate(STAR_FILL_JS) != wanted:
        raise RuntimeError("The stars didn't show the right rating.")
    try:
        async with tab.expect_response(is_review_save, timeout=4_000):
            await tab.mouse.click(x, y)
    except PlaywrightTimeout:
        pass  # The page is read again afterwards, which shows whether it saved.
    await tab.wait_for_timeout(300)


def is_review_save(response):
    """Whether this is Goodreads' answer to saving something on the review page."""
    return response.request.method == "POST" and "/review/edit/" in response.url


async def fill_date(row, which, value):
    """Set a reading's "started" or "finished" date, or clear it if value is None."""
    # The days on offer depend on the month, so the day goes last.
    parts = (
        [("Year", value.year), ("Month", value.month), ("Day", value.day)] if value
        else [("Day", -1), ("Month", -1), ("Year", -1)]
    )
    for part, number in parts:
        menu = row.get_by_label(re.compile(f"date {which}, {part}$"))
        await menu.select_option(str(number), timeout=5_000)


async def rewrite_readings(tab, keep, dates=None):
    """Remove every reading but the one at position keep, then save the form.

    The reading in progress comes first, then the others from newest to oldest.

    dates holds the "started" and "finished" dates to set for the reading that stays.
    Those not in it are left as they are, and so are the rating and review.
    """
    form = tab.locator(".ReviewForm")
    rows = form.locator(".ReadingSessionRow")
    if not await rows.count():
        await form.locator("button").filter(has_text="Add read date").click(timeout=5_000)
        await rows.first.wait_for(timeout=5_000)
    try:
        # Each reading has its own Remove button, except the one in progress. Go from
        # the last, so the positions of those still to go don't change.
        for position in reversed(range(await rows.count())):
            if position != keep:
                remove = rows.nth(position).get_by_role(
                    "button", name=re.compile(r"^Remove\b")
                )
                await remove.click(timeout=5_000)
        for _ in range(20):
            if await rows.count() == 1:
                break
            await tab.wait_for_timeout(250)
        else:
            raise RuntimeError("The other readings didn't go away. Nothing was saved.")
        for which, value in (dates or {}).items():
            await fill_date(rows.first, which, value)
        # Nothing to post in friends' feeds: this saves the dates.
        await post_review_form(tab, "", False, None, 0)
    except (PlaywrightError, RuntimeError):
        DEBUG_HTML.write_text(await tab.content(), encoding="utf-8")
        raise


async def post_review_form(tab, review, add_to_feed, finished_on, session):
    """Save a review, a finish date or both. Either can be empty."""
    form = tab.locator(".ReviewForm")
    if finished_on:
        rows = form.locator(".ReadingSessionRow")
        if not await rows.count():
            add = form.locator("button").filter(has_text="Add read date")
            await add.click(timeout=5_000)
        await fill_date(rows.nth(session), "finished", finished_on)
    if review:
        await form.locator(".ReviewTextEditor textarea").fill(review, timeout=5_000)
    # A date on its own isn't worth a post in friends' feeds.
    feed = form.locator("input[name=addToUpdateFeed]")
    await feed.set_checked(bool(review) and add_to_feed, force=True, timeout=5_000)
    await form.locator("button[type=submit]").click(timeout=5_000)
    await tab.wait_for_timeout(6_000)


async def click_finished(tab, book_id):
    await open_home(tab)
    form = await open_progress_form(await find_current_book(tab, book_id))
    button = form.locator("button").filter(has_text=re.compile(r"I.m finished", re.I))
    await button.click(timeout=5_000)
    # Goodreads then opens the review page. If it doesn't, the shelf is still checked.
    try:
        await tab.wait_for_url(
            re.compile("/review/"), wait_until="commit", timeout=20_000
        )
    except PlaywrightTimeout:
        pass


def shelf_button(area):
    """The button that shows a book's shelf. It is only there for shelved books."""
    return area.locator("button[aria-label^='Shelved as']:visible").first


async def read_shelf(area):
    button = shelf_button(area)
    if not await button.count():
        return ""
    return re.search(r"'(.+?)'", await button.get_attribute("aria-label"))[1]


async def open_book(tab, book_id, query):
    """Show a book with its shelf button, in the search results if it's there.

    Returns its details and the part of the page that holds its buttons.
    """
    try:
        books = await open_search(tab, query)
    except GoodreadsNotResponding:
        raise
    except RuntimeError:  # No results, which the book's own page can make up for.
        books = []
    for position, book in enumerate(books):
        if book["book_id"] == str(book_id):
            await tab.wait_for_timeout(STARTING_UP)
            return book, tab.locator("li .Book").nth(position)

    # Search may show another edition, so use the book's own page instead.
    await open_page(tab, f"{HOME_URL}book/show/{book_id}", "h1")
    await tab.wait_for_timeout(5_000)  # The user's own shelf loads afterwards.
    title = (await tab.title()).split(" | Goodreads")[0].strip()
    shelf = await read_shelf(tab)
    return {"title": title, "author": "", "my_shelf": shelf, "my_rating": "rated"}, tab


async def ready_to_click(tab, area, choice):
    """Open the shelf menu if it's needed, and return the button that saves choice.

    choice is a shelf's name, or None to remove the book.
    """
    shelved = await read_shelf(area)
    try:
        if choice == "Want to Read" and not shelved:
            button = area.locator(
                "button[aria-label*='shelve book as want to read' i]:visible"
            ).first
        else:
            # The arrow opens the menu for books that aren't shelved, without saving.
            arrow = area.locator(
                "button[aria-label*='choose a shelf for this book' i]:visible"
            ).first
            await (shelf_button(area) if shelved else arrow).click(timeout=10_000)
            menu = tab.locator("[role=dialog] .WTRStepShelving")
            button = (
                menu.get_by_role("button", name=choice, exact=True) if choice
                else menu.locator(".WTRStepShelving__removeButton button")
            )
        await button.click(trial=True, timeout=10_000)  # Check it can be clicked.
    except PlaywrightTimeout:
        DEBUG_HTML.write_text(await tab.content(), encoding="utf-8")
        raise RuntimeError(
            "The shelf buttons look different than expected. Nothing was changed. The "
            f"page was saved to {DEBUG_HTML}."
        ) from None
    return button


async def save_shelf(tab, area, book, book_id, choice):
    """Click the button for choice and wait for the book to show its new shelf."""
    unclear = (
        f"The change to {describe(book)} was sent, but it's unclear whether Goodreads "
        "saved it. Do not try again. Ask the user to check Goodreads."
    )
    button = await ready_to_click(tab, area, choice)
    forget(HOME, "currently-reading", "to-read", "read", "did-not-finish")
    shelf = ""
    try:
        await button.click(timeout=5_000)
        if choice is None:
            # Goodreads asks "are you sure?".
            sure = (
                tab.locator("[role=dialog] button:visible")
                .filter(has_text=re.compile(r"^\s*(yes|remove|confirm|delete)\b", re.I))
                .filter(has_not_text=re.compile("remove from my shelf", re.I))
            )
            await sure.last.click(timeout=10_000)
        for _ in range(20):
            await tab.wait_for_timeout(500)
            shelf = await read_shelf(area)
            if shelf.lower() == (choice or "").lower():
                # The button changes once Goodreads has answered. That wasn't measured for
                # removing a book, so allow longer.
                await tab.wait_for_timeout(500 if choice else 2_000)
                return
        DEBUG_HTML.write_text(await tab.content(), encoding="utf-8")
    except PlaywrightError:
        raise RuntimeError(unclear) from None
    raise RuntimeError(
        f"{unclear} The page still shows {shelf or 'no shelf'}, and was saved to "
        f"{DEBUG_HTML}."
    )


async def edit_current_reading(tab, book_id, started_on, clear):
    """Set when the reading in progress started, delete the other readings, or both.

    started_on can be None to leave it as it is. Returns whether anything was changed.
    """
    # A reading that was only just started can take a while to show.
    readings = (await read_readings_until(
        tab, book_id, lambda now: sum(r["open"] for r in now) == 1
    ))["sessions"]
    in_progress = [i for i, reading in enumerate(readings) if reading["open"]]
    if len(in_progress) != 1:
        raise RuntimeError(
            f"Expected 1 reading in progress, but found {len(in_progress)}."
        )
    [position] = in_progress
    new_start = started_on is not None and readings[position]["started"] != started_on
    clear = clear and len(readings) > 1
    if not new_start and not clear:
        return False

    forget(HOME, "currently-reading")
    if clear:
        await rewrite_readings(tab, position, {"started": started_on} if new_start else {})
    else:
        row = tab.locator(".ReviewForm .ReadingSessionRow").nth(position)
        await fill_date(row, "started", started_on)
        # Nothing to post in friends' feeds: this saves the date.
        await post_review_form(tab, "", False, None, 0)

    def saved(now):
        current = [reading for reading in now if reading["open"]]
        return (
            len(current) == 1
            and len(now) == (1 if clear else len(readings))
            and (not new_start or current[0]["started"] == started_on)
        )

    after = (await read_readings_until(tab, book_id, saved))["sessions"]
    if not saved(after):
        raise RuntimeError(
            "The readings are now: " + "; ".join(r["text"] for r in after) + "."
        )
    return True
