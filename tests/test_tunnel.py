"""Offline tests for goodreads/tunnel.py. Tailscale is never run."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from goodreads import tunnel  # noqa: E402

ADDRESS = "https://my-pc.example.ts.net"
PLACE = "my-pc.example.ts.net:443"
HERE = {"/": {"Proxy": "http://127.0.0.1:8765"}}


def funnel(handlers, public=True):
    return {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {PLACE: {"Handlers": handlers}},
        "AllowFunnel": {PLACE: True} if public else None,
    }


class AskTailscaleTest(unittest.TestCase):
    def ask(self, stdout="", returncode=0, program="tailscale"):
        result = mock.Mock(stdout=stdout, returncode=returncode)
        with mock.patch.object(tunnel, "find_tailscale", return_value=program), \
                mock.patch.object(tunnel.subprocess, "run", return_value=result):
            return tunnel.ask_tailscale("status")

    def test_replies(self):
        self.assertEqual(self.ask('{"a": 1}'), {"a": 1})
        self.assertEqual(self.ask("null"), {})  # Nothing has been set up.

    def test_problems(self):
        for problem in (
            {"stdout": "not JSON"}, {"stdout": "{}", "returncode": 1}, {"program": None}
        ):
            with self.subTest(problem=problem):
                self.assertIsNone(self.ask(**problem))


class AddressTest(unittest.TestCase):
    def address(self, status):
        with mock.patch.object(tunnel, "ask_tailscale", return_value=status):
            return tunnel.tailscale_address()

    def test_signed_in(self):
        status = {"BackendState": "Running", "Self": {"DNSName": "My-PC.example.ts.net."}}
        self.assertEqual(self.address(status), ADDRESS)

    def test_not_ready(self):
        for status in (
            None, {}, {"BackendState": "NeedsLogin", "Self": None},
            {"BackendState": "Running", "Self": {"DNSName": ""}},
            {"BackendState": "Stopped", "Self": {"DNSName": "my-pc.example.ts.net."}},
        ):
            with self.subTest(status=status):
                self.assertIsNone(self.address(status))


class FunnelStateTest(unittest.TestCase):
    def test_states(self):
        elsewhere = {"/": {"Proxy": "http://127.0.0.1:3000"}}
        for status, state in [
            (None, None), ({}, "closed"), (funnel(HERE), "open"),
            (funnel(HERE, public=False), "closed"),
            (funnel(elsewhere), "other"),
            # Opening Funnel would make these other pages public too.
            (funnel({**HERE, "/notes": {"Path": "/notes"}}, public=False), "other"),
            (funnel({"/notes": {"Path": "/notes"}}, public=False), "other"),
            ({"TCP": {"443": {"TCPForward": "127.0.0.1:22"}}}, "other"),
            ({"TCP": {"8443": {"HTTPS": True}}}, "closed"),
        ]:
            with self.subTest(status=status), \
                    mock.patch.object(tunnel, "ask_tailscale", return_value=status):
                self.assertEqual(tunnel.funnel_state(ADDRESS), state)


if __name__ == "__main__":
    unittest.main()
