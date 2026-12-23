"""Running the serve command without a terminal, and starting it at Windows sign-in."""
import logging
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

from goodreads.storage import SERVE_LOG, STOP_FILE

# Only this computer can connect. A tunnel such as Tailscale Funnel runs on it too, and
# is what gives the server a public address.
SERVE_HOST = "127.0.0.1"
SERVE_PORT = 8765

START_SECONDS = 30
STOP_SECONDS = 15
# How long a request that is still running gets to finish once the server is told to stop.
FINISH_SECONDS = 60

SERVER_FILE = Path(__file__).resolve().parent.parent / "server.py"

# Programs that Windows starts when this user signs in. They're listed in Task Manager.
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "goodreads-mcp"

logging.getLogger("httpx").setLevel(logging.WARNING)  # It announces every request.


def served_address(at=None):
    """The public address of the goodreads-mcp server that answers there, or None.

    Without at, this asks the one on this computer.
    """
    base = at or f"http://{SERVE_HOST}:{SERVE_PORT}"
    try:
        # A proxy is only right for reaching other computers.
        response = httpx.get(
            f"{base}/.well-known/oauth-protected-resource/mcp",
            timeout=5, trust_env=bool(at),
        )
        found = response.json()
        if found["resource_name"] != "Goodreads":
            return None
        return found["resource"].removesuffix("/mcp")
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        return None


def port_taken():
    try:
        socket.create_connection((SERVE_HOST, SERVE_PORT), timeout=1).close()
    except OSError:
        return False
    return True


def wait_until(check, seconds):
    give_up_at = time.monotonic() + seconds
    while not check():
        if time.monotonic() >= give_up_at:
            return False
        time.sleep(0.5)
    return True


def windowless_python():
    return Path(sys.executable).with_name("pythonw.exe")


def available():
    return sys.platform == "win32" and windowless_python().exists()


def run_command():
    return [str(windowless_python()), str(SERVER_FILE), "serve", "--background"]


def start(address):
    """Start serving in the background. Returns whether it answered."""
    process = subprocess.Popen(
        run_command(),
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    wait_until(
        lambda: served_address() == address or process.poll() is not None, START_SECONDS
    )
    return served_address() == address


def stop():
    """Ask the running server to stop, in the background or not. Returns whether it did."""
    STOP_FILE.touch()
    try:
        return wait_until(lambda: not port_taken(), STOP_SECONDS)
    finally:
        STOP_FILE.unlink(missing_ok=True)


def stop_when_asked(web_server):
    """Watch for stop(), which may be called by another copy of this program."""
    while not web_server.should_exit:
        if STOP_FILE.exists():
            web_server.should_exit = True
        time.sleep(0.5)


def write_to_log():
    """Send messages to a file, since there's no terminal to show them."""
    SERVE_LOG.parent.mkdir(parents=True, exist_ok=True)
    sys.stdout = sys.stderr = open(SERVE_LOG, "w", encoding="utf-8", buffering=1)


def starts_at_sign_in():
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, RUN_NAME)
    except FileNotFoundError:
        return False
    # Not if it would run a copy in another folder.
    return value == subprocess.list2cmdline(run_command())


def start_at_sign_in(on):
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if on:
            command = subprocess.list2cmdline(run_command())
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass
