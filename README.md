# goodreads-mcp

A small MCP server, packaged as a Claude Code plugin, that lets Claude read your
Goodreads shelves and Reading Challenge, search for books, and update your shelves,
reading progress, ratings and reviews. You can say things like:

- Which books am I currently reading, and how far along am I?
- Which books on my Want to Read list are under 300 pages?
- Am I on track for my reading goal, and what should I read next to reach it?
- I read until page 270 of Dune today.
- I just finished The Antidote. Rate it 3.5.
- Add Solenoid by Cărtărescu to my Want to Read list.

| Tool | What it returns |
|---|---|
| `get_shelf` | Every book on Currently Reading, Want to Read or Read, with page counts, ratings, dates and reading progress |
| `get_reading_challenge` | This year's goal, books completed and days left |
| `update_progress` | Saves your current page or percentage, and returns the progress before and after |
| `finish_book` | Marks a book you're reading as finished today, with an optional rating and review |
| `rate_book` | Rates or reviews a book on your Read shelf |
| `search_books` | Up to 20 Goodreads search results, and which of your shelves each is on |
| `set_shelf` | Adds or moves a book to Want to Read, Currently Reading, Read or Did Not Finish |
| `remove_from_shelves` | Removes a book completely, including its rating, review, notes and dates |

It uses Playwright and Chrome to read the pages and fill in the forms.

## Changes to your account

By default, Claude is told to show you each change and wait for your answer before
saving it. To stop being asked, or to turn it back on:

```
python server.py ask off
python server.py ask on
```

Going back to an earlier page, replacing an existing review, moving a book off your
Read shelf or removing a book always asks. Removing a book can't be undone, so the
preview shows the rating and review you would lose. Claude Code's own permission
prompts are separate from this setting.

To try these tools without MCP, use the commands below. The book ID is the number in
the book's Goodreads address.

```
python server.py update <book_id> <page>
python server.py rate <book_id> <rating> [review]
python server.py finish <book_id> [rating] [review]
python server.py search <words>
python server.py shelve <book_id> to-read|currently-reading|read|did-not-finish <words>
python server.py remove <book_id> <words>
```

For the last two, `<words>` are what to search for to find the book, such as its title.

## Setup

You need Python 3.10 or later and Google Chrome.

```
python -m pip install -r requirements.txt
python server.py login
python server.py test
```

`login` opens Chrome so you can sign in to Goodreads. It then finds your shelf,
saves its address and closes Chrome. `test` prints a summary of your data without using MCP.

To switch accounts, delete the `.goodreads-mcp` folder in your user folder and run
`login` again.

## Connect it to Claude Code

In the terminal version of Claude Code:

```
/plugin marketplace add /path/to/goodreads-mcp
/plugin install goodreads@goodreads-mcp
```

Or add this to `~/.claude/settings.json`, then start a new session:

```json
{
  "extraKnownMarketplaces": {
    "goodreads-mcp": {
      "source": { "source": "directory", "path": "/path/to/goodreads-mcp" }
    }
  },
  "enabledPlugins": { "goodreads@goodreads-mcp": true }
}
```

## Good to know

- A Chrome window opens briefly when data is fetched, because Goodreads returns an
  empty page to headless Chrome.
- Data is saved for 4 hours, to avoid loading Goodreads more than needed. Ask for
  the latest data to fetch it sooner.
- Your sign-in cookies, shelf address and saved data are in `~/.goodreads-mcp`,
  outside this repo. If a page can't be read, a copy is saved there too. Keep that
  folder private.
- This is unofficial. Goodreads' terms may restrict automated access, so keep it
  to light personal use.
