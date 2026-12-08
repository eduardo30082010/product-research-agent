# Brand Builder Agent: design

Date: 2026-12-07. Status: draft, waiting for the owner's approval.

## 1. Intent

The owner is building a dropshipping business with its own stores, selling to the United States and Brazil. The Product Research Agent (`pra`) finds products. This second agent turns a product the owner approves into a brand and a store that sells it: a name, a logo, a brand kit and a Shopify site, built with inspiration from the stores that already sell the product.

Success: after one command, the owner reviews a finished, unpublished store they would be willing to send ad traffic to, without designing anything by hand.

## 2. Goals, non-goals, anti-goals

Goals:
- From one approved pick, produce 3 brand directions (name, logo, colours, fonts, positioning), let the owner choose one, then build the brand kit and the store.
- One brand per niche, not per product. A later pick in the same niche is added to that brand's store as a new product page.
- One brand for both countries: one Shopify store with two markets (US in USD and English, Brazil in BRL and Brazilian Portuguese).
- Inspiration comes from the best-performing stores that sell the product, judged by free signals.
- The brand kit is reusable by the later marketing and social agents.

Non-goals:
- Ads, ad creatives, social posts, email flows (later agents).
- Publishing the store, taking orders, connecting payments. The owner publishes.
- Placing supplier orders.
- Choosing which product to build around. The owner approves the pick.

Anti-goals (failure even if it runs):
- A name, logo or layout that copies a competitor or a known brand.
- Invented claims on the site: fake reviews, invented sales counts, fake scarcity timers, specs not in the supplier data, delivery times shorter than the pick's freight data. (US FTC rule on fake reviews; Brazil's consumer code.)
- Policy pages with invented business details (legal name, tax id, address).
- A generic template look. The design skills exist to prevent it.
- An image that shows the product differently from the real CJ item (shape, colour, size, parts). The site would promise something that does not ship.
- Silent cost growth: the build must stay inside the Claude Pro plan.

## 3. Constraints

- Same as `pra`: Claude Pro plan only through the Claude Agent SDK, `ANTHROPIC_API_KEY` never set, free data only, Windows 10 PC, Python 3.13 with `uv`. The cost rule in `CLAUDE.md` applies.
- Claude on Pro cannot generate raster images. Logos are SVG written as code. Product photos come from CJ.
- Shopify does not let a program create a store. The owner creates each store and its access token by hand.
- A Liquid theme cannot be previewed without a Shopify store, so the site step needs a store to exist.
- Known from `pra` (2026-12-07): Shopify shops return HTTP 429 to this PC on product pages and `/products.json` after many requests. Inspiration fetches must be few and must tolerate failure.

## 4. Approaches

| Approach | Trade-off | Decision |
|---|---|---|
| A. Code pipeline like `pra`, one model call per creative step | Predictable usage, resumable, unattended; single-pass design tends to look generic and cannot use the design skills' iterative flows | Dropped |
| B. A Claude Code skill the owner runs by hand (`/brand-builder <pick>`) | Best design quality, least code; owner must be present, usage and results less repeatable | Dropped as the main path; used for revisions |
| C. Hybrid: code runs the fixed steps, one Claude session per creative step with the design skills loaded | Fixed steps (fetching, name checks, Shopify upload, Telegram) are cheap and never depend on model judgment; creative work keeps the skills and iteration | **Chosen by the owner** |

## 5. Decisions made by the owner

- Store platform: Shopify.
- Raster images (hero, lifestyle, banners) are made by the owner in ChatGPT with their paid plan, from prompts the agent writes. No image API, no automation of the ChatGPT website (its terms forbid it, and it breaks easily). Logos stay SVG.
- One brand for both countries.
- A niche brand: later picks in the same niche join the same store.
- The brand agent starts only on a pick the owner approves.
- Approach C.
- Fallback if the spike shows a design session cannot run unattended on Pro with the skills: the creative steps (directions, kit, site, product pages) become a Claude Code skill the owner runs by hand (`/brand-builder`, approach B for those steps only). The code steps stay as designed. The design never falls back to plain single calls without the skills.
- A shared base theme: built and tested once (Dawn plus the brand agent's own sections). Each new brand restyles it (colours, fonts, logo, copy, which sections and in what order) and may add new sections. Brands never rewrite the base from scratch.

## 6. Handoff from the research agent (changes to `pra`)

- Each pick saves the competitor pages it was matched to: product URLs from competitor Shopify catalogs (the matches behind `store_count`), Mercado Livre listing URLs, and price-check page URLs. New field on the pick, for example `competitor_urls: list[Evidence]`. Today only the count is kept.
- The report shows each pick's id (the `picks.id` row) so the owner can name it in the command.
- No other change to `pra`. The brand agent reads picks from `data/pra.db` and never writes to `pra`'s tables.

## 7. Commands

- `uv run brand build <pick_id>`: start a new brand around the pick.
- `uv run brand build <pick_id> --brand <slug>`: add the pick to an existing brand's store (the owner decides whether it fits the niche).
- `uv run brand choose <slug> <1|2|3>`: choose a direction after the directions step.
- `uv run brand resume <slug>`: continue after the owner created the store, or after a plan usage pause.
- `uv run brand status`: list brands and the step each one waits on.

Approval in Telegram (a button that starts the build) is a later addition. It needs n8n, which runs in Docker on this PC, to start a process on the host, which needs its own security design.

## 8. New brand: stages

Each stage saves its output before the next one starts, so a build can pause and resume, as in `pra`. A plan usage limit saves state and exits with code 75; `brand resume` continues.

1. **Gather** (code): load the pick (product, supplier offer and images, research summary, top complaints, economics per country, freight days) and its competitor URLs.
2. **Rank inspiration stores** (code): for each competitor store, collect free signals: review count on the product page (schema.org `aggregateRating`), domain age (RDAP creation date), catalog size, Mercado Livre sold count when the store also sells there. Rank them and keep the top 3 to 5. Each signal is labelled as an estimate. One request per page, no retries on 429; a store whose pages do not load is ranked on what is known. Take desktop and mobile screenshots of the home page and product page of each kept store with Playwright.
3. **Directions** (Claude session, Opus 5.5, design skills loaded): from the brief and the screenshots, write a short teardown of what the inspiration stores do well and badly, and the niche the brand will cover. Then 3 directions, each with: name, one-line positioning in English and Portuguese, logo as SVG (main and icon), colour palette, font pairing (Google Fonts or Shopify font library only, for licensing), and why the name reads well in both languages. Output validated against a schema.
4. **Name checks** (code): for each name, domain availability through RDAP for `.com` and `.com.br`; trademark search in the US (USPTO) and Brazil (INPI) where a free source exists, otherwise "unknown, check by hand" with the search link; a similarity check against the inspiration stores' names. A name with an exact live trademark match in the relevant classes, or too close to an inspiration store's name, is replaced once by the session (at most one retry). Results stay as evidence with links and dates; "unknown" is never turned into "free".
5. **Owner choice**: Telegram message with the 3 directions (logos rendered to PNG), the name-check results, and the commands to run. The owner runs `brand choose`; the build continues to the brand kit. While waiting it uses no usage.
6. **Brand kit** (Claude session, design skills loaded): final logo files (main, icon, favicon, social avatar, light and dark), `tokens.json` (colours, type scale, spacing), `DESIGN.md`, a voice guide in English and Portuguese with words to use and avoid.
6a. **Image prompts** (same session, `prompt-master` loaded): one prompt per image the site needs (hero, 2 to 4 lifestyle scenes, one banner), written for ChatGPT image generation, in the kit's style, with size and aspect ratio. A prompt for an image that shows the product names the CJ photo the owner must attach as a reference and says the product must stay exactly as in that photo. Saved as `brands/<slug>/images/prompts.md`.
6b. **Owner step** (second and last pause): Telegram message with the prompts, the CJ photos to attach, and the setup steps. The owner generates the images in ChatGPT and saves them in `brands/<slug>/images/inbox/` with the file names the prompts give; creates the Shopify store (section 10) and puts its token in `.env`; then runs `brand resume`. Missing images do not block the build: their slots use CJ photos and are listed in the final message.
7. **Site** (Claude session, Sonnet 5.5, design skills and Playwright loaded): a copy of the shared base theme (`base_theme/`, Shopify Online Store 2.0, built on Dawn, Shopify's free reference theme), restyled for the brand: homepage, product page, about page, collection page. The session may add sections to the brand's copy; a section that proves useful is moved into the base by hand later. Images from `images/inbox/`: the session compares each image that shows the product with the CJ photo and does not use one where the product looks different (listed in the final message). Code checks format and size and converts to WebP. Product copy in English and Portuguese written from the pick's data; the research's top complaints become answers on the page. The session checks its own work with screenshots of the store's preview and iterates within a turn cap. At the cap, the build stops with its work saved and tells the owner in Telegram; the owner finishes in a Claude Code session.
8. **Upload** (code): Shopify CLI pushes the theme as an unpublished theme. The Admin GraphQL API creates the product (CJ images, variants, prices per market from the pick's economics), the policy pages, the two markets and the Portuguese translations.
9. **Check and notify** (code): `shopify theme check`, desktop and mobile screenshots in both languages, a list of anything left as placeholder, then a Telegram message with the screenshots and the preview link. The owner reviews and publishes. Changes after review happen in a normal Claude Code session in the brand's folder.

## 9. Adding a pick to an existing brand

Gather, then one Claude session (Sonnet 5.5) that writes the product page content in both languages with the existing kit, then Upload (product only) and Check and notify. No directions, no new store. When the pick's price band, audience or tone clashes with the brand kit, the build goes on and the Telegram message flags the mismatch.

## 9a. Product data mapping

- A product is published only in the markets where it has a pick. A market without a pick has no economics, so no price; the product is hidden there.
- Price per market: the pick's `economics.price`, rounded **up** to a retail ending (USD x.99, BRL x,90), so the margin never falls below what `pra` computed.
- One variant: the CJ variant of the pick (`offer.cj_vid`). Images from `offer.image_url` and the CJ product.
- A pick without `competitor_urls` (saved before the `pra` change) is refused with a clear message. There are no such picks today, so no migration.

## 10. Shopify

- One store per brand. The owner creates it: first as a free Shopify Partner development store, so building and previewing costs nothing; it is transferred to a paid plan when the owner decides to launch. To confirm in the spike (section 13).
- The owner creates a custom app in the store with the Admin API scopes the upload needs, and puts the token in `.env` as `BRAND_<SLUG>_SHOPIFY_TOKEN` with the store domain as `BRAND_<SLUG>_SHOPIFY_STORE`. Never in code, reports or Telegram.
- Markets: US (USD, English) and Brazil (BRL, Portuguese). A product is published in the markets where it has a pick, with that pick's price.
- The development store's storefront password goes in `.env` as `BRAND_<SLUG>_STOREFRONT_PASSWORD`, so Playwright can pass the password page for screenshots.
- Business details for policy pages (legal name, tax id, address, support email) come from `config/business.toml`, filled by the owner, with `[us]` and `[br]` sections (Brazil may need a CNPJ and its own address). A missing value leaves a visible placeholder and is listed in the Telegram message; it is never invented.
- Policy pages: shipping (delivery times from the pick's freight, never shorter), returns, privacy, terms, and for Brazil the 7-day right of withdrawal (CDC Art. 49). Written in English and Portuguese by the session from a fixed outline; the owner reviews, ideally with a lawyer, before publishing. "Not legal advice" goes in the Telegram message, not on the page.

## 11. Files

`brands/<slug>/` holds everything for one brand:
- `brief.json`, `inspiration/` (screenshots, store signals), `directions/` (3 directions with SVGs and name checks), `kit/` (logos, `tokens.json`, `DESIGN.md`, `voice.md`), `theme/` (the Shopify theme), `products/<pick_id>.json`.

Build state goes in new tables in `data/pra.db` (`brands`, `brand_stages`), through the same `db.py` helpers.

## 12. Cost controls

- Creative sessions have a turn cap and a screenshot cap per session (defaults set in the spike after measuring).
- Opus only for directions; Sonnet for kit, site and product pages; no model call for fetching, checks, upload or notifications.
- Inspiration: at most 5 stores, 2 pages each.
- The plan usage pause and resume work as in `pra`.

## 13. Spike before the build (phase 1)

Measure or confirm, each with a short note in `docs/spike-notes.md`. Items 1 and 2 come first: they decide the plan's shape (section 5 fallback) and the screenshot method.
1. An Agent SDK session started from Python, signed in with Pro, loads the chosen design skills and Playwright, writes files and runs unattended. Today `llm.py` only makes JSON calls with web tools; file-writing sessions with skills and MCP are new. If this fails, the section 5 fallback applies.
2. Shopify Partner development store: free, theme push with Shopify CLI, preview reachable for screenshots through the storefront password, transfer to a paid plan later.
3. Markets on the plan the owner will buy: fixed product prices per market, Portuguese translations through the API.
4. Payments for Brazil: whether Shopify Payments is offered; otherwise Mercado Pago or Pagar.me. Owner's setup, but the design must not assume a gateway.
5. RDAP works for `.com` (Verisign) and `.com.br` (registro.br).
6. Free trademark search: whether USPTO and INPI offer one usable from code.
7. Whether Playwright, as a browser, gets 429 from the inspiration shops like `httpx` does.
8. Plan usage of one full build.

## 14. Designer's calls (owner may override)

- The owner says whether a pick joins an existing brand (`--brand`), instead of a model judging niche fit.
- Free Partner development store first, paid plan at launch.
- Dawn under the shared base theme.
- Products only in markets with a pick; prices rounded up; one variant per pick.
- A design session that hits its cap stops, saves and notifies; no rough theme is uploaded as if finished.
- A niche mismatch is flagged, not blocked.
- `business.toml` with `[us]` and `[br]` sections; policy pages in both languages.
- Logo as SVG; fonts from Google Fonts or the Shopify font library only.
- Opus for directions, Sonnet for the rest.
- At most one name retry per build; the owner sees every check result.
- Same repository as `pra`, a new `brand` package beside it, reusing `llm.py`, `db.py`, `http.py`, `notify.py`.
- Telegram approval button left for later.
- The n8n workflow gets a new message type for brand notifications (photos and text).

## 15. Left to the builder

- Exact schemas, prompt wording, turn and screenshot caps (after the spike).
- The exact skill set per session, from the skills installed and inspected on 2026-12-07/08 (see section 16). Sessions load skills from `~/.claude/skills` only if the spike (section 13, item 1) shows the SDK can; otherwise the section 5 fallback applies.
- Store ranking weights.
- Admin API scopes and GraphQL mutations.

## 16. Installed skills and where they serve

Inspected under the owner's global `CLAUDE.md` rule and installed in `~/.claude/skills` on 2026-12-07/08.

| Stage | Skills |
|---|---|
| 3 Directions | `competitor-branding`, `brand-positioning`, `brand-naming`, `logo-design`, `ui-ux-pro-max` (palettes, font pairings with licences) |
| 6 Brand kit | `logo-design` (variants, 16 px test), `brand-voice`, `brand`, `design-system` |
| 6a Image prompts | `prompt-master` |
| 7 Site | `shopify` (Liquid, theme validation, Admin API, CLI), `impeccable`, `design-taste-frontend`, `ui-ux-pro-max` (UX checklist) |
| 9 Product pages (add to brand) | `brand-voice`, `shopify` |

Never used by the brand agent: the `design` skill's logo, icon and CIP generators (paid image APIs: Gemini, AtlasCloud, MuAPI, UberLLM). The `shopify` skill runs with telemetry opted out (`~/.config/shopify-ai-toolkit/opt-out`), installed without its plugin hooks.
