# Less Commodity Candidates Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Feed the weekly run specific, newer CJ products instead of generic commodities, and keep each lead's own supplier product.

**Architecture:** `CJClient` gets a category listing and a lookup by product id. `collect` takes CJ leads from configured categories. The filter stage looks up the lead's own product and searches by name only for other leads. The grouping prompt drops commodities and seasonal goods.

**Tech Stack:** Python 3.13, httpx, pydantic v2, pytest, respx (all installed).

**Spec:** `docs/superpowers/specs/2026-12-02-less-commodity-candidates-design.md`

## Global Constraints

- Supplier cost band USD 6-30 (`cj_cost_usd = (6, 30)`); 30 newest products per category (`CJ_NEWEST = 30`); at most 3 CJ leads per candidate asked (`CJ_OWN = 3`).
- No new dependency, no new Claude call, no change to filters, caps or lists.
- `UsageLimitError` is never caught; errors go through `ctx.errors` (redacted in `collect`).
- Plain English in README and docs.

## Review Focus

1. A product whose variants include a USD 0.50 spare part: the offer uses a variant at or above the floor, or there is no offer. (Task 1)
2. A CJ category id that is wrong or empty: the run says so and the other categories still count. (Task 2)
3. Several CJ leads grouped in one candidate, the first without stock: the stocked one is used. (Task 3)
4. A CJ lead's product is gone, or CJ fails: no other product is substituted by a name search. (Task 3)
5. A title that itself holds "-p-": the product id still comes from the end of the link. (Task 1)

---

### Task 1: CJ client: category listing, product by id, cost floor

**Files:** Modify `src/pra/sources/cj.py`; test `tests/test_cj.py`.

**Produces:**
- `async CJClient.newest(category_id: str, cost: tuple[float, float], size: int = 30) -> list[tuple[str, str]]`: (title, product URL) pairs from `GET product/list` with `categoryId, minPrice, maxPrice, pageNum=1, pageSize, orderBy=createAt, sort=desc`.
- `async CJClient.product(pid: str, min_cost: float = 0) -> SupplierOffer | None`: `GET product/query`; None without a variant priced at `min_cost` or more.
- `CJClient.search(keyword, page=1, size=20, min_cost: float = 0)`: sends `startSellPrice` only when `min_cost` is set, and applies the floor to variants.
- `product_id(url: str) -> str | None`: the id in a `_product_url` link.

- [ ] Tests first: `test_cj_newest_lists_a_category_without_details`, `test_cj_product_by_id`, `test_cj_floor_skips_spare_part_variants` (variants 0.5 and 58.09, floor 6: 58.09; floor 60: None), `test_cj_search_sends_the_floor`, `test_product_id_reads_the_link` (round trip with a title holding "-p-"; None for another link).
- [ ] Run `uv run pytest tests/test_cj.py -q`: the new tests fail. Implement. Run again: all pass.

### Task 2: Collect leads from CJ categories

**Files:** Modify `src/pra/config.py`, `src/pra/stages/collect.py`, `README.md`; test `tests/test_collect.py`, `tests/test_config.py`, `tests/test_pipeline.py` (settings only).

**Consumes:** `CJClient.newest`.

**Produces:** `Settings.cj_categories: dict[str, dict[str, str]]` (product category, then CJ category name to id) and `Settings.cj_cost_usd: tuple[float, float]`. `seed_keywords` is removed.

- [ ] Tests first: leads carry provider "cj" and the note `CJ new arrival in <name> (<category>)`; the configured band is passed on; an empty category adds one error line and the next one is still read; the defaults cover the three product categories.
- [ ] Run, implement, run `uv run pytest tests/test_collect.py tests/test_config.py -q`.

### Task 3: Keep the lead's own CJ product

**Files:** Modify `src/pra/pipeline.py` (`_supply` and helpers, module docstring); test `tests/test_pipeline.py`.

**Consumes:** `CJClient.product`, `product_id`, `Settings.cj_cost_usd`.

- [ ] Tests first: a candidate from a CJ lead uses its own product and is never searched by name; the stocked one of two grouped leads wins; a product without an offer gives "no supplier"; a failing lookup gives "missing data" and counts for the breaker; a web lead's search passes the floor.
- [ ] Run, implement, run `uv run pytest tests/test_pipeline.py -q`.

### Task 4: Commodity and seasonal rule

**Files:** Modify `src/pra/filters.py` (`COMMODITY_RULE`), `src/pra/stages/normalize.py`, `src/pra/stages/collect.py` (web prompt); test `tests/test_normalize.py`, `tests/test_collect.py`.

- [ ] Tests first: both prompts contain `COMMODITY_RULE`. Implement. Run the full suite: `uv run pytest -q`.

### Task 5: Check on real data

- [ ] Read-only: `collect._cj` with the real CJ client, then `_supplies` for a sample on a temporary database. Count offers, "no supplier", failures and filter reasons.
- [ ] One real grouping call on those leads: read what was kept and what was left out, and adjust the rule if it drops good products or keeps commodities.
- [ ] Independent review of the branch, then fix what it confirms.
