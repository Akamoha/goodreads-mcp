"""Goodreads MCP server.

python server.py login     sign in to Goodreads once, in a visible browser
python server.py test      fetch everything fresh and print a summary, without MCP
python server.py ask on|off                ask before changing Goodreads (default on)
python server.py window on|off             show Chrome while it works (default off)
python server.py search <words>            try search_books, without MCP
python server.py shelf <shelf>             try get_shelf, without MCP
python server.py book <book_id>            try get_book, without MCP
python server.py reviews <book_id> [count] try get_reviews, without MCP

These try a tool without MCP, and do change Goodreads. Except for remove, they ask
first unless you turned that off. remove asks only for rated or reviewed Read books:
python server.py update <book_id> <page>
python server.py rate <book_id> <rating> [review]
python server.py finish <book_id> [rating] [review]
(add --date=YYYY-MM-DD to rate or finish to set the finish date)
python server.py dates <book_id> <finished YYYY-MM-DD> [started YYYY-MM-DD]
python server.py shelve <book_id> to-read|currently-reading|read|did-not-finish <words>
(add --old-dates=keep or --old-dates=clear to shelve when rereading a Read book)
python server.py remove <book_id> <words>
(<words> are what to search for to find the book, such as its title)

python server.py           run the MCP server (your MCP client does this)
"""
import asyncio
import csv
import html
import io
import json
import math
import re
import sys
import time
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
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
CACHE_VERSION = 3
HOME = "home"

# Book pages and their reviews, kept apart from cache.json because there can be many.
BOOKS_CACHE_FILE = PROFILE_DIR / "books.json"
BOOK_SECONDS = 7 * 24 * 60 * 60

# Reviews: how many to return by default and at most, and how long each may be.
REVIEWS_DEFAULT = 30
REVIEWS_MAX = 100
REVIEW_CHARACTERS = 1500

# Only the user changes these, with the ask and window commands. No tool does.
SETTINGS_FILE = PROFILE_DIR / "settings.json"

# When a page can't be read, it is saved here so the cause can be found.
DEBUG_HTML = PROFILE_DIR / "debug.html"

Shelf = Literal["currently-reading", "to-read", "read", "did-not-finish"]
READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
CHANGES_ACCOUNT = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, openWorldHint=True
)

mcp = FastMCP(
    "goodreads",
    instructions=(
        "Reads the user's own Goodreads shelves and Reading Challenge, searches for "
        "books, reads a book's details, friends' opinions and readers' reviews, and "
        "updates their shelves, reading progress, finished books, ratings and "
        "reviews. For general questions about a book, such as what it is about, "
        "answer from general knowledge or the web first, then offer what Goodreads "
        "readers or the user's friends think."
    ),
)

# Chrome can't open the same profile twice, so calls take turns.
browser_lock = asyncio.Lock()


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
    const number = value => parseFloat((value ?? "").replace(/,/g, "")) || null;
    const link = row.querySelector("td.title a");

    // Each date is marked with the ID of its reading, so starts and finishes pair up.
    // The newest reading comes first.
    const readings = [];
    const byId = {};
    for (const span of row.querySelectorAll(".date_started_value, .date_read_value")) {
        const holder = span.closest(".editable_date");
        const id = [...(holder?.classList ?? [])]
            .map(c => c.match(/^date_(?:started|read)_(.+)$/)?.[1])
            .find(Boolean) ?? String(readings.length);
        if (!byId[id]) readings.push(byId[id] = {started: "", finished: ""});
        const value = tidy(span.textContent);
        byId[id][span.matches(".date_started_value") ? "started" : "finished"] =
            /not set/i.test(value) ? "" : value;
    }
    const [latest = {started: "", finished: ""}, ...earlier] = readings;

    return {
        book_id: link?.getAttribute("href").match(/\/book\/show\/(\d+)/)?.[1] ?? "",
        title: tidy(link?.textContent),
        author: text("td.author a"),
        pages: number(text("td.num_pages .value")),
        avg_rating: number(text("td.avg_rating .value")),
        my_rating: number(row.querySelector("td.rating .stars")?.dataset.rating),
        times_read: number(text("td.read_count .value")),
        date_started: latest.started,
        date_read: latest.finished,
        earlier_reads: earlier
            .map(r => `${r.started || "?"} to ${r.finished || "?"}`).join("; "),
        date_added: text("td.date_added .value span"),
    };
})"""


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


# How many books Goodreads says are on a shelf, from its link in the list of shelves,
# such as "Read (70)". null if it can't be found.
SHELF_COUNT_JS = r"""name => {
    for (const link of document.querySelectorAll("a[href*='shelf=']")) {
        if (new URL(link.href).searchParams.get("shelf") !== name) continue;
        const count = link.textContent.match(/\((\d[\d,]*)\)/);
        if (count) return Number(count[1].replace(/,/g, ""));
    }
    return null;
}"""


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


def change_setting(name, value):
    settings = {**read_json(SETTINGS_FILE), name: value}
    SETTINGS_FILE.write_text(json.dumps(settings), encoding="utf-8")


def save_to_cache(key, data):
    cache = read_json(CACHE_FILE)
    cache[key] = {"fetched_at": time.time(), "data": data, "version": CACHE_VERSION}
    CACHE_FILE.write_text(json.dumps(cache), encoding="utf-8")


def forget(*keys):
    """Drop saved data that is about to change, so it can't look like a save failed."""
    cache = read_json(CACHE_FILE)
    for key in keys:
        cache.pop(key, None)
    CACHE_FILE.write_text(json.dumps(cache), encoding="utf-8")
    # Saved book pages include the user's shelf and rating, which may now change.
    books = read_json(BOOKS_CACHE_FILE)
    kept = {key: entry for key, entry in books.items() if not key.startswith("book:")}
    if kept != books:
        BOOKS_CACHE_FILE.write_text(json.dumps(kept), encoding="utf-8")


async def load(*keys, refresh=False):
    """Return the saved entry for each key, fetching those that are missing or old."""
    async with browser_lock:
        cache = read_json(CACHE_FILE)
        oldest = time.time() - CACHE_SECONDS
        needed = [
            key for key in keys
            if refresh or key not in cache or cache[key]["fetched_at"] < oldest
            # Older saved data may be incomplete, or lack newer columns.
            or cache[key].get("version") != CACHE_VERSION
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


def to_csv(books):
    """Turn books into CSV, leaving out columns that are empty for all of them."""
    output = io.StringIO()
    if books:
        columns = [c for c in books[0] if any(book[c] for book in books)]
        writer = csv.DictWriter(
            output, columns, extrasaction="ignore", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(books)
    return output.getvalue()


@mcp.tool(annotations=READ_ONLY, structured_output=False)
async def get_shelf(shelf: Shelf, refresh: bool = False) -> str:
    """Get every book on one of the user's Goodreads shelves, as CSV.

    Shelves: "currently-reading", "to-read" (Want to Read), "read" (finished) and
    "did-not-finish" (given up on).
    Use this for what the user is reading, has read or wants to read, and to base
    recommendations on their taste.

    Columns, left out when empty for the whole shelf: book_id, title, author, pages,
    avg_rating (all Goodreads users), my_rating (the user's own, in quarter stars,
    blank if unrated), progress (current page/total pages), times_read, date_started
    and date_read (of the latest reading), earlier_reads (the dates of each earlier
    reading, newest first) and date_added. A book's page is
    https://www.goodreads.com/book/show/<book_id>. For books the user has read more
    than once, use the "read" shelf and look for times_read above 1.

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

    return f"{len(books)} books on {shelf}, fetched {when}\n\n{to_csv(books)}"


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


SEARCH_JS = r"""() => [...document.querySelectorAll("li .Book")].map(book => {
    const text = name => (book.querySelector(`[data-testid="${name}"]`)?.textContent ?? "")
        .replace(/\s+/g, " ").trim();
    const digits = name => text(name).replace(/\D/g, "");
    const href = book.querySelector("a[href*='/book/show/']")?.getAttribute("href") ?? "";
    const shelf = book.querySelector("button[aria-label^='Shelved as']");
    const stars = book.querySelector(".BookRatingStars [aria-label^='Rating ']");
    const unrated = book.querySelector(".QuarterStarRatingTrigger--unrated");
    return {
        book_id: href.match(/\/book\/show\/(\d+)/)?.[1] ?? "",
        title: text("book-item-title"),
        author: text("book-item-contributors"),
        avg_rating: text("book-item-rating"),
        ratings: digits("book-item-ratings-count"),
        published: text("book-item-publication-year").match(/\d{4}/)?.[0] ?? "",
        editions: digits("book-item-editions-count"),
        my_shelf: shelf?.getAttribute("aria-label").match(/'(.+?)'/)?.[1] ?? "",
        my_rating: unrated ? ""
            : stars?.getAttribute("aria-label").match(/[\d.]+/)?.[0] ?? "rated",
    };
})"""

# Books from recent searches, so a change can be previewed without opening Chrome.
# The page is always checked again before anything is clicked.
found_books = {}
FOUND_SECONDS = 15 * 60


async def open_search(tab, query):
    """Search Goodreads and return the results, in the order they are on the page."""
    await tab.goto(
        f"{HOME_URL}search?{urlencode({'q': query})}", wait_until="domcontentloaded"
    )
    try:
        await tab.wait_for_selector("li .Book", timeout=15_000)
    except PlaywrightTimeout:
        DEBUG_HTML.write_text(await tab.content(), encoding="utf-8")
        raise RuntimeError(
            f"No results were found for '{query}', or the page couldn't be read. "
            f"Try other words. The page was saved to {DEBUG_HTML}."
        ) from None
    await tab.wait_for_timeout(4_000)  # The user's own shelves load afterwards.
    books = await tab.evaluate(SEARCH_JS)
    for book in books:
        found_books[book["book_id"]] = {**book, "found_at": time.time()}
    return books


@mcp.tool(annotations=READ_ONLY, structured_output=False)
async def search_books(query: str) -> str:
    """Search all of Goodreads for a book by title, author or both.

    Use this to get the book_id of a book that isn't on the user's shelves, such as one
    they want to add. For books already on a shelf, get_shelf is better.

    Returns up to 20 results as CSV: book_id, title, author, avg_rating, ratings (how
    many), published, editions, my_shelf (the user's shelf, if it's on one) and my_rating.
    Columns are left out when empty for every result. The same title can belong to
    different books, so check the author, and ask the user if it's not clear which one
    they mean.
    """
    async with browser_lock, browser_page() as tab:
        books = await open_search(tab, query)
    return f"{len(books)} results for '{query}'\n\n{to_csv(books)}"


async def load_book_page(key, max_age, fetch, refresh, enough=lambda data: True):
    """Return the saved entry for key, or fetch it with fetch(tab) and save it."""
    async with browser_lock:
        saved = read_json(BOOKS_CACHE_FILE).get(key)
        if (
            saved and not refresh
            and saved.get("version") == CACHE_VERSION
            and saved["fetched_at"] > time.time() - max_age
            and enough(saved["data"])
        ):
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


def find(records, value):
    """Follow a link from one record to another, such as from a review to its author."""
    if isinstance(value, dict) and "__ref" in value:
        return records.get(value["__ref"]) or {}
    return value or {}


def query_result(records, name):
    for key, value in records.get("ROOT_QUERY", {}).items():
        if key == name or key.startswith(name + "("):
            return value
    return None


def to_date(milliseconds):
    if milliseconds is None:
        return ""
    # fromtimestamp fails for dates before 1970 on Windows, so count from 1970.
    return (date(1970, 1, 1) + timedelta(milliseconds=milliseconds)).isoformat()


def plain_text(value):
    """Turn a review or description from HTML into text, cutting long ones short."""
    text = re.sub(r"<br\s*/?>", "\n", value or "", flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return shorten(re.sub(r"\n{3,}", "\n\n", text).strip())


def shorten(text):
    if len(text) <= REVIEW_CHARACTERS:
        return text
    return f"{text[:REVIEW_CHARACTERS].rstrip()}... [cut short, {len(text)} characters]"


def stars(review):
    # Goodreads keeps quarter stars in preciseRating. 0 means stars weren't given.
    return review.get("preciseRating") or review.get("rating") or None


def names(edges, count):
    found = [find({}, edge.get("node")).get("name", "") for edge in edges or []]
    found = [name for name in found if name]
    more = (count or 0) - len(found)
    return found + [f"and {more} more"] if more > 0 else found


def star_label(count):
    return "1 star" if count == 1 else f"{count} stars"


def read_book(records):
    book = find(records, query_result(records, "getBookByLegacyId"))
    if not book:
        raise RuntimeError("The book page has no book details. Check the book_id.")
    work = find(records, book.get("work"))
    details = book.get("details") or {}
    stats = work.get("stats") or {}
    work_details = work.get("details") or {}
    author = find(records, (book.get("primaryContributorEdge") or {}).get("node"))
    description = book.get('description({"stripped":true})') or book.get("description")

    # The user's own shelf and rating.
    my_shelving = find(records, book.get("viewerShelving"))
    my_review = find(records, my_shelving.get("review"))

    # Friends and people the user follows.
    friends_reviews = []
    connection = query_result(records, "getWorkSocialReviews") or {}
    for edge in connection.get("edges") or []:
        review = find(records, edge.get("node"))
        if not review or review.get("id") == my_review.get("id"):
            continue
        friends_reviews.append({
            "name": find(records, review.get("creator")).get("name", ""),
            "stars": stars(review),
            "date": to_date(review.get("createdAt")),
            "likes": review.get("likeCount") or 0,
            "has_spoilers": bool(review.get("spoilerStatus")),
            "text": plain_text(review.get("text")),
        })
    friends_ratings, friends_shelves = {}, {}
    for signal in query_result(records, "getWorkSocialSignals") or []:
        who = names(signal.get("edges"), signal.get("count"))
        if signal.get("__typename") == "RatingsSocialSignal" and who:
            friends_ratings[star_label(signal.get("rating"))] = who
        elif signal.get("__typename") == "ShelvingsSocialSignal" and who:
            friends_shelves[signal.get("displayName") or signal.get("shelfName")] = who

    distribution = stats.get("ratingsCountDist") or []
    return {
        "book_id": book.get("legacyId"),
        "title": book.get("titleComplete") or book.get("title", ""),
        "author": author.get("name", ""),
        "series": [
            f"{find(records, s.get('series')).get('title', '')} #{s.get('userPosition')}"
            for s in book.get("bookSeries") or []
        ],
        "genres": [
            g["genre"]["name"] for g in book.get("bookGenres") or [] if g.get("genre")
        ],
        "description": plain_text(description),
        "pages": details.get("numPages"),
        "format": details.get("format"),
        "this_edition_published": to_date(details.get("publicationTime")),
        "publisher": details.get("publisher"),
        "first_published": to_date(work_details.get("publicationTime")),
        "awards": [
            " ".join(filter(None, [
                a.get("name"), a.get("category"),
                (a.get("designation") or "").lower(), to_date(a.get("awardedAt"))[:4],
            ]))
            for a in work_details.get("awardsWon") or []
        ],
        "avg_rating": stats.get("averageRating"),
        "ratings": stats.get("ratingsCount"),
        "ratings_by_stars": {
            star_label(stars_given): count
            for stars_given, count in zip(range(1, 6), distribution)
        },
        "text_reviews": stats.get("textReviewsCount"),
        "my_shelf": (my_shelving.get("shelf") or {}).get("displayName", ""),
        "my_rating": stars(my_review),
        "friends_reviews": friends_reviews,
        "friends_ratings_without_review": friends_ratings,
        "friends_shelves": friends_shelves,
        "url": f"{HOME_URL}book/show/{book.get('legacyId')}",
    }


@mcp.tool(annotations=READ_ONLY, structured_output=False)
async def get_book(book_id: int, refresh: bool = False) -> dict:
    """Get a book's Goodreads details, the user's shelf for it and what friends think.

    Returns title, author, series, genres, description, pages, format, publication
    dates, awards, average rating with how many ratings at each star, the user's
    shelf and rating (my_shelf, my_rating), and their friends' reviews, star ratings
    and shelves for it. Use it for Goodreads-specific facts, such as the rating, page
    count or what the user's friends thought. For what a book is about, general
    knowledge is usually enough. To summarise what readers in general say, use
    get_reviews. Get the book_id from get_shelf or search_books.

    Results are saved for 7 days, and dropped when the user changes anything with
    these tools. Set refresh only if the user asks for the latest data or says they
    changed something on Goodreads since the time shown.
    """
    async def fetch(tab):
        return read_book(await read_page_data(tab, f"{HOME_URL}book/show/{book_id}"))

    entry = await load_book_page(f"book:{book_id}", BOOK_SECONDS, fetch, refresh)
    return {**entry["data"], "fetched": fetched_at(entry)}


# Reads the review cards on a book's reviews page. Parts marked as spoilers are
# hidden on the page, so they're kept but marked in the text.
REVIEWS_JS = r"""() => [...document.querySelectorAll("article.ReviewCard")].map(card => {
    const tidy = value => (value ?? "").replace(/[ \t]+/g, " ").trim();
    const formatted = card.querySelector(".ReviewText .Formatted");
    let text = "";
    if (formatted) {
        const copy = formatted.cloneNode(true);
        copy.querySelectorAll("label.spoiler")
            .forEach(part => part.replaceWith(`[spoiler: ${part.textContent}]`));
        copy.querySelectorAll("input").forEach(input => input.remove());
        copy.querySelectorAll("br").forEach(br => br.replaceWith("\n"));
        text = tidy(copy.textContent).replace(/\n{3,}/g, "\n\n");
    }
    const rating = card.querySelector(".ShelfStatus [aria-label^='Rating ']");
    const likes = [...card.querySelectorAll(".SocialFooter__statsContainer button")]
        .map(button => button.textContent).find(label => /like/i.test(label)) ?? "";
    const link = card.querySelector(".ReviewCard__row a[href*='/review/show/']");
    return {
        id: link?.getAttribute("href").match(/review\/show\/(\d+)/)?.[1] ?? "",
        name: tidy(card.querySelector(".ReviewerProfile__name")?.textContent),
        stars: Number(rating?.getAttribute("aria-label").match(/Rating (\d)/)?.[1]) || null,
        date: tidy(link?.textContent),
        likes: Number(likes.replace(/\D/g, "")) || 0,
        has_spoilers: !!formatted?.querySelector("label.spoiler"),
        text,
    };
})"""


FIRST_REVIEW_JS = r"""() => document.querySelector("article.ReviewCard")
    ?.querySelector("a[href*='/review/show/']")?.getAttribute("href") ?? null"""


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


@mcp.tool(annotations=READ_ONLY, structured_output=False)
async def get_reviews(
    book_id: int, count: int = REVIEWS_DEFAULT, refresh: bool = False
) -> dict:
    """Get Goodreads readers' reviews of a book, to summarise what people think.

    Returns reviews in Goodreads' own order (most popular first, a mix of high and
    low ratings): reviewer name, stars (1-5, null if none given), date, likes,
    has_spoilers, and the text, cut short after 1500 characters. Parts marked as
    spoilers are kept, written as [spoiler: ...], so leave them out of a summary
    unless the user has read the book or asks for spoilers. For friends' reviews,
    use get_book instead. Get the book_id from get_shelf or search_books.

    count is how many to get: 30 by default, at most 100. Ask for more only when the
    user wants a deeper look, since each extra 30 means loading more from Goodreads.

    Results are saved for 4 hours. Set refresh only if the user asks for the latest
    reviews.
    """
    wanted = max(1, min(count, REVIEWS_MAX))

    def enough(data):
        return len(data["reviews"]) >= wanted or data["no_more"]

    async def fetch(tab):
        return await fetch_reviews(tab, book_id, wanted)

    entry = await load_book_page(
        f"reviews:{book_id}", CACHE_SECONDS, fetch, refresh, enough
    )
    data = entry["data"]
    return {
        "title": data["title"],
        "reviews_on_goodreads": data["total"],
        "returned": min(wanted, len(data["reviews"])),
        "fetched": fetched_at(entry),
        "reviews": data["reviews"][:wanted],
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
        forget(HOME)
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


# The dates of each time the user read the book, newest first, as [year, month, day]
# with 0 for each part that isn't set.
SESSIONS_JS = r"""() => [...document.querySelectorAll(".ReadingSessionRow")].map(row => {
    const read = which => ["Year", "Month", "Day"].map(part => {
        const label = [...row.querySelectorAll("label")].find(
            e => e.textContent.trim().endsWith(`date ${which}, ${part}`)
        );
        const number = Number(label && document.getElementById(label.htmlFor)?.value);
        return number > 0 ? number : 0;
    });
    return {started: read("started"), finished: read("finished")};
})"""


def full_date(parts):
    try:
        return date(*parts) if all(parts) else None
    except ValueError:
        return None


def date_text(parts):
    """Write a date the way the review page has it, even if only partly set."""
    year, month, day = parts
    if not year:
        return "not set"
    if not month:
        return str(year)
    if not day:
        return f"{date(year, month, 1):%B %Y}"
    return f"{date(year, month, day):%d %B %Y}"


def day_text(value):
    return date_text((value.year, value.month, value.day) if value else (0, 0, 0))


def to_reading(parts):
    return {
        "started": full_date(parts["started"]),
        "finished": full_date(parts["finished"]),
        # Without a finish year, a reading isn't finished, and doesn't count toward
        # the Reading Challenge.
        "open": not parts["finished"][0],
        "text": f"{date_text(parts['started'])} to {date_text(parts['finished'])}",
    }


async def read_review_page(tab, book_id):
    """Open a book's review page and return what it shows now."""
    await open_page(tab, f"{HOME_URL}review/edit/{book_id}", ".ReviewForm textarea")
    slider = tab.locator(".BookRatingStars [role=slider]")
    await slider.wait_for(timeout=15_000)
    await tab.wait_for_timeout(4_000)  # The saved rating and review load afterwards.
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


def pick_session(sessions, title):
    """Which reading a finish date belongs to: the only one, or the latest open one."""
    if len(sessions) <= 1:
        return 0
    # Goodreads fills in today when a book is marked as finished.
    current = [
        i for i, session in enumerate(sessions)
        if session["open"] or session["finished"] == date.today()
    ]
    if len(current) == 1:
        return current[0]
    raise RuntimeError(
        f"{title} has been read {len(sessions)} times on Goodreads, and it's unclear "
        "which finish date to set. The user can set it on Goodreads."
    )


# How much of a star is filled in: null for none, "full", or the width filled.
STAR_FILL_JS = """star => {
    const fill = star.querySelector(".RatingStar__fill");
    if (!fill) return null;
    if (!fill.hasAttribute("clip-path")) return "full";
    return star.querySelector("[id^=fillclip] rect")?.getAttribute("width") ?? null;
}"""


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
    await tab.mouse.click(x, y)
    await tab.wait_for_timeout(4_000)  # Goodreads confirms with a short message.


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

    dates, if given, is (started, finished) for the reading that stays. The rating
    and review are left as they are.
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
        if dates:
            await fill_date(rows.first, "started", dates[0])
            await fill_date(rows.first, "finished", dates[1])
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


async def save_review(
    book_id, rating, review, finished_on, add_to_feed, confirmed, finish
):
    review = (review or "").strip()
    if finished_on and not date(1930, 1, 1) <= finished_on <= date.today():
        raise RuntimeError(
            f"{finished_on} can't be a finish date. Today is {date.today()}. Nothing was "
            "changed."
        )
    if rating is not None and (not 0.25 <= rating <= 5 or rating * 4 % 1):
        raise RuntimeError(
            f"{rating} isn't possible. Ratings go from 0.25 to 5 in quarter steps. "
            "Ask the user which one they want. Nothing was changed."
        )
    if len(review) > 20_000:
        raise RuntimeError("Reviews can have up to 20,000 characters.")

    def same_text(a, b):
        return a.split() == b.split()

    async with browser_lock, browser_page() as tab:
        before = await read_review_page(tab, book_id)
        title = before["title"]
        is_read = before["shelf"].lower() == "read"
        if finish and is_read:
            raise RuntimeError(f"{title} is already on the Read shelf. Use rate_book.")
        if not finish and not is_read:
            raise RuntimeError(
                f"{title} isn't on the Read shelf (it shows '{before['shelf']}'), and "
                "rating it could move it there. Nothing was changed."
            )

        new_rating = rating is not None and rating != before["rating"]
        new_review = bool(review) and not same_text(review, before["review"])
        replaces = new_review and bool(before["review"])
        new_date = False
        if finished_on:
            sessions = before["sessions"]
            session = pick_session(sessions, title)
            dates = sessions[session] if sessions else {"started": None, "finished": None}
            if dates["started"] and dates["started"] > finished_on:
                raise RuntimeError(
                    f"{title} was started on {dates['started']}, after {finished_on}. "
                    "Nothing was changed."
                )
            new_date = finish or dates["finished"] != finished_on
        steps = []
        if finish:
            steps.append("mark as finished and move to Read")
        if new_date:
            steps.append(f"finish date {finished_on:%A, %d %B %Y}")
        if new_rating:
            steps.append(f"rating {before['rating'] or 'none'} -> {rating}")
        if new_review:
            feed = "added to" if add_to_feed else "kept out of"
            steps.append(f"post this review, {feed} the update feed:\n{review}\n")
        if replaces:
            steps.append(f"this REPLACES the existing review:\n{before['review']}\n")
        if not steps:
            return f"{title} already shows all of that. Nothing was changed."

        change = (book_id, *steps)
        if (ask_before_changes() or replaces) and not (
            confirmed and change in previews
        ):
            previews.add(change)
            return (
                f"NOT SAVED YET. {title}: " + "; ".join(steps) + ". Show the user all of "
                "this, including the full text of any review, and ask them to confirm. "
                "If they'd rather not be asked each time, they can run "
                "'python server.py ask off' themselves."
            )
        previews.discard(change)

        forget(HOME, "currently-reading", "read")
        doing = "nothing yet"
        try:
            if finish:
                doing = "marking it as finished"
                await click_finished(tab, book_id)
                now = await read_review_page(tab, book_id)
                if now["shelf"].lower() != "read":
                    raise RuntimeError(f"It's still shelved as '{now['shelf']}'.")
                if new_date:
                    doing = "setting the finish date"
                    # The reading just finished is now the newest, so it comes first.
                    session = 0
                    new_date = not now["sessions"] or (
                        now["sessions"][0]["finished"] != finished_on
                    )
            if new_rating:
                doing = "saving the rating"
                await click_rating(tab, rating)
            if new_review or new_date:
                doing = "saving the " + " and ".join(
                    ["review"] * new_review + ["finish date"] * new_date
                )
                await post_review_form(
                    tab,
                    review if new_review else "",
                    add_to_feed,
                    finished_on if new_date else None,
                    session if new_date else 0,
                )
            doing = "checking the result"
            after = await read_review_page(tab, book_id)
        except (PlaywrightError, RuntimeError) as error:
            raise RuntimeError(
                f"Something went wrong while {doing} for {title}: "
                f"{str(error).splitlines()[0]} Any earlier steps were saved. Do not try "
                "again. Ask the user to check the book on Goodreads."
            ) from None

    problems = []
    if new_rating and after["rating"] != rating:
        problems.append(f"the rating shows {after['rating'] or 'none'}, not {rating}")
    if new_review and not same_text(after["review"], review):
        problems.append("the review text doesn't match")
    finish_dates = [s["finished"] for s in after["sessions"] if s["finished"]]
    if finished_on and finished_on not in finish_dates:
        problems.append(f"the finish date isn't {finished_on}")
    if problems:
        raise RuntimeError(
            f"{title} was changed, but " + " and ".join(problems) + ". Do not try again. "
            "Ask the user to check the book on Goodreads."
        )
    return (
        f"Saved. {title} is on the {after['shelf']} shelf, rated "
        f"{after['rating'] or 'nothing'}, "
        + ("with" if after["review"] else "without") + " a review."
        + (f" Finish date: {finished_on:%A, %d %B %Y}." if finished_on else "")
    )


@mcp.tool(annotations=CHANGES_ACCOUNT)
async def finish_book(
    book_id: int,
    rating: float | None = None,
    review: str | None = None,
    finished_on: date | None = None,
    add_to_feed: bool = True,
    confirmed: bool = False,
) -> str:
    """Mark a book the user is currently reading as finished.

    Moves it to their Read shelf, with an optional rating and review. Use rate_book
    instead for books that are already finished. Get book_id from
    get_shelf("currently-reading"), matching the title the user gave. If more than one
    book could match, ask which one they mean.

    Pass finished_on (YYYY-MM-DD) only if the user says they finished before today.
    Without it, today is used. Work it out from today's date, such as "yesterday" or
    "the 1st of this month". If they are vague, such as "a couple of days ago", use your
    best guess. Don't ask which date they mean, but always tell them the date that was
    set.

    Ratings go from 0.25 to 5 in quarter steps. Only pass a review the user wrote or
    approved, word for word. add_to_feed applies to the review only.

    The first call usually saves nothing and returns a preview. Show it to the user,
    and only once they agree, call again with the same values and confirmed=true.
    Never set confirmed without the user's answer to that preview. If the result is
    unclear, do not call again: tell the user to check Goodreads.
    """
    # Goodreads fills in its own date, which can be a day behind the user's. Asking
    # for today means it's corrected only if Goodreads' date is different.
    finished_on = finished_on or date.today()
    return await save_review(
        book_id, rating, review, finished_on, add_to_feed, confirmed, finish=True
    )


@mcp.tool(annotations=CHANGES_ACCOUNT)
async def rate_book(
    book_id: int,
    rating: float | None = None,
    review: str | None = None,
    finished_on: date | None = None,
    add_to_feed: bool = True,
    confirmed: bool = False,
) -> str:
    """Rate, review or set the finish date of a book already on the user's Read shelf.

    Use finish_book instead if they are still reading it. Get book_id from
    get_shelf("read"), matching the title the user gave. If more than one book could
    match, ask which one they mean.

    Pass finished_on (YYYY-MM-DD) only if the user says when they finished. Work it out
    from today's date, such as "yesterday" or "the 1st of this month". If they are vague,
    such as "a couple of days ago", use your best guess. Don't ask which date they mean,
    but always tell them the date that was set.

    Ratings go from 0.25 to 5 in quarter steps. Only pass a review the user wrote or
    approved, word for word. add_to_feed applies to the review only.

    The first call usually saves nothing and returns a preview. Show it to the user,
    and only once they agree, call again with the same values and confirmed=true.
    Never set confirmed without the user's answer to that preview. If the result is
    unclear, do not call again: tell the user to check Goodreads.
    """
    if rating is None and not (review or "").strip() and not finished_on:
        raise RuntimeError("Give a rating, a review or a finish date.")
    return await save_review(
        book_id, rating, review, finished_on, add_to_feed, confirmed, finish=False
    )


def check_date(value, what):
    if value and not date(1930, 1, 1) <= value <= date.today():
        raise RuntimeError(
            f"{value} can't be a {what} date. Today is {date.today()}. Nothing was "
            "changed."
        )


@mcp.tool(annotations=CHANGES_ACCOUNT)
async def set_reading_dates(
    book_id: int,
    finished_on: date,
    started_on: date | None = None,
    confirmed: bool = False,
) -> str:
    """Make a finished book read exactly once, with these dates (YYYY-MM-DD).

    Use this when the user gives a book's start and finish dates, or says they read it
    only once. It keeps the newest reading and sets its dates, and DELETES any other
    readings with their dates. A start date that isn't given is left empty. The rating
    and review stay. To change only the finish date of a book read once, rate_book also
    works.

    The book must be on the Read shelf. If it isn't, move it there first with
    set_shelf, or with finish_book if they are reading it. Get book_id from
    get_shelf("read"), matching the title the user gave.

    Work dates out from today's date. If the user is vague, such as "early last
    month", use your best guess. Don't ask which date they mean, but always tell them
    the dates that were set.

    The first call usually saves nothing and returns a preview, and always does when
    other readings would be deleted. Show it to the user, and only once they agree,
    call again with the same values and confirmed=true. Never set confirmed without
    the user's answer to that preview. If the result is unclear, do not call again:
    tell the user to check Goodreads.
    """
    check_date(finished_on, "finish")
    check_date(started_on, "start")
    if started_on and started_on > finished_on:
        raise RuntimeError("The start date is after the finish date. Nothing was changed.")
    wanted = f"{day_text(started_on)} to {day_text(finished_on)}"

    async with browser_lock, browser_page() as tab:
        before = await read_review_page(tab, book_id)
        title = before["title"]
        if before["shelf"].lower() != "read":
            raise RuntimeError(
                f"{title} is on '{before['shelf']}', not Read. Move it to Read first. "
                "Nothing was changed."
            )
        readings = [reading["text"] for reading in before["sessions"]]
        if readings == [wanted]:
            return f"{title} is already read once, {wanted}. Nothing was changed."
        keep = readings.index(wanted) if wanted in readings else 0
        deleting = readings[:keep] + readings[keep + 1:]
        change = (book_id, "dates", started_on, finished_on, tuple(readings))
        if (ask_before_changes() or deleting) and not (
            confirmed and change in previews
        ):
            previews.add(change)
            return (
                f"NOT SAVED YET. {title}: reading "
                f"{readings[keep] if readings else 'with no dates'} -> {wanted}"
                + (". It would also DELETE these other readings: " + "; ".join(deleting)
                   if deleting else "")
                + ". The rating and review stay. A reading counts toward the Reading "
                "Challenge of the year it was finished. Show the user all of this and "
                "ask them to confirm."
            )
        previews.discard(change)

        forget(HOME, "read")
        try:
            await rewrite_readings(tab, keep, (started_on, finished_on))
            after = await read_readings_until(
                tab, book_id, lambda now: [r["text"] for r in now] == [wanted]
            )
        except (PlaywrightError, RuntimeError) as error:
            raise RuntimeError(
                f"Something went wrong while saving the dates of {title}: "
                f"{str(error).splitlines()[0]} Do not try again. Ask the user to check "
                "the book on Goodreads."
            ) from None

    now = [reading["text"] for reading in after["sessions"]]
    if now != [wanted]:
        raise RuntimeError(
            f"{title} was changed, but its readings are now: {'; '.join(now) or 'none'}. "
            "Do not try again. Ask the user to check the book on Goodreads."
        )
    return f"Saved. {title} is now read once, {wanted}."


# What the shelves are called in Goodreads' shelf menu.
SHELF_NAMES = {
    "to-read": "Want to Read",
    "currently-reading": "Currently Reading",
    "read": "Read",
    "did-not-finish": "Did Not Finish",
}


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
    except RuntimeError:
        books = []
    for position, book in enumerate(books):
        if book["book_id"] == str(book_id):
            return book, tab.locator("li .Book").nth(position)

    # Search may show another edition, so use the book's own page instead.
    await open_page(tab, f"{HOME_URL}book/show/{book_id}", "h1")
    await tab.wait_for_timeout(5_000)  # The user's own shelf loads afterwards.
    title = (await tab.title()).split(" | Goodreads")[0].strip()
    shelf = await read_shelf(tab)
    return {"title": title, "author": "", "my_shelf": shelf, "my_rating": "rated"}, tab


def describe(book):
    return f"{book['title']} by {book['author']}" if book["author"] else book["title"]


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
    found_books.pop(str(book_id), None)
    shelf = ""
    try:
        await button.click(timeout=5_000)
        if choice is None:
            # Goodreads asks "are you sure?". The user has already agreed.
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
                await tab.wait_for_timeout(2_000)  # Let Goodreads finish saving.
                return
        DEBUG_HTML.write_text(await tab.content(), encoding="utf-8")
    except PlaywrightError:
        raise RuntimeError(unclear) from None
    raise RuntimeError(
        f"{unclear} The page still shows {shelf or 'no shelf'}, and was saved to "
        f"{DEBUG_HTML}."
    )


def recently_found(book_id):
    book = found_books.get(str(book_id))
    if book and book["found_at"] > time.time() - FOUND_SECONDS:
        return book
    return None


@mcp.tool(annotations=CHANGES_ACCOUNT)
async def set_shelf(
    book_id: int,
    query: str,
    shelf: Literal["to-read", "currently-reading", "read", "did-not-finish"],
    old_dates: Literal["keep", "clear"] | None = None,
    confirmed: bool = False,
) -> str:
    """Add a book to one of the user's Goodreads shelves, or move it to another.

    "to-read" is Want to Read. Use it when the user wants to remember a book for later.
    Use "read" only for books they finished in the past: if they just finished a book
    they were reading, use finish_book. To take a book off every shelf, use
    remove_from_shelves.

    Get book_id from search_books, and pass the same query here. If the book came from
    get_shelf, use its title and author as the query; there is no need to search first.
    If more than one book could match, ask the user which one they mean.

    Moving a book from Read to Currently Reading means a reread. The first call then
    shows its old reading dates. Always ask the user whether to keep them and start a
    new reading, or clear them so this counts as their first read. Then call again
    with old_dates "keep" or "clear", and confirmed=true. The rating and review stay
    either way.

    The first call usually saves nothing and returns a preview. Show it to the user,
    and only once they agree, call again with the same values and confirmed=true.
    Never set confirmed without the user's answer to that preview. If the result is
    unclear, do not call again: tell the user to check Goodreads.
    """
    name = SHELF_NAMES[shelf]

    def is_reread(book):
        return book["my_shelf"].lower() == "read" and name == "Currently Reading"

    def preview(book):
        """Return what to tell the user first, or None to go ahead."""
        before = book["my_shelf"]
        if before.lower() == name.lower():
            return f"{describe(book)} is already on {before}. Nothing was changed."
        change = (book_id, "shelf", name, before)
        leaves_read = before.lower() == "read"
        if not (ask_before_changes() or leaves_read) or (
            confirmed and change in previews
        ):
            return None
        previews.add(change)
        return (
            f"NOT SAVED YET. {describe(book)}: {before or 'not on a shelf'} -> {name}. "
            + ("The user has already READ this book, so point that out. "
               if leaves_read else "")
            + "Ask the user to confirm. If they'd rather not be asked each time, "
            "they can run 'python server.py ask off' themselves."
        )

    book = recently_found(book_id)
    if book and not is_reread(book) and (message := preview(book)):
        return message
    async with browser_lock, browser_page() as tab:
        book, area = await open_book(tab, book_id, query)
        reread = is_reread(book)
        if reread:
            change = (book_id, "reread", old_dates)
            if not (confirmed and old_dates and change in previews):
                return await ask_about_reread(tab, book, book_id)
            previews.discard(change)
        elif message := preview(book):
            return message
        previews.discard((book_id, "shelf", name, book["my_shelf"]))
        await save_shelf(tab, area, book, book_id, name)
        if reread and old_dates == "clear":
            try:
                await clear_old_readings(tab, book_id)
            except (PlaywrightError, RuntimeError) as error:
                raise RuntimeError(
                    f"{describe(book)} was moved to Currently Reading, but its old "
                    f"dates may not have been cleared: {str(error).splitlines()[0]} "
                    "Do not try again. Ask the user to check the book on Goodreads."
                ) from None
    done = f"Saved. {describe(book)}: {book['my_shelf'] or 'not on a shelf'} -> {name}"
    if reread:
        done += (
            ". Its old reading dates were cleared, and a new reading was started. The "
            "rating and review were kept." if old_dates == "clear" else
            ". Its old reading dates were kept, and a new reading was started."
        )
    return done


async def ask_about_reread(tab, book, book_id):
    """Show a read book's dates and ask whether to keep or clear them."""
    readings = [reading["text"] for reading in (await read_review_page(tab, book_id))["sessions"]]
    for choice in ("keep", "clear"):
        previews.add((book_id, "reread", choice))
    return (
        f"NOT SAVED YET. {describe(book)} is on Read, so this would be a reread. Its "
        f"reading dates: {'; '.join(readings) or 'none'}. Ask the user whether to keep "
        "them and start a new reading, or clear them so this counts as their first "
        "read. Clearing takes those readings out of the Reading Challenge, but the "
        "rating and review stay either way. Then call again with old_dates \"keep\" or "
        "\"clear\", and confirmed=true."
    )


async def clear_old_readings(tab, book_id):
    """After a reread starts, remove every reading but the new one."""
    now = await read_readings_until(
        tab, book_id, lambda readings: sum(r["open"] for r in readings) == 1
    )
    open_readings = [i for i, reading in enumerate(now["sessions"]) if reading["open"]]
    if len(open_readings) != 1:
        raise RuntimeError(f"Expected 1 new reading, but found {len(open_readings)}.")
    if len(now["sessions"]) == 1:
        return
    forget(HOME)
    await rewrite_readings(tab, open_readings[0])
    after = (await read_readings_until(
        tab, book_id, lambda readings: len(readings) == 1 and readings[0]["open"]
    ))["sessions"]
    if len(after) != 1 or not after[0]["open"]:
        raise RuntimeError(
            "The readings are now: " + "; ".join(r["text"] for r in after) + "."
        )


# Finished books whose rating or review would be lost, by book_id, with what that is.
# remove_from_shelves adds them here, and remove_rated_book needs them to be here.
removals_to_approve = {}


@mcp.tool(annotations=CHANGES_ACCOUNT)
async def remove_from_shelves(book_id: int, query: str) -> str:
    """Remove a book from the user's Goodreads books completely.

    Use this only when the user clearly asks to remove a book. To move a book to another
    shelf, or if they gave up on it, use set_shelf.

    This removes the book straight away, with no need to ask first. The exception is a
    book on the Read shelf with a rating or review: that isn't removed, and the result
    says what to do next.

    Get book_id from search_books, and pass the same query here. If the book came from
    get_shelf, use its title and author as the query; there is no need to search first.
    If more than one book could match, ask the user which one they mean. If the result
    is unclear, do not call again: tell the user to check Goodreads.
    """
    async with browser_lock, browser_page() as tab:
        book, area = await open_book(tab, book_id, query)
        shelf = book["my_shelf"]
        if not shelf:
            return f"{describe(book)} isn't on any shelf. Nothing was changed."
        if shelf.lower() == "read":
            mine = await read_review_page(tab, book_id)
            if mine["rating"] or mine["review"]:
                would_delete = (
                    f"rating: {mine['rating'] or 'none'}, "
                    f"review: {mine['review'] or 'none'}"
                )
                removals_to_approve[book_id] = would_delete
                return (
                    f"NOT REMOVED YET. {describe(book)} is on Read, and removing it "
                    f"would permanently delete this:\n{would_delete}\nShow the user all "
                    "of it and ask if they're sure. If they are, call remove_rated_book "
                    "with exactly that text as would_delete."
                )
            book, area = await open_book(tab, book_id, query)
        await save_shelf(tab, area, book, book_id, None)
    return f"Removed. {describe(book)} was on {shelf}."


# Claude Code asks the user to approve every call to a tool with this setting, whatever
# their permission mode or rules. Other MCP clients may ignore it.
ALWAYS_ASK = {"anthropic/requiresUserInteraction": True}


@mcp.tool(annotations=CHANGES_ACCOUNT, meta=ALWAYS_ASK)
async def remove_rated_book(
    book_id: int, query: str, title: str, would_delete: str
) -> str:
    """Remove a finished book, permanently deleting the user's rating and review of it.

    Call this only when remove_from_shelves said to, and only once the user has seen what
    would be deleted and agreed. Use the same book_id and query. title is the book's
    title and author, and would_delete is the text from remove_from_shelves, so the user
    can see what they are approving.

    If the result is unclear, do not call again: tell the user to check Goodreads.
    """
    expected = removals_to_approve.get(book_id)
    if expected is None or would_delete.split() != expected.split():
        raise RuntimeError(
            "Nothing was removed. Call remove_from_shelves first, and pass on exactly "
            "what it says would be deleted."
        )
    async with browser_lock, browser_page() as tab:
        book, area = await open_book(tab, book_id, query)
        if not book["my_shelf"]:
            return f"{describe(book)} isn't on any shelf. Nothing was changed."
        # The user approved a title, so make sure it belongs to this book.
        if book["title"].split(" by ")[0].lower() not in title.lower():
            raise RuntimeError(
                f"Nothing was removed. Book {book_id} is {describe(book)}, not {title}."
            )
        del removals_to_approve[book_id]
        await save_shelf(tab, area, book, book_id, None)
    return f"Removed. {describe(book)} was on {book['my_shelf']}, with {expected}."

async def try_tool(tool, **arguments):
    try:
        print(await tool(**arguments))
        if previews and input("Go ahead? [y/N] ").strip().lower() == "y":
            print(await tool(**arguments, confirmed=True))
    except RuntimeError as error:
        sys.exit(f"FAILED: {error}")


async def try_remove(book_id, query):
    try:
        result = await remove_from_shelves(book_id, query)
        print(result)
        would_delete = removals_to_approve.get(book_id)
        if would_delete and input("Go ahead? [y/N] ").strip().lower() == "y":
            print(await remove_rated_book(book_id, query, result, would_delete))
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


async def try_reader(tool, **arguments):
    try:
        print(json.dumps(await tool(**arguments), indent=1, ensure_ascii=False))
    except RuntimeError as error:
        sys.exit(f"FAILED: {error}")


async def login():
    print("Sign in to Goodreads in the Chrome window. It closes by itself when done.")
    async with browser_page(show_window=True) as page:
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
    BOOKS_CACHE_FILE.unlink(missing_ok=True)
    print("Done. Run 'python server.py test' to check it.")


if __name__ == "__main__":
    if sys.argv[1:] == ["login"]:
        asyncio.run(login())
    elif sys.argv[1:2] == ["update"] and len(sys.argv) == 4:
        asyncio.run(try_tool(
            update_progress, book_id=int(sys.argv[2]), page=int(sys.argv[3])
        ))
    elif sys.argv[1:2] in (["rate"], ["finish"]) and 3 <= len(sys.argv) <= 6:
        dates = [a for a in sys.argv if a.startswith("--date=")]
        values = [a for a in sys.argv[2:] if a not in dates]
        book_id, rating, review = (values + [None, None])[:3]
        asyncio.run(try_tool(
            rate_book if sys.argv[1] == "rate" else finish_book,
            book_id=int(book_id),
            rating=float(rating) if rating else None,
            review=review,
            finished_on=date.fromisoformat(dates[0][7:]) if dates else None,
        ))
    elif sys.argv[1:2] == ["shelf"] and sys.argv[2:3] and sys.argv[2] in SHELF_NAMES:
        asyncio.run(try_tool(get_shelf, shelf=sys.argv[2]))
    elif sys.argv[1:2] == ["remove"] and len(sys.argv) > 3:
        asyncio.run(try_remove(int(sys.argv[2]), " ".join(sys.argv[3:])))
    elif sys.argv[1:] in (["ask", "on"], ["ask", "off"]):
        change_setting("ask_before_changes", sys.argv[2] == "on")
        print(f"Asking before changes is {sys.argv[2]}.")
    elif sys.argv[1:] in (["window", "on"], ["window", "off"]):
        change_setting("show_window", sys.argv[2] == "on")
        print(f"Showing the Chrome window is {sys.argv[2]}.")
    elif sys.argv[1:2] == ["search"] and len(sys.argv) > 2:
        asyncio.run(try_tool(search_books, query=" ".join(sys.argv[2:])))
    elif sys.argv[1:2] == ["shelve"] and sys.argv[4:] and sys.argv[3] in SHELF_NAMES:
        flags = [a for a in sys.argv[4:] if a.startswith("--old-dates=")]
        asyncio.run(try_tool(
            set_shelf,
            book_id=int(sys.argv[2]),
            shelf=sys.argv[3],
            query=" ".join(a for a in sys.argv[4:] if a not in flags),
            old_dates=flags[0].split("=", 1)[1] if flags else None,
        ))
    elif sys.argv[1:2] == ["dates"] and 4 <= len(sys.argv) <= 5:
        asyncio.run(try_tool(
            set_reading_dates,
            book_id=int(sys.argv[2]),
            finished_on=date.fromisoformat(sys.argv[3]),
            started_on=date.fromisoformat(sys.argv[4]) if sys.argv[4:] else None,
        ))
    elif sys.argv[1:2] == ["book"] and len(sys.argv) == 3:
        asyncio.run(try_reader(get_book, book_id=int(sys.argv[2])))
    elif sys.argv[1:2] == ["reviews"] and 3 <= len(sys.argv) <= 4:
        asyncio.run(try_reader(
            get_reviews,
            book_id=int(sys.argv[2]),
            count=int(sys.argv[3]) if sys.argv[3:] else REVIEWS_DEFAULT,
        ))
    elif len(sys.argv) > 1 and sys.argv[1] != "test":
        sys.exit(__doc__)
    elif sys.argv[1:2] == ["test"]:
        asyncio.run(test())
    else:
        mcp.run()
