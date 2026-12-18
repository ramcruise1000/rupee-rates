# RemitRate India Autopilot

Self-updating static site: INR exchange rates, Indian index levels, crypto prices,
crypto Fear & Greed, and an "India Market Mood" score. Rebuilds daily on GitHub Actions
and publishes to GitHub Pages. Cost: Rs 0.

The full step-by-step setup guide is the SOP document that came with this zip.
Quick version:

1. Create a public GitHub repo and upload this whole folder (including the hidden `.github` folder).
2. Edit `config.json`: `base_url`, `contact_email`.
3. Settings > Actions > General > Workflow permissions > Read and write.
4. Actions tab > "Daily rebuild" > Run workflow.
5. Settings > Pages > Deploy from a branch > `main` / `/docs`.
6. Submit `https://YOUR-SITE/sitemap.xml` in Google Search Console.

Live refresh: `.github/workflows/live.yml` runs `python build.py --live` about every 15 minutes and
rewrites only `docs/live.json`. Open pages re-read that file every minute and update crypto prices, Indian
index levels (market hours only) and the mood scores without a reload. Exchange rates and the crypto
Fear & Greed score update once a day. Do not schedule it faster than every 10 minutes (GitHub Pages
allows about 10 builds an hour).

Switch a data source off in `config.json` > `modules` (for example `"indian_markets": false`).

Offline test: `python tests/make_fixtures.py && REMIT_FIXTURE_DIR=tests/fixtures python build.py`

Files: `build.py` (engine), `config.json` (all settings), `data/` (history and last-good caches),
`docs/` (generated site, do not edit), `.github/workflows/daily.yml` (schedule).
