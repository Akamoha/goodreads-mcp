"""Getting a public address from Tailscale Funnel, for the setup command."""
import json
import os
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from goodreads.background import SERVE_PORT

# Where it is when the tailscale command isn't on the PATH, such as just after installing.
USUAL_PLACES = [
    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "Tailscale", "tailscale.exe"),
    Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale"),
]
THIS_SERVER = [f"http://{host}:{SERVE_PORT}" for host in ("127.0.0.1", "localhost")]


def find_tailscale():
    found = shutil.which("tailscale")
    return found or next((str(path) for path in USUAL_PLACES if path.exists()), None)


def ask_tailscale(*arguments):
    """What a tailscale command says as JSON, or None if it can't be read."""
    program = find_tailscale()
    if not program:
        return None
    try:
        result = subprocess.run(
            [program, *arguments, "--json"],
            capture_output=True, encoding="utf-8", timeout=15,
        )
        return (json.loads(result.stdout) or {}) if result.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def tailscale_address():
    """This computer's Tailscale address, or None if Tailscale isn't signed in and on."""
    status = ask_tailscale("status") or {}
    name = (status.get("Self") or {}).get("DNSName", "").rstrip(".").lower()
    return f"https://{name}" if name and status.get("BackendState") == "Running" else None


def funnel_state(address):
    """Whether Funnel sends the address here: "open", "closed", "other" or None.

    "other" means the address is already used for something else, which opening it here
    could replace or make public. None means Tailscale didn't say.
    """
    status = ask_tailscale("funnel", "status")
    if status is None:
        return None
    place = f"{urlsplit(address).hostname}:443"
    site = (status.get("Web") or {}).get(place) or {}
    handlers = site.get("Handlers") or {}
    if list(handlers) == ["/"] and handlers["/"].get("Proxy") in THIS_SERVER:
        return "open" if (status.get("AllowFunnel") or {}).get(place) else "closed"
    return "other" if handlers or "443" in (status.get("TCP") or {}) else "closed"


def open_funnel():
    """Make this server public. Tailscale's messages, such as a link, go to the terminal."""
    subprocess.run([find_tailscale(), "funnel", "--bg", str(SERVE_PORT)])
