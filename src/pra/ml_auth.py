"""`pra ml-auth`: connect the agent to the owner's Mercado Livre account once, through the browser.

Mercado Livre gives out a refresh token only through the OAuth authorization-code flow, and the code
exchange needs the app's client secret. This helper keeps the secret and the one-time code off the
command line and out of chat: the secret comes from .env, and the code is pasted at a hidden prompt.

Flow (developers.mercadolivre.com.br, "Autenticação e autorização"):
1. Open AUTH_URL?response_type=code&client_id=&redirect_uri=&state=, plus code_challenge and
   code_challenge_method=S256 for PKCE (RFC 7636) unless --no-pkce is given.
2. The owner signs in and allows access. The browser then goes to redirect_uri?code=...&state=...
   The redirect URI must equal the one registered for the app. Nothing has to listen there: the
   owner copies the address from the address bar and pastes it back.
3. POST oauth/token, form-encoded: grant_type=authorization_code, client_id, client_secret, code,
   redirect_uri (and code_verifier with PKCE). The reply holds the access token (6 hours) and a
   refresh token (about 6 months, single use; MLClient swaps it for a new one on every refresh).
4. Save the access token, its expiry and the refresh token in the token file MLClient reads
   (data/ml_token.json), with MLClient's own record format and atomic writer.

The code, the PKCE verifier, the tokens and the client secret are never printed and never put in an
error message.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import getpass
import hashlib
import hmac
import os
import re
import secrets
import sys
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlencode

import httpx
from dotenv import load_dotenv

# http.SourceError, http.sleep and http.make_client are looked up at call time, as the sources do.
from pra import http
from pra.config import ROOT
from pra.db import redact
from pra.sources import mercadolivre

AUTH_URL = "https://auth.mercadolivre.com.br/authorization"
TOKEN_URL = mercadolivre.BASE + "oauth/token"
ENV_PATH = ROOT / ".env"
REQUIRED = ("ML_CLIENT_ID", "ML_CLIENT_SECRET", "ML_REDIRECT_URI")
VERIFIER_BYTES = 64  # secrets.token_urlsafe(64) gives 86 characters; RFC 7636 allows 43 to 128
STATE_BYTES = 16
SOURCE = mercadolivre.SOURCE
NO_PKCE_HELP = "sign in without PKCE; use it only if Mercado Livre refuses the normal sign-in for your app"
ERROR_CODE = re.compile(r"[A-Za-z0-9_.-]{1,64}")  # shape of Mercado Livre's codes, such as invalid_grant
HINTS = {
    "invalid_grant": (
        "The code expired or was already used, or ML_REDIRECT_URI is not exactly the redirect URI registered "
        "for the app. Run 'uv run pra ml-auth' again and paste the address right away. If it fails again, "
        "try 'uv run pra ml-auth --no-pkce'."
    ),
    "invalid_client": (
        "ML_CLIENT_ID or ML_CLIENT_SECRET does not match the app. Copy both again from your app at "
        "developers.mercadolivre.com.br, then run 'uv run pra ml-auth' again."
    ),
    "invalid_request": (
        "Check ML_REDIRECT_URI and the app settings at developers.mercadolivre.com.br, then run "
        "'uv run pra ml-auth' again (with --no-pkce if the app does not use PKCE)."
    ),
}
DEFAULT_HINT = (
    "Run 'uv run pra ml-auth' again. If it keeps failing, check the app settings at developers.mercadolivre.com.br."
)
SUCCESS = ("Mercado Livre connected. Sign-in saved to {path}; it lasts about 6 months — run 'uv run pra ml-auth' "
           "again if Brazil data stops.")


# --- PKCE and the sign-in address ---


def pkce_challenge(verifier: str) -> str:
    """BASE64URL(SHA256(verifier)) without '=' padding (RFC 7636 section 4.2, method S256)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def make_pkce() -> tuple[str, str]:
    """A fresh PKCE pair: (verifier, challenge). The verifier stays on this machine."""
    verifier = secrets.token_urlsafe(VERIFIER_BYTES)
    return verifier, pkce_challenge(verifier)


def build_authorization_url(client_id: str, redirect_uri: str, state: str, code_challenge: str | None) -> str:
    """The Mercado Livre sign-in address; the PKCE parameters are added when a challenge is given."""
    params = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri, "state": state}
    if code_challenge:
        params |= {"code_challenge": code_challenge, "code_challenge_method": "S256"}
    return f"{AUTH_URL}?{urlencode(params)}"


def parse_redirect(pasted: str, expected_state: str) -> str:
    """The authorization code from the pasted redirect address, or the pasted text itself if it is a bare code.

    A full address must carry the state this sign-in sent (a bare code has none to check). Raises ValueError
    with a plain message on a refusal (error=...), a state mismatch or a missing code. The message never
    contains the code.
    """
    text = (pasted or "").strip().strip("\"'<>").strip()
    if not text:
        raise ValueError("Nothing was pasted, so there is no sign-in code. Run 'uv run pra ml-auth' again and "
                         "paste the whole address from the browser's address bar.")
    if not any(ch in text for ch in "?&=#/:"):
        if any(ch.isspace() for ch in text):
            raise ValueError("The pasted text is not a sign-in address or code. Run 'uv run pra ml-auth' again and "
                             "paste the whole address from the browser's address bar.")
        return text  # a bare code

    query = text.split("?", 1)[1] if "?" in text else text
    query, _, fragment = query.partition("#")
    params = parse_qs(query)
    for key, values in parse_qs(fragment).items():
        params.setdefault(key, values)

    def first(name: str) -> str:
        return (params.get(name) or [""])[0].strip()

    error = first("error")
    if error:
        if error == "access_denied":
            raise ValueError("Mercado Livre says access was not allowed (access_denied). Run 'uv run pra ml-auth' "
                             "again and click Permitir (Allow).")
        shown = error if ERROR_CODE.fullmatch(error) else "unknown error"
        raise ValueError(f"Mercado Livre refused the sign-in ({shown}). Run 'uv run pra ml-auth' again.")
    code = first("code")
    if not code:
        raise ValueError("No sign-in code in the pasted address. Run 'uv run pra ml-auth' again, click Permitir "
                         "(Allow), and paste the address the browser shows after that.")
    if not hmac.compare_digest(first("state").encode("utf-8"), expected_state.encode("utf-8")):
        raise ValueError("The pasted address is not from this sign-in: its state value does not match. Run "
                         "'uv run pra ml-auth' again and paste the address from that new attempt.")
    return code


# --- code exchange ---


async def exchange_code(
    client: httpx.AsyncClient,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
    code_verifier: str | None,
    *,
    now: Callable[[], datetime] | None = None,
) -> dict:
    """Trade the authorization code for tokens and return the token file record MLClient reads
    (access_token, refresh_token, expires_at).

    Raises SourceError naming Mercado Livre's error code (invalid_grant, invalid_client, ...). The message
    never holds the secret, the code, the verifier or a token.
    """
    form = {"grant_type": "authorization_code", "client_id": client_id, "client_secret": client_secret,
            "code": code, "redirect_uri": redirect_uri}
    if code_verifier:
        form["code_verifier"] = code_verifier
    response = await _post_form(client, form)
    status = response.status_code
    if status >= 400:
        error = _error_code(response)
        message = f"Mercado Livre refused the sign-in: HTTP {status} {error or '(no error code)'}. "
        message += HINTS.get(error, DEFAULT_HINT)
        raise http.SourceError(_scrub(message, (client_secret, code, code_verifier or "")), status=status,
                               source=SOURCE)
    try:
        data = response.json()
    except ValueError:
        raise http.SourceError("Mercado Livre sign-in: the reply was not JSON. Run 'uv run pra ml-auth' again.",
                               status=status, source=SOURCE) from None
    data = data if isinstance(data, dict) else {}
    access, refresh = data.get("access_token"), data.get("refresh_token")
    if not isinstance(access, str) or not access:
        raise http.SourceError("Mercado Livre sign-in: the reply had no access token. Run 'uv run pra ml-auth' "
                               "again.", status=status, source=SOURCE)
    if not isinstance(refresh, str) or not refresh:
        raise http.SourceError(
            "Mercado Livre sign-in: the reply had no refresh token, so the agent could not stay connected. Turn on "
            "offline access (offline_access) for your app at developers.mercadolivre.com.br, then run "
            "'uv run pra ml-auth' again.", status=status, source=SOURCE)
    when = (now or (lambda: datetime.now(timezone.utc)))()
    return mercadolivre.token_record(access, refresh, data.get("expires_in"), when)


async def _post_form(client: httpx.AsyncClient, form: dict[str, str]) -> httpx.Response:
    """POST the form as MLClient's refresh does, with pra.http's retry rule (429, 5xx or a dropped
    connection: 3 retries after 2, 4 and 8 s). pra.http.post_json is not used because it drops the body
    of a 4xx reply, and Mercado Livre's error code in that body is the owner's best clue."""
    attempts = len(http.BACKOFF) + 1
    problem, status = "", None
    for attempt in range(attempts):
        try:
            response = await client.post(TOKEN_URL, data=form, headers={"Accept": "application/json"})
        except httpx.TransportError as e:
            problem, status = type(e).__name__, None
        except httpx.HTTPError as e:
            raise http.SourceError(f"Mercado Livre sign-in: {type(e).__name__}. Run 'uv run pra ml-auth' again.",
                                   source=SOURCE) from None
        else:
            if response.status_code != 429 and response.status_code < 500:
                return response
            problem, status = f"HTTP {response.status_code}", response.status_code
        if attempt < attempts - 1:
            await http.sleep(http.BACKOFF[attempt])
    raise http.SourceError(f"Mercado Livre sign-in: {problem} after {attempts} attempts. Mercado Livre may be "
                           "down; run 'uv run pra ml-auth' again later.", status=status, source=SOURCE)


def _error_code(response: httpx.Response) -> str:
    """Mercado Livre's short error code from a refusal (invalid_grant, invalid_client, ...), or ''.
    Free-text fields such as message are left out: they can echo what was sent."""
    try:
        body = response.json()
    except ValueError:
        return ""
    if isinstance(body, dict):
        for key in ("error", "code"):
            value = body.get(key)
            if isinstance(value, str) and ERROR_CODE.fullmatch(value.strip()):
                return value.strip()
    return ""


def _scrub(text: str, hidden: tuple[str, ...]) -> str:
    for value in sorted((v for v in hidden if v and len(v) >= 4), key=len, reverse=True):
        text = text.replace(value, mercadolivre.REDACTED)
    return redact(text)


# --- pra ml-auth ---


def _can_hide_input() -> bool:
    """getpass hides the paste only in a real console. On Windows it reads the console itself, so in a
    window whose stdin is a pipe (Git Bash's mintty) it would wait forever."""
    try:
        return bool(sys.stdin is not None and sys.stdin.isatty())
    except (AttributeError, OSError, ValueError):
        return False


def shown_path(path: Path) -> str:
    """`path` as the owner reads it: relative to the project folder when it is inside it."""
    try:
        return str(Path(path).resolve().relative_to(Path(ROOT).resolve()))
    except (OSError, ValueError):
        return str(path)


def load_env(path: Path) -> str | None:
    """Load .env into os.environ as `pra run` does (python-dotenv, override=False; a missing file is fine).
    Returns a plain message when the file cannot be read, else None. The message never quotes the file."""
    try:
        load_dotenv(path, override=False)
    except UnicodeDecodeError:
        return (f"{shown_path(path)} is not saved as UTF-8 text (PowerShell's > and Out-File save UTF-16), so its "
                "keys cannot be read. Open it in Notepad, choose File > Save as, set Encoding to UTF-8 and save.")
    except OSError as e:
        return f"{shown_path(path)} could not be read ({type(e).__name__})."
    return None


def main(argv: list[str] | None = None, *, env_path: Path | None = None, token_path: Path | None = None) -> int:
    """`pra ml-auth [--no-pkce]`: sign in once in the browser and save the tokens. Returns the exit code."""
    parser = argparse.ArgumentParser(
        prog="pra ml-auth", description="Connect the agent to your Mercado Livre account once, through your browser.")
    parser.add_argument("--no-pkce", action="store_true", help=NO_PKCE_HELP)
    args = parser.parse_args(argv)
    env_path = env_path or ENV_PATH
    token_path = token_path or mercadolivre.DEFAULT_TOKEN_PATH

    problem = load_env(env_path)
    if problem:
        print(problem, file=sys.stderr)
        return 1
    values = {name: os.environ.get(name, "").strip() for name in REQUIRED}
    missing = [name for name, value in values.items() if not value]
    if missing:
        print(f"Missing in {shown_path(env_path)}: {', '.join(missing)}. Copy the values from your app's page at "
              "developers.mercadolivre.com.br (the redirect URI must match the registered one exactly), then run "
              "'uv run pra ml-auth' again.", file=sys.stderr)
        return 1
    client_id, client_secret, redirect_uri = (values[name] for name in REQUIRED)
    if not _can_hide_input():
        print("This window cannot hide what you paste. Run 'uv run pra ml-auth' from PowerShell or Windows "
              "Terminal instead.", file=sys.stderr)
        return 1

    state = secrets.token_urlsafe(STATE_BYTES)
    verifier, challenge = (None, None) if args.no_pkce else make_pkce()
    url = build_authorization_url(client_id, redirect_uri, state, challenge)
    print("Connect Mercado Livre (once, about a minute):")
    print("1. Your browser opens the Mercado Livre sign-in page. If it does not, open the link below yourself.")
    print("2. Sign in with the account that created the app (not an operator account) and click Permitir (Allow).")
    print(f"3. The browser then goes to {redirect_uri} and may say the page cannot be reached. That is expected.")
    print("4. Copy the whole address from the address bar, paste it below (right-click or Ctrl+V) and press Enter.")
    print("   The paste stays hidden. Do not paste the address anywhere else.")
    print()
    print(url)
    print()
    try:
        webbrowser.open(url)
    except Exception:  # best effort: the link is printed above
        pass
    try:
        pasted = getpass.getpass("Address (hidden): ")
    except (EOFError, KeyboardInterrupt):
        print("Cancelled. Nothing was saved.", file=sys.stderr)
        return 1
    try:
        code = parse_redirect(pasted, state)
    except ValueError as e:
        print(f"{e} Nothing was saved.", file=sys.stderr)
        return 1
    try:
        record = asyncio.run(_exchange(client_id, client_secret, code, redirect_uri, verifier))
    except http.SourceError as e:
        print(f"{e} Nothing was saved.", file=sys.stderr)
        return 1
    try:
        mercadolivre.save_token_file(token_path, record)
    except OSError as e:
        print(f"Could not save the sign-in to {shown_path(token_path)} ({type(e).__name__}). Close any program "
              "that has the file open, then run 'uv run pra ml-auth' again.", file=sys.stderr)
        return 1
    print(SUCCESS.format(path=shown_path(token_path)))
    return 0


async def _exchange(client_id: str, client_secret: str, code: str, redirect_uri: str, verifier: str | None) -> dict:
    async with http.make_client() as client:
        return await exchange_code(client, client_id, client_secret, code, redirect_uri, verifier)


if __name__ == "__main__":
    sys.exit(main())
