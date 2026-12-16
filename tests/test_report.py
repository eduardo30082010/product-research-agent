"""Report stage: ad test, prose call and HTML/Markdown rendering."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import pytest

from fakes import FakeLLM
from pra.config import Caps, Settings
from pra.models import (
    AdTest,
    Candidate,
    CompetitorPrice,
    Economics,
    Evidence,
    Freight,
    HistoryRow,
    Pick,
    Research,
    ScoreBreakdown,
    Signals,
    SupplierOffer,
)
from pra.stages import Ctx
from pra.stages.report import make_ad_test, money, render, write_prose

TODAY = date(2026, 11, 29)
S = Settings()
SUMMARY = {
    "collected": 412,
    "filtered_out": {"margin": 37, "missing data": 12},
    "deep_dives": 9,
    "searches": 31,
    "errors": [],
}


def econ(country="US", price=40.0, contribution=20.0, price_source="competitor_median"):
    currency = "USD" if country == "US" else "BRL"
    landed = price - contribution
    return Economics(
        country=country,
        currency=currency,
        price=price,
        price_source=price_source,
        product_cost=landed * 0.4,
        shipping=landed * 0.3,
        import_tax=landed * 0.1,
        icms=0.0 if country == "US" else landed * 0.05,
        payment_fees=landed * 0.1,
        returns=landed * 0.05 if country == "BR" else landed * 0.1,
        landed_cost=landed,
        contribution=contribution,
        margin=contribution / price,
        break_even_roas=price / contribution,
    )


def pick(
    name="Posture Corrector",
    country="US",
    list_name="proven",
    price=40.0,
    contribution=20.0,
    total=70.0,
    ml_sold=None,
    evidence=None,
    image_url="https://cf.cjdropshipping.com/img/p1.jpg",
    why="",
    risks=None,
    fx=5.41,
    history_weeks=None,
):
    e = econ(country, price, contribution)
    cand = Candidate(
        id=name.lower().replace(" ", "")[:12],
        name=name,
        category="fitness",
        keywords=[name.lower()],
        sources=[Evidence(url="https://www.youtube.com/results?search_query=x", retrieved=date(2026, 11, 28), provider="youtube")],
    )
    return Pick(
        candidate=cand,
        country=country,
        list_name=list_name,
        offer=SupplierOffer(
            cj_pid="P1", cj_vid="V1", title=name, cost_usd=8.0, weight_kg=0.4,
            stock_by_country={"CN": 1200}, image_url=image_url,
            url="https://cjdropshipping.com/product/p1.html",
        ),
        freight=Freight(country=country, cost_usd=6.0, days_max=9, ships_from="CN"),
        economics=e,
        signals=Signals(youtube_quarters=[12, 8, 5, 3], store_count=3, ml_sold=ml_sold,
                        first_seen=date(2025, 12, 1), providers={"cj", "youtube"}, history_weeks=history_weeks),
        research=Research(
            demand_summary="Steady review videos.",
            risk_flags=["ad policy: health claims"],
            evidence=evidence if evidence is not None else [
                Evidence(url="https://example.com/review", retrieved=date(2026, 11, 20), provider="web", note="review roundup"),
            ],
        ),
        score=ScoreBreakdown(demand=7.5, economics=5.0, competition=7.0, supplier=8.0, risk=7.0, total=total),
        confidence="medium",
        why=why,
        risks=risks or [],
        ad_test=make_ad_test(e, fx, S),
    )


def read_both(paths):
    html, md = paths
    return html.read_text(encoding="utf-8"), md.read_text(encoding="utf-8")


def visible(text):
    """Text with HTML tags turned into spaces, so label/value checks work on both files."""
    return re.sub(r"<[^>]+>", " ", text)


def labelled(text, label, value):
    """True when `value` is the cell right after `label` (Markdown table row or HTML row)."""
    pattern = re.escape(label) + r"[\s|*]+" + re.escape(value) + r"(?=[\s|*(]|$)"
    return re.search(pattern, text) is not None


def section(md, start, end):
    """Markdown text from the `start` heading up to the next `end` heading."""
    return md.split(start, 1)[1].split(end, 1)[0]


# --- money and ad test -------------------------------------------------------

def test_money_format():
    assert money(1234.5, "USD") == "$1,234.50"
    assert money(1234.5, "BRL") == "R$1,234.50"
    assert money(-5, "USD") == "-$5.00"
    assert money(None, "BRL") == "unknown"


def test_ad_test_usd():
    ad = make_ad_test(econ("US", 40.0, 20.0), 5.41, S)
    assert ad == AdTest(budget=50, currency="USD", pass_rule=ad.pass_rule)
    assert "$20.00" in ad.pass_rule and "2,000 impressions" in ad.pass_rule


def test_ad_test_brl_rounded_to_10():
    ad = make_ad_test(econ("BR", 300.0, 140.0), 5.41, S)
    assert ad.currency == "BRL" and ad.budget == round(50 * 5.41, -1) == 270
    assert "R$140.00" in ad.pass_rule


# --- render ------------------------------------------------------------------

def test_numbers_come_from_data(tmp_path):
    html, md = read_both(render([pick(contribution=20.0, price=40.0)], SUMMARY, [], tmp_path, TODAY, S))
    for text in (visible(html), md):
        # Labelled cells: landed cost is also $20.00 and two fees are $2.00, so a bare
        # substring check would pass whatever profit or ROAS rendered as.
        assert labelled(text, "Selling price", "$40.00")
        assert labelled(text, "Profit per order", "$20.00")
        assert labelled(text, "Margin", "50.0%")
        assert labelled(text, "Break-even ROAS", "2.00")
        assert "412" in text and "37" in text  # run summary counts


def test_break_even_roas_is_price_over_profit(tmp_path):
    # price 50, profit 20: ROAS 2.50 (an inverted ratio would print 0.40)
    html, md = read_both(render([pick(price=50.0, contribution=20.0)], SUMMARY, [], tmp_path, TODAY, S))
    for text in (visible(html), md):
        assert labelled(text, "Break-even ROAS", "2.50")


def test_writes_dated_files(tmp_path):
    html, md = render([], SUMMARY, [], tmp_path, TODAY, S)
    assert html == tmp_path / "2026-11-29" / "report.html"
    assert md == tmp_path / "2026-11-29" / "report.md"
    assert html.exists() and md.exists()


def test_unknown_shown(tmp_path):
    html, md = read_both(render([pick(ml_sold=None, image_url=None)], SUMMARY, [], tmp_path, TODAY, S))
    for text in (visible(html), md):
        assert re.search(r"Mercado Livre units sold\W+unknown", text)
        assert re.search(r"Photo\W+unknown", text)


def test_empty_list_note(tmp_path):
    html, md = read_both(render([pick(list_name="emerging")], SUMMARY, [], tmp_path, TODAY, S))
    for text in (html, md):
        assert "Only 0 products met the evidence bar" in text
        assert "Only 1 product met the evidence bar" in text
        assert "Missing evidence" in text


def test_brl_formatting(tmp_path):
    p = pick(country="BR", price=300.0, contribution=140.0, fx=5.41)
    html, md = read_both(render([p], SUMMARY, [], tmp_path, TODAY, S))
    for text in (html, md):
        assert "R$300.00" in text and "R$140.00" in text
        assert "R$270.00" in text  # ad budget = round(50 x 5.41, -1)


def test_no_secret_in_output(tmp_path, monkeypatch):
    monkeypatch.setenv("CJ_API_KEY", "cj_secret_value_123")
    monkeypatch.setenv("YOUTUBE_API_KEY", "AIzaYoutubeKey987")
    summary = dict(SUMMARY, errors=[
        "cj: 401 for token cj_secret_value_123",
        "youtube: 403 https://www.googleapis.com/youtube/v3/search?key=AIzaYoutubeKey987&q=x",
    ])
    ev = [Evidence(url="https://www.googleapis.com/youtube/v3/search?q=a&key=AIzaYoutubeKey987",
                   retrieved=TODAY, provider="youtube")]
    html, md = read_both(render([pick(evidence=ev)], summary, [], tmp_path, TODAY, S))
    for text in (html, md):
        assert "cj_secret_value_123" not in text
        assert "AIzaYoutubeKey987" not in text
        assert "REDACTED" in text


def test_token_query_param_redacted_without_env(tmp_path, monkeypatch):
    monkeypatch.delenv("ML_REFRESH_TOKEN", raising=False)
    summary = dict(SUMMARY, errors=["ml: 401 https://api.mercadolibre.com/x?access_token=APP_USR-zz99&q=1"])
    html, md = read_both(render([], summary, [], tmp_path, TODAY, S))
    for text in (html, md):
        assert "APP_USR-zz99" not in text and "access_token=REDACTED" in text


def test_infinite_roas_is_not_a_number(tmp_path):
    p = pick()
    p = p.model_copy(update={"economics": p.economics.model_copy(update={"break_even_roas": float("inf")})})
    html, md = read_both(render([p], SUMMARY, [], tmp_path, TODAY, S))
    for text in (html, md):
        assert "no profit at this price" in text and "inf" not in text.replace("info", "")


def test_lists_sorted_by_total_and_capped(tmp_path):
    picks = [pick(name=f"Item {chr(65 + i)}", total=float(10 * i)) for i in range(7)]
    _, md = read_both(render(picks, SUMMARY, [], tmp_path, TODAY, S))
    shown = re.findall(r"Item [A-G]", md.split("## Brazil")[0])
    order = list(dict.fromkeys(shown))
    assert order == ["Item G", "Item F", "Item E", "Item D", "Item C"]
    assert "Item B" not in md and "Item A" not in md


def test_render_requires_settings(tmp_path):
    # No silent default cap: a caller that forgets Settings fails loudly.
    with pytest.raises(TypeError):
        render([], SUMMARY, [], tmp_path, TODAY)


def test_list_cap_comes_from_settings(tmp_path):
    two = Settings(caps=Caps(picks_per_list=2))
    picks = [pick(name=f"Item {chr(65 + i)}", total=float(10 * i)) for i in range(4)]
    _, md = read_both(render(picks, SUMMARY, [], tmp_path, TODAY, two))
    us_proven = section(md, "### Proven and rising", "### Emerging")
    assert list(dict.fromkeys(re.findall(r"Item [A-D]", us_proven))) == ["Item D", "Item C"]
    assert "Item B" not in md and "Item A" not in md
    assert "met the evidence bar" not in us_proven  # 2 picks fill a list capped at 2


def test_short_list_note_uses_settings_cap(tmp_path):
    three = Settings(caps=Caps(picks_per_list=3))
    picks = [pick(name="Item A", total=50.0), pick(name="Item B", total=60.0)]
    html, md = read_both(render(picks, SUMMARY, [], tmp_path, TODAY, three))
    us_proven = section(md, "### Proven and rising", "### Emerging")
    assert "Only 2 products met the evidence bar" in us_proven
    one = Settings(caps=Caps(picks_per_list=1))
    _, md = read_both(render(picks, SUMMARY, [], tmp_path, TODAY, one))
    us_proven = section(md, "### Proven and rising", "### Emerging")
    assert "met the evidence bar" not in us_proven and "Item A" not in us_proven


def test_html_autoescape_and_safe_links(tmp_path):
    ev = [Evidence(url="javascript:alert(1)", retrieved=TODAY, provider="web", note="<b>x</b>")]
    p = pick(name="<script>alert(1)</script>", evidence=ev)
    html, _ = read_both(render([p], SUMMARY, [], tmp_path, TODAY, S))
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
    assert 'href="javascript:' not in html
    assert "<b>x</b>" not in html


def test_evidence_links_with_retrieved_date(tmp_path):
    html, md = read_both(render([pick()], SUMMARY, [], tmp_path, TODAY, S))
    for text in (html, md):
        assert "https://example.com/review" in text and "2026-11-20" in text
        assert "https://www.youtube.com/results?search_query=x" in text and "2026-11-28" in text
        assert "https://cjdropshipping.com/product/p1.html" in text


def test_history_and_summary_sections(tmp_path):
    row = HistoryRow(
        pick_name="Old Pick", country="BR", age_weeks=4,
        then=Signals(youtube_quarters=[6, 2, 1, 0], store_count=2, ml_sold=150),
        now=Signals(youtube_quarters=None, store_count=5, ml_sold=None),
        stock_now=None,
    )
    summary = dict(SUMMARY, errors=["mercadolivre: 403 trends unavailable"])
    html, md = read_both(render([], summary, [row], tmp_path, TODAY, S))
    for text in (html, md):
        assert "Old Pick" in text and "150" in text
        assert "missing data" in text and "12" in text
        assert "mercadolivre: 403 trends unavailable" in text


def test_us_proven_note_promises_no_more_than_own_history_does(tmp_path):
    # Review I4: own history adds a source and a demand point; it never fills a list by itself.
    _, md = read_both(render([], SUMMARY, [], tmp_path, TODAY, S))
    us_proven = section(md, "### Proven and rising", "### Emerging")
    assert "until a few months of own history exist" not in us_proven
    assert "at least 4 earlier weeks with a completed run" in us_proven
    assert "never puts a product in a list by itself" in us_proven


@pytest.mark.parametrize(("weeks", "shown"), [
    (6, "Seen in 6 earlier weeks"),
    (1, "Seen in 1 earlier week"),
    (0, "Not seen in earlier weeks"),
    (None, "unknown"),
])
def test_pick_shows_how_many_earlier_weekly_runs_saw_it(tmp_path, weeks, shown):
    html, md = read_both(render([pick(history_weeks=weeks)], SUMMARY, [], tmp_path, TODAY, S))
    for text in (visible(html), md):
        assert re.search(r"Own history\W+" + re.escape(shown) + r"\b", text), text


def test_youtube_counts_are_labelled_as_estimates(tmp_path):
    row = HistoryRow(pick_name="Old Pick", country="US", age_weeks=4, then=Signals(youtube_quarters=[6, 2, 1, 0]),
                     now=Signals(youtube_quarters=[9, 6, 2, 1]), stock_now=300)
    html, md = read_both(render([pick()], SUMMARY, [row], tmp_path, TODAY, S))
    for text in (visible(html), md):
        assert re.search(r"YouTube, estimated videos per 90 days, newest first\W+12, 8, 5, 3", text)
        assert "YouTube, estimated videos per 90 days, latest (then → now)" in text
        assert "YouTube videos per 90-day window" not in text


def researched_row(name, country="US", list_name="proven", kept=False, reason="Too many look-alike listings."):
    return {"name": name, "country": country, "list_name": list_name, "kept": kept, "reason": reason}


def test_list_emptied_by_the_critic_is_not_blamed_on_evidence(tmp_path):
    # Review I5: a list the critic emptied must not say evidence was missing.
    summary = dict(SUMMARY, researched=[researched_row("Item A"), researched_row("Item B", reason="Crowded.")])
    html, md = read_both(render([], summary, [], tmp_path, TODAY, S))
    us_proven = section(md, "### Proven and rising", "### Emerging")
    assert "2 researched for this list, all rejected by the critic (reasons below)." in us_proven
    assert "Missing evidence" not in us_proven and "met the evidence bar" not in us_proven
    us_emerging = section(md, "### Emerging", "## Brazil")
    assert "Only 0 products met the evidence bar this week." in us_emerging and "Missing evidence" in us_emerging
    assert "2 researched for this list, all rejected by the critic (reasons below)." in html


def test_short_list_with_rejections_names_both_causes(tmp_path):
    summary = dict(SUMMARY, researched=[researched_row("Posture Corrector", kept=True, reason="Survives."),
                                        researched_row("Item B")])
    _, md = read_both(render([pick()], summary, [], tmp_path, TODAY, S))
    us_proven = section(md, "### Proven and rising", "### Emerging")
    assert ("Only 1 product met the evidence bar and passed the critic this week: 2 researched for this "
            "list, 1 rejected by the critic (reasons below).") in us_proven
    assert "Missing evidence" in us_proven  # 2 researched cannot fill a list of 5


def test_researched_products_table_shows_each_verdict_and_reason(tmp_path):
    rows = [
        researched_row("Posture Corrector", kept=True, reason="Steady demand survives the case."),
        researched_row("Cable Box", country="BR", list_name="emerging", reason="Copies a <patented> design."),
    ]
    html, md = read_both(render([], dict(SUMMARY, researched=rows), [], tmp_path, TODAY, S))
    assert "| Posture Corrector | US | Proven and rising | kept | Steady demand survives the case. |" in md
    assert "| Cable Box | BR | Emerging (higher risk) | rejected | Copies a \\<patented\\> design. |" in md
    for text in (visible(html), md):
        assert "Researched products" in text
    assert "&lt;patented&gt;" in html and "<patented>" not in html
    _, md = read_both(render([], SUMMARY, [], tmp_path, TODAY, S))
    assert "No product was researched this week." in md


def test_selection_funnel_in_the_summary(tmp_path):
    funnel = {"candidates": 120, "passed_filters": 31, "with_youtube": 24, "qualified": 9, "shortlisted": 9,
              "researched": 8, "kept": 5, "picked": 4}
    html, md = read_both(render([], dict(SUMMARY, funnel=funnel), [], tmp_path, TODAY, S))
    for text in (visible(html), md):
        for label, n in (("Candidates", "120"), ("Passed the filters (product and country pairs)", "31"),
                         ("With YouTube data", "24"), ("Qualified for a list", "9"), ("Shortlisted", "9"),
                         ("Researched", "8"), ("Kept by the critic", "5"), ("Picked", "4")):
            assert re.search(re.escape(label) + r"[\s:|]+" + n + r"\b", text), label


def test_claude_usage_per_model_in_the_summary(tmp_path):
    # Spec section 11: the run summary shows Claude usage (review M10).
    usage = {
        "claude-sonnet-5-5": {"calls": 12, "input_tokens": 4200, "output_tokens": 9876,
                              "cache_read_input_tokens": 150000, "cache_creation_input_tokens": 60000},
        # A run saved before cache writes were counted has no such number.
        "claude-haiku-5-5": {"calls": 1, "input_tokens": 300, "output_tokens": 40, "cache_read_input_tokens": 0},
    }
    html, md = read_both(render([], dict(SUMMARY, usage=usage), [], tmp_path, TODAY, S))
    for text in (html, md):
        assert "Claude usage" in text
        assert "claude-sonnet-5-5: 12 calls, 214,200 tokens in (150,000 read from cache, 60,000 written to cache), 9,876 tokens out" in text
        assert "claude-haiku-5-5: 1 call, 300 tokens in (0 read from cache, 0 written to cache), 40 tokens out" in text
    html, md = read_both(render([], SUMMARY, [], tmp_path, TODAY, S))
    assert "Claude usage: none recorded" in md and "none recorded" in html


def with_prices(p, *rows, price_source="competitor_median"):
    prices = [CompetitorPrice(price=value, currency=p.economics.currency, url=url, title=title,
                              retrieved=date(2026, 11, 27)) for value, url, title in rows]
    return p.model_copy(update={
        "research": p.research.model_copy(update={"competitor_prices": prices}),
        "economics": p.economics.model_copy(update={"price_source": price_source})})


def test_pick_lists_the_public_pages_behind_its_price(tmp_path):
    p = with_prices(pick(price=47.0, contribution=26.37), (45.0, "https://shop-a.com/p", "Corrector <Pro>"),
                    (49.0, "https://shop-b.com/p", ""))
    html, md = read_both(render([p], SUMMARY, [], tmp_path, TODAY, S))
    for text in (visible(html), md):
        assert "median of 2 competitor prices found on public pages" in text
        assert "$45.00" in text and "$49.00" in text and "2026-11-27" in text
        assert "estimated" not in text.split("Score breakdown")[0].split("Posture Corrector", 1)[1]
    assert 'href="https://shop-a.com/p"' in html and 'href="https://shop-b.com/p"' in html
    assert "Corrector &lt;Pro&gt;" in html and "Corrector <Pro>" not in html
    assert "](https://shop-a.com/p)" in md and "Corrector \\<Pro\\>" in md


def test_pick_with_an_estimated_price_says_so(tmp_path):
    # One site is not a confirmed price: the page is shown as evidence, not as the price source.
    p = with_prices(pick(list_name="emerging"), (45.0, "https://shop-a.com/p", "Corrector"), price_source="fallback")
    html, md = read_both(render([p], SUMMARY, [], tmp_path, TODAY, S))
    for text in (visible(html), md):
        assert "estimated: 3 x cost" in text
        assert "found on public pages" not in text


def test_pick_priced_from_stores_or_mercado_livre_points_to_its_evidence(tmp_path):
    html, md = read_both(render([pick()], SUMMARY, [], tmp_path, TODAY, S))
    for text in (visible(html), md):
        assert "median competitor price; see evidence links" in text
        assert "found on public pages" not in text


def dropped_row(name, reason="no confirmed competitor price", **kw):
    return {**researched_row(name, kept=None, reason=reason, **kw), "dropped": True}


def test_list_emptied_at_repricing_says_so(tmp_path):
    summary = dict(SUMMARY, researched=[dropped_row("Item A"), dropped_row("Item B", reason="margin")])
    _, md = read_both(render([], summary, [], tmp_path, TODAY, S))
    us_proven = section(md, "### Proven and rising", "### Emerging")
    assert ("2 researched for this list, all dropped at repricing: no competitor price was confirmed on public pages, "
            "or the product failed the filters at the confirmed price (reasons below).") in us_proven
    assert "Missing evidence" not in us_proven and "critic" not in us_proven


def test_list_emptied_by_repricing_and_the_critic_names_both(tmp_path):
    summary = dict(SUMMARY, researched=[dropped_row("Item A"), researched_row("Item B"), researched_row("Item C")])
    _, md = read_both(render([], summary, [], tmp_path, TODAY, S))
    us_proven = section(md, "### Proven and rising", "### Emerging")
    assert ("3 researched for this list: 1 dropped at repricing, 2 rejected by the critic (reasons below)."
            ) in us_proven


def test_short_list_names_the_items_dropped_at_repricing(tmp_path):
    summary = dict(SUMMARY, researched=[researched_row("Posture Corrector", kept=True, reason="Survives."),
                                        dropped_row("Item B")])
    _, md = read_both(render([pick()], summary, [], tmp_path, TODAY, S))
    us_proven = section(md, "### Proven and rising", "### Emerging")
    assert ("Only 1 product met the evidence bar and passed the critic this week: 2 researched for this list, "
            "1 dropped at repricing (reasons below).") in us_proven


def test_repricing_in_the_run_summary(tmp_path):
    summary = dict(SUMMARY, researched=[dropped_row("Item <A>")],
                   repriced_out={"margin (at the confirmed competitor price)": 1, "no confirmed competitor price": 3},
                   web_prices={"accepted": 5, "rejected": {"wrong currency": 1, "price not on that page": 2}})
    html, md = read_both(render([], summary, [], tmp_path, TODAY, S))
    assert "| Item \\<A\\> | US | Proven and rising | dropped at repricing | no confirmed competitor price |" in md
    assert "- Dropped at repricing: 4" in md and "  - no confirmed competitor price: 3" in md
    line = "5 accepted, 3 rejected (price not on that page: 2, wrong currency: 1)"
    assert f"- Competitor prices from public pages: {line}" in md and line in html
    assert re.search(r"Dropped at repricing\s+4\b", visible(html))
    assert re.search(r"no confirmed competitor price\s+3\b", visible(html))


def test_prose_and_risks_rendered(tmp_path):
    p = pick(why="Buyers keep reviewing it.", risks=["Look-alike listings"])
    html, md = read_both(render([p], SUMMARY, [], tmp_path, TODAY, S))
    for text in (html, md):
        assert "Buyers keep reviewing it." in text and "Look-alike listings" in text


def test_risks_fall_back_to_research_flags(tmp_path):
    html, md = read_both(render([pick(risks=[])], SUMMARY, [], tmp_path, TODAY, S))
    for text in (html, md):
        assert "ad policy: health claims" in text


# --- write_prose -------------------------------------------------------------

def ctx_with(replies):
    return Ctx(settings=S, conn=None, run_id=1, llm=FakeLLM(replies), http=None, cj=None,
               ml=None, today=TODAY, fx=5.41)


def prose_reply(items):
    return json.dumps({"items": items})


async def test_write_prose_one_opus_call():
    picks = [pick(name="Posture Corrector"), pick(name="Cable Box", country="BR")]
    ctx = ctx_with([prose_reply([
        {"ref": "p0", "why": "Steady interest and few rivals.", "risks": ["Health claims in ads"]},
        {"ref": "p1", "why": "Desk setups keep trending.", "risks": []},
    ])])
    out = await write_prose(ctx, picks)
    raw = ctx.llm.raw
    assert raw.calls == 1 and raw.models == ["claude-opus-5-5"] and raw.tools == [[]]
    assert "do not state any numbers" in raw.prompts[0].lower()
    assert out[0].why == "Steady interest and few rivals." and out[0].risks == ["Health claims in ads"]
    assert out[1].why == "Desk setups keep trending."
    assert out[0].economics == picks[0].economics  # numbers untouched


async def test_write_prose_invalid_reply_keeps_picks():
    picks = [pick()]
    ctx = ctx_with(["not json", "still not json"])
    out = await write_prose(ctx, picks)
    assert ctx.llm.raw.calls == 2
    assert out == picks and out[0].why == ""


async def test_write_prose_drops_sentences_with_numbers():
    picks = [pick(name="3-in-1 Cable Box")]
    ctx = ctx_with([prose_reply([{
        "ref": "p0",
        "why": "It sells 500 units a week. The 3-in-1 design saves space. Buyers like it.",
        "risks": ["Margin falls below 40%", "Copycat listings"],
    }])])
    out = await write_prose(ctx, picks)
    assert out[0].why == "The 3-in-1 design saves space. Buyers like it."
    assert out[0].risks == ["Copycat listings"]


async def test_write_prose_no_picks_no_call():
    ctx = ctx_with([])
    assert await write_prose(ctx, []) == []
    assert ctx.llm.raw.calls == 0


def test_heading_levels_never_skip(tmp_path):
    """Screen readers navigate by heading level: no heading may be more than one level below the last."""
    import re

    html, _ = read_both(render([pick(contribution=20.0, price=40.0)], SUMMARY, [], tmp_path, TODAY, S))
    levels = [int(n) for n in re.findall(r"<h([1-6])\b", html)]
    assert levels and levels[0] == 1
    for before, after in zip(levels, levels[1:]):
        assert after <= before + 1, f"heading jumps from h{before} to h{after}: {levels}"


def test_pick_heading_shows_id(tmp_path):
    p = pick()
    html, md = read_both(render([p], SUMMARY, [], tmp_path, TODAY, S, pick_ids={(p.candidate.id, p.country): 42}))
    assert "#### 1. Posture Corrector (pick 42)" in md and "1. Posture Corrector (pick 42)</h4>" in html
    html, md = read_both(render([p], SUMMARY, [], tmp_path, TODAY, S))
    assert "(pick" not in md and "(pick" not in html
