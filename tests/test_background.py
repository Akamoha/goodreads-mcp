"""Offline tests for goodreads/background.py. No server is started, and Windows' list of
programs to start at sign-in is made up.
"""
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from goodreads import background  # noqa: E402


class FakeRegistry(types.SimpleNamespace):
    """The parts of winreg that background.py uses."""
    HKEY_CURRENT_USER, REG_SZ = "user", 1

    def __init__(self):
        super().__init__(values={})

    def OpenKey(self, *where):
        return mock.MagicMock()

    CreateKey = OpenKey

    def QueryValueEx(self, key, name):
        if name not in self.values:
            raise FileNotFoundError
        return self.values[name], self.REG_SZ

    def SetValueEx(self, key, name, reserved, kind, value):
        self.values[name] = value

    def DeleteValue(self, key, name):
        if name not in self.values:
            raise FileNotFoundError
        del self.values[name]


class SignInTest(unittest.TestCase):
    def setUp(self):
        self.registry = FakeRegistry()
        for patcher in (
            mock.patch.dict(sys.modules, winreg=self.registry),
            mock.patch.object(background.sys, "platform", "win32"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_turning_it_on_and_off(self):
        self.assertFalse(background.starts_at_sign_in())
        background.start_at_sign_in(True)
        self.assertTrue(background.starts_at_sign_in())
        for _ in range(2):  # Turning it off twice is fine.
            background.start_at_sign_in(False)
            self.assertFalse(background.starts_at_sign_in())

    def test_other_programs_are_left_alone(self):
        self.registry.values["Other"] = "other.exe"
        background.start_at_sign_in(True)
        background.start_at_sign_in(False)
        self.assertEqual(self.registry.values, {"Other": "other.exe"})

    def test_a_copy_in_another_folder_doesnt_count(self):
        self.registry.values[background.RUN_NAME] = "pythonw.exe old/server.py serve"
        self.assertFalse(background.starts_at_sign_in())


class StopTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "serve.stop"
        for name, value in (("STOP_FILE", self.file), ("STOP_SECONDS", 0)):
            patcher = mock.patch.object(background, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_running_server_is_told_to_stop(self):
        web_server = mock.Mock(should_exit=False)
        watcher = threading.Thread(
            target=background.stop_when_asked, args=(web_server,), daemon=True
        )
        watcher.start()
        with mock.patch.object(background, "STOP_SECONDS", 10), mock.patch.object(
            background, "port_taken", lambda: not web_server.should_exit
        ):
            self.assertTrue(background.stop())
        watcher.join(10)
        self.assertFalse(watcher.is_alive())
        self.assertFalse(self.file.exists())

    def test_a_server_that_doesnt_stop(self):
        with mock.patch.object(background, "port_taken", return_value=True):
            self.assertFalse(background.stop())
        # Otherwise the next server would stop as soon as it started.
        self.assertFalse(self.file.exists())


class ServedAddressTest(unittest.TestCase):
    def test_nothing_answers(self):
        with mock.patch.object(
            background.httpx, "get", side_effect=httpx.ConnectError("refused")
        ):
            self.assertIsNone(background.served_address())

    def test_the_answer_isnt_json(self):
        reply = httpx.Response(200, text="<html>")
        with mock.patch.object(background.httpx, "get", return_value=reply):
            self.assertIsNone(background.served_address("https://a.example"))


if __name__ == "__main__":
    unittest.main()
