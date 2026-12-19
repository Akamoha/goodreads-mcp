"""Offline tests for goodreads/storage.py, using a temporary folder.

Your real settings and saved data in ~/.goodreads-mcp are never touched.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from goodreads import storage  # noqa: E402


class StorageTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for name, file in [
            ("CACHE_FILE", "cache.json"),
            ("BOOKS_CACHE_FILE", "books.json"),
            ("SETTINGS_FILE", "settings.json"),
        ]:
            patcher = mock.patch.object(storage, name, self.folder / file)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_read_json_of_a_missing_or_broken_file(self):
        self.assertEqual(storage.read_json(self.folder / "missing.json"), {})
        broken = self.folder / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        self.assertEqual(storage.read_json(broken), {})

    def test_asking_is_on_until_turned_off(self):
        self.assertTrue(storage.ask_before_changes())
        storage.change_setting("ask_before_changes", False)
        self.assertFalse(storage.ask_before_changes())
        storage.change_setting("show_window", True)
        self.assertFalse(storage.ask_before_changes())  # Other settings are kept.

    def test_save_and_forget(self):
        storage.save_to_cache("read", ["a book"])
        storage.save_to_cache("to-read", ["another"])
        entry = storage.read_json(storage.CACHE_FILE)["read"]
        self.assertEqual(entry["data"], ["a book"])
        self.assertEqual(entry["version"], storage.CACHE_VERSION)

        storage.forget("read")
        self.assertEqual(list(storage.read_json(storage.CACHE_FILE)), ["to-read"])

    def test_forget_drops_saved_book_pages_but_keeps_reviews(self):
        storage.BOOKS_CACHE_FILE.write_text(json.dumps({
            "book:1": {"fetched_at": 0}, "reviews:1": {"fetched_at": 0},
        }), encoding="utf-8")
        storage.forget("read")
        self.assertEqual(list(storage.read_json(storage.BOOKS_CACHE_FILE)), ["reviews:1"])

    def test_fetched_at_shows_the_oldest(self):
        older = {"fetched_at": 1_000_000_000}
        newer = {"fetched_at": 1_700_000_000}
        self.assertEqual(
            storage.fetched_at(newer, older), storage.fetched_at(older)
        )


if __name__ == "__main__":
    unittest.main()
