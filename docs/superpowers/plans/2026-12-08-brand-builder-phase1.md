# Brand Builder Agent, phase 1: spike and foundations — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Answer the spike's questions (spec section 13) and build the parts of the brand agent that do not depend on them: the `brand` package, its database tables and CLI, the pick brief, screenshots, inspiration-store ranking and name checks.

**Architecture:** A new `brand` package beside `pra` in the same uv project, reusing `pra.db`, `pra.http`, `pra.pricecheck` and `pra.models`. Code-only stages save their output in new tables in `data/pra.db`, so `brand build` resumes. Phase 2 (a separate plan, written after Task 6's decision) adds the Claude sessions (directions, kit, image prompts, site), the shared base theme, the Shopify upload and the Telegram messages, shaped by what the spike finds.

**Tech Stack:** Python 3.13, uv, pydantic 2, httpx, pytest + pytest-asyncio + respx, Playwright for Python (new), claude-agent-sdk (spike only in this phase), Shopify CLI (spike only, owner's machine).

**Spec:** `docs/superpowers/specs/2026-12-07-brand-builder-agent-design.md`

## Global Constraints

- Claude Pro plan only, through the Claude Agent SDK. `ANTHROPIC_API_KEY` must never be set; call `pra.config.assert_plan_billing()` before any model call.
- Free data only. No paid image API: the `design` skill's logo, icon and CIP generators are never called.
- Cost rule (`CLAUDE.md`): as little plan usage, tokens and API quota as possible, while keeping the best quality of results.
- Inspiration fetches: at most 5 stores, 2 pages each, one request per page, no retries on 429 (`pra.http.get_page`). A store that does not load is ranked on what is known.
- Evidence rule: a value that could not be found is `None` and shown as "unknown". "Unknown" is never turned into "free" or "clear".
- Secrets live only in `.env`; never in code, logs, files under `brands/` or test fixtures.
- Shopify skill telemetry stays opted out (`~/.config/shopify-ai-toolkit/opt-out`).
- Tests follow the project's flat layout: `tests/test_brand_<module>.py`. Network calls in tests are mocked with respx; no test opens a real site.

## Deviations from the spec (designer's calls, recorded here and in the spec at Task 6)

- **No change to `pra` for the handoff (spec section 6).** Picks already carry the competitor pages: Shopify store listings (`candidate.sources`, provider `shopify`), Mercado Livre listings (`candidate.sources`, provider `mercadolivre`) and price-check shop pages (`research.competitor_prices[].url`). The report cannot show pick ids because picks are saved after the report is written, so `uv run brand picks` lists them instead.
- **Mercado Livre listings are not inspiration stores.** They are marketplace pages with Mercado Livre's own layout, so nothing about a brand can be learned from them, and a listing cannot be matched to a seller's own store cheaply. They stay in the brief as demand evidence. The "Mercado Livre sold count" store signal is dropped.
- **`brand build --pick-file <path>`** builds from a pick saved as JSON. No real picks exist yet (0 in `data/pra.db`), so this is how the foundations are tried on real-looking data.
- **The brand slug is permanent** and is set before the brand has a name: `b<pick_id>-<product words>`, for example `b12-cable-organizer`. It names the folder and the `.env` keys.

## Review Focus

1. A competitor page that answers 429, times out or is not HTML: the store is kept with what is known, ranked below stores that loaded, and the build goes on. If no store loads, inspiration is empty with a note, not an error. (Task 7)
2. A pick with no competitor page: `brand build` refuses it with "pick <id> has no competitor pages to learn from" and exit code 1. (Task 9)
3. RDAP that times out, answers 5xx, or does not know the domain's TLD: availability is `None` ("unknown"), never `True`. Only HTTP 404 from RDAP means free. (Task 8)
4. Names with accents, spaces, hyphens or capitals, such as "Conforto Lar" or "Ação Fit": the domain label is lowercase ASCII letters and digits only (`confortolar`, `acaofit`). (Task 8)
5. Running `brand build` again on the same pick: finished stages are not redone, no page is fetched again, no second brand row is made. (Task 9)

---

### Task 1: The `brand` package, its tables and `brand picks`

**Files:**
- Modify: `pyproject.toml` (add `"src/brand"` to `[tool.hatch.build.targets.wheel] packages`; add script `brand = "brand.cli:main"`)
- Create: `src/brand/__init__.py`, `src/brand/models.py`, `src/brand/db.py`, `src/brand/inputs.py`, `src/brand/cli.py`
- Create: `tests/test_brand_db.py`, `tests/test_brand_inputs.py`, `tests/fixtures/brand_pick.json`
- Modify: `.gitignore` (add `brands/`)

**Interfaces:**
- Consumes: `pra.db.connect(path) -> sqlite3.Connection`, `pra.models.Pick`, `pra.models.StoredPick`, `pra.models.Evidence`.
- Produces:
  - `brand.models.CompetitorPage(url: str, provider: Literal["shopify", "mercadolivre", "pricecheck"], note: str = "")`
  - `brand.models.Market(country: Literal["US", "BR"], price: float, currency: Literal["USD", "BRL"], days_max: int | None, pick_id: int)`
  - `brand.models.Brief(slug: str, pick_ids: list[int], product_name: str, category: str, keywords: list[str], image_url: str | None, supplier_url: str, markets: list[Market], demand_summary: str, top_complaints: list[str], risk_flags: list[str], competitor_pages: list[CompetitorPage])`
  - `brand.db.connect(path: Path) -> sqlite3.Connection` (pra schema plus `BRAND_SCHEMA`)
  - `brand.db.list_picks(conn, limit: int = 20) -> list[StoredPick]` (newest first)
  - `brand.db.load_pick_group(conn, pick_id: int) -> list[tuple[int, Pick]]` (the pick and any pick of the same run and `candidate_id` in the other country; empty when `pick_id` does not exist)
  - `brand.db.create_brand(conn, slug: str, pick_ids: list[int]) -> None` (no-op when the slug exists)
  - `brand.db.save_stage(conn, slug: str, stage: str, value: BaseModel) -> None`, `brand.db.load_stage(conn, slug: str, stage: str, model: type[T]) -> T | None`
  - `brand.db.brands(conn) -> list[tuple[str, str | None]]` (slug, last saved stage)
  - `brand.inputs.competitor_pages(pick: Pick) -> list[CompetitorPage]`
  - `brand.inputs.slug_for(pick_id: int, product_name: str) -> str`
  - `brand.inputs.brief_from(group: list[tuple[int, Pick]], slug: str) -> Brief`

`BRAND_SCHEMA`:

```sql
CREATE TABLE IF NOT EXISTS brands (
    slug TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    pick_ids TEXT NOT NULL            -- JSON list of ints
);
CREATE TABLE IF NOT EXISTS brand_stages (
    slug TEXT NOT NULL REFERENCES brands(slug),
    stage TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    json TEXT NOT NULL,
    PRIMARY KEY (slug, stage)
);
```

- [ ] **Step 1: Write the fixture and the failing tests**

`tests/fixtures/brand_pick.json`: one `Pick` (US, proven) for "Under-Desk Cable Management Tray", with `candidate.sources` holding one `cj` evidence, two `shopify` evidences (two different stores), one `mercadolivre` evidence and one `youtube` evidence, and `research.competitor_prices` with one price whose URL is a third store. Build it once from `pra.models` in a scratch script and save `model_dump_json(indent=2)`.

`tests/test_brand_inputs.py`:
- `test_competitor_pages_keeps_store_listings_and_pricecheck_pages`: from the fixture, the providers are `["shopify", "shopify", "mercadolivre", "pricecheck"]` in that order; no `cj` or `youtube` URL.
- `test_competitor_pages_one_entry_per_url`: the same URL in `sources` and in `competitor_prices` gives one entry (the first provider wins).
- `test_slug_for`: `slug_for(12, "Under-Desk Cable Management Tray") == "b12-under-desk-cable"`; `slug_for(7, "Organizador de Gaveta Ação") == "b7-organizador-de-gaveta"`. Rule: `b<id>-` plus the first 3 words, ASCII-folded, lowercased, non-alphanumerics to `-`, repeated `-` collapsed.
- `test_brief_from_two_countries`: a group with a US pick (id 12) and a BR pick (id 13) of the same candidate gives `markets` with both countries, their own prices, currencies and `freight.days_max`, and `pick_ids == [12, 13]`.

`tests/test_brand_db.py`:
- `test_connect_adds_brand_tables_to_pra_db` (tmp path): tables `brands` and `brand_stages` exist, and `picks` still exists.
- `test_load_pick_group_finds_the_other_country`: save a run and two picks with `pra.db.save_pick` (same candidate, US and BR); `load_pick_group(conn, us_id)` returns both, the asked one first.
- `test_load_pick_group_unknown_id_is_empty`.
- `test_create_brand_twice_keeps_one_row`.
- `test_stage_round_trip`: `save_stage` a `Brief`, `load_stage` returns an equal `Brief`; saving again replaces it.

- [ ] **Step 2: Run the tests and see them fail**

Run: `uv run pytest tests/test_brand_db.py tests/test_brand_inputs.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'brand'`.

- [ ] **Step 3: Implement the package**

`competitor_pages` reads `pick.candidate.sources` with provider `shopify` or `mercadolivre`, then `pick.research.competitor_prices` as provider `pricecheck`. `brief_from` takes product facts from the first pick of the group and one `Market` per pick (price from `economics.price`, currency from `economics.currency`).

- [ ] **Step 4: Add `brand picks` to `src/brand/cli.py`**

`main(argv: list[str] | None = None) -> None` with argparse subcommands, the same structure as `pra.cli.main`. `picks` prints one line per pick: `#<id>  <saved_on>  <country>  <list_name>  <name>  (<n> competitor pages)`. With no picks it prints `No picks yet. Picks appear after a research run that selects products.` Database path: `pra`'s (`data/pra.db` under the project root, as `pra.pipeline` resolves it).

- [ ] **Step 5: Run the tests and see them pass**

Run: `uv sync && uv run pytest tests/test_brand_db.py tests/test_brand_inputs.py -v`
Expected: PASS. Then `uv run brand picks` prints the "No picks yet" line.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml uv.lock .gitignore src/brand tests/test_brand_db.py tests/test_brand_inputs.py tests/fixtures/brand_pick.json
git commit -m "feat(brand): package, brand tables, pick brief and brand picks"
```

---

### Task 2: Screenshots (`brand shot`)

**Files:**
- Modify: `pyproject.toml` (dependency `playwright`)
- Create: `src/brand/shots.py`, `tests/test_brand_shots.py`
- Modify: `src/brand/cli.py` (subcommand `shot`)

**Interfaces:**
- Produces:
  - `brand.shots.DESKTOP = (1440, 900)`, `brand.shots.MOBILE = (390, 844)`
  - `async brand.shots.screenshot(url: str, out: Path, *, size: tuple[int, int] = DESKTOP, password: str | None = None, timeout_s: float = 30) -> Path` (raises `brand.shots.ShotError` when the page does not load; with `password`, fills Shopify's storefront password form when it appears, then goes on)
  - CLI: `uv run brand shot <url> <out.png> [--mobile]` (exit 0 and prints the path; exit 1 and one line on `ShotError`). Phase 2's Claude sessions use this command to check their work.

- [ ] **Step 1: Write the failing tests** (`tests/test_brand_shots.py`, marked `@pytest.mark.browser`, skipped when Chromium is not installed)
- `test_screenshot_local_page_desktop`: an HTML file in `tmp_path`, `file://` URL; the PNG exists and its IHDR width and height are 1440 and 900.
- `test_screenshot_mobile_size`: width 390.
- `test_screenshot_missing_page_raises`: a `file://` path that does not exist raises `ShotError`.

- [ ] **Step 2: Run and see them fail**

Run: `uv run pytest tests/test_brand_shots.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'brand.shots'`.

- [ ] **Step 3: Implement with `playwright.async_api`** (Chromium, a new context per call, `viewport=size`, `wait_until="networkidle"` capped by `timeout_s`, not full page). Register the `browser` marker in `pyproject.toml`.

- [ ] **Step 4: Install Chromium and run the tests**

Run: `uv sync && uv run playwright install chromium && uv run pytest tests/test_brand_shots.py -v`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml uv.lock src/brand/shots.py src/brand/cli.py tests/test_brand_shots.py
git commit -m "feat(brand): page screenshots for inspiration and self-checks"
```

---

### Task 3: Spike A — a design session on the Pro plan (spec 13, items 1 and 8)

No product code. A throwaway script and a written result.

**Files:**
- Create: `scripts/spike_brand_session.py`
- Modify: `docs/spike-notes.md` (new section "Brand agent spike A")

- [ ] **Step 1: Write the script.** It calls `pra.config.assert_plan_billing()`, then runs one `claude_agent_sdk.query` with `model="claude-sonnet-5-5"`, `max_turns=25`, `allowed_tools=["Skill", "Read", "Write", "Bash"]`, `permission_mode="acceptEdits"`, and `cwd` a fresh folder under `brands/_spike/`. Prompt: "Use the logo-design skill. Design a wordmark SVG for a fictional home-organisation brand called Nook & Fold. Save it as logo.svg. Then run `uv run brand shot file://<abs path>/logo.svg shot.png` and look at shot.png. Fix anything the 16 px test fails." It records: every tool name used (was `Skill` called, with which skill name), the files written, the `ResultMessage.usage`, the wall time, and any permission or hook messages.

- [ ] **Step 2: Run variant P (project skills).** Copy `logo-design` from `~/.claude/skills` into `brands/_spike/.claude/skills/` and pass `setting_sources=["project"]`.

Run: `uv run python scripts/spike_brand_session.py --variant P`
Pass: `Skill` was called with `logo-design`, `logo.svg` parses as SVG, `shot.png` exists, no prompt waited for input.

- [ ] **Step 3: Run variant U (user skills)** only if P fails: `setting_sources=["user"]`. Note any user hooks that fired (caveman, ponytail, claude-mem): they add tokens to every brand session and change the session's behaviour.

- [ ] **Step 4: Write the result** in `docs/spike-notes.md`: which variant works, tool calls, tokens in and out, the share of the 5-hour limit used if visible, and the verdict: **sessions work** (phase 2 keeps approach C) or **fallback** (spec section 5: creative steps become the owner-run `/brand-builder` skill).

- [ ] **Step 5: Commit**

```bash
git add scripts/spike_brand_session.py docs/spike-notes.md
git commit -m "spike(brand): design session with skills on the Pro plan"
```

---

### Task 4: Spike B — Shopify development store (spec 13, items 2, 3, 4)

The owner does steps 1 and 4 by hand; the agent does the rest.

**Files:**
- Create: `scripts/spike_shopify.py`
- Modify: `docs/spike-notes.md` (section "Brand agent spike B"), `.env.example` (add `BRAND_SPIKE_SHOPIFY_STORE=`, `BRAND_SPIKE_SHOPIFY_TOKEN=`, `BRAND_SPIKE_STOREFRONT_PASSWORD=` with empty values)

- [ ] **Step 1 (owner): create the store and its token.** Create a free Shopify Partner account, then a development store. In the store admin: Settings > Apps > Develop apps > create a custom app with Admin API scopes `read_themes, write_themes, read_products, write_products, read_online_store_pages, write_online_store_pages, read_translations, write_translations, read_markets, write_markets, read_locales, write_locales`. Install it and put the store domain, the token and the storefront password in `.env` under the three `BRAND_SPIKE_*` names.

- [ ] **Step 2: Install Shopify CLI and push Dawn.**

Run: `npm install -g @shopify/cli` (a global install; tell the owner before running it), then `git clone --depth 1 https://github.com/Shopify/dawn brands/_spike/dawn` and `shopify theme push --unpublished --path brands/_spike/dawn --store <store>`.
Pass: the CLI prints a preview URL. Record Dawn's licence terms from its `LICENSE` file.

- [ ] **Step 3: Write and run `scripts/spike_shopify.py`.** With `httpx` and the token, against Admin GraphQL `2026-10`: read `shop { plan { displayName partnerDevelopment } }`; add locale `pt-BR`; create a market for Brazil (BRL) beside the US; create one product; try a fixed BRL price for it in the Brazil market (`priceListFixedPricesAdd` on the market's price list); register one Portuguese translation (`translationsRegister`). Then `uv run brand shot <preview url> brands/_spike/preview.png --password` using the storefront password.
Pass: every step's answer recorded, with errors quoted exactly.

- [ ] **Step 4 (owner): payments for Brazil.** In the store admin, Settings > Payments: is Shopify Payments offered for a Brazilian business? Which providers are listed (Mercado Pago, Pagar.me)? Write it down.

- [ ] **Step 5: Write the result** in `docs/spike-notes.md`: theme push works, preview screenshot works with the password, which Markets features work on a development store, which ones the owner's chosen paid plan has (from Shopify's plan page, link and date), and the Brazil payment options.

- [ ] **Step 6: Commit** (never the token)

```bash
git add scripts/spike_shopify.py docs/spike-notes.md .env.example
git commit -m "spike(brand): Shopify development store, Markets and preview"
```

---

### Task 5: Spike C — free web checks (spec 13, items 5, 6, 7)

**Files:**
- Create: `scripts/spike_brand_web.py`
- Modify: `docs/spike-notes.md` (section "Brand agent spike C")

- [ ] **Step 1: RDAP.** `https://rdap.org/domain/<d>` (follow redirects) for `google.com`, `<random 14 letters>.com`, `globo.com.br` and `<random 14 letters>.com.br`. Pass: registered domains answer 200 with an `events[]` entry `eventAction == "registration"`; free ones answer 404.

- [ ] **Step 2: Trademarks.** Find out, with links and dates, whether USPTO and INPI offer a free search that code may call (an API or a page made for machines, within their terms). Do not scrape a page that forbids it. Record each office as "callable from code" or "search link only", with the search link to give the owner.

- [ ] **Step 3: 429 with a browser.** For the 3 stores in `config/competitor_stores.toml`, one product page each: one `pra.http.get_page` request, then one `brand shot`. Record each status. Pass: we know whether Playwright gets pages `httpx` does not.

- [ ] **Step 4: Write the result and commit.**

```bash
git add scripts/spike_brand_web.py docs/spike-notes.md
git commit -m "spike(brand): RDAP, trademark sources and shop 429s"
```

---

### Task 6: Spike decision (gate)

**Files:**
- Modify: `docs/superpowers/specs/2026-12-07-brand-builder-agent-design.md` (sections 5, 6, 8, 13, 14 as the results require; add the deviations listed at the top of this plan)

- [ ] **Step 1: Summarise the three spike sections** for the owner in a few lines: sessions or fallback, Shopify features available, trademark sources, 429 behaviour, measured usage.
- [ ] **Step 2: Update the spec** with the results and the deviations, and get the owner's approval.
- [ ] **Step 3: Commit.**

```bash
git add docs/superpowers/specs/2026-12-07-brand-builder-agent-design.md
git commit -m "docs(brand): spike results and phase 1 deviations in the design"
```

Tasks 7 to 9 do not depend on the spike's verdict and may run before it. Phase 2's plan is written after this gate.

---

### Task 7: Inspiration signals and ranking

**Files:**
- Modify: `src/pra/pricecheck.py` (make two helpers public: `ld_blocks(text: str) -> list[object]`, the parsed JSON of every `application/ld+json` block, broken blocks skipped; and `ld_products(data: object) -> list[dict]`, today's `_products` renamed. `page_price` uses both; its tests stay green)
- Create: `src/brand/inspiration.py`, `tests/test_brand_inspiration.py`
- Modify: `src/brand/models.py`

**Interfaces:**
- Consumes: `pra.http.get_page`, `pra.http.make_client`, `pra.http.SourceError`, `pra.pricecheck.site_of`, `pra.pricecheck.ld_blocks`, `pra.pricecheck.ld_products`, `brand.shots.screenshot`, `brand.models.Brief`, `CompetitorPage`.
- Produces:
  - `brand.models.StoreSignals(site: str, home_url: str, product_url: str | None, reviews: int | None, domain_created: date | None, catalog_size: int | None, loaded: bool, shots: list[str] = [])`
  - `brand.models.Inspiration(stores: list[StoreSignals], note: str = "")`
  - `brand.inspiration.review_count(html: str) -> int | None` (`aggregateRating.reviewCount`, else `ratingCount`, from a Product node; strings like `"1,234"` parse to 1234; the largest when several products; `None` when none)
  - `async brand.inspiration.domain_created(client, site: str) -> date | None` (RDAP via `https://rdap.org/domain/<site>`)
  - `async brand.inspiration.catalog_size(client, home_url: str) -> int | None` (one `GET /products.json?limit=250`; the count of `products`; `None` on any failure; at most 250)
  - `brand.inspiration.rank(stores: list[StoreSignals]) -> list[StoreSignals]` (loaded stores first; then reviews, domain age, catalog size, each descending, unknown as lowest)
  - `async brand.inspiration.collect(client, brief: Brief, out_dir: Path, *, shooter=screenshot, today: date) -> Inspiration`
- Constants: `MAX_STORES = 5`, `PAGES_PER_STORE = 2`

- [ ] **Step 1: Write the failing tests**
- `test_review_count_reads_aggregate_rating`, `..._rating_count_fallback`, `..._string_with_thousands`, `..._in_graph`, `..._none_without_product`, `..._broken_json_block_is_skipped` (one broken block, one good one gives the good count).
- `test_domain_created_from_rdap` (respx: 200 with a registration event `2019-03-04T...` gives `date(2019, 3, 4)`), `test_domain_created_unknown_on_timeout` and `..._on_404` give `None`.
- `test_rank_order`: loaded with 900 reviews before loaded with 50; equal reviews ranked by older domain; a not-loaded store last.
- `test_collect_groups_by_site_and_caps_requests`: 7 sites in the brief's pages; respx counts at most `MAX_STORES * PAGES_PER_STORE` page requests plus one `products.json` and one RDAP call per kept site, and Mercado Livre pages are never fetched.
- `test_collect_store_with_429_kept_unloaded`: one site answers 429; it is in the result with `loaded=False`, ranked last, and the others are complete (Review Focus 1).
- `test_collect_no_store_loads`: every page fails; `stores` lists them unloaded and `note == "No inspiration store could be read; directions will use the brief only."`
- `test_collect_screenshots_top_stores`: a fake `shooter` records calls: home and product page, desktop and mobile, only for loaded stores within `MAX_STORES`; file names `<site>-<home|product>-<desktop|mobile>.png` under `out_dir`.

- [ ] **Step 2: Run and see them fail**

Run: `uv run pytest tests/test_brand_inspiration.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Refactor `ld_blocks` and `ld_products` out of `pricecheck.page_price`**, then run `uv run pytest tests/test_pricecheck.py -q`. Expected: PASS, unchanged count.

- [ ] **Step 4: Implement `brand/inspiration.py`.** `collect` takes pages with provider `shopify` or `pricecheck`, groups them by `site_of(url)` in brief order, keeps the first `MAX_STORES` sites, and per site fetches the product page from the evidence and the home page (`https://<host>/`). A shot that raises `ShotError` is skipped, not fatal. It writes `signals.json` (the `Inspiration`) in `out_dir`.

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_brand_inspiration.py tests/test_pricecheck.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/pra/pricecheck.py src/brand/inspiration.py src/brand/models.py tests/test_brand_inspiration.py
git commit -m "feat(brand): rank inspiration stores by free signals and screenshot them"
```

---

### Task 8: Name checks

**Files:**
- Create: `src/brand/names.py`, `tests/test_brand_names.py`
- Modify: `src/brand/models.py`

**Interfaces:**
- Produces:
  - `brand.models.TrademarkCheck(office: Literal["USPTO", "INPI"], status: Literal["clear", "conflict", "unknown"], url: str)`
  - `brand.models.NameCheck(name: str, label: str, com: bool | None, com_br: bool | None, similar_to: str | None, trademarks: list[TrademarkCheck], checked: date)`
  - `brand.names.domain_label(name: str) -> str`
  - `async brand.names.domain_free(client, domain: str) -> bool | None` (RDAP 404 means `True`, 200 means `False`, anything else `None`)
  - `brand.names.too_similar(name: str, others: list[str], threshold: float = 0.8) -> str | None` (`difflib.SequenceMatcher` ratio on the domain labels; returns the closest one at or above the threshold)
  - `brand.names.trademark_checks(name: str) -> list[TrademarkCheck]` (status `"unknown"` and the office's search link, until Task 6 finds a source code may call)
  - `async brand.names.check_name(client, name: str, store_names: list[str], *, today: date) -> NameCheck`

- [ ] **Step 1: Write the failing tests**
- `test_domain_label`: `"Conforto Lar" -> "confortolar"`, `"Ação Fit" -> "acaofit"`, `"Nook & Fold" -> "nookfold"`, `"Desk-Pro 2" -> "deskpro2"` (Review Focus 4).
- `test_domain_free_404_is_free`, `test_domain_free_200_is_taken`, `test_domain_free_timeout_unknown`, `test_domain_free_500_unknown` (respx; Review Focus 3).
- `test_too_similar`: `("Deskly", ["deskely.com store"]) -> "deskely"`; `("Nook & Fold", ["Cable Co"]) -> None`.
- `test_trademark_checks_are_unknown_with_links`: two entries, statuses `"unknown"`, the URLs start with the offices' search pages.
- `test_check_name_combines`: `.com` taken, `.com.br` unknown, `similar_to` set; `checked == today`.

- [ ] **Step 2: Run and see them fail**

Run: `uv run pytest tests/test_brand_names.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `brand/names.py`.** `domain_label`: NFKD, drop combining marks, lowercase, keep `[a-z0-9]`.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_brand_names.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/brand/names.py src/brand/models.py tests/test_brand_names.py
git commit -m "feat(brand): domain, similarity and trademark checks for brand names"
```

---

### Task 9: `brand build` and `brand status`, gather and inspiration stages

**Files:**
- Create: `src/brand/build.py`, `tests/test_brand_build.py`
- Modify: `src/brand/cli.py`, `README.md` (new section "Brand agent (phase 1)": `brand picks`, `brand build`, `brand status`, `brand shot`, `playwright install chromium`)

**Interfaces:**
- Consumes: Task 1's `db` and `inputs`, Task 7's `inspiration.collect`.
- Produces:
  - `brand.build.BRANDS_DIR` (`<project root>/brands`)
  - `brand.build.STAGES = ("gather", "inspiration")` (phase 2 appends its stages)
  - `async brand.build.build(conn, *, pick_id: int | None = None, pick_file: Path | None = None, client=None, shooter=screenshot, today: date) -> int` (exit code: 0 when every stage built so far is done, 1 with one printed line when the pick is unknown or has no competitor pages)
  - CLI: `uv run brand build <pick_id>`, `uv run brand build --pick-file <path>`, `uv run brand status`

- [ ] **Step 1: Write the failing tests** (tmp project dirs, fake shooter, respx)
- `test_build_from_pick_file_saves_brief_and_inspiration`: after `build`, `brands/<slug>/brief.json` and `brands/<slug>/inspiration/signals.json` exist, and both stages are in `brand_stages`. A pick file gets pick id 0 and slug `b0-<words>`.
- `test_build_twice_does_not_refetch` (Review Focus 5): the second call makes no HTTP request and adds no `brands` row.
- `test_build_unknown_pick`: returns 1 and prints `pick 999 not found. Run "uv run brand picks" to see the picks.`
- `test_build_pick_without_competitor_pages` (Review Focus 2): returns 1 and prints `pick <id> has no competitor pages to learn from`.
- `test_build_ends_with_phase_note`: output ends with `Gather and inspiration done. The next stages (directions, kit, site) come in phase 2.`
- `test_status_lists_brands`: `brand status` prints `<slug>  last stage: inspiration`.

- [ ] **Step 2: Run and see them fail**

Run: `uv run pytest tests/test_brand_build.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'brand.build'`.

- [ ] **Step 3: Implement `brand/build.py` and the CLI wiring.** Each stage runs only when `load_stage` returns `None`; the `Brief` is the `gather` stage, the `Inspiration` the `inspiration` stage. `pra.http.make_client()` when no client is given.

- [ ] **Step 4: Run the brand tests and the full suite**

Run: `uv run pytest -q`
Expected: all pass (the existing 744 plus the new brand tests; browser tests skip only if Chromium is missing).

- [ ] **Step 5: Try it on the fixture**

Run: `uv run brand build --pick-file tests/fixtures/brand_pick.json`
Expected: real requests to the fixture's store URLs (replace them with 2 or 3 real stores from `config/competitor_stores.toml` in a copy outside `tests/` first), screenshots in `brands/b0-under-desk-cable/inspiration/`, and the phase note. Look at the screenshots.

- [ ] **Step 6: Commit**

```bash
git add src/brand/build.py src/brand/cli.py README.md tests/test_brand_build.py
git commit -m "feat(brand): brand build runs gather and inspiration, resumable"
```
