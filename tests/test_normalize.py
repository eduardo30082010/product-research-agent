"""Normalise stage: keyword drop before the model, Haiku grouping in batches, merging."""

from __future__ import annotations

import hashlib
import json
from datetime import date

import pytest

from fakes import FakeLLM, UsageLimitSignal
from pra.config import Settings
from pra.filters import COMMODITY_RULE
from pra.llm import UsageLimitError
from pra.models import Evidence, RawLead
from pra.stages import Ctx
from pra.stages.normalize import BATCH_SIZE, normalize

TODAY = date(2026, 11, 29)


def lead(title, url, provider="cj", country=None):
    return RawLead(
        title=title,
        source=Evidence(url=url, retrieved=TODAY, provider=provider),
        country=country,
    )


def make_ctx(replies, settings=None):
    return Ctx(
        settings=settings or Settings(), conn=None, run_id=1, llm=FakeLLM(replies),
        http=None, cj=None, ml=None, today=TODAY, fx=5.4,
    )


def groups(*items):
    return json.dumps({"products": list(items)})


def group(name, indexes, category="home", keywords=("one", "two", "three")):
    return {"name": name, "category": category, "keywords": list(keywords), "lead_indexes": list(indexes)}


def cid(name):
    return hashlib.sha1(name.lower().encode("utf-8")).hexdigest()[:12]


async def test_normalize_merges_duplicates():
    leads = [
        lead("Adjustable Aluminum Phone Stand for Desk", "https://cjdropshipping.com/product/a-p-1.html"),
        lead("Suporte celular de mesa ajustável", "https://lista.mercadolivre.com.br/suporte-celular",
             provider="mercadolivre", country="BR"),
    ]
    ctx = make_ctx([groups(group(
        "Adjustable Phone Stand", [0, 1], category="electronics_accessory",
        keywords=["phone stand", "desk phone holder", "adjustable phone stand"],
    ))])

    out = await normalize(ctx, leads)

    assert len(out) == 1
    c = out[0]
    assert c.id == cid("Adjustable Phone Stand")
    assert c.name == "Adjustable Phone Stand"
    assert c.category == "electronics_accessory"
    assert c.keywords == ["phone stand", "desk phone holder", "adjustable phone stand"]
    assert [s.url for s in c.sources] == [leads[0].source.url, leads[1].source.url]
    assert ctx.llm.raw.models == [ctx.settings.models.extract]
    assert ctx.llm.raw.tools == [[]]
    assert ctx.errors == []


async def test_normalize_drops_keyword_hits_before_llm():
    leads = [
        lead("Bluetooth speaker", "https://example.com/speaker"),
        lead("Non-slip yoga mat", "https://example.com/mat"),
    ]
    ctx = make_ctx([groups(group("Yoga Mat", [0], category="fitness"))])

    out = await normalize(ctx, leads)

    prompt = ctx.llm.raw.prompts[0]
    assert "bluetooth" not in prompt.lower()
    assert "Non-slip yoga mat" in prompt
    assert [c.name for c in out] == ["Yoga Mat"]
    assert [s.url for s in out[0].sources] == ["https://example.com/mat"]


async def test_normalize_no_llm_call_when_every_lead_is_excluded():
    leads = [lead("Rechargeable lamp", "https://example.com/1"), lead("Baby gate", "https://example.com/2")]
    ctx = make_ctx([])  # FakeRaw raises if it is called

    assert await normalize(ctx, leads) == []
    assert ctx.llm.raw.calls == 0


async def test_normalize_batches_of_50_and_merges_across_batches():
    assert BATCH_SIZE == 50
    leads = [lead(f"Resistance band item {i:03d}", f"https://example.com/band/{i}") for i in range(120)]
    leads[100] = lead("Resistance band item 100", "https://example.com/band/0")  # same page as lead 0
    ctx = make_ctx([
        groups(group("Resistance Band Set", range(50), category="fitness")),
        groups(group("resistance band  set", range(50), category="fitness")),
        groups(group("Resistance Band Set", range(20), category="fitness")),
    ])

    out = await normalize(ctx, leads)

    assert ctx.llm.raw.calls == 3
    prompts = ctx.llm.raw.prompts
    assert "Resistance band item 049" in prompts[0] and "Resistance band item 050" not in prompts[0]
    assert "Resistance band item 050" in prompts[1] and "Resistance band item 099" in prompts[1]
    assert "Resistance band item 100" in prompts[2] and "Resistance band item 119" in prompts[2]
    assert len(out) == 1
    c = out[0]
    assert c.id == cid("Resistance Band Set")
    urls = [s.url for s in c.sources]
    assert len(urls) == 119  # lead 100 repeats lead 0's URL
    assert len(set(urls)) == 119


async def test_normalize_skips_batch_with_invalid_reply():
    leads = [lead(f"Storage bin {i:02d}", f"https://example.com/bin/{i}") for i in range(60)]
    ctx = make_ctx([
        "not json",
        "still not json",  # one retry, then the batch reply is None
        groups(group("Stackable Storage Bin", range(10))),
    ])

    out = await normalize(ctx, leads)

    assert [c.name for c in out] == ["Stackable Storage Bin"]
    assert len(out[0].sources) == 10
    assert len(ctx.errors) == 1
    assert "normalize" in ctx.errors[0] and "50 leads" in ctx.errors[0]


async def test_normalize_drops_unknown_category():
    leads = [lead("Toy robot", "https://example.com/toy"), lead("Foam roller", "https://example.com/roller")]
    ctx = make_ctx([groups(
        group("Toy Robot", [0], category="toys"),
        group("Foam Roller", [1], category=" Fitness "),
    )])

    out = await normalize(ctx, leads)

    assert [(c.name, c.category) for c in out] == [("Foam Roller", "fitness")]


async def test_normalize_cleans_indexes_and_keywords():
    leads = [lead("Cable organizer box", "https://example.com/box"), lead("Under-desk cable tray", "https://example.com/tray")]
    ctx = make_ctx([groups(
        group("Cable Organizer Box", [0, 0, 7, -1], category="electronics_accessory",
              keywords=["cable box", "Cable Box", " cord organizer ", "", "cable management", "desk cable box",
                        "power strip box", "cable hider"]),
        group("Cable Box Duplicate Claim", [0], category="electronics_accessory"),  # lead 0 already used
        group("Ghost", [9], category="home"),  # no valid lead
        group("Cable Tray", [1], category="electronics_accessory", keywords=[]),
    )])

    out = await normalize(ctx, leads)

    assert [c.name for c in out] == ["Cable Organizer Box", "Cable Tray"]
    box, tray = out
    assert [s.url for s in box.sources] == ["https://example.com/box"]
    assert box.keywords == ["cable box", "cord organizer", "cable management", "desk cable box", "power strip box"]
    assert tray.keywords == ["cable tray"]  # no keywords from the model: fall back to the name


async def test_normalize_drops_candidate_whose_name_hits_exclusion_keyword():
    leads = [lead("Suporte carregador sem fio", "https://example.com/pad", provider="mercadolivre", country="BR")]
    ctx = make_ctx([groups(group("Wireless Charging Stand", [0], category="electronics_accessory"))])

    assert await normalize(ctx, leads) == []


async def test_normalize_usage_limit_propagates():
    ctx = make_ctx([UsageLimitSignal()])
    with pytest.raises(UsageLimitError):
        await normalize(ctx, [lead("Yoga block", "https://example.com/block")])


# --- review finding M1: a wrong-shaped reply is not an empty grouping ---


async def test_normalize_wrong_shaped_reply_is_repaired_then_recorded():
    """A reply without "products" must not read as "no products": one repair call, then an error line."""
    leads = [lead(f"Storage bin {i:02d}", f"https://example.com/bin/{i}") for i in range(3)]
    ctx = make_ctx([json.dumps({"groupz": []}), json.dumps({"groups": [group("Storage Bin", [0, 1, 2])]})])

    out = await normalize(ctx, leads)

    assert out == []
    assert ctx.llm.raw.calls == 2
    assert "Field required" in ctx.llm.raw.prompts[1]  # the repair call names the missing key
    assert len(ctx.errors) == 1 and "3 leads skipped" in ctx.errors[0]


async def test_normalize_uses_the_repaired_reply():
    leads = [lead(f"Storage bin {i:02d}", f"https://example.com/bin/{i}") for i in range(3)]
    ctx = make_ctx([
        json.dumps({"groupz": [group("Storage Bin", [0, 1, 2])]}),
        groups(group("Stackable Storage Bin", [0, 1, 2])),
    ])

    out = await normalize(ctx, leads)

    assert [c.name for c in out] == ["Stackable Storage Bin"]
    assert ctx.llm.raw.calls == 2 and ctx.errors == []


async def test_grouping_prompt_leaves_out_commodities():
    ctx = make_ctx([groups()])
    assert await normalize(ctx, [lead("Plain storage box", "https://cjdropshipping.com/product/a-p-1.html")]) == []
    assert COMMODITY_RULE in ctx.llm.raw.prompts[0] and ctx.llm.raw.calls == 1
