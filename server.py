"""Barebones Goodreads MCP server with one tool: get_currently_reading.

python server.py login   sign in to Goodreads once, in a visible browser
python server.py test    fetch the books and print them, without MCP
python server.py         run the MCP server (your MCP client does this)
"""
import asyncio
import re
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout
from playwright.async_api import async_playwright

MY_BOOKS_URL = "https://www.goodreads.com/review/list"

# Holds your Goodreads sign-in cookies, so keep this folder private.
PROFILE_DIR = Path.home() / ".goodreads-mcp"

# The address of your "Currently Reading" shelf page. The login command saves it.
SHELF_URL_FILE = PROFILE_DIR / "shelf_url.txt"

# The test command saves the page here when it can't read the books.
DEBUG_HTML = PROFILE_DIR / "debug.html"

mcp = FastMCP("goodreads")


def open_browser(p):
    # Goodreads returns an empty page to headless Chrome, so use a visible window.
    return p.chromium.launch_persistent_context(
        PROFILE_DIR, channel="chrome", headless=False
    )


async def fetch_books(save_html=False) -> list[dict[str, str]]:
    if not SHELF_URL_FILE.exists():
        raise RuntimeError("Not set up yet. The user must run 'python server.py login'.")
    shelf_url = SHELF_URL_FILE.read_text(encoding="utf-8").strip()

    async with async_playwright() as p:
        context = await open_browser(p)
        try:
            page = await context.new_page()
            await page.goto(shelf_url, wait_until="domcontentloaded")
            try:
                await page.wait_for_selector(
                    "#booksBody", state="attached", timeout=15_000
                )
            except PlaywrightTimeout:
                if save_html:
                    DEBUG_HTML.write_text(await page.content(), encoding="utf-8")
                raise RuntimeError(
                    f"No book table found at {page.url}. The user may need to run "
                    "'python server.py login', or the page layout has changed."
                ) from None

            books = await page.locator("#booksBody tr.bookalike").evaluate_all(
                """rows => rows.map(row => {
                    const title = row.querySelector("td.title a");
                    const author = row.querySelector("td.author a");
                    const text = el => (el?.textContent ?? "").replace(/\\s+/g, " ").trim();
                    return {title: text(title), author: text(author), url: title?.href ?? ""};
                })"""
            )
            incomplete = not books or any(not all(b.values()) for b in books)
            if save_html and incomplete:
                DEBUG_HTML.write_text(await page.content(), encoding="utf-8")
            return books
        finally:
            await context.close()


@mcp.tool()
async def get_currently_reading() -> list[dict[str, str]]:
    """Get the books the user is currently reading on Goodreads.

    Returns each book's title, author and URL. Use this when the user asks what
    they are reading, or wants recommendations or comparisons based on it.
    """
    return await fetch_books()


async def test():
    DEBUG_HTML.unlink(missing_ok=True)
    try:
        books = await fetch_books(save_html=True)
        for book in books:
            print(f"- {book['title']} | {book['author']} | {book['url']}")
        print(f"{len(books)} book(s) found.")
    except RuntimeError as error:
        print(f"FAILED: {error}")
    if DEBUG_HTML.exists():
        sys.exit(f"Books or details are missing. Page saved to {DEBUG_HTML}")


async def login():
    print("Sign in to Goodreads in the Chrome window. It closes by itself when done.")
    async with async_playwright() as p:
        context = await open_browser(p)
        page = await context.new_page()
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
        await context.close()

    SHELF_URL_FILE.write_text(
        f"{MY_BOOKS_URL}/{user_id}?shelf=currently-reading", encoding="utf-8"
    )
    print("Done. Run 'python server.py test' to check it.")


if __name__ == "__main__":
    if sys.argv[1:] == ["login"]:
        asyncio.run(login())
    elif sys.argv[1:2] == ["test"]:
        asyncio.run(test())
    else:
        mcp.run()
