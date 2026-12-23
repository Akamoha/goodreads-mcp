"""The secret key that requests to the serve command must have.

The serve command can be given a public address, so the key is what keeps other people
out of the user's account. The plugin runs inside Claude Code and doesn't need it.
RequireKey is for serving without a known address. Otherwise signin.py does this job.
"""
import hmac
import secrets

from starlette.responses import PlainTextResponse

from goodreads.storage import KEY_FILE


def saved_key():
    """The key, or None if there isn't one yet."""
    try:
        return KEY_FILE.read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None


def make_key():
    """Save a new key and return it. Any older one stops working."""
    key = secrets.token_urlsafe(32)
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_text(key, encoding="utf-8")
    KEY_FILE.chmod(0o600)  # Has no real effect on Windows.
    return key


class RequireKey:
    """Wraps the whole web app, so nothing in it can be reached without the key.

    Requests need the header "Authorization: Bearer <key>".
    """

    def __init__(self, app, key):
        if not key:
            raise ValueError("There is no key.")
        self.app = app
        self.key = key.encode()

    async def __call__(self, scope, receive, send):
        # "lifespan" is the web server starting and stopping the app, not a request.
        if scope["type"] == "lifespan" or self.has_key(scope):
            await self.app(scope, receive, send)
        elif scope["type"] == "http":
            # Doesn't mention OAuth, since signing in needs the server's address.
            response = PlainTextResponse("The key is missing or wrong.", status_code=401)
            await response(scope, receive, send)
        else:
            await send({"type": "websocket.close", "code": 1008})

    def has_key(self, scope):
        values = [v for name, v in scope["headers"] if name.lower() == b"authorization"]
        if len(values) != 1:
            return False
        scheme, _, given = values[0].partition(b" ")
        # Takes as long for a nearly right key as for a wrong one, so it gives no hints.
        return scheme.lower() == b"bearer" and hmac.compare_digest(given.strip(), self.key)
