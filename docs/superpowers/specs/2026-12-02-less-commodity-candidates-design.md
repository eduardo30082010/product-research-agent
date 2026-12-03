# Less commodity candidates: design

Approved by the owner on 2026-12-02 ("Yes, build it"). Adds to `2026-11-28-product-research-agent-design.md`; nothing there is relaxed.

## Why

The store needs products it can charge well for over the long term. In run 3, 213 of 217 leads came from page 1 of CJ's `product/listV2` search for 12 fixed generic phrases ("storage", "yoga"). That index covers a small part of CJ (14 fitness products at USD 6-30, against 1,021 in `product/list`). Each lead was then renamed to a generic product and searched again, which could swap it for a cheap unrelated item ("Pilates board" matched a USD 0.50 item).

## Goals

1. CJ leads come from CJ categories (`product/list`): newest first, supplier cost USD 6-30. This replaces the 12 phrases (`seed_keywords`).
2. A candidate that came from a CJ lead keeps that lead's own CJ product. When several CJ leads were grouped, one with enough stock is preferred. Other candidates keep today's search, with a minimum supplier cost of USD 6.
3. The existing Haiku grouping call leaves out plain commodities and seasonal goods. No extra Claude call per batch.

## Non-goals

- No change to the hard filters, the caps, the lists, the price check or the Brazil rules.
- No promise of picks: the price check still decides.

## Approaches considered

- **CJ categories (chosen).** More specific and newer products, a cost floor, one CJ call per category.
- **More specific search phrases.** CJ's search matches loosely and returned jackets and lamps.
- **A list of ideas from Sonnet.** The ideas cannot be matched on CJ's search, and it costs plan usage.
- **CJ's "listed" and stock filters.** In tests they did not filter reliably.
- **A commodity rule only in the per-product exclusion check.** It costs one call per product, later in the run.

## Constraints

- CJ: 1 request per second, 50,000 points per day. Claude: the owner's Pro plan only.
- About the same number of grouping calls as today: 9 categories x 30 leads.

## The builder's calls

- Categories (read from CJ on 2026-12-02). Home: Kitchen Storage, Bathroom Storage, Cooking Tools, Home Office Storage. Fitness: Fitness & Bodybuilding, Sports Accessories. Electronics accessories: Holders & Stands, Tablet Accessories, Camera & Photo Accessories. They live in the settings as `cj_categories`, with the cost band `cj_cost_usd`.
- The product is found again by the CJ id inside the lead's own link, so no saved record changes shape.
- The cost floor also applies to the variant: a USD 0.50 spare-part variant never stands in for the product.
- At most 3 CJ leads per candidate are asked for a product. If none can be used, the candidate has no supplier. It is not searched by name, because that is how products got swapped.
- Each category gives up to 30 leads out of its 60 newest, without the ones over the weight limit or only in a warehouse that ships to neither country. In the live check 26 of 62 candidates were one or the other, so they could never pass. CJ's list reply matched the real warehouse in 62 of 62 and the weight in 61 of 62.
- The web research prompt gets the same commodity rule, so its leads are not thrown away afterwards.

## Known effects

- Cheap items that passed before (Laptop stand at USD 4.07, Sports Bag at USD 1.65) no longer become candidates from CJ.
- In a test on 48 new products, 16 passed the US filters and 0 passed Brazil, at estimated prices. Shipped from abroad, product plus shipping must stay under about USD 19.60 for Brazil, so its list will be mostly empty.
- More candidates may pass the filters, and each one gets one Haiku exclusion check.
- Live check on 2026-12-02, before that last change: 270 leads gave 62 candidates (5 Haiku calls). 24 passed the US filters and 2 the Brazil filters, at estimated prices. Some plain items still got through (Laptop Stand, Pepper Grinder).
- New products often have little stock and few YouTube videos.
