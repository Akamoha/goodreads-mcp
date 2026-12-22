"""Book covers: downloaded once, kept in COVERS_DIR and handed to Claude as pictures.

Chat apps often won't show a picture straight from Goodreads' image servers, but they
can show one a tool returns.
"""
import json
import re
import time
import urllib.request
from urllib.parse import urlparse

from goodreads.storage import COVERS_DIR, read_json

COVERS_MAX = 10  # In one call.
# In one chat, since each chat starts its own server. Stops Claude from working through
# a whole shelf ten covers at a time, which would take ages and use many tokens.
COVERS_PER_CHAT = 30
# With the serve command, one server handles every chat for days, so its limit is on the
# covers shown in this long instead.
SERVE_COVER_SECONDS = 4 * 60 * 60
COVER_HEIGHT = 475  # Pixels. Enough for a card, and much smaller than the original.
MAX_BYTES = 3 * 1024 * 1024
DOWNLOAD_SECONDS = 20

# Covers are only downloaded from the servers Goodreads keeps them on.
IMAGE_HOSTS = ("media-amazon.com", "ssl-images-amazon.com", "gr-assets.com")
TYPES = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif",
}
TITLES_FILE = COVERS_DIR / "titles.json"


class CoverAllowance:
    """How many more covers may be shown.

    The limit is for as long as this server runs, which is one chat. If seconds is
    given, it's for any period that long instead, across every chat using the server.
    """

    def __init__(self, limit=COVERS_PER_CHAT, seconds=None):
        self.limit = limit
        self.seconds = seconds
        self.shown_at = []  # When each cover was shown.

    @property
    def left(self):
        if self.seconds is not None:
            since = time.time() - self.seconds
            self.shown_at = [shown for shown in self.shown_at if shown > since]
        return self.limit - len(self.shown_at)

    def check(self, wanted):
        """Raise if wanted covers would go over a limit."""
        if wanted > COVERS_MAX:
            raise RuntimeError(
                f"Ask for at most {COVERS_MAX} covers at a time. If the user wants "
                "covers for more books than that, ask which ones they'd like to see."
            )
        left = self.left
        if wanted > left:
            if self.seconds is None:
                rule = f"This chat can show {self.limit} covers in all, and has "
                instead = "starting a new chat"
            else:
                hours = self.seconds // 3600
                rule = (
                    f"All chats together can show {self.limit} covers in any {hours} "
                    "hours, and have "
                )
                instead = "trying again later"
            raise RuntimeError(
                rule + (f"only {left} left." if left else "none left.")
                + " Tell the user, and if they want more, suggest picking fewer books "
                f"or {instead}."
            )

    def use(self):
        self.shown_at.append(time.time())


def is_cover_address(url):
    """True for a real cover on Goodreads' image servers, not the "no photo" one."""
    if not url or "nophoto" in url:
        return False
    parts = urlparse(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and any(
        host == known or host.endswith("." + known) for known in IMAGE_HOSTS
    )


def smaller(url, height=COVER_HEIGHT):
    """The address of the same cover scaled to height pixels, which the image servers
    make when the size is added before the file extension, as in 5308._SY475_.jpg.
    """
    return re.sub(r"(?:\._[^./]+_)?(\.[A-Za-z]+)$", rf"._SY{height}_\1", url, count=1)


def saved_cover(book_id):
    """The cover already downloaded for book_id, or None."""
    for extension in TYPES.values():
        path = COVERS_DIR / f"{book_id}{extension}"
        if path.exists():
            return path
    return None


def saved_title(book_id):
    return read_json(TITLES_FILE).get(str(book_id))


def remember_title(book_id, title):
    """Saved beside the covers, so a saved cover can be named without Goodreads."""
    COVERS_DIR.mkdir(parents=True, exist_ok=True)
    titles = read_json(TITLES_FILE)
    titles[str(book_id)] = title
    TITLES_FILE.write_text(json.dumps(titles, ensure_ascii=False), encoding="utf-8")


def fetch_image(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=DOWNLOAD_SECONDS) as response:
        kind = response.headers.get_content_type()
        if kind not in TYPES:
            raise ValueError(f"it isn't a picture ({kind})")
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("the picture is too large")
    return data, TYPES[kind]


def download_cover(book_id, url):
    """Save book_id's cover from url and return its path. Tries the smaller copy first.

    This waits for the download, so call it in a thread from async code.
    """
    if not is_cover_address(url):
        raise RuntimeError("Goodreads has no cover picture for this book.")
    reason = None
    for address in dict.fromkeys([smaller(url), url]):
        try:
            data, extension = fetch_image(address)
        except (OSError, ValueError) as error:  # Includes HTTP errors and timeouts.
            reason = error
            continue
        COVERS_DIR.mkdir(parents=True, exist_ok=True)
        path = COVERS_DIR / f"{book_id}{extension}"
        path.write_bytes(data)
        return path
    raise RuntimeError(f"The cover couldn't be downloaded ({reason}).")
