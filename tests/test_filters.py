from datetime import date

import pytest

from fakes import FakeLLM, UsageLimitSignal
from pra.config import Settings, Thresholds
from pra.filters import ExclusionCheck, hard_filter, keyword_excluded, model_excluded
from pra.llm import UsageLimitError
from pra.models import Candidate, Economics, Evidence, Freight, SupplierOffer

S = Settings()
KW = S.exclusion_keywords
TH = Thresholds()


@pytest.fixture(autouse=True)
def _no_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


def cand(name="Adjustable phone stand", keywords=("phone stand", "desk stand")):
    return Candidate(
        id="abc123def456",
        name=name,
        category="electronics_accessory",
        keywords=list(keywords),
        sources=[Evidence(url="https://example.com/p", retrieved=date(2026, 11, 29), provider="cj")],
    )


def offer(weight=0.5, stock=None, title="Aluminium phone stand"):
    return SupplierOffer(
        cj_pid="p1",
        cj_vid="v1",
        title=title,
        cost_usd=8.0,
        weight_kg=weight,
        stock_by_country={"CN": 1000} if stock is None else stock,
        image_url=None,
        url="https://cjdropshipping.com/p1",
    )


def fr(country="US", cost=6.0, days=10, ships_from="CN"):
    return Freight(country=country, cost_usd=cost, days_max=days, ships_from=ships_from)


def econ(margin=0.6, roas=1.7, price=40.0, country="US"):
    return Economics(
        country=country,
        currency="USD" if country == "US" else "BRL",
        price=price,
        price_source="competitor_median",
        product_cost=8.0,
        shipping=6.0,
        import_tax=2.4,
        icms=0.0,
        payment_fees=1.6,
        returns=2.0,
        landed_cost=price * (1 - margin),
        contribution=price * margin,
        margin=margin,
        break_even_roas=roas,
    )


# --- keyword_excluded ---------------------------------------------------------

def test_keyword_whole_word():
    assert keyword_excluded("Rechargeable LED lamp", KW) == "rechargeable"
    assert keyword_excluded("Glassless frame", KW) is None


def test_keyword_case_insensitive_and_returns_configured_keyword():
    assert keyword_excluded("BLUETOOTH speaker stand", KW) == "bluetooth"


def test_keyword_not_inside_other_words():
    assert keyword_excluded("Surf board wall mount", KW) is None  # "rf" inside "surf"
    assert keyword_excluded("Oversized blanket", ["size"]) is None


def test_keyword_multi_word_matches_as_phrase():
    assert keyword_excluded("Desk lamp with USB-C charging port", KW) == "usb-c charging"
    assert keyword_excluded("USB-C cable organizer for charging desk", ["usb-c charging"]) is None


def test_wifi_and_wi_fi_match_only_their_own_keyword():
    assert keyword_excluded("Smart WiFi plug", ["wifi"]) == "wifi"
    assert keyword_excluded("Smart Wi-Fi plug", ["wifi"]) is None
    assert keyword_excluded("Smart Wi-Fi plug", ["wifi", "wi-fi"]) == "wi-fi"


def test_keyword_matches_plural_forms():
    assert keyword_excluded("AA batteries included", ["battery"]) == "battery"
    assert keyword_excluded("Set of 3 kitchen knives", ["knife"]) == "knife"
    assert keyword_excluded("Wine glasses rack", ["glass"]) == "glass"
    assert keyword_excluded("Toys for babies", ["baby"]) == "baby"


def test_keyword_next_to_punctuation():
    assert keyword_excluded("Lamp (battery)", KW) == "battery"
    assert keyword_excluded("RF-remote holder", KW) == "rf"


def test_keyword_blank_inputs():
    assert keyword_excluded("", KW) is None
    assert keyword_excluded("Phone stand", ["", "  "]) is None


# --- model_excluded -----------------------------------------------------------

async def test_unsure_means_excluded():
    llm = FakeLLM(['{"excluded": false, "unsure": true, "reason": "may contain magnet"}'])
    assert await model_excluded(llm, cand(), "title", S) == "may contain magnet"


async def test_invalid_model_reply_means_excluded():
    assert await model_excluded(FakeLLM(["x", "y"]), cand(), "t", S) is not None


async def test_excluded_returns_reason():
    llm = FakeLLM(['{"excluded": true, "unsure": false, "reason": "looks like a branded design"}'])
    assert await model_excluded(llm, cand(), "title", S) == "looks like a branded design"


async def test_clear_pass_returns_none_and_uses_haiku():
    llm = FakeLLM(['{"excluded": false, "unsure": false, "reason": "plain aluminium stand"}'])
    assert await model_excluded(llm, cand(), "Aluminium phone stand", S) is None
    assert llm.raw.models == [S.models.extract]
    assert llm.raw.tools == [[]]


async def test_empty_reason_still_gives_a_reason():
    llm = FakeLLM(['{"excluded": false, "unsure": true, "reason": ""}'])
    assert await model_excluded(llm, cand(), "title", S)


async def test_prompt_lists_spec_exclusions_and_product_fields():
    llm = FakeLLM(['{"excluded": false, "unsure": false, "reason": "ok"}'])
    await model_excluded(llm, cand(), "Aluminium phone stand", S)
    prompt = llm.raw.prompts[0].lower()
    for rule in ("supplement", "skin", "baby", "battery", "bluetooth", "wi-fi", "radio",
                 "clothing", "glass", "ceramic", "weapon", "licence", "brand", "patent"):
        assert rule in prompt, rule
    assert "adjustable phone stand" in prompt and "aluminium phone stand" in prompt


async def test_keyword_hit_on_cj_title_skips_model_call():
    llm = FakeLLM([])  # any model call would fail: no reply queued
    reason = await model_excluded(llm, cand(), "Rechargeable phone stand", S)
    assert reason is not None and "rechargeable" in reason
    assert llm.raw.calls == 0


async def test_usage_limit_propagates():
    with pytest.raises(UsageLimitError):
        await model_excluded(FakeLLM([UsageLimitSignal()]), cand(), "title", S)


def test_exclusion_check_fields():
    c = ExclusionCheck(excluded=True, unsure=False, reason="battery")
    assert (c.excluded, c.unsure, c.reason) == (True, False, "battery")


# --- hard_filter: missing data (Review Focus 1) -------------------------------

def test_missing_weight_is_reason_not_crash():
    assert hard_filter(offer(weight=None), fr(), econ(), "US", TH) == "missing data"


@pytest.mark.parametrize(
    "o, f, e",
    [
        (offer(stock={}), fr(), econ()),  # no stock at all
        (offer(stock={"US": 5000}), fr(ships_from="CN"), econ()),  # none at the ship-from warehouse
        (offer(), fr(cost=None), econ()),
        (offer(), fr(days=None), econ()),
        (offer(), fr(ships_from=""), econ()),
        (offer(), fr(), None),  # economics not computable
        (offer(), None, econ()),  # freight lookup failed
        (None, fr(), econ()),  # no supplier offer
        (offer(weight=0), fr(), econ()),  # zero weight is a placeholder, not a value
        (offer(weight=float("nan")), fr(), econ()),
        (offer(), fr(), econ(margin=float("nan"))),
    ],
)
def test_missing_or_unusable_values_give_missing_data(o, f, e):
    assert hard_filter(o, f, e, "US", TH) == "missing data"


def test_missing_data_checked_before_other_failures():
    assert hard_filter(offer(weight=None, stock={"CN": 1}), fr(days=99), econ(margin=0.1), "US", TH) == "missing data"


# --- hard_filter: each threshold, in order ------------------------------------

def test_margin_boundary_passes():
    assert hard_filter(offer(), fr(), econ(margin=0.5, roas=2.0, price=40), "US", TH) is None


def test_reasons_in_order():
    assert hard_filter(offer(weight=2.1, stock={"CN": 10}), fr(days=20), econ(margin=0.1), "US", TH) == "weight"
    assert hard_filter(offer(stock={"CN": 199}), fr(days=20), econ(margin=0.1), "US", TH) == "stock"
    assert hard_filter(offer(), fr(days=13), econ(price=10, margin=0.1), "US", TH) == "delivery days"
    assert hard_filter(offer(), fr(), econ(price=24.99, margin=0.1), "US", TH) == "price band"
    assert hard_filter(offer(), fr(), econ(margin=0.49, roas=3.0), "US", TH) == "margin"
    assert hard_filter(offer(), fr(), econ(margin=0.6, roas=2.51), "US", TH) == "roas"


def test_inclusive_boundaries_pass():
    o = offer(weight=2.0, stock={"CN": 200})
    assert hard_filter(o, fr(days=12), econ(price=25, margin=0.5, roas=2.5), "US", TH) is None
    assert hard_filter(o, fr(days=12), econ(price=120, margin=0.5, roas=2.5), "US", TH) is None
    assert hard_filter(o, fr(days=12), econ(price=120.01), "US", TH) == "price band"


def test_float_noise_at_boundary_still_passes():
    assert hard_filter(offer(), fr(), econ(margin=0.49999999999999994, roas=2.5000000000000004), "US", TH) is None


def test_roas_infinite_fails_roas_not_missing():
    assert hard_filter(offer(), fr(), econ(margin=0.6, roas=float("inf")), "US", TH) == "roas"


def test_brazil_uses_brl_band_and_15_days():
    o = offer(stock={"BR": 300})
    f = fr(country="BR", days=15, ships_from="BR")
    assert hard_filter(o, f, econ(price=80, country="BR"), "BR", TH) is None
    assert hard_filter(o, f, econ(price=40, country="BR"), "BR", TH) == "price band"
    assert hard_filter(o, fr(country="BR", days=16, ships_from="BR"), econ(price=100, country="BR"), "BR", TH) == "delivery days"
    # 300 BRL passes in Brazil but would fail the US band
    assert hard_filter(o, f, econ(price=300, country="BR"), "BR", TH) is None


def test_stock_counts_only_the_ship_from_warehouse():
    o = offer(stock={"CN": 150, "US": 5000})
    assert hard_filter(o, fr(ships_from="CN"), econ(), "US", TH) == "stock"
    assert hard_filter(o, fr(ships_from="US"), econ(), "US", TH) is None


def test_stock_key_lookup_ignores_case():
    assert hard_filter(offer(stock={"cn": 500}), fr(ships_from="CN"), econ(), "US", TH) is None


def test_thresholds_are_configurable():
    strict = Thresholds(min_margin=0.7)
    assert hard_filter(offer(), fr(), econ(margin=0.6), "US", strict) == "margin"


def test_country_mismatch_is_a_caller_bug():
    with pytest.raises(ValueError):
        hard_filter(offer(), fr(country="US"), econ(country="BR"), "BR", TH)


def test_keyword_fused_to_version_number():
    kw = ["bluetooth", "battery"]
    assert keyword_excluded("Bluetooth5.0 phone stand", kw) == "bluetooth"
    assert keyword_excluded("Desk lamp 2000mAh battery", kw) == "battery"
    assert keyword_excluded("Batteryless clock", kw) is None


def guessed(base, country="US"):
    """Economics at the 3x fallback price, with 4% payment fees and 5% returns."""
    price = 3 * base
    landed = base + 0.09 * price
    return Economics(country=country, currency="USD" if country == "US" else "BRL", price=price,
                     price_source="fallback", product_cost=base - 6.0, shipping=6.0, import_tax=0.0, icms=0.0,
                     payment_fees=0.04 * price, returns=0.05 * price, landed_cost=landed,
                     contribution=price - landed, margin=1 - landed / price, break_even_roas=price / (price - landed))


def test_guessed_price_band_uses_the_lowest_price_that_meets_the_margin():
    # $45 landed: 3x guesses $135, over the $120 cap, but $110 already gives the 50% margin
    assert hard_filter(offer(), fr(), guessed(45.0), "US", TH) is None
    # $50 landed needs $122 for 50%: no price inside the band works
    assert hard_filter(offer(), fr(), guessed(50.0), "US", TH) == "price band"


def test_confirmed_price_outside_the_band_still_fails():
    assert hard_filter(offer(), fr(), econ(price=135.0), "US", TH) == "price band"
