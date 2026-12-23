"""Checks that installing this as a package, such as with uv, matches the plugin."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class VersionTest(unittest.TestCase):
    def test_the_package_and_plugin_have_the_same_version(self):
        package = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        plugin = json.loads(
            (ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")
        )
        version = re.search(r'^version = "(.+?)"', package, re.MULTILINE).group(1)
        self.assertEqual(version, plugin["version"])


if __name__ == "__main__":
    unittest.main()
