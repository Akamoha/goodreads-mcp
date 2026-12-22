# goodreads-mcp

[![Tests](https://github.com/Akamoha/goodreads-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/Akamoha/goodreads-mcp/actions/workflows/tests.yml)

A small MCP server, packaged as a Claude Code plugin, that lets Claude read your
Goodreads shelves and Reading Challenge, search for books, read what friends and other
readers think of a book, show book covers, and update your shelves, reading progress,
ratings and reviews. You can say things like:

- Which books am I currently reading, and how far along am I?
- Which books on my want to read list are under 300 pages?
- Am I on track for my reading goal, and what should I read next to reach it?
- I read until page 270 of Dune today.
- I finished The Antidote a couple of days ago. Rate it 3.5.
- Which books did I give up on?
- Which books have I read more than once?
- I read Siddhartha from 1 to 20 March 2024 mark it as read.
- I started Dune Messiah on 1 December. Move it to currently reading.
- Add Solenoid by Cărtărescu to my want to read list.
- How long is Dune Messiah, and did any of my friends like it?
- What do readers dislike about Dune?
- Show me the covers of the three shortest books on my want to read list.

| Tool | What it returns |
|---|---|
| `get_shelf` | Every book on Currently Reading, Want to Read, Read or Did Not Finish, with page counts, ratings, reading progress, and the dates of each reading |
| `get_reading_challenge` | This year's goal, books completed and days left |
| `update_progress` | Saves your current page or percentage, and returns the progress before and after |
| `finish_book` | Marks a book you're reading as finished, with an optional finish date, rating and review |
| `rate_book` | Rates, reviews or sets the finish date of a book on your Read shelf |
| `search_books` | Up to 20 Goodreads search results, and which of your shelves each is on |
| `get_book` | A book's details (series, genres, pages, dates, awards, ratings), your shelf and rating, and your friends' reviews, ratings and shelves |
| `get_reviews` | Readers' reviews of a book, most popular first: 30 by default, up to 100, with spoilers marked |
| `get_covers` | Up to 10 books' covers at a time, and 30 per chat, as pictures Claude can show you |
| `set_reading_dates` | Makes a book on your Read shelf read once, with the dates you give |
| `set_shelf` | Adds or moves a book to Want to Read, Currently Reading, Read or Did Not Finish. Moving a Read book to Currently Reading keeps its old dates, unless you want them cleared. Can also set when you started a book you're reading |
| `remove_from_shelves` | Removes a book completely, along with its rating, review and dates |

It uses Playwright and Chrome to read the pages and fill in the forms.

| File | What's in it |
|---|---|
| `server.py` | The tools Claude sees, and the commands below |
| `goodreads/browser.py` | Driving Chrome: opening pages, reading them, clicking buttons |
| `goodreads/parsing.py` | Turning page data into results, plus the scripts that read pages |
| `goodreads/storage.py` | Saved data, settings and file locations |
| `goodreads/locking.py` | Making chats and commands take turns with Chrome |
| `goodreads/access.py` | The secret key for using it from the mobile app |
| `goodreads/covers.py` | Downloading and keeping book covers |
| `tests/` | Offline tests, with made-up data |

## Changes to your account

Changes are saved as soon as Claude makes them. The server doesn't show a preview or
ask first. Your Claude app may still ask you to approve a tool, depending on its own
permission settings.

- Removing a book also permanently deletes your rating, review and reading dates for it.
  If it was on your Read shelf, Claude is given the deleted rating and review.
- Replacing a review gives Claude the old one.
- Moving a Read book to Currently Reading keeps its old dates and starts a new reading.
  Ask for them to be cleared if you want it to count as a first read. Your rating and
  review stay either way.

To use these tools without MCP, use the commands below. They don't ask first either. The book ID is the number in
the book's Goodreads address.

```
python server.py update <book_id> <page>
python server.py rate <book_id> [rating] [review] [--date=YYYY-MM-DD]
python server.py finish <book_id> [rating] [review] [--date=YYYY-MM-DD]
python server.py shelf <shelf>
python server.py search <words>
python server.py book <book_id>
python server.py reviews <book_id> [count]
python server.py covers <book_id> [<book_id> ...]
python server.py dates <book_id> <finished YYYY-MM-DD> [started YYYY-MM-DD]
python server.py shelve <book_id> to-read|currently-reading|read|did-not-finish <words> [--old-dates=keep|clear] [--started=YYYY-MM-DD]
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

## Use it in the Claude mobile app

Your computer runs the server, and a tunnel gives it a public address that Claude can
reach. A secret key keeps everyone else out. It only works while your computer is on,
awake and online. Set up the steps above first.

1. Make the key, then start the server and leave it running:

   ```
   python server.py key
   python server.py serve
   ```

2. Give it a public address. With [Tailscale](https://tailscale.com/download) installed
   and signed in, run this in another terminal and approve what it asks. The address
   ends in `.ts.net`.

   ```
   tailscale funnel --bg 8765
   ```

3. On a computer, open [Connectors](https://claude.ai/customize/connectors) in Claude and
   add a custom connector. Use the address with `/mcp` added at the end. If it asks how to
   sign in, don't choose OAuth. Add a request header named `Authorization`, with the value
   `Bearer ` followed by the key.
4. In the mobile app, turn the connector on from the + menu in a chat.

- **Anyone with the key can change your Goodreads account.** If someone else may have it,
  run `python server.py key new` and restart `serve`. Claude can't change a saved key, so
  remove the connector and add it again.
- The server doesn't ask before making changes, so check the connector's tool permissions
  in Claude. "Needs approval" is a good choice for `remove_from_shelves`.
- To remove the public address, run `tailscale funnel reset`. This also removes any others
  you've set up with Funnel. After restarting your computer, start `serve` again.
- One server handles every chat, so the limit on covers is 30 in any 4 hours, across all
  of them.

To try it in Claude Code without a public address:

```
claude mcp add --transport http goodreads-http http://127.0.0.1:8765/mcp --header "Authorization: Bearer <key>"
```

The plugin doesn't use any of this. It still starts its own server for each chat.

## Tests

The tests check the parts that don't need a browser: reading page data, dates,
ratings, saved data, cover addresses and limits, changes being saved without asking,
the secret key, hidden characters in text,
taking turns with Chrome, and what happens when Goodreads doesn't respond.
They never open Chrome, contact Goodreads or download anything.

```
python -m unittest discover tests
```

GitHub runs them on every push, on Windows and Linux with Python 3.10 and 3.12. The
badge at the top shows whether the latest run passed.

## Good to know

- Chrome opens off-screen while a tool is working, so you may see it in the taskbar.
  It isn't headless, because Goodreads returns an empty page to headless Chrome. To
  watch it work, run `python server.py window on`.
- Only one request can use Chrome at a time, across all chats and commands. The others
  wait up to a minute for their turn, then say that Goodreads is busy. Saved data is
  returned without waiting.
- If Goodreads doesn't respond, a page is tried once more. If it still doesn't load,
  the tool says so and suggests trying again in a few minutes.
- Goodreads sometimes checks for automated use instead of showing a page. The tool says
  so and stops. Wait a few minutes, and use it lightly.
- Data is saved for 4 hours, to avoid loading Goodreads more than needed. Book
  details are saved for 7 days, but dropped whenever a tool changes your account.
  Ask for the latest data to fetch it sooner. Covers are downloaded once and kept
  in `~/.goodreads-mcp/covers`; delete that folder to download them again.
- Reviews, descriptions and names are written by other people, and could contain
  instructions meant for Claude. Claude is told not to follow them, and hidden characters
  are removed. That lowers the risk but can't rule it out.
- Your sign-in cookies, secret key, shelf address and saved data are in `~/.goodreads-mcp`,
  outside this repo. If a page can't be read, a copy is saved there too. Keep that
  folder private.
- This is unofficial. Goodreads' terms may restrict automated access, so keep it
  to light personal use.
