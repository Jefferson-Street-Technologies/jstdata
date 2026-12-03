"""`jst login` through the browser (JEF-207) against a fake website."""

import json
import re
import threading
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from click.testing import CliRunner

from jstdata.auth import browser_login as bl
from jstdata.auth.browser_login import (
    BrowserLoginError,
    CallbackServer,
    LoginResult,
    LoginTimeout,
    build_authorize_url,
    code_challenge,
    create_api_key,
    default_key_name,
    discover,
    exchange_code,
    make_code_verifier,
    make_state,
    parse_callback,
    register_client,
    run_browser_login,
)
from jstdata.cli import cli
from jstdata.client import JSTDataClient

SITE = "https://site.test"
API = "https://api.test"
META = {
    "issuer": SITE,
    "authorization_endpoint": f"{SITE}/oauth/authorize",
    "token_endpoint": f"{SITE}/api/oauth/token",
    "registration_endpoint": f"{SITE}/api/oauth/register",
}
KEY = "jst_live_abcdefghijklmnop"


# --- PKCE / state -----------------------------------------------------------


def test_code_challenge_matches_rfc7636_example():
    # RFC 7636 Appendix B.
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert code_challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_code_verifier_and_challenge_shape():
    verifier = make_code_verifier()
    assert len(verifier) == 64
    assert re.fullmatch(r"[A-Za-z0-9\-._~]{64}", verifier)
    challenge = code_challenge(verifier)
    assert len(challenge) == 43
    assert "=" not in challenge and "+" not in challenge and "/" not in challenge
    assert make_code_verifier() != verifier


def test_state_has_at_least_128_bits():
    state = make_state()
    assert len(state) >= 22  # 128 bits in base64url
    assert make_state() != state


def test_authorize_url_params():
    url = build_authorize_url(
        META["authorization_endpoint"],
        client_id="cid",
        redirect_uri="http://127.0.0.1:5555/callback",
        challenge="c" * 43,
        state="s123",
    )
    parsed = urlparse(url)
    assert (
        f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        == META["authorization_endpoint"]
    )
    assert "scope=jstdata%20cli" in parsed.query
    q = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    assert q == {
        "response_type": "code",
        "client_id": "cid",
        "redirect_uri": "http://127.0.0.1:5555/callback",
        "code_challenge": "c" * 43,
        "code_challenge_method": "S256",
        "state": "s123",
        "scope": "jstdata cli",
    }


def test_default_key_name_trims_hostname():
    assert default_key_name("laptop") == "jst CLI – laptop"
    assert default_key_name("") == "jst CLI"
    assert len(default_key_name("h" * 200)) <= 60


# --- Callback parsing -------------------------------------------------------


def test_parse_callback_success():
    code = parse_callback(
        {"code": ["abc"], "state": ["st"], "iss": [SITE]},
        expected_state="st",
        expected_issuer=SITE,
    )
    assert code == "abc"


def test_parse_callback_without_iss_is_fine():
    assert (
        parse_callback(
            {"code": "abc", "state": "st"}, expected_state="st", expected_issuer=SITE
        )
        == "abc"
    )


def test_parse_callback_state_mismatch():
    with pytest.raises(BrowserLoginError, match="state mismatch"):
        parse_callback(
            {"code": "abc", "state": "other"}, expected_state="st", expected_issuer=SITE
        )
    with pytest.raises(BrowserLoginError, match="state mismatch"):
        parse_callback({"code": "abc"}, expected_state="st", expected_issuer=SITE)


def test_parse_callback_issuer_mismatch():
    with pytest.raises(BrowserLoginError, match="evil.test"):
        parse_callback(
            {"code": "abc", "state": "st", "iss": "https://evil.test"},
            expected_state="st",
            expected_issuer=SITE,
        )


def test_parse_callback_access_denied():
    with pytest.raises(BrowserLoginError, match="cancelled"):
        parse_callback(
            {"error": "access_denied", "state": "st"},
            expected_state="st",
            expected_issuer=SITE,
        )


def test_parse_callback_other_error_includes_description():
    with pytest.raises(BrowserLoginError, match="Bad scope.*invalid_scope"):
        parse_callback(
            {"error": "invalid_scope", "error_description": "Bad scope", "state": "st"},
            expected_state="st",
            expected_issuer=SITE,
        )


def test_parse_callback_error_with_wrong_state_reports_state():
    with pytest.raises(BrowserLoginError, match="state mismatch"):
        parse_callback(
            {"error": "access_denied", "state": "nope"},
            expected_state="st",
            expected_issuer=SITE,
        )


# --- Loopback server --------------------------------------------------------


def _get(url):
    """A browser stand-in that bypasses requests (and requests_mock)."""
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def test_callback_server_ignores_unrelated_requests_then_succeeds():
    with CallbackServer(expected_state="st", expected_issuer=SITE) as server:
        assert server.redirect_uri == f"http://127.0.0.1:{server.port}/callback"
        status, _ = _get(f"http://127.0.0.1:{server.port}/favicon.ico")
        assert status == 404
        status, body = _get(
            f"{server.redirect_uri}?{urlencode({'code': 'abc', 'state': 'st', 'iss': SITE})}"
        )
        assert status == 200
        assert "You&#x27;re signed in to jst." in body
        assert "You can close this tab." in body
        assert server.wait(5) == "abc"


def test_callback_server_reports_error_to_browser_and_caller():
    with CallbackServer(expected_state="st", expected_issuer=SITE) as server:
        status, body = _get(
            f"{server.redirect_uri}?{urlencode({'error': 'access_denied', 'state': 'st'})}"
        )
        assert status == 200
        assert "cancelled" in body
        with pytest.raises(BrowserLoginError, match="cancelled"):
            server.wait(5)


def test_callback_server_escapes_error_text():
    with CallbackServer(expected_state="st", expected_issuer=SITE) as server:
        _, body = _get(
            f"{server.redirect_uri}?"
            + urlencode({"error": "x", "error_description": "<script>", "state": "st"})
        )
        assert "<script>" not in body
        assert "&lt;script&gt;" in body


def test_callback_server_times_out():
    with CallbackServer(expected_state="st", expected_issuer=None) as server:
        with pytest.raises(LoginTimeout, match="Timed out"):
            server.wait(0.3)


# --- HTTP steps -------------------------------------------------------------


def test_discover(requests_mock):
    requests_mock.get(f"{SITE}/.well-known/oauth-authorization-server", json=META)
    meta = discover(SITE)
    assert meta.issuer == SITE
    assert meta.registration_endpoint == META["registration_endpoint"]


def test_discover_not_supported(requests_mock):
    requests_mock.get(f"{SITE}/.well-known/oauth-authorization-server", status_code=404)
    with pytest.raises(BrowserLoginError, match="--paste"):
        discover(SITE)


def test_discover_unreachable(requests_mock):
    import requests

    requests_mock.get(
        f"{SITE}/.well-known/oauth-authorization-server",
        exc=requests.ConnectionError,
    )
    with pytest.raises(BrowserLoginError, match="Couldn't reach"):
        discover(SITE)


def test_register_client_payload(requests_mock):
    m = requests_mock.post(
        META["registration_endpoint"], status_code=201, json={"client_id": "cid"}
    )
    assert register_client(META["registration_endpoint"]) == "cid"
    assert m.last_request.json() == {
        "client_name": "jst CLI",
        "redirect_uris": ["http://127.0.0.1/callback"],
        "grant_types": ["authorization_code"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }


def test_register_client_refused(requests_mock):
    requests_mock.post(
        META["registration_endpoint"],
        status_code=400,
        json={"error": "invalid_redirect_uri", "error_description": "nope"},
    )
    with pytest.raises(BrowserLoginError, match="refused.*nope"):
        register_client(META["registration_endpoint"])


def test_exchange_code_form_body(requests_mock):
    m = requests_mock.post(
        META["token_endpoint"],
        json={
            "access_token": "at",
            "token_type": "Bearer",
            "expires_in": 600,
            "refresh_token": "rt",
            "scope": "jstdata cli",
        },
    )
    token = exchange_code(
        META["token_endpoint"],
        code="abc",
        redirect_uri="http://127.0.0.1:5555/callback",
        client_id="cid",
        verifier="v" * 64,
    )
    assert token == "at"
    assert m.last_request.headers["Content-Type"].startswith(
        "application/x-www-form-urlencoded"
    )
    assert {k: v[0] for k, v in parse_qs(m.last_request.text).items()} == {
        "grant_type": "authorization_code",
        "code": "abc",
        "redirect_uri": "http://127.0.0.1:5555/callback",
        "client_id": "cid",
        "code_verifier": "v" * 64,
    }


def test_exchange_code_error(requests_mock):
    requests_mock.post(
        META["token_endpoint"],
        status_code=400,
        json={"error": "invalid_grant", "error_description": "PKCE check failed"},
    )
    with pytest.raises(BrowserLoginError, match="PKCE check failed"):
        exchange_code(
            META["token_endpoint"],
            code="a",
            redirect_uri="r",
            client_id="c",
            verifier="v",
        )


def test_create_api_key(requests_mock):
    m = requests_mock.post(
        f"{SITE}/api/cli/key",
        json={"api_key": KEY, "name": "jst CLI – box", "email": "a@b.test"},
    )
    result = create_api_key(SITE, "at", name="jst CLI – box")
    assert result == LoginResult(api_key=KEY, name="jst CLI – box", email="a@b.test")
    assert KEY not in repr(result)
    assert m.last_request.headers["Authorization"] == "Bearer at"
    assert m.last_request.json() == {"name": "jst CLI – box"}


def test_create_api_key_error(requests_mock):
    requests_mock.post(
        f"{SITE}/api/cli/key", status_code=403, json={"error": "Token expired"}
    )
    with pytest.raises(
        BrowserLoginError, match="Couldn't create an API key: Token expired"
    ):
        create_api_key(SITE, "at", name="n")


# --- Whole flow -------------------------------------------------------------


def _fake_website(requests_mock, *, callback_params=None):
    """Mock the website's endpoints; the returned opener plays the browser."""
    requests_mock.get(f"{SITE}/.well-known/oauth-authorization-server", json=META)
    requests_mock.post(
        META["registration_endpoint"], status_code=201, json={"client_id": "cid"}
    )
    token = requests_mock.post(
        META["token_endpoint"],
        json={
            "access_token": "at",
            "token_type": "Bearer",
            "expires_in": 600,
            "refresh_token": "rt",
            "scope": "jstdata cli",
        },
    )
    key = requests_mock.post(
        f"{SITE}/api/cli/key",
        json={"api_key": KEY, "name": "jst CLI – box", "email": "a@b.test"},
    )
    seen = {}

    def opener(url):
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        seen.update(q)
        params = (
            callback_params(q)
            if callback_params
            else {
                "code": "the-code",
                "state": q["state"],
                "iss": SITE,
            }
        )

        def browse():
            _get(q["redirect_uri"].replace("/callback", "/favicon.ico"))
            seen["page"] = _get(f"{q['redirect_uri']}?{urlencode(params)}")[1]

        threading.Thread(target=browse, daemon=True).start()
        return True

    return opener, seen, token, key


def test_full_flow(requests_mock):
    opener, seen, token, key = _fake_website(requests_mock)
    lines = []
    result = run_browser_login(
        SITE, echo=lines.append, opener=opener, timeout=10, key_name="jst CLI – box"
    )
    assert result.api_key == KEY and result.email == "a@b.test"
    assert seen["code_challenge_method"] == "S256"
    assert seen["redirect_uri"].startswith("http://127.0.0.1:")
    assert "signed in" in seen["page"]
    form = {k: v[0] for k, v in parse_qs(token.last_request.text).items()}
    assert form["code"] == "the-code"
    assert form["redirect_uri"] == seen["redirect_uri"]
    assert code_challenge(form["code_verifier"]) == seen["code_challenge"]
    assert key.last_request.headers["Authorization"] == "Bearer at"
    assert any("Opened your browser" in line for line in lines)
    assert not any(KEY in line or "the-code" in line for line in lines)


def test_full_flow_no_browser_prints_url(requests_mock):
    opener, seen, _, _ = _fake_website(requests_mock)
    lines = []
    calls = []

    def capture_url(line):
        lines.append(line)
        if "/oauth/authorize?" in line:
            calls.append(line.strip())
            opener(line.strip())  # the user pastes the URL into a browser

    result = run_browser_login(
        SITE,
        open_browser=False,
        echo=capture_url,
        opener=lambda url: pytest.fail("must not open a browser"),
        timeout=10,
    )
    assert result.api_key == KEY
    assert calls and "Open this address" in lines[0]


def test_full_flow_falls_back_when_browser_fails(requests_mock):
    opener, _, _, _ = _fake_website(requests_mock)
    lines = []

    def echo(line):
        lines.append(line)
        if "/oauth/authorize?" in line:
            opener(line.strip())

    run_browser_login(SITE, echo=echo, opener=lambda url: False, timeout=10)
    assert "Open this address" in lines[0]


def test_full_flow_user_cancels(requests_mock):
    opener, _, token, _ = _fake_website(
        requests_mock,
        callback_params=lambda q: {"error": "access_denied", "state": q["state"]},
    )
    with pytest.raises(BrowserLoginError, match="cancelled"):
        run_browser_login(SITE, echo=lambda _: None, opener=opener, timeout=10)
    assert not token.called


def test_full_flow_state_mismatch(requests_mock):
    opener, _, token, _ = _fake_website(
        requests_mock,
        callback_params=lambda q: {"code": "c", "state": "forged"},
    )
    with pytest.raises(BrowserLoginError, match="state mismatch"):
        run_browser_login(SITE, echo=lambda _: None, opener=opener, timeout=10)
    assert not token.called


# --- CLI --------------------------------------------------------------------


@pytest.fixture
def cli_env(monkeypatch, tmp_path):
    monkeypatch.setattr("jstdata.client.APP_DIR", tmp_path)
    monkeypatch.setattr("jstdata.client.CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.delenv("JSTDATA_API_KEY", raising=False)
    monkeypatch.delenv("JSTDATA_SITE_URL", raising=False)
    client = JSTDataClient(base_url=API)
    monkeypatch.setattr("jstdata.cli.client", client)
    monkeypatch.setattr("jstdata.cli._stdin_is_tty", lambda: True)
    return tmp_path


def _saved_key(tmp_path):
    return json.loads((tmp_path / "config.json").read_text())["api_key"]


def test_cli_login_browser(cli_env, monkeypatch, requests_mock):
    requests_mock.get(f"{API}/metric", json=[])
    calls = {}

    def fake_run(site, *, open_browser, echo):
        calls.update(site=site, open_browser=open_browser)
        return LoginResult(api_key=KEY, name="n", email="a@b.test")

    monkeypatch.setattr(bl, "run_browser_login", fake_run)
    result = CliRunner().invoke(cli, ["login", "--site-url", "http://localhost:3000/"])
    assert result.exit_code == 0, result.output
    assert calls == {"site": "http://localhost:3000", "open_browser": True}
    assert "Signed in as a@b.test" in result.output
    assert "config.json" in result.output
    assert KEY not in result.output
    assert _saved_key(cli_env) == KEY


def test_cli_login_uses_configured_site_and_no_browser(
    cli_env, monkeypatch, requests_mock
):
    requests_mock.get(f"{API}/metric", json=[])
    monkeypatch.setenv("JSTDATA_SITE_URL", "https://staging.test")
    calls = {}

    def fake_run(site, *, open_browser, echo):
        calls.update(site=site, open_browser=open_browser)
        return LoginResult(api_key=KEY, name=None, email=None)

    monkeypatch.setattr(bl, "run_browser_login", fake_run)
    result = CliRunner().invoke(cli, ["login", "--no-browser"])
    assert result.exit_code == 0, result.output
    assert calls == {"site": "https://staging.test", "open_browser": False}


def test_cli_login_browser_error(cli_env, monkeypatch):
    def fake_run(site, **_):
        raise BrowserLoginError("Sign-in was cancelled in the browser.")

    monkeypatch.setattr(bl, "run_browser_login", fake_run)
    result = CliRunner().invoke(cli, ["login"])
    assert result.exit_code == 1
    assert "cancelled" in result.output
    assert not (cli_env / "config.json").exists()


def test_cli_login_ctrl_c(cli_env, monkeypatch):
    def fake_run(site, **_):
        raise KeyboardInterrupt

    monkeypatch.setattr(bl, "run_browser_login", fake_run)
    result = CliRunner().invoke(cli, ["login"])
    assert result.exit_code == 130
    assert "Login cancelled." in result.output


def test_cli_login_rejects_plain_http_site(cli_env):
    result = CliRunner().invoke(cli, ["login", "--site-url", "http://example.com"])
    assert result.exit_code == 2
    assert "https" in result.output


def test_cli_login_api_key_flag_skips_browser(cli_env, monkeypatch, requests_mock):
    requests_mock.get(f"{API}/metric", json=[])
    monkeypatch.setattr(
        bl, "run_browser_login", lambda *a, **k: pytest.fail("no browser")
    )
    result = CliRunner().invoke(cli, ["login", "--api-key", KEY])
    assert result.exit_code == 0, result.output
    assert "Success! Authenticated." in result.output
    assert _saved_key(cli_env) == KEY


def test_cli_login_env_key_skips_browser(cli_env, monkeypatch, requests_mock):
    requests_mock.get(f"{API}/metric", json=[])
    monkeypatch.setenv("JSTDATA_API_KEY", KEY)
    monkeypatch.setattr(
        bl, "run_browser_login", lambda *a, **k: pytest.fail("no browser")
    )
    result = CliRunner().invoke(cli, ["login"])
    assert result.exit_code == 0, result.output
    assert _saved_key(cli_env) == KEY


def test_cli_login_paste(cli_env, monkeypatch, requests_mock):
    requests_mock.get(f"{API}/metric", json=[])
    monkeypatch.setattr(
        bl, "run_browser_login", lambda *a, **k: pytest.fail("no browser")
    )
    result = CliRunner().invoke(cli, ["login", "--paste"], input=f"{KEY}\n")
    assert result.exit_code == 0, result.output
    assert "Enter your Jefferson Street API Key" in result.output
    assert KEY not in result.output
    assert _saved_key(cli_env) == KEY


def test_cli_login_piped_stdin(cli_env, monkeypatch, requests_mock):
    requests_mock.get(f"{API}/metric", json=[])
    monkeypatch.setattr("jstdata.cli._stdin_is_tty", lambda: False)
    monkeypatch.setattr(
        bl, "run_browser_login", lambda *a, **k: pytest.fail("no browser")
    )
    result = CliRunner().invoke(cli, ["login"], input=f"{KEY}\n")
    assert result.exit_code == 0, result.output
    assert _saved_key(cli_env) == KEY


def test_cli_login_invalid_key(cli_env, requests_mock):
    requests_mock.get(f"{API}/metric", status_code=403)
    result = CliRunner().invoke(cli, ["login", "--api-key", "bad"])
    assert result.exit_code == 1
    assert "Invalid API key" in result.output
    assert not (cli_env / "config.json").exists()


def test_cli_login_validation_error_masks_key(cli_env, requests_mock):
    requests_mock.get(f"{API}/metric", status_code=500)
    result = CliRunner().invoke(cli, ["login", "--api-key", KEY])
    assert result.exit_code == 1
    assert "Error during validation" in result.output
    assert KEY not in result.output
