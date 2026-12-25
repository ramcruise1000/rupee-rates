# RemitRate India Autopilot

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
