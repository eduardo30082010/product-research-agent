# Deep research on one pick: `pra deep <pick_id>`

Status: draft, 2026-12-15, waiting for the owner's approval.

## Why

The daily run ends with up to 5 picks per list and country. Before the owner spends effort on one
(the brand, the store, ads), they want a closer look at that one product, to decide whether it is
worth it:

- who sells it,
- the price it sells for (average and median),
- how much those sellers make from it each month, where that can be known.

The daily run cannot afford this for every shortlisted product: its price check makes 1 web search,
opens up to 8 shop pages and keeps up to 6 prices. The owner runs the deep research by hand, on the
picks they care about.

## Goals

- One command, `uv run pra deep <pick_id>`, run by the owner on one saved pick.
- A wider seller search than the daily run: more eBay listings (US) and more shop pages (US and BR).
- For each seller found: the link, the price and, for eBay, units sold per month and revenue per month.
- The average and median price, and the economics (profit per order, break-even ROAS) at the median.
- A report file, and the same Telegram delivery the daily run uses.
- Pick ids visible in the daily report and Telegram summary, so the owner knows what to type.
- Remove the empty `us = []` list from `config/competitor_stores.toml`: the research finds stores itself.

## Non-goals

- Whole-store revenue for Shopify stores. Shops do not publish sales; the tools that estimate them
  (Store Leads, Similarweb) are paid, which goes against the cost rule. The report says "unknown".
- A Claude-written verdict on whether the pick is worth it. The owner decides from the numbers; the
  daily critic already argues against each pick.
- Mercado Livre sold counts for BR picks. The app is waiting for approval; add them in a later change.
- Changing the saved pick, the daily run, or later runs' prices. The deep research only reports.
- Running the deep research automatically.

## Anti-goals

- A number the agent did not read. Every price and sold count links to its listing or page; a value
  that could not be read is "unknown", never estimated by a model.
- Saving eBay seller usernames anywhere (eBay "not persisting eBay data" exemption, commit e55b081).
  The report numbers eBay sellers (seller 1, seller 2) and links each listing; the username stays in
  memory only.
- More than a few cents of plan usage per run, and any paid API (project cost rule).

## Constraints

- Claude only through the Pro sign-in (`ctx.llm`), never `ANTHROPIC_API_KEY`.
- eBay Browse API, application token (already in `src/pra/sources/ebay.py`). Checked live on
  2026-12-15: `GET buy/browse/v1/item/{item_id}` returns `estimatedAvailabilities[].estimatedSoldQuantity`
  (sold over the listing's life) and `itemCreationDate`. The search summary has `itemCreationDate`
  but no sold count. Default Browse quota is 5,000 calls a day; one deep run makes about 1 search
  plus up to 30 item calls.
- Shop prices are read by code from the page's product data (`pricecheck.read_prices`), because shops
  refuse Claude's page fetcher. Only pages named in the same call's search results are opened.
- Secrets stay in `.env`; no code prints them.

## Approaches considered

1. **eBay plus a wider shop search, worked out by code (chosen by the owner, 2026-12-15).** eBay
   gives sellers, prices and sold counts free; 3 Haiku web searches find more shops; code computes
   everything. Almost no plan usage.
2. Option 1 plus a Sonnet write-up on whether the pick is worth it. More plan usage; repeats the
   daily critic.
3. A paid store-revenue tool for whole-store revenue. Monthly fee; against the cost rule.

## Design

### Choosing the pick

- `db.save_pick` already returns the pick id (`picks.id`). The report shows it on each pick heading,
  for example `#### 1. Magnetic Car Phone Mount (pick 42)`, and the Telegram summary carries it
  through `notify.summary`, which reads those headings. Builder's call: the exact wording.
  - Picks are saved after the report is written (pipeline step 9). The report needs the ids, so the
    builder must either save picks before rendering, or reserve ids first. This is the one ordering
    change in the daily run.
- `uv run pra deep` without an id lists the picks of the last 14 days: id, date, country, list, name.
- `uv run pra deep <pick_id>` with an unknown id prints one line and exits with code 2.

### What one deep run does

For the saved pick (its `Pick` JSON from the `picks` table):

1. **eBay (US picks only).** One search with `limit=200` (eBay's maximum for one page) and the same
   filter as the daily run. Keep listings whose title names the product (`lists_product`) and is not a
   pack or part (`_NOT_ONE_ITEM`), one per seller, best match first, up to 30. For each kept listing,
   one `getItem` call: sold count, creation date, current price.
   - Months listed = days since `itemCreationDate` / 30.44, at least 1 (a listing a week old is not
     multiplied up).
   - Units per month = sold / months listed. Revenue per month = units per month x current price.
   - These are averages over the listing's life. The report says so in one line.
   - A listing without a sold count shows "unknown" for both.
2. **Shops (US and BR).** One Haiku price-check call like the daily run's (`_check_price` prompt and
   `read_prices`), but with 3 web searches, up to 20 pages named and opened, and up to 20 prices kept.
   Same blocked sites, same "only pages in this call's search results" rule. Shops have no sold counts.
3. **Prices.** All accepted prices (eBay and shops): count, average, median, lowest, highest.
4. **Economics at the median.** `compute_economics` with the pick's offer and freight, the median
   price, and the exchange rate saved for the pick's run (`db.load_fx`). Shown next to the pick's
   original economics, so the owner sees what changed.
5. **eBay totals.** Units per month and revenue per month summed over the eBay sellers with a count.

### Output

- `reports/deep/<YYYY-MM-DD>-pick-<id>.html` and `.md`, built like the daily report (same template
  style, every number linked). Sections: the pick (name, country, list, supplier cost), the price
  summary, economics (original vs at the median), the eBay seller table (seller number, link,
  price, sold, listed since, units/month, revenue/month), the shop table (shop domain, link, price),
  pages that gave no price (counts by reason, as in the daily run), and Claude usage.
- Telegram: the same webhook and workflow, through `notify.notify`, exit code 0, with the deep
  report as `report.html`. `notify.summary` gets the deep report's markdown; the builder makes sure
  its headings produce a useful summary (pick name, median price, profit per order, eBay
  units/month), or gives the deep report its own summary function. `notify.notify` picks the newest
  `reports/*/report.html` today, so it needs the deep report's path passed in (Claude's call: an
  optional `html` argument, the daily run unchanged).
- Nothing is written to the database. Running it again on the same pick makes a new file for that day
  (the same day overwrites).

### Errors

- eBay keys missing or eBay down: the eBay part is skipped with one error line in the report; shops
  still run.
- The Claude call fails or hits the usage limit: the shop part is "unknown" with the reason; the eBay
  part is still reported. A usage-limit stop exits 75 like the daily run.
- Exit codes: 0 report written, 2 bad id, 75 usage limit, 1 anything else.

### The `us` store list

- Delete the `us = []` line (and its use in the comment) from `config/competitor_stores.toml`.
  `load_stores` already treats a missing `us` key as empty, and `discovered` entries tagged `# US`
  keep working.
- README "Step 5": say the agent finds competitor stores itself; the owner may still add a Brazilian
  store to `br`.

### Tests

- eBay: sold-count and months math (a new listing, a missing count, a price range), one per seller,
  no username in the written files.
- Shop part: the wider limits are passed, the 3-search budget is charged.
- Pick lookup: unknown id, the list without an id.
- Report: the pick id appears in the daily report heading and in the Telegram summary.

## Calls made by Claude (owner may change)

- Pick ids are shown in the daily report rather than choosing a product by name.
- 30 eBay sellers, 3 web searches, 20 shop pages and 20 prices: wide enough to see the market, a
  few cents of plan usage.
- Months listed has a floor of 1 month.
- Economics use the exchange rate of the pick's run, not today's.
- The deep report goes to Telegram through the existing workflow.

## Left to the builder

- Where the code lives (a new `src/pra/deep.py` is the expected shape) and how it shares code with
  `stages/research.py` (pass limits as parameters rather than copy the functions).
- The `EbayClient` additions: a `limit` argument on `search`, an `item(item_id)` method.
- The deep report template.
