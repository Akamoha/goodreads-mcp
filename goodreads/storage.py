"""Where the server keeps its files, saved data and the user's settings."""
import json
import time
from datetime import datetime
from pathlib import Path

# Goodreads is only contacted again once saved data is older than this.
CACHE_SECONDS = 4 * 60 * 60

# Holds your Goodreads sign-in cookies, so keep this folder private.
PROFILE_DIR = Path.home() / ".goodreads-mcp"

# The address of your "Currently Reading" shelf page. The login command saves it.
SHELF_URL_FILE = PROFILE_DIR / "shelf_url.txt"

# Fetched data, by shelf name, plus HOME for what comes from the homepage.
CACHE_FILE = PROFILE_DIR / "cache.json"
CACHE_VERSION = 4
HOME = "home"

# Book pages and their reviews, kept apart from cache.json because there can be many.
BOOKS_CACHE_FILE = PROFILE_DIR / "books.json"
BOOK_SECONDS = 7 * 24 * 60 * 60

# Downloaded book covers, kept even when the rest is forgotten, since covers rarely
# change. Delete the folder to download them again.
COVERS_DIR = PROFILE_DIR / "covers"

# Only the user's own commands change these. No tool does.
SETTINGS_FILE = PROFILE_DIR / "settings.json"

# What requests to the serve command must include. The key command makes it.
KEY_FILE = PROFILE_DIR / "serve_key.txt"

# The apps that signed in to the serve command. Holds fingerprints of their tokens, not
# the tokens themselves.
SIGNINS_FILE = PROFILE_DIR / "signins.json"
SIGNINS_LOCK = PROFILE_DIR / "signins.lock"

# What the serve command says when it runs in the background, since it last started.
SERVE_LOG = PROFILE_DIR / "serve.log"

# While this exists, a running serve command stops.
STOP_FILE = PROFILE_DIR / "serve.stop"

# Locked while Chrome is in use, so other copies of the server wait their turn.
LOCK_FILE = PROFILE_DIR / "browser.lock"

# When a page can't be read, it is saved here so the cause can be found.
DEBUG_HTML = PROFILE_DIR / "debug.html"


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


def fetched_at(*entries):
    oldest = min(entry["fetched_at"] for entry in entries)
    return datetime.fromtimestamp(oldest).strftime("%Y-%m-%d %H:%M")
