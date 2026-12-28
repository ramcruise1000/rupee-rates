# Global Market Mood Index (autopilot site)

Self-updating static site: INR exchange rates, Indian index levels, crypto prices,
crypto Fear & Greed, and an "India Market Mood" score. Rebuilds daily on GitHub Actions
and publishes to GitHub Pages. Cost: Rs 0.

The full step-by-step setup guide is the Word document `Market Mood Site Complete SOP.docx` that came with this zip.
Quick version:

1. Create a public GitHub repo and upload this whole folder (including the hidden `.github` folder).
2. Edit `config.json`: `base_url`, `contact_email`.
3. Settings > Actions > General > Workflow permissions > Read and write.
4. Actions tab > "Daily rebuild" > Run workflow.
5. Settings > Pages > Deploy from a branch > `main` / `/docs`.
6. Submit `https://YOUR-SITE/sitemap.xml` in Google Search Console.

Live refresh: `.github/workflows/live.yml` runs `python build.py --live` every 15 minutes for 55 minutes per run
(started every 30 minutes by a free cron-job.org timer, see the SOP, Part 7) and rewrites only `docs/live.json`. Open pages re-read that file every minute and update crypto prices, Indian
index levels (market hours only) and the mood scores without a reload. Exchange rates and the crypto
Fear & Greed score update once a day. Do not schedule it faster than every 10 minutes (GitHub Pages
allows about 10 builds an hour).

Market mood time frames: 15-minute, hourly, daily, weekly and monthly (list them in `config.json` >
`mood_timeframes`). The 15-minute and hourly scores use intraday bars, update only during market hours
(9:15 to 15:30 IST, Monday to Friday) and hold their last value outside them.

Switch a data source off in `config.json` > `modules` (for example `"indian_markets": false`).

Offline test: `python tests/make_fixtures.py && REMIT_FIXTURE_DIR=tests/fixtures python build.py`

Files: `build.py` (engine), `config.json` (all settings), `data/` (history and last-good caches),
`docs/` (generated site, do not edit), `.github/workflows/daily.yml` (schedule).

## Global markets (US futures, gold, silver, Brent, world indices, BTC/ETH)
Module `global_markets` (default on, no config change needed). Each asset gets a page `/<slug>-today/` with a live
price, a live session chart and our own mood score on hourly, daily, weekly and monthly views; `/global-markets/` lists
them all. Gold, silver and oil show a trend-strength reading (Very Weak to Very Strong), not fear/greed.
Change the list by adding `"global_assets"` to config.json (same fields as DEFAULT_GLOBAL_ASSETS in build.py).
Data is the unofficial Yahoo Finance feed: delayed, may be blocked from GitHub servers, and the scores are our own
untested calibration. Futures prices are front-month contracts; charts can jump when contracts roll.

Update: currencies (USD/INR, EUR/INR, GBP/INR, DXY, EUR/USD) added to global assets; every global asset now has 15-minute, hourly, daily, weekly and monthly moods. The home page mood board lists every configured market and names any whose data failed. The build log prints `global markets: N/M loaded | missing: ...`.

## Price sources and fallbacks
Live prices try Yahoo Finance first, then CNBC's keyless quote feed (symbols in CNBC_MAP in build.py, or add "cnbc" to a config entry), then derived values (rupee pairs and EUR/USD from the daily exchange rates; Bitcoin and Ethereum from the crypto source). Each price shows its source on the page. Run the manual "Test data sources" workflow to see which sources work from GitHub's servers. CNBC and Yahoo are unofficial endpoints and can change or block without notice.

## Movers and setups (home page)
Two lists under the mood cards, with tabs for 15 min, 1 hour, 4 hours, 1 day, 1 week and 1 month. Momentum: assets with a large move on above-average volume in that time frame (Indian and US large caps, the top 150 coins by size, the global markets and Indian indices). Potential: where past price, range and volume patterns lean for the next period, with a possible move taken from each asset's own average range. Both carry a disclaimer. They are statistical screens, not predictions or advice.
How it updates: the full rebuild (09:00, 17:00, 22:00 IST) fetches every time frame. Each live run (about every 15 minutes) re-fetches only the 15 min, 1 hour and 4 hour bars for markets that are open (India 9:00 to 18:00 IST on weekdays, US about 18:55 to 02:45 IST, crypto always, futures and currencies except at weekends) and rewrites `docs/movers/*.html` and `data/movers_intra.json`. The page fetches the fragment for the selected tab every minute.
Switch off with `"movers": false` in `config.json` > `modules`. Optional `movers` block in `config.json`: `india_stocks`, `us_stocks` (lists of [symbol, name]), `crypto_history` (symbols), `min_move_scale` (multiplies every minimum move; 1.5 makes the lists shorter), `min_crypto_volume_usd`, `min_score`, `crypto_scan_n`.

Study panel: every row has an expandable "Study" with the last 10 bars of that time frame (return and volume), pivot levels (classic floor pivots from the latest bar; close-only assets use a 5-bar high/low), where the latest bar closed against the previous bar's pivots, the named pattern (breakout, breakdown, volume-backed trend, pullback, bounce, overextended, oversold) and how often that same pattern was followed by a move in the same direction in the saved history of that asset and time frame. The Potential score includes that history once there are 8 or more earlier cases. History is limited (about 200 bars for 15 min, 240 hourly, 260 daily, 70 monthly), so many assets show few cases; treat small samples as weak evidence.

## Back-test and calibration (Potential lists)
`python build.py --backtest` (workflow "Back-test the Potential lists", manual, also every Sunday 02:00 IST) replays the Potential score on the last months of real history (default universe: the crypto list; add "india" and/or "us" with `movers.backtest_universe`). For each time frame it reports how often the next bar moved the way the score pointed, net of an assumed trading cost (`movers.backtest_cost_pct`, default 0.1% per side), whether stronger scores did better, and how each named pattern did. It then searches weights on the older 70% of each asset's history and adopts them only if they also pass on the newest 30% (at least 40 signals, positive net average, t-stat 1.5 or more). Otherwise the default weights stay. Results are saved in `data/calibration.json`, applied at the next rebuild, and summarised on the site under "How these lists are calculated". Switch tuning off with `movers.use_calibration: false`.
Offline check: `python tests/make_fixtures.py && python tests/make_crypto_fixtures.py && REMIT_FIXTURE_DIR=tests/fixtures python build.py --backtest`

First real back-test (crypto, 20 coins, Dec 2026): the default Potential score did not beat chance after a 0.2% round-trip cost on any time frame, higher scores did not reliably do better, and no tuned weights passed the recent-data check. The Potential card therefore shows the latest check for each frame. Treat the Momentum lists as description of what already moved, and the Potential lists as a watch-list of patterns only.
Yahoo ids that differ from TICKER-USD (Uniswap, Aptos) are listed in YAHOO_CRYPTO in build.py.

## Big-move study (drives the Potential lists)
The same back-test run also does an event study: every bar that moved 1.5% (15 min), 2.5% (1 hour), 4% (4 hours), 5% (1 day) or 10% (1 week) is recorded together with what came before it (volume against normal, prior trend, breakout or stretched, closing near the extreme, quiet spell before, second big bar in a row) and what the next bar and next three bars did. A situation becomes a rule only if it is clear on the older 70% of history and still right, net of cost, on the newest 30% (at least 20 events, t-stat 1.5). The Potential column lists assets whose latest completed bar was a big move matching an accepted rule, and only for the asset types the rule was tested on (crypto by default). With no accepted rule the card says so and shows the older watch-list folded underneath. Move sizes can be changed with `movers.event_move_pct`, for example `{"1d": 7}`. Results are in `data/eventstudy.json` and the run's Summary tab.

## Precursor study (the Potential column)
The back-test also asks the reverse question. For every bar in the history it records what the market looked like (range squeeze, narrowest bar of 7, volume building, pressing the 20-bar high or low, strong trend, RSI extreme, a big move in the last 3 bars, very quiet last 5 bars, and pairs of these) and whether a big move (same sizes as the big-move study) followed within the next 3 bars. A condition is kept only if a big move was at least 1.3 times as likely on the older 70% of history and at least 1.2 times as likely on the newest 30% (statistically discounted for overlapping windows), and direction is reported only if it leaned the same way in both periods. The Potential column then lists assets whose latest completed bar shows an accepted condition, split into leaning up, leaning down and direction unclear, with the recent hit rate against the normal rate. Run "Back-test the Potential lists" to refresh the rules (every Sunday automatically).

First precursor run (real crypto, Dec 2026): "a big move in the last 3 bars" (volatility clustering) is the strongest signal everywhere, but it only restates the Momentum list, so it is reported and never listed. What remains after removing it: volume building before a move (about 1.4x to 2x as likely on 1 hour, 4 hours and 1 day), a strong downtrend on 4 hours (1.4x, leans down), and combinations of these. Squeeze and quiet-spell conditions did not stand out on real data.
Movers lists: one table per list; the page script applies the asset-type filter, shows the first 8 matching rows and counts the rest, and shows "Nothing meets the test right now" when nothing matches.

## Every other coin (Hyperliquid candles)

Coins that Yahoo has no usable id for (ZEC, HYPE, ENA, MEME and many more) are read from Hyperliquid's public candle data (free, no key).
The 80 biggest by 24-hour volume that are not already tracked are added to Movers and to the fear/greed lists.
Set `"movers": {"hyperliquid_coins": 0}` in `config.json` to switch this off, or a different number to change the count.
The full build takes a few minutes longer because requests are spaced out to respect the public rate limit.

## India F&O filter

Movers has an "India F&O" chip: the cash price of about 150 stocks and index proxies that have futures and options on NSE (the underlying of those contracts).
Switch the extra names off with `"movers": {"india_fno": false}`. Contract-level data (futures and option premiums, open interest) is not available free,
so it is not shown. The Source test workflow (`--probe`) now also checks whether NSE's end-of-day derivatives file can be read from GitHub's servers.

## India futures and options (end of day)

`build.py` reads NSE's public end-of-day derivatives file (and BSE's, for Sensex and Bankex), shows futures buildup (long/short buildup, short covering,
long unwinding), index PCR with the highest call and put open-interest strikes, the option contracts that moved most, and the biggest open-interest additions.
If a file cannot be read it uses the last saved copy in `data/fo_eod.json`. Switch off with `"movers": {"india_fo_contracts": false}`.
The "Test data sources" workflow prints the file's column names and tests NSE's live option data, which is usually refused from cloud servers.

Live index options: during Indian market hours the live refresh also reads NSE's option chain for Nifty, Bank Nifty, Fin Nifty and Midcap Nifty (needs a browser-like session;
the Test data sources workflow shows whether GitHub's servers are allowed). It writes `docs/movers/fo_live.json`; the page shows "Live index options" only while that file is fresh.

Fear and greed lists on the main page: while their market is open, Indian stocks (marked F&O where they have derivatives), US stocks and crypto coins are scored and listed
next to the indices; outside market hours only the indices and always-open crypto remain. Options themselves are not scored (they have no useful price history); their sentiment is shown as PCR in the options panels.
