# goodreads-mcp

A small MCP server, packaged as a Claude Code plugin, with one tool:
`get_currently_reading`. It returns the title, author and link of each book on
your Goodreads "Currently Reading" shelf, so you can ask things like:

- Which books am I currently reading?
- Are there any philosophy books similar to what I'm reading now?

It reads the shelf page with Playwright and Chrome.

## Setup

You need Python 3.10 or later and Google Chrome.

```
python -m pip install -r requirements.txt
python server.py login
python server.py test
```

`login` opens Chrome so you can sign in to Goodreads. It then finds your shelf,
saves its address and closes Chrome. `test` prints your books without using MCP.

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

- A Chrome window opens briefly on each call, because Goodreads returns an empty
  page to headless Chrome.
- Only the first page of the shelf is read.
- Your shelf address and sign-in cookies are stored in `~/.goodreads-mcp`, outside
  this repo. Keep that folder private.
- This is unofficial. Goodreads' terms may restrict automated access, so keep it
  to light personal use.
