# Product Research Agent

## What it does

Three times a week, on Monday, Wednesday and Friday at 05:30, this program looks for products you could sell in your own online store in the United States and in Brazil. It collects ideas from CJ Dropshipping (the supplier), Mercado Livre, competitor Shopify stores and the web. It checks YouTube to see how long interest in a product has lasted. It removes products that break the rules: anything with a battery or a radio (Bluetooth, Wi-Fi), supplements, cosmetics, baby items, clothing and other sized items, fragile items, weapons, and look-alikes of known brands. Code, not Claude, works out the cost, the profit per order and the ad return you need to break even. Claude researches the best candidates and then argues against each one. A product researched in the last 6 days is not researched again, so each report spends its research on new products. The result is a report after each run with two lists per country and up to 5 products in each list. Every number in the report links to where it came from. When a number could not be found, the report says "unknown". The agent never guesses.

## One-time setup

Do these steps once, in this order.

Use a normal PowerShell window for every command in this guide. To open one in the project folder: open the folder in File Explorer, click the address bar, type `powershell` and press Enter. Do not use a terminal inside the Claude desktop app. It passes its own Claude settings to the agent, so the run refuses to start ("ANTHROPIC_BASE_URL is set") or fails with "Not logged in".

### Step 1: Install uv

uv installs Python and the libraries the agent needs.

```powershell
winget install --id astral-sh.uv -e
```

Close PowerShell and open a new window. Then `uv --version` should print a version number. If `winget` is missing, follow https://docs.astral.sh/uv/getting-started/installation/.

### Step 2: Install the agent

```powershell
uv sync
```

This downloads Python 3.13 if needed and puts everything in the `.venv` folder.

### Step 3: Sign in to Claude with your Pro plan

The agent talks to Claude through a copy of Claude Code that `uv sync` installed. Sign it in once, as docs/spike-notes.md describes:

```powershell
.\.venv\Lib\site-packages\claude_agent_sdk\_bundled\claude.exe
```

1. If it asks how you want to sign in, choose your Claude account (the subscription option, for Pro). If it does not ask, type `/login` and press Enter.
2. Finish the sign-in in the browser with the Claude account that has the Pro plan.
3. Type `/exit` and press Enter.

Never choose an API key or "Anthropic Console" option. Never set `ANTHROPIC_API_KEY` on this PC. With that variable set, Claude bills the API instead of using your Pro plan. The agent and both scripts refuse to run while it is set.

### Step 4: Add your API keys

Follow [API keys](#api-keys) below.

### Step 5 (optional): Add Brazilian competitor stores

The agent finds competitor stores by itself: it adds them under `discovered` in `config/competitor_stores.toml`, each with a note that gives the country and the date. For a US pick you want to look at closer, use [Deep research on one pick](#deep-research-on-one-pick).

If you know Brazilian Shopify stores you compete with, open `config/competitor_stores.toml` in Notepad and add their addresses to `br`, in quotes, separated by commas:

```toml
br = ["https://loja.example.com"]
```

The agent uses these stores to count how many shops sell a product and to find selling prices. When no store and no Mercado Livre listing gives a price, a short price check finds competitor prices on shop pages (see [Where competitor prices come from](#where-competitor-prices-come-from)). Look at the `discovered` list now and then. Move a good Brazilian store to `br`, and delete the ones you do not want.

### Step 6: Check the setup

```powershell
uv run pra spike
uv run pra check-keys
```

`uv run pra spike` makes one small call to each Claude model (Haiku, Sonnet and Opus) and one web search. Each line should say `ok`. `uv run pra check-keys` lists each key as set or missing. It never shows a key's value.

### Step 7: Turn on the scheduled runs

First see what the script would do. This registers nothing:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_task.ps1 -DryRun
```

Then register the scheduled runs:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_task.ps1
```

`-ExecutionPolicy Bypass` lets this one command run the script. It does not change any Windows setting. You do not need to be an administrator.

What the script sets up in Windows Task Scheduler (Agendador de Tarefas):

- A task named `ProductResearchAgent`, for your Windows user.
- It starts every Monday, Wednesday and Friday at 05:30, half an hour after YouTube's daily searches renew (05:00 in Brasília). Then it starts again every 5 hours, up to 01:30 the next night. These later starts are retries. A run day goes from 05:00 to 05:00, the same as YouTube's quota day, so the 01:30 start still belongs to the day before. The time assumes the PC is set to Brasília time.
- It runs only while you are signed in to Windows. The PC must be on. A locked screen is fine.
- If the PC was off or asleep at a start time, Windows starts the run as soon as it can after you turn the PC on and sign in.
- A start does nothing when today's run already finished, when it stopped with exit code 78 or 1 (see below), when the run already started 5 times today, or when a run is going. Here "today" is the run day.
- A run that paused at the plan usage limit, or stopped with an error (exit code 75), is tried again 5 hours later, up to 4 times. It goes on from where it stopped. A run still paused at the end of the day goes on at the next scheduled 05:30 start. From Friday to Monday is 3 days, the longest a paused run can wait and still be resumed.
- A run that stopped with a setup or sign-in problem (exit code 78), such as a missing key or an expired Claude sign-in, is not tried again by itself: retrying cannot fix it. Fix the cause, then run `scripts\run_now.ps1`. The run goes on from where it stopped. See [Troubleshooting](#troubleshooting).
- A run that stopped with an error 3 times (exit code 1) is closed and is not tried again by itself: the same error would come back. Fix the cause, then run `scripts\run_now.ps1`. It starts a new run.
- A run is stopped after 6 hours. Two runs never go at the same time, even when you also start one by hand.
- It also runs on battery power.
- While a run is going, a black command window is open on your screen. Leave it open: closing it stops the run. A start that has nothing to do opens it for a second.
- Everything the run prints goes to `data\logs\run-<yyyyMMdd>.log`, one file per day, for example `data\logs\run-20261207.log`.
- The task keeps short notes on each run day in `data\logs`, named after the date the day starts on: `data\logs\day-<yyyyMMdd>.done` when the run finished, `.failed` with the exit code (78 or 1) when it stopped with a problem that needs you, and `.starts` with the number of starts.

To check that the task works, open Task Scheduler, right-click `ProductResearchAgent` and choose **Run**. This starts a full run, so do it on a day when you want a report. Then look at the log. If today's run already finished or stopped with exit code 78 or 1, the start does nothing, and the log says "Skipped".

Run the script again after you move the project folder or reinstall uv. It replaces the old task.

To turn the scheduled runs off:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_task.ps1 -Unregister
```

### Run it now, by hand

Use this when you want a report now, or to start a run again after it stopped with exit code 78 or 1 and you fixed the cause. Right-click `scripts\run_now.ps1` and choose **Run with PowerShell** (Executar com o PowerShell). Or type:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_now.ps1
```

If the PC was off at 05:30, you do not need this script. The scheduled task starts the run by itself soon after you turn the PC on and sign in. Wait about 15 minutes, then look in the log. Use this script only if the log shows that no run started.

It runs the same command as the scheduled task and writes to the same log. Leave the window open until it says the run ended. A run can take a long time. At the end it shows the result and waits for Enter.

Two runs never go at the same time. If a run is going, from the scheduled task or from this script in another window, the script says so and starts nothing. In the same way, a start of the scheduled task does nothing while your run is going.

It does not start a second run on a day when a run already finished, because that would use the YouTube quota twice. To run again anyway, delete that day's `data\logs\day-<yyyyMMdd>.done` file first.

Before it starts, it clears the day's notes. So if your run pauses at the plan usage limit, the scheduled task tries again 5 hours later, up to 4 times. You can also start this script again after the limit resets.

### Deep research on one pick

Before you spend effort on a pick, look at it closer. Each pick in the report shows its number, for example "Posture Corrector (pick 42)".

```powershell
uv run pra deep
```

lists the picks of the last 14 days with their numbers.

```powershell
uv run pra deep 42
```

researches pick 42 and writes `reports\deep\<date>-pick-42.html`. It is also sent to Telegram when the Telegram report is set up. The report shows:

- every seller found, with a link: up to 30 eBay sellers (US picks) and up to 20 shop pages, from 3 web searches
- the average, median, lowest and highest price
- your profit per order and break-even ROAS at the median price, next to the report's
- for each eBay seller: units sold, the date it was listed, and units and revenue per month. These are averages over the listing's whole life.

Shops do not publish their sales, so their revenue shows as "unknown". eBay seller names are never saved: sellers are numbered (seller 1, seller 2). One deep research uses one Haiku call with 3 web searches, and the eBay part uses no Claude at all.

## API keys

The agent needs two keys. A third service, Mercado Livre, is optional. All keys go in one file, `.env`, in the project folder. Read "How to add keys safely" first.

### How to add keys safely

1. Make your own `.env` from the template:

   ```powershell
   Copy-Item .env.example .env
   notepad .env
   ```

2. Write each key right after its name, as `NAME=value`, with no quotes and no spaces. For example, the YouTube line becomes `YOUTUBE_API_KEY=` followed directly by your key.
3. Save the file and close Notepad.

Keep your keys safe:

- `.env` is git-ignored, so it stays on this PC. Never commit it. Never paste a key into a chat, an email or a screenshot.
- `uv run pra check-keys` shows only "set" or "missing", never the values.
- If a key leaks, delete it at the provider and make a new one.

### 1. CJ_API_KEY (required)

Get it from your CJ Dropshipping account's API settings: sign in to CJ Dropshipping, open the API settings of your account, and create or copy the API key. Put it in `CJ_API_KEY`.

### 2. YOUTUBE_API_KEY (required)

Without it no product can qualify for a list, because YouTube history is the durability signal. The run refuses to start without it (exit code 78), so it never spends your Claude plan usage on a report that would be empty.

1. Go to https://console.cloud.google.com and sign in with a Google account.
2. Create a project.
3. Open **APIs & Services > Library**. Search for "YouTube Data API v3", open it and click **Enable**.
4. Open **APIs & Services > Credentials > Create credentials > API key**.
5. Edit the new key. Under **API restrictions**, choose **Restrict key**, select **YouTube Data API v3**, and click **Save**.
6. Copy the key into `YOUTUBE_API_KEY`.

Google allows 100 searches (10,000 units) a day. One run uses up to 96 searches (9,600 units), so do not start two runs in one Google day. The Google day starts at midnight US Pacific time: 05:00 in Brasília (04:00 during US summer time). A scheduled run starts at 05:30, so a run you start by hand after 05:00 on a Monday, Wednesday or Friday uses up the searches of that day's scheduled run. A hand run on another day does not, but the products it researches are skipped for 6 days, so the next scheduled run researches other ones.

### 3. Mercado Livre (optional)

It improves the Brazil signals. The agent runs without it.

1. Go to https://developers.mercadolivre.com.br/devcenter, sign in with your Mercado Livre account, and create an application.
2. Redirect URI: exactly `https://localhost/`. If the form refuses it, use `https://www.google.com/`.
3. Permissions: read and offline access only.
4. Turn on PKCE if the form offers it.
5. Save the application. Copy the App ID into `ML_CLIENT_ID` and the Secret Key into `ML_CLIENT_SECRET`. Put the same redirect URI into `ML_REDIRECT_URI`, for example `ML_REDIRECT_URI=https://localhost/`. Add that line to `.env` if it is missing.
6. Run `uv run pra ml-auth` and approve the app in the browser.
7. The browser then opens the redirect address. For `https://localhost/` it may say "This site can't be reached". That is expected: the address bar still holds the code. Copy the whole address from the address bar and paste it into the prompt in PowerShell. The prompt is hidden, so nothing shows while you paste. Press Enter.
8. The sign-in is saved in `data\ml_token.json`. `ML_REFRESH_TOKEN` can stay empty.

If the DevCenter shows a request form instead of letting you create an app, skip Mercado Livre. The agent runs without it.

### 4. eBay (optional)

It gives US competitor prices from eBay's official Browse API, free, with no Claude usage. eBay has no Brazil marketplace, so it is for US products only.

1. Go to https://developer.ebay.com, sign in with an eBay account and register as a developer. Approval can take up to one business day.
2. Open **Application Keys**, create an application and generate the **Production** keyset (Sandbox has only test listings).
3. eBay keeps a Production keyset off until you answer its account-deletion notice. The agent stores no eBay user data: in **Alerts & Notifications**, choose the exemption.
4. Copy the App ID (Client ID) into `EBAY_CLIENT_ID` and the Cert ID (Client Secret) into `EBAY_CLIENT_SECRET` in `.env`. No eBay sign-in in the browser is needed.

To turn it off, leave both values empty.

### 5. Telegram report (optional)

When a run finishes, n8n can send you a Telegram message with a short summary and the report attached. It also sends an alert when a run stopped with exit code 78 or 1 and needs you. A paused run (exit code 75) sends nothing, because it is tried again by itself. This uses no Claude usage. If n8n is off, the run still ends normally and the log says "Telegram report not sent".

It needs n8n running on this PC at `http://localhost:5678`, with the workflow "PRA run report" published.

1. In Telegram, open @BotFather, send `/newbot` and follow the steps. It gives you a bot token. Keep it secret: anyone with it can control the bot.
2. In n8n, open **Credentials**, add a **Telegram API** credential and paste the token there. Do not paste the token anywhere else.
3. Send your new bot any message, so it can answer you.
4. Make a secret for the webhook. In PowerShell: `[guid]::NewGuid().ToString('N')`. In n8n, add a **Header Auth** credential with the name `X-PRA-Secret` and that value.
5. Add these two lines to `.env`, and paste your secret right after `PRA_N8N_SECRET=`:

   ```
   PRA_N8N_WEBHOOK_URL=http://localhost:5678/webhook/pra-run
   PRA_N8N_SECRET=
   ```

To turn it off, leave both values empty.

### Nothing else needs a key

Claude uses your Pro sign-in. The exchange rate (Banco Central do Brasil PTAX) and Shopify stores are public.

## Reading the report

Each run writes `reports/<date>/report.html`, for example `reports/2026-12-06/report.html`. Double-click it to open it in your browser. `report.md` in the same folder holds the same report as plain text.

The report has one part for the United States (prices in USD) and one for Brazil (prices in BRL). Each part has two lists:

- **Proven and rising**: steady demand for 12 months or more, plus growth in the last 90 days, seen by at least two independent sources.
- **Emerging (higher risk)**: first seen in the last 90 days, and growing fast. The demand may not last.

A list holds up to 5 products. The rules are never loosened to fill a list. When fewer products qualify, the list says "Only N products met the evidence bar this week" and names the missing evidence. When Claude researched products for a list but all of them were dropped at repricing or rejected by the critic, the list says so instead, and the run summary gives the reasons.

Expect few US Proven picks. There is no free US search trend history. The agent's own history helps a little: a product that passed the filters in at least 4 earlier weeks with a completed run counts as one more source, which raises its confidence, and gets one more demand point. But own history never puts a product in a list by itself. Each product shows "Seen in N earlier weeks".

For each product you see:

- **Why**: a short reason written by Claude. It holds no numbers.
- **Unit economics**: the selling price, product cost, shipping, import tax, ICMS (Brazil only), payment fees, returns allowance, and the profit per order before ads. The selling price is the median competitor price. When there is none, the agent uses 3 times the cost of product, shipping and taxes, and says "estimated: 3 x cost". See [Where competitor prices come from](#where-competitor-prices-come-from).
- **Break-even ROAS**: the ad return you need so that ads do not lose money. It is the selling price divided by the profit per order. For example, 2.0 means every 1 dollar (or real) spent on ads must bring 2 in sales.
- **Score**: 0 to 100, made of five parts that are each scored 0 to 10: demand, economics, competition, supplier and risk.
- **Confidence**: high when at least three independent sources agree, medium with two, low with one. Two signals from the same provider count as one source. A product without a confirmed competitor price is always low and can only be in Emerging.
- **Signals, supplier, top risks and evidence**: each link shows the date it was read. The YouTube signal is the estimated videos per 90 days over the last year, newest first.
- **Ad test plan**: a test budget of USD 50. For Brazil it is the same amount in BRL at the PTAX rate, rounded to R$10. The pass rule: run the ads until they have at least 2,000 impressions. The product passes if the cost per purchase is at or below its profit per order. If a purchase costs more, drop the product.
- **unknown**: the agent could not find that value.

At the end of the report:

- **Past picks**: earlier picks, checked again after 4, 8 and 12 weeks. It re-checks YouTube and the competitor stores (then and now) and the CJ supplier stock (now). Mercado Livre sold counts are not checked again, so that column shows only the first count.
- **Run summary**: products collected, products filtered out and why, deep dives, competitor prices from public pages (accepted and rejected), products dropped at repricing and why, web searches used, Claude usage per model (calls and tokens), the exchange rate, and any errors, such as a source that was down or a Claude call that gave no answer. Then the selection funnel (how many products were left after each step, from candidates to picks) and every researched product with the critic's verdict and reason, or the reason it was dropped at repricing.

### Where competitor prices come from

1. Competitor stores for the US, and Mercado Livre for Brazil.
2. For a US product, eBay (when its keys are set): new, fixed-price listings whose title names the product, one price per seller, leaving out packs, lots and replacement parts. With listings from at least 2 sellers, no Claude call is made. Seller usernames are never saved: the report and the database number the sellers within each product (seller 1, seller 2).
3. When these give no price, a short price check runs before deep research. Claude makes one web search and names up to 8 shop pages from its results. The agent's code then opens each page from your PC and reads the price the shop publishes for search engines (its schema.org product data or its `og:price` tags). US prices are in USD and Brazil prices are in BRL. The report then says "median of N competitor prices found on public pages" and lists each page with its price and the date it was read.

Claude never states a price, so it cannot invent one. The code opens only pages that appear in that search's results, and it needs prices from at least 2 different sites (each eBay seller counts as one site). A page that refuses or fails to open is skipped after one try and never worked around. Amazon, Walmart, Newegg and eBay are left out of the search because they refuse automated reading.

The code also rejects:

- prices in another currency (it never converts one), and pages for another country (for example amazon.ca), also after a redirect
- offers that are out of stock, used or refurbished, and list prices that are not the selling price
- more than one price from the same page (it keeps the lowest offer, usually the single item)

With enough confirmed prices, the agent computes the costs and the profit again and checks the filters again (**repricing**). A product that now fails is dropped, for example with the reason "margin (at the confirmed competitor price)". A product that needed a confirmed price and got none is dropped with the reason "no confirmed competitor price". Dropped products get no deep research and are not sent to the critic, so they use less of your plan. The run summary's "Deep dives" counts only the products that got deep research.

Check the linked pages before you spend money on ads. The code confirms that the shop's own page data gave the price. It cannot confirm that the listing is a good match for your product.

## Changing settings

Your changes go in `config/settings.toml`. Open it with Notepad. The file holds only the values you change. Every default is in `src/pra/config.py`. Look there, but do not edit it. Changes apply from the next run.

How to change a value:

- Lines that start with `#` are notes. They are ignored.
- Put each value under its section name in square brackets. For example, to lower the US duty to 25% and the minimum margin to 45%:

  ```toml
  [costs]
  us_duty_rate = 0.25

  [thresholds]
  min_margin = 0.45
  ```

- Rates are fractions: 0.30 means 30%.
- Each `[section]` may appear only once in the file.
- Check the spelling. A misspelt name is ignored without a warning.

The values you are most likely to change, with their defaults:

- `[costs]`
  - `us_duty_rate = 0.30`: US import duty on goods from China. US tariffs changed several times in 2026, so check the current rate.
  - `br_import_tax_rate = 0.60` and `br_icms_rate = 0.17`: Brazil import tax and ICMS for items shipped from abroad. These come from third-party sources. Confirm them.
  - `payment_fee_rate = 0.04` and `return_allowance_rate = 0.05`.
- `[thresholds]`
  - `min_margin = 0.50`: the profit before ads must be at least 50% of the price.
  - `max_break_even_roas = 2.5`.
  - `price_us = [25, 120]` (USD) and `price_br = [80, 500]` (BRL): the price bands.
  - `max_weight_kg = 2.0`, `max_days_us = 12` and `max_days_br = 15` (delivery days), `min_stock = 200` (supplier units).
- `[caps]`
  - `deep_dives = 15` and `web_searches = 40`: how much Claude research one run may do. Lower them if a run uses too much of your plan.
  - `youtube_products = 24`: products checked on YouTube per run. Each one uses 4 searches, and Google allows 100 a day, so do not go above 24.
  - `picks_per_list = 5` and `ad_test_budget_usd = 50`.

Two lists replace the default list completely when you set them. Copy the full default from `src/pra/config.py` first, then edit the copy:

- `exclusion_keywords`: words that remove a product (battery, bluetooth, glass and more). Put this line at the top of the file, before any `[section]` line.
- `[cj_categories.home]`, `[cj_categories.fitness]` and `[cj_categories.electronics_accessory]`: the CJ categories whose newest products the run looks at, each as `"name" = "CJ category id"`. Set all three sections. A wrong id gives no products, and the report's errors say so.

`cj_cost_usd = [6, 30]` is the supplier cost in USD, lowest and highest, of the products taken from those categories. The lowest value also applies to every other CJ product. Put this line at the top of the file too. Raising the lowest value leaves fewer cheap, plain goods.

### Mercado Livre categories

The `[mercadolivre]` section picks the Mercado Livre Brasil category for each product category's trend terms:

```toml
[mercadolivre]
categories = { home = "MLB1574", fitness = "MLB1276", electronics_accessory = "MLB1051" }
```

`MLB1051` is Celulares e Telefones: phone stands, holders, mounts and cables. It also brings many phones, which the filters remove. For laptop and desk accessories, use `MLB1648` (Informática) instead.

## Troubleshooting

Look first at the log, `data\logs\run-<yyyyMMdd>.log`. Then look at the task in Task Scheduler: Start menu > Task Scheduler (Agendador de Tarefas) > Task Scheduler Library > `ProductResearchAgent`. Its last run result shows the exit code: `0x0` is 0, `0x4B` is 75, `0x4E` is 78, and `0x1` is 1.

The agent's exit codes:

- 0: the run is done.
- 75: the run stopped before the end and kept its progress. It paused at the Claude plan usage limit, or it stopped with an error that the next start can resume from, or another run was going. The task tries again.
- 78: a setup or sign-in problem. Retrying cannot fix it, so the task stops trying until you fix it.
- 1: the run stopped with an error 3 times, so it is closed. The task stops trying until you fix the cause.

A start that does nothing ends with 0 when today's run finished, with 78 or 1 when today's run stopped with that code, and with 75 when the run was already started 5 times today or another run is going.

- **Exit code 75 (plan usage limit or an error).** The run saved its progress and stopped. The log says why. The task starts again 5 hours later, up to 4 times, and the run goes on from where it stopped. A run still paused at the end of the day goes on at the next scheduled 05:30 start. A paused run can be resumed for 3 days after it started. After that, the next run starts fresh. If the log says "Skipped: the run was started 5 times today", run `scripts\run_now.ps1` after the limit resets.
- **Exit code 78 (setup or sign-in problem).** The end of the log says what is wrong, for example a key missing from `.env`, `ANTHROPIC_API_KEY` or another Claude variable set, a `config/settings.toml` that cannot be read, or Claude Code not signed in. Later starts that day only write "Skipped: today has a run that stopped with exit code 78" in the log. Fix the cause, then run `scripts\run_now.ps1`. A run that had started goes on from where it stopped, for up to 3 days after it first started.
- **Exit code 1 (failed).** The run stopped with an error 3 times, so it is closed: the same error came back each time, for example a bug or data the agent cannot read. Read the end of the log. Later starts that day only write "Skipped: today has a run that stopped with exit code 1" in the log. Fix the cause, then run `scripts\run_now.ps1`. It starts a new run.
- **Each start is in the log.** A run writes a line when it starts, with the number of the start today, and a line with its exit code when it ends. After exit code 78 or 1 it adds a line that says what to do. A start that had nothing to do writes a line that begins with "Skipped" and says why. The one exception: a start while another run is writing that same log leaves no line.
- **"Not logged in · Please run /login" (exit code 78).** Claude Code is not signed in, or its sign-in expired. The log line says how to sign in again: do setup step 3 again, then run `scripts\run_now.ps1`. This also happens when the run starts from a terminal inside the Claude desktop app. Use a normal PowerShell window.
- **"ANTHROPIC_BASE_URL is set" (exit code 78).** The run was started from a terminal inside the Claude desktop app. Start it from a normal PowerShell window or Task Scheduler instead.
- **"ANTHROPIC_API_KEY is set" (exit code 78).** Remove the variable, then open a new PowerShell window. The same goes for `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX` and `CLAUDE_CODE_USE_FOUNDRY`, which also move Claude calls off your Pro plan:

  ```powershell
  [Environment]::SetEnvironmentVariable('ANTHROPIC_API_KEY', $null, 'User')
  ```

  If it is set for the whole PC, run the same command with `'Machine'` instead of `'User'`, in a PowerShell window opened as administrator.
- **A key is missing (exit code 78).** Run `uv run pra check-keys`. Add the missing key to `.env`. Without `CJ_API_KEY` there are no supplier products. Without `YOUTUBE_API_KEY` no product can qualify for a list, so the run does not start.
- **YouTube says the daily quota or search limit is used up (HTTP 403 or 429).** It renews at midnight US Pacific time (05:00 in Brasília, 04:00 during US summer time). One run uses up to 96 of the 100 searches, so do not start two new runs in one Google day. The lists of such a run say that YouTube stopped: start a new run after the limit renews. A run that goes on from where it stopped does not look up again what it already looked up.
- **Mercado Livre stops working after about 6 months.** The Mercado Livre sign-in has expired. It also expires after 4 months without use, or when you change your Mercado Livre password or the app's Secret Key. Run `uv run pra ml-auth` again.
- **The PC was off at 05:30.** The run should start by itself soon after you turn the PC on and sign in, and it gets the same retries. Wait about 15 minutes, then look in the log. If no run started, run `scripts\run_now.ps1`.
- **"uv was not found".** Install uv (setup step 1), open a new PowerShell window, and run `scripts\register_task.ps1` again.
- **You moved the project folder or reinstalled uv.** Run `scripts\register_task.ps1` again.

## Brand agent (phase 1)

The brand agent builds a brand and a Shopify store around a pick you approve. Its design is the brand builder design document in `docs/superpowers/specs`. Phase 1 does the first two steps: it gathers the pick's facts, then finds the competitor stores that sell the product, ranks them, and takes screenshots of them. Names, logos and the store come in phase 2.

Once, install the browser the agent uses for screenshots:

```powershell
uv run playwright install chromium
```

Commands:

- `uv run brand picks` lists the latest picks with their ids. A pick appears after a research run selects it.
- `uv run brand build <pick id>` builds the brand around that pick. If the same product was also picked for the other country in the same run, both countries are included. Running the command again continues from the last finished step, without fetching the pages again.
- `uv run brand build --pick-file <file.json>` does the same from a pick saved as JSON. Use it to try the agent before any real pick exists, for example with `testsixturesrand_pick.json`.
- `uv run brand status` lists the brands and the last step each one finished.
- `uv run brand shot <url> <file.png>` saves a screenshot of a page. Add `--mobile` for a phone-sized screen.

What the build writes, in `brands\<slug>\` (the slug is `b`, the lowest pick id of the product's picks, `-` and the product's first words):

- `brief.json`: the product, its price and delivery time in each country, the top complaints from the research, and the competitor pages.
- `inspiration\signals.json`: up to 5 competitor stores, best first, with the clues used to rank them: the product page's review count and the domain's age. These are estimates, not proof. A store whose pages did not load is listed last.
- `inspiration\*.png`: the home page and product page of each store that loaded, on a desktop screen and on a phone screen.

Mercado Livre listings are not used as inspiration, because they show Mercado Livre's design, not the seller's brand.

## Claude plan usage

Runs use your Claude Pro plan's usage: the same 5-hour limit and weekly limit as your own Claude chats. There is no API bill. If a run reaches a limit, it pauses with exit code 75 and goes on later. To see how much a run uses, type `/usage` in Claude Code before and after a run. If one run uses too much of your weekly limit, lower `deep_dives` and `web_searches` under `[caps]` in `config/settings.toml`.

## Where things are

- `reports/`: the reports, one per run.
- `data/`: the agent's database, logs and saved sign-ins. Do not share this folder.
- `config/`: your settings and competitor stores.
- `.env`: your keys.
- `scripts/`: `register_task.ps1` (scheduled runs) and `run_now.ps1` (run now).
