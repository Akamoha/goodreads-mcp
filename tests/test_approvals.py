"""Offline tests for goodreads/approvals.py: a change goes ahead only once it was shown."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from goodreads.approvals import Approvals  # noqa: E402

CHANGE = (123, "page", 50, "40/300 (13%)")


class ApprovalsTest(unittest.TestCase):
    def setUp(self):
        self.approvals = Approvals()

    def test_first_call_shows_a_preview_then_the_answer_goes_ahead(self):
        self.assertTrue(self.approvals.needs_preview(CHANGE, False, ask=True))
        self.assertFalse(self.approvals.needs_preview(CHANGE, True, ask=True))

    def test_confirming_without_a_preview_isnt_enough(self):
        self.assertTrue(self.approvals.needs_preview(CHANGE, True, ask=True))

    def test_confirming_a_different_change_isnt_enough(self):
        self.approvals.needs_preview(CHANGE, False, ask=True)
        other = (123, "page", 60, "40/300 (13%)")
        self.assertTrue(self.approvals.needs_preview(other, True, ask=True))

    def test_an_approval_is_used_up_once_done(self):
        self.approvals.needs_preview(CHANGE, False, ask=True)
        self.assertFalse(self.approvals.needs_preview(CHANGE, True, ask=True))
        self.approvals.done(CHANGE)
        self.assertTrue(self.approvals.needs_preview(CHANGE, True, ask=True))

    def test_checking_twice_before_doing_it_still_counts(self):
        # set_shelf checks once before opening Chrome and once after.
        self.approvals.needs_preview(CHANGE, False, ask=True)
        self.assertFalse(self.approvals.needs_preview(CHANGE, True, ask=True))
        self.assertFalse(self.approvals.needs_preview(CHANGE, True, ask=True))

    def test_nothing_to_ask_about(self):
        self.assertFalse(self.approvals.needs_preview(CHANGE, False, ask=False))
        self.assertEqual(self.approvals.waiting, set())

    def test_is_approved(self):
        reread = (123, "reread", "keep")
        self.assertFalse(self.approvals.is_approved(reread, "keep"))
        self.approvals.remember(reread)
        self.assertTrue(self.approvals.is_approved(reread, "keep"))
        self.assertFalse(self.approvals.is_approved(reread, None))
        self.assertFalse(self.approvals.is_approved(reread, False))


if __name__ == "__main__":
    unittest.main()
