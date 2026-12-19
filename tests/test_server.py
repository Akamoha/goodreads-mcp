"""Offline checks of the tools as Claude sees them. Loading server.py doesn't open
Chrome or contact Goodreads.
"""
import inspect
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server  # noqa: E402


def tools():
    """Every tool, by name."""
    return {
        name: function for name, function in vars(server).items()
        if inspect.iscoroutinefunction(function)
        and function.__module__ == "server"
        and name in server.mcp._tool_manager._tools
    }


class ToolDescriptionsTest(unittest.TestCase):
    def test_every_tool_that_previews_explains_when_it_saves(self):
        previewing = {
            name: tool for name, tool in tools().items()
            if "confirmed" in inspect.signature(tool).parameters
        }
        self.assertEqual(
            set(previewing),
            {"update_progress", "finish_book", "rate_book", "set_reading_dates",
             "set_shelf"},
        )
        for name, tool in previewing.items():
            with self.subTest(tool=name):
                self.assertIn("NOT SAVED YET", tool.__doc__)
                self.assertIn("starts with Saved", tool.__doc__)
                self.assertNotIn("usually saves nothing", tool.__doc__)

    def test_the_instructions_give_the_asking_setting(self):
        instructions = server.mcp.instructions
        self.assertIn("asking before changes turned", instructions)
        self.assertIn("NOT SAVED YET", instructions)


if __name__ == "__main__":
    unittest.main()
