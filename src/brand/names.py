"""Free checks for a brand name: .com and .com.br through RDAP, closeness to competitor names, and
links to the trademark searches.

No free trademark search may be called from code (docs/spike-notes.md, spike C), so trademark status
stays "unknown" with each office's search link, and the owner checks the chosen name by hand.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from datetime import date
from urllib.parse import quote_plus

import httpx

from brand.models import NameCheck, TrademarkCheck

RDAP_TIMEOUT = 20.0
USPTO_SEARCH = "https://tmsearch.uspto.gov/search/search-results?query={q}"
INPI_SEARCH = "https://busca.inpi.gov.br/pePI/jsp/marcas/Pesquisa_classe_basica.jsp"


def domain_label(name: str) -> str:
    """The name as a domain label: ASCII letters and digits only, lowercase."""
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]", "", folded)


async def domain_free(client: httpx.AsyncClient, domain: str) -> bool | None:
    """True when RDAP does not know the domain (HTTP 404), False when it does (200), else None."""
    try:
        response = await client.get(f"https://rdap.org/domain/{domain}", timeout=RDAP_TIMEOUT)
    except httpx.HTTPError:
        return None
    return {404: True, 200: False}.get(response.status_code)


def _other_label(other: str) -> str:
    first = other.strip().split()[0] if other.strip() else ""
    return domain_label(first.split(".")[0] if "." in first else other)


def too_similar(name: str, others: list[str], threshold: float = 0.8) -> str | None:
    """The competitor name closest to `name`, if at least `threshold` alike; a site keeps only its first label."""
    mine = domain_label(name)
    best, best_ratio = None, threshold
    for other in others:
        label = _other_label(other)
        ratio = difflib.SequenceMatcher(None, mine, label).ratio() if label else 0.0
        if ratio >= best_ratio:
            best, best_ratio = label, ratio
    return best


def trademark_checks(name: str) -> list[TrademarkCheck]:
    """Status "unknown" with each office's search link: neither office offers a search code may call."""
    return [TrademarkCheck(office="USPTO", status="unknown", url=USPTO_SEARCH.format(q=quote_plus(name))),
            TrademarkCheck(office="INPI", status="unknown", url=INPI_SEARCH)]


async def check_name(client: httpx.AsyncClient, name: str, store_names: list[str], *, today: date) -> NameCheck:
    label = domain_label(name)
    return NameCheck(name=name, label=label,
                     com=await domain_free(client, f"{label}.com"),
                     com_br=await domain_free(client, f"{label}.com.br"),
                     similar_to=too_similar(name, store_names),
                     trademarks=trademark_checks(name), checked=today)
