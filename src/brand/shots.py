"""Page screenshots with Playwright's Chromium: inspiration stores, logo checks and store previews.

Needs Chromium once: `uv run playwright install chromium`.
"""

from __future__ import annotations

from pathlib import Path

DESKTOP = (1440, 900)
MOBILE = (390, 844)


class ShotError(Exception):
    """The page did not load, so there is no screenshot."""


async def screenshot(url: str, out: Path, *, size: tuple[int, int] = DESKTOP, password: str | None = None,
                     timeout_s: float = 30) -> Path:
    """Save the visible part of the page at `url` as a PNG at `out`.

    With `password`, fills Shopify's storefront password form when it appears, then shows the page.
    Raises ShotError when the page does not open or answers an HTTP error.
    """
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import async_playwright

    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    timeout_ms = timeout_s * 1000
    async with async_playwright() as p:
        try:
            browser = await p.chromium.launch()
        except PlaywrightError as e:
            raise ShotError(f"the browser did not start ({str(e).splitlines()[0]}); "
                            "run: uv run playwright install chromium") from None
        try:
            page = await (await browser.new_context(viewport={"width": size[0], "height": size[1]})).new_page()
            try:
                response = await page.goto(url, wait_until="load", timeout=timeout_ms)
                box = page.locator("input[type=password][name=password]")
                if password and await box.count():
                    await box.first.fill(password)
                    await box.first.press("Enter")
                    await page.wait_for_load_state("load", timeout=timeout_ms)
                    response = await page.goto(url, wait_until="load", timeout=timeout_ms)
                if response is not None and response.status >= 400:
                    raise ShotError(f"{url}: HTTP {response.status}")
                try:  # late images and fonts; a page that never goes quiet is still shot
                    await page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 5000))
                except PlaywrightError:
                    pass
                await page.screenshot(path=str(out))
            except PlaywrightError as e:
                raise ShotError(f"{url}: {str(e).splitlines()[0]}") from None
        finally:
            await browser.close()
    return out
