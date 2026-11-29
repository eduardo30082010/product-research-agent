# Product Research Agent Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Python pipeline that runs every Sunday and writes a US and a Brazil product report (Proven and rising, Emerging), using only the owner's Claude Pro plan and free data sources.

**Architecture:** Code runs fixed stages and checkpoints each one to SQLite. Claude is called through the Claude Agent SDK, signed in with the Pro plan, only for extraction, research, critique and report prose. All money, filters and scores are plain Python.

**Tech Stack:** Python 3.13 via `uv`, `claude-agent-sdk`, `pydantic` v2, `httpx`, `jinja2`, `python-dotenv`, SQLite (stdlib), `tomllib` (stdlib). Dev: `pytest`, `pytest-asyncio`, `respx`.

**Spec:** `docs/superpowers/specs/2026-11-28-product-research-agent-design.md`

## Global Constraints

- Only the Claude Pro plan pays for model use. Refuse to run if `ANTHROPIC_API_KEY` is set (it would bill the API).
- Model IDs: `claude-haiku-5-5` (extraction), `claude-sonnet-5-5` (research), `claude-opus-5-5` (critic, report prose). No Fable models.
- Free data only: CJ Dropshipping API v2, Mercado Livre API, YouTube Data API v3, public Shopify `/products.json`, Claude web search and fetch, Banco Central do Brasil PTAX.
- Models never do arithmetic. Every number in the report comes from code and carries a source URL and retrieval date. Missing values are `None`, shown as "unknown".
- Categories: home, fitness, electronics accessories without batteries or radios. Exclusions per spec section 5. Unsure means excluded.
- Lists are never loosened to fill them. Up to 5 picks per list per country.
- Per run: at most 15 deep dives, at most 40 web searches.
- Secrets only in `.env` (git-ignored). Reports and logs never contain keys.
- Light HTTP: at most 1 request per second per host, retry 3 times on 429 or 5xx with backoff, then record the error and continue.
- Windows 10. Paths through `pathlib`. Reports in English. US prices in USD, Brazil prices in BRL.

## Review Focus

1. **CJ product with missing weight, stock or freight:** treated as unknown, fails the filter with reason "missing data"; never crashes. Test in Task 5.
2. **Usage limit hit mid research:** the run saves state, exits with code 75, and on resume skips products already researched. Test in Task 13.
3. **A source is down or rate-limits:** the run continues without it and lists the error in the run summary. Test in Task 6.
4. **Model returns invalid or partial JSON:** one retry with the validation error, then the field set is stored as unknown. Test in Task 2.
5. **Sunday or holiday with no PTAX rate:** walk back up to 5 days to the last published rate. Test in Task 6.

---

## File structure

```
pyproject.toml
.env.example                 CJ_API_KEY, YOUTUBE_API_KEY, ML_CLIENT_ID, ML_CLIENT_SECRET, ML_REFRESH_TOKEN
.gitignore                   .env, data/, reports/, .venv/
config/settings.toml         owner-editable overrides of Settings defaults
config/competitor_stores.toml  [us] and [br] lists of Shopify store URLs
src/pra/
  config.py      Settings model and loader, API key guard
  models.py      shared pydantic records
  llm.py         Claude Agent SDK wrapper, JSON validation, usage-limit detection
  db.py          SQLite schema, run state, stage checkpoints
  http.py        shared httpx client with rate limit and retry
  sources/cj.py, mercadolivre.py, youtube.py, shopify.py, fx.py
  economics.py   landed cost, contribution, ROAS
  filters.py     keyword exclusions, model exclusion check, hard filters
  scoring.py     sub-scores, pre-score, total, list assignment, confidence
  stages/collect.py, normalize.py, research.py, critic.py, report.py, track.py
  pipeline.py    stage order, resume, run summary
  cli.py         `pra run`, `pra spike`
  templates/report.html.j2, report.md.j2
scripts/register_task.ps1
tests/           one test file per module, tests/fakes.py (FakeLLM), tests/fixtures/*.json
```

---

### Task 1: Project scaffold, settings and API key guard

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `.env.example`, `config/settings.toml`, `config/competitor_stores.toml`, `src/pra/__init__.py`, `src/pra/config.py`, `src/pra/models.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `Settings` (pydantic) with nested `Thresholds`, `Costs`, `Caps`, `Models`; `load_settings(path: Path | None = None) -> Settings`; `assert_plan_billing() -> None` raising `ConfigError`.
- Produces in `models.py`: `Country = Literal["US", "BR"]`, `Category = Literal["home", "fitness", "electronics_accessory"]`, `Evidence(url: str, retrieved: date, provider: str, note: str = "")`, `Candidate(id: str, name: str, category: Category, keywords: list[str], sources: list[Evidence])`, `SupplierOffer(cj_pid: str, cj_vid: str, cost_usd: float, weight_kg: float | None, stock_by_country: dict[str, int], image_url: str | None, url: str)`, `Freight(country: Country, cost_usd: float | None, days_max: int | None, ships_from: str)`. Later tasks add their own records to `models.py` (`Economics` in Task 4, `Signals` and `ScoreBreakdown` in Task 9, `Research`, `Verdict` and `ShortlistItem` in Task 11, `Pick` and `AdTest` in Task 12).

Settings defaults (copy exactly from the spec):

| Field | Default |
|---|---|
| `costs.us_duty_rate` | 0.30 |
| `costs.br_import_tax_rate` | 0.60 |
| `costs.br_icms_rate` | 0.17 |
| `costs.payment_fee_rate` | 0.04 |
| `costs.return_allowance_rate` | 0.05 |
| `thresholds.min_margin` | 0.50 |
| `thresholds.max_break_even_roas` | 2.5 |
| `thresholds.price_us` | (25, 120) |
| `thresholds.price_br` | (80, 500) |
| `thresholds.max_weight_kg` | 2.0 |
| `thresholds.max_days_us` / `max_days_br` | 12 / 15 |
| `thresholds.min_stock` | 200 |
| `caps.deep_dives` / `web_searches` / `youtube_products` | 15 / 40 / 24 |
| `caps.picks_per_list` | 5 |
| `caps.ad_test_budget_usd` | 50 |
| `models.extract` / `research` / `critic` | `claude-haiku-5-5` / `claude-sonnet-5-5` / `claude-opus-5-5` |
| `exclusion_keywords` | battery, lithium, rechargeable, bluetooth, wireless, wifi, wi-fi, rf, usb-c charging, supplement, capsule, serum, cream, lotion, baby, infant, toddler, glass, ceramic, porcelain, shirt, pants, dress, shoe, size, knife, blade |

- [ ] **Step 1: `git init`, create `pyproject.toml` (package `pra`, `requires-python = ">=3.13,<3.14"`, script `pra = "pra.cli:main"`), `.gitignore`, `.env.example`, then `uv sync`**

Run: `uv sync` → Expected: environment created, no errors.

- [ ] **Step 2: Write failing tests**

```python
def test_defaults_match_spec():
    s = load_settings(Path("does-not-exist.toml"))
    assert s.costs.us_duty_rate == 0.30
    assert s.thresholds.price_br == (80, 500)
    assert s.caps.deep_dives == 15 and s.caps.web_searches == 40
    assert s.models.critic == "claude-opus-5-5"

def test_toml_overrides_one_field(tmp_path):
    p = tmp_path / "s.toml"; p.write_text("[costs]\nus_duty_rate = 0.25\n")
    s = load_settings(p)
    assert s.costs.us_duty_rate == 0.25 and s.costs.br_icms_rate == 0.17

def test_api_key_guard(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY"):
        assert_plan_billing()
```

- [ ] **Step 3: Run `uv run pytest tests/test_config.py -v`** → Expected: FAIL (import error).
- [ ] **Step 4: Implement `config.py` and `models.py`** (`load_settings` reads TOML with `tomllib` and merges over defaults; missing file means defaults).
- [ ] **Step 5: Run tests** → Expected: PASS.
- [ ] **Step 6: Commit** `feat: scaffold project, settings and plan-billing guard`

---

### Task 2: Claude layer and plan spike

**Files:**
- Create: `src/pra/llm.py`, `tests/fakes.py`, `docs/spike-notes.md`
- Modify: `src/pra/cli.py` (create with `spike` command)
- Test: `tests/test_llm.py`

**Interfaces:**
- Consumes: `Settings`, `assert_plan_billing`.
- Produces: `class UsageLimitError(Exception)`; `class LLM(Protocol): async def ask_json(self, prompt: str, schema: type[T], *, model: str, tools: list[str] | None = None, max_turns: int = 1) -> tuple[T | None, int]` (returns parsed object or `None` after failed retry, and the number of web searches used); `class ClaudeLLM(LLM)`; `tests/fakes.py: FakeLLM(responses: list[str])` returning queued raw texts.
- Read the `claude-agent-sdk` README for `query` and `ClaudeAgentOptions` before writing; do not guess the API.

- [ ] **Step 1: Write failing tests** (against a `parse_and_validate(raw: str, schema) -> T` helper plus `ClaudeLLM` with an injected raw-text function)

```python
def test_parses_json_in_code_fence():
    assert parse_and_validate('```json\n{"x": 1}\n```', M).x == 1

async def test_retries_once_then_none():
    llm = ClaudeLLM(raw=FakeRaw(['not json', '{"x": "no"}']))
    obj, _ = await llm.ask_json("p", M, model="claude-haiku-5-5")
    assert obj is None and llm.raw.calls == 2
    assert "validation" in llm.raw.prompts[1].lower()

async def test_usage_limit_raises():
    llm = ClaudeLLM(raw=FakeRaw([UsageLimitSignal()]))
    with pytest.raises(UsageLimitError):
        await llm.ask_json("p", M, model="claude-haiku-5-5")
```

- [ ] **Step 2: Run tests** → Expected: FAIL.
- [ ] **Step 3: Implement `llm.py`.** `ClaudeLLM` calls `assert_plan_billing()`, runs the SDK `query` with `model`, `allowed_tools=tools`, `max_turns`, collects the final result text, counts `WebSearch` tool uses in the message stream, and appends the schema plus "Reply with JSON only" to the prompt. On invalid JSON, retry once with the validation error in the prompt.
- [ ] **Step 4: Run tests** → Expected: PASS.
- [ ] **Step 5: Implement `pra spike`:** one `ask_json` call per model (`{"ok": true}` schema) and one Sonnet call with `tools=["WebSearch"]`; print model, elapsed seconds, searches used, and any usage fields the SDK returns.
- [ ] **Step 6: Manual check, signed in with the Pro plan.** Run `uv run pra spike` in a terminal, then again from a one-off Task Scheduler task as the owner's user. Record in `docs/spike-notes.md`: whether each model ran, whether unattended sign-in worked, how a usage limit surfaces (message type or error text) and set `UsageLimitSignal` detection to match it, and the plan usage the run consumed (from `/usage` in Claude Code before and after).
  - Gate: if any model fails on Pro, stop and report to the owner before Task 3. If only unattended sign-in fails, continue; Task 15 switches to a one-click manual run.
- [ ] **Step 7: Commit** `feat: add Claude Agent SDK layer and plan spike`

---

### Task 3: Database and run state

**Files:**
- Create: `src/pra/db.py`
- Test: `tests/test_db.py`

**Interfaces:**
- Produces: `connect(path: Path) -> sqlite3.Connection` (creates schema); `start_or_resume_run(conn, now: datetime) -> Run` where `Run(id: int, started_at: datetime, stage_done: str | None, resumed: bool)`; `mark_stage(conn, run_id, stage: str)`; `finish_run(conn, run_id, status: Literal["done", "paused", "abandoned", "failed"])`; `save_items(conn, run_id, stage: str, items: list[BaseModel])`; `load_items(conn, run_id, stage, model: type[T]) -> list[T]`; `done_ids(conn, run_id, stage) -> set[str]`; `save_pick(conn, run_id, pick: Pick)`; `picks_aged(conn, days: int, today: date, tolerance: int = 3) -> list[Pick]`; `save_snapshot(conn, pick_id: int, age_weeks: int, signals: Signals)`.
- Tables: `runs`, `stage_items(run_id, stage, item_id, json)`, `picks`, `snapshots`, `errors(run_id, source, message)`.

- [ ] **Step 1: Write failing tests**

```python
def test_resume_within_3_days(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    mark_stage(c, r.id, "collect"); finish_run(c, r.id, "paused")
    r2 = start_or_resume_run(c, T0 + timedelta(days=2))
    assert r2.id == r.id and r2.resumed and r2.stage_done == "collect"

def test_abandon_after_3_days(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0); finish_run(c, r.id, "paused")
    r2 = start_or_resume_run(c, T0 + timedelta(days=3, minutes=1))
    assert r2.id != r.id and status_of(c, r.id) == "abandoned"

def test_items_roundtrip_and_done_ids(tmp_path): ...  # save 2 Candidates, load back equal, done_ids == both ids
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: add SQLite run state and checkpoints`

---

### Task 4: Economics

**Files:**
- Create: `src/pra/economics.py`
- Test: `tests/test_economics.py`

**Interfaces:**
- Consumes: `Settings.costs`, `SupplierOffer`, `Freight`.
- Produces: `Economics(country, currency: Literal["USD","BRL"], price, price_source: Literal["competitor_median","fallback"], product_cost, shipping, import_tax, icms, payment_fees, returns, landed_cost, contribution, margin, break_even_roas)` all floats in the country currency; `compute_economics(offer, freight, country, competitor_prices: list[float], fx_usd_brl: float, costs) -> Economics`.

Rules (designer's pinning of spec section 8):
- Convert USD costs to BRL with `fx_usd_brl` for Brazil.
- US: `import_tax = us_duty_rate × product_cost`, `icms = 0`.
- Brazil shipped from abroad (`freight.ships_from != "BR"`): `import_tax = br_import_tax_rate × (product_cost + shipping)`; `icms = br_icms_rate × (product_cost + shipping + import_tax)`. Shipped from Brazil: both 0.
- `price` = median of `competitor_prices` if any, else `3 × (product_cost + shipping + import_tax + icms)` with `price_source="fallback"`.
- `payment_fees = payment_fee_rate × price`; `returns = return_allowance_rate × price`.
- `landed_cost` = sum of the five costs; `contribution = price − landed_cost`; `margin = contribution / price`; `break_even_roas = price / contribution` (`inf` if contribution ≤ 0).

- [ ] **Step 1: Write failing tests**

```python
def test_us_exactly_at_threshold():
    e = compute_economics(offer(cost=8), freight("US", 6, "CN"), "US", [40.0], 5.0, COSTS)
    assert e.import_tax == pytest.approx(2.4) and e.landed_cost == pytest.approx(20.0)
    assert e.margin == pytest.approx(0.5) and e.break_even_roas == pytest.approx(2.0)

def test_br_from_abroad():
    e = compute_economics(offer(cost=8), freight("BR", 6, "CN"), "BR", [300.0], 5.0, COSTS)
    assert (e.product_cost + e.shipping) == pytest.approx(70.0)
    assert e.import_tax == pytest.approx(42.0) and e.icms == pytest.approx(19.04)
    assert e.landed_cost == pytest.approx(158.04) and e.margin == pytest.approx(0.4732, abs=1e-4)

def test_br_domestic_no_tax():
    e = compute_economics(offer(cost=8), freight("BR", 6, "BR"), "BR", [300.0], 5.0, COSTS)
    assert e.import_tax == 0 and e.icms == 0 and e.break_even_roas == pytest.approx(300 / 203)

def test_fallback_price():
    e = compute_economics(offer(cost=8), freight("US", 6, "CN"), "US", [], 5.0, COSTS)
    assert e.price_source == "fallback" and e.price == pytest.approx(3 * 16.4)
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: add landed cost and break-even economics`

---

### Task 5: Filters

**Files:**
- Create: `src/pra/filters.py`
- Test: `tests/test_filters.py`

**Interfaces:**
- Consumes: `Settings`, `Candidate`, `SupplierOffer`, `Freight`, `Economics`, `LLM`.
- Produces: `keyword_excluded(text: str, keywords: list[str]) -> str | None` (matched keyword, whole-word, case-insensitive); `ExclusionCheck(excluded: bool, unsure: bool, reason: str)`; `async model_excluded(llm, candidate, offer_title: str, settings) -> str | None` (Haiku; returns reason if excluded or unsure, or if the LLM returns `None`); `hard_filter(offer, freight, econ, country, thresholds) -> str | None` (first failing reason, else `None`).

Hard filter reasons, checked in this order: `"missing data"` (weight, stock for the country's ship-from, freight cost or days is `None`), `"weight"`, `"stock"`, `"delivery days"`, `"price band"`, `"margin"`, `"roas"`.

- [ ] **Step 1: Write failing tests**

```python
def test_keyword_whole_word():
    assert keyword_excluded("Rechargeable LED lamp", KW) == "rechargeable"
    assert keyword_excluded("Glassless frame", KW) is None

async def test_unsure_means_excluded():
    llm = FakeLLM(['{"excluded": false, "unsure": true, "reason": "may contain magnet"}'])
    assert await model_excluded(llm, cand(), "title", S) == "may contain magnet"

async def test_invalid_model_reply_means_excluded():
    assert await model_excluded(FakeLLM(["x", "y"]), cand(), "t", S) is not None

def test_missing_weight_is_reason_not_crash():
    assert hard_filter(offer(weight=None), fr(), econ(), "US", TH) == "missing data"

def test_margin_boundary_passes():
    assert hard_filter(offer(), fr(), econ(margin=0.5, roas=2.0, price=40), "US", TH) is None
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** The Haiku prompt lists the spec's section 5 exclusions, including brand or patent look-alikes. **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: add exclusion and hard filters`

---

### Task 6: HTTP client, exchange rate and CJ

**Files:**
- Create: `src/pra/http.py`, `src/pra/sources/__init__.py`, `src/pra/sources/fx.py`, `src/pra/sources/cj.py`, `tests/fixtures/cj_*.json`
- Test: `tests/test_fx.py`, `tests/test_cj.py`, `tests/test_http.py`

**Interfaces:**
- Produces: `class SourceError(Exception)`; `make_client() -> httpx.AsyncClient` plus `async get_json(client, url, **kw)` / `post_json(...)` enforcing 1 request per second per host and 3 retries on 429/5xx (backoff 2, 4, 8 s), then `SourceError`.
- Produces: `async ptax_usd_brl(client, day: date) -> tuple[float, date]` (sell rate and the date it was published), walking back up to 5 days; raises `SourceError` after that. Endpoint: `https://olinda.bcb.gov.br/olinda/servico/PTAX/versao/v1/odata/CotacaoDolarDia(dataCotacao=@dataCotacao)?@dataCotacao='MM-DD-YYYY'&$format=json`, field `value[0].cotacaoVenda`.
- Produces: `class CJClient(client, api_key)`: `async search(keyword: str, page: int = 1) -> list[SupplierOffer]`, `async freight(vid: str, country: Country) -> Freight`, `async stock(vid: str) -> dict[str, int]`. Base `https://developers.cjdropshipping.com/api2.0/v1/`. Confirm endpoint paths and the auth token flow against the CJ v2 docs and save one real response per endpoint as a fixture (strip keys). Cache the access token in the local file `data/cj_token.json` until expiry. Freight picks the cheapest option with `days_max ≤` the country limit, else the fastest; `ships_from` is `"BR"` only if the chosen option starts from a Brazilian warehouse with stock.

- [ ] **Step 1: Write failing tests (respx mocks)**

```python
async def test_ptax_walks_back_from_sunday():  # 2026-11-29 is a Sunday
    mock empty value lists for 11-29 and 11-28, rate 5.41 for 11-27
    assert await ptax_usd_brl(c, date(2026, 11, 29)) == (5.41, date(2026, 11, 27))

async def test_retry_then_source_error():
    route returns 429 four times
    with pytest.raises(SourceError): await get_json(c, URL)
    assert route.call_count == 4

async def test_cj_search_maps_fixture():
    offers = await cj.search("posture corrector")
    assert offers[0].cj_vid and offers[0].cost_usd > 0

async def test_cj_missing_weight_is_none():
    fixture with weight field removed → offers[0].weight_kg is None
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: add HTTP client, PTAX rate and CJ source`

---

### Task 7: Mercado Livre and Shopify sources

**Files:**
- Create: `src/pra/sources/mercadolivre.py`, `src/pra/sources/shopify.py`, fixtures
- Test: `tests/test_mercadolivre.py`, `tests/test_shopify.py`

**Interfaces:**
- Produces: `class MLClient(client, client_id, client_secret, refresh_token)`: `async trends(category_id: str) -> list[str]` (trend phrases), `async search(query: str, limit: int = 20) -> list[MLItem]` with `MLItem(title: str, price_brl: float, sold: int | None, url: str)`. Site `MLB`, base `https://api.mercadolibre.com`. Category IDs live in `config/settings.toml` under `[mercadolivre] categories = {home = "...", fitness = "...", electronics_accessory = "..."}`; look them up once and write them in.
- Confirm in this task what `/trends/MLB/{category}` and search return with an app token. If an endpoint is unavailable, its method returns `[]` and logs a `SourceError`; record the finding in `docs/spike-notes.md`.
- Produces: `async fetch_catalog(client, store_url: str, max_pages: int = 4) -> list[StoreItem]` with `StoreItem(store: str, title: str, price: float, created_at: datetime, url: str)` from `/products.json?limit=250&page=N`.

- [ ] **Step 1: Write failing tests**

```python
async def test_ml_token_refresh_then_trends(): ...  # 401 once → refresh → trends returns 3 phrases
async def test_ml_unavailable_returns_empty_and_logs(): ...  # 403 → [] and one SourceError recorded
async def test_shopify_paginates_until_empty(): ...  # page1 250 items, page2 3 items, page3 [] → 253 items
async def test_shopify_non_shopify_store_is_source_error(): ...  # HTML 404 → SourceError
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: add Mercado Livre and Shopify sources`

---

### Task 8: YouTube durability signal

**Files:**
- Create: `src/pra/sources/youtube.py`
- Test: `tests/test_youtube.py`

**Interfaces:**
- Produces: `async quarter_counts(client, api_key, query: str, today: date) -> list[int]` returning 4 counts, newest first, for windows 0-90, 90-180, 180-270, 270-365 days back. One `search.list` call per window (`type=video`, `maxResults=50`, `publishedAfter`/`publishedBefore`), counting returned items (cap 50). That is 400 quota units per product, which is why `caps.youtube_products` is 24.
- Produces: `youtube_first_seen(counts: list[int], today: date) -> date | None` = start of the oldest window with a count above 0.

- [ ] **Step 1: Write failing tests**

```python
async def test_four_windows_newest_first(): ...  # mocked counts 12, 8, 5, 3 → [12, 8, 5, 3]; 4 requests with correct date bounds
def test_first_seen():
    assert youtube_first_seen([4, 0, 0, 0], date(2026, 11, 29)) == date(2026, 8, 31)
    assert youtube_first_seen([0, 0, 0, 0], date(2026, 11, 29)) is None
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: add YouTube quarter counts`

---

### Task 9: Scoring, lists and confidence

**Files:**
- Create: `src/pra/scoring.py`
- Test: `tests/test_scoring.py`

**Interfaces:**
- Consumes: `Economics`, `Signals`, `Research`, `Freight`, `SupplierOffer`.
- Produces: `Signals(youtube_quarters: list[int], store_count: int, ml_sold: int | None, first_seen: date | None, providers: set[str])`; `ScoreBreakdown(demand, economics, competition, supplier, risk: float | None, total: float)`; functions `demand_score`, `economics_score`, `competition_score`, `supplier_score`, `risk_score`, `prescore(econ, signals) -> float`, `total_score(b: ScoreBreakdown) -> float`, `assign_list(signals, today) -> Literal["proven", "emerging"] | None`, `confidence(providers: set[str]) -> Literal["high", "medium", "low"]`.

Formulas (designer's calls; each 0-10, clamped):
- `durable_quarters` = quarters with count ≥ 3; `growth` = Q0 / max(mean(Q1..Q3), 1).
- `demand = 6 × durable_quarters / 4 + 4 × min(growth / 2, 1)`; add 1 if `ml_sold ≥ 100`.
- `economics = 10 × (margin − 0.3) / 0.4`; capped at 5 when `price_source == "fallback"`.
- `competition = 10 − store_count` (0 stores scores 10).
- `supplier = 4 if stock ≥ 1000 else 2 if stock ≥ 200 else 0`, plus `3 if days ≤ 7 else 2 if days ≤ 12 else 0`, plus 3 if `research.supplier_has_reviews`.
- `risk = 10 − 3 × len(research.risk_flags)`.
- `prescore` = weighted demand, economics, competition with weights 30, 25, 15, scaled to 0-100. `total` = all five with weights 30, 25, 15, 15, 15, scaled to 0-100.
- `assign_list`: `"proven"` if `durable_quarters == 4` and `growth > 1.0` and `len(providers) ≥ 2`; `"emerging"` if `first_seen ≥ today − 90 days`, `growth ≥ 2` and Q0 ≥ 6; else `None` (not reported).
- `confidence`: ≥ 3 providers high, 2 medium, 1 low.

- [ ] **Step 1: Write failing tests** covering: fallback cap at 5; `assign_list([5, 4, 3, 3], 2 providers) == "proven"`; `[5, 4, 3, 2]` is not proven; `[8, 0, 0, 0]` is emerging; `[2, 0, 0, 0]` is `None`; `confidence({"cj", "youtube"}) == "medium"`; total of all-10 breakdown is 100.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: add scoring, list rules and confidence`

---

### Task 10: Collect and normalise stages

**Files:**
- Create: `src/pra/stages/__init__.py`, `src/pra/stages/collect.py`, `src/pra/stages/normalize.py`
- Test: `tests/test_collect.py`, `tests/test_normalize.py`

**Interfaces:**
- Consumes: all sources, `LLM`, `filters.keyword_excluded`, `Settings`.
- Produces: `RawLead(title: str, source: Evidence, country: Country | None, price: float | None)`; `async collect(ctx) -> list[RawLead]`; `async normalize(ctx, leads) -> list[Candidate]`; `Ctx` dataclass in `stages/__init__.py` holding `settings, conn, run_id, llm, http, cj, ml, today, fx, searches_left: int, errors: list[str]`.

Collect, per category: CJ search with the category's seed keywords (in settings), ML trends, competitor store items created in the last 90 days, and one Sonnet call with `tools=["WebSearch"]` asking for up to 30 currently rising product names per country in the three categories, citing a URL each, plus up to 10 Shopify competitor store URLs per country (subtract searches used from `searches_left`). Discovered stores are fetched this run alongside `config/competitor_stores.toml` and saved there under `[discovered]` for the owner to review. A failing source is recorded in `ctx.errors` and skipped.

Normalise: drop leads hit by `keyword_excluded`; Haiku groups the rest in batches of 50 into `Candidate` records (canonical English name, category, 3-5 search keywords). `Candidate.id` = first 12 hex chars of SHA-1 of the lowercased canonical name. Merge sources of duplicates.

- [ ] **Step 1: Write failing tests**

```python
async def test_collect_continues_when_source_fails(): ...  # ML raises SourceError → leads from CJ and stores still returned; ctx.errors has 1 entry
async def test_collect_spends_search_budget(): ...  # FakeLLM reports 6 searches → ctx.searches_left == 34
async def test_normalize_merges_duplicates(): ...  # two leads, FakeLLM groups them → 1 Candidate with 2 sources
async def test_normalize_drops_keyword_hits_before_llm(): ...  # "Bluetooth speaker" never sent to the LLM
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: add collect and normalise stages`

---

### Task 11: Research and critic stages

**Files:**
- Create: `src/pra/stages/research.py`, `src/pra/stages/critic.py`
- Test: `tests/test_research.py`, `tests/test_critic.py`

**Interfaces:**
- Consumes: `Ctx`, `Candidate`, `Economics`, `Signals`, `db.done_ids`, `db.save_items`.
- Produces: `Research(demand_summary: str, competition_summary: str, top_complaints: list[str], supplier_notes: str, supplier_has_reviews: bool | None, risk_flags: list[str], evidence: list[Evidence])`; `async research(ctx, shortlist: list[ShortlistItem]) -> list[tuple[ShortlistItem, Research]]`; `Verdict(candidate_id: str, keep: bool, reason: str)`; `async critic(ctx, items) -> list[Verdict]`. `ShortlistItem(candidate, country, offer, freight, economics, signals, prescore)` lives in `models.py`.

Research: one Sonnet call per item, `tools=["WebSearch", "WebFetch"]`, `max_turns=8`, prompt includes the remaining search budget and says not to state numbers it did not read on a cited page. Save each result to `stage_items` right after it returns. Skip items in `done_ids`. Stop starting new items when `searches_left ≤ 0` or 15 are done; note the skip in `ctx.errors`. A `None` result is stored as a `Research` with empty fields and `risk_flags=["research failed"]`.

Critic: one Opus call with all researched items as JSON, asked to argue against each and return a `Verdict` per item. Missing verdicts default to `keep=False, reason="no verdict"`.

- [ ] **Step 1: Write failing tests**

```python
async def test_research_skips_done_ids(): ...  # 3 items, 1 already saved → FakeLLM called twice
async def test_research_stops_at_search_budget(): ...  # searches_left=5, first call uses 5 → second item not started, error noted
async def test_usage_limit_propagates_after_saving(): ...  # second call raises UsageLimitError → first result is in DB, error re-raised
async def test_critic_missing_verdict_rejects(): ...
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: add research and critic stages`

---

### Task 12: Report

**Files:**
- Create: `src/pra/stages/report.py`, `src/pra/templates/report.html.j2`, `src/pra/templates/report.md.j2`
- Test: `tests/test_report.py`

**Interfaces:**
- Consumes: `Pick`, run summary dict, past-pick snapshots, `Settings`.
- Produces: `Pick(candidate, country, list_name, offer, freight, economics, signals, research, score: ScoreBreakdown, confidence, why: str, risks: list[str], ad_test: AdTest)`; `AdTest(budget: float, currency: str, pass_rule: str)`; `async write_prose(ctx, picks) -> list[Pick]` (one Opus call fills `why` and `risks`, prompt forbids numbers); `render(picks, summary, history, out_dir: Path) -> tuple[Path, Path]` writing `reports/YYYY-MM-DD/report.html` and `report.md`.

Layout per country: Proven and rising, then Emerging, each up to `picks_per_list`, sorted by total. A short list shows the note "Only N products met the evidence bar this week" and the missing evidence type. Each pick shows the fields listed in spec section 11. Ad test: budget `ad_test_budget_usd` (× fx for Brazil, rounded to 10 BRL); pass rule "Pass if cost per purchase ≤ {contribution} after at least 2,000 impressions". Then past picks, then the run summary (collected, filtered out by reason, deep dives, searches, errors).

- [ ] **Step 1: Write failing tests**

```python
def test_numbers_come_from_data(tmp_path):
    html, md = render([pick(contribution=20.0, price=40.0)], SUMMARY, [], tmp_path)
    assert "$20.00" in md.read_text() and "$40.00" in md.read_text()

def test_unknown_shown(tmp_path): ...  # signals.ml_sold None → "unknown" appears
def test_empty_list_note(tmp_path): ...  # no US proven picks → "Only 0 products met the evidence bar"
def test_brl_formatting(tmp_path): ...  # BR pick price 300 → "R$300.00"; ad budget = round(50 × 5.41, -1) = R$270
def test_no_secret_in_output(tmp_path, monkeypatch): ...  # CJ_API_KEY value never appears in either file
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: add HTML and Markdown report`

---

### Task 13: Pipeline, resume and CLI

**Files:**
- Create: `src/pra/pipeline.py`
- Modify: `src/pra/cli.py` (add `run`)
- Test: `tests/test_pipeline.py`

**Interfaces:**
- Consumes: every stage, `db`, `scoring`, `filters`, `economics`.
- Produces: `async run_pipeline(ctx_factory, now: datetime) -> int` returning the process exit code: 0 done, 75 paused on usage limit, 1 failed. `pra run` loads `.env`, calls `assert_plan_billing()`, builds the context and exits with that code.

Stage order and checkpoint names: `collect`, `normalize`, `filter` (per country: CJ match, freight, economics with competitor prices from ML search for BR and store items for US, matched by one Haiku call per candidate batch; then `hard_filter` and `model_excluded`), `signals` (YouTube for the top `youtube_products` by economics score; store count; ML sold), `shortlist` (top 15 by `prescore` across both countries, only items where `assign_list` is not `None`), `research`, `critic`, `report`, `track`. Each finished stage calls `mark_stage`; on resume, stages up to `stage_done` load their saved items instead of running.

- [ ] **Step 1: Write failing tests (all sources and LLM faked)**

```python
async def test_full_run_writes_report(tmp_path): ...  # exit 0, both report files exist, run status "done"
async def test_usage_limit_pauses_then_resumes(tmp_path):
    # first run: LLM raises UsageLimitError during research item 2 → exit 75, status "paused"
    # second run 5 h later: collect/normalize/filter/signals/shortlist not re-run (fakes assert no calls), research item 1 not repeated
async def test_refuses_with_api_key(monkeypatch): ...  # ANTHROPIC_API_KEY set → exit 1, no LLM call
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: add pipeline orchestration with resume`

---

### Task 14: Tracking past picks

**Files:**
- Create: `src/pra/stages/track.py`
- Test: `tests/test_track.py`

**Interfaces:**
- Consumes: `db.picks_aged`, `db.save_snapshot`, `youtube.quarter_counts`, `fetch_catalog`, `CJClient.stock`.
- Produces: `async track(ctx) -> list[HistoryRow]` with `HistoryRow(pick_name: str, country: Country, age_weeks: int, then: Signals, now: Signals, stock_now: int | None)`. Picks aged 28, 56 or 84 days (± 3) get fresh signals. YouTube lookups for tracking count against the same `youtube_products` cap, after the main signals stage.

- [ ] **Step 1: Write failing tests** covering: a pick saved 27 days ago is tracked at 4 weeks; one saved 33 days ago is not; a CJ failure gives `stock_now=None` and the row is still returned.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: track past picks at 4, 8 and 12 weeks`

---

### Task 15: Schedule and first live run

**Files:**
- Create: `scripts/register_task.ps1`, `README.md`

**Interfaces:**
- Consumes: `pra run` exit codes.

`register_task.ps1` registers task `ProductResearchAgent` as the current user: weekly, Sunday 02:00, action `uv run pra run` in the project folder, `-RestartCount 4 -RestartInterval (New-TimeSpan -Hours 5)`, run only when the user is logged on if the spike showed sign-in needs the user session. If the spike showed unattended sign-in fails, the script instead creates a desktop shortcut that runs `uv run pra run`, and the README says so.

README: setup steps (install `uv`, `uv sync`, sign in to Claude Code with the Pro plan, fill `.env`, add competitor stores, run `register_task.ps1`), how to read the report, and how to change settings.

- [ ] **Step 1: Run the full test suite** — `uv run pytest -q` → Expected: all pass.
- [ ] **Step 2: Live run with real keys** — `uv run pra run` → Expected: exit 0 (or 75, then rerun resumes), `reports/<date>/report.html` exists.
- [ ] **Step 3: Check 10 numbers by hand** — pick 10 products, recompute landed cost from the CJ page and the PTAX rate, and confirm the report matches to the cent. Record in `docs/spike-notes.md`.
- [ ] **Step 4: Record plan usage of the live run** (from `/usage` before and after) in `docs/spike-notes.md`; if one run uses more than 40% of the weekly limit, lower `caps.deep_dives` and note it.
- [ ] **Step 5: Run `scripts/register_task.ps1`, then `Start-ScheduledTask ProductResearchAgent`** → Expected: task runs and finishes with result 0.
- [ ] **Step 6: Commit** `feat: add weekly schedule and setup guide`
