"""The secret key for the serve command.

The user enters it on the sign-in page (signin.py) to connect an app. The server has a
public address, so the key is what keeps other people out of the user's account. The
plugin runs inside Claude Code and doesn't need it.
"""
import secrets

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
