# Product Research Agent: design

Date: 2026-11-28. Status: approved by the owner. Supersedes the costs, data sources and model calls in `PLAN.md`.

## 1. Intent

The owner is starting a dropshipping business with their own online store, selling to the **United States** and **Brazil**. They want a weekly report of products that are rising now and have a good chance of staying profitable for a long time. This is the first of four agents. Design, marketing and social media agents come later and will use this agent's picks.

Success: the report regularly surfaces products the owner would test with ads, and the picks it rates highly do better in those tests than random picks.

## 2. Goals, non-goals, anti-goals

Goals:
- One weekly report per country, produced without manual work.
- Two lists per country: **Proven and rising** and **Emerging** (section 7).
- Each pick shows profit per order, evidence links, a confidence level, and a small ad test plan.
- A history of every pick, re-checked after 4, 8 and 12 weeks.

Non-goals:
- Building the store, writing ads, or posting to social media.
- Selling on marketplaces. The store is the owner's own website.
- Placing supplier orders.

Anti-goals (failure even if it runs):
- Numbers without a source. One invented margin can cost real money.
- Picks that break the category exclusions (section 5).
- Silent cost growth. The run must stay inside the owner's Claude Pro plan.
- Heavy scraping that breaks a site's terms or gets the owner's IP blocked.

## 3. Constraints

- **Money:** only the owner's existing Claude **Pro** subscription. No paid data services and no API billing.
- **Models through the plan:** model calls go through the Claude Agent SDK, signed in with the Pro plan. `ANTHROPIC_API_KEY` must not be set, or usage is billed to the API instead. Anthropic paused a planned billing change for SDK usage on plans in June 2026; it could return, so the model layer must be swappable.
- **Pro plan limits:** a five-hour session limit and a weekly limit, shared with the owner's own Claude use. Fable models are not included on Pro (pay-as-you-go credits only), so they are not used.
- **Machine:** Windows 10 PC that must be on at run time. Python 3.13 via `uv`. Weekly run through Windows Task Scheduler.
- **Free data only:** see section 6. There is no reliable free source for US search trend history.

## 4. Approaches considered

| Approach | Trade-off | Decision |
|---|---|---|
| A. Python pipeline, code controls the stages, models only where judgment is needed | Most control and lowest usage; more code to write | **Chosen** |
| B. Claude Managed Agents, scheduled in Anthropic's cloud | No PC needed; beta, billed per session-hour and via API, which breaks the Pro-only constraint | Rejected |
| C. Claude Agent SDK as the whole agent, free-roaming | Fastest prototype; usage hard to predict and control | Rejected as the main design; the SDK is still used as the model layer inside A |

## 5. Scope: markets and categories

Markets: United States (prices in USD) and Brazil (prices in BRL). Reports are written in English.

Included categories: **home**, **fitness**, and **electronics accessories without batteries or radios** (for example stands, mounts, cable organizers, wired gadgets).

Excluded (hard filter): supplements and ingestibles, cosmetics applied to skin, baby safety items, anything with a battery, anything with Bluetooth, Wi-Fi or another radio, clothing and other sized items, fragile items (glass, ceramics), weapons and items needing a licence, and products that look like a known brand or patented design.

## 6. Data sources

| Source | Use | Access |
|---|---|---|
| CJ Dropshipping API v2 | Supplier products, variants, stock per warehouse, freight cost to US and BR | Free account and API key; daily quota to respect |
| Mercado Livre API | Brazil demand signals: trend terms, search results, sold counts | Free app registration; exact trend endpoint behaviour to be confirmed in phase 1 |
| YouTube Data API v3 | Durability signal: review and unboxing video counts and dates over the last 12+ months, per product | Free Google Cloud key; 10,000 units per day by default |
| Public Shopify `/products.json` | Competitor catalogs and prices; how many stores sell a product | Public; low request rate |
| Claude web search and web fetch (through the SDK) | Reviews, complaints, news, Amazon best-seller and mover pages, TikTok trend pages; competitor prices on public pages when no other source gives one (section 14) | Included in the plan; light use only |
| Own SQLite history | Week-over-week signals; the best durability evidence once a few months of history exist | Local |

Perplexity is an optional later addition. Its answers would count as leads, never as verified numbers.

## 7. Pipeline

Each stage writes its output to SQLite before the next stage starts, so a run can resume.

1. **Collect** (code): pull candidates per category and country from CJ, Mercado Livre, web search, and competitor stores.
2. **Normalise and deduplicate** (Haiku 5.5): one product record format; merge the same product from different sources.
3. **Hard filters** (code): category exclusions, price band, weight, delivery time, supplier stock, landed-cost margin (section 8).
4. **Signals** (code): YouTube history, store count, Mercado Livre sold counts, own history.
5. **Shortlist** (code): rank by a pre-score from the parts code can compute (demand and durability, unit economics, competition by store count); keep the top 15 across both countries. Supplier and risk parts are scored after deep research, and the final ranking happens after the critic. A product without a competitor price is eligible when it would qualify for a list if its price were a competitor median (provisional; owner's decision, 2026-12-02). Its list is assigned only after research, with its real price source.
6. **Price check and deep research**: for a shortlisted product without a competitor price, in either country, one Haiku 5.5 call with 1 web search first reads up to 6 current competitor prices on public pages (**price check**; owner's decision, 2026-12-02). Code checks and applies these prices (**repricing**, sections 8 and 14). A product that fails gets no deep research and never reaches the critic. All price checks come first, so the other products share the web searches left. Then deep research (Sonnet 5.5): for each product left, demand evidence, competition, top review complaints, supplier quality, and legal or ad-policy risk.
7. **Critic** (Opus 5.5): argue against each product that is left; reject weak ones with a stated reason.
8. **Report** (Opus 5.5 for the text; code for numbers and layout).
9. **Track** (code): store picks; re-collect signals for picks 4, 8 and 12 weeks old.

List definitions:
- **Proven and rising:** evidence of steady demand for 12 months or more, and growth in the last 90 days.
- **Emerging:** first evidence within the last 90 days, with fast growth. Higher risk, labelled as such.

Up to 5 picks per list per country (20 at most). The rules are never loosened to fill a list (owner's decision). A list with too little evidence shows fewer picks, or none, with a note on what evidence is missing. US Proven picks are expected to be rare until a few months of own history exist.

## 8. Economics (all in code)

Per product and country:

- Landed cost = product cost + shipping + import tax + payment fees + return allowance.
- **US:** import tax uses a configurable duty rate on Chinese-origin goods (default 30%, to be reviewed by the owner; US tariffs changed several times in 2026).
- **Brazil:** if the item ships from outside Brazil, add import tax (default 60%) and ICMS (default 17%). If it ships from a Brazilian warehouse, no import tax. Brazil rules are from third-party sources and must be confirmed.
- Payment fees default 4%; return allowance default 5%.
- Contribution before ads = selling price − landed cost. Break-even ad return (ROAS) = selling price ÷ contribution before ads.
- Selling price = median competitor price found; if none, landed cost × 3.
- Competitor prices come from competitor stores (US) and Mercado Livre (Brazil). When these give none, they come from public pages read in the price check (owner's decision, 2026-12-02). Such prices count only when the evidence check accepts them and they come from at least 2 different sites (section 14). Code then computes the economics again with their median and runs the hard filters below again. A product that fails them is dropped with a counted reason.

Default hard filters (all configurable): contribution before ads at least 50% of price; break-even ROAS at most 2.5; US price USD 25-120; Brazil price BRL 80-500; weight up to 2 kg; delivery up to 12 days for the US and 15 days for Brazil; supplier stock at least 200 units.

## 9. Scoring

Weights (starting values, tuned after real ad tests): demand trend and durability 30, unit economics 25, competition 15, supplier reliability 15, risk 15. Each part is scored 0-10 by code from the signals and research fields; models do not produce the score directly.

Confidence: **high** when at least three independent sources agree, **medium** with two, **low** with one. US picks will often be lower confidence until own history builds up, because there is no free trend history.

## 10. Evidence rule

- Every number in the report links to its source and the date it was retrieved.
- Model output is structured JSON, validated against a schema. A missing value is stored as "unknown", never guessed.
- Models never do arithmetic; code computes all money and scores.

## 11. Report

- Files: `reports/YYYY-MM-DD/report.html` and `report.md`.
- Per country: the two lists, each pick with photo link, supplier link, landed cost breakdown, profit per order, break-even ROAS, score breakdown, confidence, top risks, evidence links, and an ad test plan.
- Ad test plan per pick: suggested test budget (default USD 50, or BRL equivalent), and pass rule: cost per purchase at or below contribution before ads, after at least 2,000 impressions.
- A section on past picks: how their signals moved after 4, 8 and 12 weeks.
- A run summary: candidates collected, filtered out by reason, Claude usage, errors.

## 12. Running and usage limits

- Windows Task Scheduler starts the run every Sunday at 02:00 local time.
- Hard caps per run: 15 deep dives, a fixed number of web searches (default 40).
- If a Claude call fails because of a usage limit, the run saves its state and exits. Task Scheduler retries every 5 hours, up to 4 times, and the run resumes from the last finished stage.
- Secrets (CJ key, YouTube key, Mercado Livre app credentials) live in `.env`, never in code or reports.

## 13. Decisions made by the designer (owner may override)

- Electronics limited to accessories without batteries or radios.
- English report; USD and BRL prices.
- All numeric defaults in sections 8, 9, 11 and 12.
- Models: Haiku 5.5 for extraction, Sonnet 5.5 for research, Opus 5.5 for critic and report. Fable not used because Pro does not include it.
- Sunday 02:00 schedule.

## 14. Clarifications from the builder review (designer's calls)

- **Plan access:** Anthropic's help pages confirm Agent SDK use signed in with a plan draws from plan limits, and that Pro excludes only Fable models. Phase 1 starts with a spike: one unattended SDK call each to Haiku 5.5, Sonnet 5.5 and Opus 5.5, plus one web search, run from Task Scheduler. If unattended sign-in fails, the fallback is a one-click manual run by the owner; no API key.
- **Web search usage:** measured in the spike. If it costs too much of the weekly limit, lower the search cap before adding any scraping.
- **CJ origin unknown:** if CJ does not show stock in a Brazilian warehouse, assume the item ships from abroad and apply Brazil import tax.
- **No competitor price:** allowed only in the Emerging list, labelled low confidence, and the unit economics part is capped at 5 of 10. This rule applies after repricing: a product that was shortlisted only for Proven and has no confirmed competitor price is dropped with the reason "no confirmed competitor price".
- **Competitor prices from public pages (owner's decision, 2026-12-02):** the price check reads competitor prices from public pages through Claude's web tools, with links as evidence. It applies to any shortlisted product without a competitor price, in either country (US prices in USD, Brazil prices in BRL). An invented price is the worst failure, so code decides which prices count:
  - The currency is the country's, and the price is a positive number.
  - The link is an http(s) page that the web tools opened in the same Claude call, or one search hit that came with its own text. Plain search text (a list of links, then words about all of them) confirms nothing, and neither does a page that did not open.
  - The page is not for another country: not under another country's domain (.ca, .com.au, .pt; generic ones such as .co and .io are fine), and not a country subdomain or folder such as /en-ca/.
  - The price appears in that same tool result as a whole number token, with a currency or the word "price" next to it. For Brazil, the currency (R$, BRL, reais) is required unless the site is under .br. A number with another currency near it does not count, and neither does a plain "$" on a page that names another dollar or peso, or a number that the model wrote in its own fetch request.
  - The words next to the number do not give it another meaning: an instalment, an old or list price, a discount, shipping, a minimum order, a range, an average, a price per unit, a used item, a rating or a measure. A number that the page calls an old price is not accepted from another place on that page.
  - Each page gives one price, the lowest confirmed one, so pack sizes and variants cannot outvote another site.
  - Accepted prices come from at least 2 different sites (registrable host; www and other subdomains do not count as another site). With fewer, the product keeps its estimated price and the rule above applies.
  - Rejected prices are dropped and counted in the run summary. Each accepted price is stored as evidence with its link and date.
  - Repricing uses only saved data, so a resumed run gives the same prices without new Claude calls. Dropped products are never sent to the critic.
  - Pages are read only when the web tools open them normally. A page that refuses is skipped: the agent never works around a rate limit or bot protection. No cap changes.
- **Exchange rate:** Banco Central do Brasil PTAX USD/BRL rate (free), fetched once per run and stored with the run.
- **Independent source:** a distinct provider (CJ, Mercado Livre, YouTube, competitor stores, web pages from different sites). Two signals from one provider count as one source.
- **Exclusion filter:** keyword rules on CJ fields first, then a Haiku 5.5 check. If either is unsure, the product is excluded.
- **Scoring formulas:** the builder writes each 0-10 formula from the signals, documented in code and shown in the report's score breakdown.
- **Partial runs:** a run resumes only within 3 days of its start. After that it is marked abandoned, and the next Sunday starts fresh.

## 15. Left to the builder

- Project layout, module boundaries, and test approach.
- Exact CJ, Mercado Livre and YouTube endpoints and quota handling.
- Database schema.
- How competitor stores are discovered (web search seeds plus an owner-editable list).
- HTML styling.
- Whether the Agent SDK needs a separate Claude Code install on Windows, and how sign-in works for unattended runs.
