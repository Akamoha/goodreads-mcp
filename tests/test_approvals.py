"""Offline tests for goodreads/approvals.py: a change goes ahead only once it was shown."""
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from goodreads.approvals import (  # noqa: E402
    ALWAYS_PREVIEWED, PREVIEW_SECONDS, Approvals, add_preview_rules, asking_rules,
    is_recent, preview_rules, saved_note,
)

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
        self.assertFalse(self.approvals.waiting)

    def test_is_approved(self):
        reread = (123, "reread", "keep")
        self.assertFalse(self.approvals.is_approved(reread, "keep"))
        self.approvals.remember(reread)
        self.assertTrue(self.approvals.is_approved(reread, "keep"))
        self.assertFalse(self.approvals.is_approved(reread, None))
        self.assertFalse(self.approvals.is_approved(reread, False))

    def later(self, seconds):
        """Pretend this many seconds have passed."""
        return mock.patch("goodreads.approvals.time.time", return_value=time.time() + seconds)

    def test_an_old_preview_is_shown_again_and_can_then_be_approved(self):
        self.approvals.needs_preview(CHANGE, False, ask=True)
        with self.later(PREVIEW_SECONDS + 1):
            self.assertTrue(self.approvals.needs_preview(CHANGE, True, ask=True))
            self.assertFalse(self.approvals.needs_preview(CHANGE, True, ask=True))

    def test_a_preview_can_be_approved_until_it_is_old(self):
        self.approvals.needs_preview(CHANGE, False, ask=True)
        with self.later(PREVIEW_SECONDS - 60):
            self.assertFalse(self.approvals.needs_preview(CHANGE, True, ask=True))

    def test_old_previews_are_forgotten(self):
        self.approvals.remember(CHANGE)
        with self.later(PREVIEW_SECONDS + 1):
            self.approvals.remember((456, "page", 10, "not started"))
        self.assertNotIn(CHANGE, self.approvals.waiting)

    def test_is_recent(self):
        self.assertTrue(is_recent(time.time()))
        self.assertFalse(is_recent(time.time() - PREVIEW_SECONDS - 1))


class WhatClaudeIsToldTest(unittest.TestCase):
    def test_asking_on(self):
        rules = asking_rules(True)
        self.assertIn("turned ON", rules)
        self.assertIn("every change shows them a preview first", rules)

    def test_asking_off_still_lists_what_always_asks(self):
        rules = asking_rules(False)
        self.assertIn("turned OFF", rules)
        self.assertIn("saved straight away", rules)
        for change in ALWAYS_PREVIEWED:
            self.assertIn(change, rules)

    def test_both_say_how_to_tell_a_preview_from_a_save(self):
        for ask in (True, False):
            rules = " ".join(preview_rules(ask).split())  # Ignore line breaks.
            self.assertIn("NOT SAVED YET", rules)
            self.assertIn("starts with Saved", rules)
            self.assertIn("Never set confirmed without the user's answer", rules)
            self.assertNotIn("usually", rules)

    def test_add_preview_rules_ends_a_tool_description(self):
        @add_preview_rules(False)
        def tool():
            """Do a thing."""

        self.assertTrue(tool.__doc__.startswith("Do a thing."))
        self.assertIn("turned OFF", tool.__doc__)

    def test_saved_note(self):
        self.assertEqual(saved_note(True), "")
        self.assertIn("without a preview", saved_note(False))


if __name__ == "__main__":
    unittest.main()
