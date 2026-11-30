"""Mercado Livre Brasil (site MLB): trend phrases per category and item search.

Endpoints (https://developers.mercadolivre.com.br/pt_br/), all under BASE and sent with
`Authorization: Bearer <access token>`:
- POST oauth/token, form fields grant_type=refresh_token, client_id, client_secret, refresh_token.
  Access tokens live 6 hours (expires_in 21600). A refresh token works once: every refresh returns
  a new one and the old one stops working. So the newest tokens are saved to a local JSON file
  and that file's refresh token is preferred over the .env value on later runs. `pra ml-auth`
  (pra/ml_auth.py) writes the first one to the same file, with token_record and save_token_file.
- GET trends/MLB/{category_id}: a list of {keyword, url}, the 50 top searches of the week.
- GET sites/MLB/search?q=&limit=: {results: [{title, price, currency_id, sold_quantity, permalink}]}.
  Community reports say this returns 403 even with a token; see docs/spike-notes.md.

An endpoint that is unavailable (401 after one refresh, 403, 404) returns [] and adds a line to
`errors`. A source that is down (429 or 5xx after retries, no connection), a refused token
refresh or missing credentials raise SourceError. Error text never carries a token or secret.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import httpx

# http.SourceError and http.get_json are looked up at call time, like http.sleep, so this module
# stays in step with pra.http if a test reloads it (tests/test_http.py does).
from pra import http
from pra.config import ROOT
from pra.db import redact
from pra.models import MLItem

BASE = "https://api.mercadolibre.com/"
SITE = "MLB"
DEFAULT_TOKEN_PATH = ROOT / "data" / "ml_token.json"
TOKEN_MARGIN = timedelta(minutes=5)  # refresh this long before the access token expires
DEFAULT_LIFETIME = 21600  # seconds; the documented access token lifetime, used if expires_in is missing
MAX_LIMIT = 50  # search page size limit
UNAVAILABLE = (401, 403, 404)
REJECTED_GRANT = (400, 401)  # invalid_grant / invalid_client from oauth/token
SOURCE = "mercadolivre"
REDACTED = "[redacted]"


class MLClient:
    """Mercado Livre API client. `errors` lists unavailable endpoints for the run summary."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        client_id: str | None,
        client_secret: str | None,
        refresh_token: str | None,
        *,
        token_path: Path | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.client = client
        self.client_id = client_id or ""
        self.client_secret = client_secret or ""
        self.refresh_token = refresh_token or ""
        self.token_path = Path(token_path) if token_path else DEFAULT_TOKEN_PATH
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.errors: list[str] = []
        self._token: dict | None = None
        self._lock = asyncio.Lock()
        self._auth_error: str | None = None  # a refused refresh is not retried on every call
        self._forbidden: set[str] = set()  # endpoints that answered 401 after refresh or 403
        self._seen_secrets: set[str] = set()

    # --- public API ---

    async def trends(self, category_id: str) -> list[str]:
        """Trend phrases for a category (site-wide when category_id is empty), in API order."""
        path = f"trends/{SITE}/{quote(category_id.strip(), safe='')}" if category_id.strip() else f"trends/{SITE}"
        body = await self._get("trends", path)
        if body is None:
            return []
        if not isinstance(body, list):
            raise http.SourceError(f"Mercado Livre trends: unexpected reply for {category_id}", source=SOURCE)
        phrases: list[str] = []
        for row in body:
            keyword = row.get("keyword") if isinstance(row, dict) else None
            if isinstance(keyword, str) and keyword.strip() and keyword.strip() not in phrases:
                phrases.append(keyword.strip())
        return phrases

    async def search(self, query: str, limit: int = 20) -> list[MLItem]:
        """Active listings matching `query`. Results without a BRL price or a link are skipped."""
        if not query.strip():
            return []
        params = {"q": query.strip(), "limit": max(1, min(int(limit), MAX_LIMIT))}
        body = await self._get("search", f"sites/{SITE}/search", params=params)
        if body is None:
            return []
        results = body.get("results") if isinstance(body, dict) else None
        if not isinstance(results, list):
            raise http.SourceError("Mercado Livre search: unexpected reply", source=SOURCE)
        items: list[MLItem] = []
        for r in results:
            item = _item(r) if isinstance(r, dict) else None
            if item is not None:
                items.append(item)
        return items

    # --- transport ---

    async def _get(self, kind: str, path: str, params: dict | None = None) -> Any | None:
        """JSON body, or None when the endpoint is unavailable (the reason goes to `errors`)."""
        if kind in self._forbidden:
            return None
        retried = False
        while True:
            token = await self._access_token()
            try:
                return await http.get_json(self.client, BASE + path, params=params,
                                           headers={"Authorization": f"Bearer {token}"})
            except http.SourceError as e:
                if e.status == 401 and not retried:
                    await self._refresh(stale=token)
                    retried = True
                    continue
                if e.status in UNAVAILABLE:
                    if e.status != 404:  # a policy or permission denial holds for the whole endpoint
                        self._forbidden.add(kind)
                    self._note(f"Mercado Livre {kind} unavailable: {e}")
                    return None
                raise http.SourceError(self._scrub(f"Mercado Livre {kind}: {e}"), status=e.status,
                                       source=SOURCE) from None

    def _note(self, message: str) -> None:
        message = self._scrub(message)
        if message not in self.errors:
            self.errors.append(message)

    # --- OAuth ---

    async def _access_token(self) -> str:
        async with self._lock:
            if self._auth_error:
                raise http.SourceError(self._auth_error, source=SOURCE)
            tok = self._token or self._load_token()
            if tok and tok.get("access_token") and _fresh(tok.get("expires_at"), self.now()):
                self._token = tok
                self._remember(tok)
                return tok["access_token"]
            return await self._refresh_locked(tok)

    async def _refresh(self, stale: str) -> None:
        """Get a new access token after a 401, unless another call already replaced `stale`."""
        async with self._lock:
            if self._auth_error:
                raise http.SourceError(self._auth_error, source=SOURCE)
            tok = self._token or self._load_token()
            if tok and tok.get("access_token") and tok["access_token"] != stale:
                return
            await self._refresh_locked(tok)

    async def _refresh_locked(self, tok: dict | None) -> str:
        """Exchange the newest refresh token; the saved one first, then the .env one if it differs."""
        candidates = [t for t in ((tok or {}).get("refresh_token"), self.refresh_token) if isinstance(t, str) and t]
        candidates = list(dict.fromkeys(candidates))
        if not (self.client_id and self.client_secret and candidates):
            self._auth_error = "Mercado Livre: ML_CLIENT_ID, ML_CLIENT_SECRET and ML_REFRESH_TOKEN must be set"
            raise http.SourceError(self._auth_error, source=SOURCE)
        rejected: http.SourceError | None = None
        for refresh_token in candidates:
            form = {"grant_type": "refresh_token", "client_id": self.client_id,
                    "client_secret": self.client_secret, "refresh_token": refresh_token}
            try:
                data = await http.post_json(self.client, BASE + "oauth/token", data=form,
                                            headers={"Accept": "application/json"})
            except http.SourceError as e:
                if e.status in REJECTED_GRANT:
                    rejected = e
                    continue  # this refresh token is used up or revoked; try the next one
                raise http.SourceError(self._scrub(f"Mercado Livre token refresh: {e}"), status=e.status,
                                       source=SOURCE) from None
            access = data.get("access_token") if isinstance(data, dict) else None
            if not isinstance(access, str) or not access:
                self._auth_error = "Mercado Livre token refresh: reply had no access_token"
                raise http.SourceError(self._auth_error, source=SOURCE)
            new = token_record(access, data.get("refresh_token") or refresh_token, data.get("expires_in"), self.now())
            self._token = new
            self._remember(new)
            self._save_token(new)
            return access
        self._auth_error = self._scrub(
            f"Mercado Livre token refresh rejected ({rejected}); authorise the app again and put the "
            f"new refresh token in ML_REFRESH_TOKEN"
        )
        raise http.SourceError(self._auth_error, status=rejected.status if rejected else None, source=SOURCE)

    def _load_token(self) -> dict | None:
        try:
            tok = json.loads(self.token_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(tok, dict):
            return None
        self._remember(tok)
        return tok

    def _save_token(self, tok: dict) -> None:
        """Write the token file atomically: losing the new refresh token would lock the next run out."""
        try:
            save_token_file(self.token_path, tok)
        except OSError as e:
            self._note(f"Mercado Livre: could not save the new refresh token to {self.token_path} "
                       f"({type(e).__name__}); the next run may need a new ML_REFRESH_TOKEN")

    # --- redaction ---

    def _remember(self, tok: dict) -> None:
        for key in ("access_token", "refresh_token"):
            value = tok.get(key)
            if isinstance(value, str):
                self._seen_secrets.add(value)

    def _scrub(self, text: str) -> str:
        secrets = {self.client_secret, self.client_id, self.refresh_token, *self._seen_secrets}
        for secret in sorted((s for s in secrets if s and len(s) >= 4), key=len, reverse=True):
            text = text.replace(secret, REDACTED)
        return redact(text)


# --- token file (shared with pra/ml_auth.py) ---


def token_record(access_token: str, refresh_token: str, expires_in: Any, now: datetime) -> dict:
    """The token file record MLClient reads: the access token, when it expires and the newest refresh token."""
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": (now + timedelta(seconds=_seconds(expires_in))).isoformat(),
    }


def save_token_file(path: Path, tok: dict) -> None:
    """Write the token file atomically (tmp file, then os.replace). On OSError the tmp file is removed
    and the error raised again."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(tok, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


# --- helpers ---


def _fresh(expires_at: Any, now: datetime) -> bool:
    if not isinstance(expires_at, str):
        return False
    try:
        when = datetime.fromisoformat(expires_at)
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when - TOKEN_MARGIN > now


def _seconds(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return DEFAULT_LIFETIME
    return int(value)


def _price(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    return price if math.isfinite(price) and price > 0 else None


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return int(value)


def _item(result: dict) -> MLItem | None:
    title = result.get("title")
    url = result.get("permalink")
    price = _price(result.get("price"))
    currency = result.get("currency_id")
    if not isinstance(title, str) or not title.strip() or not isinstance(url, str) or not url.startswith("http"):
        return None
    if price is None or (currency is not None and currency != "BRL"):
        return None
    return MLItem(title=title.strip(), price_brl=price, sold=_count(result.get("sold_quantity")), url=url)
