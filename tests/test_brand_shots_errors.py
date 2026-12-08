"""Screenshot failures that must become ShotError, without a real browser."""

from __future__ import annotations

import playwright.async_api
import pytest
from playwright.async_api import Error as PlaywrightError

from brand import shots


class _NoChromium:
    class chromium:
        @staticmethod
        async def launch():
            raise PlaywrightError("Executable doesn't exist at ...chrome.exe")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


async def test_browser_that_does_not_start_raises_shot_error(monkeypatch, tmp_path):
    monkeypatch.setattr(playwright.async_api, "async_playwright", lambda: _NoChromium())
    with pytest.raises(shots.ShotError, match="uv run playwright install chromium"):
        await shots.screenshot("https://a.example/", tmp_path / "a.png")
