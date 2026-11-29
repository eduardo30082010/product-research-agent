# Product Research Agent: research, critique and plan

Draft, 2026-11-28. Nothing is built or installed yet.

> **Superseded in part.** The approved design is in [docs/superpowers/specs/2026-11-28-product-research-agent-design.md](docs/superpowers/specs/2026-11-28-product-research-agent-design.md). It replaces this file's data sources, costs, model choices and install list (Pro plan only, free data only, US and Brazil). The critique and GitHub map below still apply.

## 1. Goal

A weekly report of new and rising products that have a good chance of staying profitable for a long time, for a dropshipping store. Design, marketing and social media agents come later.

## 2. Critique of the idea

| Problem | Why it matters | What the plan does |
|---|---|---|
| "New" and "long-lasting" pull against each other | A new product has no history to prove it lasts | Report two lists: **Emerging** (higher risk) and **Proven and rising** (12+ months of steady demand) |
| "High value" is undefined | Expensive items bring higher ad costs, returns and trust barriers | Rank by profit per order after product, shipping, duties, fees, returns and ad cost, not by price |
| Research cannot prove demand | Only people paying proves demand | Each pick ships with a small ad test and a pass/fail threshold |
| Language models can invent numbers | One invented margin ruins a decision | Every number comes from a tool call with a source URL; code does all arithmetic; unsupported fields show "unknown" |
| China-direct economics changed | The US ended the de minimis duty exemption, and TikTok Shop has restricted cross-border fulfillment (third-party sources, verify officially) | Landed cost and local warehouse stock are hard filters |
| Data access is limited | See section 4 | Use paid data APIs, keep scraping minimal, respect site terms |
| Legal exposure | Trademarks, patents, product safety, ad policy bans | Risk gate before any pick reaches the report |
| No feedback for months | You cannot tell a good agent from a confident one | Store every pick and score it again after 4, 8 and 12 weeks |
| Four agents before the first sale | Effort can pile up before the idea is validated | Build the design agent only after one product passes its ad test |

## 3. GitHub map

Checked through the GitHub API on 2026-11-28 (stars, last push, license). Code was not reviewed.

| Repository | Stars | Last push | Use |
|---|---|---|---|
| [assafelovic/gpt-researcher](https://github.com/assafelovic/gpt-researcher) | 30,971 | 2026-11-28 | Reference for the research loop and citations |
| [anthropics/claude-cookbooks](https://github.com/anthropics/claude-cookbooks) | 55,381 | 2026-11-20 | Official patterns |
| [anthropics/claude-agent-sdk-python](https://github.com/anthropics/claude-agent-sdk-python) | 8,666 | 2026-11-25 | Approach C |
| [pydantic/pydantic-ai](https://github.com/pydantic/pydantic-ai) | 21,435 | 2026-11-28 | Optional typed agent framework |
| [langchain-ai/langgraph](https://github.com/langchain-ai/langgraph) | 45,544 | 2026-11-26 | Not needed for a linear pipeline |
| [nexscope-ai/eCommerce-Skills](https://github.com/nexscope-ai/eCommerce-Skills) | 1,567 | 2026-11-11 | Borrow scoring criteria. Prompt files only; live data uses their paid tools |
| [xjli360/sealeap-amazon-skills](https://github.com/xjli360/sealeap-amazon-skills) | 459 | 2026-10-16 | Amazon research ideas |
| [superjack2050/1688-cli](https://github.com/superjack2050/1688-cli) | 159 | 2026-08-27 | China sourcing, later if needed |
| [nadinev6/dropship](https://github.com/nadinev6/dropship) | 25 | 2025-08-28 | Small, inactive |
| [logeshkannan19/DropShipping-AI-Agent](https://github.com/logeshkannan19/DropShipping-AI-Agent) | 9 | 2026-04-01 | Small |
| [langchain-ai/open_deep_research](https://github.com/langchain-ai/open_deep_research) | 12,675 | 2026-08-10 | Archived |
| [GeneralMills/pytrends](https://github.com/GeneralMills/pytrends) | 3,730 | 2024-08-10 | Archived, do not use |

The searches found no mature repository worth forking. Build our own and borrow ideas.

## 4. Data sources

| Source | Gives | Cost and limits |
|---|---|---|
| DataForSEO | Search volume, Google Trends data, Amazon and Shopping data | Pay as you go, about $50 minimum deposit; per-call prices conflict between sources |
| Keepa | Amazon price and sales-rank history | API from EUR 49 per month |
| CJ Dropshipping API | Supplier products, stock, freight cost | Account required; check quotas |
| Firecrawl or Claude web search | Reviews, competitor stores, news | Claude web search is $10 per 1,000 searches; Firecrawl price not checked |
| Google Trends official API | Trend history | Invite-only alpha; apply early |
| TikTok Creative Center | Ad and hashtag trends | No public API; scraping risks breaking terms. Review manually |
| Meta Ad Library API | Competitor ads | Commercial ads only if delivered in the EU (and UK per some sources) |
| Amazon Creators API | Product data | Needs about 10 affiliate sales in 30 days, so unavailable at the start |

## 5. Approaches

| | What it is | Gains | Costs |
|---|---|---|---|
| **A. Python pipeline on the Claude API (recommended)** | Code runs fixed stages; the model picks tools only during deep research. Runs weekly through Windows Task Scheduler | Cheapest, testable, own your history, model chosen per stage | Your PC must be on; more code |
| B. Claude Managed Agents with a scheduled deployment | Anthropic hosts the loop and runs it weekly | No computer or scheduler to maintain | Beta, $0.08 per running session-hour, less control, history still needs a home |
| C. Claude Agent SDK | Claude Code as a library | Fast prototype with built-in tools | General coding harness, harder to control cost |

## 6. Pipeline (approach A)

1. **Collect** signals from the data sources (code).
2. **Extract and deduplicate** into one product record format.
3. **Hard filters** (code): minimum margin, shipping time, banned categories, supplier stock.
4. **Deep research** on about 30 survivors: demand, competition, review complaints, suppliers, risks.
5. **Economics** (code): landed cost, break-even ad return, profit per order.
6. **Critic**: argue against the top 10 and reject weak ones.
7. **Report**: top picks, evidence links, score breakdown, ad test plan, changes since last week.
8. **Track**: SQLite history and later re-scoring.

Scoring starting weights: demand trend and durability 30, unit economics 25, competition 15, supplier reliability 15, risk 15. Tune these after real results.

## 7. Model per task

Prices are USD per million input/output tokens, from the [Claude pricing page](https://platform.claude.com/docs/en/about-claude/pricing).

| Task | Model | Price |
|---|---|---|
| Extraction, classification, deduplication | `claude-haiku-5-5` (batch) | 0.10 / 0.50 up to 100K-token prompts |
| Deep research, review mining, supplier vetting | `claude-sonnet-5-5` | 2 / 10 |
| Critic, final ranking, report | `claude-opus-5-5`, effort `high` | 4 / 20 |
| Optional comparison on final verdicts | `claude-fable-5-2` | 8 / 40; keep only if it measurably wins |
| Math, scoring, trend statistics | No model, Python code | Free |

Estimated model and search cost: about $20 per week, assuming 200 candidates, 30 deep dives and 10 finalists. This is an unmeasured estimate. Data subscriptions are extra.

## 8. What to install

Already present: Python 3.15.2, Node 26.13.1, npm, Git.

```powershell
winget install --id astral-sh.uv -e
```

```powershell
uv python install 3.13
```

Python 3.13 is suggested because some libraries may lag behind 3.15 (not tested).

Packages, installed when the project is created: `anthropic`, `pydantic`, `httpx`, `pandas`, `jinja2`, `python-dotenv`, `pytest`, and `firecrawl-py` if Firecrawl is chosen. SQLite ships with Python.

Accounts: Anthropic API key with a spend limit (billed separately from a Claude subscription), DataForSEO, CJ Dropshipping, then Keepa and Firecrawl if needed. Keep keys in a `.env` file and never commit it.

Not needed: Docker, LangChain, CrewAI, n8n, a vector database.

## 9. Build phases

| Phase | Output | Done when |
|---|---|---|
| 0 | Market, budget, categories, filter thresholds | You approve them |
| 1 | One data source to a plain report | Report runs end to end |
| 2 | Remaining sources, filters, economics | Numbers match manual checks on 10 products |
| 3 | Deep research and critic | You agree with most rejections and picks on 20 labeled products |
| 4 | Weekly schedule, history, cost logging | Four reports in a row without manual fixes |
| 5 | Ad test on the best pick | Pass or fail recorded, weights updated |

## 10. Open questions

- Which country will you sell to?
- What monthly budget for tools and for ad tests?
- Any categories to include or avoid?
- Store platform (for example Shopify or TikTok Shop)?

## Sources

- [Google Trends API alpha status](https://www.lilachbullock.com/google-trends-api/)
- [Amazon Creators API access requirements](https://velantio.com/blog/how-to-get-amazon-creators-api-access)
- [Keepa API pricing](https://keepa.com/api/pricing)
- [CJ Dropshipping API docs](https://developers.cjdropshipping.com/en/api/api2/)
- [DataForSEO pricing review](https://marketintelligencetools.com/reports/dataforseo-pricing/)
- [TikTok Creative Center guide](https://adlibrary.com/posts/tiktok-creative-center-guide)
- [Meta Ad Library tools](https://transparency.meta.com/en-us/researchtools/ad-library-tools)
- [Dropshipping tariff exposure](https://dodropshipping.com/dropshipping-tariffs/)
- [TikTok Shop shipping from China](https://plainfreight.com/guides/tiktok-shop-shipping-from-china)
