# goodreads-mcp

[![Tests](https://github.com/Akamoha/goodreads-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/Akamoha/goodreads-mcp/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/Akamoha/goodreads-mcp)](https://github.com/Akamoha/goodreads-mcp/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![goodreads-mcp MCP server](https://glama.ai/mcp/servers/Akamoha/goodreads-mcp/badges/score.svg)](https://glama.ai/mcp/servers/Akamoha/goodreads-mcp)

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

<table>
  <tr>
    <td align="center">
      <a href="docs/reading-challenge.png"><img src="docs/reading-challenge.png" width="400" alt="Asked how many pages a day would finish this year's reading challenge, ChatGPT finds 3 books left and 8 days, adds up the pages remaining in three books being read, and answers 29 pages a day."></a>
      <br><sub>Planning how to finish the Reading Challenge in ChatGPT</sub>
    </td>
    <td align="center" rowspan="2">
      <a href="docs/phone.jpg"><img src="docs/phone.jpg" width="300" alt="In the ChatGPT phone app, the user asks for the 3 shortest books on their want to read list, then has Of Mice and Men moved to Currently Reading."></a>
      <br><sub>Picking the next book in the ChatGPT phone app</sub>
    </td>
  </tr>
  <tr>
    <td align="center">
      <a href="docs/finish-book.png"><img src="docs/finish-book.png" width="400" alt="Told 'I finished the Antidote today, rate it 3.5', Claude Code moves the book to the Read shelf with 3.5 stars and today as the finish date."></a>
      <br><sub>Finishing and rating a book in Claude Code</sub>
    </td>
  </tr>
</table>

<sub>Click a picture to enlarge it. Each app lays out its answers in its own way.</sub>

## How it works

The server is a normal Python program that runs on your computer and controls Chrome. It
doesn't need Claude Code. There are two ways to use it:

**With the Claude or ChatGPT app, on the web or your phone.** The server keeps running on
your computer, in the background on Windows or in a terminal, and the apps connect to it:

```
Claude or ChatGPT app ── tunnel ── goodreads-mcp ── Chrome ── Goodreads
```

These apps reach your computer over the internet, so this needs a public address, which a
tunnel provides, and a secret key to keep other people out. [Setup](#setup) covers both.

**With Claude Code, on the same computer.** You don't start anything. Once it's
[connected](#connect-claude-code), Claude Code runs its own copy of the server whenever you
open a session. This needs no public address or key.

```
Claude Code ── goodreads-mcp ── Chrome ── Goodreads
```

You can use either one, or both at once.

## Setup

You need:

- Google Chrome
- A desktop session. Goodreads gives headless Chrome an empty page, so a server without a
  screen won't work.
- [Tailscale](https://tailscale.com/download), only for the phone and web apps. Install it
  and sign in before you start.

You don't need Python or Git. It's used on Windows. The offline tests also run on Linux, but
using it on Linux or macOS is untested.

### 1. Install uv

[uv](https://docs.astral.sh/uv/) installs Python programs, and gets Python itself if you
don't have it. On Windows, open PowerShell and run:

```
winget install --id=astral-sh.uv -e
```

For other systems, see [uv's instructions](https://docs.astral.sh/uv/getting-started/installation/).
Then **close the terminal and open a new one**, so it can find uv.

### 2. Install the server

```
uv tool install https://github.com/Akamoha/goodreads-mcp/archive/refs/tags/v0.1.0.zip
```

This installs the [latest release](https://github.com/Akamoha/goodreads-mcp/releases/latest)
and adds the `goodreads-mcp` command. If uv warns that its folder isn't on your PATH, run
`uv tool update-shell`, then open a new terminal again.

### 3. Run setup

```
goodreads-mcp setup
```

It goes through these steps. You can stop at any point and run it again, and it skips what's
already done:

1. Opens Chrome for you to sign in to Goodreads, then closes it.
2. Offers to set up a public address, which only the phone and web apps need. If you say no,
   setup ends here.
3. Makes your secret key and shows it. You'll enter it when you connect an app.
4. Starts the server. On Windows, it can run in the background and start whenever you sign
   in, so you don't need to keep a terminal open.
5. Checks the address, and shows the URL to give to apps.

To check that it can read your shelves, run `goodreads-mcp test`.

**The public address** comes from [Tailscale Funnel](https://tailscale.com/kb/1223/funnel),
which is available on the free plan and doesn't need a domain. Once you've signed in to
Tailscale, setup does the rest. If Tailscale shows a link, open it and approve Funnel. On
macOS, you may need to [set up the `tailscale` command](https://tailscale.com/kb/1080/cli)
first. Another tunnel should also work if it forwards public HTTPS on port 443 to
`127.0.0.1:8765`: paste its address when setup asks.

### 4. Connect your apps

Connect any of these, or all of them.

#### Connect Claude Code

This doesn't need a public address, and Claude Code starts the server itself:

```
claude mcp add --scope user goodreads -- goodreads-mcp
```

Start a new session and ask what you're currently reading.

#### Connect the Claude app

This needs the public address from setup, and the server running.

In a browser, open [Connectors](https://claude.ai/customize/connectors) and add a custom
connector with the URL setup showed, such as `https://your-pc.your-network.ts.net/mcp`. Leave
the other settings as they are, and connect. Your own server's sign-in page opens: enter your
key. `goodreads-mcp key` shows it again.

In the phone app, open a chat, tap **+**, then **Connectors**, and turn it on.

#### Connect ChatGPT

This also needs the public address from setup, and the server running.

In ChatGPT on the web, add a custom MCP server with the URL setup showed, such as
`https://your-pc.your-network.ts.net/mcp`. Your server's sign-in page opens: enter your key.
After that, it also works in the ChatGPT phone app.

This was tested on the ChatGPT Go plan in December 2026. Other plans may not allow custom
MCP servers.

## Running it

For the phone and web apps, your computer must be on, awake and online, with the server
running. Claude Code doesn't need any of this.

| Command | What it does |
|---|---|
| `goodreads-mcp background on` | Starts the server without a terminal, now and whenever you sign in to Windows. Also restarts it |
| `goodreads-mcp background off` | Stops it, and no longer starts it at sign-in |
| `goodreads-mcp serve` | Runs it in this terminal instead, until you press Ctrl+C |
| `goodreads-mcp apps` | Lists the connected apps |
| `goodreads-mcp apps remove 1` | Disconnects the first |

**To update,** stop the server, install the latest release over the old one, and start it
again. Copy the command from here each time, since the version in it changes. Close Claude Code first if you connected it, since it may be using the old files:

```
goodreads-mcp background off
uv tool install --reinstall https://github.com/Akamoha/goodreads-mcp/archive/refs/tags/v0.1.0.zip
goodreads-mcp background on
```

**To remove it,** run these, then delete the `.goodreads-mcp` folder in your user folder,
which holds your Goodreads sign-in and key. The second command removes all your Tailscale
Funnel addresses, so skip it if you use Funnel for something else:

```
goodreads-mcp background off
tailscale funnel reset
uv tool uninstall goodreads-mcp
```

## Security

- **Treat the key like a password.** Anyone who has it can read and change your Goodreads
  account. You only enter it on your own server's page, so check the address first, and
  never enter it from a link someone sent you: they could get access. If it leaks, run
  `goodreads-mcp key new`. That disconnects every app.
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
  `goodreads-mcp window on`.
- Requests take turns with Chrome. One that waits more than a minute gives up and says so.
- Shelves and reviews are saved for 4 hours, and book details for 7 days. Ask for the
  latest data to skip that. Changes made through this server refresh it by themselves.
- Covers are limited to 30 per chat in Claude Code, and 30 in any 4 hours with `serve`.
- To switch Goodreads accounts, delete `~/.goodreads-mcp` and run `setup` again. That also
  deletes your key and address.

## Troubleshooting

| Problem | What to do |
|---|---|
| "Could not read ... may need to run login" | Run `goodreads-mcp login` again. If that doesn't help, Goodreads may have changed its page |
| "Goodreads is checking for automated use" | Wait a few minutes, and make fewer requests |
| "Goodreads is in use by another request" | Another chat or command is using Chrome. Try again in a minute |
| "There's no key yet" or "There's no public address yet" | Run `goodreads-mcp setup` |
| Claude or ChatGPT can't connect | Run `goodreads-mcp setup` again. It starts the server if it isn't running, and checks that the address reaches it |
| The background server doesn't start | Look in `~/.goodreads-mcp/serve.log` |
| "Port 8765 is in use" | The server is probably running already. On Windows, `goodreads-mcp background off` stops it |
| "Client ID ... not found" while connecting | Remove the connector and add it again. `serve` was restarted before you entered the key |
| An app asks you to connect again | Do so, and enter your key. This can happen if your computer was off for a long time |
| `goodreads-mcp` or `uv` isn't found | Open a new terminal. If that doesn't help, run `uv tool update-shell` and open another |

## Command line

Every tool also works from the command line. Changes are made straight away. For the full list,
run `goodreads-mcp help`.

```
goodreads-mcp shelf currently-reading
goodreads-mcp search dune messiah
goodreads-mcp update <book_id> <page>
goodreads-mcp rate <book_id> 4.5
```

The book ID is the number in the book's Goodreads address.

## Development

To change the code, run it from a clone instead. This needs Git and Python 3.10 or later:

```
git clone https://github.com/Akamoha/goodreads-mcp.git
cd goodreads-mcp
python -m pip install -r requirements.txt
python server.py setup
```

Every `goodreads-mcp` command works as `python server.py`, such as `python server.py serve`.
You don't need to run `playwright install`, because it uses the Chrome you already have.

To use the clone in Claude Code, install it as a plugin, with the full path:

```
claude plugin marketplace add /path/to/goodreads-mcp
claude plugin install goodreads@goodreads-mcp
```

The plugin runs `python`, so that command must exist and have the requirements installed. If
you use `python3` or a virtual environment, add the server directly:

```
claude mcp add --scope user goodreads -- /path/to/python /path/to/goodreads-mcp/server.py
```

After changing the code, start a new Claude Code session, or restart the server.

| File | What's in it |
|---|---|
| `server.py` | The tools apps see, and the commands |
| `goodreads/browser.py` | Driving Chrome: opening pages, reading them, clicking buttons |
| `goodreads/parsing.py` | Turning page data into results, plus the scripts that read pages |
| `goodreads/storage.py` | Saved data, settings and file locations |
| `goodreads/locking.py` | Taking turns with Chrome |
| `goodreads/access.py` | The secret key |
| `goodreads/signin.py` | OAuth: the sign-in page, and the tokens apps get |
| `goodreads/background.py` | Running `serve` without a terminal, and at Windows sign-in |
| `goodreads/tunnel.py` | Getting an address from Tailscale Funnel |
| `goodreads/covers.py` | Downloading covers |
| `pyproject.toml` | Lets uv and pip install this as the `goodreads-mcp` command |
| `tests/` | Offline tests, with made-up data |

To run the tests:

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
