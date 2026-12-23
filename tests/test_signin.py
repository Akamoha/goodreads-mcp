"""Offline tests for goodreads/signin.py. Requests go straight to the web app in memory:
no web server is started, and the user's real key and sign-ins are never read or changed.
"""
import base64
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import httpx
from starlette.responses import PlainTextResponse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from goodreads import access, background, signin  # noqa: E402

ADDRESS = "https://my-pc.example.ts.net"
CLAUDE = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(
    hashlib.sha256(VERIFIER.encode()).digest()
).decode().rstrip("=")


class ReturnPlaceTest(unittest.TestCase):
    def test_known_places(self):
        for uri, place in [
            (CLAUDE, "claude.ai"),
            ("https://chatgpt.com/connector_platform_oauth_redirect", "chatgpt.com"),
            ("https://chatgpt.com/connector/oauth/aB3_x-9", "chatgpt.com"),
            ("http://localhost:3118/callback", "an app on this device"),
            ("http://127.0.0.1/callback", "an app on this device"),
        ]:
            with self.subTest(uri=uri):
                self.assertEqual(signin.return_place(uri)[1], place)

    def test_anywhere_else_is_refused(self):
        for uri in [
            "https://evil.example/api/mcp/auth_callback",
            "http://claude.ai/api/mcp/auth_callback",
            "https://claude.ai.evil.example/api/mcp/auth_callback",
            "https://claude.ai@evil.example/api/mcp/auth_callback",
            "https://claude.ai:444/api/mcp/auth_callback",
            CLAUDE + "/more", CLAUDE + "?next=https://evil.example", CLAUDE + "\n",
            "https://claude.ai/redirect?to=https://evil.example",
            "https://chatgpt.com/connector/oauth/",
            "https://chatgpt.com/connector/oauth/../../share/x",
            "https://chatgpt.com/connector/oauth/a/b",
            "http://localhost.evil.example/callback",
            "http://localhost@evil.example/callback",
            "http://localhost:80@evil.example/callback",
            "http://localhost:1#@evil.example/", "http://127.0.0.1.evil.example/",
            "https://localhost/callback", "myapp://callback", "javascript:alert(1)", "",
        ]:
            with self.subTest(uri=uri):
                self.assertIsNone(signin.return_place(uri))


class ReadAddressTest(unittest.TestCase):
    def test_usual_ways_to_write_it(self):
        for text in [
            ADDRESS, ADDRESS + "/", ADDRESS + "/mcp", ADDRESS + "/mcp/",
            " https://My-PC.example.ts.net ",
        ]:
            with self.subTest(text=text):
                self.assertEqual(signin.read_address(text), ADDRESS)
        self.assertEqual(signin.read_address(ADDRESS + ":8443/"), ADDRESS + ":8443")

    def test_anything_else(self):
        for text in [
            "", "my-pc.example.ts.net", "http://my-pc.example.ts.net", "https://",
            ADDRESS + "/other", ADDRESS + "?a=b", ADDRESS + "#a", ADDRESS + ":port",
            "https://user:password@my-pc.example.ts.net",
        ]:
            with self.subTest(text=text):
                self.assertIsNone(signin.read_address(text))


class SignInTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        folder = Path(folder.name)
        self.time = 1_000_000
        for target, name, value in [
            (access, "KEY_FILE", folder / "serve_key.txt"),
            (signin, "SIGNINS_FILE", folder / "signins.json"),
            (signin, "SIGNINS_LOCK", folder / "signins.lock"),
            (signin, "WRONG_KEY_SECONDS", 0),
            (signin, "now", lambda: self.time),
        ]:
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # The library also checks the time, so tokens must not look expired to it.
        patcher = mock.patch("time.time", lambda: self.time)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.key = access.make_key()
        self.file = folder / "signins.json"
        await self.start()

    async def start(self, address=ADDRESS):
        """Start the server, or restart it, which forgets what was only in memory."""
        self.server = signin.SignIn(address)
        app = signin.web_app(PlainTextResponse("the tools"), self.server)
        self.web = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=address
        )
        self.addAsyncCleanup(self.web.aclose)

    async def register(self, *uris, **more):
        return await self.web.post("/register", json={
            "redirect_uris": list(uris) or [CLAUDE], "client_name": "Claude",
            "token_endpoint_auth_method": "none", **more,
        })

    async def open_page(self, client_id, uri=CLAUDE, **more):
        """Start signing in, as an app does. Returns where the browser is sent."""
        response = await self.web.get("/authorize", params={
            "client_id": client_id, "redirect_uri": uri, "response_type": "code",
            "code_challenge": CHALLENGE, "code_challenge_method": "S256",
            "state": "the-state", "resource": ADDRESS + "/mcp", **more,
        })
        return response.headers.get("location", "")

    async def submit(self, page, key=None, action="connect"):
        waiting = parse_qs(urlsplit(page).query)["request"][0]
        return await self.web.post("/sign-in", data={
            "request": waiting, "key": self.key if key is None else key, "action": action,
        })

    async def get_code(self, client_id):
        response = await self.submit(await self.open_page(client_id))
        self.assertEqual(response.status_code, 303)
        return parse_qs(urlsplit(response.headers["location"]).query)["code"][0]

    async def swap_code(self, client_id, code, **more):
        return await self.web.post("/token", data={
            "grant_type": "authorization_code", "client_id": client_id, "code": code,
            "redirect_uri": CLAUDE, "code_verifier": VERIFIER, **more,
        })

    async def renew(self, client_id, token):
        return await self.web.post("/token", data={
            "grant_type": "refresh_token", "client_id": client_id, "refresh_token": token,
        })

    async def connect(self):
        """Sign in completely. Returns the app's ID and its tokens."""
        client_id = (await self.register()).json()["client_id"]
        response = await self.swap_code(client_id, await self.get_code(client_id))
        self.assertEqual(response.status_code, 200)
        return client_id, response.json()

    async def works(self, token):
        response = await self.web.post(
            "/mcp", headers={"Authorization": f"Bearer {token}"}
        )
        self.assertIn(response.status_code, (200, 401))
        return response.status_code == 200

    async def test_an_app_can_find_out_how_to_sign_in(self):
        refused = await self.web.post("/mcp")
        self.assertEqual(refused.status_code, 401)
        where = ADDRESS + "/.well-known/oauth-protected-resource/mcp"
        self.assertIn(f'resource_metadata="{where}"', refused.headers["www-authenticate"])
        resource = (await self.web.get(where)).json()
        self.assertEqual(resource["resource"], ADDRESS + "/mcp")
        server = (await self.web.get("/.well-known/oauth-authorization-server")).json()
        self.assertEqual(resource["authorization_servers"], [server["issuer"]])
        self.assertEqual(server["code_challenge_methods_supported"], ["S256"])
        self.assertIn("none", server["token_endpoint_auth_methods_supported"])
        self.assertEqual(server["registration_endpoint"], ADDRESS + "/register")

    async def test_setup_can_recognise_this_server(self):
        """What background.served_address relies on, to tell it from other programs."""
        reply = (await self.web.get("/.well-known/oauth-protected-resource/mcp")).json()
        with mock.patch.object(background.httpx, "get") as get:
            get.return_value.json.return_value = reply
            self.assertEqual(background.served_address(), ADDRESS)
            for other in ({}, [], None, {**reply, "resource_name": "Something else"}):
                with self.subTest(other=other):
                    get.return_value.json.return_value = other
                    self.assertIsNone(background.served_address())

    async def test_signing_in(self):
        client_id = (await self.register()).json()["client_id"]
        page = await self.open_page(client_id)
        self.assertTrue(page.startswith(ADDRESS + "/sign-in?request="))
        html = (await self.web.get(page)).text
        self.assertIn("Claude", html)
        self.assertIn("claude.ai", html)
        response = await self.submit(page)
        back = urlsplit(response.headers["location"])
        self.assertEqual(f"{back.scheme}://{back.netloc}{back.path}", CLAUDE)
        self.assertEqual(parse_qs(back.query)["state"], ["the-state"])
        tokens = await self.swap_code(client_id, parse_qs(back.query)["code"][0])
        self.assertTrue(await self.works(tokens.json()["access_token"]))
        self.assertEqual([a["name"] for a in signin.connected_apps(ADDRESS)], ["Claude"])

    async def test_only_tokens_reach_the_tools_not_the_key(self):
        await self.connect()
        for wrong in (self.key, "", "wrong"):
            with self.subTest(wrong=wrong):
                self.assertFalse(await self.works(wrong))

    async def test_a_wrong_key_connects_nothing(self):
        client_id = (await self.register()).json()["client_id"]
        page = await self.open_page(client_id)
        for wrong in ("", "wrong", "\u00e9", self.key + "x"):
            with self.subTest(wrong=wrong):
                response = await self.submit(page, key=wrong)
                self.assertEqual(response.status_code, 403)
                self.assertNotIn("location", response.headers)
        self.assertFalse(self.file.exists())
        # A typing mistake doesn't mean starting again.
        self.assertEqual((await self.submit(page)).status_code, 303)

    async def test_no_key_means_nobody_gets_in(self):
        _, tokens = await self.connect()
        client_id = (await self.register()).json()["client_id"]
        page = await self.open_page(client_id)
        access.KEY_FILE.unlink()
        self.assertEqual((await self.submit(page, key="")).status_code, 403)
        self.assertFalse(await self.works(tokens["access_token"]))
        self.assertFalse(await self.works("None"))
        self.assertEqual(signin.connected_apps(ADDRESS), [])

    async def test_cancelling(self):
        client_id = (await self.register()).json()["client_id"]
        page = await self.open_page(client_id)
        response = await self.submit(page, key="", action="cancel")
        self.assertIn("error=access_denied", response.headers["location"])
        self.assertNotIn("code=", response.headers["location"])
        self.assertEqual((await self.submit(page)).status_code, 400)

    async def test_the_page_works_once_and_expires(self):
        client_id = (await self.register()).json()["client_id"]
        page = await self.open_page(client_id)
        await self.submit(page)
        self.assertEqual((await self.submit(page)).status_code, 400)
        page = await self.open_page(client_id)
        self.time += signin.PAGE_SECONDS + 1
        self.assertEqual((await self.web.get(page)).status_code, 400)
        self.assertEqual((await self.submit(page)).status_code, 400)
        self.assertEqual((await self.web.get("/sign-in")).status_code, 400)

    async def test_the_page_cant_be_embedded_or_saved(self):
        client_id = (await self.register()).json()["client_id"]
        response = await self.web.get(await self.open_page(client_id))
        self.assertIn("frame-ancestors 'none'",
                      response.headers["content-security-policy"])
        self.assertEqual(response.headers["cache-control"], "no-store")

    async def test_names_cant_add_html_or_pretend_to_be_claude(self):
        local = "http://localhost:3118/callback"
        name = "<script>x</script>\u202e" + "a" * 500
        client_id = (await self.register(local, client_name=name)).json()["client_id"]
        html = (await self.web.get(await self.open_page(client_id, local))).text
        self.assertNotIn("<script>", html)
        self.assertNotIn("\u202e", html)
        self.assertNotIn("a" * 100, html)
        self.assertIn("calling itself", html)
        self.assertIn("an app on this device", html)

    async def test_other_return_addresses_are_refused(self):
        evil = "https://evil.example/callback"
        self.assertEqual((await self.register(evil)).status_code, 400)
        # The good address is kept, but the bad one still can't be used.
        client_id = (await self.register(CLAUDE, evil)).json()["client_id"]
        self.assertEqual(await self.open_page(client_id, evil), "")
        self.assertIn("/sign-in", await self.open_page(client_id))

    async def test_another_servers_address_is_refused(self):
        client_id = (await self.register()).json()["client_id"]
        page = await self.open_page(client_id, resource="https://other.example/mcp")
        self.assertIn("error=invalid_request", page)

    async def test_registering_cant_fill_the_memory_or_disk(self):
        big = await self.register(client_name="a" * (signin.APP_SIZE + 1))
        self.assertEqual(big.status_code, 400)
        first = (await self.register()).json()["client_id"]
        for _ in range(signin.NEW_APPS):
            last = (await self.register()).json()["client_id"]
        self.assertEqual(len(self.server.new_apps), signin.NEW_APPS)
        self.assertEqual(await self.open_page(first), "")
        for _ in range(signin.PAGES + 5):
            await self.open_page(last)
        self.assertEqual(len(self.server.pages), signin.PAGES)
        long = await self.open_page(last, state="a" * (signin.APP_SIZE + 1))
        self.assertIn("error=invalid_request", long)
        self.time += signin.PAGE_SECONDS + 1
        await self.open_page(last)
        self.assertEqual(len(self.server.pages), 1)
        self.assertFalse(self.file.exists())

    async def test_strangers_registering_cant_interrupt_a_sign_in(self):
        async def register_many():
            for _ in range(signin.NEW_APPS):
                await self.register()

        client_id = (await self.register()).json()["client_id"]
        page = await self.open_page(client_id)
        await register_many()
        response = await self.submit(page)
        await register_many()
        code = parse_qs(urlsplit(response.headers["location"]).query)["code"][0]
        self.assertEqual((await self.swap_code(client_id, code)).status_code, 200)

    async def test_any_permissions_can_be_asked_for(self):
        client_id = (await self.register()).json()["client_id"]
        for scope in ("", "offline_access", "read write"):
            with self.subTest(scope=scope):
                self.assertIn("/sign-in", await self.open_page(client_id, scope=scope))

    async def test_a_code_works_once(self):
        client_id = (await self.register()).json()["client_id"]
        code = await self.get_code(client_id)
        self.assertEqual((await self.swap_code(client_id, code)).status_code, 200)
        again = await self.swap_code(client_id, code)
        self.assertEqual(again.json()["error"], "invalid_grant")

    async def test_a_code_needs_the_app_that_asked_for_it(self):
        client_id = (await self.register()).json()["client_id"]
        other_id = (await self.register()).json()["client_id"]
        code = await self.get_code(client_id)
        for app, more in [
            (other_id, {}), (client_id, {"code_verifier": "w" * 64}),
            (client_id, {"redirect_uri": "http://localhost/callback"}),
        ]:
            with self.subTest(more=more):
                response = await self.swap_code(app, code, **more)
                self.assertEqual(response.status_code, 400)
        self.assertFalse(self.file.exists())
        # None of those used it up.
        self.assertEqual((await self.swap_code(client_id, code)).status_code, 200)

    async def test_a_code_expires(self):
        client_id = (await self.register()).json()["client_id"]
        code = await self.get_code(client_id)
        self.time += signin.CODE_SECONDS + 1
        response = await self.swap_code(client_id, code)
        self.assertEqual(response.json()["error"], "invalid_grant")

    async def test_tokens_expire_and_are_renewed(self):
        client_id, first = await self.connect()
        self.time += signin.ACCESS_SECONDS + 1
        self.assertFalse(await self.works(first["access_token"]))
        second = (await self.renew(client_id, first["refresh_token"])).json()
        self.assertTrue(await self.works(second["access_token"]))
        self.assertNotEqual(first["refresh_token"], second["refresh_token"])

    async def test_a_lost_reply_doesnt_disconnect_the_app(self):
        client_id, first = await self.connect()
        lost = (await self.renew(client_id, first["refresh_token"])).json()
        second = (await self.renew(client_id, first["refresh_token"])).json()
        # Either could be the one the app kept.
        for tokens in (lost, second):
            self.assertTrue(await self.works(tokens["access_token"]))
        self.assertEqual(
            (await self.renew(client_id, second["refresh_token"])).status_code, 200
        )

    async def test_a_renewal_token_stops_once_the_next_is_used(self):
        client_id, first = await self.connect()
        second = (await self.renew(client_id, first["refresh_token"])).json()
        await self.renew(client_id, second["refresh_token"])
        response = await self.renew(client_id, first["refresh_token"])
        self.assertEqual(response.json()["error"], "invalid_grant")

    async def test_renewal_needs_the_right_app_and_a_recent_sign_in(self):
        client_id, tokens = await self.connect()
        other_id, _ = await self.connect()
        for app, token in [
            (other_id, tokens["refresh_token"]), (client_id, "wrong"),
            (client_id, tokens["access_token"]),
        ]:
            with self.subTest(token=token):
                response = await self.renew(app, token)
                self.assertEqual(response.json()["error"], "invalid_grant")
        self.assertFalse(await self.works(tokens["refresh_token"]))
        self.time += signin.RENEWAL_SECONDS + 1
        response = await self.renew(client_id, tokens["refresh_token"])
        self.assertEqual(response.json()["error"], "invalid_grant")

    async def test_restarting_keeps_apps_connected(self):
        client_id, tokens = await self.connect()
        await self.start()
        self.assertTrue(await self.works(tokens["access_token"]))
        self.assertEqual(
            (await self.renew(client_id, tokens["refresh_token"])).status_code, 200
        )

    async def test_tokens_only_work_at_the_address_they_were_made_for(self):
        client_id, tokens = await self.connect()
        await self.start("https://new.example.ts.net")
        self.assertFalse(await self.works(tokens["access_token"]))
        response = await self.renew(client_id, tokens["refresh_token"])
        self.assertEqual(response.json()["error"], "invalid_grant")

    async def test_disconnecting_one_app(self):
        client_id, tokens = await self.connect()
        _, kept = await self.connect()
        first = signin.connected_apps(ADDRESS)[0]
        self.assertEqual(first["id"], client_id)
        signin.disconnect(first["id"])
        self.assertFalse(await self.works(tokens["access_token"]))
        self.assertTrue(await self.works(kept["access_token"]))
        response = await self.renew(client_id, tokens["refresh_token"])
        self.assertEqual(response.json()["error"], "invalid_grant")
        self.assertEqual(len(signin.connected_apps(ADDRESS)), 1)
        # The app can come back, but only with the key.
        code = await self.get_code(client_id)
        self.assertEqual((await self.swap_code(client_id, code)).status_code, 200)

    async def test_a_new_key_disconnects_everything(self):
        client_id, tokens = await self.connect()
        code = await self.get_code(client_id)  # Approved, but not finished.
        access.make_key()
        self.assertFalse(await self.works(tokens["access_token"]))
        for response in (
            await self.renew(client_id, tokens["refresh_token"]),
            await self.swap_code(client_id, code),
        ):
            self.assertEqual(response.json()["error"], "invalid_grant")
        self.assertEqual(signin.connected_apps(ADDRESS), [])

    async def test_no_token_or_key_is_saved(self):
        client_id, first = await self.connect()
        second = (await self.renew(client_id, first["refresh_token"])).json()
        saved = self.file.read_text(encoding="utf-8")
        self.assertIn(client_id, json.loads(saved))
        for tokens in (first, second):
            self.assertNotIn(tokens["access_token"], saved)
            self.assertNotIn(tokens["refresh_token"], saved)
        self.assertNotIn(self.key, saved)

    async def test_only_the_expected_pages_are_public(self):
        for path in ("/", "/docs", "/sign-in/x", "/revoke", "/mcp/x"):
            with self.subTest(path=path):
                self.assertEqual((await self.web.get(path)).status_code, 404)


if __name__ == "__main__":
    unittest.main()
