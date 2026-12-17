"""Goodreads MCP server.

python server.py login     sign in to Goodreads once, in a visible browser
python server.py test      fetch everything fresh and print a summary, without MCP
python server.py update <book_id> <page>   try update_progress, without MCP
python server.py ask on|off                ask before changing Goodreads (default on)
python server.py           run the MCP server (your MCP client does this)
"""
import asyncio
import csv
import io
import json
import re
import sys
import time
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout
from playwright.async_api import async_playwright

HOME_URL = "https://www.goodreads.com/"
MY_BOOKS_URL = "https://www.goodreads.com/review/list"
BOOKS_PER_PAGE = 100

# Goodreads is only contacted again once saved data is older than this.
CACHE_SECONDS = 4 * 60 * 60

# Holds your Goodreads sign-in cookies, so keep this folder private.
PROFILE_DIR = Path.home() / ".goodreads-mcp"

# The address of your "Currently Reading" shelf page. The login command saves it.
SHELF_URL_FILE = PROFILE_DIR / "shelf_url.txt"

# Fetched data, by shelf name, plus HOME for what comes from the homepage.
CACHE_FILE = PROFILE_DIR / "cache.json"
HOME = "home"

# Only the user changes this, with the ask command. There is no tool for it.
SETTINGS_FILE = PROFILE_DIR / "settings.json"

# When a page can't be read, it is saved here so the cause can be found.
DEBUG_HTML = PROFILE_DIR / "debug.html"

Shelf = Literal["currently-reading", "to-read", "read"]
READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
CHANGES_ACCOUNT = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, openWorldHint=True
)

mcp = FastMCP(
    "goodreads",
    instructions=(
        "Reads the user's own Goodreads shelves and Reading Challenge, and updates "
        "their reading progress. For general "
        "questions about a book, such as what it is about, answer from general "
        "knowledge or the web first instead of using these tools."
    ),
)

# Chrome can't open the same profile twice, so calls take turns.
browser_lock = asyncio.Lock()


def open_browser(p):
    # Goodreads returns an empty page to headless Chrome, so use a visible window.
    return p.chromium.launch_persistent_context(
        PROFILE_DIR, channel="chrome", headless=False
    )


@asynccontextmanager
async def browser_page():
    async with async_playwright() as p:
        context = await open_browser(p)
        try:
            yield await context.new_page()
        finally:
            await context.close()


def shelf_address(shelf, page_number=1):
    if not SHELF_URL_FILE.exists():
        raise RuntimeError("Not set up yet. The user must run 'python server.py login'.")
    user_id = re.search(r"/list/(\d+)", SHELF_URL_FILE.read_text(encoding="utf-8"))[1]
    query = {"shelf": shelf, "per_page": BOOKS_PER_PAGE, "page": page_number}
    return f"{MY_BOOKS_URL}/{user_id}?{urlencode(query)}"


async def open_page(page, url, ready):
    """Go to url and wait for the ready selector, or explain what went wrong."""
    await page.goto(url, wait_until="domcontentloaded")
    try:
        await page.wait_for_selector(ready, state="attached", timeout=15_000)
    except PlaywrightTimeout:
        DEBUG_HTML.write_text(await page.content(), encoding="utf-8")
        raise RuntimeError(
            f"Could not read {page.url}. The user may need to run "
            "'python server.py login', or the page layout has changed. "
            f"The page was saved to {DEBUG_HTML}."
        ) from None


# Most of these columns are hidden on the page, but they are always in its HTML.
SHELF_JS = r"""rows => rows.map(row => {
    const tidy = value => (value ?? "").replace(/\s+/g, " ").trim();
    const text = selector => tidy(row.querySelector(selector)?.textContent);
    const all = selector =>
        [...row.querySelectorAll(selector)].map(e => tidy(e.textContent)).join("; ");
    const number = value => parseFloat((value ?? "").replace(/,/g, "")) || null;
    const link = row.querySelector("td.title a");
    return {
        book_id: link?.getAttribute("href").match(/\/book\/show\/(\d+)/)?.[1] ?? "",
        title: tidy(link?.textContent),
        author: text("td.author a"),
        pages: number(text("td.num_pages .value")),
        avg_rating: number(text("td.avg_rating .value")),
        my_rating: number(row.querySelector("td.rating .stars")?.dataset.rating),
        date_started: all(".date_started_value"),
        date_read: all(".date_read_value"),
        date_added: text("td.date_added .value span"),
    };
})"""


async def fetch_shelf(page, shelf):
    books = {}
    page_number = 1
    while True:
        await open_page(page, shelf_address(shelf, page_number), "#booksBody")
        rows = await page.locator("#booksBody tr.bookalike").evaluate_all(SHELF_JS)
        before = len(books)
        books.update({row["book_id"]: row for row in rows})
        if len(rows) < BOOKS_PER_PAGE or len(books) == before:
            return list(books.values())
        page_number += 1


HOME_JS = r"""() => {
    const progress = {};
    for (const book of document.querySelectorAll(".currentlyReadingShelf .gr-book")) {
        const id = book.querySelector("a[href*='/book/show/']")
            ?.getAttribute("href").match(/\/book\/show\/(\d+)/)?.[1];
        const bar = book.querySelector(".gr-progressBar")?.textContent.trim();
        if (id && bar) progress[id] = bar;
    }
    const panel = document.querySelector(".readingChallenge");
    const bar = panel?.querySelector("progress");
    const challenge = bar ? {
        name: panel.querySelector("h3")?.textContent.trim(),
        books_completed: Number(bar.getAttribute("value")),
        goal: Number(bar.getAttribute("max")),
        status: panel.querySelector(".readingChallengeStatusBox__message")
            ?.textContent.trim() ?? "",
    } : null;
    return {progress, challenge};
}"""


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


def read_json(file):
    try:
        return json.loads(file.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def save_to_cache(key, data):
    cache = read_json(CACHE_FILE)
    cache[key] = {"fetched_at": time.time(), "data": data}
    CACHE_FILE.write_text(json.dumps(cache), encoding="utf-8")


async def load(*keys, refresh=False):
    """Return the saved entry for each key, fetching those that are missing or old."""
    async with browser_lock:
        cache = read_json(CACHE_FILE)
        oldest = time.time() - CACHE_SECONDS
        needed = [
            key for key in keys
            if refresh or key not in cache or cache[key]["fetched_at"] < oldest
        ]
        if needed:
            async with browser_page() as page:
                for key in needed:
                    data = await (
                        fetch_home(page) if key == HOME else fetch_shelf(page, key)
                    )
                    save_to_cache(key, data)
            cache = read_json(CACHE_FILE)
        return [cache[key] for key in keys]


def fetched_at(*entries):
    oldest = min(entry["fetched_at"] for entry in entries)
    return datetime.fromtimestamp(oldest).strftime("%Y-%m-%d %H:%M")


@mcp.tool(annotations=READ_ONLY, structured_output=False)
async def get_shelf(shelf: Shelf, refresh: bool = False) -> str:
    """Get every book on one of the user's Goodreads shelves, as CSV.

    Shelves: "currently-reading", "to-read" (Want to Read) and "read" (finished).
    Use this for what the user is reading, has read or wants to read, and to base
    recommendations on their taste.

    Columns, left out when empty for the whole shelf: book_id, title, author, pages,
    avg_rating (all Goodreads users), my_rating (the user's own, in quarter stars,
    blank if unrated), progress (current page/total pages), date_started, date_read,
    date_added. A book's page is https://www.goodreads.com/book/show/<book_id>.

    Results are saved for 4 hours. Set refresh only if the user asks for the latest
    data or says they changed something on Goodreads since the time shown.
    """
    if shelf == "currently-reading":
        entry, home = await load(shelf, HOME, refresh=refresh)
        progress = home["data"]["progress"]
        books = [
            {**book, "progress": progress.get(book["book_id"], "")}
            for book in entry["data"]
        ]
        when = fetched_at(entry, home)
    else:
        [entry] = await load(shelf, refresh=refresh)
        books = entry["data"]
        when = fetched_at(entry)

    output = io.StringIO()
    if books:
        columns = [c for c in books[0] if any(book[c] for book in books)]
        writer = csv.DictWriter(
            output, columns, extrasaction="ignore", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(books)
    return f"{len(books)} books on {shelf}, fetched {when}\n\n{output.getvalue()}"


@mcp.tool(annotations=READ_ONLY)
async def get_reading_challenge(refresh: bool = False) -> dict[str, str | int]:
    """Get the user's progress in this year's Goodreads Reading Challenge.

    Returns the goal, books completed and days left in the year. To plan how to
    reach the goal, also call get_shelf: "currently-reading" for pages left in books
    in progress, "to-read" for short books to pick next, and "read" for their taste.

    Results are saved for 4 hours. Set refresh only if the user asks for the latest
    data or says they changed something on Goodreads since the time shown.
    """
    [home] = await load(HOME, refresh=refresh)
    challenge = home["data"]["challenge"]
    if not challenge:
        raise RuntimeError("No Reading Challenge was found on the Goodreads homepage.")
    today = date.today()
    return {
        **challenge,
        "today": today.isoformat(),
        "days_left_after_today": (date(today.year, 12, 31) - today).days,
        "fetched": fetched_at(home),
    }


# Changes the user has been shown but hasn't approved yet.
previews = set()


def ask_before_changes():
    return read_json(SETTINGS_FILE).get("ask_before_changes") is not False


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


@mcp.tool(annotations=CHANGES_ACCOUNT)
async def update_progress(
    book_id: int,
    page: int | None = None,
    percent: int | None = None,
    confirmed: bool = False,
) -> str:
    """Update how far the user has read in a book they are currently reading.

    Get book_id from get_shelf("currently-reading"), matching the title the user
    gave. If more than one book could match, ask which one they mean. Give either
    page or percent, whichever the user said.

    The first call usually saves nothing and returns a preview. Show it to the user,
    and only once they agree, call again with the same values and confirmed=true.
    Never set confirmed without the user's answer to that preview.

    This does not mark a book as finished. If the result is unclear, do not call
    again: tell the user to check Goodreads, since a repeat could post twice.
    """
    if (page is None) == (percent is None):
        raise RuntimeError("Give either page or percent, not both.")
    unit, value = ("page", page) if percent is None else ("percent", percent)
    if value < 1 or (unit == "percent" and value > 100):
        raise RuntimeError(f"{value} isn't a valid {unit}. Nothing was changed.")

    async with browser_lock, browser_page() as tab:
        await open_home(tab)
        book = await find_current_book(tab, book_id)
        title = (await book.locator(".gr-book__title").inner_text()).strip()
        bar = book.locator(".gr-progressBar")
        before = (await bar.inner_text()).strip() if await bar.count() else "not started"
        form = await open_progress_form(book)

        # The bar looks like "150/256 (59%)" and the form says "of 256".
        numbers = before.replace(",", "")
        pages = re.search(r"(\d+)\s*/\s*(\d+)", numbers)
        percentage = re.search(r"(\d+)\s*%", numbers)
        form_text = (await form.inner_text()).replace(",", "")
        total = re.search(r"\bof\s+(\d+)", form_text)
        total = int(pages[2] if pages else total[1]) if pages or total else None
        current = pages if unit == "page" else percentage
        backwards = bool(current) and value < int(current[1])

        if unit == "page" and total and value > total:
            raise RuntimeError(
                f"{title} has {total} pages on Goodreads, so page {value} is past the "
                "end. Nothing was changed. The user's copy may be another edition, in "
                "which case percent works better."
            )
        if current and value == int(current[1]):
            return f"{title} is already at {before}. Nothing was changed."

        change = (book_id, unit, value, before)
        if (ask_before_changes() or backwards) and not (
            confirmed and change in previews
        ):
            previews.add(change)
            return (
                f"NOT SAVED YET. {title}: {before} -> {unit} {value}"
                + (f" of {total}" if unit == "page" and total else "")
                + (". This goes BACKWARDS, so point that out" if backwards else "")
                + ". Ask the user to confirm. If they'd rather not be asked each time, "
                "they can run 'python server.py ask off' themselves."
            )
        previews.discard(change)

        try:
            symbol = re.compile(r"^\s*[#]\s*$" if unit == "page" else r"^\s*%\s*$")
            toggle = form.locator(".buttonToggle").filter(has_text=symbol)
            if await toggle.is_enabled(timeout=5_000):  # The one in use is disabled.
                await toggle.click(timeout=5_000)
                await form.locator(".buttonToggle[disabled]").filter(
                    has_text=symbol
                ).wait_for(timeout=5_000)
            box = form.locator(".updateReadingProgress__headerInput")
            await box.fill(str(value), timeout=5_000)
            if await box.input_value() != str(value):
                raise RuntimeError("The form didn't accept the number. Nothing was changed.")
            submit = form.locator(".longTextPopupForm__submitButton")
            await submit.click(trial=True, timeout=5_000)  # Check it can be clicked.
        except PlaywrightTimeout:
            raise RuntimeError(
                "The update form looks different than expected. Nothing was changed."
            ) from None

        unclear = (
            f"The update to {title} was sent, but it's unclear whether Goodreads saved "
            "it. Do not try again. Ask the user to check Goodreads."
        )
        # Forget the old progress first, so it can't look like the update failed.
        cache = read_json(CACHE_FILE)
        cache.pop(HOME, None)
        CACHE_FILE.write_text(json.dumps(cache), encoding="utf-8")
        try:
            await submit.click(timeout=5_000)
            await form.wait_for(state="detached", timeout=15_000)
            home = await fetch_home(tab)
        except (PlaywrightError, RuntimeError):
            raise RuntimeError(unclear) from None
        save_to_cache(HOME, home)

    after = home["progress"].get(str(book_id), "no progress")
    saved = re.search(
        r"(\d+)\s*/" if unit == "page" else r"(\d+)\s*%", after.replace(",", "")
    )
    rounding = 0 if unit == "page" else 1  # Goodreads may store the nearest page.
    if not saved or abs(int(saved[1]) - value) > rounding:
        raise RuntimeError(f"{unclear} It now shows {after}, and showed {before} before.")
    return f"Saved. {title}: {before} -> {after}"


async def update(book_id, page):
    try:
        print(await update_progress(book_id, page=page))
        if previews and input("Save this? [y/N] ").strip().lower() == "y":
            print(await update_progress(book_id, page=page, confirmed=True))
    except RuntimeError as error:
        sys.exit(f"FAILED: {error}")


async def test():
    shelves = ["currently-reading", "to-read", "read"]
    try:
        await load(*shelves, HOME, refresh=True)
        for shelf in shelves:
            lines = (await get_shelf(shelf)).splitlines()
            print("\n".join(lines[:8]))  # Summary, blank line, header, five books.
            print("...\n" if len(lines) > 8 else "")
        print(await get_reading_challenge())
    except RuntimeError as error:
        sys.exit(f"FAILED: {error}")


async def login():
    print("Sign in to Goodreads in the Chrome window. It closes by itself when done.")
    async with browser_page() as page:
        # Goodreads sends this address to sign-in if needed, then to
        # /review/list/<user id>, which is where we get the user's ID.
        await page.goto(MY_BOOKS_URL, wait_until="domcontentloaded")
        my_books = re.compile(rf"^{re.escape(MY_BOOKS_URL)}/(\d+)")
        try:
            await page.wait_for_url(
                my_books, wait_until="domcontentloaded", timeout=300_000
            )
        except PlaywrightError:
            sys.exit("Sign-in wasn't finished within 5 minutes, or Chrome was closed. "
                     "Nothing was saved. Run login again to retry.")
        user_id = my_books.match(page.url).group(1)

    SHELF_URL_FILE.write_text(
        f"{MY_BOOKS_URL}/{user_id}?shelf=currently-reading", encoding="utf-8"
    )
    CACHE_FILE.unlink(missing_ok=True)  # It may belong to another account.
    print("Done. Run 'python server.py test' to check it.")


if __name__ == "__main__":
    if sys.argv[1:] == ["login"]:
        asyncio.run(login())
    elif sys.argv[1:2] == ["update"] and len(sys.argv) == 4:
        asyncio.run(update(int(sys.argv[2]), int(sys.argv[3])))
    elif sys.argv[1:] in (["ask", "on"], ["ask", "off"]):
        SETTINGS_FILE.write_text(
            json.dumps({"ask_before_changes": sys.argv[2] == "on"}), encoding="utf-8"
        )
        print(f"Asking before changes is {sys.argv[2]}.")
    elif len(sys.argv) > 1 and sys.argv[1] != "test":
        sys.exit(__doc__)
    elif sys.argv[1:2] == ["test"]:
        asyncio.run(test())
    else:
        mcp.run()
