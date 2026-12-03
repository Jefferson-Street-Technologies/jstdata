"""``jst login`` through the browser (OAuth 2.1 authorization code + PKCE).

The website is the authorization server. The CLI:

1. reads ``{site}/.well-known/oauth-authorization-server``,
2. registers itself as a public client (dynamic client registration),
3. listens on ``http://127.0.0.1:{free port}/callback``,
4. opens the authorize page with a PKCE challenge and a random ``state``,
5. trades the returned code for a short-lived access token, and
6. trades that token for a dedicated API key at ``{site}/api/cli/key``.

Only the API key is kept; the website revokes the OAuth grant itself once
the key is issued. Nothing here logs a code, token or key.
"""

from __future__ import annotations

import base64
import hashlib
import html
import os
import secrets
import socket
import string
import sys
import threading
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable, Mapping, Optional
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlparse

import requests

LOGIN_TIMEOUT_S = 300
HTTP_TIMEOUT_S = 30
CLIENT_NAME = "jst CLI"
REGISTERED_REDIRECT_URI = "http://127.0.0.1/callback"
CALLBACK_PATH = "/callback"
SCOPE = "jstdata cli"
KEY_NAME_MAX = 60

_VERIFIER_ALPHABET = string.ascii_letters + string.digits + "-._~"


class BrowserLoginError(Exception):
    """Browser sign-in failed; the message is meant for the user."""


class LoginTimeout(BrowserLoginError):
    """Nobody finished signing in within the time limit."""


@dataclass(frozen=True)
class LoginResult:
    api_key: str
    name: Optional[str]
    email: Optional[str]

    def __repr__(self) -> str:  # never show the key
        return f"LoginResult(name={self.name!r}, email={self.email!r})"


@dataclass(frozen=True)
class ServerMetadata:
    issuer: Optional[str]
    authorization_endpoint: str
    token_endpoint: str
    registration_endpoint: str


# --- PKCE / state -----------------------------------------------------------


def make_code_verifier(length: int = 64) -> str:
    """A random PKCE verifier (RFC 7636: 43-128 unreserved characters)."""
    return "".join(secrets.choice(_VERIFIER_ALPHABET) for _ in range(length))


def code_challenge(verifier: str) -> str:
    """S256 challenge: base64url(sha256(verifier)) without padding."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def make_state() -> str:
    """256 random bits, URL-safe."""
    return secrets.token_urlsafe(32)


# --- HTTP steps -------------------------------------------------------------


def _unreachable(url: str, exc: requests.RequestException) -> BrowserLoginError:
    if isinstance(exc, requests.Timeout):
        return BrowserLoginError(f"{url} took too long to answer. Try again.")
    return BrowserLoginError(
        f"Couldn't reach {url}. Check your connection, or that the site is "
        "running if it's a local address."
    )


def _json(response: requests.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _oauth_error(response: requests.Response) -> str:
    body = _json(response)
    if isinstance(body, dict):
        desc = body.get("error_description")
        err = body.get("error")
        if isinstance(desc, str) and desc:
            return desc
        if isinstance(err, str) and err:
            return err
    return f"{response.status_code} {response.reason}"


def discover(site_url: str, *, session: Any = requests) -> ServerMetadata:
    """Read the website's OAuth authorization server metadata."""
    url = f"{site_url}/.well-known/oauth-authorization-server"
    try:
        response = session.get(url, timeout=HTTP_TIMEOUT_S)
    except requests.RequestException as exc:
        raise _unreachable(site_url, exc) from exc
    body = _json(response) if response.status_code == 200 else None
    if not isinstance(body, dict):
        raise BrowserLoginError(
            f"{site_url} doesn't support signing in from the CLI "
            f"({response.status_code} from {url}). Use `jst login --paste` "
            "with a key from the website instead."
        )
    endpoints = {}
    for key in ("authorization_endpoint", "token_endpoint", "registration_endpoint"):
        value = body.get(key)
        if not isinstance(value, str) or not value:
            raise BrowserLoginError(
                f"{site_url}'s sign-in settings are missing {key}. "
                "Use `jst login --paste` instead."
            )
        endpoints[key] = urljoin(f"{site_url}/", value)
    issuer = body.get("issuer")
    return ServerMetadata(
        issuer=issuer if isinstance(issuer, str) and issuer else None,
        **endpoints,
    )


def register_client(registration_endpoint: str, *, session: Any = requests) -> str:
    """Dynamic client registration as a public loopback client."""
    payload = {
        "client_name": CLIENT_NAME,
        "redirect_uris": [REGISTERED_REDIRECT_URI],
        "grant_types": ["authorization_code"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    try:
        response = session.post(
            registration_endpoint, json=payload, timeout=HTTP_TIMEOUT_S
        )
    except requests.RequestException as exc:
        raise _unreachable(registration_endpoint, exc) from exc
    body = _json(response)
    if response.status_code not in (200, 201) or not isinstance(body, dict):
        raise BrowserLoginError(
            f"The website refused to register the CLI: {_oauth_error(response)}"
        )
    client_id = body.get("client_id")
    if not isinstance(client_id, str) or not client_id:
        raise BrowserLoginError("The website registered the CLI without a client_id.")
    return client_id


def build_authorize_url(
    authorization_endpoint: str,
    *,
    client_id: str,
    redirect_uri: str,
    challenge: str,
    state: str,
) -> str:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "scope": SCOPE,
    }
    sep = "&" if urlparse(authorization_endpoint).query else "?"
    # quote_via keeps the space in the scope as %20, not "+".
    return f"{authorization_endpoint}{sep}{urlencode(params, quote_via=quote)}"


def exchange_code(
    token_endpoint: str,
    *,
    code: str,
    redirect_uri: str,
    client_id: str,
    verifier: str,
    session: Any = requests,
) -> str:
    """Trade the authorization code for an access token."""
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "code_verifier": verifier,
    }
    try:
        response = session.post(token_endpoint, data=data, timeout=HTTP_TIMEOUT_S)
    except requests.RequestException as exc:
        raise _unreachable(token_endpoint, exc) from exc
    body = _json(response)
    if response.status_code != 200 or not isinstance(body, dict):
        raise BrowserLoginError(f"Couldn't finish signing in: {_oauth_error(response)}")
    token = body.get("access_token")
    if not isinstance(token, str) or not token:
        raise BrowserLoginError("The website answered without an access token.")
    return token


def default_key_name(hostname: Optional[str] = None) -> str:
    host = (hostname if hostname is not None else socket.gethostname()).strip()
    name = f"{CLIENT_NAME} – {host}" if host else CLIENT_NAME
    return name[:KEY_NAME_MAX].rstrip()


def create_api_key(
    site_url: str,
    access_token: str,
    *,
    name: str,
    session: Any = requests,
) -> LoginResult:
    """Ask the website for a dedicated API key for this machine."""
    url = f"{site_url}/api/cli/key"
    try:
        response = session.post(
            url,
            json={"name": name},
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=HTTP_TIMEOUT_S,
        )
    except requests.RequestException as exc:
        raise _unreachable(site_url, exc) from exc
    body = _json(response)
    if response.status_code != 200 or not isinstance(body, dict):
        detail = (
            body["error"]
            if isinstance(body, dict) and isinstance(body.get("error"), str)
            else f"{response.status_code} {response.reason}"
        )
        raise BrowserLoginError(f"Couldn't create an API key: {detail}")
    api_key = body.get("api_key")
    if not isinstance(api_key, str) or not api_key:
        raise BrowserLoginError("The website answered without an API key.")
    email = body.get("email")
    key_name = body.get("name")
    return LoginResult(
        api_key=api_key,
        name=key_name if isinstance(key_name, str) else None,
        email=email if isinstance(email, str) else None,
    )


# --- Loopback callback ------------------------------------------------------


def parse_callback(
    query: Mapping[str, Any],
    *,
    expected_state: str,
    expected_issuer: Optional[str],
) -> str:
    """The authorization code from callback query params, or raise.

    ``query`` values may be strings or lists (``parse_qs`` output).
    """

    def first(key: str) -> Optional[str]:
        value = query.get(key)
        if isinstance(value, (list, tuple)):
            value = value[0] if value else None
        return value if isinstance(value, str) else None

    state = first("state")
    if not state or not secrets.compare_digest(state, expected_state):
        raise BrowserLoginError(
            "The sign-in response didn't match this login attempt (state "
            "mismatch). Run `jst login` again."
        )
    iss = first("iss")
    if iss is not None and expected_issuer and iss != expected_issuer:
        raise BrowserLoginError(
            f"The sign-in response came from {iss!r}, not {expected_issuer!r}. "
            "Run `jst login` again."
        )
    error = first("error")
    if error:
        if error == "access_denied":
            raise BrowserLoginError("Sign-in was cancelled in the browser.")
        desc = first("error_description")
        raise BrowserLoginError(
            f"Sign-in failed: {desc} ({error})" if desc else f"Sign-in failed: {error}"
        )
    code = first("code")
    if not code:
        raise BrowserLoginError("The sign-in response had no authorization code.")
    return code


_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>jst – {title}</title>
<style>
body{{margin:0;min-height:100vh;display:flex;align-items:center;
justify-content:center;background:#0a0a0f;color:#e8e8ec;
font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}}
main{{max-width:28rem;padding:2rem;text-align:center}}
h1{{font-size:1.25rem;margin:0 0 .75rem;color:{color}}}
p{{margin:0;color:#a0a0ab;line-height:1.5}}
</style></head>
<body><main><h1>{title}</h1><p>{message}</p></main></body></html>
"""


def render_page(ok: bool, message: str) -> bytes:
    title = "You're signed in to jst." if ok else "Sign-in didn't finish."
    return _PAGE.format(
        title=html.escape(title),
        message=html.escape(message),
        color="#4ade80" if ok else "#f87171",
    ).encode("utf-8")


class CallbackServer:
    """One-shot HTTP listener on 127.0.0.1 for the OAuth redirect."""

    def __init__(self, *, expected_state: str, expected_issuer: Optional[str]):
        self.expected_state = expected_state
        self.expected_issuer = expected_issuer
        self.code: Optional[str] = None
        self.error: Optional[BrowserLoginError] = None
        self._done = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._httpd = HTTPServer(("127.0.0.1", 0), self._handler_class())

    @property
    def port(self) -> int:
        return self._httpd.server_address[1]

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.port}{CALLBACK_PATH}"

    def _handler_class(self) -> type:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 (stdlib name)
                parsed = urlparse(self.path)
                if parsed.path != CALLBACK_PATH or owner._done.is_set():
                    self._send(404, b"Not found", "text/plain; charset=utf-8")
                    return
                try:
                    owner.code = parse_callback(
                        parse_qs(parsed.query),
                        expected_state=owner.expected_state,
                        expected_issuer=owner.expected_issuer,
                    )
                    body = render_page(True, "You can close this tab.")
                except BrowserLoginError as exc:
                    owner.error = exc
                    body = render_page(
                        False,
                        f"{exc} You can close this tab and return to the terminal.",
                    )
                self._send(200, body, "text/html; charset=utf-8")
                owner._done.set()

            def _send(self, status: int, body: bytes, ctype: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                # The request line carries the authorization code: stay quiet.
                return

        return Handler

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.1},
            daemon=True,
        )
        self._thread.start()

    def wait(self, timeout: float) -> str:
        """Block until the callback arrives; returns the authorization code."""
        # Short waits keep Ctrl-C responsive on every platform.
        remaining = timeout
        while remaining > 0 and not self._done.is_set():
            step = min(0.25, remaining)
            self._done.wait(step)
            remaining -= step
        if not self._done.is_set():
            minutes = int(timeout // 60)
            span = f"{minutes} minutes" if minutes >= 2 else f"{int(timeout)} seconds"
            raise LoginTimeout(
                f"Timed out after {span} waiting for you to finish signing in "
                "in the browser. Run `jst login` again."
            )
        if self.error is not None:
            raise self.error
        assert self.code is not None
        return self.code

    def close(self) -> None:
        if self._thread is not None:
            self._httpd.shutdown()
            self._thread.join(timeout=5)
        self._httpd.server_close()

    def __enter__(self) -> "CallbackServer":
        self.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


# --- Browser ----------------------------------------------------------------


def can_open_browser() -> bool:
    """False on headless Linux/SSH sessions, where webbrowser may hijack the TTY."""
    if sys.platform.startswith("linux"):
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return False
    return True


def _open_browser(url: str) -> bool:
    if not can_open_browser():
        return False
    try:
        return bool(webbrowser.open(url))
    except Exception:
        return False


# --- Flow -------------------------------------------------------------------


def run_browser_login(
    site_url: str,
    *,
    open_browser: bool = True,
    timeout: float = LOGIN_TIMEOUT_S,
    echo: Callable[[str], None] = print,
    opener: Callable[[str], bool] = _open_browser,
    session: Any = requests,
    key_name: Optional[str] = None,
) -> LoginResult:
    """Run the whole browser sign-in and return the issued API key."""
    meta = discover(site_url, session=session)
    client_id = register_client(meta.registration_endpoint, session=session)

    verifier = make_code_verifier()
    state = make_state()
    with CallbackServer(expected_state=state, expected_issuer=meta.issuer) as server:
        redirect_uri = server.redirect_uri
        url = build_authorize_url(
            meta.authorization_endpoint,
            client_id=client_id,
            redirect_uri=redirect_uri,
            challenge=code_challenge(verifier),
            state=state,
        )
        opened = open_browser and opener(url)
        if opened:
            echo("Opened your browser to sign in to Jefferson Street.")
            echo("If it didn't open, go to this address:")
        else:
            echo("Open this address in a browser to sign in to Jefferson Street:")
        echo("")
        echo(f"  {url}")
        echo("")
        echo("Waiting for you to finish in the browser (Ctrl-C to cancel)...")
        code = server.wait(timeout)

    access_token = exchange_code(
        meta.token_endpoint,
        code=code,
        redirect_uri=redirect_uri,
        client_id=client_id,
        verifier=verifier,
        session=session,
    )
    return create_api_key(
        site_url,
        access_token,
        name=key_name or default_key_name(),
        session=session,
    )
