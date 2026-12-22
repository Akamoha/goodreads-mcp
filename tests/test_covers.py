"""Offline tests for book covers. Nothing is downloaded."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from goodreads import covers  # noqa: E402

DUNE = (
    "https://m.media-amazon.com/images/S/compressed.photo.goodreads.com/books/"
    "1434976394i/25772375.jpg"
)


class CoverAddressTest(unittest.TestCase):
    def test_goodreads_image_servers(self):
        self.assertTrue(covers.is_cover_address(DUNE))
        self.assertTrue(covers.is_cover_address("https://i.gr-assets.com/images/1.jpg"))

    def test_anything_else(self):
        for url in (
            None, "",
            "http://m.media-amazon.com/images/1.jpg",  # Not https.
            "https://example.com/1.jpg",
            "https://media-amazon.com.example.com/1.jpg",
            "https://s.gr-assets.com/assets/nophoto/book/111x148.png",
        ):
            with self.subTest(url=url):
                self.assertFalse(covers.is_cover_address(url))

    def test_smaller(self):
        self.assertTrue(covers.smaller(DUNE).endswith("/25772375._SY475_.jpg"))

    def test_smaller_replaces_a_size_already_there(self):
        url = DUNE.replace(".jpg", "._SX50_.jpg")
        self.assertTrue(covers.smaller(url).endswith("/25772375._SY475_.jpg"))

    def test_no_download_without_a_cover(self):
        with self.assertRaises(RuntimeError):
            covers.download_cover(1, "https://example.com/1.jpg")


class CoverAllowanceTest(unittest.TestCase):
    def test_at_most_ten_at_a_time(self):
        allowance = covers.CoverAllowance()
        allowance.check(10)
        with self.assertRaisesRegex(RuntimeError, "at most 10"):
            allowance.check(11)

    def test_runs_out_in_a_chat(self):
        allowance = covers.CoverAllowance(limit=3)
        for _ in range(2):
            allowance.use()
        allowance.check(1)
        with self.assertRaisesRegex(RuntimeError, "only 1 left"):
            allowance.check(2)
        allowance.use()
        with self.assertRaisesRegex(RuntimeError, "none left"):
            allowance.check(1)

    def test_a_shared_server_gets_covers_back_after_a_while(self):
        allowance = covers.CoverAllowance(limit=2, seconds=4 * 60 * 60)
        with mock.patch.object(covers.time, "time", return_value=0):
            allowance.use()
        with mock.patch.object(covers.time, "time", return_value=3 * 60 * 60):
            allowance.use()
            with self.assertRaisesRegex(RuntimeError, "in any 4 hours, and have none left"):
                allowance.check(1)
        with mock.patch.object(covers.time, "time", return_value=5 * 60 * 60):
            allowance.check(1)  # The first one no longer counts.
            with self.assertRaisesRegex(RuntimeError, "only 1 left.*trying again later"):
                allowance.check(2)

    def test_a_chat_doesnt_get_covers_back(self):
        allowance = covers.CoverAllowance(limit=1)
        with mock.patch.object(covers.time, "time", return_value=0):
            allowance.use()
        with self.assertRaisesRegex(RuntimeError, "starting a new chat"):
            allowance.check(1)


class SavedCoversTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for name, value in (
            ("COVERS_DIR", self.folder), ("TITLES_FILE", self.folder / "titles.json"),
        ):
            patch = mock.patch.object(covers, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_saved_cover(self):
        self.assertIsNone(covers.saved_cover(5308))
        (self.folder / "5308.jpg").write_bytes(b"picture")
        self.assertEqual(covers.saved_cover(5308), self.folder / "5308.jpg")

    def test_titles(self):
        self.assertIsNone(covers.saved_title(5308))
        covers.remember_title(5308, "The Pearl")
        covers.remember_title(1, "Another")
        self.assertEqual(covers.saved_title(5308), "The Pearl")


if __name__ == "__main__":
    unittest.main()
