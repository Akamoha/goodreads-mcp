"""Signing in to the serve command with OAuth, so apps never see the secret key.

An app sends the user to a page on this server. The user enters the key there, and the
app gets tokens of its own. The mcp library handles the OAuth messages. This adds the
page, and decides who gets a token and which tokens still work.

Anyone who knows the server's address can reach everything here except the tools, so
nothing is saved, and nobody gets a token, until the right key is entered.
"""
import asyncio
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

from mcp.server.auth.handlers.metadata import MetadataHandler
from mcp.server.auth.middleware.bearer_auth import BearerAuthBackend, RequireAuthMiddleware
from mcp.server.auth.provider import (
    AccessToken, AuthorizationCode, AuthorizeError, RefreshToken, RegistrationError,
    TokenError, construct_redirect_uri,
)
from mcp.server.auth.routes import (
    build_metadata, build_resource_metadata_url, cors_middleware, create_auth_routes,
    create_protected_resource_routes,
)
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.server.transport_security import RequestBodyLimitMiddleware
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route, request_response

from goodreads.access import saved_key
from goodreads.locking import lock_file, unlock_file
from goodreads.parsing import clean
from goodreads.storage import SIGNINS_FILE, SIGNINS_LOCK, read_json

MCP_PATH = "/mcp"
PAGE_PATH = "/sign-in"

PAGE_SECONDS = 10 * 60  # To enter the key.
CODE_SECONDS = 5 * 60  # For the app to swap its code for tokens.
ACCESS_SECONDS = 60 * 60
RENEWAL_SECONDS = 90 * 24 * 60 * 60  # Since the app last renewed.
USED_SECONDS = 10 * 60  # How exact "last used" is. Saves writing on every request.
WRONG_KEY_SECONDS = 1

# Limits on what strangers can make the server remember. The oldest is dropped first.
NEW_APPS = 50
PAGES = 100
APP_SIZE = 10_000
FORM_SIZE = 10_000
# Disconnected apps that are remembered, since some can't register a second time.
OLD_APPS = 20

# The only places a sign-in may be sent. This is the most important check here: without
# it, anyone could send the user a link to their own sign-in page and get the token. It
# can't stop someone starting from their own Claude account, so the page warns of that.
CLAUDE = "https://claude.ai/api/mcp/auth_callback"
CHATGPT = re.compile(
    r"https://chatgpt\.com/"
    r"(connector_platform_oauth_redirect|connector/oauth/[A-Za-z0-9_-]{1,200})"
)
THIS_DEVICE = re.compile(r"http://(localhost|127\.0\.0\.1)(:\d{1,5})?(/[A-Za-z0-9_/-]*)?")


def now():
    return time.time()


def fingerprint(secret):
    """What is saved in place of a key or token. The secret can't be worked out from it."""
    return hashlib.sha256(secret.encode()).hexdigest()


def key_fingerprint():
    key = saved_key()
    return fingerprint(key) if key else None


def is_key(given):
    key = saved_key()
    return bool(key) and hmac.compare_digest(given.strip().encode(), key.encode())


def return_place(uri):
    """The app's name (None if only it says so) and where it is, or None if refused."""
    if uri == CLAUDE:
        return "Claude", "claude.ai"
    if CHATGPT.fullmatch(uri):
        return "ChatGPT", "chatgpt.com"
    if THIS_DEVICE.fullmatch(uri):
        return None, "an app on this device"
    return None


def app_name(client, uri):
    """The app's name, and whether that's only what it calls itself."""
    name = return_place(uri)[0]
    if name:
        return name, False
    given = " ".join(clean(client.client_name or "").split())[:60]
    return given or "unnamed", True


def read_address(text):
    """The server's public address, such as https://pc.example.ts.net, or None."""
    try:
        parts = urlsplit(text.strip())
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme != "https" or not parts.hostname or "@" in parts.netloc
        or parts.query or parts.fragment or parts.path.rstrip("/") not in ("", MCP_PATH)
    ):
        return None
    return f"https://{parts.hostname}" + (f":{port}" if port not in (None, 443) else "")


# The saved apps, by ID. A connected app has "key", the fingerprint of the key that
# approved it, so a new key disconnects every app without anything having to be deleted.

@contextmanager
def saved_apps(change=False):
    """The saved apps. With change, they are saved again afterwards.

    The file is locked meanwhile, because the apps command can run beside the server.
    """
    give_up_at = time.monotonic() + 5
    while (lock := lock_file(SIGNINS_LOCK)) is None:
        if time.monotonic() >= give_up_at:
            raise RuntimeError("The file of connected apps is in use.")
        time.sleep(0.01)
    try:
        apps = read_json(SIGNINS_FILE)
        yield apps
        if change:
            # Swapped in whole, so a crash halfway can't disconnect every app.
            new_file = SIGNINS_FILE.with_suffix(".new")
            new_file.write_text(json.dumps(apps), encoding="utf-8")
            new_file.chmod(0o600)  # Has no real effect on Windows.
            os.replace(new_file, SIGNINS_FILE)
    finally:
        unlock_file(lock)


def is_connected(app, resource):
    key = key_fingerprint()
    return (
        key is not None and app.get("key") == key
        and app["resource"] == resource and app["expires"] > now()
    )


def connected_apps(address):
    """Every connected app, the first to connect first."""
    with saved_apps() as apps:
        return [
            {"id": app_id, **{k: app[k] for k in ("name", "place", "connected", "used")}}
            for app_id, app in sorted(
                apps.items(), key=lambda item: item[1].get("connected", 0)
            )
            if is_connected(app, address + MCP_PATH)
        ]


def disconnect(app_id):
    with saved_apps(change=True) as apps:
        if app_id in apps:
            # Its registration stays, so it can ask to connect again.
            apps[app_id] = {"client": apps[app_id]["client"]}


def forget_old_apps(apps):
    old = [app_id for app_id, app in apps.items() if "key" not in app]
    for app_id in old[:-OLD_APPS]:
        del apps[app_id]


def new_tokens(app):
    """Add new tokens to a connected app, and return them for sending."""
    access, renewal = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    app["access"] = {
        saved: expires for saved, expires in app["access"].items() if expires > now()
    }
    app["access"][fingerprint(access)] = now() + ACCESS_SECONDS
    app["renewals"] = app["renewals"][-4:] + [fingerprint(renewal)]
    app["used"] = now()
    app["expires"] = now() + RENEWAL_SECONDS
    return OAuthToken(
        access_token=access, refresh_token=renewal, expires_in=ACCESS_SECONDS,
        scope=" ".join(app["scopes"]) or None,
    )


class App(OAuthClientInformationFull):
    """A registered app. Permissions mean nothing here, so any it asks for are fine."""

    def validate_scope(self, requested_scope):
        return (requested_scope or "").split()


class SignIn:
    """Answers the library's questions about apps, codes and tokens."""

    def __init__(self, address):
        self.address = address
        self.resource = address + MCP_PATH
        # Only in memory, and forgotten when the server stops.
        self.new_apps = {}  # Registered, but not approved yet.
        self.pages = {}  # Sign-in pages waiting for the key.
        self.codes = {}  # Approved, but not swapped for tokens yet.

    # Registering an app. Anyone can do this, and it gives no access.

    async def get_client(self, client_id):
        if client_id in self.new_apps:
            return self.new_apps[client_id]
        # Kept while signing in, even if strangers' apps have pushed it out of new_apps.
        for client, *_ in [*self.pages.values(), *self.codes.values()]:
            if client.client_id == client_id:
                return client
        with saved_apps() as apps:
            app = apps.get(client_id)
        return App.model_validate(app["client"]) if app else None

    async def register_client(self, client_info):
        uris = [uri for uri in client_info.redirect_uris or [] if return_place(str(uri))]
        if not uris:
            raise RegistrationError(
                "invalid_redirect_uri",
                "Only Claude, ChatGPT and apps on the user's own device can connect.",
            )
        client_info.redirect_uris = uris
        if len(client_info.model_dump_json()) > APP_SIZE:
            raise RegistrationError("invalid_client_metadata", "That's too long.")
        app = App.model_validate(client_info.model_dump())
        self.new_apps[app.client_id] = app
        while len(self.new_apps) > NEW_APPS:
            del self.new_apps[next(iter(self.new_apps))]

    # Asking the user.

    async def authorize(self, client, params):
        # Some apps leave it out. The tokens are for this server either way.
        if params.resource and params.resource.rstrip("/").lower() != self.resource:
            raise AuthorizeError("invalid_request", "That's another server's address.")
        if len(params.model_dump_json()) > APP_SIZE:
            raise AuthorizeError("invalid_request", "That's too long.")
        self.pages = {old: kept for old, kept in self.pages.items() if kept[2] > now()}
        page = secrets.token_urlsafe(32)
        self.pages[page] = client, params, now() + PAGE_SECONDS
        while len(self.pages) > PAGES:
            del self.pages[next(iter(self.pages))]
        return f"{self.address}{PAGE_PATH}?request={page}"

    async def show_page(self, request):
        form = request.query_params if request.method == "GET" else await request.form()
        page = str(form.get("request", ""))
        client, params, expires = self.pages.get(page, (None, None, 0))
        if expires <= now():
            self.pages.pop(page, None)
            return html_page(
                "<h1>This page has expired</h1>"
                "<p>Go back to the app and connect again.</p>", 400
            )
        uri = str(params.redirect_uri)
        if request.method == "GET":
            return key_page(page, client, uri)
        if form.get("action") == "cancel":
            del self.pages[page]
            return RedirectResponse(
                construct_redirect_uri(uri, error="access_denied", state=params.state),
                status_code=303, headers=PAGE_HEADERS,
            )
        if not is_key(str(form.get("key", ""))):
            await asyncio.sleep(WRONG_KEY_SECONDS)
            return key_page(page, client, uri, wrong=True)
        del self.pages[page]
        code = secrets.token_urlsafe(32)
        self.codes = {
            old: kept for old, kept in self.codes.items() if kept[1].expires_at > now()
        }
        self.codes[code] = client, AuthorizationCode(
            code=code, client_id=client.client_id, scopes=params.scopes or [],
            expires_at=now() + CODE_SECONDS, code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri, resource=self.resource,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
        ), key_fingerprint()
        return RedirectResponse(
            construct_redirect_uri(uri, code=code, state=params.state),
            status_code=303, headers=PAGE_HEADERS,
        )

    # Swapping the code for tokens. The library checks that it's the same app.

    async def load_authorization_code(self, client, authorization_code):
        _, code, _ = self.codes.get(authorization_code, (None, None, None))
        if code and code.client_id == client.client_id and code.expires_at > now():
            return code
        return None

    async def exchange_authorization_code(self, client, authorization_code):
        _, _, key = self.codes.pop(authorization_code.code, (None, None, None))
        if key is None or key != key_fingerprint():
            raise TokenError("invalid_grant", "The code was used, or the key has changed.")
        uri = str(authorization_code.redirect_uri)
        app = {
            "client": client.model_dump(mode="json", exclude_none=True),
            "name": app_name(client, uri)[0], "place": return_place(uri)[1],
            "key": key, "resource": self.resource, "scopes": authorization_code.scopes,
            "connected": now(), "access": {}, "renewals": [], "previous": None,
        }
        tokens = new_tokens(app)
        with saved_apps(change=True) as apps:
            apps[client.client_id] = app
            forget_old_apps(apps)
        self.new_apps.pop(client.client_id, None)
        return tokens

    # Renewing. The last token works until one that replaced it is used, because its
    # reply may never have arrived.

    async def load_refresh_token(self, client, refresh_token):
        with saved_apps() as apps:
            app = apps.get(client.client_id, {})
        saved = fingerprint(refresh_token)
        if not is_connected(app, self.resource) or (
            saved not in app["renewals"] and saved != app["previous"]
        ):
            return None
        return RefreshToken(
            token=refresh_token, client_id=client.client_id, scopes=app["scopes"],
            expires_at=int(app["expires"]), resource=self.resource,
        )

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        saved = fingerprint(refresh_token.token)
        with saved_apps(change=True) as apps:
            app = apps.get(client.client_id, {})
            # Checked again, as the user may have just disconnected it.
            if is_connected(app, self.resource):
                if saved in app["renewals"]:
                    app["previous"], app["renewals"] = saved, []
                if saved == app["previous"]:
                    return new_tokens(app)
        raise TokenError("invalid_grant", "Connect again.")

    # Using the tools.

    async def verify_token(self, token):
        # The key itself also works, for apps set up with it as a header.
        if is_key(token):
            return AccessToken(
                token=token, client_id="key", scopes=[], resource=self.resource
            )
        saved = fingerprint(token)
        with saved_apps() as apps:
            for app_id, app in apps.items():
                expires = app.get("access", {}).get(saved, 0)
                if expires > now() and is_connected(app, self.resource):
                    break
            else:
                return None
        if app["used"] < now() - USED_SECONDS:
            with saved_apps(change=True) as apps:
                if "used" in apps.get(app_id, {}):
                    apps[app_id]["used"] = now()
        return AccessToken(
            token=token, client_id=app_id, scopes=app["scopes"],
            expires_at=int(expires), resource=app["resource"],
        )


PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    # No scripts, and the page can't be shown inside another site. It doesn't limit where
    # the form leads, because browsers would then block going back to the app.
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
        "frame-ancestors 'none'"
    ),
}

STYLE = """
:root { color-scheme: light dark; }
body { font: 1rem/1.5 system-ui, sans-serif; max-width: 26rem; margin: 10vh auto;
       padding: 0 1.25rem; overflow-wrap: anywhere; }
h1 { font-size: 1.4rem; line-height: 1.3; }
label { display: block; font-weight: 600; margin-top: 1.5rem; }
input { font: inherit; width: 100%; box-sizing: border-box; padding: .6rem;
        margin: .35rem 0 1rem; }
button { font: inherit; padding: .6rem 1.2rem; margin-right: .5rem; }
.wrong { color: #c62828; font-weight: 600; }
@media (prefers-color-scheme: dark) { .wrong { color: #ff8a80; } }
"""


def html_page(body, status=200):
    return HTMLResponse(
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>Connect to Goodreads</title><style>{STYLE}</style></head>"
        f"<body><main>{body}</main></body></html>",
        status_code=status, headers=PAGE_HEADERS,
    )


def key_page(page, client, uri, wrong=False):
    name, only_says_so = app_name(client, uri)
    name = f"<strong>{html.escape(name)}</strong>"
    who = f"An app calling itself {name}" if only_says_so else name
    error = '<p class="wrong" role="alert">That key is wrong. Try again.</p>'
    return html_page(
        "<h1>Connect to your Goodreads account?</h1>"
        f"<p>{who} wants to read and change your Goodreads books. You'll be sent back "
        f"to <strong>{html.escape(return_place(uri)[1])}</strong>.</p>"
        "<p><strong>Did someone send you this link? Cancel.</strong> They could get "
        "access to your account. Only continue if you just started this yourself.</p>"
        f'<form method="post" action="{PAGE_PATH}">'
        f'<input type="hidden" name="request" value="{html.escape(page)}">'
        '<label for="key">Secret key</label>'
        '<input id="key" name="key" type="password" autocomplete="current-password" '
        "required autofocus>"
        f"{error if wrong else ''}"
        '<button name="action" value="connect">Connect</button>'
        '<button name="action" value="cancel" formnovalidate>Cancel</button></form>'
        "<p><small>To see the key, run <code>python server.py key</code> on the computer "
        "that runs this server.</small></p>",
        403 if wrong else 200,
    )


def web_app(tools, sign_in, lifespan=None):
    """The whole web app: signing in, and the tools for those who have."""
    issuer = AnyHttpUrl(sign_in.address)
    resource = AnyHttpUrl(sign_in.resource)
    registration = ClientRegistrationOptions(enabled=True)
    # The library accepts apps with no password of their own, but doesn't say so. It does
    # offer client_secret_basic, but refuses apps that use it in the standard way.
    metadata = build_metadata(issuer, None, registration, RevocationOptions())
    metadata.token_endpoint_auth_methods_supported = ["none", "client_secret_post"]
    methods = ["GET", "OPTIONS"]
    return Starlette(
        routes=[
            # Comes before the library's own version, so this is the one that's used.
            Route(
                "/.well-known/oauth-authorization-server",
                cors_middleware(MetadataHandler(metadata).handle, methods),
                methods=methods,
            ),
            *create_auth_routes(
                sign_in, issuer, client_registration_options=registration
            ),
            *create_protected_resource_routes(
                resource, [issuer], resource_name="Goodreads"
            ),
            Route(
                PAGE_PATH,
                RequestBodyLimitMiddleware(
                    request_response(sign_in.show_page), FORM_SIZE
                ),
                methods=["GET", "POST"],
            ),
            Route(
                MCP_PATH,
                RequireAuthMiddleware(tools, [], build_resource_metadata_url(resource)),
            ),
        ],
        middleware=[Middleware(
            AuthenticationMiddleware,
            backend=BearerAuthBackend(sign_in, resource_server_url=resource),
        )],
        lifespan=lifespan,
    )
