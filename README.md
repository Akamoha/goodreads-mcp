# goodreads-mcp

[![Tests](https://github.com/Akamoha/goodreads-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/Akamoha/goodreads-mcp/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A self-hosted [MCP](https://modelcontextprotocol.io) server that lets Claude and ChatGPT
read and update your Goodreads account. Use it from Claude Code on your computer, or from
the Claude and ChatGPT apps on the web or your phone. Apps connect with OAuth, on a sign-in
page your own server hosts.

Goodreads no longer gives out API keys, so this drives a real Chrome window, signed in as
you, on your own computer. There's no hosted version: you run your own server, for your
own account.

> [!WARNING]
> This is unofficial and not affiliated with Goodreads. Goodreads' terms may restrict
> automated access, so keep it to light personal use, at your own risk.

**Things you can ask**

- Which books on my want to read list are under 300 pages?
- Am I on track for my reading goal, and what should I read next to reach it?
- I'm on page 270 of Dune.
- I finished The Antidote a couple of days ago. Rate it 3.5.
- How long is Dune Messiah, and did any of my friends like it?
- What do readers dislike about Dune?

## How it works

`server.py` is a normal Python program that runs on your computer and controls Chrome. It
doesn't need Claude Code. There are two ways to use it:

**With the Claude or ChatGPT app, on the web or your phone.** You start the server in a
terminal and leave it running:

```
python server.py serve
```

```
Claude or ChatGPT app ── tunnel ── server.py ── Chrome ── Goodreads
```

These apps reach your computer over the internet, so this needs a public address, which a
tunnel provides, and a secret key to keep other people out. [Setup](#setup) covers both.

**With Claude Code, on the same computer.** You don't start anything. Once it's
[connected](#2-connect-claude-code), Claude Code runs `server.py` in the background whenever
you open a session. This needs no public address or key.

```
Claude Code ── server.py ── Chrome ── Goodreads
```

You can use either one, or both at once.

## Setup

You need:

- Python 3.10 or later
- Google Chrome
- A desktop session. Goodreads gives headless Chrome an empty page, so a server without a
  screen won't work.
- [Tailscale](https://tailscale.com/download), only for the phone and web apps

It's used on Windows. The offline tests also run on Linux, but using it on Linux or macOS
is untested.

### 1. Install and run setup

```
git clone https://github.com/Akamoha/goodreads-mcp.git
cd goodreads-mcp
python -m pip install -r requirements.txt
python server.py setup
```

The third command installs the Python packages, including Playwright, which controls Chrome.
You don't need to run `playwright install`, because it uses the Chrome you already have.

`setup` does the following, and skips what's already done if you run it again:

1. Opens Chrome for you to sign in to Goodreads, then closes it.
2. Asks for a public address, which only the phone and web apps need. Press Enter to skip
   it, or see [step 3](#3-connect-the-claude-app-on-your-phone) for how to get one.
3. With an address, makes your secret key, shows it, and starts the server.

To check that it can read your shelves, run `python server.py test`. If your system has
`python3` instead of `python`, use that throughout.

Next, connect [Claude Code](#2-connect-claude-code), [the Claude phone app](#3-connect-the-claude-app-on-your-phone),
[ChatGPT](#4-connect-chatgpt), or any of them together.

### 2. Connect Claude Code

Install it as a plugin, using the full path to your clone:

```
claude plugin marketplace add /path/to/goodreads-mcp
claude plugin install goodreads@goodreads-mcp
```

The plugin runs `python`, so that command must exist and have the requirements installed.
If you use `python3` or a virtual environment, add the server directly instead:

```
claude mcp add --scope user goodreads -- /path/to/python /path/to/goodreads-mcp/server.py
```

Start a new session and ask what you're currently reading.

### 3. Connect the Claude app on your phone

This uses [Tailscale Funnel](https://tailscale.com/kb/1223/funnel), which is available on
the free plan and gives you an address without buying a domain. Any tunnel that forwards
public HTTPS on port 443 to `127.0.0.1:8765` should also work.

**a. Give your computer a public address.** [Install Tailscale](https://tailscale.com/download) and
sign in. Then run this, and approve what it asks:

```
tailscale funnel --bg 8765
```

It shows your address, such as `https://your-pc.your-network.ts.net`. On macOS, you may
need to [set up the `tailscale` command](https://tailscale.com/kb/1080/cli) first.

**b. Start the server.** Run setup, or go back to it if it's still waiting, and paste the
address. It shows your secret key, then starts the server. Leave it running.

```
python server.py setup
```

The address and key are remembered, so later `python server.py serve` is enough. To see the
key again, run `python server.py key`.

**c. Check it.** In another terminal, this should answer `401`, which means the server can
be reached and refuses strangers. In Windows PowerShell, type `curl.exe`
instead of `curl`.

```
curl -i https://your-pc.your-network.ts.net/mcp
```

**d. Add it to Claude.** In a browser, open
[Connectors](https://claude.ai/customize/connectors) and add a custom connector with the
URL `https://your-pc.your-network.ts.net/mcp`. Leave the other settings as they are, and
connect. Your own server's sign-in page opens: enter the key from step b.

**e. Use it.** In the phone app, open a chat, tap **+**, then **Connectors**, and turn it on.

Your computer must be on, awake and online, with `serve` running. After a restart, the
tunnel comes back by itself, but you need to start `serve` again. Apps stay connected.

`python server.py apps` lists the connected apps, and `python server.py apps remove 1`
disconnects the first.

To take it offline, stop `serve` and run `tailscale funnel reset`, which removes all your
Funnel addresses.

### 4. Connect ChatGPT

Do steps 3a to 3c first, if you haven't already. Then, in ChatGPT on the web, add a custom
MCP server with the same URL, `https://your-pc.your-network.ts.net/mcp`. Your server's
sign-in page opens: enter the key. After that, it also works in the ChatGPT phone app.

This was tested on the ChatGPT Go plan in December 2026. Other plans may not allow custom
MCP servers.

## Security

- **Treat the key like a password.** Anyone who has it can read and change your Goodreads
  account. You only enter it on your own server's page, so check the address first, and
  never enter it from a link someone sent you: they could get access. If it leaks, run `python server.py key new` and restart `serve`. That disconnects every app.
- **Apps get their own tokens, not the key.** Only Claude, ChatGPT and apps on the device
  you sign in from can receive them. They're renewed while in use, and expire after 90
  days without use.
- **The server doesn't ask before making changes.** The app's own tool permissions
  decide that. In Claude, consider setting `remove_from_shelves` to "Needs approval".
- **Reviews are written by strangers**, and could contain instructions meant for the AI.
  Results are labelled so it doesn't follow them, and hidden characters are removed.
  That lowers the risk, but can't rule it out.
- **Keep `~/.goodreads-mcp` private.** It holds your Goodreads sign-in, key, settings and
  saved data. Nothing personal is stored in the repo.

## Tools

| Tool | What it does |
|---|---|
| `get_shelf` | Lists a shelf, with page counts, ratings, progress and reading dates |
| `get_reading_challenge` | This year's goal, books completed and days left |
| `search_books` | Up to 20 search results, and which of your shelves each is on |
| `get_book` | A book's details, your rating, and your friends' reviews |
| `get_reviews` | Up to 100 readers' reviews, with spoilers marked |
| `get_covers` | Covers as pictures, up to 10 at a time |
| `update_progress` | Sets your current page or percentage |
| `finish_book` | Marks a book as finished, with an optional date, rating and review |
| `rate_book` | Sets the rating, review or finish date of a book on Read |
| `set_reading_dates` | Makes a book on Read count as read once, with the dates you give |
| `set_shelf` | Adds or moves a book, and sets when you started one you're reading |
| `remove_from_shelves` | Removes a book, with its rating, review and dates |

Deleting can't be undone, but results include any rating, review or dates that a tool
deleted or replaced, where it can read them.

## Good to know

- Most requests take 5 to 15 seconds, mostly waiting for Goodreads.
- Chrome opens off-screen, so it may appear in your taskbar. To watch it, run
  `python server.py window on`.
- Requests take turns with Chrome. One that waits more than a minute gives up and says so.
- Shelves and reviews are saved for 4 hours, and book details for 7 days. Ask for the
  latest data to skip that. Changes made through this server refresh it by themselves.
- Covers are limited to 30 per chat in Claude Code, and 30 in any 4 hours with `serve`.
- To switch Goodreads accounts, delete `~/.goodreads-mcp` and run `setup` again. That also
  deletes your key and address.

## Troubleshooting

| Problem | What to do |
|---|---|
| "Could not read ... may need to run login" | Run `python server.py login` again. If that doesn't help, Goodreads may have changed its page |
| "Goodreads is checking for automated use" | Wait a few minutes, and make fewer requests |
| "Goodreads is in use by another request" | Another chat or command is using Chrome. Try again in a minute |
| "There's no key yet" or "There's no public address yet" | Run `python server.py setup` |
| Claude or ChatGPT can't connect | Check that `serve` is running, then try the `curl` check above. A `401` there means the tunnel works, so check that `serve` was started with the same address |
| "Client ID ... not found" while connecting | Remove the connector and add it again. `serve` was restarted before you entered the key |
| An app asks you to connect again | Do so, and enter your key. This can happen if your computer was off for a long time |
| The plugin doesn't start | Check that `python` runs and has the requirements, or use `claude mcp add` as shown above |
| Changes to the code don't show | Start a new Claude Code session, or restart `serve` |

## Command line

Every tool also works from the command line. Changes are made straight away. For the full list,
run `python server.py help`.

```
python server.py shelf currently-reading
python server.py search dune messiah
python server.py update <book_id> <page>
python server.py rate <book_id> 4.5
```

The book ID is the number in the book's Goodreads address.

## Development

| File | What's in it |
|---|---|
| `server.py` | The tools apps see, and the commands |
| `goodreads/browser.py` | Driving Chrome: opening pages, reading them, clicking buttons |
| `goodreads/parsing.py` | Turning page data into results, plus the scripts that read pages |
| `goodreads/storage.py` | Saved data, settings and file locations |
| `goodreads/locking.py` | Taking turns with Chrome |
| `goodreads/access.py` | The secret key |
| `goodreads/signin.py` | OAuth: the sign-in page, and the tokens apps get |
| `goodreads/covers.py` | Downloading covers |
| `tests/` | Offline tests, with made-up data |

```
python -m unittest discover tests
```

The tests never open Chrome or contact Goodreads. GitHub runs them on every push, on
Windows and Linux.

Issues and pull requests are welcome. Goodreads changes its pages without notice, so most
fixes will be to selectors in `browser.py` and `parsing.py`. When a page can't be read, a
copy is saved as `~/.goodreads-mcp/debug.html`. **Don't attach that file or commit it:** it
can contain your account's details and sign-in tokens.

## License

[MIT](LICENSE)
