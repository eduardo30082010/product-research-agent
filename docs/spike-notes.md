# Spike notes

## 2026-11-29: Claude plan access (Task 2)

- `claude-agent-sdk` 0.2.189 bundles Claude Code CLI 2.1.332 at `.venv/Lib/site-packages/claude_agent_sdk/_bundled/claude.exe`.
- First `pra spike` from inside the Claude desktop app: all four calls failed with
  `Not logged in · Please run /login`. The desktop app signs in through its own host
  connection; the bundled CLI has no stored plan sign-in (`~/.claude/.credentials.json`
  holds only MCP connector tokens).
- Needed: the owner signs in once with the bundled CLI (`/login`, Claude account, Pro plan),
  from a normal PowerShell window. Then rerun `uv run pra spike` from that window and from
  Task Scheduler.
- Usage-limit detection implemented (not yet observed live): `RateLimitEvent` with
  status `rejected`, `AssistantMessage.error == "rate_limit"`, or an error `ResultMessage`
  with HTTP 429 or "usage limit" text.

## 2026-11-29: after owner sign-in

- Owner signed in the bundled CLI with the Pro plan (`subscriptionType=pro`).
- `uv run pra spike` with Claude/Anthropic env vars removed: Haiku 5.5 ok (4.2 s), Sonnet 5.5 ok (3.2 s),
  Opus 5.5 ok (4.0 s), Sonnet web search ok, 1 search (10.3 s).
- Same spike started by a one-off Task Scheduler task (current user, interactive logon type): exit 0,
  all four ok. Task removed afterwards. Unattended runs work while the owner is logged on to Windows.
- Gotcha: a run started from inside the Claude desktop app inherits its `CLAUDE_*`/`ANTHROPIC_BASE_URL`
  variables. Scheduled and terminal runs do not. Test live runs from a normal terminal or the scheduler.
- Plan usage per spike: not measured (owner can compare `/usage` before and after). Measured in Task 15.

## 2026-11-29: Mercado Livre and Shopify (Task 7)

No Mercado Livre app credentials exist yet, so nothing was called with a token. These findings come
from the official docs at developers.mercadolivre.com.br (pt_br pages, read 2026-11-29) and one
keyless call.

- **Token flow.** `POST https://api.mercadolibre.com/oauth/token`, form fields `grant_type=refresh_token`,
  `client_id`, `client_secret` and `refresh_token`. The access token lasts 6 hours (`expires_in` 21600).
  The refresh token works once only: each refresh returns a new one, and only the latest one is accepted.
  It expires after 6 months. Tokens are also cancelled if the password or the client secret changes, if
  the user revokes the grant, or if the app makes no API call for 4 months. A rejected token answers
  HTTP 400 `invalid_grant`.
- **First refresh token.** The owner must do the authorization-code flow once in a browser. Open
  `https://auth.mercadolivre.com.br/authorization?response_type=code&client_id=APP_ID&redirect_uri=URL`,
  then POST `grant_type=authorization_code` with the code. The user must be the account admin, not an
  operator. Then put the refresh token in `ML_REFRESH_TOKEN`.
- **Token storage.** `MLClient` saves the newest access token, its expiry and the newest refresh token
  to `data/ml_token.json` (git-ignored, written atomically). Later runs prefer that file over `.env`. If
  the saved refresh token is rejected, the client tries the `.env` one once.
- **Trends.** The docs (updated 2025-05-27) show `GET /trends/MLB` and `GET /trends/MLB/{category_id}`,
  both with `Authorization: Bearer $ACCESS_TOKEN`. The reply is an array of 50 `{keyword, url}` objects,
  updated weekly. The first 10 are the fastest-growing searches, the next 20 the most wanted, and the
  last 20 the most popular. The docs do not say whether the user's own app token is enough, or whether
  the endpoint needs other permissions. Expected: it works with the owner's token. Not yet confirmed.
- **Item search.** The "Busca de itens" page (updated 2026-08-31) documents `/sites/$SITE_ID/search`
  only by `seller_id` or `nickname`. The nickname search is being removed, and the seller search is
  moving to `/users/{id}/items/search`. The page no longer shows a keyword (`q=`) search. Public item
  resources give `available_quantity` only as ranges and no longer list `sold_quantity`. Community
  reports (GitHub mercadolibre/golang-restclient issue 9, an r/devBR thread, a third-party blog that
  tested on 2026-10-11) say `GET /sites/MLB/search?q=` answers 403 `forbidden`, even with a Bearer
  token. Expected: `MLClient.search` returns `[]` and records one 403 error per run. Brazil competitor
  prices then use the fallback price, so those items can only reach Emerging with low confidence.
- **Keyless call.** `GET https://api.mercadolibre.com/sites/MLB/categories` without a token answered
  HTTP 403 `PA_UNAUTHORIZED_RESULT_FROM_POLICIES`. Public resources need a token now too.
- **Category IDs** in `config/settings.toml`: MLB1574 Casa, Móveis e Decoração; MLB1276 Esportes e
  Fitness; MLB1051 Celulares e Telefones. They come from mercadolivre.com.br pages: official-store
  lists filtered by `category=MLB1574` and `category=MLB1051`, and a page category map with
  `'MLB1276':'Esportes e Fitness'`. The docs' category sample is for Argentina (MLA1574, MLA1276,
  MLA1051), with the same top-level numbers.
- **Fixtures.** The `tests/fixtures/ml_*.json` files (token, trends, `invalid_grant`, 403) are the
  documented samples with placeholder values. `ml_search.json` uses the older search reply shape with
  the documented item fields. It is not a live reply.
- **Shopify.** `shopify_*.json` follows the public `/products.json` shape. It is not a live reply.
  The fetcher stops at an empty page, and also when a store ignores `page` and repeats page 1.
- **To confirm in the Task 15 live run:** trends with the owner's token, the status of `search?q=`,
  and whether `sold_quantity` is present. Save one real reply per endpoint over the fixtures.

## 2026-11-30: first live runs (Task 15)

- Live run 1 (32 min, exit 0): 76 candidates, all 152 product-country pairs rejected as "missing data".
  Root cause: live CJ `product/query` variants return `"inventories": null` (the documented sample has
  them), so every offer had empty stock. `product/stock/queryByVid` works (`{'CN': 2007}`). Fix 4332d51:
  the pipeline asks the stock lookup once for the offer it uses.
- Live CJ also confirmed: `variantWeight` is in grams (130.0 -> 0.13 kg); freight quotes from CN to US
  work; some products have no BR shipping option (freight cost None -> filtered).
- Live YouTube (relevance-filtered, extrapolated past 50): "Resistance Loop Bands" [26, 68, 25, 31]
  (steady, no recent growth), "Travel Cable Organizer Bag" [39, 36, 43, 18] (steady and rising).
- Claude usage, run 1 (no deep dives): Haiku 4 calls, Sonnet 1 call (web leads, 5 searches).

## 2026-12-02: competitor stores

- Searchers found 23 Shopify stores (12 US, 11 BR) whose meta.json currency and products.json checked out.
  Their checks used a browser-like User-Agent, which they should not have; the agent itself identifies
  as `pra/0.1 (weekly product research, light use)` and will not disguise itself.
- Re-checked with the agent's own reader: 20 of 23 answered HTTP 429 to every attempt (products.json),
  including all 12 US stores. Only 3 BR stores answered: casaquetem.com.br (home), letssports.com.br
  (fitness), lojascasa.com.br (electronics). Those 3 are now in config/competitor_stores.toml.
- Not yet known whether the 429s were a short-term limit after the searchers' requests from the same IP
  or a standing block on automated readers. A later retry with the same honest client will tell.
- Not added (429): US dgcgadget.myshopify.com, gotta-have-stuff-2.myshopify.com, kitchencentrals.com,
  organizeit.com, deskerysupply.com, thefitnessoutlet.com, activelifeusa.com, habersport.com,
  your-gym-my-gym.myshopify.com, knutsoninnovation.myshopify.com, cyberguys.com, myproessentials.com;
  BR terracasadecor.com.br, decorpremiumbr.com, fc52c5-4.myshopify.com, lemarmagazine.com.br, tryex.com.br,
  pistaecampo.com.br, dailysetup.com.br, lojafluxotech.com.br.

## Brand agent spike A (2026-12-08): a design session on the Pro plan

Script: `scripts/spike_brand_session.py --variant P`. Agent SDK 0.2.189, model `claude-sonnet-5-5`, signed in with the Pro plan, `ANTHROPIC_API_KEY` not set.

Variant P: the `logo-design` skill copied into the session folder's `.claude/skills`, `setting_sources=["project"]`, `skills=["logo-design"]`, `cwd` the session folder, `allowed_tools` Read, Write, Edit, Glob, Grep, Bash, `permission_mode="acceptEdits"`, `include_hook_events=True`.

- Result: **pass.** The session called `Skill` with `logo-design`, wrote `logo.svg` (a valid SVG wordmark built from shapes, no font) and a 16 px icon variant, ran `uv run brand shot` on it 4 times, read the screenshots and corrected the logo. No prompt waited for input. No hook event arrived, so none of the user's hooks (caveman, ponytail, claude-mem) ran in the session.
- Time: 86 seconds, 11 tool calls.
- Usage: 18 input, 8,270 output (4,573 of them thinking), 365,457 cache read, 58,825 cache write tokens. The share of the 5-hour limit was not reported.
- Variant U (user skills) was not needed. It would also load the user's hooks.

Verdict: **sessions work.** Phase 2 keeps approach C. Brand sessions copy the skills they need into the brand folder's `.claude/skills` and use `setting_sources=["project"]`, so the user's own hooks and settings stay out of them.

## Brand agent spike C (2026-12-08): free web checks

Script: `scripts/spike_brand_web.py`.

**RDAP (item 5): works, free, no key.** `https://rdap.org/domain/<domain>` redirects to the registry's own server. For `.com` that is `rdap.verisign.com`, for `.com.br` it is `rdap.registro.br`.
- Registered domains answer 200 with an `events[]` entry `eventAction == "registration"`: google.com 1997-09-15, globo.com.br 1996-10-25.
- Free domains (two random 14-letter labels) answer 404.
- So 404 means free, 200 means taken, and anything else means unknown.

**Trademarks (item 6): no free search that code may call, in either country.** Both offices give the owner a search link only.
- USPTO: the TSDR API looks up a known serial number, not a name, and needs a registered key. The Open Data Portal is free, but the search found no trademark name search in it. Name search exists only on the website: https://tmsearch.uspto.gov/
- INPI: no public API. Name search exists only on the pePI website: https://busca.inpi.gov.br/pePI/jsp/marcas/Pesquisa_classe_basica.jsp
- Third-party APIs (Apify, Infosimples) scrape these sites and charge, so they break the free-data rule and are not used.
- Trademark status stays "unknown" with the office's search link, and the owner checks the chosen name by hand.

**Shop pages and 429 (item 7)**, tested on the 3 stores in `config/competitor_stores.toml`:
- Home page: loads with `httpx` (`pra.http.get_page`) and with Playwright on all 3.
- `/products.json?limit=250`: HTTP 429 on all 3.
- So the browser is not needed to get pages. Catalog size from `/products.json` cannot be read from this PC, and asking for it spends a request per store for nothing.
- Product pages were not tested: getting their URLs needs `/products.json`, which answers 429.
