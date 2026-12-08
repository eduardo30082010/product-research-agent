from __future__ import annotations

from datetime import date

import httpx
import respx

from brand import names
from pra import http


def test_domain_label():
    assert names.domain_label("Conforto Lar") == "confortolar"
    assert names.domain_label("Ação Fit") == "acaofit"
    assert names.domain_label("Nook & Fold") == "nookfold"
    assert names.domain_label("Desk-Pro 2") == "deskpro2"


@respx.mock
async def test_domain_free_404_is_free():
    respx.get("https://rdap.org/domain/nookfold.com").respond(
        302, headers={"Location": "https://rdap.verisign.com/com/v1/domain/nookfold.com"})
    respx.get("https://rdap.verisign.com/com/v1/domain/nookfold.com").respond(404)
    async with http.make_client() as client:
        assert await names.domain_free(client, "nookfold.com") is True


@respx.mock
async def test_domain_free_200_is_taken():
    respx.get("https://rdap.org/domain/nookfold.com").respond(200, json={"ldhName": "nookfold.com"})
    async with http.make_client() as client:
        assert await names.domain_free(client, "nookfold.com") is False


@respx.mock
async def test_domain_free_timeout_unknown():
    respx.get("https://rdap.org/domain/nookfold.com").mock(side_effect=httpx.ReadTimeout("slow"))
    async with http.make_client() as client:
        assert await names.domain_free(client, "nookfold.com") is None


@respx.mock
async def test_domain_free_500_unknown():
    respx.get("https://rdap.org/domain/nookfold.com").respond(500)
    async with http.make_client() as client:
        assert await names.domain_free(client, "nookfold.com") is None


def test_too_similar():
    assert names.too_similar("Deskly", ["deskely.com store"]) == "deskely"
    assert names.too_similar("Nook & Fold", ["Cable Co"]) is None


def test_trademark_checks_are_unknown_with_links():
    checks = names.trademark_checks("Nook & Fold")
    assert [(c.office, c.status) for c in checks] == [("USPTO", "unknown"), ("INPI", "unknown")]
    assert checks[0].url.startswith("https://tmsearch.uspto.gov/")
    assert checks[1].url.startswith("https://busca.inpi.gov.br/pePI/")


@respx.mock
async def test_check_name_combines():
    respx.get("https://rdap.org/domain/deskly.com").respond(200, json={})
    respx.get("https://rdap.org/domain/deskly.com.br").respond(503)
    async with http.make_client() as client:
        check = await names.check_name(client, "Deskly", ["deskely.com"], today=date(2026, 12, 8))
    assert (check.label, check.com, check.com_br, check.similar_to) == ("deskly", False, None, "deskely")
    assert check.checked == date(2026, 12, 8)
    assert len(check.trademarks) == 2


@respx.mock
async def test_check_name_without_ascii_letters_is_unknown():
    async with http.make_client() as client:  # no route: any request fails the test
        check = await names.check_name(client, "日本", [], today=date(2026, 12, 8))
    assert (check.label, check.com, check.com_br) == ("", None, None)


@respx.mock
async def test_domain_free_unknown_tld_is_unknown():
    respx.get("https://rdap.org/domain/nookfold.zzqqx").respond(404)  # rdap.org has no server for the TLD
    async with http.make_client() as client:
        assert await names.domain_free(client, "nookfold.zzqqx") is None
