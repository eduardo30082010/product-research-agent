from __future__ import annotations

import struct
from pathlib import Path

import pytest

from brand import shots


def _chromium_installed() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            return Path(p.chromium.executable_path).exists()
    except Exception:
        return False


pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(not _chromium_installed(), reason="Chromium for Playwright is not installed")]


def _png_size(path: Path) -> tuple[int, int]:
    head = path.read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", head[16:24])


def _page(tmp_path: Path) -> str:
    page = tmp_path / "page.html"
    page.write_text("<html><body><h1>Nook &amp; Fold</h1></body></html>", encoding="utf-8")
    return page.as_uri()


async def test_screenshot_local_page_desktop(tmp_path):
    out = await shots.screenshot(_page(tmp_path), tmp_path / "desk.png")
    assert _png_size(out) == (1440, 900)


async def test_screenshot_mobile_size(tmp_path):
    out = await shots.screenshot(_page(tmp_path), tmp_path / "mob.png", size=shots.MOBILE)
    assert _png_size(out)[0] == 390


async def test_screenshot_missing_page_raises(tmp_path):
    with pytest.raises(shots.ShotError):
        await shots.screenshot((tmp_path / "missing.html").as_uri(), tmp_path / "x.png")
