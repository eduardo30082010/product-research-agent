"""Brand agent spike C (spec section 13, items 5 and 7): RDAP answers for registered and free domains,
and whether a real browser gets shop pages that httpx does not.

Throwaway. Usage: uv run python scripts/spike_brand_web.py
Writes brands/_spike/spike_c.json and prints it.
"""

from __future__ import annotations

import asyncio
import json
import random
import string

import httpx

from brand import shots
from pra.config import ROOT
from pra.http import SourceError, get_page, make_client

SPIKE = ROOT / "brands" / "_spike"
STORES = ["https://www.casaquetem.com.br/", "https://letssports.com.br/", "https://www.lojascasa.com.br/"]


def _random_label() -> str:
    return "".join(random.choices(string.ascii_lowercase, k=14))


async def rdap(client: httpx.AsyncClient, domain: str) -> dict:
    try:
        r = await client.get(f"https://rdap.org/domain/{domain}", follow_redirects=True, timeout=20)
    except httpx.HTTPError as e:
        return {"domain": domain, "error": type(e).__name__}
    created = None
    if r.status_code == 200:
        created = next((e.get("eventDate") for e in r.json().get("events", [])
                        if e.get("eventAction") == "registration"), None)
    return {"domain": domain, "status": r.status_code, "final_url": str(r.url), "registered": created}


async def shop(client: httpx.AsyncClient, url: str) -> dict:
    row: dict = {"url": url}
    try:
        await get_page(client, url)
        row["httpx"] = "ok"
    except SourceError as e:
        row["httpx"] = str(e)
    try:
        r = await client.get(url.rstrip("/") + "/products.json?limit=250", timeout=15)
        row["products_json"] = r.status_code
        if r.status_code == 200:
            row["products_count"] = len(r.json().get("products", []))
    except (httpx.HTTPError, ValueError) as e:
        row["products_json"] = type(e).__name__
    try:
        await shots.screenshot(url, SPIKE / f"spike_c_{httpx.URL(url).host}.png")
        row["browser"] = "ok"
    except shots.ShotError as e:
        row["browser"] = str(e)
    return row


async def main() -> None:
    SPIKE.mkdir(parents=True, exist_ok=True)
    domains = ["google.com", f"{_random_label()}.com", "globo.com.br", f"{_random_label()}.com.br"]
    async with httpx.AsyncClient(headers={"User-Agent": "pra-brand-spike/0.1"}) as client:
        rdap_rows = [await rdap(client, d) for d in domains]
    async with make_client() as client:
        shop_rows = [await shop(client, u) for u in STORES]
    report = {"rdap": rdap_rows, "shops": shop_rows}
    (SPIKE / "spike_c.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
