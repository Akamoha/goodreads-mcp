"""Checks that the version is the same everywhere it's written."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class VersionTest(unittest.TestCase):
    def test_the_package_plugin_and_readme_have_the_same_version(self):
        package = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        plugin = json.loads(
            (ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")
        )
        version = re.search(r'^version = "(.+?)"', package, re.MULTILINE).group(1)
        self.assertEqual(version, plugin["version"])
        # The commands to install and to update.
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"/tags/v(.+?)\.zip", readme), [version] * 2)


if __name__ == "__main__":
    unittest.main()
