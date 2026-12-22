"""Offline tests for goodreads/access.py. No web server is started, and the user's real
key is never read or changed.
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from goodreads import access  # noqa: E402


class KeyTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        # Inside a folder that doesn't exist yet, as before the first login.
        self.file = Path(folder.name) / "new" / "serve_key.txt"
        patcher = mock.patch.object(access, "KEY_FILE", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_no_key_yet(self):
        self.assertIsNone(access.saved_key())

    def test_an_empty_file_isnt_a_key(self):
        self.file.parent.mkdir()
        self.file.write_text("\n", encoding="utf-8")
        self.assertIsNone(access.saved_key())

    def test_a_key_is_saved_and_a_new_one_replaces_it(self):
        first = access.make_key()
        self.assertGreaterEqual(len(first), 40)
        self.assertEqual(access.saved_key(), first)
        second = access.make_key()
        self.assertNotEqual(first, second)
        self.assertEqual(access.saved_key(), second)


class RequireKeyTest(unittest.IsolatedAsyncioTestCase):
    async def request(self, *authorization, kind="http", path="/mcp"):
        """Send a request. Returns whether it got through, and what was sent back."""
        inner = mock.AsyncMock()
        sent = []

        async def send(message):
            sent.append(message)

        scope = {
            "type": kind, "method": "POST", "path": path,
            "headers": [(b"host", b"example.com")]
            + [(b"authorization", value) for value in authorization],
        }
        await access.RequireKey(inner, "right-key")(scope, mock.AsyncMock(), send)
        return inner.await_count == 1, sent

    async def test_the_right_key_gets_through(self):
        for value in (b"Bearer right-key", b"bearer right-key", b"Bearer  right-key "):
            with self.subTest(value=value):
                self.assertEqual(await self.request(value), (True, []))

    async def test_anything_else_is_refused(self):
        for values in [
            [], [b""], [b"Bearer"], [b"Bearer "], [b"Bearer wrong"], [b"right-key"],
            [b"Bearer right-key2"], [b"Bearer right-ke"], [b"Basic right-key"],
            [b"Bearer \xff\xfe"], [b"Bearer wrong", b"Bearer right-key"],
        ]:
            with self.subTest(values=values):
                got_through, sent = await self.request(*values)
                self.assertFalse(got_through)
                self.assertEqual(sent[0]["status"], 401)

    async def test_every_address_needs_the_key(self):
        for path in ("/", "/mcp/", "/.well-known/oauth-protected-resource"):
            with self.subTest(path=path):
                got_through, sent = await self.request(path=path)
                self.assertFalse(got_through)
                self.assertEqual(sent[0]["status"], 401)

    async def test_websockets_need_it_too(self):
        got_through, sent = await self.request(kind="websocket")
        self.assertFalse(got_through)
        self.assertEqual(sent[0]["type"], "websocket.close")

    async def test_the_app_can_start_and_stop(self):
        self.assertTrue((await self.request(kind="lifespan"))[0])

    def test_it_cant_be_made_without_a_key(self):
        for key in (None, ""):
            with self.assertRaises(ValueError):
                access.RequireKey(mock.AsyncMock(), key)


if __name__ == "__main__":
    unittest.main()
