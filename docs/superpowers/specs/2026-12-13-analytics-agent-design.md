# Analytics Agent: design

Date: 2026-12-13. Status: draft, waiting for the owner's approval.

## 1. Intent

The owner runs a dropshipping business with its own Shopify stores, selling to the United States and Brazil. The Product Research Agent (`pra`) finds products. The Brand Builder Agent (`brand`) turns an approved pick into a brand and a store. This third agent reads what happens after launch and tells the owner what to do about it.

The report must help the owner decide 4 things (owner's words: "which products to kill, where to move ad money, how many people are entering the site, how many sales"):

1. **Visitors**: how many people enter each store, per country and per product page.
2. **Sales**: orders, revenue and profit per product.
3. **Where to move ad money**: real return per Meta campaign and ad set, compared with each product's break-even from `pra`.
4. **Which products to kill**: products that fail a fixed rule are flagged, with the numbers behind the flag.

Success: each morning the owner reads one email and knows, per product, whether to keep it, give it more ad money, or kill it, without opening Shopify or Meta Ads Manager.

## 2. Goals, non-goals, anti-goals

Goals:
- One report each morning, per brand store, split by country (US in USD, Brazil in BRL).
- Every number links to its source (the Shopify admin or Ads Manager page) and says the period it covers.
- Real results are measured against the numbers `pra` computed for the pick: `economics.contribution` (profit per order before ads), `economics.break_even_roas`, and the `ad_test` pass rule.
- Kill and scale flags come from fixed rules in code, with thresholds in `config/settings.toml`.

Non-goals:
- Production, suppliers, fulfilment, CJ orders, shipping times (the owner removed production from scope).
- Ad platforms other than Meta (Facebook and Instagram).
- Changing anything: the agent never pauses an ad, changes a budget, edits or unpublishes a product. The owner acts.
- A live dashboard. The report is an email.

Anti-goals (failure even if it runs):
- A kill or scale flag from model judgment. Claude writes commentary only; code decides flags.
- A number the agent guessed. When data is missing, the report says "unknown", as in `pra`.
- Profit shown as real when it is an estimate. Product and shipping cost per order come from the pick's economics, not from real CJ invoices; the report labels profit "estimated".
- Silent cost growth: the agent stays inside the Claude Pro plan, with at most one small Claude call per report.
- Write access tokens. A token with write scopes could change the store or spend money if leaked.

## 3. Constraints

- Same as `pra` and `brand`: Claude Pro plan only through the Claude Agent SDK, `ANTHROPIC_API_KEY` never set, free data only, Windows 10 PC, Python 3.13 with `uv`. The cost rule in `CLAUDE.md` applies.
- No store and no ads exist today (2026-12-13). The `brand` agent has built gather and inspiration only; Shopify upload is not built.
- Shopify gives one Admin API token per store (custom app). Meta gives one token per ad account (system user, Marketing API).
- Meta retires Marketing API versions about every 2 years. The version is one constant in code.

## 4. Approaches

| Approach | Trade-off | Decision |
|---|---|---|
| A. Build everything now, test on recorded sample API answers | Ready on launch day; code guesses API answers, Meta code may face a newer API version at launch | Dropped |
| B. Design now, build everything after launch | No wasted work, tested on real data; weeks with no report right after launch, when kill decisions matter most | Dropped |
| C. Two phases: Shopify part on the brand agent's free development store, Meta part when ads start | Each part tested on real data; the report works from the first sale; no unused Meta code | **Chosen by the owner** |

## 5. Decisions made by the owner

- The 4 questions in section 1 are the report's purpose. Production is out.
- Meta is the only ad platform, and only later, when the store is built.
- Approach C.

## 6. Phases

**Phase 1 (Shopify)** starts when the brand agent's Shopify development store exists and its upload stage has created at least one product. It is tested with Shopify test orders (Bogus Gateway) on that store. It covers visitors, sales, profit per product, the "visits but no sales" kill rule and the morning email.

**Phase 2 (Meta)** starts when the owner creates a Meta ad account and runs the first campaign. It covers spend, return per campaign and ad set, the "move ad money" section, and the ad-based kill rule.

Phase 2 changes only the data the report has: the report's layout has a Meta section from phase 1, which says "Meta not connected" until then.

## 7. Data sources (read-only)

**Shopify Admin GraphQL API**, per brand store, token with read scopes only (`read_orders`, `read_products`, `read_reports`; exact list confirmed in the phase 1 spike):
- Orders of the period: line items, quantities, prices, discounts, refunds, currency, market or shipping country, test flag (test orders are counted only in the phase 1 test, never in a real report).
- Visitors: sessions per day and per country (store total), and per product the sessions that viewed the product page (not only sessions that landed on it), from ShopifyQL (`shopifyqlQuery`). Bot filtering is Shopify's own; the agent adds none. Spike item: whether ShopifyQL through the Admin API is available on a development store and on the plan the owner will buy, and which dataset gives product-page view sessions. Phase 1 is planned ShopifyQL-first and stops at the spike if it is unavailable: the builder then brings the alternatives to the owner before building further. The agent never estimates visitors; without them, the visitors numbers, conversion rate and the "visits, no sales" rule show "unknown".
- Order attribution: each order's first-visit UTM parameters (`customerJourneySummary`), so phase 2 can join orders to Meta campaigns and ad sets.
- Conversion rate is computed by code: orders / sessions.

**Meta Marketing API** (phase 2), Insights endpoint, per ad account, token with `ads_read` only:
- Per campaign and ad set, per day: spend, impressions, clicks, purchases and purchase value (as Meta attributes them), currency.
- Meta's purchase count and Shopify's order count differ (attribution). The report shows both and uses Shopify orders for profit, Meta purchases only for cost per purchase per ad set.

**`data/pra.db`**: each product's pick (economics, ad test). Read-only.

## 8. Linking a Shopify product to its pick (change to `brand`)

Profit and break-even need the pick behind each Shopify product. The `brand` upload stage (not built yet) writes the pick ids on each product it creates, as one product metafield `pra.pick_ids` of type JSON, keyed by country: `{"US": 12, "BR": 13}` (a pick is per country; a country without a pick is absent). This is a one-line addition to the brand spec's section 8 step 8.

An order's country is its shipping address country; that country's pick gives the economics. An order shipped to any other country is counted in sales with "pick unknown" for profit.

Picks are permanent rows in `data/pra.db`: `pra` never deletes or rewrites a saved pick, so a pick id keeps its economics and ad test. A pick id that is missing anyway is treated as "pick unknown".

A Shopify product without the metafield (made by hand) is reported with sales and visitors, and "pick unknown" for profit and break-even.

Linking an ad to a product (phase 2): the ad's destination URL contains the product's handle. Code matches the handle; an ad set whose ads point to several products, or to the home page, is reported at ad set level only, without a product.

## 9. Numbers (code, never the model)

Periods: days run in the store's time zone, which the owner sets to America/Sao_Paulo in both stores. Yesterday; the rolling last 7 days ending yesterday; and since the product's first day with a session, order or ad spend.

Per product and country:
- Sessions that viewed the product page, orders, units, revenue (after discounts and refunds), conversion rate.
- Estimated profit before ads = net units × pick `economics.contribution` + price differences. Net units are units sold minus units refunded. The price difference per unit is the price paid after discounts minus the pick's `economics.price`. A refund without a returned unit subtracts the refunded amount. Labelled "estimated". The pick's economics are already in the country's currency (USD for a US pick, BRL for a Brazil pick), so no exchange rate is needed.
- Phase 2: ad spend, cost per purchase (Meta's purchase count, per ad set), real ROAS = revenue of the Shopify orders whose UTM tags name one of the product's ad sets / that spend, profit after ads = estimated profit of those orders − spend. Meta's own purchase value is shown beside it for comparison, never used for profit. The ads' URLs carry Meta's dynamic UTM tags (`utm_source=meta&utm_campaign={{campaign.id}}&utm_content={{adset.id}}`); the owner adds them when creating ads, and the report lists ad sets whose orders lack them.

Currency: US numbers in USD, Brazil in BRL, never mixed. Totals per country only.

## 10. Flags (rules in code)

Thresholds live in a new `[analytics]` section of `config/settings.toml`, with defaults in code. Every flag shows the rule and the numbers that triggered it.

- **Kill: visits, no sales** (phase 1): at least `kill_min_sessions` product-page sessions (default 300) in the last 7 days and 0 orders.
- **Kill: ad test failed** (phase 2): uses the pick's own ad test rule ("pass if cost per purchase ≤ contribution after at least 2,000 impressions"). Flag when spend on the product's ads reached the pick's `ad_test.budget` and cost per purchase is above `economics.contribution`, or there are no purchases.
- **Scale** (phase 2): real ROAS at least `scale_roas_margin` (default 1.3) × `break_even_roas` over 7 days with at least `scale_min_purchases` purchases (default 5).
- **Move money** (phase 2): a list of ad sets sorted by profit after ads over 7 days, with the scale and kill flags beside them. The report suggests; the owner moves the money.
- **Watch**: too little data for any rule. Most products are here in the first days; the report says how much more data each rule needs.

## 11. Report and delivery

- One HTML email per run, sent through the existing n8n flow (`notify.py` pattern: one multipart POST to an n8n webhook on this PC with the `X-PRA-Secret` header). A new webhook path and n8n workflow, "Analytics report", sends it with Gmail SMTP like "PRA run report". The `pra` workflow is not changed.
- Layout: per brand, per country: headline numbers (sessions, orders, revenue, estimated profit, ad spend), the flags list (kill, scale, watch), a product table, the Meta section, then 3 to 5 lines of commentary.
- Commentary: one Claude call (Haiku 5.5 or the cheapest model that writes well, chosen in the spike) that gets the computed numbers and flags as JSON and returns short text. It may not add numbers or flags not in its input; code checks that every number in its text appears in the input and drops the commentary if not. If the call fails or the plan limit is reached, the email goes without commentary. The numbers never wait for Claude.

## 12. Running

- `uv run analytics report`: build and send today's report for every brand store with a token in `.env`.
- `uv run analytics report --brand <slug> --dry-run`: write the report to `reports/analytics/<date>/` without sending.
- `uv run analytics check-keys`: list each brand's Shopify and Meta values as set or missing, never their values.
- Daily at 07:00 Brasilia through Windows Task Scheduler, a new task registered by a script like `scripts/register_task.ps1`. Daily, unlike `pra`'s three runs a week, because ad money is spent daily.
- Each run saves the day's fetched numbers in new tables in `data/pra.db` (`analytics_daily`, per brand, country, product, day), so 7-day and since-launch numbers need only yesterday's fetch after the first run, and a rerun the same day sends nothing new unless forced.

## 13. Secrets

In `.env`, never in code, reports, logs or emails:
- `BRAND_<SLUG>_SHOPIFY_STORE`, `BRAND_<SLUG>_SHOPIFY_TOKEN` (already planned by the brand spec). The brand agent's upload needs write scopes; the analytics agent gets its own read-only token: `BRAND_<SLUG>_SHOPIFY_READ_TOKEN`, from a second custom app with read scopes only, so a leak of the analytics token cannot change the store.
- Phase 2: one Meta ad account per country, since an ad account has one currency: `BRAND_<SLUG>_META_AD_ACCOUNT_US` (USD) and `BRAND_<SLUG>_META_AD_ACCOUNT_BR` (BRL), and `BRAND_<SLUG>_META_TOKEN` (one system user token with `ads_read` on both accounts). A country without an account shows "Meta not connected".
- `ANALYTICS_N8N_WEBHOOK_URL`, reuses `PRA_N8N_SECRET`.

## 14. Code layout

Same repository, a new `analytics` package in `src/analytics/` beside `pra` and `brand`, a `analytics` script in `pyproject.toml`. Reuses `pra.db` (connection), `pra.http` (requests), `pra.llm` (the commentary call), `pra.config` (settings, plan-billing check) and the `notify.py` pattern. Tests with `respx` against recorded answers from the development store, recorded in the phase 1 spike.

## 15. Spike before each phase

Phase 1, on the development store, a short note each in `docs/spike-notes.md`:
1. ShopifyQL through the Admin API: available on a development store, which scope, what sessions data it returns per country and landing page.
2. Test orders with Bogus Gateway: they appear in the API with the test flag.
3. Product metafield written by the brand upload is readable with the read-only token.
4. Which Claude model writes acceptable commentary at the lowest usage.

Phase 2, on the owner's real ad account:
5. System user token with `ads_read`, the current Marketing API version, the Insights fields for purchases and purchase value.
6. Matching ads to products by destination URL handle.

## 16. Designer's calls (owner may override)

- Daily report at 07:00 Brasilia, by email through n8n.
- Kill rule thresholds: 300 sessions in 7 days with no order; scale at 1.3 × break-even ROAS with at least 5 purchases. All in `settings.toml`.
- Phase 2 kill rule reuses the pick's ad test rule and budget from `pra`.
- Profit uses the pick's per-unit economics, labelled "estimated"; real CJ costs are out of scope.
- A separate read-only Shopify token for the analytics agent.
- Shopify orders, not Meta purchases, for revenue and profit.
- Pick ids stored as one JSON product metafield keyed by country by the brand upload; an order's country is its shipping address country.
- One Meta ad account per country (USD and BRL), one read-only token.
- Product ROAS joins Shopify orders to ad sets by Meta's dynamic UTM tags; Meta's purchase value is shown only for comparison.
- Visitors per product = sessions that viewed the product page; Shopify's bot filtering only.
- Phase 1 is ShopifyQL-first and stops at the spike if ShopifyQL is unavailable.
- Days in America/Sao_Paulo; 7-day window rolling, ending yesterday.
- One Claude call per report for commentary only, checked against the numbers, skipped on failure.
- Same repository, new `analytics` package.

## 17. Left to the builder

- Exact GraphQL queries, ShopifyQL queries, Insights fields, table schema.
- Report template details, beyond the layout in section 11.
- The commentary prompt and the number check's exact method.
- Report rows for a product sold in both markets (one row per country is the expected form).
