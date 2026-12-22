"""Goodreads MCP server.

python server.py login     sign in to Goodreads once, in a visible browser
python server.py test      fetch everything fresh and print a summary, without MCP
python server.py ask on|off                ask before changing Goodreads (default on)
python server.py window on|off             show Chrome while it works (default off)
python server.py search <words>            try search_books, without MCP
python server.py shelf <shelf>             try get_shelf, without MCP
python server.py book <book_id>            try get_book, without MCP
python server.py reviews <book_id> [count] try get_reviews, without MCP
python server.py covers <book_id> ...      try get_covers, without MCP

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
python server.py serve     run it over HTTP instead, for this computer only
"""
import asyncio
import json
import re
import sys
import time
from datetime import date
from typing import Literal

from mcp.server.fastmcp import FastMCP, Image
from mcp.types import ToolAnnotations
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout

from goodreads.approvals import (
    Approvals, add_preview_rules, asking_rules, is_recent, saved_note,
)
from goodreads.covers import (
    SERVE_COVER_SECONDS, CoverAllowance, download_cover, remember_title, saved_cover,
    saved_title,
)
from goodreads.browser import (
    MY_BOOKS_URL, GoodreadsNotResponding, browser_lock, browser_page, clear_old_readings, click_finished,
    click_rating, fetch_home, fetch_reviews, find_current_book, load, load_book_page,
    open_book, open_home, open_progress_form, open_search, post_review_form,
    read_page_data, read_readings_until, read_review_page, recently_found,
    rewrite_readings, save_shelf,
)
from goodreads.locking import BrowserBusy
from goodreads.parsing import (
    HOME_URL, REVIEWS_DEFAULT, REVIEWS_MAX, SHELF_NAMES, check_date, check_rating,
    check_review, day_text, describe, pick_session, progress_numbers, read_book,
    to_csv,
)
from goodreads.storage import (
    BOOK_SECONDS, BOOKS_CACHE_FILE, CACHE_FILE, CACHE_SECONDS, HOME, SHELF_URL_FILE,
    ask_before_changes, change_setting, fetched_at, forget, save_to_cache,
)

Shelf = Literal["currently-reading", "to-read", "read", "did-not-finish"]
READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
CHANGES_ACCOUNT = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, openWorldHint=True
)

# Each chat starts its own server, so this is the setting when the chat began, or when
# the serve command did. The tools still check the setting itself each time they make a
# change.
ASKING_AT_START = ask_before_changes()

mcp = FastMCP(
    "goodreads",
    instructions=(
        "Reads the user's own Goodreads shelves and Reading Challenge, searches for "
        "books, reads a book's details, friends' opinions and readers' reviews, and "
        "updates their shelves, reading progress, finished books, ratings and "
        "reviews. For general questions about a book, such as what it is about, "
        "answer from general knowledge or the web first, then offer what Goodreads "
        "readers or the user's friends think. " + asking_rules(ASKING_AT_START)
    ),
)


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


@mcp.tool(annotations=READ_ONLY, structured_output=False)
async def get_book(book_id: int, refresh: bool = False) -> dict:
    """Get a book's Goodreads details, the user's shelf for it and what friends think.

    Returns title, author, series, genres, description, pages, format, publication
    dates, awards, average rating with how many ratings at each star, the user's
    shelf and rating (my_shelf, my_rating), and their friends' reviews, star ratings
    and shelves for it. Use it for Goodreads-specific facts, such as the rating, page
    count or what the user's friends thought. For what a book is about, general
    knowledge is usually enough. To summarise what readers in general say, use
    get_reviews. To show the user book covers, use get_covers. Get the book_id from
    get_shelf or search_books.

    Results are saved for 7 days, and dropped when the user changes anything with
    these tools. Set refresh only if the user asks for the latest data or says they
    changed something on Goodreads since the time shown.
    """
    entry = await book_details(book_id, refresh)
    return {**entry["data"], "fetched": fetched_at(entry)}


async def book_details(book_id, refresh=False):
    """The saved details of a book, from its page, used by get_book and get_covers."""
    async def fetch(tab):
        return read_book(await read_page_data(tab, f"{HOME_URL}book/show/{book_id}"))

    return await load_book_page(f"book:{book_id}", BOOK_SECONDS, fetch, refresh)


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


@mcp.tool(annotations=READ_ONLY, structured_output=False)
async def get_covers(book_ids: list[int]) -> list:
    """Get books' Goodreads covers as pictures, to show the user what they look like.

    Use it when the user asks to see covers, or for a visual about books. Pass up to
    10 book_ids, from get_shelf, search_books or get_book. Each cover comes back as a
    picture, after a line naming the book and the file it is saved in on the user's
    computer. If the pictures can't be shown in the chat, show or open those files
    instead. Covers are kept, so asking again doesn't contact Goodreads.

    Only 30 covers can be shown in one chat, or in any 4 hours if all chats share one
    server. If the user asks for covers of more than 10 books, such as a whole shelf,
    don't fetch them in batches: ask which books they'd like to see, or offer up to 10,
    such as the first on the shelf.
    """
    book_ids = list(dict.fromkeys(book_ids))
    if not book_ids:
        raise RuntimeError("Give at least one book_id.")
    cover_allowance.check(len(book_ids))
    results = []
    for number, book_id in enumerate(book_ids):
        path, title = saved_cover(book_id), saved_title(book_id)
        if not path:
            try:
                book = (await book_details(book_id))["data"]
            except (GoodreadsNotResponding, BrowserBusy) as error:
                left = ", ".join(map(str, book_ids[number:]))
                results.append(f"Stopped: {str(error).splitlines()[0]} No covers for {left}.")
                break
            except RuntimeError as error:
                results.append(f"Book {book_id}: {str(error).splitlines()[0]}")
                continue
            title = book["title"]
            remember_title(book_id, title)
            try:
                path = await asyncio.to_thread(download_cover, book_id, book["cover_image"])
            except RuntimeError as error:
                results.append(f"{title} (book {book_id}): {error}")
                continue
        results.append(f"{title or 'Book'} (book {book_id}), saved in {path}:")
        results.append(Image(path=path))
        cover_allowance.use()
    return results


cover_allowance = CoverAllowance()


# Changes the user has been shown but hasn't approved yet.
approvals = Approvals()


@mcp.tool(annotations=CHANGES_ACCOUNT)
@add_preview_rules(ASKING_AT_START)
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

    This does not mark a book as finished. A repeated update could post twice in
    friends' feeds.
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

        numbers = progress_numbers(before, await form.inner_text())
        total = numbers["total"]
        current = numbers[unit]
        backwards = current is not None and value < current

        if unit == "page" and total and value > total:
            raise RuntimeError(
                f"{title} has {total} pages on Goodreads, so page {value} is past the "
                "end. Nothing was changed. The user's copy may be another edition, in "
                "which case percent works better."
            )
        if current is not None and value == current:
            return f"{title} is already at {before}. Nothing was changed."

        change = (book_id, unit, value, before)
        if approvals.needs_preview(change, confirmed, ask_before_changes() or backwards):
            return (
                f"NOT SAVED YET. {title}: {before} -> {unit} {value}"
                + (f" of {total}" if unit == "page" and total else "")
                + (". This goes BACKWARDS, so point that out" if backwards else "")
                + ". Ask the user to confirm. If they'd rather not be asked each time, "
                "they can run 'python server.py ask off' themselves."
            )
        approvals.done(change)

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
    saved = progress_numbers(after, "")[unit]
    rounding = 0 if unit == "page" else 1  # Goodreads may store the nearest page.
    if saved is None or abs(saved - value) > rounding:
        raise RuntimeError(f"{unclear} It now shows {after}, and showed {before} before.")
    return f"Saved. {title}: {before} -> {after}.{saved_note(confirmed)}"


async def save_review(
    book_id, rating, review, finished_on, add_to_feed, confirmed, finish
):
    review = (review or "").strip()
    check_date(finished_on, "finish")
    check_rating(rating)
    check_review(review)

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
        if approvals.needs_preview(change, confirmed, ask_before_changes() or replaces):
            return (
                f"NOT SAVED YET. {title}: " + "; ".join(steps) + ". Show the user all of "
                "this, including the full text of any review, and ask them to confirm. "
                "If they'd rather not be asked each time, they can run "
                "'python server.py ask off' themselves."
            )
        approvals.done(change)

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
        + saved_note(confirmed)
    )


@mcp.tool(annotations=CHANGES_ACCOUNT)
@add_preview_rules(ASKING_AT_START)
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
    """
    # Goodreads fills in its own date, which can be a day behind the user's. Asking
    # for today means it's corrected only if Goodreads' date is different.
    finished_on = finished_on or date.today()
    return await save_review(
        book_id, rating, review, finished_on, add_to_feed, confirmed, finish=True
    )


@mcp.tool(annotations=CHANGES_ACCOUNT)
@add_preview_rules(ASKING_AT_START)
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
    """
    if rating is None and not (review or "").strip() and not finished_on:
        raise RuntimeError("Give a rating, a review or a finish date.")
    return await save_review(
        book_id, rating, review, finished_on, add_to_feed, confirmed, finish=False
    )


@mcp.tool(annotations=CHANGES_ACCOUNT)
@add_preview_rules(ASKING_AT_START)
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
        ask = ask_before_changes() or bool(deleting)
        if approvals.needs_preview(change, confirmed, ask):
            return (
                f"NOT SAVED YET. {title}: reading "
                f"{readings[keep] if readings else 'with no dates'} -> {wanted}"
                + (". It would also DELETE these other readings: " + "; ".join(deleting)
                   if deleting else "")
                + ". The rating and review stay. A reading counts toward the Reading "
                "Challenge of the year it was finished. Show the user all of this and "
                "ask them to confirm."
            )
        approvals.done(change)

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
    return f"Saved. {title} is now read once, {wanted}.{saved_note(confirmed)}"


@mcp.tool(annotations=CHANGES_ACCOUNT)
@add_preview_rules(ASKING_AT_START)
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
        if not approvals.needs_preview(
            change, confirmed, ask_before_changes() or leaves_read
        ):
            return None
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
            if not approvals.is_approved(change, confirmed and old_dates):
                return await ask_about_reread(tab, book, book_id)
            approvals.done(change)
        elif message := preview(book):
            return message
        approvals.done((book_id, "shelf", name, book["my_shelf"]))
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
    else:
        done += "."
    return done + saved_note(confirmed)


async def ask_about_reread(tab, book, book_id):
    """Show a read book's dates and ask whether to keep or clear them."""
    readings = [reading["text"] for reading in (await read_review_page(tab, book_id))["sessions"]]
    for choice in ("keep", "clear"):
        approvals.remember((book_id, "reread", choice))
    return (
        f"NOT SAVED YET. {describe(book)} is on Read, so this would be a reread. Its "
        f"reading dates: {'; '.join(readings) or 'none'}. Ask the user whether to keep "
        "them and start a new reading, or clear them so this counts as their first "
        "read. Clearing takes those readings out of the Reading Challenge, but the "
        "rating and review stay either way. Then call again with old_dates \"keep\" or "
        "\"clear\", and confirmed=true."
    )


# Finished books whose rating or review would be lost, by book_id, with what that is
# and when it was shown. remove_from_shelves adds them here, and remove_rated_book needs
# them to be here.
removals_to_approve = {}


def removal_shown(book_id):
    """What the user was shown would be deleted with book_id, or None if not recently."""
    would_delete, shown_at = removals_to_approve.get(book_id, (None, 0))
    return would_delete if is_recent(shown_at) else None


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
                removals_to_approve[book_id] = (would_delete, time.time())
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
    expected = removal_shown(book_id)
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


SERVE_PORT = 8765


def prepare_to_serve():
    """Set up the server for HTTP, where one copy of it handles every chat.

    There's no sign-in yet, so it must only listen on this computer. That is FastMCP's
    default, which also refuses requests that web pages send to it.
    """
    global cover_allowance
    cover_allowance = CoverAllowance(seconds=SERVE_COVER_SECONDS)
    mcp.settings.port = SERVE_PORT
    # Each request stands alone, so chats carry on after the server is restarted.
    mcp.settings.stateless_http = True


def serve():
    prepare_to_serve()
    address = f"{mcp.settings.host}:{SERVE_PORT}{mcp.settings.streamable_http_path}"
    print(
        f"Serving at http://{address}. Press Ctrl+C to stop.\n"
        "There's no sign-in, so any program on this computer can use it. Don't connect "
        "it\nto a public address."
    )
    try:
        mcp.run(transport="streamable-http")
    except KeyboardInterrupt:
        print("Stopped.")


async def try_tool(tool, **arguments):
    try:
        print(await tool(**arguments))
        if approvals.waiting and input("Go ahead? [y/N] ").strip().lower() == "y":
            print(await tool(**arguments, confirmed=True))
    except RuntimeError as error:
        sys.exit(f"FAILED: {error}")


async def try_remove(book_id, query):
    try:
        result = await remove_from_shelves(book_id, query)
        print(result)
        would_delete = removal_shown(book_id)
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


async def try_covers(book_ids):
    try:
        results = await get_covers(book_ids)
    except RuntimeError as error:
        sys.exit(f"FAILED: {error}")
    for result in results:
        print(f"  [picture, {result.path.stat().st_size // 1024} KB]"
              if isinstance(result, Image) else result)


async def try_reader(tool, **arguments):
    try:
        print(json.dumps(await tool(**arguments), indent=1, ensure_ascii=False))
    except RuntimeError as error:
        sys.exit(f"FAILED: {error}")


async def login():
    print("Sign in to Goodreads in the Chrome window. It closes by itself when done.")
    async with browser_lock, browser_page(show_window=True) as page:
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
        try:
            asyncio.run(login())
        except BrowserBusy as error:
            sys.exit(f"FAILED: {error}")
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
        print(f"Asking before changes is {sys.argv[2]}. Claude is told this when a chat "
              "starts.\nIf 'python server.py serve' is running, restart it too.")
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
    elif sys.argv[1:2] == ["covers"] and len(sys.argv) >= 3:
        asyncio.run(try_covers([int(book_id) for book_id in sys.argv[2:]]))
    elif sys.argv[1:] == ["serve"]:
        serve()
    elif len(sys.argv) > 1 and sys.argv[1] != "test":
        sys.exit(__doc__)
    elif sys.argv[1:2] == ["test"]:
        asyncio.run(test())
    else:
        mcp.run()
