"""USD/BRL exchange rate from Banco Central do Brasil PTAX (free, no key)."""

from __future__ import annotations

from datetime import date, timedelta

import httpx

from pra.http import SourceError, get_json

PTAX_URL = (
    "https://olinda.bcb.gov.br/olinda/servico/PTAX/versao/v1/odata/"
    "CotacaoDolarDia(dataCotacao=@dataCotacao)"
)
MAX_DAYS_BACK = 5  # weekends and holidays have no rate; look back this many days at most


async def ptax_usd_brl(client: httpx.AsyncClient, day: date) -> tuple[float, date]:
    """PTAX sell rate (BRL per USD) and the date it was published.

    Tries `day`, then each earlier day up to MAX_DAYS_BACK. A day with no rate (weekend, holiday)
    answers with an empty list. A source failure raises at once: a failed request is not "no rate",
    so it never falls back to an older rate.
    """
    for back in range(MAX_DAYS_BACK + 1):
        d = day - timedelta(days=back)
        body = await get_json(client, PTAX_URL, params={"@dataCotacao": f"'{d:%m-%d-%Y}'", "$format": "json"})
        values = body.get("value") if isinstance(body, dict) else None
        if not values:
            continue
        rate = values[0].get("cotacaoVenda") if isinstance(values[0], dict) else None
        if isinstance(rate, bool) or not isinstance(rate, (int, float)) or rate <= 0:
            raise SourceError(f"PTAX: unusable rate for {d.isoformat()}", source="bcb-ptax")
        return float(rate), d
    first = day - timedelta(days=MAX_DAYS_BACK)
    raise SourceError(f"PTAX: no USD/BRL rate published from {first.isoformat()} to {day.isoformat()}",
                      source="bcb-ptax")
