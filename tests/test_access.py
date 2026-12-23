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


if __name__ == "__main__":
    unittest.main()
