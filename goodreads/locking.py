"""Taking turns with Chrome, within and between copies of this server and its commands.

Chrome can't open the same profile twice. Each Claude Code chat runs its own copy of the
server, so a lock inside one copy isn't enough: a locked file tells the others to wait.
"""
import asyncio
import errno
import os
import sys
import time

from goodreads.storage import LOCK_FILE

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

# How long to wait for a turn. Some Claude apps stop waiting for a tool after 4 minutes,
# so this leaves enough of that to do the work. Without a limit, a change could still be
# made after the app gave up on it, and trying again would make it twice.
WAIT_SECONDS = 60
CHECK_SECONDS = 0.25

# What the system answers when another copy has the file locked.
TAKEN = (errno.EACCES, errno.EAGAIN, errno.EDEADLK)


class BrowserBusy(RuntimeError):
    """Chrome was in use for too long. Trying another book or page won't help."""


def lock_file(path=None):
    """Lock the file (Chrome's by default) and return it, or return None if another copy has it locked.

    The system unlocks it if this copy stops or crashes, so it can't stay locked.
    """
    path = path or LOCK_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    file = os.open(path, os.O_RDWR | os.O_CREAT)
    try:
        if sys.platform == "win32":
            msvcrt.locking(file, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        os.close(file)
        if error.errno in TAKEN:
            return None
        raise
    return file


def unlock_file(file):
    try:
        if sys.platform == "win32":
            msvcrt.locking(file, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(file, fcntl.LOCK_UN)
    finally:
        os.close(file)


class BrowserLock:
    """Use as "async with browser_lock". Raises BrowserBusy after WAIT_SECONDS.

    Calls within this copy take turns first, then the one whose turn it is waits for
    other copies. The limit covers both waits together.
    """

    def __init__(self):
        self.turn = asyncio.Lock()
        self.file = None

    async def __aenter__(self):
        give_up_at = time.monotonic() + WAIT_SECONDS
        try:
            await asyncio.wait_for(self.turn.acquire(), WAIT_SECONDS)
        except asyncio.TimeoutError:  # Not the built-in TimeoutError in Python 3.10.
            raise self.busy() from None
        try:
            self.file = await self.wait_for_file(give_up_at)
        except BaseException:  # Includes being cancelled while waiting.
            self.turn.release()
            raise

    async def __aexit__(self, *error):
        try:
            unlock_file(self.file)
        finally:
            self.file = None
            self.turn.release()

    async def wait_for_file(self, give_up_at):
        while (file := lock_file()) is None:
            if time.monotonic() >= give_up_at:
                raise self.busy()
            await asyncio.sleep(CHECK_SECONDS)
        return file

    def busy(self):
        return BrowserBusy(
            "Goodreads is in use by another request, chat or command, and was still "
            f"busy after {WAIT_SECONDS} seconds. Nothing was changed. Tell the user, "
            "and try again in a minute."
        )
