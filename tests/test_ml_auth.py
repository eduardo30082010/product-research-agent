"""`pra ml-auth`: PKCE, the sign-in address, the code exchange and the token file MLClient reads."""

import base64
import hashlib
import json
import re
import traceback
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx

from pra import http, ml_auth
from pra.http import make_client
from pra.sources import mercadolivre
from pra.sources.mercadolivre import BASE, MLClient

FIX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
CLIENT_ID = "1234567890123456"
SECRET = "fixtureClientSecretValue0001"
REDIRECT = "https://localhost/"
STATE = "fixtureState0001"
CODE = "TG-fixturecode0001-1234567"
VERIFIER = "fixtureVerifierValue0001-fixtureVerifierValue0001"
ACCESS = "APP_USR-0000000000000000-113012-fixtureaccess0001-1234567"
REFRESH = "TG-fixturerefresh0001-1234567"
NEW_ACCESS = "APP_USR-0000000000000000-112912-fixtureaccess0002-1234567"  # tests/fixtures/ml_token.json
NEW_REFRESH = "TG-fixturerefresh0002-1234567"
EXCHANGE_REPLY = {"access_token": ACCESS, "token_type": "bearer", "expires_in": 21600,
                  "scope": "offline_access read write", "user_id": 1234567, "refresh_token": REFRESH}
RFC_VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"  # RFC 7636 appendix B
RFC_CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
ENV_NAMES = ("CJ_API_KEY", "YOUTUBE_API_KEY", "ML_CLIENT_ID", "ML_CLIENT_SECRET", "ML_REDIRECT_URI",
             "ML_REFRESH_TOKEN", "ANTHROPIC_API_KEY")
ML_ENV = {"ML_CLIENT_ID": CLIENT_ID, "ML_CLIENT_SECRET": SECRET, "ML_REDIRECT_URI": REDIRECT}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """main() loads .env into os.environ; start without these names and restore them afterwards."""
    for name in ENV_NAMES:
        monkeypatch.setenv(name, "placeholder")  # teardown now restores the original state, set or not
        monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    async def fake_sleep(seconds):
        pass

    monkeypatch.setattr(http, "sleep", fake_sleep)


@pytest.fixture
async def client():
    async with make_client() as c:
        yield c


def load(name: str):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def form(request: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


def query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")


def everything(exc: BaseException) -> str:
    """Message, args and the full printed traceback, chained exceptions included."""
    return str(exc) + repr(exc.args) + "".join(traceback.format_exception(exc))


def write_env(tmp_path: Path, **values: str) -> Path:
    path = tmp_path / ".env"
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    return path


# --- PKCE ---


def test_pkce_matches_rfc7636_appendix_b(monkeypatch):
    assert ml_auth.pkce_challenge(RFC_VERIFIER) == RFC_CHALLENGE
    monkeypatch.setattr(ml_auth.secrets, "token_urlsafe", lambda nbytes=None: RFC_VERIFIER)
    assert ml_auth.make_pkce() == (RFC_VERIFIER, RFC_CHALLENGE)


def test_pkce_verifier_is_random_and_within_rfc_limits():
    verifier, challenge = ml_auth.make_pkce()
    assert 43 <= len(verifier) <= 128
    assert re.fullmatch(r"[A-Za-z0-9._~-]+", verifier)
    assert challenge == s256(verifier) and "=" not in challenge
    assert ml_auth.make_pkce()[0] != verifier


# --- authorization address ---


def test_authorization_url_with_pkce():
    url = ml_auth.build_authorization_url(CLIENT_ID, REDIRECT, STATE, RFC_CHALLENGE)
    parts = urlsplit(url)
    assert (parts.scheme, parts.netloc, parts.path) == ("https", "auth.mercadolivre.com.br", "/authorization")
    assert query(url) == {"response_type": "code", "client_id": CLIENT_ID, "redirect_uri": REDIRECT,
                          "state": STATE, "code_challenge": RFC_CHALLENGE, "code_challenge_method": "S256"}


def test_authorization_url_without_pkce():
    url = ml_auth.build_authorization_url(CLIENT_ID, REDIRECT, STATE, None)
    assert query(url) == {"response_type": "code", "client_id": CLIENT_ID, "redirect_uri": REDIRECT, "state": STATE}


# --- pasted redirect address ---


def test_parse_redirect_full_url():
    assert ml_auth.parse_redirect(f"  https://localhost/?code={CODE}&state={STATE}\n", STATE) == CODE


def test_parse_redirect_bare_code():
    assert ml_auth.parse_redirect(f" {CODE} ", STATE) == CODE


@pytest.mark.parametrize("pasted", [
    f"https://localhost/?code={CODE}&state=fixtureState0002",
    f"https://localhost/?code={CODE}",
])
def test_parse_redirect_state_mismatch(pasted):
    with pytest.raises(ValueError, match="state") as err:
        ml_auth.parse_redirect(pasted, STATE)
    assert CODE not in everything(err.value)


def test_parse_redirect_access_denied():
    pasted = f"https://localhost/?error=access_denied&error_description=The+user+denied&state={STATE}"
    with pytest.raises(ValueError, match="access_denied") as err:
        ml_auth.parse_redirect(pasted, STATE)
    assert "pra ml-auth" in str(err.value)


@pytest.mark.parametrize("pasted", [
    f"https://localhost/?state={STATE}",
    "https://localhost/",
    "   ",
    "SIGN-IN LINK",  # the sign-in link itself was pasted: its code_challenge is not a code
])
def test_parse_redirect_without_code(pasted):
    if pasted == "SIGN-IN LINK":
        pasted = ml_auth.build_authorization_url(CLIENT_ID, REDIRECT, STATE, RFC_CHALLENGE)
    with pytest.raises(ValueError, match="code"):
        ml_auth.parse_redirect(pasted, STATE)


# --- code exchange ---


async def test_exchange_code_posts_form_and_returns_token_record(client):
    with respx.mock(base_url=BASE) as m:
        route = m.post("oauth/token").respond(json=EXCHANGE_REPLY)
        record = await ml_auth.exchange_code(client, CLIENT_ID, SECRET, CODE, REDIRECT, VERIFIER, now=lambda: NOW)
    request = route.calls.last.request
    assert request.headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert request.headers["Accept"] == "application/json"
    assert form(request) == {"grant_type": "authorization_code", "client_id": CLIENT_ID, "client_secret": SECRET,
                             "code": CODE, "redirect_uri": REDIRECT, "code_verifier": VERIFIER}
    assert record == {"access_token": ACCESS, "refresh_token": REFRESH,
                      "expires_at": (NOW + timedelta(seconds=21600)).isoformat()}


async def test_exchange_code_without_pkce_sends_no_verifier(client):
    with respx.mock(base_url=BASE) as m:
        route = m.post("oauth/token").respond(json=EXCHANGE_REPLY)
        await ml_auth.exchange_code(client, CLIENT_ID, SECRET, CODE, REDIRECT, None, now=lambda: NOW)
    assert "code_verifier" not in form(route.calls.last.request)


async def test_exchange_code_error_names_ml_code_but_never_the_secret(client):
    echo = {"error": "invalid_client", "status": 401, "cause": [],
            "message": f"invalid client_secret {SECRET} for code {CODE} and verifier {VERIFIER}"}
    with respx.mock(base_url=BASE) as m:
        m.post("oauth/token").respond(401, json=echo)
        with pytest.raises(http.SourceError) as err:
            await ml_auth.exchange_code(client, CLIENT_ID, SECRET, CODE, REDIRECT, VERIFIER)
    assert "invalid_client" in str(err.value)
    assert (err.value.status, err.value.source) == (401, "mercadolivre")
    for secret in (SECRET, CODE, VERIFIER):
        assert secret not in everything(err.value)


async def test_exchange_code_expired_code(client):
    with respx.mock(base_url=BASE) as m:
        m.post("oauth/token").respond(400, json=load("ml_invalid_grant.json"))
        with pytest.raises(http.SourceError, match="invalid_grant") as err:
            await ml_auth.exchange_code(client, CLIENT_ID, SECRET, CODE, REDIRECT, VERIFIER)
    assert "pra ml-auth" in str(err.value)


async def test_exchange_code_without_refresh_token_is_refused(client):
    reply = {k: v for k, v in EXCHANGE_REPLY.items() if k != "refresh_token"}
    with respx.mock(base_url=BASE) as m:
        m.post("oauth/token").respond(json=reply)
        with pytest.raises(http.SourceError, match="offline_access") as err:
            await ml_auth.exchange_code(client, CLIENT_ID, SECRET, CODE, REDIRECT, VERIFIER)
    assert ACCESS not in everything(err.value)


async def test_exchange_code_retries_a_dropped_connection_and_5xx(client):
    with respx.mock(base_url=BASE) as m:
        route = m.post("oauth/token").mock(side_effect=[
            httpx.ConnectError("connection reset"),
            httpx.Response(503),
            httpx.Response(200, json=EXCHANGE_REPLY),
        ])
        record = await ml_auth.exchange_code(client, CLIENT_ID, SECRET, CODE, REDIRECT, VERIFIER, now=lambda: NOW)
    assert route.call_count == 3 and record["refresh_token"] == REFRESH


async def test_exchange_code_outage_raises_after_retries(client):
    with respx.mock(base_url=BASE) as m:
        route = m.post("oauth/token").respond(503)
        with pytest.raises(http.SourceError) as err:
            await ml_auth.exchange_code(client, CLIENT_ID, SECRET, CODE, REDIRECT, VERIFIER)
    assert route.call_count == 4 and err.value.status == 503
    for secret in (SECRET, CODE, VERIFIER):
        assert secret not in everything(err.value)


# --- token file round trip ---


def test_save_token_file_is_atomic(tmp_path):
    path = tmp_path / "data" / "ml_token.json"
    record = {"access_token": ACCESS, "refresh_token": REFRESH, "expires_at": NOW.isoformat()}
    mercadolivre.save_token_file(path, record)
    assert json.loads(path.read_text(encoding="utf-8")) == record
    assert sorted(p.name for p in path.parent.iterdir()) == ["ml_token.json"]


def test_save_token_file_failure_raises_and_leaves_no_tmp(tmp_path):
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    with pytest.raises(OSError):
        mercadolivre.save_token_file(blocked, {"access_token": ACCESS})
    assert sorted(p.name for p in tmp_path.iterdir()) == ["blocked"]


async def test_saved_sign_in_drives_mlclient_without_env_refresh_token(client, tmp_path):
    """The file ml-auth writes is the file MLClient reads; ML_REFRESH_TOKEN can stay empty."""
    path = tmp_path / "ml_token.json"
    with respx.mock(base_url=BASE) as m:
        oauth = m.post("oauth/token").mock(side_effect=[
            httpx.Response(200, json=EXCHANGE_REPLY),  # ml-auth: authorization_code
            httpx.Response(200, json=load("ml_token.json")),  # weekly run: refresh_token
        ])
        trends = m.get("trends/MLB/MLB1574").respond(json=load("ml_trends_MLB1574.json"))
        record = await ml_auth.exchange_code(client, CLIENT_ID, SECRET, CODE, REDIRECT, VERIFIER, now=lambda: NOW)
        mercadolivre.save_token_file(path, record)

        soon = MLClient(client, CLIENT_ID, SECRET, "", token_path=path, now=lambda: NOW + timedelta(hours=1))
        assert len(await soon.trends("MLB1574")) == 3
        assert oauth.call_count == 1  # the saved access token is still fresh
        assert trends.calls.last.request.headers["Authorization"] == f"Bearer {ACCESS}"

        later = MLClient(client, CLIENT_ID, SECRET, "", token_path=path, now=lambda: NOW + timedelta(hours=7))
        assert len(await later.trends("MLB1574")) == 3
    assert oauth.call_count == 2
    assert form(oauth.calls.last.request) == {"grant_type": "refresh_token", "client_id": CLIENT_ID,
                                              "client_secret": SECRET, "refresh_token": REFRESH}
    assert trends.calls.last.request.headers["Authorization"] == f"Bearer {NEW_ACCESS}"
    assert soon.errors == [] and later.errors == []
    assert json.loads(path.read_text(encoding="utf-8"))["refresh_token"] == NEW_REFRESH


# --- pra ml-auth ---


class Browser:
    """Stands in for webbrowser.open and the hidden paste prompt; pastes back the state it was sent."""

    def __init__(self) -> None:
        self.urls: list[str] = []
        self.prompts: list[str] = []
        self.fail = False
        self.reply = lambda state: f"https://localhost/?code={CODE}&state={state}"

    def open(self, url, *args, **kwargs):
        self.urls.append(url)
        if self.fail:
            raise webbrowser.Error("could not locate runnable browser")
        return True

    def getpass(self, prompt="Password: ", stream=None):
        self.prompts.append(prompt)
        return self.reply(query(self.urls[-1])["state"])


@pytest.fixture
def browser(monkeypatch):
    fake = Browser()
    monkeypatch.setattr(ml_auth.webbrowser, "open", fake.open)
    monkeypatch.setattr(ml_auth.getpass, "getpass", fake.getpass)
    monkeypatch.setattr(ml_auth, "_can_hide_input", lambda: True)  # pytest's stdin is not a console
    return fake


class Stdin:
    def __init__(self, tty: bool) -> None:
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty


@pytest.mark.parametrize(("stdin", "expected"), [(Stdin(True), True), (Stdin(False), False), (None, False)])
def test_hidden_input_needs_a_console(monkeypatch, stdin, expected):
    """On Windows getpass reads the console itself; in Git Bash's window (stdin is a pipe) it would hang."""
    monkeypatch.setattr(ml_auth.sys, "stdin", stdin)
    assert ml_auth._can_hide_input() is expected


def test_main_refuses_a_window_that_cannot_hide_the_paste(tmp_path, monkeypatch, capsys, browser):
    monkeypatch.setattr(ml_auth, "_can_hide_input", lambda: False)
    token_path = tmp_path / "ml_token.json"
    with respx.mock(base_url=BASE, assert_all_called=False) as m:
        route = m.post("oauth/token")
        assert ml_auth.main([], env_path=write_env(tmp_path, **ML_ENV), token_path=token_path) == 1
    assert route.call_count == 0 and browser.urls == [] and browser.prompts == []
    assert "PowerShell" in capsys.readouterr().err and not token_path.exists()


def test_main_signs_in_saves_and_prints_no_secret(tmp_path, monkeypatch, capsys, browser):
    monkeypatch.setattr(ml_auth, "ROOT", tmp_path)
    token_path = tmp_path / "data" / "ml_token.json"
    with respx.mock(base_url=BASE) as m:
        route = m.post("oauth/token").respond(json=EXCHANGE_REPLY)
        assert ml_auth.main([], env_path=write_env(tmp_path, **ML_ENV), token_path=token_path) == 0
    sent = form(route.calls.last.request)
    asked = query(browser.urls[0])
    assert {k: sent[k] for k in ("grant_type", "client_id", "client_secret", "code", "redirect_uri")} == {
        "grant_type": "authorization_code", "client_id": CLIENT_ID, "client_secret": SECRET,
        "code": CODE, "redirect_uri": REDIRECT}
    assert asked["code_challenge_method"] == "S256" and s256(sent["code_verifier"]) == asked["code_challenge"]
    saved = json.loads(token_path.read_text(encoding="utf-8"))
    assert set(saved) == {"access_token", "refresh_token", "expires_at"}
    assert (saved["access_token"], saved["refresh_token"]) == (ACCESS, REFRESH)

    out = capsys.readouterr()
    shown = out.out + out.err + "".join(browser.prompts)
    for secret in (SECRET, CODE, ACCESS, REFRESH, sent["code_verifier"]):
        assert secret not in shown
    assert browser.urls[0] in out.out.splitlines()  # printed too, in case the browser does not open
    assert re.search(r"^1\. ", out.out, re.MULTILINE)
    assert (f"Mercado Livre connected. Sign-in saved to {Path('data', 'ml_token.json')}; it lasts about 6 months"
            " — run 'uv run pra ml-auth' again if Brazil data stops.") in out.out.splitlines()


def test_main_no_pkce_and_no_browser(tmp_path, capsys, browser):
    browser.fail = True
    token_path = tmp_path / "ml_token.json"
    with respx.mock(base_url=BASE) as m:
        route = m.post("oauth/token").respond(json=EXCHANGE_REPLY)
        assert ml_auth.main(["--no-pkce"], env_path=write_env(tmp_path, **ML_ENV), token_path=token_path) == 0
    assert "code_challenge" not in query(browser.urls[0])
    assert "code_verifier" not in form(route.calls.last.request)
    assert browser.urls[0] in capsys.readouterr().out.splitlines()
    assert token_path.exists()


def test_main_names_missing_settings_and_makes_no_request(tmp_path, capsys, browser):
    env_path = write_env(tmp_path, ML_CLIENT_ID=CLIENT_ID, ML_CLIENT_SECRET="   ")
    token_path = tmp_path / "ml_token.json"
    with respx.mock(base_url=BASE, assert_all_called=False) as m:
        route = m.post("oauth/token")
        assert ml_auth.main([], env_path=env_path, token_path=token_path) == 1
    assert route.call_count == 0 and browser.urls == [] and browser.prompts == []
    err = capsys.readouterr().err
    assert "ML_CLIENT_SECRET" in err and "ML_REDIRECT_URI" in err and "ML_CLIENT_ID" not in err
    assert not token_path.exists()


def test_main_explains_a_utf16_env_file(tmp_path, capsys, browser):
    env_path = tmp_path / ".env"
    env_path.write_bytes("".join(f"{k}={v}\r\n" for k, v in ML_ENV.items()).encode("utf-16"))
    with respx.mock(base_url=BASE, assert_all_called=False) as m:
        route = m.post("oauth/token")
        assert ml_auth.main([], env_path=env_path, token_path=tmp_path / "ml_token.json") == 1
    assert route.call_count == 0 and browser.urls == []
    out = capsys.readouterr()
    assert "UTF-8" in out.err and SECRET not in out.out + out.err


def test_main_refuses_an_address_from_another_attempt(tmp_path, capsys, browser):
    browser.reply = lambda state: f"https://localhost/?code={CODE}&state=fixtureState0002"
    token_path = tmp_path / "ml_token.json"
    with respx.mock(base_url=BASE, assert_all_called=False) as m:
        route = m.post("oauth/token")
        assert ml_auth.main([], env_path=write_env(tmp_path, **ML_ENV), token_path=token_path) == 1
    assert route.call_count == 0 and not token_path.exists()
    out = capsys.readouterr()
    assert "state" in out.err and CODE not in out.out + out.err


def test_main_reports_a_refused_code_without_secrets(tmp_path, capsys, browser):
    token_path = tmp_path / "ml_token.json"
    echo = {"error": "invalid_grant", "status": 400, "message": f"code {CODE} rejected for secret {SECRET}"}
    with respx.mock(base_url=BASE) as m:
        m.post("oauth/token").respond(400, json=echo)
        assert ml_auth.main([], env_path=write_env(tmp_path, **ML_ENV), token_path=token_path) == 1
    out = capsys.readouterr()
    assert "invalid_grant" in out.err
    assert SECRET not in out.out + out.err and CODE not in out.out + out.err
    assert not token_path.exists()


def test_main_cancelled_paste_saves_nothing(tmp_path, monkeypatch, capsys, browser):
    def cancelled(prompt="Password: ", stream=None):
        raise EOFError

    monkeypatch.setattr(ml_auth.getpass, "getpass", cancelled)
    token_path = tmp_path / "ml_token.json"
    with respx.mock(base_url=BASE, assert_all_called=False) as m:
        route = m.post("oauth/token")
        assert ml_auth.main([], env_path=write_env(tmp_path, **ML_ENV), token_path=token_path) == 1
    assert route.call_count == 0 and not token_path.exists()
    assert "Nothing was saved" in capsys.readouterr().err


def test_main_save_failure_is_reported_without_tokens(tmp_path, capsys, browser):
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    with respx.mock(base_url=BASE) as m:
        m.post("oauth/token").respond(json=EXCHANGE_REPLY)
        assert ml_auth.main([], env_path=write_env(tmp_path, **ML_ENV), token_path=blocked) == 1
    out = capsys.readouterr()
    assert "could not save" in out.err.lower()
    for secret in (SECRET, CODE, ACCESS, REFRESH):
        assert secret not in out.out + out.err
