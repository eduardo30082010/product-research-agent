# Deep Research Command Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `uv run pra deep [pick_id]` lists recent picks, or researches one pick's sellers (eBay with sold counts, a wider shop search) and reports prices, economics at the median and eBay revenue per month.

**Architecture:** A new `src/pra/deep.py` reuses the eBay client, the daily price check (made to take its limits as parameters), `compute_economics` and the report's Jinja environment. The daily run changes in one place: picks are saved before the report renders, so each pick heading shows its id.

**Tech Stack:** Python 3, httpx, pydantic, jinja2, pytest (`uv run pytest`).

**Spec:** `docs/superpowers/specs/2026-12-15-deep-research-command-design.md`

## Global Constraints

- Claude only through `ctx.llm` (Pro sign-in), never `ANTHROPIC_API_KEY`; no paid API.
- No eBay username is written to any file or the database; eBay sellers are numbered per product (seller 1, seller 2).
- Every price and sold count links to its listing or page; a value not read is "unknown".
- Deep limits: eBay search `limit=200`, up to 30 eBay sellers opened, 3 web searches, 20 shop pages, 20 shop prices.
- Months listed = days since `itemCreationDate` / 30.44, floor 1.0.
- Exit codes of `pra deep`: 0 report written (or list shown), 2 unknown pick id, 75 usage limit, 1 anything else.
- The daily run's behaviour and prompts stay the same except the pick id in headings.
- Secrets never printed. Commit only when the owner asks: no per-task commits in this plan.

## Review Focus

- A pick whose freight cost is unknown, or a BR pick whose run has no exchange rate: `compute_economics` returns None or NaN; the report says "unknown", no crash.
- A getItem answer without `estimatedSoldQuantity`, without `itemCreationDate`, with a creation date in the future, or without `price` (variation listings): sold or revenue "unknown", the summary price is used, no crash.
- No accepted price at all (eBay down and the Claude call failed): average, median and economics "unknown", report still written, exit 0.
- An eBay seller whose username appears in a listing title or URL: the written HTML/MD must still not contain the username field value.
- Running `pra deep` twice on one day overwrites that day's files instead of failing.

---

### Task 1: eBay client: wider search and item sales

**Files:**
- Modify: `src/pra/sources/ebay.py`
- Test: `tests/test_ebay.py`

**Interfaces:**
- Produces: `Listing.item_id: str = ""` (from the summary's `itemId`); `EbayClient.search(query: str, limit: int = LIMIT) -> list[Listing]`; `@dataclass(frozen=True) class ItemSales: sold: int | None; created: date | None; price: float | None`; `EbayClient.item(item_id: str) -> ItemSales` (GET `buy/browse/v1/item/{item_id}`, same bearer/401-retry as `search`, raises `http.SourceError` on failure).

- [ ] **Step 1: Write the failing tests** in `tests/test_ebay.py` (extend `FakeEbay` to answer `/buy/browse/v1/item/...`):
  - `test_search_sends_limit`: `await client.search("x", limit=200)` → request param `limit == "200"`; default call still sends `str(LIMIT)`.
  - `test_listing_keeps_item_id`: a summary with `"itemId": "v1|123|0"` → `listing.item_id == "v1|123|0"`.
  - `test_item_reads_sold_created_price`: item JSON `{"estimatedAvailabilities": [{"estimatedSoldQuantity": 1512}], "itemCreationDate": "2026-02-10T08:12:55.000Z", "price": {"value": "7.99", "currency": "USD"}}` → `ItemSales(1512, date(2026, 2, 10), 7.99)`.
  - `test_item_missing_fields_are_none`: `{}` → `ItemSales(None, None, None)`; a non-USD price → `price is None`.
- [ ] **Step 2: Run** `uv run pytest tests/test_ebay.py -v` → new tests FAIL.
- [ ] **Step 3: Implement** in `src/pra/sources/ebay.py`. `item()` sums `estimatedSoldQuantity` over `estimatedAvailabilities` entries that have an int; none → None. Update the module docstring with the getItem call.
- [ ] **Step 4: Run** `uv run pytest tests/test_ebay.py -v` → PASS.

### Task 2: Price check with limits as parameters

**Files:**
- Modify: `src/pra/pricecheck.py` (`read_prices`), `src/pra/stages/research.py` (`_check_price`, `PRICE_PROMPT`)
- Test: `tests/test_pricecheck.py`, `tests/test_research.py`

**Interfaces:**
- Produces: `read_prices(client, rows, country, searched, today, *, max_pages: int = MAX_PAGES, max_prices: int = MAX_PRICES)`; in research.py `async def shop_prices(ctx, it: ShortlistItem, *, searches: int = PRICE_SEARCHES, max_pages: int = MAX_PAGES, max_prices: int = MAX_PRICES) -> tuple[list[CompetitorPrice], dict[str, int]] | None` (None = the Claude call failed; it charges `ctx.searches_left` like today). `_check_price` calls it with the defaults. `PRICE_PROMPT` says "Use exactly {searches} web search{plural}" so 1 still reads "1 web search".

- [ ] **Step 1: Write the failing tests:**
  - `test_read_prices_takes_limits` (test_pricecheck.py): 3 good rows, `max_pages=2` → only 2 pages opened; `max_prices=1` → 1 price kept.
  - `test_shop_prices_wider` (test_research.py): `shop_prices(ctx, item, searches=3, max_pages=20, max_prices=20)` with a FakeLLM reply → prompt contains "Use exactly 3 web searches" and "up to 20 shop pages"; `ctx.searches_left` drops by the reply's searches.
  - The existing research tests stay green unchanged (the daily prompt for 1 search reads as before).
- [ ] **Step 2: Run** `uv run pytest tests/test_pricecheck.py tests/test_research.py -v` → new tests FAIL.
- [ ] **Step 3: Implement.** Move the Claude call and `read_prices` out of `_check_price` into `shop_prices`; `_check_price` keeps the eBay-first logic and builds `Researched` exactly as now.
- [ ] **Step 4: Run** the same command → PASS.

### Task 3: Pick ids in the daily report and Telegram summary

**Files:**
- Modify: `src/pra/pipeline.py:630-640` (save picks before `render`), `src/pra/stages/report.py` (`render`, `build_view`, `_pick_view`), `src/pra/templates/report.md.j2:21`, `src/pra/templates/report.html.j2:73`
- Test: `tests/test_report.py`, `tests/test_notify.py`, `tests/test_pipeline.py`

**Interfaces:**
- Produces: `render(picks, summary, history, out_dir, today, settings, pick_ids: dict[tuple[str, str], int] | None = None)`; key `(pick.candidate.id, pick.country)`. Headings: md `#### 1. Name (pick 42)`, html `<h4>1. Name (pick 42)</h4>`; without an id, unchanged.

- [ ] **Step 1: Write the failing tests:**
  - `test_pick_heading_shows_id` (test_report.py): render with `pick_ids={(p.candidate.id, p.country): 42}` → md contains `#### 1. {name} (pick 42)` and html contains `(pick 42)`; without `pick_ids` the heading has no "(pick".
  - `test_summary_keeps_pick_id` (test_notify.py): `summary()` of md with `#### 1. Foam Roller (pick 42)` → line `  Proven: 1 (Foam Roller (pick 42))` (use the list title in the fixture).
  - `test_report_shows_saved_pick_ids` (test_pipeline.py): after a full fake run, every `(pick N)` in report.md is an id in the `picks` table.
- [ ] **Step 2: Run** `uv run pytest tests/test_report.py tests/test_notify.py tests/test_pipeline.py -v` → new tests FAIL.
- [ ] **Step 3: Implement.** In pipeline, loop `db.save_pick` first, collect the ids, then `render(..., pick_ids=ids)`. Keep the existing comment's point (upsert, a resumed run stores each pick once) and update its wording to the new order.
- [ ] **Step 4: Run** the same command → PASS.

### Task 4: Pick lookup in the database

**Files:**
- Modify: `src/pra/db.py`
- Test: `tests/test_db.py`

**Interfaces:**
- Produces: `pick_by_id(conn, pick_id: int) -> tuple[int, StoredPick] | None` (run_id, stored pick); `picks_since(conn, since: date) -> list[StoredPick]` ordered by `saved_on` desc, then id desc.

- [ ] **Step 1: Write the failing tests:** `test_pick_by_id` (saved pick round-trips with its run id; unknown id → None), `test_picks_since` (a pick saved 20 days ago is left out of `since = today - 14 days`; newest first).
- [ ] **Step 2: Run** `uv run pytest tests/test_db.py -v` → FAIL.
- [ ] **Step 3: Implement** both next to `picks_aged`.
- [ ] **Step 4: Run** → PASS.

### Task 5: The deep research and its report

**Files:**
- Create: `src/pra/deep.py`, `src/pra/templates/deep.html.j2`, `src/pra/templates/deep.md.j2`
- Test: `tests/test_deep.py`

**Interfaces:**
- Consumes: Task 1 `EbayClient.search(limit=)`, `.item()`, `ItemSales`; Task 2 `shop_prices`; Task 4 `pick_by_id`; `compute_economics`, `lists_product`, `research._NOT_ONE_ITEM`, `report._environment`, `report.money`, `report.redact`.
- Produces:
  - `@dataclass EbaySeller: number: int; url: str; title: str; price: float; sold: int | None; listed_since: date | None; units_month: float | None; revenue_month: float | None`
  - `def sales_per_month(sold: int | None, created: date | None, price: float, today: date) -> tuple[float | None, float | None]` (units, revenue)
  - `async def ebay_sellers(ctx, pick: Pick) -> list[EbaySeller]` (US only, else []; search `limit=200`; one per seller, first 30 matches; getItem each; usernames kept in a local set only; a getItem failure leaves that seller's sold fields None and adds one `ctx.errors` line)
  - `async def deep_research(ctx, stored: StoredPick, out_dir: Path) -> tuple[Path, Path]` writing `out_dir/deep/<today>-pick-<id>.html|.md`
  - `def deep_summary(md_text: str) -> str` for Telegram: pick name, median price, profit per order, eBay units/month total.

- [ ] **Step 1: Write the failing tests** in `tests/test_deep.py` (FakeEbayClient with `search(query, limit)` and `item(id)`; FakeLLM from `tests/fakes.py`; a `Pick` built like the report tests build one):
  - `test_sales_per_month`: sold 1512, created 2026-02-10, price 7.99, today 2026-12-15 → units `1512 / (308/30.44)` ≈ 149.4 (assert `pytest.approx`), revenue = units × 7.99; created 5 days ago → months floor 1 → units == sold; sold None → (None, None); created None → (None, None); created after today → months floor 1.
  - `test_ebay_sellers_one_per_seller_max_30`: 40 matching listings from 35 sellers → 30 `EbaySeller`, numbers 1..30, `search` called with `limit=200`, `item` called 30 times.
  - `test_ebay_sellers_skip_packs_and_non_matches`: a "2 pack" title and an unrelated title are skipped.
  - `test_ebay_item_failure_is_unknown`: `item` raises `SourceError` → that seller has `sold is None`, other sellers filled, one error line.
  - `test_br_pick_has_no_ebay`: BR pick → `[]`, no search call.
  - `test_deep_report_numbers_and_no_usernames`: full `deep_research` with 2 eBay sellers ("anna", "bob") and 2 shop prices → md has median, average, "seller 1", each listing URL, profit per order at the median; neither "anna" nor "bob" in html or md; files at `deep/2026-12-15-pick-7.html` and `.md`.
  - `test_deep_without_prices_is_unknown`: eBay raises, LLM call raises → report written, median/average/economics "unknown".
  - `test_deep_unknown_freight`: pick with `freight.cost_usd=None` → economics "unknown", no crash.
  - `test_deep_summary`: `deep_summary` of a written md → contains the pick name, the median and the eBay units/month total.
- [ ] **Step 2: Run** `uv run pytest tests/test_deep.py -v` → FAIL.
- [ ] **Step 3: Implement** `src/pra/deep.py` and the two templates (same style as `report.*.j2`: links on every number, "unknown" for None, a line saying eBay sales are averages over each listing's life and Shopify revenue is not public). Price stats over eBay + shop prices: count, average, median, lowest, highest. Economics: `compute_economics(pick.offer, pick.freight, pick.country, prices, ctx.fx, ctx.settings.costs)`, shown next to `pick.economics`. Shop part: `shop_prices(ctx, shortlist_item, searches=3, max_pages=20, max_prices=20)` with a `ShortlistItem` built from the pick's fields. Write files through `redact`.
- [ ] **Step 4: Run** → PASS.

### Task 6: `pra deep` command, Telegram, `us` list removal, docs

**Files:**
- Modify: `src/pra/cli.py`, `src/pra/notify.py`, `config/competitor_stores.toml`, `README.md`
- Test: `tests/test_cli.py`, `tests/test_notify.py`

**Interfaces:**
- Consumes: Task 4 `pick_by_id`, `picks_since`; Task 5 `deep_research`, `deep_summary`.
- Produces: `notify.notify(..., html: Path | None = None, summarize=summary)`: when `html` is given it is sent instead of the newest daily report, and `summarize` reads its `.md`. `pra deep` subcommand with optional `pick_id: int`.

- [ ] **Step 1: Write the failing tests:**
  - `test_notify_sends_given_html` (test_notify.py): `html=tmp/deep/x.html` with a newer daily report present → the posted file is `x.html`'s bytes, summary from `summarize`.
  - `test_deep_lists_recent_picks` (test_cli.py): `main(["deep"])` with 2 picks in a temp db (monkeypatch `DB_PATH`) → prints both ids, dates, countries, names; exit 0.
  - `test_deep_unknown_id_exits_2`: `main(["deep", "999"])` → exit 2, one line naming the id.
  - `test_deep_usage_limit_exits_75`: `deep_research` raising `UsageLimitError` → exit 75.
- [ ] **Step 2: Run** `uv run pytest tests/test_cli.py tests/test_notify.py -v` → FAIL.
- [ ] **Step 3: Implement.** `pra deep`: load .env, `assert_plan_billing`, settings, `db.connect(DB_PATH)`, http client, `EbayClient` if keys, `Ctx(run_id=<pick's run>, fx=db.load_fx(...) or NaN, searches_left=3, llm=ClaudeLLM(), ...)`, run, print the report path, then `notify.notify(0, "deep research for pick N", REPORTS_DIR, html=path, summarize=deep_summary, url=..., secret=...)`. Delete `us = []` from `config/competitor_stores.toml` (keep `br` and `discovered`). README: Step 5 says the agent finds stores itself and `br` is optional; add a "Deep research on one pick" section with both commands, what it reports, and that Shopify revenue is not public. Update the cli module docstring.
- [ ] **Step 4: Run** the full suite `uv run pytest -q` → all PASS (previous count 760 passed, 28 skipped, plus the new tests).
- [ ] **Step 5: Live check** (owner's keys, a few cents of plan usage): `uv run pra deep` then `uv run pra deep <a US pick id>`; open the report, check the Telegram message.
