# goodreads-mcp

A small MCP server, packaged as a Claude Code plugin, that lets Claude read your
Goodreads shelves and Reading Challenge. You can ask things like:

- Which books am I currently reading, and how far along am I?
- Which books on my Want to Read list are under 300 pages?
- Am I on track for my reading goal, and what should I read next to reach it?

| Tool | What it returns |
|---|---|
| `get_shelf` | Every book on Currently Reading, Want to Read or Read, with page counts, ratings, dates and reading progress |
| `get_reading_challenge` | This year's goal, books completed and days left |

It reads the pages with Playwright and Chrome, and never changes your account.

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
