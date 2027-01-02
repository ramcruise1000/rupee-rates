#!/usr/bin/env python3
"""
Market mood site - self-updating static site generator (v2).

Modules (each can be switched off in config.json > modules):
  currency        INR exchange rates         open.er-api.com (+ Frankfurter backfill)
  crypto          prices + Fear & Greed      CoinPaprika, alternative.me
  indian_markets  index levels + own mood    Yahoo Finance chart endpoint (unofficial)
  global_markets  US futures, commodities, BTC/ETH, world indices: live price, chart, own mood

Runs daily on GitHub Actions, writes the site to docs/. Standard library only.
If a source fails, the last good copy (data/cache_*.json) is used and labelled.

Offline test:  python tests/make_fixtures.py && REMIT_FIXTURE_DIR=tests/fixtures python build.py
"""
import html
from zoneinfo import ZoneInfo
import re
import json
import os
import shutil
import sys
import time
import time
import urllib.request
from datetime import datetime, timezone, timedelta, date
from urllib.parse import urlparse, quote

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG = json.load(open(os.path.join(ROOT, "config.json"), encoding="utf-8"))
OUT = os.path.join(ROOT, "docs")
DATA = os.path.join(ROOT, "data")
FIX = os.environ.get("REMIT_FIXTURE_DIR")

SITE = CONFIG["site_name"]
BASE_URL = CONFIG["base_url"].rstrip("/")
BASE_PATH = urlparse(BASE_URL).path.rstrip("/")
CURS = CONFIG["currencies"]
MODS = CONFIG.get("modules", {})
ADSENSE = CONFIG.get("adsense_client", "").strip()
IST = timedelta(hours=5, minutes=30)
UA = {"User-Agent": "Mozilla/5.0 (compatible; remitrate-builder/2.0)"}


# ================================================================ helpers
def esc(s):
    return html.escape(str(s), quote=True)


def http_json(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


YUA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
       "Accept": "application/json,text/plain,*/*", "Accept-Language": "en-US,en;q=0.9"}


def yahoo_get(sym, rng, iv):
    """Yahoo chart JSON: browser-like headers, both hosts, a retry. Raises the last error."""
    err = None
    for attempt in range(2):
        for host in ("query1", "query2"):
            try:
                req = urllib.request.Request(f"https://{host}.finance.yahoo.com/v8/finance/chart/"
                                             f"{quote(sym)}?range={rng}&interval={iv}", headers=YUA)
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.loads(r.read().decode("utf-8"))
            except Exception as e:
                err = e
        time.sleep(3)
    raise err


def fixture(name):
    p = os.path.join(FIX, name)
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None


def cache_get(name):
    p = os.path.join(DATA, f"cache_{name}.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None


def cache_put(name, obj):
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, f"cache_{name}.json"), "w", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"))


def indian(n, dec=2):
    s = f"{abs(n):.{dec}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return ("-" if n < 0 else "") + whole + ("." + frac if dec else "")


def fmt_rate(v):
    return f"{v:,.2f}" if v >= 100 else (f"{v:,.3f}" if v >= 10 else f"{v:,.4f}")


def fmt_usd(v):
    if v >= 1:
        return f"{v:,.2f}"
    if v <= 0:
        return "0"
    if v < 0.01:  # tiny coins: keep 4 significant figures, never round to a single digit
        import math
        d = min(12, 3 - int(math.floor(math.log10(v))))
        return f"{v:.{d}f}".rstrip("0").rstrip(".")
    return f"{v:.6f}".rstrip("0").rstrip(".")


def fmt_inr(v):
    return indian(v, 2) if v >= 1 else f"{v:.4f}"


def pct_html(p, key=None):
    if p is None:
        return ""
    attr = f' data-l="{esc(key)}" data-f="pct"' if key else ""
    return f'<span class="{"up" if p >= 0 else "down"}"{attr}>{p:+.2f}%</span>'


def live(key, fmt, text):
    """Wrap text in a span that the browser refreshes from live.json (see LIVE_JS)."""
    return f'<span data-l="{esc(key)}" data-f="{fmt}">{text}</span>'


def url(path):
    return f"{BASE_PATH}/{path}".replace("//", "/") if path else f"{BASE_PATH}/"


def abs_url(path):
    return f"{BASE_URL}/{path}" if path else f"{BASE_URL}/"


def pair_slug(code):
    return f"{code.lower()}-to-inr"


def send_slug(c):
    return f"send-money-from-{c['slug']}-to-india"


def clip(x, lo=0.0, hi=100.0):
    return max(lo, min(hi, x))


# ================================================================ fetchers
def inr_per_unit(usd_rates):
    inr = usd_rates["INR"]
    return {c["code"]: round(inr / usd_rates[c["code"]], 6)
            for c in CURS if usd_rates.get(c["code"])}


def load_history():
    p = os.path.join(DATA, "history.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}


def save_history(h):
    days = sorted(h)[-CONFIG.get("history_days_to_keep", 400):]
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, "history.json"), "w", encoding="utf-8") as f:
        json.dump({d: h[d] for d in days}, f, separators=(",", ":"), sort_keys=True)


def fetch_fx():
    d = fixture("fx.json") if FIX else http_json("https://open.er-api.com/v6/latest/USD")
    if d.get("result") != "success":
        raise RuntimeError("fx API did not return success")
    ts = d.get("time_last_update_unix")
    stamp = datetime.fromtimestamp(ts, timezone.utc) if ts else datetime.now(timezone.utc)
    return inr_per_unit(d["rates"]), stamp


def backfill_fx(history):
    days = int(CONFIG.get("backfill_days", 0))
    if history or FIX or days <= 0:
        return
    end = datetime.now(timezone.utc).date()
    syms = ",".join(sorted({c["code"] for c in CURS if c["code"] != "USD"} | {"INR"}))
    try:
        d = http_json(f"https://api.frankfurter.dev/v1/{end - timedelta(days=days)}..{end}"
                      f"?base=USD&symbols={syms}", timeout=40)
    except Exception as e:
        print("fx backfill skipped:", e)
        return
    for day, rates in d.get("rates", {}).items():
        rates = dict(rates, USD=1.0)
        if "INR" in rates:
            history[day] = inr_per_unit(rates)


def fetch_crypto():
    n = int(CONFIG.get("crypto_top_n", 15))
    d = fixture("crypto.json") if FIX else http_json("https://api.coinpaprika.com/v1/tickers?quotes=USD", 60)
    coins = []
    CRYPTO_ALL.clear()
    for t in sorted(d, key=lambda x: x.get("rank") or 10 ** 9):
        q = (t.get("quotes") or {}).get("USD") or {}
        if not t.get("rank") or q.get("price") is None:
            continue
        if t["rank"] <= int(mvc().get("crypto_scan_n", 150)):
            CRYPTO_ALL.append({"id": t["id"], "name": t["name"], "symbol": t["symbol"], "rank": t["rank"], "usd": q["price"],
                               "ch24": q.get("percent_change_24h"), "vol": q.get("volume_24h"),
                               "ch1h": q.get("percent_change_1h"), "ch7d": q.get("percent_change_7d"), "ch30d": q.get("percent_change_30d"),
                               "volch": q.get("volume_24h_change_24h")})
        if len(coins) >= n:
            continue
        coins.append({"id": t["id"], "name": t["name"], "symbol": t["symbol"], "rank": t["rank"],
                      "usd": q["price"], "ch24": q.get("percent_change_24h"),
                      "ch7d": q.get("percent_change_7d"), "mcap": q.get("market_cap")})
    CRYPTO_TOP[:] = coins
    return coins


def fetch_fng():
    d = fixture("fng.json") if FIX else http_json("https://api.alternative.me/fng/?limit=30")
    rows = []
    for r in d["data"]:
        day = datetime.fromtimestamp(int(r["timestamp"]), timezone.utc).date().isoformat()
        rows.append({"d": day, "v": int(r["value"]), "c": r["value_classification"]})
    rows.sort(key=lambda r: r["d"])
    return rows


def fetch_yahoo(sym, slug, rng="1y", interval="1d", min_pts=30, tf="daily"):
    if FIX:
        d = fixture(f"yahoo_{slug}.json" if tf == "daily" else f"yahoo_{slug}_{tf}.json")
    else:
        d = yahoo_get(sym, rng, interval)
    res = d["chart"]["result"][0]
    ist = timedelta(hours=5, minutes=30)
    pts = []
    fmt = "%Y-%m-%d %H:%M" if TFS.get(tf, {}).get("intraday") else "%Y-%m-%d"
    for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
        if c is not None:
            pts.append([(datetime.fromtimestamp(t, timezone.utc) + ist).strftime(fmt), round(c, 2)])
    if len(pts) < min_pts:
        raise RuntimeError(f"too few points for {sym}")
    return pts


# ================================================================ analytics
def mean(xs):
    return sum(xs) / len(xs)


def stdev(xs):
    m = mean(xs)
    return (sum((x - m) ** 2 for x in xs) / len(xs)) ** 0.5


def index_metrics(pts):
    closes = [p[1] for p in pts]
    last, prev = closes[-1], closes[-2]
    m = {"last": last, "prev": prev, "chg": last - prev, "pct": (last - prev) / prev * 100,
         "hi": max(closes[-252:]), "lo": min(closes[-252:]), "date": pts[-1][0]}
    if len(closes) >= 50:
        m["ma50"] = mean(closes[-50:])
    if len(closes) >= 200:
        m["ma200"] = mean(closes[-200:])
    if len(closes) >= 22:
        m["ret1m"] = (last / closes[-22] - 1) * 100
    m["ret1y"] = (last / closes[0] - 1) * 100
    return m


# Time frames for the India Market Mood. Same four ingredients, measured on daily, weekly
# or monthly closes. "k_" values set how strongly a % move shifts the 0-100 score; they are
# this site's own calibration, not an industry standard.
TFS = {
    "15min": {"label": "15-Minute", "slug": "india-market-mood-15-minute", "unit": "15-minute bar", "intraday": True,
              "rng": "1mo", "iv": "15m", "min_pts": 60, "hist": 75, "ma": 50, "ma_txt": "2-session",
              "range": 125, "range_txt": "5-session", "ret": 4, "ret_txt": "4 bars, 1 hour", "vix": 50,
              "vix_txt": "2-session", "k_mom": 30, "k_ret": 60,
              "blurb": "Built from 15-minute bars during market hours. It reacts fastest and is the noisiest reading."},
    "hourly": {"label": "Hourly", "slug": "india-market-mood-hourly", "unit": "hourly bar", "intraday": True,
               "rng": "3mo", "iv": "60m", "min_pts": 40, "hist": 70, "ma": 35, "ma_txt": "5-session",
               "range": 140, "range_txt": "20-session", "ret": 7, "ret_txt": "7 bars, 1 session", "vix": 35,
               "vix_txt": "5-session", "k_mom": 15, "k_ret": 25,
               "blurb": "Built from hourly bars during market hours. It shows the direction of the last few sessions."},
    "daily": {"label": "Daily", "slug": "india-market-mood", "unit": "session", "rng": "1y", "iv": "1d",
              "min_pts": 60, "hist": 90, "ma": 50, "ma_txt": "50-day", "range": 252, "range_txt": "52-week",
              "ret": 5, "ret_txt": "5 sessions", "vix": 45, "vix_txt": "45-day", "k_mom": 10, "k_ret": 15,
              "blurb": "Reads the latest trading sessions. It reacts fastest and suits a short-term view."},
    "weekly": {"label": "Weekly", "slug": "india-market-mood-weekly", "unit": "week", "rng": "5y", "iv": "1wk",
               "min_pts": 50, "hist": 52, "ma": 40, "ma_txt": "40-week", "range": 52, "range_txt": "52-week",
               "ret": 4, "ret_txt": "4 weeks", "vix": 26, "vix_txt": "26-week", "k_mom": 6, "k_ret": 8,
               "blurb": "Built from weekly closes. It smooths out day-to-day noise and shows the trend of recent months."},
    "monthly": {"label": "Monthly", "slug": "india-market-mood-monthly", "unit": "month", "rng": "10y", "iv": "1mo",
                "min_pts": 24, "hist": 36, "ma": 10, "ma_txt": "10-month", "range": 36, "range_txt": "36-month",
                "ret": 3, "ret_txt": "3 months", "vix": 12, "vix_txt": "12-month", "k_mom": 4, "k_ret": 4,
                "blurb": "Built from monthly closes. It is the slowest reading and shows the backdrop over the past few years."},
}


def mood_at(nifty, vix, tf="daily"):
    """India Market Mood from Nifty closes and India VIX closes (lists of floats, oldest first),
    measured on the time frame's bars. Returns (score, components) or None. NOT Tickertape's MMI."""
    p = TFS[tf]
    if len(nifty) < p["min_pts"]:
        return None
    last = nifty[-1]
    comps = {}
    ma = mean(nifty[-p["ma"]:])
    comps[f"Momentum (Nifty vs {p['ma_txt']} average)"] = clip(50 + p["k_mom"] * (last / ma - 1) * 100)
    w = nifty[-p["range"]:]
    lo, hi = min(w), max(w)
    comps[f"Price strength (position in {p['range_txt']} range)"] = clip((last - lo) / (hi - lo) * 100) if hi > lo else 50
    r = p["ret"]
    comps[f"Short-term return (last {p['ret_txt']})"] = clip(50 + p["k_ret"] * (last / nifty[-r - 1] - 1) * 100)
    if vix and len(vix) >= p["vix"]:
        v = vix[-p["vix"]:]
        sd = stdev(v) or 1
        comps[f"Volatility (India VIX vs {p['vix_txt']} norm, inverted)"] = clip(50 - 25 * (vix[-1] - mean(v)) / sd)
    return mean(list(comps.values())), comps


def mood_label(s):
    return ("Extreme Fear" if s < 20 else "Fear" if s < 40 else "Neutral" if s < 60
            else "Greed" if s < 80 else "Extreme Greed")


def build_mood(src, tf="daily"):
    """src = {"nifty": [[date, close], ...], "vix": [[date, close], ...]} on the time frame's bars."""
    p = TFS[tf]
    n, v = src.get("nifty"), src.get("vix")
    if not n:
        return None
    nd = [x[0] for x in n]
    nc = [x[1] for x in n]
    vmap = {x[0]: x[1] for x in v} if v else {}
    vdates = sorted(vmap)

    def vix_upto(d):
        return [vmap[k] for k in vdates if k <= d]

    hist = []
    for i in range(max(p["min_pts"], len(nc) - p["hist"]), len(nc)):
        r = mood_at(nc[:i + 1], vix_upto(nd[i]), tf)
        if r:
            hist.append((nd[i], round(r[0], 1)))
    last = mood_at(nc, vix_upto(nd[-1]), tf)
    if not last:
        return None
    return {"tf": tf, "score": round(last[0], 1), "label": mood_label(last[0]), "comps": last[1],
            "hist": hist, "date": nd[-1]}


# ================================================================ global markets (data + mood)
DEFAULT_GLOBAL_ASSETS = [
    {"symbol": "ES=F", "name": "S&P 500 Futures", "slug": "sp500-futures", "group": "US futures", "kind": "equity", "unit": "index points", "home": True},
    {"symbol": "NQ=F", "name": "Nasdaq 100 Futures", "slug": "nasdaq-futures", "group": "US futures", "kind": "equity", "unit": "index points", "home": True},
    {"symbol": "YM=F", "name": "Dow Jones Futures", "slug": "dow-futures", "group": "US futures", "kind": "equity", "unit": "index points"},
    {"symbol": "GC=F", "name": "Gold", "slug": "gold", "group": "Commodities", "kind": "commodity", "unit": "USD per troy ounce", "home": True},
    {"symbol": "SI=F", "name": "Silver", "slug": "silver", "group": "Commodities", "kind": "commodity", "unit": "USD per troy ounce", "home": True},
    {"symbol": "BZ=F", "name": "Brent Crude Oil", "slug": "brent-crude", "group": "Commodities", "kind": "commodity", "unit": "USD per barrel", "home": True},
    {"symbol": "CL=F", "name": "WTI Crude Oil", "slug": "wti-crude", "group": "Commodities", "kind": "commodity", "unit": "USD per barrel"},
    {"symbol": "NG=F", "name": "Natural Gas", "slug": "natural-gas", "group": "Commodities", "kind": "commodity", "unit": "USD per MMBtu"},
    {"symbol": "HG=F", "name": "Copper", "slug": "copper", "group": "Commodities", "kind": "commodity", "unit": "USD per pound", "dp": 3},
    {"symbol": "BTC-USD", "name": "Bitcoin", "slug": "bitcoin", "group": "Crypto", "kind": "crypto", "unit": "USD", "coin_id": "btc-bitcoin"},
    {"symbol": "ETH-USD", "name": "Ethereum", "slug": "ethereum", "group": "Crypto", "kind": "crypto", "unit": "USD", "coin_id": "eth-ethereum"},
    {"symbol": "USDINR=X", "name": "USD/INR (dollar vs rupee)", "slug": "usd-inr-fx", "group": "Currencies", "kind": "currency", "unit": "INR per US dollar", "dp": 3},
    {"symbol": "EURINR=X", "name": "EUR/INR (euro vs rupee)", "slug": "eur-inr-fx", "group": "Currencies", "kind": "currency", "unit": "INR per euro", "dp": 3},
    {"symbol": "GBPINR=X", "name": "GBP/INR (pound vs rupee)", "slug": "gbp-inr-fx", "group": "Currencies", "kind": "currency", "unit": "INR per pound", "dp": 3},
    {"symbol": "DX-Y.NYB", "name": "US Dollar Index (DXY)", "slug": "dxy", "group": "Currencies", "kind": "currency", "unit": "index points"},
    {"symbol": "EURUSD=X", "name": "EUR/USD", "slug": "eur-usd", "group": "Currencies", "kind": "currency", "unit": "USD per euro", "dp": 4},
    {"symbol": "^FTSE", "name": "FTSE 100", "slug": "ftse-100", "group": "World indices", "kind": "equity", "unit": "index points"},
    {"symbol": "^GDAXI", "name": "DAX", "slug": "dax", "group": "World indices", "kind": "equity", "unit": "index points"},
    {"symbol": "^N225", "name": "Nikkei 225", "slug": "nikkei-225", "group": "World indices", "kind": "equity", "unit": "index points"},
    {"symbol": "^HSI", "name": "Hang Seng", "slug": "hang-seng", "group": "World indices", "kind": "equity", "unit": "index points"},
]
GROUP_ORDER = ["US futures", "Commodities", "Crypto", "World indices", "Currencies"]
BOARD_ORDER = ["Crypto", "US futures", "World indices", "Commodities", "Currencies"]
TREND_KINDS = ("currency",)


def global_assets():
    return CONFIG.get("global_assets", DEFAULT_GLOBAL_ASSETS)


def global_on():
    return MODS.get("global_markets", True)


# Frames for the global scores. Scale-free: moves are measured in units of the asset's own
# volatility, so one setting works for gold, Bitcoin and an index. Our own calibration, untested on real data.
GTFS = {
    "15min": {"label": "15-Minute", "unit": "15-minute bar", "rng": "1mo", "iv": "15m", "min_pts": 150, "ma": 48, "ma_txt": "12-hour",
              "range": 192, "range_txt": "2-day", "ret": 8, "ret_txt": "8 bars, 2 hours", "vw": 16, "vl": 96, "keep": 400, "mins": 15},
    "hourly": {"label": "Hourly", "unit": "hour", "rng": "1mo", "iv": "60m", "min_pts": 100, "ma": 48, "ma_txt": "48-hour",
               "range": 120, "range_txt": "120-hour", "ret": 6, "ret_txt": "6 hours", "vw": 12, "vl": 60, "keep": 300, "mins": 60},
    "daily": {"label": "Daily", "unit": "day", "rng": "1y", "iv": "1d", "min_pts": 60, "ma": 50, "ma_txt": "50-day",
              "range": 252, "range_txt": "52-week", "ret": 5, "ret_txt": "5 days", "vw": 10, "vl": 50},
    "weekly": {"label": "Weekly", "unit": "week", "rng": "5y", "iv": "1wk", "min_pts": 60, "ma": 40, "ma_txt": "40-week",
               "range": 52, "range_txt": "52-week", "ret": 4, "ret_txt": "4 weeks", "vw": 8, "vl": 40},
    "monthly": {"label": "Monthly", "unit": "month", "rng": "10y", "iv": "1mo", "min_pts": 36, "ma": 10, "ma_txt": "10-month",
                "range": 36, "range_txt": "36-month", "ret": 3, "ret_txt": "3 months", "vw": 4, "vl": 24},
}
G = {"assets": [], "daily": {}, "frames": {}, "moods": {}}
QX = {}   # extras captured by yahoo_quote: {slug: {"series":..., "off":..., "rt":...}}


def frames_for(a):
    return list(GTFS)


def gp(a, v, signed=False):
    return format(v, f"{'+' if signed else ''},.{a.get('dp', 2)}f")


def lf(a, base):
    """live format name for an asset: num / num4, chg / chg4."""
    dp = a.get("dp", 2)
    return base if dp == 2 else f"{base}{dp}"


def mood_name(a):
    return "Trend Strength" if a["kind"] in TREND_KINDS else "Market Mood"


def mood_label_g(s, kind):
    if kind in TREND_KINDS:
        return ("Very Weak" if s < 20 else "Weak" if s < 40 else "Neutral" if s < 60 else "Strong" if s < 80 else "Very Strong")
    return mood_label(s)


MOOD_SPREAD = 1.4   # see mood_g


def mood_g(closes, tf, p=None):
    """(score, components) from closes (oldest first) or None. Volatility-normalised, own method."""
    p = p or GTFS[tf]
    if len(closes) < max(p["ma"], p["vl"], p["ret"]) + 2 or min(closes[-p["vl"] - 1:]) <= 0:
        return None
    import math
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    rl = stdev(rets[-p["vl"]:]) or 1e-9
    rv = stdev(rets[-p["vw"]:])
    last = closes[-1]
    comps = {}
    dev = last / mean(closes[-p["ma"]:]) - 1
    comps[f"Momentum (price vs {p['ma_txt']} average, volatility-adjusted)"] = clip(50 + 17 * dev / (rl * p["ma"] ** 0.5))
    w = closes[-p["range"]:]
    lo, hi = min(w), max(w)
    comps[f"Price strength (position in {p['range_txt']} range)"] = clip((last - lo) / (hi - lo) * 100) if hi > lo else 50
    r = math.log(last / closes[-p["ret"] - 1])
    comps[f"Short-term return (last {p['ret_txt']}, volatility-adjusted)"] = clip(50 + 15 * r / (rl * p["ret"] ** 0.5))
    comps["Calm vs turbulent (recent vs normal volatility, inverted)"] = clip(50 - 50 * (rv / rl - 1))
    # Averaging four parts squeezes the result towards 50 (on simulated prices a score of 80 or more came up in 0.2% of cases, below 20 in 1.5%),
    # so the extreme zones stayed empty even in lively markets. Stretch around the typical value so the zones mark roughly the top and bottom 5%.
    return clip(50 + MOOD_SPREAD * (mean(list(comps.values())) - 51)), comps


def build_mood_g(pts, tf, kind):
    p = GTFS[tf]
    c = [x[1] for x in pts]
    last = mood_g(c, tf)
    if not last:
        return None
    hist = []
    for i in range(max(p["min_pts"], len(c) - 60), len(c)):
        r = mood_g(c[:i + 1], tf)
        if r:
            hist.append((pts[i][0], round(r[0], 1)))
    return {"tf": tf, "score": round(last[0], 1), "label": mood_label_g(last[0], kind), "comps": last[1],
            "hist": hist, "date": pts[-1][0]}


def fetch_g(sym, slug, tf="daily"):
    p = GTFS[tf]
    if FIX:
        d = fixture(f"yahoo_{slug}.json" if tf == "daily" else f"yahoo_{slug}_{tf}.json")
    else:
        time.sleep(0.25)
        d = yahoo_get(sym, p['rng'], p['iv'])
    res = d["chart"]["result"][0]
    off = int((res.get("meta") or {}).get("gmtoffset") or 0)
    pts = []
    for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
        if c is None:
            continue
        if GTFS[tf].get("mins"):
            k = (datetime.fromtimestamp(t, timezone.utc) + IST).strftime("%Y-%m-%d %H:%M")
        else:
            k = datetime.fromtimestamp(t + off, timezone.utc).strftime("%Y-%m-%d")
        if pts and pts[-1][0] == k:
            pts[-1][1] = round(c, 4)
        else:
            pts.append([k, round(c, 4)])
    if len(pts) < p["min_pts"]:
        raise RuntimeError(f"too few points for {sym} ({tf})")
    return pts[-p["keep"]:] if p.get("keep") else pts


def with_live_g(series, price, tf, local_date, now_ist):
    """Series with the latest bar set to the live price (or a new bar if a new period began)."""
    out = [list(x) for x in series]
    if GTFS[tf].get("mins"):
        last = datetime.strptime(out[-1][0], "%Y-%m-%d %H:%M") if out else None
        now = datetime.strptime(now_ist, "%Y-%m-%d %H:%M")
        if last and (now - last) < timedelta(minutes=GTFS[tf]["mins"]):
            out[-1][1] = price
        else:
            out.append([now_ist, price])
        return out
    return with_live(out, price, tf, local_date)


def globals_open(now):
    """Rough 24h-market window: closed Fri 22:00 UTC to Sun 22:00 UTC."""
    wd, h = now.weekday(), now.hour
    return not (wd == 5 or (wd == 6 and h < 22) or (wd == 4 and h >= 22))


def downsample(ts, vals, n=72):
    pairs = [(t, v) for t, v in zip(ts, vals) if v is not None]
    if len(pairs) < 2:
        return None
    if len(pairs) > n:
        pairs = [pairs[round(i * (len(pairs) - 1) / (n - 1))] for i in range(n)]
    return {"t0": pairs[0][0], "t1": pairs[-1][0], "v": [round(v, 2) for _, v in pairs]}


def collect_globals():
    G["assets"], G["daily"], G["frames"], G["moods"] = [], {}, {}, {}
    if not global_on():
        return
    for a in global_assets():
        slug = a["slug"]
        d = guarded(f"yahoo_{slug}", lambda a=a: fetch_g(a["symbol"], a["slug"], "daily"))
        if not d:
            continue
        fr = {"daily": d}
        for tf in [t for t in frames_for(a) if t != "daily"]:
            x = guarded(f"yahoo_{slug}_{tf}", lambda a=a, tf=tf: fetch_g(a["symbol"], a["slug"], tf))
            if x:
                fr[tf] = x
        mm = {}
        for tf in frames_for(a):
            if tf in fr:
                m = build_mood_g(fr[tf], tf, a["kind"])
                if m:
                    mm[tf] = m
        G["assets"].append(a)
        G["daily"][slug] = d
        G["frames"][slug] = fr
        G["moods"][slug] = mm


# ================================================================ html building blocks
CSS = """
:root{--bg:#fafaf7;--fg:#1c1c1a;--mut:#6b6b64;--card:#fff;--line:#e4e2da;--acc:#0b6b4d;--acc2:#e8f3ee;--warn:#fff7e0}
@media(prefers-color-scheme:dark){:root{--bg:#161614;--fg:#ecebe5;--mut:#a3a29a;--card:#1f1f1c;--line:#333330;--acc:#5fd0a1;--acc2:#1c2b25;--warn:#2b2615}}
html{scroll-behavior:smooth}.jrdl{margin:0 0 10px}.jrdl summary{cursor:pointer;font-weight:600}.jrdl a{display:inline-block;margin:0 8px 4px 0}.jrnav a{display:inline-block;margin:0 6px 6px 0;padding:4px 12px;border:1px solid var(--line);border-radius:16px;text-decoration:none;font-size:.88rem;background:var(--card)}#totop{position:fixed;left:14px;bottom:18px;z-index:30;width:44px;height:44px;border-radius:50%;border:1px solid var(--line);background:var(--acc);color:#fff;font-size:1.3rem;line-height:1;cursor:pointer;box-shadow:0 2px 8px rgba(0,0,0,.25)}#totop[hidden]{display:none}[id]{scroll-margin-top:56px}.jn{flex-wrap:nowrap;position:sticky;top:0;z-index:20;display:flex;gap:6px;overflow-x:auto;white-space:nowrap;padding:8px 2px;margin:0 0 8px;background:var(--bg);border-bottom:1px solid var(--line)}.jn a{padding:6px 12px;border:1px solid var(--line);border-radius:18px;text-decoration:none;font-size:.9rem;background:var(--card)}.trend{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:6px 14px;margin:0 0 12px;font-size:.88rem}.trend h3,.sf h3{margin:.4em 0;font-size:1rem}.sf{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:6px 14px;margin:0 0 12px;font-size:.88rem}.sf input{width:100%;font:inherit;padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg)}.sf ul{list-style:none;margin:4px 0;padding:0}.sf li{padding:6px 4px;border-bottom:1px solid var(--line);cursor:pointer}.sf h4{margin:.6em 0 .2em}.sf .sfr{padding:6px 0;border-top:1px solid var(--line)}.sf .tp{margin-left:6px}@media(min-width:1460px){.lside{position:fixed;left:10px;top:110px;width:250px;max-height:calc(100vh - 130px);overflow:auto;z-index:5}}.gn{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:6px 14px;margin:0 0 12px;font-size:.88rem}.gn.pend{visibility:hidden;animation:gnshow 0s 4s forwards}@keyframes gnshow{to{visibility:visible}}.gn h3{margin:.4em 0;font-size:1rem}.gn .gb{font-size:1.6rem;font-weight:700;margin:.1em 0}.gn .gp{display:none}.gn h4{margin:.7em 0 .2em}.gn p{margin:.25em 0}.gn .gm{width:100%}.gn .gm td{padding:3px 6px;vertical-align:top}.gn .gm td:first-child{white-space:nowrap}@media(max-width:1459px){.gn{max-height:46px;overflow:hidden}.gn.open{max-height:none}.gn h3{cursor:pointer}.gn .gp{display:inline;font-weight:400;margin-left:6px}.gn .gb{display:none}.gn.open .gb{display:block}.gn.open .gp{display:none}}@media(max-width:1459px){.sf{max-height:46px;overflow:hidden}.sf.open{max-height:none}.sf h3{cursor:pointer}.sf h3::after{content:' (tap to open)';font-weight:400;color:var(--mut);font-size:.8rem}.sf.open h3::after{content:''}}.trend button{font:inherit;font-size:.8rem;padding:3px 10px;border:1px solid var(--line);border-radius:14px;background:var(--card);color:var(--fg);cursor:pointer;margin:0 4px 4px 0}.trend button.on{background:var(--acc);color:#fff;border-color:var(--acc)}.trend [hidden]{display:none!important}.trend h4{margin:.7em 0 .2em}.trend ul{list-style:none;margin:0;padding:0}.trend li{padding:4px 0;border-bottom:1px solid var(--line);display:flex;flex-wrap:wrap;gap:6px;align-items:baseline}.trend li .tp{margin-left:auto}.trend li div{flex-basis:100%}@media(max-width:1459px){.trend{max-height:46px;overflow:hidden;cursor:pointer}.trend.open{max-height:none}.trend h3::after{content:' (tap to open)';font-weight:400;color:var(--mut);font-size:.8rem}.trend.open h3::after{content:' (tap to close)'}}@media(min-width:1460px){.trend{position:fixed;right:10px;top:110px;width:250px;max-height:calc(100vh - 130px);overflow:auto;z-index:5}}*{box-sizing:border-box}.topbar{max-width:900px;margin:8px auto 0;padding:8px 14px;background:var(--acc2);border-radius:10px;font-size:.92rem;text-align:center}.topbar a{font-weight:700;margin:0 6px}.topbar small{color:var(--mut)}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.6 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
a{color:var(--acc)}header,footer,main{max-width:900px;margin:0 auto;padding:16px}
header{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;border-bottom:1px solid var(--line)}
header a.brand{font-weight:700;font-size:1.15rem;text-decoration:none;color:var(--fg)}
nav{display:flex;flex-wrap:wrap;gap:2px 14px}nav a{font-size:.95rem}
h1{font-size:1.7rem;line-height:1.25;margin:.6em 0 .3em}h2{font-size:1.25rem;margin:1.6em 0 .4em}
.mvg{display:grid;grid-template-columns:1fr 1fr;gap:14px;align-items:start}@media(max-width:780px){.mvg{grid-template-columns:1fr}}
.mvc{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 12px;overflow-x:auto}.mvc h3{margin:.1em 0}.mvc h4{margin:.8em 0 .2em}
.mvc table{font-size:.84rem}.mvc td,.mvc th{padding:5px 6px}.bdg{font-size:.62rem;border:1px solid var(--line);border-radius:6px;padding:0 5px;color:var(--mut);margin-left:6px;vertical-align:middle}
.tabs{display:flex;gap:4px;flex-wrap:wrap;margin:8px 0 4px;border-bottom:1px solid var(--line)}.tabs button{font:inherit;font-size:.88rem;padding:6px 14px;border:0;border-bottom:3px solid transparent;background:none;color:var(--mut);cursor:pointer}.tabs button.on{color:var(--fg);font-weight:600;border-bottom-color:var(--acc)}
.more{font:inherit;font-size:.85rem;background:none;border:0;color:var(--acc);cursor:pointer;padding:6px 0}.warnline{font-size:.82rem;color:#b45309;margin:.2em 0}.st{margin-top:4px;font-size:.8rem}.st summary{cursor:pointer;color:var(--acc)}.sbox{padding:6px 0}.sbox p{margin:.3em 0;line-height:1.4}.sbox svg{display:block;background:var(--acc2);border-radius:6px}\n.chips{display:flex;gap:6px;flex-wrap:wrap;margin:6px 0 10px}.chips button{font:inherit;font-size:.82rem;padding:3px 12px;border:1px solid var(--line);border-radius:99px;background:var(--card);color:var(--fg);cursor:pointer}.chips button.on{background:var(--acc);color:#fff;border-color:var(--acc)}
.big{font-size:2.1rem;font-weight:700}.up{color:#0b8a4a}.down{color:#c0392b}.mut{color:var(--mut);font-size:.9rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin:14px 0}
.two{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line)}
th{font-size:.85rem;color:var(--mut);font-weight:600}td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:10px}
.grid a{display:block;padding:10px 12px;border:1px solid var(--line);border-radius:10px;text-decoration:none;background:var(--card)}
.cta{background:var(--acc2);border:1px solid var(--acc);border-radius:12px;padding:14px;margin:14px 0}
.cta a.btn{display:inline-block;background:var(--acc);color:#fff;padding:8px 14px;border-radius:8px;text-decoration:none;margin:6px 8px 0 0}
.note{background:var(--warn);border:1px solid var(--line);border-radius:10px;padding:10px 12px;font-size:.9rem}
input{font:inherit;padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--fg);width:11em}
svg.chart,svg.gauge{width:100%;height:auto}.livebar{max-width:900px;margin:0 auto;padding:6px 16px 0;font-size:.85rem;color:var(--mut)}.livebar b{color:#0b8a4a}.lc[hidden]{display:none}.mtabs{display:flex;gap:6px;flex-wrap:wrap;margin:10px 0}.mtab{font:inherit;font-weight:600;padding:8px 16px;border:1px solid var(--line);border-radius:99px;background:var(--card);color:var(--fg);cursor:pointer}
.mtab[aria-selected=true]{background:var(--acc);border-color:var(--acc);color:#fff}
.mgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(165px,1fr));gap:10px}.mgh{grid-column:1/-1;margin:.9em 0 0;font-size:1rem;color:var(--mut)}
.mc{display:block;padding:10px 12px;border:1px solid var(--line);border-radius:12px;text-decoration:none;color:var(--fg);background:var(--card)}
.mc.off{opacity:.55}.mc .mn{font-weight:600;font-size:.92rem;line-height:1.25;min-height:2.3em}.mc .ms{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}
.mc .mv{font-size:2rem;font-weight:800;line-height:1.1}.mc .ml{font-size:.85rem;font-weight:600}
.gx{margin:6px 0 10px;padding:12px 14px;border:1px solid var(--line);border-radius:12px;background:var(--card)}.gxh{font-weight:700;font-size:1.05rem}.mdl{display:inline-block;margin-left:12px;font-size:.85rem;font-weight:600;color:var(--acc,#0b6e4f);text-decoration:underline}.gxs{font-size:1.5rem;font-weight:800;margin-left:8px}
.gcols{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:6px}@media(max-width:560px){.gcols{grid-template-columns:1fr}}
.gcol{padding:10px 14px;border:1px solid var(--line);border-radius:12px;background:var(--card)}.gcol h3{margin:.2em 0 .4em;font-size:1.05rem}.gcol h4{margin:1em 0 .3em;font-size:.92rem}
.gg1 h3{color:#0b8a4a}.gf1 h3{color:#c0392b}.gcol ul{list-style:none;margin:0;padding:0;max-height:24em;overflow-y:auto}.gcol li{display:flex;justify-content:space-between;gap:8px;padding:5px 0;border-top:1px solid var(--line)}
.gcol li a{text-decoration:none;color:var(--fg)}.gcol .gn{font-weight:600}.gcol .gg{font-size:.78rem;color:var(--mut);margin-left:4px}.gcol li b{min-width:2ch;text-align:right}.gcol p{margin:.3em 0}
.mbar{position:relative;height:8px;border-radius:99px;margin:8px 0 6px;background:linear-gradient(90deg,hsl(0,65%,45%),hsl(60,65%,45%),hsl(120,65%,45%))}
.mbar .mk{position:absolute;top:-3px;width:14px;height:14px;margin-left:-7px;border-radius:50%;background:#fff;border:2px solid #222;transition:left .6s}
.stale{color:#c0392b;font-weight:600}.sp{display:block;width:100%;height:34px}.mf[hidden]{display:none}h1.hm{font-size:1.35rem}
.mbw{overflow-x:auto}.mb td,.mb th{padding:6px 5px;font-size:.88rem}.mb td.zc{text-align:center;font-weight:700;min-width:38px}.mb th.n{text-align:center}.mb td.rd{white-space:nowrap}h1.hm{font-size:1.25rem;margin:.4em 0 0}@media(max-width:560px){.rd{display:none}}.pill{display:inline-block;padding:1px 8px;border:1px solid var(--line);border-radius:99px;font-size:.8rem}footer{color:var(--mut);font-size:.88rem;border-top:1px solid var(--line);margin-top:30px}
"""

DISC_AFF = ("Some links on this site are affiliate links. If you use them we may earn a commission "
            "at no extra cost to you.")
DISC_MARKET = ("This site is not a SEBI-registered investment adviser or research analyst. Nothing here is a "
               "recommendation to buy or sell. Index levels are end-of-day or delayed and may contain errors; "
               "verify on the exchange before acting. Crypto is unregulated in India and carries high risk, "
               "including tax and TDS obligations.")
DISC_FUT = ("Futures, commodity and crypto prices are delayed and come from an unofficial free data feed; they can be wrong, late or missing. "
            "Futures are the front-month contract, so charts can jump when the contract rolls. Futures and crypto are leveraged or highly volatile and can cause large losses. "
            "Our scores are our own estimate, not advice.")
DISC_RATE = ("Exchange rates shown are mid-market reference rates, not an offer; the rate and fees a provider "
             "gives you will differ.")


LIVE_JS = r"""
(function(){
var els=document.querySelectorAll('[data-l],[data-gauge],[data-lchart],[data-bar],[data-zc],[data-asof],[data-ago]');
if(!els.length)return;
var SRC="__LIVE_URL__";
function grp(n,d){return n.toLocaleString('en-IN',{minimumFractionDigits:d,maximumFractionDigits:d});}
function usd(v){return v>=1?v.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}):v.toFixed(6).replace(/0+$/,'').replace(/\.$/,'');}
function inr(v){return v>=1?grp(v,2):v.toFixed(4);}
function zb(v){return 'hsla('+Math.round(Math.max(0,Math.min(100,v))*1.2)+',65%,45%,.28)';}
function fmt(f,v){
 var m=/^(num|chg)(\d?)$/.exec(f);
 if(m){var dp=m[2]===''?2:+m[2],o={minimumFractionDigits:dp,maximumFractionDigits:dp};
  return m[1]==='num'?v.toLocaleString('en-US',o):(v>=0?'+':'-')+Math.abs(v).toLocaleString('en-US',o);}
 if(f==='usd')return '$'+usd(v);
 if(f==='inr')return '\u20B9'+inr(v);
 if(f==='idx')return grp(v,2);
 if(f==='pct')return (v>=0?'+':'')+v.toFixed(2)+'%';
 if(f==='n0')return String(Math.round(v));
 return String(v);
}
function get(d,k){
 var p=k.split('|'),r;
 if(p[0]==='c'){r=d.crypto&&d.crypto[p[1]];if(!r)return null;
  if(p[2]==='inr')return d.usd_inr?r.usd*d.usd_inr:null;return r[p[2]];}
 if(p[0]==='i'){r=d.idx&&d.idx[p[1]];return r?r[p[2]]:null;}
 if(p[0]==='m'){r=d.mood&&d.mood[p[1]];return r?r[p[2]]:null;}
 if(p[0]==='g'){r=d.gl&&d.gl[p[1]];return r?r[p[2]]:null;}
 if(p[0]==='q'){r=d.gm&&d.gm[p[1]]&&d.gm[p[1]][p[2]];return r?r[p[3]]:null;}
 if(p[0]==='s'){return d.series?d.series[p[1]]:null;}
 return null;
}
function gauge(svg,score){
 var x=20+Math.max(0,Math.min(100,score))/100*660;
 var pg=svg.querySelector('.gp'),tx=svg.querySelector('.gt');
 if(pg)pg.setAttribute('points',(x-9).toFixed(1)+',22 '+(x+9).toFixed(1)+',22 '+x.toFixed(1)+',36');
 if(tx){tx.setAttribute('x',x.toFixed(1));tx.textContent=String(Math.round(score));}
 var a=svg.getAttribute('aria-label')||'';
 svg.setAttribute('aria-label',a.replace(/\d+ out of 100/,Math.round(score)+' out of 100'));
}
var DP=2;
function ago(s){var m=Math.round((Date.now()/1000-s)/60);if(m<1)return 'just now';if(m<60)return m+' min ago';var h=Math.round(m/60);return h<48?h+' h ago':Math.round(h/24)+' days ago';}
function nm(v){return v.toLocaleString('en-US',{minimumFractionDigits:DP,maximumFractionDigits:DP});}
function tm(t){return new Date(t*1000).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit',hour12:false});}
function draw(svg,s){
 var v=s&&s.v;if(!v||v.length<2)return;
 DP=+(svg.getAttribute('data-dp')||2);
 var W=760,H=220,P=28,lo=Math.min.apply(null,v),hi=Math.max.apply(null,v),sp=(hi-lo)||1,pts=[];
 for(var i=0;i<v.length;i++){pts.push((P+i*(W-2*P)/(v.length-1)).toFixed(1)+','+(H-P-(v[i]-lo)/sp*(H-2*P)).toFixed(1));}
 var q=function(c){return svg.querySelector(c);};
 q('.lp').setAttribute('points',pts.join(' '));q('.lh').textContent='High '+nm(hi);q('.ll').textContent='Low '+nm(lo);
 q('.lt').textContent=tm(s.t0)+' to '+tm(s.t1)+' IST';
 var c=svg.closest('.lc');if(c)c.hidden=false;
}
function apply(d){
 els.forEach(function(el){
  var lc=el.getAttribute('data-lchart');
  if(lc){draw(el,get(d,lc));return;}
  var ak=el.getAttribute('data-asof');
  if(ak){var at=get(d,ak+'|t');if(at){var sr=get(d,ak+'|src');el.textContent='Price time '+tm(at)+' IST ('+ago(at)+')'+(sr?' \u00b7 source: '+sr:'');}return;}
  var gk=el.getAttribute('data-ago');
  if(gk){var gt=d.ts&&d.ts[gk];if(gt){el.textContent=ago(gt)+' ('+tm(gt)+' IST)';var mx=+el.getAttribute('data-max')||0;el.classList.toggle('stale',!!mx&&(Date.now()/1000-gt)/60>mx);}return;}
  var bk=el.getAttribute('data-bar');
  if(bk){var bv=get(d,bk+'|score');if(bv!=null&&bv===bv)el.style.left=Math.max(0,Math.min(100,bv))+'%';return;}
  var zk=el.getAttribute('data-zc');
  if(zk){var zv=get(d,zk+'|score');if(zv!=null&&zv===zv)el.style.background=zb(zv);return;}
  var g=el.getAttribute('data-gauge');
  if(g){var s=get(d,g+'|score');if(s!=null)gauge(el,s);return;}
  var v=get(d,el.getAttribute('data-l'));
  if(v==null||v!==v)return;
  var f=el.getAttribute('data-f');
  el.textContent=fmt(f,v);
  if(el.classList.contains('zc'))el.style.background=zb(v);
  if(f==='pct'){el.classList.toggle('up',v>=0);el.classList.toggle('down',v<0);}
 });
 var bar=document.getElementById('live-bar'),t=document.getElementById('live-t');
 if(bar&&t&&d.ts&&(d.ts.crypto||d.ts.global||d.ts.idx)){var pp=[];if(d.ts.crypto)pp.push('Crypto '+ago(d.ts.crypto));if(d.ts.global)pp.push('Global markets '+ago(d.ts.global)+(d.gfail&&d.gfail.length?' ('+d.gfail.length+' failing)':''));if(d.ts.idx)pp.push('Indian indices '+ago(d.ts.idx));t.textContent=pp.join(' \u00b7 ');bar.hidden=false;}
 else if(bar&&t&&d.label){t.textContent='updated '+d.label;bar.hidden=false;}
 var nw=new Date(),wd=nw.getUTCDay(),hh=nw.getUTCHours(),gc=(wd===6||(wd===0&&hh<22)||(wd===5&&hh>=22)),cn=document.getElementById('mk-closed');
 if(bar&&!cn){cn=document.createElement('div');cn.id='mk-closed';cn.style.marginTop='4px';bar.appendChild(cn);}
 if(cn)cn.textContent=gc?'Weekend: the regular futures, gold, oil and stock-index markets are closed. Where a 24/7 perpetual-contract price exists (S&P 500, Nasdaq, Nikkei, gold, silver, oil) we show it, so it can differ a little from the exchange futures price; other markets hold their last price. Crypto trades all weekend.':'';
}
function tick(){
 if(document.hidden)return;
 fetch(SRC+'?v='+Math.floor(Date.now()/60000),{cache:'no-store'})
  .then(function(r){return r.ok?r.json():null;})
  .then(function(d){if(d)apply(d);})
  .catch(function(){});
}
tick();setInterval(tick,60000);
document.addEventListener('visibilitychange',tick);
})();
"""


def live_script():
    return "<script>" + LIVE_JS.replace("__LIVE_URL__", url("live.json")) + "</script>"


def side_panels():
    """The left and right panels for pages other than the home page: empty shells that the page script fills from the saved fragments."""
    if not movers_on():
        return ""
    return ('<aside class="trend" id="trend"></aside><aside class="trend gn" id="oilside" hidden></aside>' + '<script>(function(){var q=new Date(Date.now()+19800000),w=q.getUTCDay(),m=q.getUTCHours()*60+q.getUTCMinutes(),t=document.getElementById("trend");if(t&&(w===6||w===0||(w===1&&m<555)))t.hidden=true})()</script>' + trend_js() + '<div class="lside">' + '<aside class="gn pend" id="gn"></aside>' + gift_js() +
            sf_html() + sf_js() + '</div>')


def page(title, desc, path, body, today, jsonld=None):
    if 'class="lside"' not in body:
        body = side_panels() + body
    ads = (f'<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={esc(ADSENSE)}" '
           f'crossorigin="anonymous"></script>') if ADSENSE else ""
    ld = f'<script type="application/ld+json">{json.dumps(jsonld)}</script>' if jsonld else ""
    nav = [("Markets", "markets/"), ("Mood", "india-market-mood/"), ("Global", "global-markets/"), ("Crypto", "crypto/"), ("Journal", "journal/"), ("Rates", "#rates")]
    navh = "".join(f'<a href="{url("") + n[1] if n[1].startswith("#") else url(n[1])}">{n[0]}</a>'
                   for n in nav if (n[0] not in ("Markets", "Mood", "Global") or (n[0] == "Global" and G["daily"])
                   or (n[0] != "Global" and MODS.get("indian_markets", True)) or n[0] == "Journal"))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title><meta name="description" content="{esc(desc)}">
<link rel="canonical" href="{esc(abs_url(path))}">
<meta property="og:type" content="website"><meta property="og:site_name" content="{esc(SITE)}"><meta property="og:url" content="{esc(abs_url(path))}">
<meta property="og:title" content="{esc(SITE if not path else title)}"><meta property="og:description" content="{esc(desc)}">
<meta property="og:image" content="{esc(abs_url("og.png"))}"><meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image"><meta name="twitter:title" content="{esc(SITE if not path else title)}"><meta name="twitter:description" content="{esc(desc)}"><meta name="twitter:image" content="{esc(abs_url("og.png"))}">
<style>{CSS}</style>{ads}{ld}</head><body>
<header><a class="brand" href="{url('')}">{esc(SITE)}</a><nav>{navh}<a href="{url('about/')}">About</a><a href="{url('privacy/')}">Privacy</a></nav></header>{topbar()}
<div class="livebar" id="live-bar" hidden><b>&#9679; Live</b> <span id="live-t"></span>. Prices refresh automatically about every 15 minutes while each market is open; Indian indices only in Indian market hours; exchange rates daily.</div>
<main>{body}</main>
<footer><p>{esc(DISC_AFF)} {esc(DISC_RATE)}</p><p>{esc(DISC_MARKET)}</p>
<p>&copy; {datetime.now(timezone.utc).year} {esc(SITE)}. Data refreshed {esc(today)}.</p></footer><button id="totop" type="button" aria-label="Back to top" hidden>&#8593;</button>
<script>(function(){{var b=document.getElementById("totop");if(!b)return;function f(){{b.hidden=window.scrollY<700}}window.addEventListener("scroll",f,{{passive:true}});f();b.onclick=function(){{window.scrollTo({{top:0,behavior:"smooth"}})}}}})();</script>{live_script()}</body></html>"""


def line_chart(pts, label, fmt=lambda v: f"{v:,.2f}"):
    if len(pts) < 2:
        return '<p class="mut">The chart fills in automatically as daily data is collected.</p>'
    W, H, P = 760, 220, 28
    vals = [v for _, v in pts]
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1
    xs = [P + i * (W - 2 * P) / (len(pts) - 1) for i in range(len(pts))]
    ys = [H - P - (v - lo) / span * (H - 2 * P) for v in vals]
    poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in zip(xs, ys))
    return (f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="{esc(label)}">'
            f'<polyline fill="none" stroke="currentColor" stroke-width="2" points="{poly}" style="color:var(--acc)"/>'
            f'<text x="{P}" y="14" font-size="12" fill="currentColor">High {esc(fmt(hi))}</text>'
            f'<text x="{P}" y="{H - 6}" font-size="12" fill="currentColor">Low {esc(fmt(lo))}</text>'
            f'<text x="{W - P}" y="{H - 6}" font-size="12" text-anchor="end" fill="currentColor">'
            f'{esc(pts[0][0])} to {esc(pts[-1][0])}</text></svg>')


def live_chart(key, title="Latest session (live)", dp=2):
    """Chart card filled in by the browser from live.json series; stays hidden until data exists."""
    return (f'<div class="card lc" hidden><strong>{esc(title)}</strong>'
            f'<svg class="chart" data-lchart="{esc(key)}" data-dp="{dp}" viewBox="0 0 760 220" role="img" aria-label="{esc(title)}">'
            '<polyline class="lp" fill="none" stroke="currentColor" stroke-width="2" points="" style="color:var(--acc)"/>'
            '<text class="lh" x="28" y="14" font-size="12" fill="currentColor"></text>'
            '<text class="ll" x="28" y="214" font-size="12" fill="currentColor"></text>'
            '<text class="lt" x="732" y="214" font-size="12" text-anchor="end" fill="currentColor"></text></svg>'
            '<div class="mut">Updates about every 15 minutes while the feed is open; delayed data.</div></div>')


def gauge(score, label, key=None, lo="Extreme fear", hi="Extreme greed"):
    x = 20 + clip(score) / 100 * 660
    k = f' data-gauge="{esc(key)}"' if key else ""
    return (f'<svg class="gauge"{k} viewBox="0 0 700 90" role="img" aria-label="{esc(label)} {score:.0f} out of 100">'
            '<defs><linearGradient id="g" x1="0" x2="1"><stop offset="0" stop-color="#c0392b"/>'
            '<stop offset=".5" stop-color="#e5b53b"/><stop offset="1" stop-color="#0b8a4a"/></linearGradient></defs>'
            '<rect x="20" y="30" width="660" height="18" rx="9" fill="url(#g)"/>'
            f'<polygon class="gp" points="{x - 9:.1f},22 {x + 9:.1f},22 {x:.1f},36" fill="currentColor"/>'
            f'<text class="gt" x="{x:.1f}" y="16" font-size="15" font-weight="700" text-anchor="middle" fill="currentColor">{score:.0f}</text>'
            '<text x="20" y="72" font-size="12" fill="currentColor">' + esc(lo) + '</text>'
            '<text x="680" y="72" font-size="12" text-anchor="end" fill="currentColor">' + esc(hi) + '</text></svg>')


def cta(topic, heading):
    want = (topic, "charts") if topic == "markets" else (topic,)   # chart-tool partners (for example TradingView) also sit beside the market boxes
    items = [a for a in CONFIG.get("affiliates", []) if a.get("url") and any(t in a.get("topics", []) for t in want)]
    if not items:
        return ""
    btns = "".join(f'<div><a class="btn" rel="sponsored nofollow noopener" target="_blank" href="{esc(a["url"])}">'
                   f'{esc(a["name"])}</a><span class="mut">{esc(a.get("blurb", ""))}</span></div>' for a in items)
    return f'<div class="cta"><strong>{esc(heading)}</strong>{btns}<p class="mut">Affiliate links - we may earn a commission.</p></div>'


def topbar():
    """One slim line under the header on every page: the first partner whose topics include "top" (for example TradingView)."""
    a = next((x for x in CONFIG.get("affiliates", []) if x.get("url") and "top" in x.get("topics", [])), None)
    if not a:
        return ""
    return (f'<div class="topbar"><span>{esc(a.get("blurb", ""))}</span> <a rel="sponsored nofollow noopener" target="_blank" href="{esc(a["url"])}">'
            f'{esc(a.get("button", a["name"]))}</a> <small>Affiliate link</small></div>')


def faq_ld(faq):
    return {"@context": "https://schema.org", "@type": "FAQPage",
            "mainEntity": [{"@type": "Question", "name": q,
                            "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in faq]}


def faq_html(faq):
    return "<h2>FAQ</h2>" + "".join(f"<h3>{esc(q)}</h3><p>{esc(a)}</p>" for q, a in faq)


# ================================================================ currency pages
AMOUNTS = [1, 10, 100, 500, 1000, 5000, 10000, 50000]


def amount_table(code, rate):
    rows = "".join(f'<tr><td>{a:,} {esc(code)}</td><td class="n">&#8377;{indian(a * rate)}</td></tr>' for a in AMOUNTS)
    return ('<table><thead><tr><th>Amount</th><th class="n">In Indian rupees (INR)</th></tr></thead>'
            f'<tbody>{rows}</tbody></table>')


def fx_series(hist, code, n=60):
    return [(d, hist[d][code]) for d in sorted(hist) if code in hist[d]][-n:]


def fx_pair_page(c, rate, hist, today):
    code, name = c["code"], c["name"]
    pts = fx_series(hist, code)
    mv = ""
    if len(pts) >= 2:
        vals = [v for _, v in pts]
        pc = (vals[-1] - vals[-2]) / vals[-2] * 100
        mv = (f'<p>{pct_html(pc)} vs previous day</p><p>Over the last {len(pts)} recorded days, 1 {esc(code)} ranged from '
              f'&#8377;{fmt_rate(min(vals))} to &#8377;{fmt_rate(max(vals))}, averaging &#8377;{fmt_rate(mean(vals))}. '
              f'Today\'s rate is {"above" if rate >= mean(vals) else "below"} that average.</p>')
    others = "".join(f'<a href="{url(pair_slug(o["code"]) + "/")}">{esc(o["code"])} to INR</a>'
                     for o in [o for o in CURS if o["code"] != code][:8])
    faq = [(f"What is the {code} to INR rate today?", f"As of {today}, 1 {name} ({code}) is about {fmt_rate(rate)} Indian rupees (INR)."),
           (f"How much is 1,000 {code} in rupees?", f"At today's reference rate, 1,000 {code} is about {indian(1000 * rate)} INR."),
           ("Is this the rate I will get when I send money?", "No. This is a mid-market reference rate. Banks and transfer services usually apply their own rate and fees, so compare the final rupee amount before you send.")]
    body = f"""<h1>{esc(code)} to INR: {esc(name)} to Indian Rupee rate today</h1>
<div class="card"><div class="mut">1 {esc(code)} equals</div><div class="big">&#8377;{fmt_rate(rate)}</div>{mv}<div class="mut">Updated {esc(today)}</div></div>
<div class="card"><label>Convert <input id="amt" type="number" min="0" value="1000" step="any"> {esc(code)} &rarr; <strong id="out"></strong></label></div>
<script>(function(){{var r={rate},a=document.getElementById('amt'),o=document.getElementById('out');
function f(){{var v=parseFloat(a.value)||0;o.textContent='\\u20B9'+(v*r).toLocaleString('en-IN',{{maximumFractionDigits:2}});}}
a.addEventListener('input',f);f();}})();</script>
<h2>{esc(code)} to INR chart</h2><div class="card">{line_chart(pts, f"{code} to INR", fmt_rate)}</div>
{cta("currency", f"Sending {name} to India?")}
<h2>{esc(name)} to rupee conversion table</h2>{amount_table(code, rate)}
<h2>Sending money from {esc(c['country'])} to India</h2>
<p>Read our guide: <a href="{url(send_slug(c) + '/')}">send money from {esc(c['country'])} to India</a>.</p>
{faq_html(faq)}<h2>Other currencies to INR</h2><div class="grid">{others}</div>"""
    return page(f"{code} to INR today: {name} to Indian Rupee rate ({today})",
                f"Live {code} to INR rate: 1 {code} = {fmt_rate(rate)} INR. Chart, conversion table and tips for sending money to India.",
                pair_slug(code) + "/", body, today, faq_ld(faq))


def fx_send_page(c, rate, today):
    code, name, country = c["code"], c["name"], c["country"]
    body = f"""<h1>How to send money from {esc(country)} to India</h1>
<div class="card"><div class="mut">Reference rate</div><div class="big">1 {esc(code)} = &#8377;{fmt_rate(rate)}</div><div class="mut">Updated {esc(today)}</div></div>
<p>Sending {esc(name)} ({esc(code)}) to India? The cheapest option depends on the exchange rate the provider uses, the fee, and how fast the money must arrive. A transfer that looks free can still cost you through a weak exchange rate.</p>
{cta("currency", f"Compare providers for {code} to INR")}
<h2>How to compare providers</h2><ol>
<li><strong>Compare the rupees received.</strong> Enter the same {esc(code)} amount at each provider and compare the final INR figure, not the advertised fee.</li>
<li><strong>Check the rate against the reference rate above.</strong> The gap is the hidden margin.</li>
<li><strong>Check speed and delivery method.</strong> Bank deposit, UPI or cash pickup differ in cost and timing.</li>
<li><strong>Check limits and documents.</strong> Some providers need ID verification or have per-transfer limits.</li>
<li><strong>Know the rules.</strong> Rules on limits and reporting can change, so confirm with your provider or bank.</li></ol>
<h2>What your money is worth in rupees</h2>{amount_table(code, rate)}
<p>See the live chart on the <a href="{url(pair_slug(code) + '/')}">{esc(code)} to INR page</a>.</p>"""
    return page(f"Send money from {country} to India: rates and how to compare ({today})",
                f"Sending {code} to India? Today's reference rate is 1 {code} = {fmt_rate(rate)} INR. How to compare fees and rates.",
                send_slug(c) + "/", body, today)


# ================================================================ market pages
def market_page(sym, mk, mood, today):
    name, slug = sym["name"], sym["slug"]
    m = index_metrics(mk["pts"])
    is_vix = slug == "india-vix"
    trend = ""
    if "ma50" in m:
        trend += (f'<li>The latest level is {"above" if m["last"] >= m["ma50"] else "below"} its 50-session average of {indian(m["ma50"])}.</li>')
    if "ma200" in m:
        trend += (f'<li>It is {"above" if m["last"] >= m["ma200"] else "below"} its 200-session average of {indian(m["ma200"])}.</li>')
    if "ret1m" in m:
        trend += f'<li>One-month change: {m["ret1m"]:+.2f}%. One-year change: {m["ret1y"]:+.2f}%.</li>'
    faq = [(f"What is the {name} level today?",
            f"The latest {name} close recorded for {m['date']} is {indian(m['last'])}, a change of {m['pct']:+.2f}% from the previous session."),
           (f"What are the 52-week high and low of {name}?",
            f"Over the past year, {name} traded between {indian(m['lo'])} and {indian(m['hi'])} on a closing basis."),
           (f"Is this live {name} data?", "Not tick by tick. The level refreshes about every 15 minutes during market hours and is delayed. Check the exchange for real-time prices.")]
    extra = ""
    if is_vix:
        extra = ('<p>India VIX is a volatility index. A higher reading means the market expects larger swings. '
                 'It is one input to our <a href="' + url("india-market-mood/") + '">India Market Mood</a> score.</p>')
    lv_last = live(f"i|{slug}|last", "idx", indian(m["last"]))
    lv_pct = pct_html(m["pct"], f"i|{slug}|pct")
    lv_chg = live(f"i|{slug}|chg", "chg", f"{m['chg']:+,.2f}")
    body = f"""<h1>{esc(name)} today: level, change and 1-year chart</h1>
<div class="card"><div class="mut">Delayed level. Last full close: {esc(m['date'])}</div><div class="big">{lv_last}</div>
<p>{lv_pct} ({lv_chg} points) vs previous session</p>
<div class="mut">52-week range: {indian(m['lo'])} to {indian(m['hi'])}</div>
<div class="mut"><span data-asof="i|{slug}">Daily close {esc(m['date'])}</span></div></div>
{live_chart("s|" + slug, "Today's session (live)")}
<h2>{esc(name)} chart</h2><div class="card">{line_chart([(d, v) for d, v in mk['pts'][-250:]], f"{name} last year", indian)}</div>
<h2>Trend</h2><ul>{trend}</ul>{extra}
{cta("markets", "Want to invest?")}
<p class="note">{esc(DISC_MARKET)}</p>{faq_html(faq)}
<p><a href="{url('markets/')}">All Indian market levels</a></p>"""
    return page(f"{name} today: latest level and chart ({m['date']})",
                f"{name} latest close {indian(m['last'])} ({m['pct']:+.2f}%). 52-week range, trend and 1-year chart.",
                f"{slug}-today/", body, today, faq_ld(faq))


def data_status():
    """Freshness table filled in live from live.json (data-ago). Shown at the bottom of the home page."""
    rows = [("Crypto prices and crypto moods", "crypto", 90, "CoinPaprika, about every 15 minutes, all day"),
            ("Global markets (futures, commodities, currencies, world indices)", "global", 0, "Yahoo Finance, about every 15 minutes while each market is open"),
            ("Indian indices (Nifty, Sensex, Bank Nifty, VIX)", "idx", 0, "Yahoo Finance, Indian market hours only"),
            ("Movers and setups (stocks, crypto, indices)", "build", 720, "Daily, weekly and monthly frames rebuild three times a day; 15 min, 1 hour and 4 hour frames refresh with the live prices while each market is open"),
            ("Whole site rebuilt (rates, history, pages)", "build", 2160, "Daily")]
    body = "".join(f'<tr><td>{esc(n)}<div class="mut">{esc(src)}</div></td><td class="n"><span data-ago="{k}" data-max="{mx}">waiting for live data</span></td></tr>'
                   for n, k, mx, src in rows)
    return ('<h2>Data status</h2><table><thead><tr><th>Feed</th><th class="n">Last updated</th></tr></thead>'
            f'<tbody>{body}</tbody></table><p class="mut">If a time here is much older than expected, that feed failed on its last runs and the page is showing older values. '
            'Futures, commodities and currencies pause at weekends; Indian indices pause outside market hours.</p>')


def stale_note(markets):
    """Visible warning when any Indian index feed failed and saved values are shown."""
    bad = [x["slug"] for x in CONFIG["indian_symbols"] if f"yahoo_{x['slug']}" in STALE]
    if not bad:
        return ""
    dates = sorted({markets[b]["pts"][-1][0] for b in bad if b in markets})
    when = f" from {dates[0]}" if dates else ""
    return ('<p class="note"><strong>Index data could not be refreshed in the last build.</strong> '
            f'Showing saved values{when}. The next scheduled run tries again.</p>')


def markets_hub(markets, moods, today):
    rows = ""
    for s in CONFIG["indian_symbols"]:
        mk = markets.get(s["slug"])
        if not mk:
            continue
        m = index_metrics(mk["pts"])
        rows += (f'<tr><td><a href="{url(s["slug"] + "-today/")}">{esc(s["name"])}</a></td>'
                 f'<td class="n">{live("i|" + s["slug"] + "|last", "idx", indian(m["last"]))}</td>'
                 f'<td class="n">{pct_html(m["pct"], "i|" + s["slug"] + "|pct")}</td>'
                 f'<td class="n">{indian(m["lo"])} - {indian(m["hi"])}</td></tr>')
    mood_html = mood_card(moods) if moods else ""
    body = f"""<h1>Indian market levels today</h1>
<p>Headline index levels, delayed and refreshed automatically during market hours, with 52-week ranges and one-year charts.</p>{stale_note(markets)}{mood_html}
<table><thead><tr><th>Index</th><th class="n">Level</th><th class="n">Day</th><th class="n">52-week range</th></tr></thead><tbody>{rows}</tbody></table>
{cta("markets", "Want to invest?")}<p class="note">{esc(DISC_MARKET)}</p>"""
    return page("Indian market levels today: Nifty 50, Sensex, Bank Nifty, India VIX",
                "Daily end-of-day levels for Nifty 50, Sensex, Bank Nifty and India VIX with charts and market mood.",
                "markets/", body, today)


def mood_summary(moods):
    rows = "".join(f'<tr><td><a href="{url(TFS[k]["slug"] + "/")}">{esc(TFS[k]["label"])}</a></td>'
                   f'<td class="n">{live("m|" + k + "|score", "n0", format(m["score"], ".0f"))}</td>'
                   f'<td>{live("m|" + k + "|label", "txt", esc(m["label"]))}</td></tr>' for k, m in moods.items())
    return ('<table><thead><tr><th>Time frame</th><th class="n">Score</th><th>Reading</th></tr></thead>'
            f'<tbody>{rows}</tbody></table>')


def mood_card(moods):
    first = moods.get("daily") or next(iter(moods.values()))
    return (f'<div class="card"><strong>India Market Mood (our own estimate)</strong>'
            f'{gauge(first["score"], "India Market Mood", "m|" + first["tf"])}'
            f'<p>{TFS[first["tf"]]["label"]}: {live("m|" + first["tf"] + "|score", "n0", format(first["score"], ".0f"))}/100, '
            f'<strong>{live("m|" + first["tf"] + "|label", "txt", esc(first["label"]))}</strong></p>'
            f'{mood_summary(moods)}</div>')


def tf_tabs(moods, cur):
    out = "".join(
        f'<a href="{url(TFS[k]["slug"] + "/")}"' +
        (' style="border-color:var(--acc);font-weight:700"' if k == cur else "") +
        f'>{esc(TFS[k]["label"])}<div class="mut">{live("m|" + k + "|score", "n0", format(m["score"], ".0f"))} &middot; '
        f'{live("m|" + k + "|label", "txt", esc(m["label"]))}</div></a>'
        for k, m in moods.items())
    return f'<div class="grid">{out}</div>'


def mood_page(moods, tf, today):
    mood, p = moods[tf], TFS[tf]
    rows = "".join(f'<tr><td>{esc(k)}</td><td class="n">{v:.0f}</td></tr>' for k, v in mood["comps"].items())
    pts = mood["hist"]
    date_note = (f"Latest {p['unit']}: {mood['date']} IST. Intraday scores hold their last value outside market hours "
                 "(9:15 to 15:30 IST, Monday to Friday)." if p.get("intraday") else
                 f"Based on the close of {mood['date']}." if tf == "daily" else
                 f"Latest {p['unit']} bar: {mood['date']}, including the current {p['unit']} to date.")
    faq = [("What is the India Market Mood?",
            "A 0 to 100 score computed by this site from Nifty 50 momentum, price strength, short-term return and India VIX. Low readings mean fear, high readings mean greed."),
           ("What is the difference between the time frames?",
            "They use the same four ingredients measured on different bars, from 15-minute bars up to monthly bars. Shorter frames react faster and are noisier; longer frames smooth out noise and show the wider backdrop. They can disagree, for example a fearful hourly reading inside a greedy monthly trend. The 15-minute and hourly scores update only during market hours."),
           ("Is this the Tickertape Market Mood Index (MMI)?",
            "No. MMI is Tickertape's own index, built from six inputs including FII activity, market breadth and gold demand. Our score is a separate, simpler estimate and will differ."),
           ("Should I trade on this score?", "No. It is an informational indicator, not investment advice.")]
    lv_score = live("m|" + tf + "|score", "n0", format(mood["score"], ".0f"))
    lv_label = live("m|" + tf + "|label", "txt", esc(mood["label"]))
    body = f"""<h1>India Market Mood today: {esc(p['label'])} view</h1>
{tf_tabs(moods, tf)}
<div class="card">{gauge(mood['score'], 'India Market Mood', 'm|' + tf)}
<p class="big">{lv_score} / 100 &middot; {lv_label}</p>
<div class="mut">{esc(date_note)} Refreshes automatically during market hours. Our own estimate, not the Tickertape MMI.</div></div>
<p>{esc(p['blurb'])}</p>
<h2>Last {len(pts)} {esc(p['unit'])}s</h2><div class="card">{line_chart(pts, "India Market Mood " + p['label'], lambda v: f"{v:.0f}")}</div>
<h2>What goes into the {esc(p['label'].lower())} score</h2>
<table><thead><tr><th>Component</th><th class="n">Score (0-100)</th></tr></thead><tbody>{rows}</tbody></table>
<p>The score is the equal-weighted average of the components. Zones: below 20 Extreme Fear, 20-40 Fear, 40-60 Neutral, 60-80 Greed, above 80 Extreme Greed.
Inputs not used here: FII flows, market breadth and gold, which need data we cannot republish.</p>
<h2>All time frames</h2>{mood_summary(moods)}
<p>For Tickertape's official index, see <a rel="nofollow noopener" target="_blank" href="https://www.tickertape.in/market-mood-index">Tickertape Market Mood Index</a>.</p>
{cta("markets", "Want to invest?")}<p class="note">{esc(DISC_MARKET)}</p>{faq_html(faq)}"""
    return page(f"India Market Mood today, {p['label']} view: {mood['label']} ({mood['score']:.0f}/100)",
                f"{p['label']} India Market Mood score {mood['score']:.0f}/100 ({mood['label']}), computed from Nifty 50 and India VIX {p['unit']} data.",
                p["slug"] + "/", body, today, faq_ld(faq))


# ================================================================ global market pages
def g_metrics(slug):
    return index_metrics([[d, v] for d, v in G["daily"][slug]])


def g_by_group():
    out = {}
    for a in G["assets"]:
        out.setdefault(a["group"], []).append(a)
    return [(g, out[g]) for g in GROUP_ORDER if g in out] + [(g, v) for g, v in out.items() if g not in GROUP_ORDER]


def g_mood_cells(a, tf="daily"):
    m = G["moods"].get(a["slug"], {}).get(tf)
    if not m:
        return '<td class="n">-</td><td class="rd"></td>'
    k = f"q|{a['slug']}|{tf}"
    return (f'<td class="n">{live(k + "|score", "n0", format(m["score"], ".0f"))}</td>'
            f'<td class="rd">{live(k + "|label", "txt", esc(m["label"]))}</td>')


def g_row(a, with_unit=False):
    m = g_metrics(a["slug"])
    k = f"g|{a['slug']}"
    unit = f'<div class="mut">{esc(a["unit"])}</div>' if with_unit else ""
    return (f'<tr><td><a href="{url(a["slug"] + "-today/")}">{esc(a["name"])}</a>{unit}</td>'
            f'<td class="n">{live(k + "|last", lf(a, "num"), gp(a, m["last"]))}</td>'
            f'<td class="n">{pct_html(m["pct"], k + "|pct")}</td>{g_mood_cells(a)}</tr>')


G_HEAD = '<thead><tr><th>Market</th><th class="n">Price</th><th class="n">Day</th><th class="n">Mood</th><th class="rd">Reading</th></tr></thead>'


def g_gauge(a, score, key):
    if a["kind"] in TREND_KINDS:
        return gauge(score, mood_name(a), key, "Very weak", "Very strong")
    return gauge(score, mood_name(a), key)


def global_hub(today):
    sections = ""
    for g, items in g_by_group():
        rows = "".join(g_row(a, True) for a in items)
        sections += f'<h2>{esc(g)}</h2><table>{G_HEAD}<tbody>{rows}</tbody></table>'
    body = f"""<h1>Global markets today: US futures, gold, silver, Brent crude</h1>
<p>Live prices (delayed) and our own market mood scores for US index futures, gold, silver, oil, Bitcoin, Ethereum and major world indices.
Prices refresh about every 15 minutes while each market is open. Open any market for its live chart and mood on hourly, daily, weekly and monthly views (crypto keeps updating on weekends).</p>
{sections}
<p class="mut">Mood scores are this site's own 0 to 100 estimate (price momentum, position in range, short-term return and volatility). Gold, silver, oil, gas and copper are scored as fear and greed like other markets; only currencies show trend strength (Very Weak to Very Strong).</p>
{cta("markets", "Want to invest?")}<p class="note">{esc(DISC_FUT)}</p><p class="note">{esc(DISC_MARKET)}</p>"""
    return page("Global markets today: US futures, gold, silver, Brent crude, Bitcoin and world indices",
                "Delayed live prices and market mood scores for S&P 500 and Nasdaq futures, gold, silver, Brent and WTI crude, Bitcoin, Ethereum, FTSE, DAX, Nikkei and Hang Seng.",
                "global-markets/", body, today)


def g_frames_table(a):
    rows = ""
    for tf in frames_for(a):
        m = G["moods"][a["slug"]].get(tf)
        if m:
            k = f"q|{a['slug']}|{tf}"
            rows += (f'<tr><td>{esc(GTFS[tf]["label"])}</td><td class="n">{live(k + "|score", "n0", format(m["score"], ".0f"))}</td>'
                     f'<td>{live(k + "|label", "txt", esc(m["label"]))}</td></tr>')
    return ('<table><thead><tr><th>Time frame</th><th class="n">Score</th><th>Reading</th></tr></thead>'
            f'<tbody>{rows}</tbody></table>')


def asset_page(a, today):
    slug, name = a["slug"], a["name"]
    m = g_metrics(slug)
    moods = G["moods"].get(slug, {})
    k = f"g|{slug}"
    mn = mood_name(a)
    trend = ""
    if "ma50" in m:
        trend += f'<li>The latest price is {"above" if m["last"] >= m["ma50"] else "below"} its 50-day average of {gp(a, m["ma50"])}.</li>'
    if "ma200" in m:
        trend += f'<li>It is {"above" if m["last"] >= m["ma200"] else "below"} its 200-day average of {gp(a, m["ma200"])}.</li>'
    if "ret1m" in m:
        trend += f'<li>One-month change: {m["ret1m"]:+.2f}%. One-year change: {m["ret1y"]:+.2f}%.</li>'
    mood_html = ""
    d = moods.get("daily")
    if d:
        rows = "".join(f'<tr><td>{esc(c)}</td><td class="n">{v:.0f}</td></tr>' for c, v in d["comps"].items())
        meaning = ("Low readings mean weak trend, high readings strong trend." if a["kind"] in TREND_KINDS
                   else "Low readings mean fear, high readings mean greed.")
        mood_html = f"""<h2>{esc(name)} {esc(mn)} (our own estimate)</h2>
<div class="card">{g_gauge(a, d['score'], 'q|' + slug + '|daily')}
<p class="big">{live('q|' + slug + '|daily|score', 'n0', format(d['score'], '.0f'))} / 100 &middot; {live('q|' + slug + '|daily|label', 'txt', esc(d['label']))}</p>
<div class="mut">Daily view as of {esc(d['date'])}. {esc(meaning)}</div></div>
<h3>All time frames</h3>{g_frames_table(a)}
<h3>What goes into the daily score</h3>
<table><thead><tr><th>Component</th><th class="n">Score (0-100)</th></tr></thead><tbody>{rows}</tbody></table>
<p>The score is the equal-weighted average of these components. Zones: below 20, 20-40, 40-60, 60-80, above 80. Moves are measured relative to the asset's own volatility so the same method works across markets. It is not an official index.</p>"""
    faq = [(f"What is the {name} price today?",
            f"The latest {name} price recorded for {m['date']} is {gp(a, m['last'])} ({a['unit']}), {m['pct']:+.2f}% from the previous day. The page refreshes about every 15 minutes while the market is open."),
           (f"What is the {name} {mn.lower()}?",
            f"A 0 to 100 score computed by this site from price momentum, position in its range, short-term return and volatility. It is our own estimate and not an official index."),
           (f"Is this live {name} data?", "It is delayed and comes from a free public feed. Check your broker or the exchange for real-time prices.")]
    body = f"""<h1>{esc(name)} today: price, live chart and {esc(mn.lower())}</h1>
<div class="card"><div class="mut">{esc(a['group'])} &middot; {esc(a['unit'])}. Delayed. <span data-asof="g|{slug}">Daily close {esc(m['date'])}</span></div>
<div class="big">{live(k + '|last', lf(a, 'num'), gp(a, m['last']))}</div>
<p>{pct_html(m['pct'], k + '|pct')} ({live(k + '|chg', lf(a, 'chg'), gp(a, m['chg'], True))}) vs previous day</p>
<div class="mut">52-week range: {gp(a, m['lo'])} to {gp(a, m['hi'])}</div></div>
{live_chart('s|' + slug, 'Latest session (live)', a.get('dp', 2))}
{mood_html}
<h2>{esc(name)} 1-year chart</h2><div class="card">{line_chart([(dd, v) for dd, v in G['daily'][slug][-250:]], f"{name} last year", lambda v: gp(a, v))}</div>
<h2>Trend</h2><ul>{trend}</ul>
{cta("markets", "Want to invest?")}<p class="note">{esc(DISC_FUT)}</p>{faq_html(faq)}
<p><a href="{url('global-markets/')}">All global markets</a></p>"""
    return page(f"{name} today: live price, chart and {mn.lower()}",
                f"{name} price {gp(a, m['last'])} ({m['pct']:+.2f}%). Live chart, 1-year chart and our {mn.lower()} score on hourly, daily, weekly and monthly views.",
                f"{slug}-today/", body, today, faq_ld(faq))


def global_mood_block(coin_id):
    """Mood card for crypto pages when the coin is a tracked global asset, else ''."""
    for a in G["assets"]:
        if a.get("coin_id") == coin_id and G["moods"].get(a["slug"], {}).get("daily"):
            d = G["moods"][a["slug"]]["daily"]
            return (f'<div class="card"><strong>{esc(a["name"])} market mood (our own estimate)</strong>'
                    f'{gauge(d["score"], mood_name(a), "q|" + a["slug"] + "|daily")}'
                    f'<p>Daily: {live("q|" + a["slug"] + "|daily|score", "n0", format(d["score"], ".0f"))}/100, '
                    f'<strong>{live("q|" + a["slug"] + "|daily|label", "txt", esc(d["label"]))}</strong>. '
                    f'<a href="{url(a["slug"] + "-today/")}">Live chart and all time frames</a></p></div>')
    return ""


def home_global():
    items = [a for a in G["assets"] if a.get("home")]
    if not items:
        return ""
    rows = "".join(g_row(a) for a in items)
    return (f'<h2 id="global">Global markets</h2><table>{G_HEAD}<tbody>{rows}</tbody></table>'
            f'<p><a href="{url("global-markets/")}">All global markets, live charts and moods</a></p>')


# ================================================================ crypto pages
def coin_slug(c):
    return c["id"].split("-", 1)[-1] + "-price-in-inr"


def crypto_hub(coins, fng, usd_inr, today):
    rows = ""
    for c in coins:
        k = "c|" + c["id"]
        inr = live(k + "|inr", "inr", f'&#8377;{fmt_inr(c["usd"] * usd_inr)}') if usd_inr else ""
        rows += (f'<tr><td>{c["rank"]}</td><td><a href="{url(coin_slug(c) + "/")}">{esc(c["name"])}</a> '
                 f'<span class="mut">{esc(c["symbol"])}</span></td>'
                 f'<td class="n">{live(k + "|usd", "usd", "$" + fmt_usd(c["usd"]))}</td>'
                 f'<td class="n">{inr}</td><td class="n">{pct_html(c["ch24"], k + "|ch24")}</td>'
                 f'<td class="n">{pct_html(c["ch7d"], k + "|ch7d")}</td></tr>')
    f = ""
    if fng:
        cur = fng[-1]
        f = (f'<div class="card"><strong>Crypto Fear &amp; Greed Index</strong>{gauge(cur["v"], "Crypto Fear and Greed")}'
             f'<p>{cur["v"]} / 100: <strong>{esc(cur["c"])}</strong>. <a href="{url("crypto-fear-greed-index/")}">History</a>. '
             'Source: <a rel="nofollow noopener" target="_blank" href="https://alternative.me/crypto/fear-and-greed-index/">alternative.me</a></p></div>')
    gm = "".join(global_mood_block(c["id"]) for c in coins)
    body = f"""<h1>Crypto prices today in USD and INR</h1>{f}{gm}
<div class="mbw"><table><thead><tr><th>#</th><th>Coin</th><th class="n">USD</th><th class="n">INR</th><th class="n">24h</th><th class="n">7d</th></tr></thead><tbody>{rows}</tbody></table></div>
<p class="mut">Prices from CoinPaprika, refreshed about every 15 minutes. INR = USD price x the day's USD/INR reference rate.</p>
{cta("crypto", "Buying crypto in India?")}<p class="note">{esc(DISC_MARKET)}</p>"""
    return page("Crypto prices today in INR and USD: Bitcoin, Ethereum and more",
                "Daily crypto prices in USD and Indian rupees with 24-hour and 7-day change, plus the Fear & Greed index.",
                "crypto/", body, today)


def coin_page(c, usd_inr, fng, today):
    inr = c["usd"] * usd_inr if usd_inr else None
    faq = [(f"What is the {c['name']} price in India today?",
            (f"{c['name']} ({c['symbol']}) is about {fmt_inr(inr)} INR (${fmt_usd(c['usd'])}) as of {today}." if inr else
             f"{c['name']} is about ${fmt_usd(c['usd'])} as of {today}.")),
           (f"Is {c['name']} legal in India?",
            "Crypto is not banned in India but is unregulated as a currency. Gains are taxed and transfers can attract TDS. Check current rules with a tax professional.")]
    f = ""
    if fng:
        f = f'<p>Overall crypto sentiment: {fng[-1]["v"]}/100 ({esc(fng[-1]["c"])}). <a href="{url("crypto-fear-greed-index/")}">See the index</a>.</p>'
    k = "c|" + c["id"]
    lv_big = (live(k + "|inr", "inr", "&#8377;" + fmt_inr(inr)) if inr
              else live(k + "|usd", "usd", "$" + fmt_usd(c["usd"])))
    lv_usd = live(k + "|usd", "usd", "$" + fmt_usd(c["usd"]))
    body = f"""<h1>{esc(c['name'])} ({esc(c['symbol'])}) price in INR today</h1>
<div class="card"><div class="mut">Rank #{c['rank']}</div>
<div class="big">{lv_big}</div>
<p>{lv_usd} &middot; 24h {pct_html(c['ch24'], k + '|ch24')} &middot; 7d {pct_html(c['ch7d'], k + '|ch7d')}</p>
<div class="mut">Updated {esc(today)}</div></div>{global_mood_block(c["id"])}{f}
{cta("crypto", "Buying crypto in India?")}<p class="note">{esc(DISC_MARKET)}</p>{faq_html(faq)}
<p><a href="{url('crypto/')}">All crypto prices</a></p>"""
    return page(f"{c['name']} price in INR today ({c['symbol']}): live rupee and USD price",
                f"{c['name']} is about {'Rs ' + fmt_inr(inr) if inr else '$' + fmt_usd(c['usd'])} today. 24h and 7-day change, plus market sentiment.",
                coin_slug(c) + "/", body, today, faq_ld(faq))


def fng_page(fng, today):
    cur = fng[-1]
    pts = [(r["d"], r["v"]) for r in fng]
    faq = [("What is the Crypto Fear & Greed Index?",
            "A 0 to 100 score of overall crypto market sentiment published by alternative.me. Low means fear, high means greed."),
           ("Should I trade on this index?", "No. It is an informational sentiment indicator, not investment advice.")]
    body = f"""<h1>Crypto Fear &amp; Greed Index today: {esc(cur['c'])} ({cur['v']})</h1>
<div class="card">{gauge(cur['v'], 'Crypto Fear and Greed')}<p class="big">{cur['v']} / 100 &middot; {esc(cur['c'])}</p>
<div class="mut">Data for {esc(cur['d'])}. Source: <a rel="nofollow noopener" target="_blank" href="https://alternative.me/crypto/fear-and-greed-index/">alternative.me</a></div></div>
<h2>Last {len(pts)} days</h2><div class="card">{line_chart(pts, "Crypto Fear and Greed", lambda v: f"{v:.0f}")}</div>
{cta("crypto", "Buying crypto in India?")}<p class="note">{esc(DISC_MARKET)}</p>{faq_html(faq)}"""
    return page(f"Crypto Fear & Greed Index today: {cur['c']} ({cur['v']}/100)",
                f"Crypto Fear and Greed Index is {cur['v']} ({cur['c']}). 30-day history, data from alternative.me.",
                "crypto-fear-greed-index/", body, today, faq_ld(faq))


def zone_bg(score):
    return f"hsla({round(clip(score) * 1.2)},65%,45%,.28)"


MB_COLS = [("15min", "15m"), ("hourly", "1H"), ("daily", "1D"), ("weekly", "1W"), ("monthly", "1M")]


def mood_board(moods, fng):
    """One table: every market's mood on every time frame, colour-coded and live. Shown first on the home page.
    Every configured market gets a row; one whose data feed failed shows dashes and is named under the table."""
    def cell(key, m):
        if not m:
            return '<td class="n mut">-</td>'
        return (f'<td class="zc" style="background:{zone_bg(m["score"])}" data-l="{esc(key + "|score")}" data-f="n0">'
                f'{m["score"]:.0f}</td>')

    def row(href, name, frames, label_key, dm):
        cells = "".join(cell(frames[tf][0], frames[tf][1]) if tf in frames else '<td class="n mut">-</td>' for tf, _ in MB_COLS)
        lab = live(label_key + "|label", "txt", esc(dm["label"])) if dm else '<span class="mut">no data</span>'
        nm = f'<a href="{href}">{esc(name)}</a>' if href else esc(name)
        return f'<tr><td>{nm}</td>{cells}<td class="rd">{lab}</td></tr>'

    def fng_row():
        if not fng:
            return ""
        cur = fng[-1]
        return (f'<tr><td><a href="{url("crypto-fear-greed-index/")}">Crypto Fear &amp; Greed (alternative.me)</a></td>'
                '<td class="n mut">-</td><td class="n mut">-</td>'
                f'<td class="zc" style="background:{zone_bg(cur["v"])}">{cur["v"]}</td>'
                '<td class="n mut">-</td><td class="n mut">-</td>'
                f'<td class="rd">{esc(cur["c"])}</td></tr>')

    out, missing = "", []
    if moods:
        fr = {tf: (f"m|{tf}", m) for tf, m in moods.items()}
        out += row(url(TFS["daily"]["slug"] + "/"), "India (Nifty 50)", fr, "m|daily", moods.get("daily"))
    assets = global_assets() if global_on() else []
    groups = BOARD_ORDER + [g for g in dict.fromkeys(a["group"] for a in assets) if g not in BOARD_ORDER]
    for g in groups:
        for a in [x for x in assets if x["group"] == g]:
            mm = G["moods"].get(a["slug"], {})
            fr = {tf: (f"q|{a['slug']}|{tf}", m) for tf, m in mm.items()}
            if not mm.get("daily"):
                missing.append(a["name"])
            out += row(url(a["slug"] + "-today/") if mm.get("daily") else "", a["name"], fr, f"q|{a['slug']}|daily", mm.get("daily"))
        if g == "Crypto":
            out += fng_row()
    if "Crypto" not in groups:
        out += fng_row()
    if not out:
        return ""
    heads = "".join(f'<th class="n">{h}</th>' for _, h in MB_COLS)
    warn = (f'<p class="note">No data in the last build for: {esc(", ".join(missing))}. The data feed failed or blocked the request; '
            'the next scheduled run tries again.</p>') if missing else ""
    return ('<h2>All time frames at a glance</h2><div class="mbw"><table class="mb"><thead><tr><th>Market</th>' + heads +
            f'<th class="rd">Daily reading</th></tr></thead><tbody>{out}</tbody></table></div>{warn}'
            '<p class="mut">Scores run 0 to 100 and update live: below 40 is fear (or weak trend), above 60 is greed (or strong trend). '
            'Columns are 15-minute, hourly, daily, weekly and monthly views. Crypto updates around the clock; other markets update while they are open '
            'and hold their last value when closed. A dash means that view is not available. Our own estimate, not advice; '
            'currencies show trend strength, not fear or greed.</p>')


MF_NOTE = {"15min": "Built from 15-minute bars. The fastest to change; markets that are closed hold their last reading.",
           "hourly": "Built from hourly bars: the mood over the last day or two.",
           "daily": "Built from daily closes: the mood over the last few weeks.",
           "weekly": "Built from weekly bars: the mood over the last few months.",
           "monthly": "Built from monthly bars: the long-term mood."}


def spark(vals, score):
    vals = vals[-60:]
    if len(vals) < 2:
        return ""
    W, H = 120, 34
    pts = " ".join(f"{i * W / (len(vals) - 1):.1f},{H - 2 - clip(v) / 100 * (H - 4):.1f}" for i, v in enumerate(vals))
    col = f"hsl({round(clip(score) * 1.2)},65%,40%)"
    return (f'<svg class="sp" viewBox="0 0 {W} {H}" preserveAspectRatio="none" aria-hidden="true">'
            f'<line x1="0" x2="{W}" y1="{H / 2}" y2="{H / 2}" stroke="currentColor" stroke-opacity=".2"/>'
            f'<polyline fill="none" stroke="{col}" stroke-width="2" vector-effect="non-scaling-stroke" points="{pts}"/></svg>')


def mood_card_tile(name, href, key, m, kind="mood", grp=""):
    if not m:
        return f'<div class="mc off"><div class="mn">{esc(name)}</div><div class="mut">No data</div></div>'
    sc = m["score"]
    lv = (lambda suffix, f, txt: live(key + suffix, f, txt)) if key else (lambda suffix, f, txt: txt)
    zc = f' data-zc="{esc(key)}"' if key else ""
    bar = f' data-bar="{esc(key)}"' if key else ""
    hist = [h[1] for h in m.get("hist", [])]
    return (f'<a class="mc" href="{href}"{zc} data-kind="{kind}" data-g="{esc(grp)}" style="background:{zone_bg(sc)}"><div class="mn">{esc(name)}</div>'
            f'<div class="ms"><span class="mv">{lv("|score", "n0", format(sc, ".0f"))}</span>'
            f'<span class="ml">{lv("|label", "txt", esc(m["label"]))}</span></div>'
            f'<div class="mbar"><i class="mk"{bar} style="left:{clip(sc):.0f}%"></i></div>{spark(hist, sc)}</a>')


GSUM_NOTE = ('<p class="mut">Every market, commodity, currency, coin and Indian and US stock is scored from its own price history. Gold, silver, oil, gas and copper are scored like any other market (greed when buyers are in control, fear when sellers are) and are part of the overall index. '
             'Currencies show trend strength instead: extreme greed means a very strong uptrend, extreme fear a very weak one, and they are not part of the overall index. The "Crypto Fear &amp; Greed" line is a separate published index (alternative.me), so it can differ from the coin scores. '
             'A stock whose market has closed keeps its last session reading, marked (market closed). Scores are stretched so that extreme greed and extreme fear mark roughly the top and bottom 5% of readings. Our own estimates, not advice.</p>')


def gsum_html(ents):
    """Overall index plus extreme greed / extreme fear lists for one time frame.
    ents = (name, href, group, kind, score); kind 'trend' (gold, oil, currencies) is left out: it measures trend, not fear or greed."""
    es = [(e[0], e[1], e[2], e[3], float(round(e[4]))) for e in ents]   # judge the score as shown (whole numbers)
    mood = [e[4] for e in es if e[3] == "mood"]
    avg = sum(mood) / len(mood) if mood else None

    def li(e):
        return (f'<li><a href="{esc(e[1])}"><span class="gn">{esc(e[0])}</span> <span class="gg">{esc(e[2])}</span></a>'
                f'<b>{e[4]:.0f}</b></li>')

    def lst(items, none):
        if not items:
            return f'<p class="mut">{none}</p>'
        return "<ul>" + "".join(li(e) for e in items) + "</ul>"

    g_ex = sorted([e for e in es if e[4] >= 80], key=lambda e: -e[4])
    g_lean = sorted([e for e in es if 60 <= e[4] < 80], key=lambda e: -e[4])
    f_ex = sorted([e for e in es if e[4] < 20], key=lambda e: e[4])
    f_lean = sorted([e for e in es if 20 <= e[4] < 40], key=lambda e: e[4])
    top = ""
    if avg is not None:
        top = (f'<div class="gx"><div class="gxh">Global Market Mood <span class="gxs">{avg:.0f} &middot; {esc(mood_label(avg))}</span> <a href="#mood-details" class="mdl">Details of Global Market Mood for different segments</a></div>'
               f'<div class="mbar"><i class="mk" style="left:{clip(avg):.0f}%"></i></div>'
               f'<div class="mut">Average of {len(mood)} markets (India, US futures, world indices, commodities, crypto). Our own estimate.</div></div>')
    return (top + '<div class="gcols">'
            '<div class="gcol gg1"><h3>Extreme greed <span class="mut">(80+)</span></h3>' + lst(g_ex, "No market is in extreme greed on this time frame.") +
'</div>'
            '<div class="gcol gf1"><h3>Extreme fear <span class="mut">(below 20)</span></h3>' + lst(f_ex, "No market is in extreme fear on this time frame.") +
            '</div></div>' + GSUM_NOTE)


GSUM_JS = r"""(function(){
function E(s){return String(s).replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
function lab(s){return s<20?'Extreme Fear':s<40?'Fear':s<60?'Neutral':s<80?'Greed':'Extreme Greed';}
function li(e){return '<li><a href="'+E(e.h)+'"><span class="gn">'+E(e.n)+'</span> <span class="gg">'+E(e.g)+'</span></a><b>'+Math.round(e.s)+'</b></li>';}
function ls(a,no){return a.length?'<ul>'+a.map(li).join('')+'</ul>':'<p class="mut">'+no+'</p>';}
var CM=null,NOTE=__NOTE__;
var MDO=false;
function mdl(){return '<a href="#mood-details" class="mdl" aria-expanded="'+(MDO?'true':'false')+'">'+(MDO?'Hide details of':'Details of')+' Global Market Mood for different segments</a>';}
function mdset(){document.querySelectorAll('.mdet').forEach(function(d){d.hidden=!MDO;});}
document.addEventListener('click',function(ev){var a=ev.target.closest&&ev.target.closest('.mdl');if(!a)return;ev.preventDefault();MDO=!MDO;mdset();all();if(MDO){var d=document.querySelector('.mdet');if(d&&d.scrollIntoView)d.scrollIntoView({behavior:'smooth',block:'start'});}});
if(location.hash==='#mood-details'){MDO=true;}
var SEG='all',CHIPS=[['all','All'],['India','India'],['FO','India F&O'],['US','US'],['Crypto','Crypto'],['Global','Global']];
function sg(g){return /India/.test(g)?'India':/^US/.test(g)?'US':/Crypto/.test(g)?'Crypto':'Global';}
function inseg(e){return SEG==='all'||(SEG==='FO'?e.fo:e.sg===SEG);}
function up(pane){
 var box=pane.querySelector('.gsum');if(!box)return;var es=[];
 var closedIn=CM&&CM.open&&CM.open.India===false;
 pane.querySelectorAll('a.mc[data-kind]').forEach(function(c){var k=c.getAttribute('data-kind');
  var v=parseFloat((c.querySelector('.mv')||{}).textContent);if(v!==v)return;var g=c.getAttribute('data-g')||'',s=sg(g);
  es.push({n:c.querySelector('.mn').textContent,h:c.getAttribute('href'),g:g+(s==='India'&&closedIn?' (market closed)':''),s:Math.round(v),k:k,sg:s,fo:false});});
 var fresh=CM&&CM.t&&(Date.now()/1000-CM.t)<2700,cn=0,hid=0;
 ((CM&&CM[pane.getAttribute('data-tf')])||[]).forEach(function(r){var seg=r[5],open=!(CM.open&&CM.open[seg]===false);
  if(open&&seg!=='Crypto'&&!fresh){hid++;return;}
  cn++;es.push({n:r[0],h:r[1],g:r[2]+(open?'':' (market closed)'),s:Math.round(r[4]),k:r[3],sg:seg,fo:/F&O/.test(r[2])});});
 var tm=CM&&CM.t?new Date(CM.t*1000).toLocaleTimeString('en-GB',{timeZone:'Asia/Kolkata',hour:'2-digit',minute:'2-digit'})+' IST':'';
 var more=cn?' ('+cn+' stocks and coins checked, last update '+tm+')':'';
 if(CM&&hid)more+=' Stock scores for open markets are more than 45 minutes old, so they stay hidden until the next live refresh.';
 var vis=es.filter(inseg);
 var m=vis.filter(function(e){return e.k==='mood';}),a=m.length?m.reduce(function(x,e){return x+e.s;},0)/m.length:null;
 var d=function(x,y){return y.s-x.s;},u=function(x,y){return x.s-y.s;};
 var chips='<div class="chips gch">'+CHIPS.map(function(c){return '<button type="button" data-s="'+c[0]+'"'+(c[0]===SEG?' class="on"':'')+'>'+c[1]+'</button>';}).join('')+'</div>';
 var top=a===null?'':'<div class="gx"><div class="gxh">'+(SEG==='all'?'Global Market Mood':'Market mood: '+E(CHIPS.filter(function(c){return c[0]===SEG;})[0][1]))+' <span class="gxs">'+Math.round(a)+' &middot; '+lab(a)+'</span> '+mdl()+'</div><div class="mbar"><i class="mk" style="left:'+Math.max(0,Math.min(100,a)).toFixed(0)+'%"></i></div><div class="mut">Average of '+m.length+' markets'+(SEG==='all'?' (India, US futures, world indices, commodities, crypto)':' in this segment')+'. Our own estimate.</div></div>';
 box.innerHTML=chips+top+'<div class="gcols"><div class="gcol gg1"><h3>Extreme greed <span class="mut">(80+)</span></h3>'+ls(vis.filter(function(e){return e.s>=80;}).sort(d),'No market is in extreme greed here.'+more)+'</div><div class="gcol gf1"><h3>Extreme fear <span class="mut">(below 20)</span></h3>'+ls(vis.filter(function(e){return e.s<20;}).sort(u),'No market is in extreme fear here.'+more)+'</div></div>'+NOTE;
}
mdset();
document.addEventListener('click',function(ev){var b=ev.target.closest&&ev.target.closest('.gch button');if(!b)return;SEG=b.getAttribute('data-s');all();});
function all(){document.querySelectorAll('.mf').forEach(up);}
function ld(){fetch('__CM__?v='+Math.floor(Date.now()/60000),{cache:'no-store'}).then(function(r){return r.ok?r.json():null;}).then(function(d){if(d){CM=d;all();}}).catch(function(){});}
ld();setInterval(function(){if(!document.hidden)ld();},60000);
document.querySelectorAll('.mf').forEach(function(p){
 var g=p.querySelector('.mgrid'),t=null;if(!g||!window.MutationObserver)return;
 new MutationObserver(function(){clearTimeout(t);t=setTimeout(function(){up(p);},400);}).observe(g,{subtree:true,childList:true,characterData:true});
});
})();"""


def gsum_js():
    return GSUM_JS.replace("__NOTE__", json.dumps(GSUM_NOTE)).replace("__CM__", url("movers/coinmood.json"))


def mood_hero(moods, fng):
    """Time-frame tabs, then a colour-coded card (score, gauge bar, trend graph) for every market. Shown first on the home page."""
    groups = []   # (title, [(name, href, key template or None, {tf: mood})])
    if moods:
        groups.append(("India", [("India (Nifty 50)", url(TFS["daily"]["slug"] + "/"), "m|{tf}", moods, "mood")]))
    assets = global_assets() if global_on() else []
    titles = BOARD_ORDER + [g for g in dict.fromkeys(a["group"] for a in assets) if g not in BOARD_ORDER]
    for g in titles:
        items = []
        for a in [x for x in assets if x["group"] == g]:
            mm = G["moods"].get(a["slug"], {})
            items.append((a["name"], url(a["slug"] + "-today/") if mm else "", "q|" + a["slug"] + "|{tf}", mm,
                          "trend" if a["kind"] in TREND_KINDS else "mood"))
        if g == "Crypto" and fng:
            cur = fng[-1]
            items.append(("Crypto Fear & Greed (alternative.me)", url("crypto-fear-greed-index/"), None,
                          {"daily": {"score": cur["v"], "label": cur["c"], "hist": [(r["d"], r["v"]) for r in fng]}}, "fng"))
        if items:
            groups.append((g, items))
    if not groups:
        return ""
    tabs = "".join(f'<button type="button" class="mtab" data-tf="{tf}" role="tab" aria-selected="{"true" if tf == "daily" else "false"}">{lab}</button>'
                   for tf, lab in MB_COLS)
    panes = ""
    for tf, lab in MB_COLS:
        cards, ents = "", []
        for title, items in groups:
            cards += f'<h3 class="mgh">{esc(title)}</h3>'
            for name, href, kt, mm, kind in items:
                if kt is None and tf not in mm:
                    continue
                if mm.get(tf):
                    ents.append((name, href or url(""), title, kind, mm[tf]["score"]))
                cards += mood_card_tile(name, href or url(""), kt.replace("{tf}", tf) if kt else None, mm.get(tf), kind, title)
        ents += [(e[0], e[1], e[2] + ("" if mood_open(e[5]) else " (market closed)"), e[3], e[4]) for e in coin_moods(tf)]
        panes += (f'<div class="mf" data-tf="{tf}"{"" if tf == "daily" else " hidden"}>'
                  f'<div class="gsum">{gsum_html(ents)}</div>'
                  f'<div class="mdet" id="{"mood-details" if tf == "daily" else "mood-details-" + tf}" hidden><p class="mut">{esc(MF_NOTE[tf])}</p><div class="mgrid">{cards}</div></div></div>')
    js = ("<script>(function(){var t=document.querySelectorAll('.mtab'),p=document.querySelectorAll('.mf');"
          "function show(k){t.forEach(function(b){b.setAttribute('aria-selected',b.getAttribute('data-tf')===k?'true':'false');});"
          "p.forEach(function(x){x.hidden=x.getAttribute('data-tf')!==k;});try{localStorage.setItem('mf',k);}catch(e){}}"
          "t.forEach(function(b){b.addEventListener('click',function(){show(b.getAttribute('data-tf'));});});"
          "var k='daily';try{k=localStorage.getItem('mf')||k;}catch(e){}"
          "if(!document.querySelector('.mf[data-tf=\"'+k+'\"]'))k='daily';if(k!=='daily')show(k);})();</script>")
    return (f'<div class="mtabs" role="tablist" aria-label="Time frame">{tabs}</div>{panes}{js}<script>{gsum_js()}</script>{learn_box(("book",), True, "Learn more: books for this market mood")}'
            '<p class="mut">Score 0 to 100. Red is fear or weak, green is greed or strong. The line graph shows the recent history of the score. '
            'Scores update live; the Fear and Greed card is a separate published index. Our own estimate, not advice; '
            'currencies show trend strength, not fear or greed.</p>')



# ================================================================ "Learn more" box (books by mood, courses) with affiliate links
def _az(q):
    return "https://www.amazon.in/s?k=" + urllib.parse.quote_plus(q)


LEARN_DEFAULT = [
    {"t": "book", "m": "fear", "title": "Trading in the Zone", "by": "Mark Douglas", "note": "Staying calm and consistent when the market turns", "url": _az("Trading in the Zone Mark Douglas")},
    {"t": "book", "m": "fear", "title": "Market Wizards", "by": "Jack D. Schwager", "note": "How top traders manage risk and losses", "url": _az("Market Wizards Jack Schwager")},
    {"t": "book", "m": "fear", "title": "The Psychology of Money", "by": "Morgan Housel", "note": "Why behaviour matters more than prediction", "url": _az("The Psychology of Money Morgan Housel")},
    {"t": "book", "m": "greed", "title": "Reminiscences of a Stock Operator", "by": "Edwin Lefevre", "note": "A classic on booms, crowds and discipline", "url": _az("Reminiscences of a Stock Operator")},
    {"t": "book", "m": "greed", "title": "Manias, Panics and Crashes", "by": "Charles Kindleberger", "note": "The history of market bubbles", "url": _az("Manias Panics and Crashes Kindleberger")},
    {"t": "book", "m": "greed", "title": "A Random Walk Down Wall Street", "by": "Burton Malkiel", "note": "A sober look at hype and returns", "url": _az("A Random Walk Down Wall Street")},
    {"t": "book", "m": "any", "title": "Common Stocks and Uncommon Profits", "by": "Philip Fisher", "note": "Judging businesses, not just prices", "url": _az("Common Stocks and Uncommon Profits Philip Fisher")},
    {"t": "book", "m": "any", "title": "The Intelligent Investor", "by": "Benjamin Graham", "note": "The base text on risk and margin of safety", "url": _az("The Intelligent Investor Benjamin Graham")},
    {"t": "course", "m": "any", "title": "Technical analysis for beginners", "by": "Udemy", "note": "Charts, trends and indicators", "url": "https://www.udemy.com/courses/search/?q=technical+analysis"},
    {"t": "course", "m": "any", "title": "Options trading basics", "by": "Udemy", "note": "Calls, puts and risk, useful for the F&O pages", "url": "https://www.udemy.com/courses/search/?q=options+trading+basics"},
    {"t": "course", "m": "any", "title": "Investing and personal finance", "by": "Coursera", "note": "Structured courses from universities", "url": "https://www.coursera.org/search?query=investing"},
]


def learn_items():
    lc = CONFIG.get("learn_more") or {}
    return lc.get("items") or LEARN_DEFAULT


def learn_box(kinds, dyn=False, title="Learn more"):
    """Books and courses as an affiliate box. Hidden by default; set "enabled": true under "learn_more" in config.json to show it, and edit the list there.
    Links that go through Cuelinks keep working; "cuelinks_html" in the same block is the script Cuelinks gives you, added once under the box."""
    lc = CONFIG.get("learn_more") or {}
    if lc.get("enabled") is not True:   # hidden until "learn_more": {"enabled": true} is set in config.json
        return ""
    its = [i for i in learn_items() if i.get("t") in kinds and i.get("url")]
    if not its:
        return ""
    lis = "".join(f'<li data-m="{esc(i.get("m", "any"))}"><a href="{esc(i["url"])}" target="_blank" rel="sponsored nofollow noopener"><b>{esc(i["title"])}</b></a>'
                  f'{" <span class=mut>by " + esc(i["by"]) + "</span>" if i.get("by") else ""}'
                  f'{"<div class=mut>" + esc(i["note"]) + "</div>" if i.get("note") else ""}</li>' for i in its)
    js = ""
    if dyn:
        js = ('<script>(function(){var b=document.currentScript.parentNode;function f(){var g=document.querySelector(".gsum .gxs"),v=g?parseFloat(g.textContent):NaN,'
              'w=v!==v?"any":v<40?"fear":v>=60?"greed":"any",l=b.querySelectorAll("li"),n=0;l.forEach(function(x){var m=x.getAttribute("data-m");x.hidden=!(m==="any"||m===w);if(!x.hidden)n++});'
              'if(w==="any")l.forEach(function(x){x.hidden=false});var h=b.querySelector(".lnh");if(h)h.textContent=w==="fear"?"Reading now: fear. Books on staying calm and managing risk":'
              'w==="greed"?"Reading now: greed. Books on bubbles, crowds and discipline":"Books and courses to learn the method"}f();setInterval(f,20000)})()</script>')
    return (f'<div class="learn card" style="margin:1rem 0"><h3>{esc(title)}</h3><p class="mut lnh" style="margin:.2rem 0">Books and courses to learn the method</p>'
            f'<ul style="margin:.4rem 0;padding-left:1.1rem">{lis}</ul>'
            '<p class="mut" style="font-size:.85rem">Affiliate links: we may earn a commission if you buy, at no extra cost to you. For learning only, not investment advice.</p>'
            f'{js}{lc.get("cuelinks_html", "")}</div>')

# ================================================================ home + static
# ================================================================ movers: momentum and potential, six time frames
STABLES = {"USDT", "USDC", "DAI", "TUSD", "FDUSD", "USDE", "USDS", "PYUSD", "BUSD", "USDD", "USDP", "GUSD", "USD1"}
DEFAULT_INDIA_STOCKS = [("RELIANCE", "Reliance Industries"), ("TCS", "TCS"), ("HDFCBANK", "HDFC Bank"), ("ICICIBANK", "ICICI Bank"),
    ("INFY", "Infosys"), ("BHARTIARTL", "Bharti Airtel"), ("ITC", "ITC"), ("SBIN", "State Bank of India"), ("LT", "Larsen & Toubro"),
    ("HINDUNILVR", "Hindustan Unilever"), ("KOTAKBANK", "Kotak Mahindra Bank"), ("AXISBANK", "Axis Bank"), ("BAJFINANCE", "Bajaj Finance"),
    ("MARUTI", "Maruti Suzuki"), ("SUNPHARMA", "Sun Pharma"), ("TITAN", "Titan"), ("ONGC", "ONGC"), ("NTPC", "NTPC"),
    ("POWERGRID", "Power Grid"), ("ULTRACEMCO", "UltraTech Cement"), ("ASIANPAINT", "Asian Paints"), ("WIPRO", "Wipro"),
    ("HCLTECH", "HCL Tech"), ("TATASTEEL", "Tata Steel"), ("JSWSTEEL", "JSW Steel"), ("ADANIENT", "Adani Enterprises"),
    ("ADANIPORTS", "Adani Ports"), ("COALINDIA", "Coal India"), ("M&M", "Mahindra & Mahindra"), ("BAJAJFINSV", "Bajaj Finserv"),
    ("NESTLEIND", "Nestle India"), ("TECHM", "Tech Mahindra"), ("INDUSINDBK", "IndusInd Bank"), ("GRASIM", "Grasim"),
    ("CIPLA", "Cipla"), ("DRREDDY", "Dr Reddy's"), ("EICHERMOT", "Eicher Motors"), ("HEROMOTOCO", "Hero MotoCorp"),
    ("BPCL", "BPCL"), ("HINDALCO", "Hindalco"), ("APOLLOHOSP", "Apollo Hospitals"), ("BRITANNIA", "Britannia"),
    ("TRENT", "Trent"), ("SHRIRAMFIN", "Shriram Finance"), ("BEL", "Bharat Electronics"), ("ZOMATO", "Eternal (Zomato)"),
    ("VEDL", "Vedanta"), ("IRCTC", "IRCTC"), ("HAL", "Hindustan Aeronautics"), ("PNB", "Punjab National Bank")]

# More stocks that have futures and options on NSE (the cash price of the underlying is the free signal), and index proxies.
FNO_EXTRA = [("ABB", "ABB India"), ("ABCAPITAL", "Aditya Birla Capital"), ("ALKEM", "Alkem Labs"), ("AMBUJACEM", "Ambuja Cements"),
    ("AUROPHARMA", "Aurobindo Pharma"), ("BANDHANBNK", "Bandhan Bank"), ("BANKBARODA", "Bank of Baroda"), ("BHEL", "BHEL"),
    ("BIOCON", "Biocon"), ("BOSCHLTD", "Bosch"), ("CANBK", "Canara Bank"), ("CHOLAFIN", "Cholamandalam Finance"), ("COLPAL", "Colgate-Palmolive India"),
    ("CONCOR", "Container Corp"), ("CUMMINSIND", "Cummins India"), ("DABUR", "Dabur"), ("DALBHARAT", "Dalmia Bharat"), ("DIVISLAB", "Divi's Labs"),
    ("DLF", "DLF"), ("ESCORTS", "Escorts Kubota"), ("EXIDEIND", "Exide Industries"), ("FEDERALBNK", "Federal Bank"), ("GAIL", "GAIL"),
    ("GLENMARK", "Glenmark"), ("GODREJCP", "Godrej Consumer"), ("GODREJPROP", "Godrej Properties"), ("HAVELLS", "Havells"), ("HDFCLIFE", "HDFC Life"),
    ("ICICIGI", "ICICI Lombard"), ("ICICIPRULI", "ICICI Prudential Life"), ("IDFCFIRSTB", "IDFC First Bank"), ("IGL", "Indraprastha Gas"),
    ("INDHOTEL", "Indian Hotels"), ("INDIGO", "InterGlobe Aviation (IndiGo)"), ("IOC", "Indian Oil"), ("IRFC", "IRFC"), ("JINDALSTEL", "Jindal Steel"),
    ("JUBLFOOD", "Jubilant FoodWorks"), ("LICHSGFIN", "LIC Housing Finance"), ("LUPIN", "Lupin"), ("MARICO", "Marico"), ("MFSL", "Max Financial"),
    ("MUTHOOTFIN", "Muthoot Finance"), ("NMDC", "NMDC"), ("OBEROIRLTY", "Oberoi Realty"), ("OFSS", "Oracle Financial Services"), ("PAGEIND", "Page Industries"),
    ("PERSISTENT", "Persistent Systems"), ("PETRONET", "Petronet LNG"), ("PFC", "Power Finance Corp"), ("PIDILITIND", "Pidilite"), ("PIIND", "PI Industries"),
    ("POLYCAB", "Polycab"), ("RECLTD", "REC"), ("SAIL", "SAIL"), ("SBICARD", "SBI Cards"), ("SBILIFE", "SBI Life"), ("SIEMENS", "Siemens"),
    ("SRF", "SRF"), ("TATACHEM", "Tata Chemicals"), ("TATACONSUM", "Tata Consumer"), ("TATAPOWER", "Tata Power"), ("TORNTPHARM", "Torrent Pharma"),
    ("TVSMOTOR", "TVS Motor"), ("UPL", "UPL"), ("VOLTAS", "Voltas"), ("YESBANK", "Yes Bank"), ("BAJAJ-AUTO", "Bajaj Auto"), ("ASHOKLEY", "Ashok Leyland"),
    ("BHARATFORG", "Bharat Forge"), ("MPHASIS", "Mphasis"), ("COFORGE", "Coforge"), ("LTIM", "LTIMindtree"), ("NAUKRI", "Info Edge (Naukri)"),
    ("DIXON", "Dixon Technologies"), ("ANGELONE", "Angel One"), ("TATAELXSI", "Tata Elxsi"), ("AUBANK", "AU Small Finance Bank"), ("LAURUSLABS", "Laurus Labs")]
FNO_INDEX = [("^CNXIT", "Nifty IT"), ("^CNXAUTO", "Nifty Auto"), ("^CNXPHARMA", "Nifty Pharma"), ("^CNXMETAL", "Nifty Metal"),
             ("^CNXFMCG", "Nifty FMCG"), ("^CNXENERGY", "Nifty Energy"), ("NIFTY_FIN_SERVICE.NS", "Nifty Financial Services"), ("^NSMIDCP", "Nifty Next 50")]
DEFAULT_US_STOCKS = [("AAPL", "Apple"), ("MSFT", "Microsoft"), ("NVDA", "Nvidia"), ("GOOGL", "Alphabet"), ("AMZN", "Amazon"),
    ("META", "Meta"), ("TSLA", "Tesla"), ("AVGO", "Broadcom"), ("JPM", "JPMorgan Chase"), ("V", "Visa"), ("MA", "Mastercard"),
    ("UNH", "UnitedHealth"), ("XOM", "Exxon Mobil"), ("LLY", "Eli Lilly"), ("WMT", "Walmart"), ("COST", "Costco"),
    ("NFLX", "Netflix"), ("AMD", "AMD"), ("ORCL", "Oracle"), ("ADBE", "Adobe"), ("CRM", "Salesforce"), ("BAC", "Bank of America"),
    ("KO", "Coca-Cola"), ("PEP", "PepsiCo"), ("DIS", "Disney"), ("INTC", "Intel"), ("PLTR", "Palantir"), ("COIN", "Coinbase"),
    ("MSTR", "Strategy (MicroStrategy)"), ("BA", "Boeing"), ("UBER", "Uber"), ("PYPL", "PayPal")]
YAHOO_CRYPTO = {"UNI": "UNI7083-USD", "APT": "APT21794-USD"}   # Yahoo's own ids where plain TICKER-USD returns 404


def ycy(s):
    return YAHOO_CRYPTO.get(s, s + "-USD")


DEFAULT_CRYPTO_HIST = ["XRP", "BNB", "SOL", "DOGE", "ADA", "TRX", "AVAX", "LINK", "DOT", "LTC", "BCH", "XLM", "SHIB", "UNI", "ATOM", "NEAR", "APT", "HBAR",
                       "ETC", "FIL", "AAVE", "XMR", "ALGO", "VET", "ICP", "XTZ", "SAND", "MANA", "GRT", "CRV"]
CRYPTO_ALL = []   # filled by fetch_crypto: top coins with 1h/24h/7d/30d change and 24h volume
CRYPTO_TOP = []
MV_FRAMES = [("15m", "15 min", "15-minute bars"), ("1h", "1 hour", "hourly bars"), ("4h", "4 hours", "four-hour bars built from hourly bars"),
             ("1d", "1 day", "daily bars"), ("1w", "1 week", "weekly bars"), ("1m", "1 month", "monthly bars")]
MV_INTRA = ("15m", "1h", "4h")
MV_FETCH = {"m15": ("5d", "15m", 200), "h1": ("1mo", "1h", 240), "d1": ("1y", "1d", 260), "mo": ("5y", "1mo", 70)}
MV_MIN = {"15m": (0.6, 1.3), "1h": (1.0, 1.3), "4h": (1.4, 1.3), "1d": (1.5, 1.2), "1w": (4.0, 1.2), "1m": (8.0, 0.0)}   # (min % move, min volume ratio)
MV_PP = {"1h": ("ch1h", 2.0), "1d": ("ch24", 5.0), "1w": ("ch7d", 15.0), "1m": ("ch30d", 30.0)}   # CoinPaprika change fields and the minimum move
MV_NEXT = {"15m": "next 15 minutes", "1h": "next hour", "4h": "next 4 hours", "1d": "today and next 24 hours", "1w": "next week", "1m": "next month"}
ROWS = {f: {} for f, _, _ in MV_FRAMES}   # frame -> {asset key: stats row}
MV = {"intra": "", "daily": "", "n": 0, "miss": 0}
MV_PAGE_N = 8


# ================================================================ back-test and calibration of the Potential score
BT_FETCH = {"m15": ("60d", "15m"), "h1": ("2y", "1h"), "d1": ("5y", "1d")}
BT_FRAMES = [("15m", "m15", 1), ("1h", "h1", 1), ("4h", "h1", 4), ("1d", "d1", 1), ("1w", "d1", 5)]   # frame, base, bars per step (7 for crypto weeks)
BT_GRID = [{"t": t, "pos": p, "vol": 0.25, "rsi": r, "ext": e} for t in (-0.6, 0, 0.6, 1.0) for p in (-0.8, 0, 0.8) for r in (-1.0, 0, 1.0) for e in (0, 2.0, 2.5)]
BT_THR = (0.8, 1.0, 1.4)
CAL_FILE = os.path.join(DATA, "calibration.json")


def bt_fetch(sym, base):
    if FIX:
        d = (fixture("stocks.json") or {}).get(f"{sym}|bt_{base}")
        if not d:
            raise RuntimeError("no fixture for " + sym)
    else:
        time.sleep(0.3)
        d = yahoo_get(sym, *BT_FETCH[base])
    res = d["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    n = len(res["timestamp"])
    hs, ls, vs = q.get("high") or [None] * n, q.get("low") or [None] * n, q.get("volume") or [None] * n
    c, h, l, v = [], [], [], []
    for i in range(n):
        x = q["close"][i]
        if x is None:
            continue
        c.append(x); h.append(hs[i] if hs[i] is not None else x); l.append(ls[i] if ls[i] is not None else x); v.append(vs[i] or 0)
    if len(c) < 120:
        raise RuntimeError("too little history for " + sym)
    return {"c": c, "h": h, "l": l, "v": v, "t": 0}


def bt_rows(S, use_vol, intra):
    c, h, l, v = S["c"], S["h"], S["l"], S["v"]
    n = len(c)
    out = []
    for i in range(40, n - 1):
        out.append((i / n, mv_feat(c, h, l, v, i, use_vol, intra), c[i + 1] / c[i] - 1, mv_pat(c, h, l, v, i)))
    return out


def bt_eval(rows, W, thr, cost):
    n = hit = 0
    sm = ss = 0.0
    for _, F, nxt, _ in rows:
        sc = mv_combine(F, W)
        if abs(sc) >= thr:
            d = 1 if sc > 0 else -1
            r = nxt * d
            n += 1; hit += r > 0
            sm += r - cost; ss += (r - cost) ** 2
    if n < 2:
        return {"n": n, "hit": 0, "avg": 0, "t": 0}
    m = sm / n
    sd = max((ss / n - m * m), 1e-18) ** 0.5
    return {"n": n, "hit": round(hit / n * 100, 1), "avg": round(m * 100, 3), "t": round(m / sd * n ** 0.5, 2)}


def run_backtest():
    cfg = mvc()
    cost = cfg.get("backtest_cost_pct", 0.1) / 100 * 2   # round trip
    uni = cfg.get("backtest_universe", ["crypto"])
    assets = []
    if "crypto" in uni:
        assets += [(ycy(s), "Crypto") for s in (cfg.get("crypto_history") or DEFAULT_CRYPTO_HIST)] + [("BTC-USD", "Crypto"), ("ETH-USD", "Crypto")]
    if "india" in uni:
        assets += [((s if "." in s else s + ".NS"), "India") for s, _ in (cfg.get("india_stocks") or DEFAULT_INDIA_STOCKS)]
    if "us" in uni:
        assets += [(s, "US") for s, _ in (cfg.get("us_stocks") or DEFAULT_US_STOCKS)]
    assets = list(dict.fromkeys(assets))
    hist = {}
    for sym, g in assets:
        for base in ("m15", "h1", "d1"):
            try:
                hist[(sym, base)] = bt_fetch(sym, base)
            except Exception as e:
                print(f"[backtest] {sym} {base}: {e}", file=sys.stderr)
    print(f"back-test universe: {', '.join(uni)} | {len({k[0] for k in hist})} of {len(assets)} assets fetched | round-trip cost {cost * 100:.2f}%")
    out = {"date": (datetime.now(timezone.utc) + IST).strftime("%d %b %Y"), "universe": uni, "cost_pct": round(cost * 100, 2), "frames": {}}
    md = ["## Back-test of the Potential score", "",
          f"Universe: {', '.join(uni)}. Round-trip cost assumed: {cost * 100:.2f}%. Test window: the most recent 30% of each asset's history.", "",
          "| Frame | Setting | Signals (test) | Followed through | Avg per signal (net) | t-stat |", "|---|---|---|---|---|---|"]
    for f, base, k in BT_FRAMES:
        rows = []
        for sym, g in assets:
            S = hist.get((sym, base))
            if not S:
                continue
            kk = (7 if (f == "1w" and g == "Crypto") else k)
            S = mv_agg(S, kk)
            if S and len(S["c"]) >= 120:
                rows += bt_rows(S, g != "Crypto" and f not in ("1w",), f in MV_INTRA)
        if len(rows) < 500:
            print(f"{f}: not enough history ({len(rows)} bars), skipped")
            continue
        train = [r for r in rows if r[0] < 0.7]
        test = [r for r in rows if r[0] >= 0.7]
        thr0 = cfg.get("min_score", 1.0)
        dflt_test = bt_eval(test, MV_W0, thr0, cost)
        dflt_all = bt_eval(rows, MV_W0, thr0, cost)
        best = None
        for W in BT_GRID:
            for thr in BT_THR:
                e = bt_eval(train, W, thr, cost)
                if e["n"] >= 30 and (best is None or e["t"] > best[2]["t"]):
                    best = (W, thr, e)
        rec = {"bars": len(rows), "default": {"W": MV_W0, "thr": thr0, "test": dflt_test, "all": dflt_all}, "accepted": False}
        up = sum(1 for r in test if r[2] > 0) / len(test) * 100
        rec["baseline_up_pct"] = round(up, 1)
        # does a bigger score mean a better hit rate? (default weights, all data)
        bk = []
        for lo, hi in ((thr0, 1.4), (1.4, 2.0), (2.0, 99)):
            n = hit = 0; sm = 0.0
            for _, F, nxt, _ in rows:
                sc = mv_combine(F, MV_W0)
                if lo <= abs(sc) < hi:
                    d = 1 if sc > 0 else -1
                    n += 1; hit += nxt * d > 0; sm += nxt * d - cost
            bk.append({"band": f"{lo:g} to {hi:g}" if hi < 99 else f"{lo:g}+", "n": n, "hit": round(hit / n * 100, 1) if n else None, "avg": round(sm / n * 100, 3) if n else None})
        rec["buckets"] = bk
        pat = {}
        for _, F, nxt, p in rows:
            d = MV_PAT[p][1]
            if d:
                x = pat.setdefault(p, [0, 0, 0.0]); x[0] += 1; x[1] += nxt * d > 0; x[2] += nxt * d - cost
        rec["patterns"] = {p: {"n": x[0], "hit": round(x[1] / x[0] * 100, 1), "avg": round(x[2] / x[0] * 100, 3)} for p, x in pat.items() if x[0] >= 20}
        line = f"| {f} | current weights | {dflt_test['n']} | {dflt_test['hit']}% | {dflt_test['avg']:+.3f}% | {dflt_test['t']} |"
        md.append(line)
        print(f"{f:4s} current: test n={dflt_test['n']} hit={dflt_test['hit']}% avg={dflt_test['avg']:+.3f}% t={dflt_test['t']} | up-bars baseline {up:.1f}%")
        if best:
            W, thr, tr = best
            te = bt_eval(test, W, thr, cost)
            ok = te["n"] >= 40 and te["avg"] > 0 and te["t"] >= 1.5
            rec["best"] = {"W": W, "thr": thr, "train": tr, "test": te}
            rec["accepted"] = ok
            md.append(f"| {f} | tuned on older 70% ({'accepted' if ok else 'rejected'}) | {te['n']} | {te['hit']}% | {te['avg']:+.3f}% | {te['t']} |")
            print(f"     tuned  : W={W} thr={thr} train n={tr['n']} t={tr['t']} -> test n={te['n']} hit={te['hit']}% avg={te['avg']:+.3f}% t={te['t']} => {'ACCEPTED' if ok else 'rejected'}")
        print("     score bands (current weights, all data): " + "; ".join(f"{b['band']}: n={b['n']} hit={b['hit']}% avg={b['avg']}" for b in bk))
        hits = [b["hit"] for b in bk if b["n"] >= 20 and b["hit"] is not None]
        rec["aligned"] = all(hits[i] <= hits[i + 1] for i in range(len(hits) - 1)) if len(hits) >= 2 else None
        print(f"     stronger score -> higher hit rate: {rec['aligned']}")
        out["frames"][f] = rec
    md += ["", "'Followed through' means the next bar moved in the direction the score pointed. Net average subtracts the assumed trading cost. The t-stat above about 1.5 is the bar for accepting tuned weights.", ""]
    for f, rec in out["frames"].items():
        md.append(f"**{f}** score bands (current weights): " + "; ".join(f"{b['band']} n={b['n']} hit={b['hit']}%" for b in rec["buckets"]) + f" | stronger score gives higher hit rate: {rec['aligned']}")
        if rec["patterns"]:
            md.append("  - patterns: " + ", ".join(f"{MV_PAT[p][0]} n={x['n']} hit={x['hit']}% avg={x['avg']:+.3f}%" for p, x in rec["patterns"].items()))
    try:
        run_eventstudy(assets, hist, cost, cfg, md)
    except Exception as e:
        print("[eventstudy] failed:", e, file=sys.stderr)
    try:
        pre = run_precursors(assets, hist, cfg, md)
        p = os.path.join(DATA, "eventstudy.json")
        d = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {"frames": {}, "groups": sorted({g for _, g in assets})}
        d["pre"] = pre
        d["date"] = (datetime.now(timezone.utc) + IST).strftime("%d %b %Y")
        os.makedirs(DATA, exist_ok=True)
        json.dump(d, open(p, "w", encoding="utf-8"), separators=(",", ":"))
    except Exception as e:
        print("[precursors] failed:", e, file=sys.stderr)
    sp = os.environ.get("GITHUB_STEP_SUMMARY")
    if sp:
        with open(sp, "a", encoding="utf-8") as fh:
            fh.write("\n".join(md) + "\n")
    if out["frames"]:
        os.makedirs(DATA, exist_ok=True)
        json.dump(out, open(CAL_FILE, "w", encoding="utf-8"), separators=(",", ":"))
        print("saved", CAL_FILE)


def load_calibration():
    """Apply tuned weights only for frames where they held up on the most recent data."""
    global MV_CAL
    try:
        MV_CAL = json.load(open(CAL_FILE, encoding="utf-8"))
    except Exception:
        MV_CAL = {}
        return
    if mvc().get("use_calibration", True):
        for f, rec in MV_CAL.get("frames", {}).items():
            if rec.get("accepted") and rec.get("best"):
                MV_W[f] = dict(rec["best"]["W"])


# ================================================================ big-move study
EV_THR = {"15m": 1.5, "1h": 2.5, "4h": 4.0, "1d": 5.0, "1w": 10.0, "1m": 20.0}   # a "big move" in each frame, in percent
EV_CONDS = ["all", "surge", "vol_hi", "vol_lo", "with_trend", "against_trend", "breakout", "stretched", "strong_close", "weak_close", "after_quiet", "second_bar"]
EV_TXT = {"all": "any big move", "surge": "volume at least 2x normal", "vol_hi": "volume 1.2x to 2x normal", "vol_lo": "volume below 1.2x normal",
          "with_trend": "moving with the prior 20-bar trend", "against_trend": "moving against the prior 20-bar trend",
          "breakout": "breaking the 20-bar high or low", "stretched": "already stretched (RSI beyond 75 or 25)",
          "strong_close": "closing near the bar's extreme", "weak_close": "closing away from the bar's extreme",
          "after_quiet": "after a quiet spell", "second_bar": "following a big move in the same direction"}
ES = {}   # last big-move study, loaded from data/eventstudy.json


def ev_conds(c, h, l, v, i, use_vol, intra, thr):
    """Direction (+1/-1) of the bar at i and a bit mask of which EV_CONDS describe the situation. Uses bars up to i only."""
    d = 1 if c[i] > c[i - 1] else -1
    F = mv_feat(c, h, l, v, i, use_vol, intra)
    on = {"all": True}
    volr = F["volr"]
    on["surge"] = volr is not None and volr >= 2.0
    on["vol_hi"] = volr is not None and 1.2 <= volr < 2.0
    on["vol_lo"] = volr is not None and volr < 1.2
    prior = c[i - 1] / c[i - 21] - 1
    on["with_trend"] = prior * d > 0
    on["against_trend"] = prior * d < 0
    on["breakout"] = (c[i] >= max(h[i - 20:i])) if d > 0 else (c[i] <= min(l[i - 20:i]))
    on["stretched"] = (F["rsi"] > 75) if d > 0 else (F["rsi"] < 25)
    rng = h[i] - l[i]
    loc = (c[i] - l[i]) / rng if rng > 0 else 0.5
    on["strong_close"] = (loc >= 0.8) if d > 0 else (loc <= 0.2)
    on["weak_close"] = (loc <= 0.4) if d > 0 else (loc >= 0.6)
    if i >= 55:
        def atr(a, b):
            return mean([max(h[j] - l[j], abs(h[j] - c[j - 1]), abs(l[j] - c[j - 1])) for j in range(a, b)])
        on["after_quiet"] = atr(i - 14, i) < 0.8 * atr(i - 50, i)
    pr = (c[i - 1] / c[i - 2] - 1) * 100
    on["second_bar"] = pr * d >= thr * 0.6
    return d, sum(1 << k for k, name in enumerate(EV_CONDS) if on.get(name))


def ev_tstat(xs):
    n = len(xs)
    if n < 2:
        return 0.0
    m = mean(xs)
    sd = max(sum((x - m) ** 2 for x in xs) / n, 1e-18) ** 0.5
    return m / sd * n ** 0.5


def run_eventstudy(assets, hist, cost, cfg, md):
    """Collect every big move in the history, record what came before and what followed, and keep only rules that also hold on the newest data."""
    thr_map = dict(EV_THR, **cfg.get("event_move_pct", {}))
    out = {"date": (datetime.now(timezone.utc) + IST).strftime("%d %b %Y"), "cost_pct": round(cost * 100, 2), "frames": {},
           "groups": sorted({g for _, g in assets})}
    md += ["", "## Big-move study", "",
           "Every bar that moved at least the 'big move' size (15 min 1.5%, 1 hour 2.5%, 4 hours 4%, 1 day 5%, 1 week 10%) is an event. 'Next bar' is measured in the direction of the big move: positive means it carried on, negative means it reversed.", ""]
    for f, base, k in BT_FRAMES:
        thr = thr_map[f]
        ev = []
        for sym, g in assets:
            S = hist.get((sym, base))
            if not S:
                continue
            S = mv_agg(S, 7 if (f == "1w" and g == "Crypto") else k)
            if not S or len(S["c"]) < 120:
                continue
            c, h, l, v = S["c"], S["h"], S["l"], S["v"]
            n = len(c)
            usev = any(v)
            for i in range(55, n - 3):
                if abs(c[i] / c[i - 1] - 1) * 100 >= thr:
                    d, mask = ev_conds(c, h, l, v, i, usev, f in MV_INTRA, thr)
                    ev.append((i / n, mask, (c[i + 1] / c[i] - 1) * d, (c[i + 3] / c[i] - 1) * d))
        if len(ev) < 60:
            print(f"{f}: only {len(ev)} big moves of {thr}% or more, skipped")
            md.append(f"**{f}**: only {len(ev)} big moves of {thr}% or more in the history, too few to study.")
            continue
        train, test = [e for e in ev if e[0] < 0.7], [e for e in ev if e[0] >= 0.7]
        rec = {"thr": thr, "events": len(ev), "conds": {}, "rules": []}
        print(f"{f}: {len(ev)} big moves of {thr}%+ ({len(train)} older, {len(test)} newest)")
        md += [f"**{f}**: {len(ev)} events of {thr}% or more.", "", "| Situation | Events | Carried on | Next bar | Next 3 bars |", "|---|---|---|---|---|"]
        cands = []
        for kx, name in enumerate(EV_CONDS):
            sub = [e for e in ev if e[1] >> kx & 1]
            if len(sub) < 15:
                continue
            o1 = [e[2] for e in sub]
            rec["conds"][name] = {"n": len(sub), "cont": round(sum(1 for x in o1 if x > 0) / len(sub) * 100, 1), "avg1": round(mean(o1) * 100, 3),
                                  "avg3": round(mean([e[3] for e in sub]) * 100, 3)}
            c_ = rec["conds"][name]
            md.append(f"| {EV_TXT[name]} | {c_['n']} | {c_['cont']}% | {c_['avg1']:+.2f}% | {c_['avg3']:+.2f}% |")
            tr = [e[2] for e in train if e[1] >> kx & 1]
            if len(tr) >= 30:
                sign = 1 if mean(tr) > 0 else -1
                t_tr = ev_tstat([x * sign - cost for x in tr])
                if t_tr >= 2.0:
                    te = [e[2] for e in test if e[1] >> kx & 1]
                    pn = [x * sign - cost for x in te]
                    ok = len(te) >= 20 and mean(pn) > 0 and ev_tstat(pn) >= 1.5
                    cands.append((t_tr, name, sign, len(tr), len(te), round(sum(1 for x in te if x * sign > 0) / max(len(te), 1) * 100, 1),
                                  round(mean(pn) * 100, 3) if te else 0, round(ev_tstat(pn), 2), ok))
        md.append("")
        for t_tr, name, sign, ntr, nte, hit, avg, tt, ok in sorted(cands, reverse=True)[:6]:
            tag = "ACCEPTED" if ok else "rejected"
            print(f"     rule: {EV_TXT[name]} -> {'carries on' if sign > 0 else 'reverses'} | train n={ntr} t={t_tr:.1f} | test n={nte} hit={hit}% net={avg:+.3f}% t={tt} => {tag}")
            md.append(f"- {EV_TXT[name]}: {'carried on' if sign > 0 else 'reversed'}. Older data n={ntr}, t={t_tr:.1f}. Newest data n={nte}, right {hit}%, net {avg:+.3f}% per signal, t={tt}. **{tag}**")
            if ok and len(rec["rules"]) < 3:
                rec["rules"].append({"cond": name, "sign": sign, "n_test": nte, "hit": hit, "avg": avg, "t": tt})
        if not cands:
            print("     no situation was strong enough on the older data to test")
            md.append("- No situation was strong enough on the older data to be tested.")
        md.append("")
        out["frames"][f] = rec
    if out["frames"]:
        os.makedirs(DATA, exist_ok=True)
        json.dump(out, open(os.path.join(DATA, "eventstudy.json"), "w", encoding="utf-8"), separators=(",", ":"))
        print("saved data/eventstudy.json")


# ================================================================ precursor study: what the bars before a big move had in common
PC_CONDS = ["squeeze", "narrow", "vol_build", "near_high", "near_low", "trend_up", "trend_down", "rsi_hi", "rsi_lo", "recent_big", "quiet"]
PC_TXT = {"squeeze": "range squeeze (recent swings under 70% of the 30-bar average)", "narrow": "narrowest bar of the last 7",
          "vol_build": "volume building (last 3 bars 1.5x the prior 20)", "near_high": "pressing the 20-bar high", "near_low": "pressing the 20-bar low",
          "trend_up": "strong uptrend", "trend_down": "strong downtrend", "rsi_hi": "RSI 70 or more", "rsi_lo": "RSI 30 or less",
          "recent_big": "a big move in the last 3 bars", "quiet": "very quiet last 5 bars"}
PC_H = 3   # "next big move" means within this many bars


def pc_mask(c, h, l, v, i, thr, intra):
    """Which PC_CONDS describe the market at bar i. Uses bars up to i only."""
    def atr(a, b):
        return mean([max(h[j] - l[j], abs(h[j] - c[j - 1]), abs(l[j] - c[j - 1])) for j in range(a, b)])
    a5, a14, a30 = atr(i - 4, i + 1), atr(i - 13, i + 1), atr(i - 29, i + 1)
    on = {"squeeze": a5 < 0.7 * a30}
    rg = [h[j] - l[j] for j in range(i - 6, i + 1)]
    on["narrow"] = rg[-1] <= min(rg)
    base = [x for x in v[i - 22:i - 2] if x]
    on["vol_build"] = bool(v[i] and len(base) >= 10 and mean(v[i - 2:i + 1]) / mean(base) >= 1.5)
    on["near_high"] = max(h[i - 20:i + 1]) - c[i] <= 0.5 * a14
    on["near_low"] = c[i] - min(l[i - 20:i + 1]) <= 0.5 * a14
    F = mv_feat(c, h, l, v, i, False, intra)
    on["trend_up"], on["trend_down"] = F["t"] >= 1.0, F["t"] <= -1.0
    on["rsi_hi"], on["rsi_lo"] = F["rsi"] >= 70, F["rsi"] <= 30
    rets = [abs(c[j] / c[j - 1] - 1) * 100 for j in range(i - 4, i + 1)]
    on["recent_big"] = max(rets[-3:]) >= thr
    on["quiet"] = max(rets) < 0.4 * thr
    return sum(1 << k for k, name in enumerate(PC_CONDS) if on.get(name))


def run_precursors(assets, hist, cfg, md):
    thr_map = dict(EV_THR, **cfg.get("event_move_pct", {}))
    res = {}
    md += ["", "## Precursor study: what comes before a big move", "",
           f"For every bar, did a big move happen within the next {PC_H} bars? 'Lift' is how many times more likely that is when the condition holds than normally. "
           "Only conditions that are clearly more likely on the older 70% of history and still clearly more likely on the newest 30% are kept. Direction is reported only if it was consistent in both periods.", ""]
    for f, base, k in BT_FRAMES:
        thr = thr_map[f]
        rows = []
        for sym, g in assets:
            S = hist.get((sym, base))
            if not S:
                continue
            S = mv_agg(S, 7 if (f == "1w" and g == "Crypto") else k)
            if not S or len(S["c"]) < 120:
                continue
            c, h, l, v = S["c"], S["h"], S["l"], S["v"]
            n = len(c)
            for i in range(55, n - PC_H):
                big, dr = 0, 0
                for j in range(i + 1, i + PC_H + 1):
                    r = (c[j] / c[j - 1] - 1) * 100
                    if abs(r) >= thr:
                        big, dr = 1, (1 if r > 0 else -1)
                        break
                rows.append((i / n, pc_mask(c, h, l, v, i, thr, f in MV_INTRA), big, dr))
        if len(rows) < 500:
            md.append(f"**{f}**: not enough history.")
            print(f"{f}: precursor study skipped (too little history)")
            continue
        train, test = [r for r in rows if r[0] < 0.7], [r for r in rows if r[0] >= 0.7]
        b_tr = sum(r[2] for r in train) / len(train)
        b_te = sum(r[2] for r in test) / len(test)
        if min(b_tr, b_te) < 0.005:
            md.append(f"**{f}**: big moves of {thr}% are too rare ({b_te * 100:.2f}% of bars) to study.")
            print(f"{f}: precursor study skipped (big moves too rare)")
            continue

        def stat(sub, base_p):
            n = len(sub)
            if n < 2:
                return 0, 0.0, 0.0, 0.0
            p = sum(r[2] for r in sub) / n
            z = (p - base_p) / max((base_p * (1 - base_p) / n) ** 0.5, 1e-9) / PC_H ** 0.5   # windows overlap, so the evidence is discounted
            return n, p, p / base_p if base_p else 0.0, z
        cands = [(name, 1 << i) for i, name in enumerate(PC_CONDS)]
        cands += [(a[0] + " + " + b[0], a[1] | b[1]) for ai, a in enumerate(cands[:len(PC_CONDS)]) for b in cands[ai + 1:len(PC_CONDS)]]
        rec = {"thr": thr, "base_train": round(b_tr * 100, 2), "base_test": round(b_te * 100, 2), "rules": [], "all": []}
        md += [f"**{f}**: big move = {thr}% or more. Normal chance of one within {PC_H} bars: {b_tr * 100:.1f}% (older), {b_te * 100:.1f}% (newest).", "",
               "| Condition | Older: bars | Chance | Lift | Newest: bars | Chance | Lift | Verdict |", "|---|---|---|---|---|---|---|---|"]
        good = []
        for name, m in cands:
            sub_tr = [r for r in train if r[1] & m == m]
            n1, p1, l1, z1 = stat(sub_tr, b_tr)
            if n1 < 50 or l1 < 1.3 or z1 < 3.0:
                continue
            sub_te = [r for r in test if r[1] & m == m]
            n2, p2, l2, z2 = stat(sub_te, b_te)
            ok = n2 >= 40 and l2 >= 1.2 and z2 >= 2.0
            ups_tr = [r[3] for r in sub_tr if r[2] and r[3]]
            ups_te = [r[3] for r in sub_te if r[2] and r[3]]
            lean = 0
            upsh = ([round(100 * sum(1 for x in ups_te if x > 0) / len(ups_te)), len(ups_te),
                     round(100 * sum(1 for x in ups_tr if x > 0) / len(ups_tr)) if len(ups_tr) >= 10 else None]
                    if len(ups_te) >= 10 else None)   # share of big moves that went up: newest data, count, older data
            if len(ups_tr) >= 25 and len(ups_te) >= 25:
                u1, u2 = sum(1 for x in ups_tr if x > 0) / len(ups_tr), sum(1 for x in ups_te if x > 0) / len(ups_te)
                lean = 1 if (u1 >= 0.58 and u2 >= 0.58) else -1 if (u1 <= 0.42 and u2 <= 0.42) else 0
            good.append((z1, name, m, n1, p1, l1, n2, p2, l2, ok, lean, upsh))
        good.sort(reverse=True)
        good = [x for x in good if "recent_big" not in x[1]][:8] + [x for x in good if "recent_big" in x[1]][:2]   # recent_big only restates momentum: shown, never listed
        for z1, name, m, n1, p1, l1, n2, p2, l2, ok, lean, upsh in good:
            lt = {1: " (leans up)", -1: " (leans down)", 0: ""}[lean]
            md.append(f"| {name} | {n1} | {p1 * 100:.1f}% | {l1:.2f}x | {n2} | {p2 * 100:.1f}% | {l2:.2f}x | {'**ACCEPTED**' if ok else 'rejected'}{lt} |")
            print(f"     {f} {name}: older n={n1} {p1 * 100:.1f}% lift {l1:.2f} | newest n={n2} {p2 * 100:.1f}% lift {l2:.2f} => {'ACCEPTED' if ok else 'rejected'}{lt}")
            if ok and "recent_big" not in name and len(rec["rules"]) < 4 and not any((m & r["mask"]) == r["mask"] for r in rec["rules"]):
                rec["rules"].append({"conds": name.split(" + "), "mask": m, "p": round(p2 * 100, 1), "base": round(b_te * 100, 1), "lift": round(l2, 2), "n": n2, "lean": lean, "up": upsh})
        if not good:
            md.append("| none | | | | | | | no condition was clearly more likely on the older data |")
            print(f"{f}: no precursor stood out on the older data (normal chance {b_tr * 100:.1f}%)")
        md.append("")
        res[f] = rec
    return res


def mv_precursors(f):
    """Rows whose latest completed bar matches an accepted precursor rule: [(row, rule)]."""
    rules = (((ES.get("pre") or {}).get(f)) or {}).get("rules") or []
    groups = ES.get("groups") or []
    out = []
    for r in ROWS[f].values():
        pc = r.get("pc")
        if pc is None or r["g"] not in groups:
            continue
        for rule in rules:
            if pc & rule["mask"] == rule["mask"]:
                out.append((r, rule))
                break
    return sorted(out, key=lambda x: -x[1]["lift"])


def mv_pre_row(x):
    r, rule = x
    a = r["atr"]
    lean = rule.get("lean", 0)
    why = "; ".join(PC_TXT[c] for c in rule["conds"])
    hist = f' A big move followed {rule["p"]}% of the time on recent data, against {rule["base"]}% normally (n={rule["n"]}).'
    if lean:
        head = {1: "Leans up", -1: "Leans down"}[lean]
        extra = ""
    else:
        # The study validated that a big move is likely, not which way. Give the two levels that decide it, plus a weak tilt from this asset's own trend.
        sc = r.get("score") or 0
        tilt = "up" if sc >= 0.5 else "down" if sc <= -0.5 else None
        head = "Big move likely, two-way" + (f" (weak tilt {tilt})" if tilt else "")
        extra = ""
        up = rule.get("up")
        if up:
            old = up[2] if len(up) > 2 else None
            if old is not None and abs(up[0] - old) >= 15:
                extra += f' In past setups of this kind the split flipped between periods: {old}% of big moves went up in the older data, {up[0]}% in the newest (n={up[1]}). That is not a reliable side.'
            else:
                extra += f' In past setups of this kind, {up[0]}% of the big moves went up and {100 - up[0]}% down (n={up[1]}), so history does not pick a clear side.'
        pv = r.get("piv")
        if pv and len(pv) >= 3:
            lv = lambda v: mv_price(dict(r, price=v))
            extra += f'<br>Levels to watch: a close above {lv(pv[1])} points up, below {lv(pv[2])} points down.'
        if tilt:
            extra += f'<br>The tilt comes from this asset&#39;s own recent trend and position (pattern score {sc:+.1f}). It is not validated.'
    return (f'<tr data-g="{esc(mv_g(r))}"><td>{mv_name(r)}<div class="mut">{mv_price(r)}</div>{mv_study(r)}</td>'
            f'<td>{head}<div class="mut">{esc(why)}.{hist}{extra}</div></td>'
            f'<td class="n">&plusmn;{a:.1f}%</td></tr>')


def load_eventstudy():
    global ES
    try:
        ES = json.load(open(os.path.join(DATA, "eventstudy.json"), encoding="utf-8"))
    except Exception:
        ES = {}


def mv_events(f):
    """Rows whose latest big move matches a rule that held up on recent data: [(row, rule, predicted direction)]."""
    rules = ((ES.get("frames") or {}).get(f) or {}).get("rules") or []
    out = []
    groups = ES.get("groups") or []
    for r in ROWS[f].values():
        ev = r.get("ev")
        if not ev or r["g"] not in groups:   # a rule only applies to the kind of asset it was tested on
            continue
        d, mask = ev
        for rule in rules:
            if mask >> EV_CONDS.index(rule["cond"]) & 1:
                out.append((r, rule, d * rule["sign"]))
                break
    return sorted(out, key=lambda x: -abs(x[0]["ret1"]))


def mv_ev_row(x):
    r, rule, pd = x
    up = pd > 0
    a = r["atr"]
    lo, hi = (a * 0.5, a) if up else (-a, -a * 0.5)
    dp = 2 if a < 1 else 1
    move = "up" if r["ev"][0] > 0 else "down"
    return (f'<tr data-g="{esc(mv_g(r))}"><td>{mv_name(r)}<div class="mut">{mv_price(r)}</div>{mv_study(r)}</td>'
            f'<td>{"Carry on" if rule["sign"] > 0 else "Reverse"}, {"up" if up else "down"}'
            f'<div class="mut">Big move {move} ({r["ret1"]:+.1f}%), {esc(EV_TXT[rule["cond"]])}. Recent test: right {rule["hit"]}% of {rule["n_test"]}</div></td>'
            f'<td class="n"><span class="{"up" if up else "down"}">{lo:+.{dp}f}% to {hi:+.{dp}f}%</span></td></tr>')


def cal_thr(f):
    rec = (MV_CAL.get("frames") or {}).get(f)
    if rec and rec.get("accepted") and rec.get("best") and mvc().get("use_calibration", True):
        return rec["best"]["thr"]
    return mvc().get("min_score", 1.0)


def cal_note():
    fr = (MV_CAL or {}).get("frames") or {}
    if not fr:
        return ""
    names = {f: lab for f, lab, _ in MV_FRAMES}
    parts = []
    for f, rec in fr.items():
        t = rec["best"]["test"] if rec.get("accepted") and rec.get("best") else rec["default"]["test"]
        if t["n"] >= 20:
            parts.append(f'{names[f]}: {t["hit"]}% of {t["n"]} signals')
    if not parts:
        return ""
    return (f'<p><strong>Recent check.</strong> On {esc(MV_CAL["date"])} the Potential score was replayed on the most recent 30% of price history '
            f'({esc(", ".join(MV_CAL.get("universe", [])))}). How often the next bar moved the way the score pointed: {esc("; ".join(parts))}. '
            f'About half would be luck. This is a past test and is no promise for the future.</p>')




def mvc():
    return CONFIG.get("movers", {})


def movers_on():
    return bool(MODS.get("movers", True))


def us_open(now):
    return now.weekday() < 5 and (13, 25) <= (now.hour, now.minute) <= (21, 15)


def rs(x):
    """Round to 7 significant figures, so a coin priced at 0.00001 keeps its digits."""
    return float(f"{x:.7g}")


# ---- every other coin: Hyperliquid's public candle data (free, no key). Yahoo has no usable id for many newer coins (ZEC, HYPE, ENA, MEME ...)
HL_INFO = "https://api.hyperliquid.xyz/info"
HL_IV = {"m15": ("15m", 5), "h1": ("1h", 30), "d1": ("1d", 365), "mo": ("1M", 1825)}   # interval, days of history
_HL = {"coins": None}


def hl_post(body, tries=3):
    err = None
    for i in range(tries):
        try:
            req = urllib.request.Request(HL_INFO, method="POST", data=json.dumps(body).encode(),
                                         headers={**YUA, "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            err = e
            time.sleep(4 * (i + 1))
    raise err


def hl_universe(refresh=False):
    """Coins (not already tracked via Yahoo) that trade on Hyperliquid, biggest 24h volume first. Cached in data/ so live runs need no extra call."""
    n = mvc().get("hyperliquid_coins", 80)
    if n <= 0:
        return []
    if _HL["coins"] is not None and not refresh:
        return _HL["coins"]
    path = os.path.join(DATA, "hl_universe.json")
    coins = None
    if FIX:
        coins = (fixture("hl_universe.json") or {}).get("coins")
    elif not refresh and os.path.exists(path):
        coins = json.load(open(path, encoding="utf-8")).get("coins")
    else:
        try:
            d = hl_post({"type": "metaAndAssetCtxs"})
            uni, ctx = d[0]["universe"], d[1]
            rows = [(u["name"], float(c.get("dayNtlVlm") or 0)) for u, c in zip(uni, ctx) if not u.get("isDelisted")]
            rows.sort(key=lambda x: -x[1])
            coins = [nm for nm, _ in rows]
            os.makedirs(DATA, exist_ok=True)
            json.dump({"coins": coins}, open(path, "w", encoding="utf-8"))
        except Exception as e:
            print("[hyperliquid] coin list failed:", e, file=sys.stderr)
            if os.path.exists(path):
                coins = json.load(open(path, encoding="utf-8")).get("coins")
    have = {c.upper() for c in (mvc().get("crypto_history") or DEFAULT_CRYPTO_HIST)} | {"BTC", "ETH"} | set(STABLES)
    out = [c for c in (coins or []) if c.upper() not in have and c.isalnum() and not (c[0] == "k" and c[1:2].isupper())]
    _HL["coins"] = out[:n]
    return _HL["coins"]


def fetch_hl_ohlc(coin, base):
    """Same shape as fetch_ohlc, from Hyperliquid candles."""
    if FIX:
        fx = fixture("stocks.json") or {}
        d = fx.get(f"{coin}-USD|{base}")
        if not d:
            raise RuntimeError("no fixture for " + coin)
        res = d["chart"]["result"][0]
        q = res["indicators"]["quote"][0]
        rows = [(res["timestamp"][i], q["close"][i], q["high"][i], q["low"][i], q["volume"][i] or 0) for i in range(len(res["timestamp"])) if q["close"][i] is not None]
    else:
        time.sleep(1.1)   # stay well inside the public rate limit
        iv, days = HL_IV[base]
        end = int(time.time() * 1000)
        d = hl_post({"type": "candleSnapshot", "req": {"coin": coin, "interval": iv, "startTime": end - days * 86400000, "endTime": end}})
        rows = [(int(x["t"]) // 1000, float(x["c"]), float(x["h"]), float(x["l"]), float(x.get("v") or 0)) for x in d]
    if len(rows) < 30:
        raise RuntimeError("too few bars for " + coin)
    k = MV_FETCH[base][2]
    rows = rows[-k:]
    return {"c": [rs(r[1]) for r in rows], "h": [rs(r[2]) for r in rows], "l": [rs(r[3]) for r in rows], "v": [r[4] for r in rows], "t": rows[-1][0]}


def fetch_ohlc(sym, base, hl=None):
    if hl:
        return fetch_hl_ohlc(hl, base)
    if FIX:
        fx = fixture("stocks.json") or {}
        d = fx.get(f"{sym}|{base}") or fx.get(sym)
        if not d:
            raise RuntimeError("no fixture for " + sym)
    else:
        time.sleep(0.25)
        rng, iv, _ = MV_FETCH[base]
        d = yahoo_get(sym, rng, iv)
    res = d["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    n = len(res["timestamp"])
    hs, ls, vs = q.get("high") or [None] * n, q.get("low") or [None] * n, q.get("volume") or [None] * n
    os_ = q.get("open") or [None] * n
    c, h, l, v, ts, o = [], [], [], [], [], []
    for i in range(n):
        x = q["close"][i]
        if x is None:
            continue
        c.append(rs(x)); h.append(rs(hs[i] if hs[i] is not None else x))
        l.append(rs(ls[i] if ls[i] is not None else x)); v.append(vs[i] or 0); ts.append(res["timestamp"][i])
        o.append(rs(os_[i] if os_[i] is not None else x))
    if base == "h1":
        c, h, l, v, ts = merge_stub_bars(sym, c, h, l, v, ts)
    if len(c) < 30:
        raise RuntimeError("too few bars for " + sym)
    k = MV_FETCH[base][2]
    out = {"c": c[-k:], "h": h[-k:], "l": l[-k:], "v": v[-k:], "t": ts[-1], "ts": ts[-k:]}
    if base != "h1" and len(o) == len(c):
        out["o"] = o[-k:]
    return out


def merge_stub_bars(sym, c, h, l, v, ts):
    """Hourly bars of Indian stocks end the day with a 15-minute bar (15:15 to 15:30) and US stocks with a 30-minute bar.
    That short bar has a fraction of the volume and move of a full hour, so as the newest bar it made every real mover
    fail the volume test. Fold it into the bar before it, every day, so all bars cover about an hour."""
    if sym.endswith((".NS", ".BO")):
        starts = (9 * 3600 + 45 * 60,)            # 15:15 IST in UTC seconds of the day
    elif "-USD" not in sym and "=" not in sym and not sym.startswith("^") and "." not in sym:
        starts = (20 * 3600 + 30 * 60, 19 * 3600 + 30 * 60)   # 15:30 New York, winter and summer time
    else:
        return c, h, l, v, ts
    oc, oh, ol, ov, ot = [], [], [], [], []
    for i in range(len(c)):
        if oc and ts[i] % 86400 in starts and 3000 <= ts[i] - ot[-1] <= 4000:
            oc[-1] = c[i]; oh[-1] = max(oh[-1], h[i]); ol[-1] = min(ol[-1], l[i]); ov[-1] += v[i]
            continue
        oc.append(c[i]); oh.append(h[i]); ol.append(l[i]); ov.append(v[i]); ot.append(ts[i])
    return oc, oh, ol, ov, ot


def mv_series(pts):
    if not pts or len(pts) < 30:
        return None
    c = [p[1] for p in pts[-260:]]
    return {"c": c, "h": c, "l": c, "v": [0] * len(c), "t": 0}


def mv_agg(S, k):
    if k == 1 or not S:
        return S
    n = len(S["c"]); m = n // k
    if m < 1:
        return None
    st = n - m * k
    o = {"c": [], "h": [], "l": [], "v": [], "t": S["t"]}
    for i in range(m):
        a, b = st + i * k, st + i * k + k
        o["c"].append(S["c"][b - 1]); o["h"].append(max(S["h"][a:b])); o["l"].append(min(S["l"][a:b])); o["v"].append(sum(S["v"][a:b]))
    return o


def mv_frame(a, D, f):
    """The bar series for one asset and one time frame, or None if there is not enough history."""
    if a["kind"] == "series":
        name = {"15m": "15min", "1h": "hourly", "4h": "hourly", "1d": "daily", "1w": "weekly", "1m": "monthly"}[f]
        S, k = mv_series(D.get(name)), (4 if f == "4h" else 1)
    else:
        base = {"15m": "m15", "1h": "h1", "4h": "h1", "1d": "d1", "1w": "d1", "1m": "mo"}[f]
        S = D.get(base)
        k = 4 if f == "4h" else ((7 if a["g"] == "Crypto" else 5) if f == "1w" else 1)
    S = mv_agg(S, k)
    return S if S and len(S["c"]) >= 30 else None


MV_PAT = {"breakout": ("Breakout above the 10-bar high", 1), "breakdown": ("Breakdown below the 10-bar low", -1),
          "vol_uptrend": ("Uptrend with rising volume", 1), "vol_downtrend": ("Downtrend with rising volume", -1),
          "pullback_up": ("Pullback inside an uptrend", 1), "bounce_down": ("Bounce inside a downtrend", -1),
          "overextended_up": ("Overextended rally (RSI above 75)", -1), "oversold": ("Oversold fall (RSI below 25)", 1), "none": ("No clear pattern", 0)}


def mv_pat(c, h, l, v, i):
    """Name the pattern at bar i from the 10 bars before it (and the 20-bar average). Same rules for the live bar and for history."""
    if i < 21:
        return "none"
    r10 = c[i] / c[i - 10] - 1
    ups = sum(1 for j in range(i - 9, i + 1) if c[j] > c[j - 1])
    sma = mean(c[i - 19:i + 1])
    hi10, lo10 = max(h[i - 10:i]), min(l[i - 10:i])
    v0 = mean(v[i - 9:i - 4])
    volok = (not v0) or mean(v[i - 4:i + 1]) / v0 > 1.05
    d = [c[j] - c[j - 1] for j in range(i - 13, i + 1)]
    up, dn = sum(x for x in d if x > 0), -sum(x for x in d if x < 0)
    rsi = 100 - 100 / (1 + up / dn) if dn else 100.0
    if c[i] > hi10 and volok:
        return "breakout"
    if c[i] < lo10 and volok:
        return "breakdown"
    if rsi > 75 and ups >= 8:
        return "overextended_up"
    if rsi < 25 and ups <= 2:
        return "oversold"
    if ups >= 7 and c[i] > sma and volok and r10 > 0:
        return "vol_uptrend"
    if ups <= 3 and c[i] < sma and volok and r10 < 0:
        return "vol_downtrend"
    if r10 > 0 and c[i] > sma and c[i] <= c[i - 1]:
        return "pullback_up"
    if r10 < 0 and c[i] < sma and c[i] >= c[i - 1]:
        return "bounce_down"
    return "none"


def mv_piv(H, L, C):
    p = (H + L + C) / 3
    return [rs(p), rs(2 * p - L), rs(2 * p - H), rs(p + H - L), rs(p - (H - L))]   # P, R1, S1, R2, S2


MV_W0 = {"t": 0.6, "pos": 0.8, "vol": 0.25, "rsi": 1.0, "ext": 0}   # weights of the Potential score; calibration may replace them per time frame
MV_W = {f: dict(MV_W0) for f, _, _ in MV_FRAMES}
MV_CAL = {}   # last back-test summary, loaded from data/calibration.json


def mv_feat(c, h, l, v, i, use_vol=True, intra=False):
    """Raw features at bar i, using only bars up to i (so the same code can be replayed on history)."""
    sig = stdev([c[j] / c[j - 1] - 1 for j in range(i - 20, i)]) or 1e-9
    ret1 = c[i] / c[i - 1] - 1
    volr = None
    if use_vol:
        base = [x for x in (v[i - 21:i - 1] if intra else v[i - 20:i]) if x]
        cur = mean(v[i - 1:i + 1]) if intra else v[i]
        if cur and len(base) >= 10:
            volr = cur / mean(base)
    r5, r20 = c[i] / c[i - 5] - 1, c[i] / c[i - 20] - 1
    lo20, hi20 = min(l[i - 19:i + 1]), max(h[i - 19:i + 1])
    pos = (c[i] - lo20) / (hi20 - lo20) if hi20 > lo20 else 0.5
    d = [c[j] - c[j - 1] for j in range(i - 13, i + 1)]
    up, dn = sum(x for x in d if x > 0) / 14, -sum(x for x in d if x < 0) / 14
    rsi = 100 - 100 / (1 + up / dn) if dn else 100.0
    t = clip(0.5 * r5 / (sig * 5 ** .5) + 0.5 * r20 / (sig * 20 ** .5), -3, 3)
    return {"t": t, "pos": pos, "rsi": rsi, "volr": volr, "ret1": ret1, "sig": sig, "r5": r5, "r20": r20, "sma20": mean(c[i - 19:i + 1])}


def mv_combine(F, W):
    score = W["t"] * F["t"] + W["pos"] * 2 * (F["pos"] - 0.5)
    if F["volr"] and F["volr"] > 1.2:
        score *= 1 + W["vol"] * min(F["volr"] - 1.2, 1)
    if F["rsi"] > 75:
        score -= W["rsi"]
    elif F["rsi"] < 25:
        score += W["rsi"]
    if W.get("ext") and abs(score) >= W["ext"]:
        score = -score   # a very stretched reading is treated as exhaustion: the lean flips
    return score


def mv_stats(s, use_vol=True, intra=False, hl=True, W=None, ev_back=0, f="1d"):
    """Everything the two lists and the study panel need from one bar series (closes, highs, lows, volumes)."""
    c, h, l, v = s["c"], s["h"], s["l"], s["v"]
    n = len(c)
    F = mv_feat(c, h, l, v, n - 1, use_vol, intra)
    sig, ret1, volr, r5, r20, pos, sma20 = F["sig"], F["ret1"], F["volr"], F["r5"], F["r20"], F["pos"], F["sma20"]
    tr = [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(n - 14, n)]
    atr = mean(tr) / (c[-1] or 1e-12) * 100
    score = mv_combine(F, W or MV_W0)
    # --- study: pivots, last 10 bars, pattern and how that pattern did before
    if hl:
        piv, ppiv = mv_piv(h[-1], l[-1], c[-1]), mv_piv(h[-2], l[-2], c[-2])
    else:
        piv, ppiv = mv_piv(max(c[-5:]), min(c[-5:]), c[-1]), mv_piv(max(c[-6:-1]), min(c[-6:-1]), c[-2])
    r10 = [round((c[i] / c[i - 1] - 1) * 1e4) for i in range(n - 10, n)]
    v10 = []
    for i in range(n - 10, n):
        b = [x for x in v[max(0, i - 10):i] if x]
        v10.append(round(v[i] / mean(b) * 10) if (use_vol and v[i] and len(b) >= 5) else None)
    ups = sum(1 for x in r10 if x > 0)
    vols = [x for x in v[-10:]]
    vt = round(mean(vols[5:]) / mean(vols[:5]) * 100) if (use_vol and mean(vols[:5]) > 0) else None
    pat = mv_pat(c, h, l, v, n - 1)
    dirn = MV_PAT[pat][1]
    an = [0, 0, 0]
    if dirn:
        moves = [(c[i + 1] / c[i] - 1) * dirn for i in range(21, n - 1) if mv_pat(c, h, l, v, i) == pat]
        if moves:
            an = [len(moves), sum(1 for x in moves if x > 0), round(mean(moves) * 1e4)]
        if an[0] >= 8:
            score += dirn * (0.5 + clip((an[1] / an[0] - 0.5) * 3, -1, 1))
        else:
            score += dirn * 0.3
    evr = None
    ei = n - 1 - ev_back   # the latest COMPLETED bar when the market is open, so a half-formed bar never counts as an event
    if ei >= 25 and abs(c[ei] / c[ei - 1] - 1) * 100 >= EV_THR.get(f, 99):
        try:
            evr = list(ev_conds(c, h, l, v, ei, use_vol, intra, EV_THR[f]))
        except Exception:
            evr = None
    pcm = None
    if hl and ei >= 55:
        try:
            pcm = pc_mask(c, h, l, v, ei, EV_THR.get(f, 99), intra)
        except Exception:
            pcm = None
    sign = 1 if score >= 0 else -1
    agree = sum([r5 * sign > 0, r20 * sign > 0, (c[-1] - sma20) * sign > 0,
                 (pos > 0.6) if sign > 0 else (pos < 0.4), (volr is None or volr > 1) and ret1 * sign > 0])
    return {"price": rs(c[-1]), "ret1": round(ret1 * 100, 3), "z": round(ret1 / sig, 2), "volr": None if volr is None else round(volr, 2),
            "score": round(score, 2), "atr": round(max(atr, 0.02), 3), "agree": agree,
            "pat": pat, "an": an, "piv": piv, "ppiv": ppiv, "r10": r10, "v10": v10, "tr": [ups, vt], "ev": evr, "pc": pcm}


# ---------------------------------------------------------------- learning loop: which patterns are winning lately, which are only to be studied
LRN_WIN = {"15m": 130, "1h": 100, "4h": 24, "1d": 10, "1w": 10}   # bars of recent history that are replayed and judged (about 5 to 10 sessions)
LRN_H = PC_H                                                        # a signal is judged on the move over this many bars
LRN_FILT = (("trend", "with its 20-bar trend"), ("counter", "against its 20-bar trend"), ("volup", "while volatility is rising"),
            ("voldn", "while volatility is falling"), ("calm", "with RSI not stretched"))
LRN_BARSEC = {"15m": 900, "1h": 3600, "4h": 14400, "1d": 86400, "1w": 604800}
LRN_PATH = os.path.join(DATA, "learn.json")
LRN_LOG = os.path.join(DATA, "signal_log.json")
LRN = {}        # {frame: {group: {"var": {...}, "obs": {...}, "n": .., "up": .., "dn": .., "bars": ..}}}, the scoreboard of the last replay
LRN_NEW = {}    # the same, being collected in this run
LEDGER = {"pend": [], "done": {}, "recent": [], "last": {}}   # live signals we issued, waiting for or already scored


def lrn_flags(c, r, i, d):
    """Which refinements hold at bar i (bit 0 with trend, 1 against trend, 2 volatility rising, 3 falling, 4 RSI not stretched)."""
    sig20, sig5, sma = stdev(r[i - 19:i + 1]), stdev(r[i - 4:i + 1]), mean(c[i - 19:i + 1])
    dd = [c[j] - c[j - 1] for j in range(i - 13, i + 1)]
    up, dn = sum(x for x in dd if x > 0), -sum(x for x in dd if x < 0)
    rsi = 100 - 100 / (1 + up / dn) if dn else 100.0
    bits = (1 if (c[i] - sma) * d > 0 else 2) | (4 if sig5 > sig20 else 8) | (16 if 35 <= rsi <= 65 else 0)
    return bits


def lrn_observe(g, f, S):
    """Replay the last few sessions of this asset: at every bar name the pattern, then see what the next 3 bars did.
    The results are pooled per time frame and group in LRN_NEW. Returns the refinement flags of the latest bar for the live signals."""
    W = LRN_WIN.get(f)
    c, h, l, v = S["c"], S["h"], S["l"], S["v"]
    n, H = len(c), LRN_H
    if not W or n < 21 + H + 5:
        return None
    r = [0.0] + [(c[j] / c[j - 1] - 1) if c[j - 1] else 0.0 for j in range(1, n)]
    idx = range(max(21, n - H - W), n - H)
    split = int(len(idx) * 0.6)   # the older 60% and the newest 40% of the window are kept apart, so a pattern must hold in both
    rec = LRN_NEW.setdefault((f, g), {"var": {}, "obs": {}, "n": 0, "up": 0, "dn": 0, "bars": W})
    for k, i in enumerate(idx):
        sig = stdev(r[i - 19:i + 1])
        if sig <= 0 or not c[i]:
            continue
        zr = max(-6.0, min(6.0, (c[i + H] / c[i] - 1) / (sig * H ** 0.5)))
        pat = mv_pat(c, h, l, v, i)
        d = MV_PAT[pat][1]
        rec["n"] += 1
        o = rec["obs"].setdefault(pat, [0, 0, 0])
        o[0] += 1
        if zr >= 1.5:
            o[1] += 1; rec["up"] += 1
        elif zr <= -1.5:
            o[2] += 1; rec["dn"] += 1
        if not d:
            continue
        z = d * zr
        bits = lrn_flags(c, r, i, d)
        for key in [pat] + [f"{pat}:{LRN_FILT[j][0]}" for j in range(5) if bits >> j & 1]:
            x = rec["var"].setdefault(key, [0, 0, 0.0, 0, 0, 0.0, 0.0])
            b = 0 if k < split else 3
            x[b] += 1; x[b + 1] += 1 if z > 0 else 0; x[b + 2] += z; x[6] += z * z
    i = n - 1
    d = MV_PAT[mv_pat(c, h, l, v, i)][1]
    sig = stdev(r[i - 19:i + 1])
    return [lrn_flags(c, r, i, d) if d else 0, round(sig * 1e4)]


def lrn_eval(x, bars, filt=False, early=False):
    """Judge one pattern variant from its replay: winning, failing or unproven. A winner needs a clear average gain in normal-swing units
    (a strict test, stricter for refinements because many are tried) and must also be positive in the older AND the newest part of the window."""
    n_o, w_o, s_o, n_n, w_n, s_n, ss = x
    n = n_o + n_n
    if n < 40 or n_o < 15 or n_n < 10:
        return {"st": "few", "n": n, "win": 0, "m": 0, "mo": 0, "mn": 0, "t": 0}
    m, mo, mn_ = (s_o + s_n) / n, s_o / n_o, s_n / n_n
    var = max(ss / n - m * m, 1e-9)
    neff = max(bars / LRN_H * 3, 1)   # assets move together, so the independent sample is far smaller than the number of rows
    t = m / (var / neff) ** 0.5
    win = (w_o + w_n) / n
    thin = bars < 40   # daily, weekly and four-hour windows hold only a handful of bars, mostly one market move, so they must clear a higher bar
    need_t = (3.6 if filt else 3.2) if thin else (2.8 if filt else 2.3)
    st = "win" if (mo > 0 and mn_ > 0 and t >= need_t and win >= (0.6 if thin else 0.55) and (n_n >= 20 or not thin)) else ("fail" if ((m < 0 and t <= -1.0) or (mo < 0 and mn_ < 0)) else "open")
    if st == "open" and early and mo > 0 and mn_ > 0 and t >= (2.0 if filt else 1.6) and win >= 0.55:
        st = "early"     # weaker test, used for the 1 hour frame only, where a session gives few bars and the strict test is rarely met
    return {"st": st, "n": n, "win": win, "m": m, "mo": mo, "mn": mn_, "t": t}


def lrn_sig_label(r):
    """Pattern name for a signal; signals that passed only the weaker hourly test say so."""
    return ("Early evidence (weaker test): " if (r.get("sig_e") or {}).get("st") == "early" else "") + lrn_label(r["sig_key"])


def lrn_label(key):
    pat, _, fl = key.partition(":")
    return MV_PAT[pat][0] + (" " + dict(LRN_FILT)[fl] if fl else "")


def lrn_load():
    for name, store in (("learn.json", LRN), ("signal_log.json", LEDGER)):
        try:
            d = json.load(open(os.path.join(DATA, name), encoding="utf-8"))
        except Exception:
            continue
        store.clear() if store is LRN else None
        store.update(d)


def lrn_commit(now):
    """Replace the scoreboard of every frame and group that was replayed in this run; the others keep their last one."""
    for (f, g), rec in LRN_NEW.items():
        rec["t"] = int(now.timestamp())
        LRN.setdefault(f, {})[g] = rec
    LRN_NEW.clear()
    os.makedirs(DATA, exist_ok=True)
    with open(LRN_PATH, "w", encoding="utf-8") as fh:
        json.dump(LRN, fh, separators=(",", ":"))


def lrn_signals(f):
    """Live signals: assets whose current pattern (and refinement) is one that is winning right now and has not failed its live check."""
    out = []
    for r in ROWS[f].values():
        vf, pat = r.get("vf"), r.get("pat") or "none"
        d = MV_PAT.get(pat, MV_PAT["none"])[1]
        rec = (LRN.get(f) or {}).get(r["g"])
        if not d or not vf or not rec:
            continue
        if not jr_intra_ok(r["g"], f, r.get("t") or 0, datetime.now(timezone.utc)):
            continue
        best = None
        for key, filt in [(pat, False)] + [(f"{pat}:{LRN_FILT[j][0]}", True) for j in range(5) if vf[0] >> j & 1]:
            x = rec["var"].get(key)
            if not x:
                continue
            e = lrn_eval(x, rec.get("bars", 10), filt, early=(f == "1h"))
            if e["st"] not in ("win", "early"):
                continue
            ld = LEDGER["done"].get(f"{f}|{r['g']}|{key}")
            if ld and ld[0] >= 8 and (ld[2] / ld[0] < 0 or ld[1] / ld[0] < 0.4):
                continue   # it has been issued before and failed in real time: back to study
            if not best or e["t"] > best[1]["t"]:
                best = (key, e, ld)
        if best:
            out.append(dict(r, chg=r["ret1"], sig_dir=d, sig_key=best[0], sig_e=best[1], sig_ld=best[2]))
    return sorted(out, key=lambda r: -r["sig_e"]["t"])


def lrn_ledger_update(frames, now):
    """Score the signals we issued earlier (once 3 bars have passed), then record the current ones. This is the real-time check of the replay."""
    ts_now = now.timestamp()
    keep = []
    for p in LEDGER["pend"]:
        f, key, vkey, d, ts, px, sigbp, g = p
        r = (ROWS.get(f) or {}).get(key)
        el = ((r.get("t") or 0) - ts) / LRN_BARSEC[f] if r else 0
        if r and el >= LRN_H:
            if el <= LRN_H * 8 and px and sigbp:
                z = d * max(-6.0, min(6.0, (r["price"] / px - 1) / (sigbp / 1e4 * LRN_H ** 0.5)))
                x = LEDGER["done"].setdefault(f"{f}|{g}|{vkey}", [0, 0, 0.0])
                x[0] += 1; x[1] += 1 if z > 0 else 0; x[2] += z
                LEDGER["recent"].append([f, r["name"], vkey, d, round(z, 2), ts])
            continue
        if ts_now - ts < 14 * 86400:
            keep.append(p)
    LEDGER["recent"] = LEDGER["recent"][-60:]
    have = {(p[0], p[1], p[2], p[3]) for p in keep}
    last = {k: t for k, t in LEDGER["last"].items() if ts_now - t < 10 * 86400}
    for f in frames:
        if f not in LRN_WIN:
            continue
        for r in lrn_signals(f)[:20]:
            k4 = (f, r["key"], r["sig_key"], r["sig_dir"])
            lk = "|".join(map(str, k4))
            t = r.get("t") or int(ts_now)
            if k4 in have or t - last.get(lk, 0) < LRN_H * LRN_BARSEC[f]:
                continue
            keep.append([f, r["key"], r["sig_key"], r["sig_dir"], t, r["price"], (r.get("vf") or [0, 0])[1], r["g"]])
            have.add(k4); last[lk] = t
    LEDGER["pend"], LEDGER["last"] = keep[-600:], last
    os.makedirs(DATA, exist_ok=True)
    with open(LRN_LOG, "w", encoding="utf-8") as fh:
        json.dump(LEDGER, fh, separators=(",", ":"))


# ---------------------------------------------------------------- trade journal: every signal with its entry, stop, target and result
JR_DIR = os.path.join(DATA, "journal")
JR_STOP, JR_TARGET = 1.0, 1.5      # risk = 1 normal swing over the horizon, reward = 1.5 of them, so every signal plans a 1 : 1.5 trade
JR_VOID = 10                       # an entry never scored within this many horizons is closed as "void" (no result)
JR_KEYS = ("id", "f", "key", "name", "g", "src", "pat", "d", "t0", "px", "stop", "tgt", "risk", "st", "t1", "px1", "R", "mfe", "mae")
JR = {}      # {"YYYY-MM-DD": [entry dict, ...]} entries grouped by the day they were opened (IST)
JR_DIRTY = set()
JR_INTRA = ("15m", "1h", "4h")           # intraday time frames
# Intraday rule per market: no new signal in the last 2 hours before the close, and anything still running is closed at the close.
# (time zone, open, last time a signal may be issued, close), all in that market's own local time
JR_SESS = {"India": ("Asia/Kolkata", (9, 15), (13, 30), (15, 10)), "US": ("America/New_York", (9, 30), (14, 0), (16, 0))}


def jr_loc(g, ts):
    return datetime.fromtimestamp(ts, ZoneInfo(JR_SESS[g][0]))


def jr_sess_end(g, t0):
    """Timestamp of the market close on the day the trade was opened."""
    l = jr_loc(g, t0)
    return int(datetime(l.year, l.month, l.day, *JR_SESS[g][3], tzinfo=ZoneInfo(JR_SESS[g][0])).timestamp())


def jr_intra_ok(g, f, t0, now):
    """Rule: intraday signals (15 min, 1 hour, 4 hours) for Indian and US stocks are issued only today, from the open until 2 hours before the close."""
    if g not in JR_SESS or f not in JR_INTRA or FIX:
        return True
    _, op, cut, _ = JR_SESS[g]
    if now.timestamp() - t0 > (2400 if f == "15m" else 5400):
        return False         # the stock's bars were not refreshed recently (the rest of the Nifty 500 is refreshed in turns): no signal on an old price
    n, o = jr_loc(g, int(now.timestamp())), jr_loc(g, t0)
    return o.date() == n.date() and op <= (n.hour, n.minute) < cut and (o.hour, o.minute) < cut


def jr_load(days=None):
    JR.clear()
    try:
        names = sorted(n for n in os.listdir(JR_DIR) if n.endswith(".json"))
    except OSError:
        return
    for n in (names[-days:] if days else names):
        try:
            JR[n[:-5]] = json.load(open(os.path.join(JR_DIR, n), encoding="utf-8"))
        except Exception:
            pass


def jr_save():
    os.makedirs(JR_DIR, exist_ok=True)
    for day in JR_DIRTY:
        with open(os.path.join(JR_DIR, day + ".json"), "w", encoding="utf-8") as fh:
            json.dump(JR[day], fh, separators=(",", ":"))
    JR_DIRTY.clear()


def jr_all():
    return [e for day in sorted(JR) for e in JR[day]]


_HLM = {"d": None}


def jr_orphan_price(e):
    """Last price for a coin whose stats row is gone, from Hyperliquid's public price list (all main-exchange perpetuals). None if unavailable."""
    if e.get("g") != "Crypto" or FIX:
        return None
    try:
        if _HLM["d"] is None:
            _HLM["d"] = hl_post({"type": "allMids"}, tries=2)
        v = _HLM["d"].get(str(e.get("sym") or e["key"]).upper()) or _HLM["d"].get(str(e["key"]))
        return float(v) if v and float(v) > 0 else None
    except Exception:
        return None


def jr_update(frames, now):
    """Close journal entries that hit their stop or target or reached their horizon, then open entries for today's signals."""
    ts_now = int(now.timestamp())
    for day, lst in JR.items():
        for e in lst:
            if e["st"] != "open":
                continue
            r = (ROWS.get(e["f"]) or {}).get(e["key"])
            bar = LRN_BARSEC[e["f"]]
            if not r or not r.get("price"):
                if e["g"] in JR_SESS and e["f"] in JR_INTRA and ts_now >= jr_sess_end(e["g"], e["t0"]) + 3600:
                    e["st"] = "void"; e["t1"] = ts_now; JR_DIRTY.add(day)
                    continue
                age = ts_now - e["t0"]
                if age >= (LRN_H + 1) * bar:
                    # no stats row any more (for example a coin that left the tracked list): close it at the exchange's last price, else void
                    pxo = jr_orphan_price(e)
                    if pxo:
                        Ro = max(-JR_STOP, min(JR_TARGET, e["d"] * (pxo - e["px"]) / e["risk"]))
                        e.update(st="time", t1=ts_now, px1=pxo, R=round(Ro, 2)); JR_DIRTY.add(day)
                        continue
                    if age >= (LRN_H + 3) * bar:
                        e["st"] = "void"; e["t1"] = ts_now; JR_DIRTY.add(day)
                        continue
                if ts_now - e["t0"] > JR_VOID * LRN_H * bar:
                    e["st"] = "void"; e["t1"] = ts_now; JR_DIRTY.add(day)
                continue
            px, t = r["price"], r.get("t") or ts_now
            R = e["d"] * (px - e["px"]) / e["risk"]
            e["mfe"], e["mae"] = round(max(e["mfe"], R), 2), round(min(e["mae"], R), 2)
            el = (t - e["t0"]) / bar
            if el < LRN_H and (ts_now - e["t0"]) / bar >= (LRN_H if ts_now - t <= 1.6 * bar else LRN_H + 1):
                el = LRN_H      # the price feed is behind, but the horizon (plus one bar of grace) has passed on the clock: close it at the last known price
            eod = e["g"] in JR_SESS and e["f"] in JR_INTRA
            sess_end = jr_sess_end(e["g"], e["t0"]) if eod else 0
            eod = eod and ts_now >= sess_end
            if eod:
                # square-off time reached: the trade ends at the price of the bar that holds that moment (else the last price)
                dl = r.get("dlo") or []
                sq = dl[3] if len(dl) > 3 and dl[3] and dl[2] and jr_loc(e["g"], dl[2]).date() == jr_loc(e["g"], e["t0"]).date() else None
                pxx = sq if sq else px
                Rx = e["d"] * (pxx - e["px"]) / e["risk"]
                e.update(st="eod", t1=min(t, sess_end) if not sq else sess_end, px1=pxx, R=round(Rx, 2))
            elif R <= -JR_STOP:
                e.update(st="stop", t1=t, px1=px, R=-JR_STOP)
            elif R >= JR_TARGET:
                e.update(st="target", t1=t, px1=px, R=JR_TARGET)
            elif el >= LRN_H:
                e.update(st="time", t1=t, px1=px, R=round(R, 2))
            elif ts_now - e["t0"] > JR_VOID * LRN_H * bar:
                e.update(st="void", t1=ts_now)
            JR_DIRTY.add(day)   # the running best and worst are saved too
    openk = {(e["f"], e["key"], e["d"], e["src"]) for lst in JR.values() for e in lst if e["st"] == "open"}
    lastk = {}
    for lst in JR.values():
        for e in lst:
            lastk[(e["f"], e["key"], e["d"], e["src"])] = max(e["t0"], lastk.get((e["f"], e["key"], e["d"], e["src"]), 0))
    day = (now + IST).strftime("%Y-%m-%d")
    new = []
    for f in frames:
        if f not in LRN_WIN:
            continue
        for r in lrn_signals(f):
            e = r["sig_e"]
            new.append((f, r, "pattern", r["sig_dir"], lrn_sig_label(r),
                        f'Across {r["g"]} assets this pattern was followed by a move {"up" if r["sig_dir"] > 0 else "down"} in {round(e["win"] * 100)}% of {e["n"]} recent '
                        f'cases over {LRN_H} bars (average {e["m"]:+.2f} normal swings), in both the older and the newest part of the recent window.'))
        for r, rule in mv_precursors(f):
            if rule.get("lean"):
                cs = "; ".join(PC_TXT[c] for c in rule["conds"])
                new.append((f, r, "study", rule["lean"], cs, f"Big-move study: when this setup showed ({cs}), a big move was more likely than normal; "
                            f"the side is taken from how past big moves from this setup split between up and down."))
    for f, r, src, d, pat, why in new:
        vf = r.get("vf")
        if not vf or not vf[1] or not r.get("price"):
            continue
        k = (f, r["key"], d, src)
        t0 = r.get("t") or ts_now
        if not jr_intra_ok(r["g"], f, t0, now):
            continue
        if k in openk or t0 - lastk.get(k, 0) < LRN_H * LRN_BARSEC[f]:
            continue
        risk = r["price"] * vf[1] / 1e4 * LRN_H ** 0.5 * JR_STOP
        if risk <= 0:
            continue
        n = sum(len(v) for v in JR.values()) + 1
        JR.setdefault(day, []).append({"id": f"{day}-{n}", "f": f, "key": r["key"], "name": r["name"], "g": r["g"], "src": src, "pat": pat, "why": why, "d": d,
                                       "t0": t0, "px": r["price"], "stop": r["price"] - d * risk, "tgt": r["price"] + d * risk * JR_TARGET / JR_STOP,
                                       "risk": risk, "st": "open", "t1": None, "px1": None, "R": None, "mfe": 0.0, "mae": 0.0})
        openk.add(k); JR_DIRTY.add(day)
    jr_save()


def jr_stat(es):
    c = [e for e in es if e["st"] in ("stop", "target", "time", "eod")]
    if not c:
        return {"n": 0, "open": sum(1 for e in es if e["st"] == "open")}
    w = [e for e in c if e["R"] > 0]
    gain, loss = sum(e["R"] for e in c if e["R"] > 0), -sum(e["R"] for e in c if e["R"] < 0)
    return {"n": len(c), "win": len(w) / len(c), "avg": sum(e["R"] for e in c) / len(c), "tot": sum(e["R"] for e in c),
            "pf": (gain / loss) if loss else None, "tgt": sum(1 for e in c if e["st"] == "target"), "stp": sum(1 for e in c if e["st"] == "stop"),
            "open": sum(1 for e in es if e["st"] == "open"), "rr": (gain / len(w)) / (loss / (len(c) - len(w))) if w and len(c) > len(w) and loss else None}


def jr_price(e, x):
    """Price with enough decimals that stop, entry and target stay distinguishable (currencies and small coins need 4 to 6)."""
    cur = "\u20b9" if e["g"] == "India" else "$" if e["g"] in ("US", "Crypto") else ""
    d = 2 if (e["g"] in ("India", "US") or x >= 10) else 4 if x >= 1 else 6
    return f"{cur}{x:,.{d}f}"


JR_ST = {"open": "Running", "stop": "Stopped out", "target": "Target hit", "time": "Closed at horizon", "eod": "Squared off at close", "void": "Void (never scored)"}


def jr_trades(es, FL, running=False):
    """A readable table of journal entries: when, what and why, the three prices, and the state."""
    if not es:
        return '<p class="mut">' + ("No signal is running right now." if running else "None.") + '</p>'
    rows = ""
    for e in es:
        t0 = datetime.fromtimestamp(e["t0"], timezone.utc) + IST
        r = (ROWS.get(e["f"]) or {}).get(e["key"])
        if e["st"] == "open":
            if r and r.get("price"):
                R = e["d"] * (r["price"] - e["px"]) / e["risk"]
                state = (f'<b>Running</b><div class="mut">now {esc(jr_price(e, r["price"]))}, {R:+.2f}R</div>')
            else:
                state = "<b>Running</b>"
            until = datetime.fromtimestamp(e["t0"] + LRN_H * LRN_BARSEC[e["f"]], timezone.utc) + IST
            if e["g"] in JR_SESS and e["f"] in JR_INTRA:
                until = min(until, datetime.fromtimestamp(jr_sess_end(e["g"], e["t0"]), timezone.utc) + IST)
            state += (f'<div class="mut jrcl" data-u="{int(until.timestamp())}">closes by about {until.strftime("%d %b %H:%M IST" if e["f"] not in ("1d", "1w") else "%d %b")} if no level is hit</div>')
        else:
            state = (f'<b>{esc(JR_ST[e["st"]])}</b>' + ("" if e["R"] is None else f' <b>{e["R"]:+.2f}R</b>') +
                     ("" if e["px1"] is None else f'<div class="mut">out {esc(jr_price(e, e["px1"]))}</div>'))
        why = e.get("why") or f'Pattern: {e["pat"]}.'
        rows += (f'<tr data-g="{esc(e["g"])}"><td>{esc(t0.strftime("%d %b %H:%M"))} IST<div class="mut">{esc(FL[e["f"]])}</div></td>'
                 f'<td>{esc(e["name"])}<span class="bdg">{esc(e["g"])}</span><div class="mut"><b>{"Big-move study" if e["src"] != "pattern" else "Pattern" if e["pat"].startswith("Early") else "Winning pattern"}:</b> {esc(e["pat"])}</div>'
                 f'<div class="mut">{esc(why)}</div></td>'
                 f'<td><b>{"Buy" if e["d"] > 0 else "Sell"}</b><div class="mut">Entry {esc(jr_price(e, e["px"]))}<br>Stop {esc(jr_price(e, e["stop"]))}<br>Target {esc(jr_price(e, e["tgt"]))}</div></td>'
                 f'<td>{state}</td></tr>')
    return ('<div class="lst"><table><thead><tr><th>Opened (IST)</th><th>Asset and logic</th><th>Trade</th><th>State</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div><p class="mut jn0" hidden>None for this market.</p>')


def jr_dur(sec):
    m = max(int(sec // 60), 0)
    return f"{m} min" if m < 90 else f"{m // 60} h {m % 60:02d} min" if m < 2880 else f"{m // 1440} days"


def jr_done(es, FL):
    """Journal of finished trades: what was triggered, when, at what entry, when and where it ended, and the result."""
    es = [e for e in es if e["st"] in ("stop", "target", "time", "eod", "void")]
    if not es:
        return '<p class="mut">No trade has finished yet.</p>'
    rows = ""
    for e in sorted(es, key=lambda e: -(e["t1"] or e["t0"])):
        t0 = datetime.fromtimestamp(e["t0"], timezone.utc) + IST
        t1 = datetime.fromtimestamp(e["t1"], timezone.utc) + IST if e["t1"] else None
        if e["st"] == "void" or e["R"] is None:
            res, ex = "<b>Void</b><div class='mut'>never scored</div>", '<span class="mut">n/a</span>'
        else:
            mv = e["d"] * (e["px1"] - e["px"]) / e["px"] * 100
            cls = "up" if e["R"] > 0 else "down"
            res = f'<b class="{cls}">{e["R"]:+.2f}R</b><div class="mut">{mv:+.2f}% on the price</div>'
            ex = (f'{esc(jr_price(e, e["px1"]))}<div class="mut">{esc(t1.strftime("%d %b %H:%M"))} IST<br>{esc(JR_ST[e["st"]])}</div>')
        dur = jr_dur(e["t1"] - e["t0"]) if e["t1"] else ""
        rows += (f'<tr data-g="{esc(e["g"])}"><td>{esc(e["name"])}<span class="bdg">{esc(e["g"])}</span><div class="mut">{esc(FL[e["f"]])}: {esc(e["pat"])}</div></td>'
                 f'<td><b>{"Buy" if e["d"] > 0 else "Sell"}</b></td>'
                 f'<td>{esc(jr_price(e, e["px"]))}<div class="mut">{esc(t0.strftime("%d %b %H:%M"))} IST</div><div class="mut">stop {esc(jr_price(e, e["stop"]))}<br>target {esc(jr_price(e, e["tgt"]))}</div></td>'
                 f'<td>{ex}</td><td>{res}<div class="mut">held {esc(dur)}</div></td></tr>')
    return ('<div class="lst"><table><thead><tr><th>Asset</th><th>Side</th><th>Entry (price, time IST)</th><th>Exit (price, time IST)</th><th>Result</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div><p class="mut jn0" hidden>None for this market.</p>')


def jr_fragment(now):
    es = jr_all()
    if not es:
        return ('<p class="mut">The journal is empty so far. Every signal from a winning pattern, and every direction call from the big-move study, '
                'is recorded here the moment it appears, with its entry price, stop, target and what happened next.</p>')
    FL = {x[0]: x[1] for x in MV_FRAMES}
    MK = ("all", "India", "US", "Crypto", "Global")
    head = '<tr><th></th><th class="n">Finished</th><th class="n">Right way</th><th class="n">Average</th><th class="n">Total</th><th class="n">Profit factor</th></tr>'

    def srow(name, sub):
        s = jr_stat(sub)
        if not s["n"]:
            return f'<tr><td>{esc(name)}</td><td class="n" colspan="5">{s["open"]} open, none finished yet</td></tr>'
        return (f'<tr><td>{esc(name)}</td><td class="n">{s["n"]}</td><td class="n">{round(s["win"] * 100)}%</td><td class="n">{s["avg"]:+.2f}R</td>'
                f'<td class="n">{s["tot"]:+.1f}R</td><td class="n">{"n/a" if s["pf"] is None else f"{s['pf']:.2f}"}</td></tr>')

    def acc(sub):
        """Summary and accuracy tables for one market selection."""
        a = jr_stat(sub)
        summ = ("No trade has finished yet." if not a["n"] else
                f'{a["n"]} finished: {round(a["win"] * 100)}% moved the right way, average {a["avg"]:+.2f}R, total {a["tot"]:+.1f}R '
                f'({a["tgt"]} hit target, {a["stp"]} stopped out). {a["open"]} still open.')
        by_f = "".join(srow(FL[f], [e for e in sub if e["f"] == f]) for f in LRN_WIN if any(e["f"] == f for e in sub))
        by_s = "".join(srow(n, [e for e in sub if e["src"] == s_]) for s_, n in (("pattern", "Winning-pattern signals"), ("study", "Big-move study calls")) if any(e["src"] == s_ for e in sub))
        pats = {}
        for e in sub:
            pats.setdefault(e["pat"], []).append(e)
        by_p = "".join(srow(p_, v) for p_, v in sorted(pats.items(), key=lambda kv: -len(kv[1]))[:12])
        tb = lambda t, rows: f'<h3>{t}</h3><div class="lst"><table><thead>{head}</thead><tbody>{rows or "<tr><td colspan=6 class=mut>Nothing yet.</td></tr>"}</tbody></table></div>'
        return summ, tb("Accuracy by source", by_s) + tb("By time frame", by_f) + tb("By pattern", by_p)
    days = {}
    for dk in sorted(JR):
        for e in JR[dk]:
            if e["st"] in ("stop", "target", "time", "eod"):
                days.setdefault(dk, []).append([dk, e["f"], e["g"], e["R"]])
    flat = [x for v in days.values() for x in v]
    tkey = (now + IST).strftime("%Y-%m-%d")
    today = sorted(JR.get(tkey, []), key=lambda e: -e["t0"])
    running = sorted([e for e in es if e["st"] == "open"], key=lambda e: -e["t0"])
    sums, accs, tsums = "", "", ""
    for m in MK:
        sub = es if m == "all" else [e for e in es if e["g"] == m]
        tsub = today if m == "all" else [e for e in today if e["g"] == m]
        hid = "" if m == "all" else " hidden"
        sm, tables = acc(sub)
        ts = jr_stat(tsub)
        tsm = ("No trade has finished today yet." if not ts["n"] else
               f'{ts["n"]} finished today: {round(ts["win"] * 100)}% moved the right way, average {ts["avg"]:+.2f}R, total {ts["tot"]:+.1f}R.')
        sums += f'<p data-am="{m}"{hid}><b>{sm}</b></p>'
        tsums += f'<p data-am="{m}"{hid}><b>{tsm}</b> {len(tsub)} signals were triggered today in all.</p>'
        accs += f'<div data-am="{m}"{hid}>{tables}</div>'
    daily = (f'<h3>Day by day</h3><p class="mut">Accuracy and reward for risk for every day, by the day each trade was opened. It follows the market chosen at the top; pick a time frame here.</p>'
             f'<div class="tc jf"><span class="mut">Time frame</span> <button data-t="all" class="on">All</button>'
             + "".join(f'<button data-t="{f}">{esc(FL[f])}</button>' for f in LRN_WIN) + '</div>'
             f'<div id="jrd" data-d="{esc(json.dumps(flat, separators=(",", ":")))}"></div>')
    prev = sorted((d for d in JR if d != tkey), reverse=True)[:60]
    sel = ('<select id="jrsel"><option value="">Choose a day</option>' + "".join(
        f'<option value="{d}">{esc(datetime.strptime(d, "%Y-%m-%d").strftime("%a %d %b %Y"))}: {len(JR[d])} trades</option>' for d in prev) + '</select>')
    hist = (f'<h2 id="prevdays">Previous days</h2><p class="mut">Pick a day to see every trade triggered that day: the stock, the entry price and time, the exit price and time, and the result.</p>{sel}<div id="jrday"></div>')
    dl = ('<details class="jrdl"><summary>Download any day, or the full journal</summary><p>'
          f'<a href="{url("journal/journal.csv")}" download>Full journal (every day since the start)</a> &middot; '
          f'<a href="{url("journal/summary.csv")}" download>Daily summary by market and time frame</a></p><p>'
          + " ".join(f'<a href="{url("journal/days/" + d + ".csv")}" download>{d}</a>' for d in sorted(JR, reverse=True)) + '</p></details>')
    nav = (f'<p class="jrnav"><a href="{url("journal/journal.csv")}" download><b>Download journal.csv</b></a> (every trade, opens in Excel) &nbsp; <a href="{url("journal/momentum/")}"><b>Momentum journal</b></a> (4% movers) &nbsp; Jump to: <a href="#prevdays">Previous days</a> <a href="#running">Running now</a> <a href="#fintoday">Finished today</a> '
           '<a href="#daybyday">Day by day</a> <a href="#acc">Accuracy by market</a></p>')
    cnt = {f: sum(1 for e in JR.get(tkey, []) if e["f"] == f) for f in LRN_WIN}
    tfl = '<p class="mut">Signals issued today by time frame: ' + ", ".join(f"{f} {n}" for f, n in cnt.items()) + ".</p>"
    top = (f'{nav}{dl}{hist}<h2 id="running">Running now <span class="cn"></span></h2>{tfl}<p class="mut">Signals that are open at this moment. Each shows how it was entered, where the stop and target are, '
           f'and why the signal was issued.</p>{jr_trades(running[:200], FL, True)}'
           '<script>(function(){function f(){var n=Date.now()/1000;document.querySelectorAll(".jrcl").forEach(function(d){if(+d.getAttribute("data-u")<n-60){d.textContent="Close time has passed. It is settled at the next refresh (about every 15 minutes).";var b=d.parentNode.querySelector("b");if(b&&b.textContent==="Running")b.textContent="Settling"}})}f();setInterval(f,30000)})()</script>'
           f'<h2 id="fintoday">Finished trades today, {esc(datetime.strptime(tkey, "%Y-%m-%d").strftime("%a %d %b"))} <span class="cn"></span></h2>{tsums}{jr_done(today, FL)}')
    daily = daily.replace('<h3>Day by day</h3>', '<h3 id="daybyday">Day by day</h3>', 1)
    accs = '<span id="acc"></span>' + accs
    return (f'{sums}{top}{daily}<p class="mut">"R" is the amount risked on a trade: the stop sits 1 normal swing away, the target {JR_TARGET:g} swings away. '
            f'+1.5R means the target was hit, -1R the stop. Results use prices seen at each refresh (every 15 minutes at best), so a quick spike through a level can be missed. '
            f'No costs, slippage or taxes are included. A trade is closed after {LRN_H} bars if neither level was reached.</p>{accs}'
            f'<p class="mut">Last updated {esc(mv_stamp(now))}. Full history: <a href="{url("journal/journal.csv")}">journal.csv</a>.</p>')


def jr_write(now):
    """Fragment the page reads, plus a CSV of every entry for later study."""
    write("journal/fragment.html", jr_fragment(now))
    FL = {x[0]: x[1] for x in MV_FRAMES}
    for d in sorted(JR)[-61:]:
        es = sorted(JR[d], key=lambda e: -e["t0"])
        st = jr_stat(es)
        head = (f'<p><b>{len(es)} signals.</b> ' + ("None finished." if not st["n"] else
                f'{st["n"]} finished: {round(st["win"] * 100)}% moved the right way, average {st["avg"]:+.2f}R, total {st["tot"]:+.1f}R.') + '</p>')
        op = [e for e in es if e["st"] == "open"]
        head += f'<p><a href="{url("journal/days/" + d + ".csv")}" download>Download this day as CSV</a></p>'
        write(f"journal/d/{d}.html", head + jr_done(es, FL) + (f"<h3>Still running</h3>{jr_trades(op, FL, True)}" if op else ""))
    import csv, io
    hdr = ["id", "day_ist", "opened_ist", "weekday", "time_frame", "market", "asset", "source", "pattern", "direction", "entry", "stop", "target", "status",
           "closed_ist", "exit", "result_R", "pct_move", "minutes_held", "best_R", "worst_R", "why"]
    f_ = lambda t: "" if not t else (datetime.fromtimestamp(t, timezone.utc) + IST).strftime("%Y-%m-%d %H:%M")

    def row(e):
        o = datetime.fromtimestamp(e["t0"], timezone.utc) + IST
        pm = "" if not e.get("px1") else round(e["d"] * (e["px1"] - e["px"]) / e["px"] * 100, 3)
        mh = "" if not e.get("t1") else round((e["t1"] - e["t0"]) / 60)
        return [e["id"], o.strftime("%Y-%m-%d"), f_(e["t0"]), o.strftime("%a"), e["f"], e["g"], e["name"], e["src"], e["pat"], "buy" if e["d"] > 0 else "sell",
                e["px"], round(e["stop"], 6), round(e["tgt"], 6), e["st"], f_(e["t1"]), e["px1"] or "", "" if e["R"] is None else e["R"], pm, mh,
                e["mfe"], e["mae"], e.get("why", "")]

    def csv_text(es):
        b = io.StringIO()
        w = csv.writer(b)
        w.writerow(hdr)
        for e in es:
            w.writerow(row(e))
        return b.getvalue()

    master = csv_text(jr_all())                     # every trade since the journal began
    write("journal/journal.csv", master)
    for d in sorted(JR):                            # one file per day, kept for every day
        write(f"journal/days/{d}.csv", csv_text(sorted(JR[d], key=lambda e: e["t0"])))
    # one line per day, market and time frame: the numbers to study later
    b = io.StringIO()
    w = csv.writer(b)
    w.writerow(["day_ist", "market", "time_frame", "signals", "finished", "target_hit", "stopped", "win_rate_pct", "avg_R", "total_R", "profit_factor"])
    for d in sorted(JR):
        for m in ("All", "India", "US", "Crypto", "Global"):
            for f in ("All",) + tuple(LRN_WIN):
                sub = [e for e in JR[d] if (m == "All" or e["g"] == m) and (f == "All" or e["f"] == f)]
                if not sub:
                    continue
                st = jr_stat(sub)
                w.writerow([d, m, f, len(sub), st["n"], st.get("tgt", 0), st.get("stp", 0), round(st["win"] * 100, 1) if st["n"] else "",
                            round(st["avg"], 3) if st["n"] else "", round(st["tot"], 2) if st["n"] else "", round(st["pf"], 2) if st.get("pf") else ""])
    summ = b.getvalue()
    write("journal/summary.csv", summ)
    # permanent copies inside the repository (data/journal) for later studies and other tools
    try:
        os.makedirs(JR_DIR, exist_ok=True)
        for name, txt in (("master.csv", master), ("summary.csv", summ)):
            with open(os.path.join(JR_DIR, name), "w", encoding="utf-8", newline="") as fh:
                fh.write(txt)
        with open(os.path.join(JR_DIR, "README.txt"), "w", encoding="utf-8") as fh:
            fh.write(JR_README)
    except OSError as e:
        print("[journal] could not save permanent copies:", e, file=sys.stderr)


JR_README = """SIGNAL JOURNAL: DATA GUIDE
YYYY-MM-DD.json  one file per day (IST), the permanent record. Never edited by hand.
master.csv       every trade since the journal began, rebuilt on each refresh from the daily files.
summary.csv      one line per day, market and time frame: signals, finished, target hit, stopped, win rate, average R, total R, profit factor.
The website also offers each day as a CSV (journal/days/DATE.csv).
Columns: id, day_ist, opened_ist, weekday, time_frame, market, asset, source, pattern, direction (buy/sell), entry, stop, target,
status (open, stop, target, time, eod = squared off at 3:10 pm IST for India, 4:00 pm New York for US, void), closed_ist, exit, result_R, pct_move (in the trade direction), minutes_held, best_R, worst_R,
why (the logic that issued the signal). R = reward for risk: -1 is the stop, +1.5 the target. All times are Indian Standard Time.
Rules: stop = 1 normal swing, target = 1.5 swings, a trade closes at stop, target or after 3 bars; unscored after 10 horizons = void.
Intraday signals (15m, 1h, 4h) for Indian and US stocks are issued only until 2 hours before the close (1:30 pm IST; 2:00 pm New York) and closed at the square-off time (3:10 pm IST; 4:00 pm New York), status eod.
A statistical record, not advice.
"""


# ---------------------------------------------------------------- momentum journal: stocks that moved 4% from the day's low or high
MO_DIR = os.path.join(DATA, "momentum")
MO_CLOSE = {"India": (15, 30), "US": (16, 0)}     # full market close, local time: the day's final price is taken from here
MO = {}                                            # day -> list of entries
MO_DIRTY = set()
MO_KIND = {"rise": "Rebound from the low", "fall": "Plunge from the high"}


def mo_load():
    MO.clear()
    try:
        for n in sorted(os.listdir(MO_DIR)):
            if n.endswith(".json"):
                MO[n[:-5]] = json.load(open(os.path.join(MO_DIR, n), encoding="utf-8"))
    except OSError:
        pass


def mo_save():
    if not MO_DIRTY:
        return
    os.makedirs(MO_DIR, exist_ok=True)
    for d in MO_DIRTY:
        with open(os.path.join(MO_DIR, d + ".json"), "w", encoding="utf-8") as fh:
            json.dump(MO.get(d, []), fh, separators=(",", ":"))
    MO_DIRTY.clear()


def mo_all():
    return sorted((e for lst in MO.values() for e in lst), key=lambda e: (e["day"], e["t0"]))


def mo_update(now):
    """Record every Indian or US stock the first time it is LOW_MOVE percent above its day low (rebound) or below its day high (plunge),
    then follow it until the close: where it went after the trigger and where it finished."""
    ts_now = int(now.timestamp())
    rows = [r for r in ROWS["15m"].values() if r["g"] in ("India", "US") and r.get("dlo") and r.get("price")]
    byk = {r["key"]: r for r in rows}
    seen = {(e["day"], e["key"], e["kind"]) for lst in MO.values() for e in lst}
    for r in rows:
        lo, hi, st = r["dlo"][0], r["dlo"][1], r["dlo"][2]
        sday = jr_loc(r["g"], st).date()
        if not FIX and sday != jr_loc(r["g"], ts_now).date():
            continue                                  # the last session is not today's: nothing new to record
        day = sday.isoformat()
        px = r["price"]
        for kind, mv in (("rise", (px / lo - 1) * 100 if lo > 0 else 0), ("fall", (hi - px) / hi * 100 if hi > 0 else 0)):
            if mv >= LOW_MOVE and (day, r["key"], kind) not in seen:
                n = sum(len(v) for v in MO.values()) + 1
                MO.setdefault(day, []).append({"id": f"M{day}-{n}", "day": day, "g": r["g"], "key": r["key"], "name": r["name"], "cur": r["cur"], "kind": kind,
                                               "t0": r.get("t") or ts_now, "px0": px, "ref": lo if kind == "rise" else hi, "mv0": round(mv, 2),
                                               "px": px, "chg": 0.0, "best": 0.0, "worst": 0.0, "rng": round((hi / lo - 1) * 100, 2) if lo > 0 else 0,
                                               "cpx": None, "cchg": None, "fin": False})
                seen.add((day, r["key"], kind)); MO_DIRTY.add(day)
    for day, lst in MO.items():
        for e in lst:
            if e["fin"]:
                continue
            r = byk.get(e["key"])
            cl = MO_CLOSE[e["g"]]
            l = jr_loc(e["g"], ts_now)
            over = l.date().isoformat() > day or (l.date().isoformat() == day and (l.hour, l.minute) >= cl)
            if r and r["dlo"] and jr_loc(e["g"], r["dlo"][2]).date().isoformat() == day:
                px = r["price"]
                e["px"] = px
                e["chg"] = round((px / e["px0"] - 1) * 100, 2)
                e["best"], e["worst"] = max(e["best"], e["chg"]), min(e["worst"], e["chg"])
                lo, hi = r["dlo"][0], r["dlo"][1]
                e["rng"] = round((hi / lo - 1) * 100, 2) if lo > 0 else e["rng"]
            if over or FIX and False:
                e.update(fin=True, cpx=e["px"], cchg=e["chg"])
            MO_DIRTY.add(day)
    mo_save()


def mo_current(markets=("India", "US"), today_only=True):
    """Stocks that are right now LOW_MOVE percent above their day low / below their day high, from the latest 15-minute bars.
    Each item: (move %, row, low, high, open, previous close)."""
    ts_now = int(time.time())
    rise, fall = [], []
    for r in ROWS.get("15m", {}).values():
        d_ = r.get("dlo")
        if not (d_ and r.get("price") and r["g"] in markets and d_[0] > 0 and d_[1] > 0):
            continue
        if today_only and not FIX and jr_loc(r["g"], d_[2]).date() != jr_loc(r["g"], ts_now).date():
            continue
        if time.time() - (r.get("t") or 0) > 3 * 86400:
            continue
        item = lambda mv: (mv, r, d_[0], d_[1], d_[4] if len(d_) > 4 else None, d_[5] if len(d_) > 5 else None)
        up = (r["price"] / d_[0] - 1) * 100
        dn = (d_[1] - r["price"]) / d_[1] * 100
        if up >= LOW_MOVE:
            rise.append(item(up))
        if dn >= LOW_MOVE:
            fall.append(item(dn))
    rise.sort(key=lambda x: -x[0])
    fall.sort(key=lambda x: -x[0])
    return rise, fall


def mo_live_table(items, kind):
    """Full detail for the journal page: last price, today's open, high, low and the previous close."""
    if not items:
        return '<p class="mut">No stock is at this level right now.</p>'
    out = ""
    for mv, r, lo, hi, op, pc in items:
        c = r["cur"]
        f = lambda x: "-" if x is None else f"{c}{x:,.2f}"
        nm = f'<a href="{url(r["slug"] + "-today/")}">{esc(r["name"])}</a>' if r.get("slug") else esc(r["name"])
        chg = (r["price"] / pc - 1) * 100 if pc else None
        cls = "up" if chg and chg > 0 else "down" if chg and chg < 0 else ""
        out += (f'<tr data-g="{esc(r["g"])}"><td><b>{nm}</b><div class="mut">{esc(r["g"])}</div></td>'
                f'<td class="n"><b>{c}{r["price"]:,.2f}</b><div class="{cls}">{"" if chg is None else format(chg, "+.2f") + "% on prev. close"}</div></td>'
                f'<td class="n">{f(op)}</td><td class="n">{f(hi)}</td><td class="n">{f(lo)}</td><td class="n">{f(pc)}</td>'
                f'<td class="n {"up" if kind == "rise" else "down"}"><b>{"+" if kind == "rise" else "-"}{mv:.1f}%</b><div class="mut">from day {"low" if kind == "rise" else "high"}</div></td></tr>')
    return ('<div class="lst"><table><thead><tr><th>Stock</th><th class="n">Last price</th><th class="n">Open</th><th class="n">High</th><th class="n">Low</th>'
            '<th class="n">Previous close</th><th class="n">Move</th></tr></thead>'
            f'<tbody>{out}</tbody></table></div>')


def mo_rows_html(es):
    if not es:
        return '<p class="mut">None yet today.</p>'
    out = ""
    for e in sorted(es, key=lambda e: -e["t0"]):
        t = (datetime.fromtimestamp(e["t0"], timezone.utc) + IST).strftime("%d %b %H:%M")
        cls = "up" if e["chg"] > 0 else "down" if e["chg"] < 0 else ""
        c = e["cur"]
        out += (f'<tr data-g="{esc(e["g"])}"><td><b>{esc(e["name"])}</b><div class="mut">{esc(e["g"])}</div></td><td>{t} IST</td>'
                f'<td>{c}{e["px0"]:,.2f}<div class="mut">{"low" if e["kind"] == "rise" else "high"} {c}{e["ref"]:,.2f}, {e["mv0"]:+.1f}%</div></td>'
                f'<td>{c}{e["px"]:,.2f}<div class="{cls}">{e["chg"]:+.2f}% since</div></td><td>{e["best"]:+.2f}% / {e["worst"]:+.2f}%</td>'
                f'<td>{"Final " + format(e["cchg"], "+.2f") + "%" if e["fin"] else "Live"}</td></tr>')
    return ('<div class="lst"><table><thead><tr><th>Stock</th><th>Triggered</th><th>Price at trigger</th><th>Now</th><th>Best / worst after</th><th>State</th></tr></thead>'
            f'<tbody>{out}</tbody></table></div>')


def mo_fragment(now):
    days = {jr_loc("India", int(now.timestamp())).date().isoformat(), jr_loc("US", int(now.timestamp())).date().isoformat()}
    cur = [e for d in days for e in MO.get(d, [])]
    rise, fall = mo_current()
    h = (f'<h2>Right now: up {LOW_MOVE:g}% or more from the day low ({len(rise)})</h2>' + mo_live_table(rise, "rise") +
         f'<h2>Right now: down {LOW_MOVE:g}% or more from the day high ({len(fall)})</h2>' + mo_live_table(fall, "fall") +
         '<p class="mut">These lists are the stocks at this level at the last update, for Indian and US stocks, so a stock drops off when it moves back. '
         'The record below keeps every stock the first time it crossed, even if it later came back.</p>')
    for k, ttl in (("rise", f"Stocks that moved {LOW_MOVE:g}% or more up from their intraday low"), ("fall", f"Stocks that plunged {LOW_MOVE:g}% or more from their intraday high")):
        es = [e for e in cur if e["kind"] == k]
        h += f'<h2>Recorded today: {esc(ttl[0].lower() + ttl[1:])} ({len(es)})</h2>' + mo_rows_html(es)
    # one line per finished day, for the study
    rows = ""
    for d in sorted(MO, reverse=True)[:60]:
        for k in ("rise", "fall"):
            es = [e for e in MO[d] if e["kind"] == k]
            if not es:
                continue
            f_ = [e for e in es if e["fin"]]
            avg = sum(e["cchg"] for e in f_) / len(f_) if f_ else None
            up = sum(1 for e in f_ if e["cchg"] > 0)
            rows += (f'<tr><td>{d}</td><td>{esc(MO_KIND[k])}</td><td>{len(es)}</td><td>{len(f_)}</td><td>{"" if avg is None else format(avg, "+.2f") + "%"}</td>'
                     f'<td>{"" if not f_ else str(round(up * 100 / len(f_))) + "%"}</td><td><a href="{url("journal/momentum/days/" + d + ".csv")}" download>CSV</a></td></tr>')
    h += ('<h2>Day by day</h2><p class="mut">After the trigger, did the stock keep going or give it back by the close? "Final" is the change from the trigger price to the last price of the session.</p>'
          '<div class="lst"><table><thead><tr><th>Day</th><th>Type</th><th>Stocks</th><th>Finished</th><th>Average final change</th><th>Closed higher than trigger</th><th>File</th></tr></thead>'
          f'<tbody>{rows or "<tr><td colspan=7 class=mut>Nothing recorded yet.</td></tr>"}</tbody></table></div>')
    return h + f'<p class="mut">Last updated {esc(mv_stamp(now))}.</p>'


MO_HDR = ["id", "day_local", "market", "asset", "type", "triggered_ist", "trigger_price", "reference_low_or_high", "move_at_trigger_pct", "latest_price",
          "change_since_trigger_pct", "best_after_pct", "worst_after_pct", "day_range_pct", "final_price", "final_change_from_trigger_pct", "finished"]

MO_README = """MOMENTUM JOURNAL: DATA GUIDE
Records every Indian or US stock the first time, in a session, it is 4% or more above its intraday low (type rise) or 4% or more below its intraday high (type fall).
YYYY-MM-DD.json  one file per session day (local market date), the permanent record.
master.csv       every entry since the start.   summary.csv  one line per day, market and type.
Columns: id, day_local, market, asset, type (rise or fall), triggered_ist, trigger_price, reference_low_or_high (the low for rise, the high for fall at the trigger),
move_at_trigger_pct, latest_price, change_since_trigger_pct, best_after_pct and worst_after_pct (best and worst change from the trigger price seen after it),
day_range_pct (session high over low), final_price and final_change_from_trigger_pct (at the close), finished (yes once the session has closed).
The trigger is noticed by a refresh that runs about every 15 minutes, so the trigger price is the price at that refresh. All times are IST. A study record, not advice.
"""


def mo_write(now):
    import csv, io
    write("journal/momentum/fragment.html", mo_fragment(now))

    def csv_text(es):
        b = io.StringIO()
        w = csv.writer(b)
        w.writerow(MO_HDR)
        for e in es:
            w.writerow([e["id"], e["day"], e["g"], e["name"], e["kind"], (datetime.fromtimestamp(e["t0"], timezone.utc) + IST).strftime("%Y-%m-%d %H:%M"), e["px0"],
                        e["ref"], e["mv0"], e["px"], e["chg"], e["best"], e["worst"], e["rng"], e["cpx"] if e["fin"] else "", e["cchg"] if e["fin"] else "", "yes" if e["fin"] else "no"])
        return b.getvalue()

    master = csv_text(mo_all())
    write("journal/momentum/momentum.csv", master)
    for d in sorted(MO):
        write(f"journal/momentum/days/{d}.csv", csv_text(sorted(MO[d], key=lambda e: e["t0"])))
    b = io.StringIO()
    w = csv.writer(b)
    w.writerow(["day_local", "market", "type", "stocks", "finished", "avg_move_at_trigger_pct", "avg_best_after_pct", "avg_worst_after_pct", "avg_final_change_pct", "closed_higher_pct"])
    for d in sorted(MO):
        for m in ("All", "India", "US"):
            for k in ("rise", "fall"):
                es = [e for e in MO[d] if e["kind"] == k and (m == "All" or e["g"] == m)]
                if not es:
                    continue
                f_ = [e for e in es if e["fin"]]
                av = lambda xs, key: round(sum(x[key] for x in xs) / len(xs), 2) if xs else ""
                w.writerow([d, m, k, len(es), len(f_), av(es, "mv0"), av(es, "best"), av(es, "worst"), av(f_, "cchg"), round(sum(1 for e in f_ if e["cchg"] > 0) * 100 / len(f_)) if f_ else ""])
    summ = b.getvalue()
    write("journal/momentum/summary.csv", summ)
    try:
        os.makedirs(MO_DIR, exist_ok=True)
        for name, txt in (("master.csv", master), ("summary.csv", summ), ("README.txt", MO_README)):
            with open(os.path.join(MO_DIR, name), "w", encoding="utf-8", newline="") as fh:
                fh.write(txt)
    except OSError as e:
        print("[momentum] could not save permanent copies:", e, file=sys.stderr)


def momentum_page(today):
    mo_load()
    body = (f'<h1>Momentum journal</h1><p class="mut">Every Indian or US stock that moved {LOW_MOVE:g}% or more from its intraday low (a rebound) or from its intraday high (a plunge) is recorded here the first time it happens, '
            f'then followed to the close. Nothing is edited afterwards. It is a record for study: it shows which fast movers kept going and which gave the move back. Not advice. All times are IST.</p>'
            f'<p><a href="{url("journal/momentum/momentum.csv")}" download><b>Download momentum.csv</b></a> (every stock since the start) &middot; '
            f'<a href="{url("journal/momentum/summary.csv")}" download>Daily summary</a> &middot; <a href="{url("journal/")}">Signal journal</a></p>'
            f'<div id="mo">{mo_fragment(datetime.now(timezone.utc))}</div>'
            f'{learn_box(("course", "book"), False, "Learn more: courses and books")}'
            f'<script>(function(){{var b="{esc(url(""))}",J=document.getElementById("mo");setInterval(function(){{if(document.hidden)return;fetch(b+"journal/momentum/fragment.html?v="+Date.now()).then(function(r){{return r.ok?r.text():""}}).then(function(h){{if(h)J.innerHTML=h}}).catch(function(){{}})}},120000)}})();</script>')
    return page(f"Momentum journal - {SITE}", "Stocks that moved 4% from their intraday low or high, recorded and followed to the close.", "journal/momentum/", body, today)



def journal_page(today):
    chips = "".join(f'<button data-gm="{m}"{" class=on" if m == "all" else ""}>{"All markets" if m == "all" else m}</button>' for m in ("all", "India", "US", "Crypto", "Global"))
    body = (f'<h1>Signal journal</h1><style>.jf button,.gf button{{font:inherit;font-size:.85rem;padding:4px 12px;border:1px solid var(--line);border-radius:16px;background:var(--card);color:var(--fg);cursor:pointer;margin:0 4px 6px 0}}.jf button.on,.gf button.on{{background:var(--acc);color:#fff;border-color:var(--acc)}}.gf{{position:sticky;top:0;z-index:15;background:var(--bg);padding:8px 0;border-bottom:1px solid var(--line)}}</style>'
            f'<p class="mut">All times on this page are Indian Standard Time (IST, UTC+5:30). Every signal shown under Movers is recorded here when it appears, with the entry price, a stop, a target and the result. '
            f'Nothing is deleted or edited afterwards, so this is an honest record of how the signals actually did. It is a statistical record, not advice or a promise of future results.</p>'
            f'<p class="mut"><b>Rules.</b> Intraday signals (15 min, 1 hour and 4 hours) for Indian and US stocks are issued only from the market open until 2 hours before the close (1:30 pm IST for India, 2:00 pm New York time for the US), and any of them still running is closed at the market close (3:10 pm IST, 4:00 pm New York time), so nothing is carried overnight. A signal appears only when its pattern is passing the winning test at that moment; if a time frame shows no signal, no pattern in it qualifies right now.</p>'
            f'<div class="gf"><span class="mut">Show my market:</span> {chips}</div>'
            f'<div id="jr">{jr_fragment(datetime.now(timezone.utc))}</div>'
            f'''<script>(function(){{var b="{esc(url(""))}",M="all",T="all",J=document.getElementById("jr"),G=document.querySelector(".gf"),DAY="";
try{{var sv=localStorage.getItem("jrm");if(sv)M=sv}}catch(e){{}}
function F(){{G.querySelectorAll("[data-gm]").forEach(function(x){{x.className=x.getAttribute("data-gm")===M?"on":""}});
J.querySelectorAll("tr[data-g]").forEach(function(r){{r.hidden=!(M==="all"||r.getAttribute("data-g")===M)}});
J.querySelectorAll("[data-am]").forEach(function(x){{x.hidden=x.getAttribute("data-am")!==M}});
J.querySelectorAll(".lst").forEach(function(w){{var rs=w.querySelectorAll("tr[data-g]");if(!rs.length)return;var k=0;rs.forEach(function(r){{if(!r.hidden)k++}});w.hidden=k===0;var n=w.nextElementSibling;if(n&&n.classList.contains("jn0"))n.hidden=k!==0;w.setAttribute("data-k",k)}});
J.querySelectorAll(".cn").forEach(function(c){{var w=c.parentNode.nextElementSibling,k=0;while(w&&w.tagName!=="H2"){{if(w.classList&&w.classList.contains("lst")&&w.hasAttribute("data-k"))k=+w.getAttribute("data-k");w=w.nextElementSibling}}c.textContent="("+k+")"}})}}
function R(){{var d=document.getElementById("jrd");if(!d)return;var a=[];try{{a=JSON.parse(d.getAttribute("data-d"))}}catch(e){{}}
J.querySelectorAll("[data-t]").forEach(function(x){{x.className=x.getAttribute("data-t")===T?"on":""}});
var g={{}};a.forEach(function(x){{if((M==="all"||x[2]===M)&&(T==="all"||x[1]===T))(g[x[0]]=g[x[0]]||[]).push(x[3])}});
var ks=Object.keys(g).sort().reverse().slice(0,60),h="";
ks.forEach(function(k){{var v=g[k],n=v.length,w=v.filter(function(r){{return r>0}}),l=v.filter(function(r){{return r<=0}}),sw=w.reduce(function(s,r){{return s+r}},0),sl=-l.reduce(function(s,r){{return s+r}},0),tot=sw-sl;
h+="<tr><td>"+k+"</td><td class='n'>"+n+"</td><td class='n'>"+Math.round(w.length/n*100)+"%</td><td class='n'>"+(tot/n>=0?"+":"")+(tot/n).toFixed(2)+"R</td><td class='n'>"+(tot>=0?"+":"")+tot.toFixed(1)+"R</td><td class='n'>"+(w.length&&l.length&&sl?(sw/w.length/(sl/l.length)).toFixed(2):"n/a")+"</td></tr>"}});
d.innerHTML=ks.length?"<div class='lst'><table><thead><tr><th>Day</th><th class='n'>Finished</th><th class='n'>Right way</th><th class='n'>Average</th><th class='n'>Total</th><th class='n'>Avg win / avg loss</th></tr></thead><tbody>"+h+"</tbody></table></div>":"<p class='mut'>No finished trades for this choice yet.</p>"}}
function Y(){{var s=document.getElementById("jrsel");if(!s)return;if(DAY)s.value=DAY;if(!DAY)return;fetch(b+"journal/d/"+DAY+".html?v="+Date.now()).then(function(r){{return r.ok?r.text():Promise.reject()}}).then(function(h){{var z=document.getElementById("jrday");if(z){{z.innerHTML=h;F()}}}}).catch(function(){{}})}}
function A(){{F();R()}}
G.addEventListener("click",function(e){{var x=e.target.closest("[data-gm]");if(!x)return;M=x.getAttribute("data-gm");try{{localStorage.setItem("jrm",M)}}catch(e){{}}A()}});
J.addEventListener("change",function(e){{if(e.target.id==="jrsel"){{DAY=e.target.value;var z=document.getElementById("jrday");if(!DAY&&z)z.innerHTML="";Y()}}}});
J.addEventListener("click",function(e){{var x=e.target.closest("button[data-t]");if(!x)return;T=x.getAttribute("data-t");R()}});
function l(){{if(document.hidden)return;fetch(b+"journal/fragment.html?v="+Date.now()).then(function(r){{return r.ok?r.text():Promise.reject()}}).then(function(h){{J.innerHTML=h;A();Y()}}).catch(function(){{}})}}A();setInterval(l,120000)}})();</script>'''
            f'<p class="note"><strong>Disclaimer:</strong> {esc(DISC_MARKET)}</p>')
    return page(f"Signal journal - {SITE}", "Every Movers signal with entry, stop, target and result, tracked automatically.", "journal/", body, today)


def mv_sig_row(r):
    e, up, ld = r["sig_e"], r["sig_dir"] > 0, r.get("sig_ld")
    live = f' Live record: {ld[1]} of {ld[0]} signals worked.' if ld and ld[0] else " Live record: none scored yet."
    return (f'<tr data-g="{esc(mv_g(r))}"><td>{mv_name(r)}<div class="mut">{mv_price(r)}</div>{mv_study(r)}</td>'
            f'<td>{esc(lrn_sig_label(r))}<div class="mut">Across {esc(r["g"])} assets this pattern was followed by a move '
            f'{"up" if up else "down"} in {round(e["win"] * 100)}% of {e["n"]} recent cases.{live}</div></td>'
            f'<td class="n">{pct_html(r["ret1"])}</td></tr>')


def lrn_board(f):
    """Scoreboard of every pattern variant: winning (issues signals), failing and unproven (study only), with what the study suggests."""
    recs = LRN.get(f) or {}
    if not recs:
        return '<p class="mut">The pattern study has not run on this time frame yet. It fills in at the next rebuild or live refresh.</p>'
    names = {"win": "Winning, issues signals", "fail": "Failing, study only", "open": "Unproven, study only", "few": "Too few cases"}
    rows, notes, auto = "", "", ""
    for g in ("India", "US", "Crypto", "Global"):
        rec = recs.get(g)
        if not rec:
            continue
        ev = {k: lrn_eval(x, rec.get("bars", 10), ":" in k) for k, x in rec["var"].items()}
        tok = g + (" FO" if g == "India" else "")
        for st in ("win", "fail"):
            lst = sorted([(k, e) for k, e in ev.items() if e["st"] == st], key=lambda ke: -ke[1]["t"] if st == "win" else ke[1]["t"])[:5]
            for k, e in lst:
                ld = LEDGER["done"].get(f"{f}|{g}|{k}")
                lv = f'{ld[1]} of {ld[0]}' if ld and ld[0] else "none yet"
                rows += (f'<tr data-g="{tok}"><td>{esc(g)}</td><td>{esc(lrn_label(k))}<div class="mut">{names[st]}</div></td><td class="n">{e["n"]}</td>'
                         f'<td class="n">{round(e["win"] * 100)}%</td><td class="n">{e["m"]:+.2f}</td><td class="n">{e["mo"]:+.2f} / {e["mn"]:+.2f}</td><td class="n">{lv}</td></tr>')
        nopen = sum(1 for e in ev.values() if e["st"] == "open")
        nfew = sum(1 for e in ev.values() if e["st"] == "few")
        auto += f'<li>{esc(g)}: {sum(1 for e in ev.values() if e["st"] == "win")} winning, {sum(1 for e in ev.values() if e["st"] == "fail")} failing, {nopen} unproven, {nfew} with too few cases.</li>'
        # what to improve: for each failing base pattern, the refinement that did best on the older part and was confirmed on the newest
        for k, e in ev.items():
            if e["st"] != "fail" or ":" in k:
                continue
            alt = [(a, ea) for a, ea in ev.items() if a.startswith(k + ":") and ea["st"] != "few" and ea["mo"] > 0]
            alt.sort(key=lambda ae: -ae[1]["mn"])
            why = ("It worked earlier in the window and failed in the newest bars, so conditions have changed." if e["mo"] > 0 > e["mn"]
                   else "It has been wrong throughout this window." if e["mo"] < 0 and e["mn"] < 0 else "It is only slightly negative.")
            fix = (f' Refinement being tested: {lrn_label(alt[0][0])} (older {alt[0][1]["mo"]:+.2f}, newest {alt[0][1]["mn"]:+.2f}, {alt[0][1]["n"]} cases). '
                   f'It issues signals only if it passes the winning test.') if alt and alt[0][1]["mn"] > 0 else " No refinement has helped yet."
            notes += f'<li data-g="{tok}"><b>{esc(g)}: {esc(lrn_label(k))}.</b> {why}{fix}</li>'
        # what came before the recent big moves
        n, up, dn = rec.get("n", 0), rec.get("up", 0), rec.get("dn", 0)
        for lab, tot, idx in (("up", up, 1), ("down", dn, 2)):
            if n < 100 or tot < 10:
                continue
            bests = []
            for p, o in rec["obs"].items():
                if p == "none" or o[0] < 20 or o[idx] < 6:
                    continue
                lift = (o[idx] / o[0]) / (tot / n)
                if lift >= 1.3:
                    bests.append((lift, p, o))
            for lift, p, o in sorted(bests, reverse=True)[:2]:
                auto += (f'<li data-g="{tok}">{esc(g)}: before big {lab} moves, "{esc(MV_PAT[p][0])}" was seen {lift:.1f} times more often than normal '
                         f'({o[idx]} of {tot} big {lab} moves).</li>')
    done = [(k, v) for k, v in LEDGER["done"].items() if k.startswith(f + "|")]
    nd, wd = sum(v[0] for k, v in done), sum(v[1] for k, v in done)
    pend = sum(1 for p in LEDGER["pend"] if p[0] == f)
    led = (f'<p>Signals issued on this time frame and scored in real time: {nd}' + (f', of which {wd} moved the right way ({round(wd / nd * 100)}%)' if nd else '') +
           f'. Waiting to be scored: {pend}.</p>')
    bars = next(iter(recs.values())).get("bars", 0)
    return (f'<details class="lrn"><summary>Pattern scoreboard and learning notes</summary>'
            f'<p class="mut">Every pattern is replayed on the last {bars} bars of every asset, and judged by what the next {LRN_H} bars did, in units of the asset\'s own normal swing. '
            f'A pattern issues signals only while it wins in both the older and the newest part of that window. Failing and unproven patterns never issue signals; '
            f'they are kept to learn from. Short windows are noisy and assets move together, so a winning pattern can stop working at any time.</p>'
            f'{led}<div class="lst"><table><thead><tr><th>Group</th><th>Pattern</th><th class="n">Cases</th><th class="n">Right way</th><th class="n">Average</th>'
            f'<th class="n">Older / newest</th><th class="n">Live check</th></tr></thead><tbody>{rows or "<tr data-g=\"x\"><td colspan=7>Nothing winning or failing clearly yet.</td></tr>"}</tbody></table></div>'
            f'<h4>What to improve</h4><ul>{notes or "<li>No pattern is clearly failing, so nothing to refine.</li>"}</ul>'
            f'<h4>What the study found</h4><ul>{auto}</ul></details>')


UNI_PATH = os.path.join(DATA, "india_universe.json")
UNI_N500 = ("https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
            "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv")
UNI_LOTS = ("https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv",)
UNI_NOT_STOCKS = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"}
_UNI = {"d": None}


def uni_parse_n500(text):
    import csv, io
    rd = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    hdr = {(h or "").strip().lower(): h for h in (rd.fieldnames or [])}
    cs, cn, ck = hdr.get("symbol"), hdr.get("company name"), hdr.get("series")
    if not cs:
        raise RuntimeError("unexpected columns: " + ", ".join(list(hdr)[:8]))
    out = []
    for r in rd:
        sym = (r.get(cs) or "").strip().upper()
        if not sym or (ck and (r.get(ck) or "EQ").strip().upper() not in ("EQ", "BE", "")):
            continue
        out.append([sym, ((r.get(cn) or sym) if cn else sym).strip()])
    return out


def uni_parse_lots(text):
    import csv, io
    out = []
    for row in csv.reader(io.StringIO(text.lstrip("\ufeff"))):
        if len(row) < 3:
            continue
        sym = row[1].strip().upper()
        lot = row[2].strip().replace(",", "")
        if sym and sym != "SYMBOL" and lot.isdigit() and sym not in UNI_NOT_STOCKS:
            out.append(sym)
    return out


def uni_refresh():
    """The Indian stock universe: every Nifty 500 stock and every stock that has futures and options (NSE lists), saved in data/.
    Checked at most every 3 days; when a list cannot be downloaded the last saved one (or the built-in list) is kept."""
    old = {}
    try:
        old = json.load(open(UNI_PATH, encoding="utf-8"))
    except Exception:
        pass
    today = (datetime.now(timezone.utc) + IST).date()
    try:
        if old.get("asof") and (today - date.fromisoformat(old["asof"])).days < 3 and old.get("n500") and old.get("fno"):
            _UNI["d"] = None
            return
    except Exception:
        pass
    new = {"asof": today.isoformat(), "n500": old.get("n500", []), "fno": old.get("fno", []), "err": []}
    for key, urls, fn in (("n500", UNI_N500, uni_parse_n500), ("fno", UNI_LOTS, uni_parse_lots)):
        for u in urls:
            try:
                got = fn(fo_download(u))
                if len(got) >= (100 if key == "n500" else 60):
                    new[key] = got
                    break
                new["err"].append(f"{key}: only {len(got)} rows")
            except Exception as e:
                new["err"].append(f"{key}: {str(e)[:60]}")
    if not (new["n500"] and new["fno"]):
        new["asof"] = old.get("asof", "")       # try again on the next run
    os.makedirs(DATA, exist_ok=True)
    with open(UNI_PATH, "w", encoding="utf-8") as f:
        json.dump(new, f, separators=(",", ":"))
    _UNI["d"] = None
    print(f"[universe] Nifty 500: {len(new['n500'])}, F&O stocks: {len(new['fno'])}" + (" | " + "; ".join(new["err"]) if new["err"] else ""), file=sys.stderr)


def uni_get():
    if _UNI["d"] is not None:
        return _UNI["d"]
    d = {}
    try:
        if FIX:
            p1, p2 = os.path.join(FIX, "ind_nifty500list.csv"), os.path.join(FIX, "fo_mktlots.csv")
            if os.path.exists(p1):
                d["n500"] = uni_parse_n500(open(p1, encoding="utf-8").read())
            if os.path.exists(p2):
                d["fno"] = uni_parse_lots(open(p2, encoding="utf-8").read())
        elif os.path.exists(UNI_PATH):
            d = json.load(open(UNI_PATH, encoding="utf-8"))
    except Exception as e:
        print("[universe] could not read:", e, file=sys.stderr)
    _UNI["d"] = d
    return d


def mv_assets(markets):
    cfg = mvc()
    out = []
    seen = set()
    for s, nm in (cfg.get("india_stocks") or DEFAULT_INDIA_STOCKS) + (FNO_EXTRA if cfg.get("india_fno", True) else []):
        if s in seen:
            continue
        seen.add(s)
        out.append({"key": s, "name": nm, "sym": s, "g": "India", "cur": "\u20b9", "kind": "ohlc", "ysym": s if "." in s else s + ".NS", "mkt": "india", "fo": True})
    if cfg.get("india_universe", True):
        u = uni_get()
        fno = set(u.get("fno") or [])
        names = {x[0]: x[1] for x in (u.get("n500") or [])}
        for s in sorted(fno | set(names)):
            if s in seen:
                continue
            seen.add(s)
            out.append({"key": s, "name": names.get(s, s), "sym": s, "g": "India", "cur": "\u20b9", "kind": "ohlc", "ysym": s + ".NS", "mkt": "india",
                        "fo": s in fno, "t2": s not in fno})
    if cfg.get("india_fno", True):
        for s, nm in FNO_INDEX:
            out.append({"key": s, "name": nm, "sym": s, "g": "India", "cur": "", "kind": "series", "ysym": s, "slug": None, "mkt": "india", "fo": True})
    for s, nm in (cfg.get("us_stocks") or DEFAULT_US_STOCKS):
        out.append({"key": s, "name": nm, "sym": s, "g": "US", "cur": "$", "kind": "ohlc", "ysym": s, "mkt": "us"})
    names = {c["symbol"]: c["name"] for c in CRYPTO_ALL}
    for s in (cfg.get("crypto_history") or DEFAULT_CRYPTO_HIST):
        out.append({"key": s, "name": names.get(s, s), "sym": s, "g": "Crypto", "cur": "$", "kind": "ohlc", "ysym": ycy(s), "mkt": "crypto"})
    for s in hl_universe():
        out.append({"key": s, "name": names.get(s, s), "sym": s, "g": "Crypto", "cur": "$", "kind": "ohlc", "ysym": s, "hl": s, "mkt": "crypto"})
    for a in (global_assets() if global_on() else []):
        cr = a.get("group") == "Crypto"
        out.append({"key": a["slug"], "name": a["name"], "sym": a["symbol"].replace("-USD", "") if cr else a["slug"], "g": "Crypto" if cr else "Global",
                    "cur": "$" if cr else "", "kind": "series", "ysym": a["symbol"], "slug": a["slug"], "mkt": "crypto" if cr else "global"})
    for s in CONFIG["indian_symbols"]:
        if s["slug"] != "india-vix":
            out.append({"key": s["slug"], "name": s["name"], "sym": s["slug"], "g": "India", "cur": "", "kind": "series", "ysym": s["symbol"],
                        "slug": s["slug"], "mkt": "india", "fo": s["slug"] in ("nifty-50", "bank-nifty")})
    return out


def mv_is_open(a, now):
    if os.environ.get("REMIT_FORCE_OPEN"):
        return True
    return {"india": market_open, "us": us_open, "crypto": lambda n: True, "global": globals_open}[a["mkt"]](now)


def mv_day_low(a, D):
    """Low of the latest trading session for stocks, from the 15-minute bars: [low, session high], or None."""
    if a["kind"] != "ohlc" or a["g"] not in ("India", "US"):
        return None
    S = D.get("m15")
    ts = (S or {}).get("ts")
    if not ts or len(ts) != len(S["l"]):
        return None
    i = len(ts) - 1
    while i > 0 and ts[i] - ts[i - 1] < 4 * 3600:    # the session starts after the last gap of 4 hours or more
        i -= 1
    lo, hi = min(S["l"][i:]), max(S["h"][i:])
    se = jr_sess_end(a["g"], ts[-1])
    j = max((k for k in range(i, len(ts)) if ts[k] <= se), default=None)   # the 15-minute bar that holds the square-off moment
    sq = S["c"][j] if j is not None and ts[-1] >= se - 900 else None
    op = S["o"][i] if S.get("o") and len(S["o"]) == len(ts) else None
    pc = S["c"][i - 1] if i > 0 else None       # the last 15-minute close of the session before
    return [lo, hi, ts[i], sq, op, pc] if lo > 0 else None


def mv_refresh(a, markets, which, now):
    """Fetch the bars for one asset and store a stats row for every frame they cover. Returns False if nothing could be fetched."""
    D, ok = {}, False
    if a["kind"] == "ohlc":
        for base in (("m15", "h1") if which == "intra" else ("m15", "h1", "d1", "mo")):
            try:
                D[base] = fetch_ohlc(a["ysym"], base, a.get("hl"))
                ok = True
            except Exception as e:
                print(f"[movers] {a['ysym']} {base}: {e}", file=sys.stderr)
    else:
        if which == "all" and a["key"] in G["frames"]:
            D = {k: v for k, v in G["frames"][a["key"]].items()}
            ok = True
        else:
            tfs = ("15min", "hourly") if which == "intra" else ("15min", "hourly", "daily", "weekly", "monthly")
            for tf in tfs:
                if tf == "daily" and a["key"] in markets:
                    D[tf] = markets[a["key"]]["pts"]; ok = True
                    continue
                try:
                    D[tf] = fetch_g(a["ysym"], a.get("slug") or a["key"], tf)
                    ok = True
                except Exception as e:
                    print(f"[movers] {a['ysym']} {tf}: {e}", file=sys.stderr)
    dlo = mv_day_low(a, D)
    for f, _, _ in MV_FRAMES:
        if which == "intra" and f not in MV_INTRA:
            continue
        S = mv_frame(a, D, f)
        if not S:
            continue
        try:
            r = mv_stats(S, use_vol=(a["kind"] == "ohlc" and a["g"] != "Crypto" and f != "1m"), intra=f in MV_INTRA, hl=(a["kind"] == "ohlc"), W=MV_W[f], ev_back=(1 if mv_is_open(a, now) else 0), f=f)
        except Exception as e:
            print(f"[movers] stats {a['key']} {f}: {e}", file=sys.stderr)
            continue
        try:
            r["vf"] = lrn_observe(a["g"], f, S)
        except Exception as e:
            print(f"[movers] learn {a['key']} {f}: {e}", file=sys.stderr)
            r["vf"] = None
        r.update(name=a["name"], sym=a["sym"], g=a["g"], cur=a["cur"], key=a["key"], slug=a.get("slug"), fo=a.get("fo"), t=int(S.get("t") or now.timestamp()))
        r["dlo"] = dlo
        if a["kind"] == "ohlc" and a["g"] in ("Crypto", "India", "US") and not (a["g"] == "Crypto" and a["sym"].upper() in ("BTC", "ETH")) and f in COIN_TF:
            try:   # our own fear/greed score for this coin on this time frame (same method as the market cards)
                m = mood_g(S["c"], COIN_TF[f])
                r["md"] = round(m[0], 1) if m else None
            except Exception:
                r["md"] = None
        ROWS[f][a["key"]] = r
    return ok


COIN_TF = {"15m": "15min", "1h": "hourly", "1d": "daily", "1w": "weekly", "1m": "monthly"}
MV_KEYS = ("price", "ret1", "z", "volr", "score", "atr", "agree", "t", "vf", "pat", "an", "piv", "ppiv", "r10", "v10", "tr", "ev", "pc", "md", "dlo")
MV_FILES = {"intra": (os.path.join(DATA, "movers_intra.json"), MV_INTRA),
            "daily": (os.path.join(DATA, "movers_daily.json"), ("1d", "1w", "1m"))}


def mv_load():
    """Saved stats rows (compact: numbers only); names and groups are re-attached from the asset list."""
    meta = {a["key"]: a for a in mv_assets({})}
    for part, (path, frames) in MV_FILES.items():
        try:
            d = json.load(open(path, encoding="utf-8"))
        except Exception:
            continue
        MV[part] = d.get("asof", "")
        for f in frames:
            ROWS[f] = {}
            for k, vals in d["rows"].get(f, {}).items():
                a = meta.get(k)
                if a:
                    if len(vals) == len(MV_KEYS) - 2:   # a file saved before the learning fields existed
                        vals = vals[:8] + [None] + vals[8:]
                    if len(vals) == len(MV_KEYS) - 1:   # a file saved before the intraday low existed
                        vals = list(vals) + [None]
                    r = dict(zip(MV_KEYS, vals))
                    r.update(name=a["name"], sym=a["sym"], g=a["g"], cur=a["cur"], key=k, slug=a.get("slug"), fo=a.get("fo"))
                    ROWS[f][k] = r


def mv_save(parts=("intra", "daily")):
    os.makedirs(DATA, exist_ok=True)
    for part in parts:
        path, frames = MV_FILES[part]
        keep_min = mvc().get("min_score", 1.0)

        def pack(r):   # the study fields are only needed for rows that can appear in a list
            v = [r.get(x) for x in MV_KEYS]
            if abs(r["score"]) < keep_min and abs(r["z"]) < 1.5 and not r.get("ev") and r.get("pc") is None:
                v[10:-2] = [None] * (len(MV_KEYS) - 12)
                v[-1] = r.get("dlo")
            return v
        rows = {f: {k: pack(r) for k, r in ROWS[f].items()} for f in frames}
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"asof": MV[part], "rows": rows}, fh, separators=(",", ":"))


def mv_stamp(now):
    return (now + IST).strftime("%d %b, %H:%M IST")


def collect_movers(markets):
    """Full build: fetch every time frame for every asset, keep the last good row when a fetch fails."""
    if not movers_on():
        return
    load_calibration()
    load_eventstudy()
    hl_universe(refresh=True)
    if not FIX:
        uni_refresh()
    mv_load()
    lrn_load()
    now = datetime.now(timezone.utc)
    assets = mv_assets(markets)
    miss = 0
    t_rest = time.time()
    skipped = 0
    for a in assets:
        if a.get("t2") and time.time() - t_rest > float(mvc().get("india_rest_minutes", 25)) * 60 and a["key"] in ROWS["1d"]:
            skipped += 1        # out of time for the rest of the Nifty 500: the live runs keep these rows fresh, a few at a time
            continue
        if not mv_refresh(a, markets, "all", now):
            miss += 1
    if skipped:
        print(f"[movers] {skipped} Nifty 500 stocks kept their saved rows (time budget reached)", file=sys.stderr)
    MV["intra"] = MV["daily"] = mv_stamp(now)
    live_keys = {a["key"] for a in assets}
    for f in ROWS:   # drop assets no longer configured, and rows older than 5 days
        ROWS[f] = {k: r for k, r in ROWS[f].items() if k in live_keys and (not r.get("t") or now.timestamp() - r["t"] < 5 * 86400)}
    MV["n"], MV["miss"] = len(live_keys), miss
    mv_save()
    lrn_commit(now)
    lrn_ledger_update([f for f, _, _ in MV_FRAMES], now)
    jr_load(); jr_update([f for f, _, _ in MV_FRAMES], now); jr_write(now)
    try:
        mo_load(); mo_update(now); mo_write(now)
    except Exception as e:
        print('[momentum] failed:', e, file=sys.stderr)
    print(f"movers: {len(live_keys)} assets, {miss} could not be fetched | " +
          " ".join(f"{f}:{len(mv_lists(f)[0])}/{len(mv_lists(f)[1])}" for f, _, _ in MV_FRAMES))


def run_live_movers(now):
    """Live run: refresh only the markets that are open, for the 15 min, 1 hour and 4 hour frames."""
    if not movers_on():
        return
    load_calibration()
    load_eventstudy()
    mv_load()
    lrn_load()
    if not ROWS["1d"]:
        print("[movers] no saved rows yet; the next full rebuild creates them", file=sys.stderr)
        return
    markets = {}
    got = 0
    assets = mv_assets(markets)
    rest = [a for a in assets if a.get("t2")]
    per = max(1, int(mvc().get("india_rest_batch", 60)))
    nb = max(1, -(-len(rest) // per))
    tt = now + IST
    slot = ((tt.hour * 60 + tt.minute) // 15) % nb        # the other Nifty 500 stocks are refreshed in turns, a batch per run
    mine = {a["key"] for a in rest[slot * per:(slot + 1) * per]}
    for a in assets:
        if a.get("t2") and a["key"] not in mine:
            continue
        if mv_is_open(a, now) and mv_refresh(a, markets, "intra", now):
            got += 1
    try:
        # signals that are still open must have a fresh price: retry the assets whose bars could not be fetched
        jr_load(3)
        need = {e["key"] for lst in JR.values() for e in lst if e["st"] == "open"}
        for a in mv_assets(markets):
            if a["key"] not in need or not mv_is_open(a, now):
                continue
            for _ in range(2):
                r_ = (ROWS.get("15m") or {}).get(a["key"]) or {}
                if r_.get("t") and now.timestamp() - r_["t"] < 1500:
                    break
                time.sleep(3)
                if mv_refresh(a, markets, "intra", now):
                    got += 1
    except Exception as e_:
        print("[movers] retry of open signals failed:", e_, file=sys.stderr)
    if got:
        MV["intra"] = mv_stamp(now)
        mv_save(("intra",))
    lrn_commit(now)
    lrn_ledger_update(MV_INTRA, now)
    jr_load(); jr_update(MV_INTRA, now); jr_write(now)
    try:
        mo_load(); mo_update(now); mo_write(now)
    except Exception as e:
        print('[momentum] failed:', e, file=sys.stderr)
    write_movers_fragments(MV_INTRA + ("1d",))
    write_coinmood()
    print(f"movers: refreshed {got} open-market assets")


def mood_open(g, now=None):
    """Is this segment trading now? Crypto always; Indian and US stocks only in their market hours."""
    if os.environ.get("REMIT_FORCE_OPEN"):
        return True
    now = now or datetime.now(timezone.utc)
    return {"Crypto": True, "India": market_open(now), "US": us_open(now)}.get(g, False)


def coin_group(r):
    if r["g"] == "Crypto":
        return "Crypto coin"
    if r["g"] == "India":
        return "India F&O stock" if r.get("fo") else "India stock"
    return "US stock"


def coin_moods(tf):
    """[(name, href, group label, kind, score, segment)] for coins and stocks scored on one mood time frame; only segments that are trading now."""
    out = []
    now_ts = datetime.now(timezone.utc).timestamp()
    f = next((k for k, v in COIN_TF.items() if v == tf), None)
    for r in (ROWS.get(f) or {}).values() if f else []:
        if r.get("g") in ("Crypto", "India", "US") and r.get("md") is not None and (mood_open(r["g"]) or now_ts - (r.get("t") or 0) < 4 * 86400):   # a closed market keeps its last session reading
            href = url("crypto/") if r["g"] == "Crypto" else url("")
            out.append((r["name"], href, coin_group(r), "coin", r["md"], r["g"]))
    return out


def write_coinmood():
    now = datetime.now(timezone.utc)
    d = {tf: [list(e) for e in coin_moods(tf)] for tf in COIN_TF.values()}
    d["open"] = {g: bool(mood_open(g, now)) for g in ("Crypto", "India", "US")}
    d["open"]["Global"] = bool(globals_open(now))
    d["t"] = int(now.timestamp())
    os.makedirs(os.path.join(OUT, "movers"), exist_ok=True)
    with open(os.path.join(OUT, "movers", "coinmood.json"), "w", encoding="utf-8") as fh:
        json.dump(d, fh, separators=(",", ":"))


def mv_lists(f):
    cfg = mvc()
    mn, vmin = MV_MIN[f]
    scale = cfg.get("min_move_scale", 1.0)
    rows = list(ROWS[f].values())
    mom = {}
    for r in rows:
        mm = mn * scale * (2 if r["g"] == "Crypto" else 1)
        if r["volr"] is not None:
            ok = abs(r["ret1"]) >= mm and abs(r["z"]) >= 1.5 and r["volr"] >= vmin
        else:
            ok = abs(r["ret1"]) >= mm and abs(r["z"]) >= 2.0
        if ok:
            mom[(r["g"], r["sym"].upper())] = dict(r, chg=r["ret1"], rank=abs(r["ret1"]) / mm * min(r["volr"] or 1, 3))
    if f in MV_PP:
        fld, thr = MV_PP[f]
        for c in CRYPTO_ALL:
            if c["symbol"].upper() in STABLES or c.get(fld) is None or (c["symbol"].upper() in {k[1] for k in mom if k[0] == "Crypto"}):
                continue
            vr = (1 + c["volch"] / 100) if (f == "1d" and c.get("volch") is not None) else None
            if abs(c[fld]) >= thr * scale and (c.get("vol") or 0) >= cfg.get("min_crypto_volume_usd", 5e6) and (vr is None or vr >= 1.0):
                mom[("Crypto", c["symbol"].upper())] = {"name": c["name"], "sym": c["symbol"], "g": "Crypto", "cur": "$", "price": c["usd"], "chg": c[fld],
                                                        "volr": vr, "z": None, "rank": abs(c[fld]) / thr * min(max(vr or 1, 1), 3), "coin": c, "slug": None}
    pot = [r for r in rows if abs(r["score"]) >= cal_thr(f)]
    return sorted(mom.values(), key=lambda r: -r["rank"]), sorted(pot, key=lambda r: -abs(r["score"]))


def mv_g(r):
    return r["g"] + (" FO" if r.get("fo") else "")


def mv_price(r):
    if r["cur"] == "\u20b9":
        return "\u20b9" + indian(r["price"])
    if r["cur"] == "$":
        return "$" + (fmt_usd(r["price"]) if r["price"] < 1000 else f'{r["price"]:,.0f}')
    return f'{r["price"]:,.2f}'


def mv_name(r):
    link = ""
    if r.get("coin") and any(c["id"] == r["coin"]["id"] for c in CRYPTO_TOP):
        link = url(coin_slug(r["coin"]) + "/")
    elif r.get("slug"):
        link = url(r["slug"] + "-today/")
    nm = esc(r["name"])
    return (f'<a href="{link}">{nm}</a>' if link else nm) + f'<span class="bdg">{esc(r["g"])}</span>'


def mv_lv(r, x):
    return mv_price(dict(r, price=x))


def mv_study(r):
    if not r.get("piv") or not r.get("r10"):
        return ""
    lab, dirn = MV_PAT.get(r.get("pat") or "none", MV_PAT["none"])
    r10, v10 = r["r10"], r.get("v10") or []
    mx = max(max(abs(x) for x in r10), 1)
    bars = ""
    for i, x in enumerate(r10):
        hh = max(1, round(abs(x) / mx * 18))
        y = 20 - hh if x >= 0 else 20
        bars += f'<rect x="{i * 14 + 2}" y="{y}" width="10" height="{hh}" fill="{"#0b8a4a" if x >= 0 else "#c0392b"}"/>'
        vv = v10[i] if i < len(v10) else None
        if vv:
            vh = max(1, round(min(vv, 30) / 30 * 14))
            bars += f'<rect x="{i * 14 + 2}" y="{58 - vh}" width="10" height="{vh}" fill="#8a8a82" opacity=".7"/>'
    svg = (f'<svg viewBox="0 0 140 60" width="140" height="60" role="img" aria-label="Last 10 bars: return above, volume below">'
           f'<line x1="0" y1="20" x2="140" y2="20" stroke="#bbb" stroke-width=".5"/>{bars}</svg>')
    ups, vt = (r.get("tr") or [0, None])[:2]
    tot = sum(r10) / 100
    p, r1, s1, r2, s2 = (mv_lv(r, x) for x in r["piv"])
    pp, pr1, ps1, pr2, ps2 = r["ppiv"]
    c = r["price"]
    close = ("above R2" if c > pr2 else "above R1" if c > pr1 else "above the pivot" if c > pp else
             "below S2" if c < ps2 else "below S1" if c < ps1 else "below the pivot")
    an = r.get("an") or [0, 0, 0]
    if dirn and an[0] >= 5:
        past = (f'In {an[0]} earlier cases of this pattern the next bar moved the same way {an[1]} times ({round(an[1] / an[0] * 100)}%), '
                f'average {an[2] / 100:+.2f}%.' + (" Small sample, treat with care." if an[0] < 8 else ""))
    elif dirn:
        past = ("No earlier case of this pattern in the saved history." if not an[0] else
                f"Only {an[0]} earlier case{'s' if an[0] > 1 else ''} of this pattern in the saved history, too few to judge.")
    else:
        past = ""
    vtxt = f"; volume {'up' if vt and vt > 105 else 'down' if vt and vt < 95 else 'flat'} ({vt - 100:+d}% vs the 5 bars before)" if vt else ""
    evt = ""
    if r.get("ev"):
        names = [EV_TXT[k] for j, k in enumerate(EV_CONDS) if r["ev"][1] >> j & 1 and k != "all"]
        evt = f'<p>Big {"up" if r["ev"][0] > 0 else "down"} move: {esc("; ".join(names)) if names else "no other feature"}.</p>'
    return (f'<details class="st"><summary>Study</summary><div class="sbox">{svg}<div class="mut">Last 10 bars, oldest left. Return above the line, volume below.</div>'
            f'<p><b>{esc(lab)}</b>{" (leans up)" if dirn > 0 else " (leans down)" if dirn < 0 else ""}. {ups} of 10 bars up, {tot:+.1f}% in total{vtxt}.</p>'
            f'{evt}<p>Latest close is {close}, measured against the previous bar\'s levels.</p>'
            f'<p>Levels for the next bar: S2 {s2} &middot; S1 {s1} &middot; pivot {p} &middot; R1 {r1} &middot; R2 {r2}.</p>'
            f'{"<p>" + esc(past) + "</p>" if past else ""}</div></details>')


def mv_mom_row(r):
    vol = f'{r["volr"]:.1f}x' if r["volr"] else "n/a"
    return (f'<tr data-g="{esc(mv_g(r))}"><td>{mv_name(r)}{("" if r["g"] == "Global" else '<div class="mut">' + esc(r["sym"]) + '</div>')}{('<div class="mut">' + esc(r["why"]) + '</div>') if r.get("why") else ""}{mv_study(r)}</td>'
            f'<td class="n">{mv_price(r)}</td><td class="n">{pct_html(r["chg"])}</td><td class="n">{vol}</td></tr>')


def mv_pot_row(r):
    up = r["score"] > 0
    a = r["atr"]
    lo, hi = (a * 0.5, a) if up else (-a, -a * 0.5)
    strength = "Strong" if abs(r["score"]) >= 2.0 else "Moderate" if abs(r["score"]) >= 1.4 else "Mild"
    dp = 2 if a < 1 else 1
    lab = MV_PAT.get(r.get("pat") or "none", MV_PAT["none"])[0]
    return (f'<tr data-g="{esc(mv_g(r))}"><td>{mv_name(r)}<div class="mut">{mv_price(r)}</div>{mv_study(r)}</td>'
            f'<td>{strength} {"up" if up else "down"}<div class="mut">{esc(lab)}<br>{r["agree"]} of 5 signals</div></td>'
            f'<td class="n"><span class="{"up" if up else "down"}">{lo:+.{dp}f}% to {hi:+.{dp}f}%</span></td></tr>')


def mv_table(rows, rowfn, head):
    """One table holding every row. The page script shows the first few matching the chosen filter and counts the rest."""
    body = "".join(rowfn(r) for r in rows)
    return (f'<div class="lst"><table{"" if rows else " hidden"}><thead>{head}</thead><tbody>{body}</tbody></table>'
            f'<p class="mut empty"{" hidden" if rows else ""}>Nothing meets the test right now.</p><button class="more" hidden></button></div>')


def cal_flag(f):
    """One line for the Potential card: what the last back-test found for this time frame."""
    rec = ((MV_CAL or {}).get("frames") or {}).get(f)
    if not rec:
        return ""
    t = rec["best"]["test"] if rec.get("accepted") and rec.get("best") else rec["default"]["test"]
    if t["n"] < 20:
        return ""
    good = t["hit"] >= 52 and t["avg"] > 0
    msg = (f'Recent check: the next bar moved the predicted way {t["hit"]}% of {t["n"]} times' +
           ("." if good else ", no better than chance after trading costs."))
    return f'<p class="{"mut" if good else "warnline"}">{esc(msg)}</p>'


def mv_fallback(f, mom):
    """The biggest movers that missed the full test (too little volume, or a move small for that asset), so the lists are never blank while the market moves.
    Taken per filter chip, then the page script shows the first few that match the chip."""
    mn, vmin = MV_MIN[f]
    scale = mvc().get("min_move_scale", 1.0)
    have = {(r["g"], r["sym"].upper()) for r in mom}
    pick = {}
    for tok in ("all", "India", "FO", "US", "Crypto", "Global"):
        rows = [r for r in ROWS[f].values() if (r["g"], r["sym"].upper()) not in have and (tok == "all" or tok in mv_g(r).split())]
        for r in sorted(rows, key=lambda r: -r["ret1"])[:6] + sorted(rows, key=lambda r: r["ret1"])[:6]:
            if abs(r["ret1"]) < 0.05:
                continue
            need = mn * scale * (2 if r["g"] == "Crypto" else 1)
            if r["volr"] is not None and r["volr"] < vmin:
                why = f"Below the test: volume {r['volr']:.1f}x, it needs {vmin}x"
            elif abs(r["ret1"]) < need:
                why = f"Below the test: move under {need:.1f}%"
            else:
                why = "Below the test: move not unusual for this asset"
            if f in MV_INTRA and r["g"] in ("India", "US") and not mood_open(r["g"]):
                why += " (market closed: last session)"
            pick[(r["g"], r["sym"].upper())] = dict(r, chg=r["ret1"], why=why)
    vals = list(pick.values())
    return (sorted([r for r in vals if r["chg"] > 0], key=lambda r: -r["chg"]), sorted([r for r in vals if r["chg"] < 0], key=lambda r: r["chg"]))


def mv_near(f):
    """For each filter chip: how many rows were scanned and which one came closest to the Momentum test, so an empty list can be told apart from a broken feed."""
    mn, vmin = MV_MIN[f]
    scale = mvc().get("min_move_scale", 1.0)
    label = next(x[1] for x in MV_FRAMES if x[0] == f)
    out = ""
    for tok in ("all", "India", "FO", "US", "Crypto", "Global"):
        rows = [r for r in ROWS[f].values() if tok == "all" or tok in mv_g(r).split()]
        if not rows:
            out += f'<p class="mut near" data-g="{tok}" hidden>No rows were scanned here on this time frame (the data feed may have failed).</p>'
            continue
        best = max(rows, key=lambda r: abs(r["ret1"]) / (mn * scale * (2 if r["g"] == "Crypto" else 1)))
        need = mn * scale * (2 if best["g"] == "Crypto" else 1)
        vtxt = f' on {best["volr"]:.1f}x normal volume' if best.get("volr") is not None else ""
        out += (f'<p class="mut near" data-g="{tok}" hidden>{len(rows)} scanned. Closest to the test: {esc(best["name"])} {best["ret1"]:+.2f}%{vtxt}. '
                f'It takes {need:.1f}% or more'
                + (f', at least {vmin}x normal volume' if best.get("volr") is not None else '') + ' and an unusually large move for that asset.</p>')
    return out


def mv_panel(f):
    mom, pot = mv_lists(f)
    label = next(x[1] for x in MV_FRAMES if x[0] == f)
    bars = next(x[2] for x in MV_FRAMES if x[0] == f)
    gain = [r for r in mom if r["chg"] > 0]
    loss = [r for r in mom if r["chg"] < 0]
    fg, fl = mv_fallback(f, mom)
    gain, loss = gain + fg, loss + fl
    pu = [r for r in pot if r["score"] > 0]
    pd_ = [r for r in pot if r["score"] < 0]
    h1 = f'<tr><th>Asset</th><th class="n">Price</th><th class="n">{esc(label)}</th><th class="n">Volume</th></tr>'
    h2 = '<tr><th>Asset</th><th>Setup</th><th class="n">Possible move</th></tr>'
    evs = mv_events(f)
    rules = ((ES.get("frames") or {}).get(f) or {}).get("rules")
    pre = mv_precursors(f)
    pre_rules = (((ES.get("pre") or {}).get(f)) or {}).get("rules")
    h3 = '<tr><th>Asset</th><th>Why</th><th class="n">Typical bar</th></tr>'
    prebox = ""
    if pre_rules:
        pu_, pd2, pn = [x for x in pre if x[1].get("lean") == 1], [x for x in pre if x[1].get("lean") == -1], sorted([x for x in pre if not x[1].get("lean")], key=lambda x: -abs(x[0].get("score") or 0))
        prebox = (f'<p class="mut">Likely next big mover: {EV_THR[f]}% or more within {PC_H} bars, judged from what came before past big moves.</p>'
                  f'<h4 class="up">Potential gainers</h4>{mv_table(pu_, mv_pre_row, h3)}<h4 class="down">Potential losers</h4>{mv_table(pd2, mv_pre_row, h3)}'
                  f'<h4>Big move likely, direction not proven: watch both levels</h4>{mv_table(pn, mv_pre_row, h3)}')
    if rules:
        eu, ed = [x for x in evs if x[2] > 0], [x for x in evs if x[2] < 0]
        evbox = (f'<p class="mut">Big move: {EV_THR[f]}% or more in one {esc(label)} bar.</p><h4 class="up">Potential gainers</h4>{mv_table(eu, mv_ev_row, h2)}'
                 f'<h4 class="down">Potential losers</h4>{mv_table(ed, mv_ev_row, h2)}')
    else:
        evbox = (f'<p class="mut">No rule from the big-move study has held up on recent data for this time frame yet, so nothing is listed here. '
                 f'A big move here means {EV_THR[f]}% or more in one {esc(label)} bar. The unvalidated watch-list is below.</p>')
    if prebox and not rules:
        evbox = ""
    sigbox = ""
    if f in LRN_WIN:
        sg = lrn_signals(f)
        h4 = '<tr><th>Asset</th><th>Pattern now showing</th><th class="n">Today</th></tr>'
        su, sd = [r for r in sg if r["sig_dir"] > 0], [r for r in sg if r["sig_dir"] < 0]
        sigbox = (f'<h4>Signals from winning patterns</h4><p class="mut">Only patterns that won in both the older and the newest part of the last {LRN_WIN[f]} bars '
                  f'are used. On short windows (4 hours, 1 day, 1 week) a pattern must also clear a stricter test, so signals there are rare. "Today" is the latest bar move; the signal is about the bars after it. This is a statistical record, not a forecast.</p>'
                  f'<h4 class="up">Likely to rise over the next {LRN_H} bars</h4>{mv_table(su, mv_sig_row, h4)}'
                  f'<h4 class="down">Likely to fall over the next {LRN_H} bars</h4>{mv_table(sd, mv_sig_row, h4)}'
                  + ("" if sg else '<p class="mut">No pattern is winning on this time frame right now, so no signal is issued. The scoreboard below shows what is being studied.</p>')
                  + lrn_board(f))
    stamp = MV["intra"] if f in MV_INTRA else MV["daily"]
    note = (" Stocks outside their market hours show their last session; crypto and futures trade around the clock." if f in MV_INTRA else "")
    return f"""<p class="mut">Built from {esc(bars)}. Updated {esc(stamp)}.{note}</p>
<div class="mvg">
<div class="mvc"><h3>Momentum: last {esc(label)}</h3><p class="mut">Large moves on above-average volume come first. Rows marked "Below the test" are the biggest movers that missed the volume or size test.</p>{mv_near(f)}
<h4 class="up">Gainers</h4>{mv_table(gain, mv_mom_row, h1)}<h4 class="down">Losers</h4>{mv_table(loss, mv_mom_row, h1)}</div>
<div class="mvc"><h3>Potential: {esc(MV_NEXT[f])}</h3><p class="mut">Built from the big-move study ({esc(", ".join(ES.get("groups") or []) or "not yet run")}). Not a forecast.</p>{sigbox}{prebox}{evbox}
<details><summary>Pattern watch-list (not validated)</summary>{cal_flag(f)}
<h4 class="up">Leaning up</h4>{mv_table(pu, mv_pot_row, h2)}<h4 class="down">Leaning down</h4>{mv_table(pd_, mv_pot_row, h2)}</details></div>
</div>"""


LOW_MOVE = 4.0   # percent above the day's low for the "moved from lows" list


def in_hours_now(now):
    """Indian market hours for the 4% panels: 9:15 am to 3:30 pm IST on weekdays."""
    t = now + IST
    return os.environ.get("REMIT_FORCE_OPEN") == "1" or (t.weekday() < 5 and (9, 15) <= (t.hour, t.minute) < (15, 30))


def trend_html():
    """Watch panel: biggest movers and the watchlist of winning patterns, for 15 min and 1 hour. The page script filters by time frame and market."""
    if not ROWS.get("15m"):
        return ""

    def line(r, extra=""):
        nm = esc(r["name"])
        sl = r.get("slug")
        nm = f'<a href="{url(sl + "-today/")}">{nm}</a>' if sl else nm
        return f'<li data-g="{esc(mv_g(r))}">{nm} <span class="mut">{esc(r["g"])}</span><span class="tp">{pct_html(r["chg"] if r.get("chg") is not None else r.get("ret1", 0))}</span>{extra}</li>'
    rise_, fall_ = mo_current(("India",), today_only=False)
    lows = [(m, r, lo) for m, r, lo, hi, op, pc in rise_]
    highs = [(m, r, hi) for m, r, lo, hi, op, pc in fall_]
    ll = "".join('<li>' + (f'<a href="{url(r["slug"] + "-today/")}">{esc(r["name"])}</a>' if r.get("slug") else esc(r["name"])) +
                 f'<span class="tp up">+{up:.1f}%</span><div class="mut">Low {r["cur"]}{lo:,.2f}, now {r["cur"]}{r["price"]:,.2f}</div></li>'
                 for up, r, lo in lows[:5])
    hl = "".join('<li>' + (f'<a href="{url(r["slug"] + "-today/")}">{esc(r["name"])}</a>' if r.get("slug") else esc(r["name"])) +
                 f'<span class="tp down">-{dn:.1f}%</span><div class="mut">High {r["cur"]}{hi:,.2f}, now {r["cur"]}{r["price"]:,.2f}</div></li>'
                 for dn, r, hi in highs[:5])
    tl = (f'<div class="tl"><h3>Top Indian Intraday stocks that have moved {LOW_MOVE:g}% up from lows today</h3><ul>{ll}'
           f'<li class="mut none">No Indian stock is {LOW_MOVE:g}% above its low right now.</li></ul>'
           f'<p class="mut"><a href="{url("journal/momentum/")}">Full list with price, open, high, low and previous close</a>{f" ({len(lows)} stocks)" if len(lows) > 5 else ""}</p></div>'
           f'<div class="tl"><h3>Top Indian Intraday stocks that have moved {LOW_MOVE:g}% down from highs today</h3><ul>{hl}'
           f'<li class="mut none">No Indian stock is {LOW_MOVE:g}% below its high right now.</li></ul>'
           f'<p class="mut"><a href="{url("journal/momentum/")}">Full list with price, open, high, low and previous close</a>{f" ({len(highs)} stocks)" if len(highs) > 5 else ""}</p></div>')
    out = (tl if in_hours_now(datetime.now(timezone.utc)) else '') + (
           '<h3>Trending now</h3><div class="tt"><button data-f="15m" class="on">15 min</button><button data-f="1h">1 hour</button></div>'
           '<div class="tc"><button data-g="all" class="on">All</button><button data-g="India">India</button><button data-g="FO">India F&amp;O</button>'
           '<button data-g="US">US</button><button data-g="Crypto">Crypto</button><button data-g="Global">Global</button></div>')
    for f in ("15m", "1h"):
        mom, _ = mv_lists(f)
        fg, fl = mv_fallback(f, mom)
        gain = ([r for r in mom if r["chg"] > 0] + fg)[:40]
        loss = ([r for r in mom if r["chg"] < 0] + fl)[:40]
        watch = [(r, r["sig_dir"], lrn_sig_label(r)) for r in lrn_signals(f)[:30]]
        seen = {r["key"] for r, _, _ in watch}
        for r, rule in mv_precursors(f):
            if rule.get("lean") and r["key"] not in seen and len(watch) < 40:
                watch.append((r, rule["lean"], "big-move study")); seen.add(r["key"])
        wl = "".join(line(r, f'<div class="mut">{"Up" if d > 0 else "Down"}: {esc(lab)}</div>') for r, d, lab in watch)
        out += (f'<div class="tf" data-f="{f}"><h4 class="up">Gainers</h4><ul data-n="5">{"".join(line(r) for r in gain)}<li class="mut none">None for this market</li></ul>'
                f'<h4 class="down">Losers</h4><ul data-n="5">{"".join(line(r) for r in loss)}<li class="mut none">None for this market</li></ul>'
                f'<h4>Watchlist</h4><ul data-n="6">{wl}<li class="mut none">No pattern is winning here right now.</li></ul></div>')
    return out + f'<p class="mut">Updated {esc(MV["intra"])}. Closed markets show their last session. <a href="#mv">Full Movers</a></p>'


def trend_js():
    return """<script>(function(){var t=document.getElementById("trend"),b="%s",cur="15m",grp="all";
function ap(){t.querySelectorAll(".tt button").forEach(function(x){x.className=x.getAttribute("data-f")===cur?"on":""});
t.querySelectorAll(".tc button").forEach(function(x){x.className=x.getAttribute("data-g")===grp?"on":""});
var ih=(function(){var q=new Date(Date.now()+19800000),w=q.getUTCDay(),m=q.getUTCHours()*60+q.getUTCMinutes();return w>0&&w<6&&m>=555&&m<930})();
t.querySelectorAll(".tf,.tl").forEach(function(d){d.hidden=d.classList.contains("tl")?!ih:(d.hasAttribute("data-f")&&d.getAttribute("data-f")!==cur);d.querySelectorAll("ul").forEach(function(u){if(d.classList.contains("tl")){var c=u.querySelectorAll("li:not(.none)").length,z0=u.querySelector(".none");if(z0)z0.hidden=c>0;return}var n=+u.getAttribute("data-n"),k=0;
u.querySelectorAll("li[data-g]").forEach(function(l){var m=grp==="all"||(" "+l.getAttribute("data-g")+" ").indexOf(" "+grp+" ")>=0;if(m)k++;l.hidden=!(m&&k<=n)});
var z=u.querySelector(".none");if(z)z.hidden=k>0})})}
t.addEventListener("click",function(e){var x=e.target.closest("button");if(x){if(x.hasAttribute("data-f"))cur=x.getAttribute("data-f");else grp=x.getAttribute("data-g");ap();return}
if(!e.target.closest("a"))t.classList.toggle("open")});
ap();setInterval(function(){if(document.hidden)return;fetch(b+"movers/trend.html?v="+Date.now()).then(function(r){return r.ok?r.text():Promise.reject()}).then(function(h){if(h){t.innerHTML=h;ap()}}).catch(function(){})},60000);
if(!t.children.length)fetch(b+"movers/trend.html?v="+Date.now()).then(function(r){return r.ok?r.text():""}).then(function(h){if(h){t.innerHTML=h;ap()}}).catch(function(){})})();</script>""" % url("")


SF_FR = (("15m", "15 min"), ("1h", "1 hour"), ("4h", "4 hours"), ("1d", "Today"))


def search_json():
    """Everything the stock check box needs: for each asset, per time frame, its move, volume, pattern and whether that pattern is winning."""
    sig = {f: {r["key"]: r["sig_dir"] for r in lrn_signals(f)} for f, _ in SF_FR}
    out = {}
    for f, _ in SF_FR:
        for key, r in ROWS.get(f, {}).items():
            if not r.get("price"):
                continue
            a = out.setdefault(key, {"n": r["name"], "s": r.get("sym") or "", "g": r["g"], "fo": 1 if r.get("fo") else 0,
                                     "u": url(r["slug"] + "-today/") if r.get("slug") else "", "f": {}})
            pat = r.get("pat") or "none"
            e = {"st": ""}
            rec = (LRN.get(f) or {}).get(r["g"])
            if rec and rec["var"].get(pat) and MV_PAT.get(pat, MV_PAT["none"])[1]:
                e = lrn_eval(rec["var"][pat], rec.get("bars", 10), False)
            a["f"][f] = [mv_price(r), round(r["ret1"], 2) if r.get("ret1") is not None else None, round(r["z"], 1) if r.get("z") is not None else None,
                         round(r["volr"], 1) if r.get("volr") else None, pat, e["st"], round(e.get("win", 0) * 100), e.get("n", 0), sig[f].get(key, 0), r.get("t") or 0]
    return json.dumps({"p": {k: [v[0], v[1]] for k, v in MV_PAT.items()}, "fr": SF_FR, "t": MV["intra"], "a": list(out.values())}, separators=(",", ":"))


# ---------------------------------------------------------------- GIFT Nifty futures: price, price at the Indian close, and mood from our own saved samples
GN_PATH = os.path.join(DATA, "gift_nifty.json")
GN_CLOSE = (15, 45)   # Nifty futures last trade at 15:45 IST; the GIFT Nifty price at that moment is saved as the Indian close
GN_TF = (("15m", "15 min", 900, {"ma": 16, "vl": 32, "range": 64, "ret": 4, "vw": 8, "ma_txt": "4-hour", "range_txt": "16-hour", "ret_txt": "1 hour"}),
         ("1h", "1 hour", 3600, {"ma": 12, "vl": 24, "range": 48, "ret": 4, "vw": 6, "ma_txt": "12-hour", "range_txt": "48-hour", "ret_txt": "4 hours"}),
         ("1d", "1 day", "d", {"ma": 10, "vl": 20, "range": 30, "ret": 3, "vw": 6, "ma_txt": "10-day", "range_txt": "30-day", "ret_txt": "3 days"}),
         ("1w", "1 week", "w", {"ma": 6, "vl": 12, "range": 20, "ret": 2, "vw": 4, "ma_txt": "6-week", "range_txt": "20-week", "ret_txt": "2 weeks"}))


def gn_load():
    try:
        d = json.load(open(GN_PATH, encoding="utf-8"))
    except Exception:
        d = {}
    d.setdefault("hist", []); d.setdefault("closes", {})
    return d


def gn_num(x):
    try:
        v = float(str(x).replace(",", ""))
        return v if v > 0 else None
    except Exception:
        return None


def gn_parse(j):
    """Find the GIFT Nifty block anywhere in NSE's reply and read its last price (field names are matched loosely)."""
    def find(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if str(k).lower() in ("giftnifty", "gift_nifty") and isinstance(v, dict):
                    return v
            for v in o.values():
                r = find(v)
                if r:
                    return r
        elif isinstance(o, list):
            for v in o:
                r = find(v)
                if r:
                    return r
        return None
    g = find(j)
    if not g:
        raise ValueError("no giftNifty block; keys " + ",".join(list(j)[:6]) if isinstance(j, dict) else "unexpected reply")
    low = {str(k).lower(): v for k, v in g.items()}
    for k in ("lastprice", "last", "ltp", "lasttradedprice", "price", "closeprice"):
        px = gn_num(low.get(k))
        if px:
            return px, {str(a): b for a, b in list(g.items())[:14] if isinstance(b, (str, int, float))}
    raise ValueError("no price field; keys " + ",".join(list(g)[:8]))


def gn_nse():
    if FIX:
        j = fixture("gift_nifty.json")
        if not j:
            raise ValueError("no fixture")
        return gn_parse(j)
    op = nse_open()
    return gn_parse(nse_get(op, "/api/NextApi/apiClient?functionName=getGiftNifty"))


def gn_tv_tickers(which):
    """TradingView tickers for GIFT Nifty: the continuous contract, or the current and next monthly contracts (NIFTY + month letter + year)."""
    if which == "cont":
        return ["NSEIX:NIFTY1!"]
    t = datetime.now(timezone.utc) + IST
    out = []
    for k in (0, 1):
        m = (t.month - 1 + k) % 12
        y = t.year + (t.month - 1 + k) // 12
        out.append("NSEIX:NIFTY%s%d" % ("FGHJKMNQUVXZ"[m], y))
    return out


def gn_tv(which="cont", market="global", tickers=None, allow_delayed=False):
    """TradingView's public scanner for the GIFT Nifty futures (an unofficial endpoint; may be refused or delayed)."""
    if FIX:
        raise ValueError("not in test mode")
    body = json.dumps({"symbols": {"tickers": tickers or gn_tv_tickers(which), "query": {"types": []}}, "columns": ["close", "change", "update_mode"]}).encode()
    req = urllib.request.Request(f"https://scanner.tradingview.com/{market}/scan", data=body, headers={
        "Content-Type": "application/json", "User-Agent": FO_UA.get("User-Agent", "Mozilla/5.0"), "Origin": "https://www.tradingview.com"})
    with urllib.request.urlopen(req, timeout=25) as r:
        j = json.loads(r.read().decode("utf-8", "replace"))
    for row in j.get("data") or []:
        px = gn_num(row["d"][0])
        if px:
            mode = str(row["d"][2] or "")
            raw = {"change_pct": row["d"][1], "update_mode": mode, "ticker": row.get("s")}
            if "delayed" in mode:
                if not allow_delayed:
                    raise ValueError("delayed data (" + mode + ")")
                raw["_lag"] = 900 if mode.endswith("900") else 1200     # the public feed is 15 minutes behind
                raw["note"] = "15 minutes delayed"
            return px, raw
    raise ValueError("no price in reply")


GN_SRC = (("TradingView", lambda: gn_tv(allow_delayed=True)), ("NSE", gn_nse), ("TradingView (contract)", lambda: gn_tv("contracts", "india")))
GN_PREFER = "TradingView"    # NSEIX:NIFTY1! is the main GIFT Nifty source; the others are fallbacks


def gn_feed_time(raw):
    """Epoch seconds of the feed's own timestamp (NSE 'timestmp', e.g. 31-Dec-2026 06:59, IST), or None."""
    v = (raw or {}).get("timestmp") or (raw or {}).get("timestamp")
    if not v:
        return None
    for f in ("%d-%b-%Y %H:%M", "%d-%b-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return int((datetime.strptime(str(v)[:19], f).replace(tzinfo=timezone.utc) - IST).timestamp())
        except ValueError:
            pass
    return None


GN_STALE = 600   # seconds: an NSE price older than this is treated as stale and TradingView is tried


def gn_nifty_spot():
    """Last Nifty 50 spot price from the live file, used only to reject an impossible GIFT price."""
    try:
        return json.load(open(os.path.join(OUT, "live.json"), encoding="utf-8"))["idx"]["nifty-50"]["last"]
    except Exception:
        return None


GN_TRIES = []
NF_TRIES = []


def gn_nf_pick(j):
    """Near-month Nifty index future from either shape of NSE reply."""
    items = []
    for it in (j.get("stocks") or []):
        m = dict(it.get("metadata") or {})
        if m.get("instrumentType") in ("Index Futures", "FUTIDX"):
            m.setdefault("underlying", "NIFTY")
            items.append(m)
    for it in (j.get("data") or []):
        if str(it.get("instrumentType") or it.get("instrument") or "") in ("FUTIDX", "Index Futures"):
            items.append(it)
    best = None
    for m in items:
        if str(m.get("underlying") or m.get("symbol") or "").upper() != "NIFTY" or not gn_num(m.get("lastPrice")):
            continue
        try:
            ex = datetime.strptime(str(m.get("expiryDate")), "%d-%b-%Y")
        except ValueError:
            continue
        if ex.date() < (datetime.now(timezone.utc) + IST).date() and not FIX:
            continue                                   # an expired contract
        if best is None or ex < best[0]:
            best = (ex, m)
    if not best:
        raise ValueError("no Nifty futures in the reply")
    m = best[1]
    return gn_num(m["lastPrice"]), {"prevClose": gn_num(m.get("prevClose") or m.get("closePrice")), "expiry": m.get("expiryDate"), "change": m.get("change"), "pChange": m.get("pChange")}


def gn_nf_nse():
    """NSE's own near-month Nifty futures quote (two different NSE endpoints are tried)."""
    if FIX:
        raise ValueError("not in test mode")
    op = nse_open()
    errs = []
    for path in ("/api/quote-derivative?symbol=NIFTY", "/api/liveEquity-derivatives?index=nse50_fut"):
        try:
            return gn_nf_pick(nse_get(op, path))
        except Exception as e:
            errs.append(str(e)[:40])
    raise ValueError("; ".join(errs))


def gn_nf_spot():
    """Last resort: the Nifty 50 index itself (not the future), from the live prices file."""
    try:
        lj = json.load(open(os.path.join(OUT, "live.json"), encoding="utf-8"))
        q = lj["idx"]["nifty-50"]
        t_ = (lj.get("ts") or {}).get("idx") or 0
    except Exception:
        raise ValueError("no Nifty 50 price saved")
    if not q.get("last") or int(time.time()) - t_ > 1800:
        raise ValueError("Nifty 50 price is old")
    return float(q["last"]), {"prevClose": float(q["last"]) - float(q.get("chg") or 0), "_lag": int(time.time()) - t_, "note": "Nifty 50 index, not the future"}


NF_SRC = (("NSE", gn_nf_nse), ("TradingView", lambda: gn_tv(tickers=["NSE:NIFTY1!"], allow_delayed=True)), ("Nifty 50 index", gn_nf_spot))


def gn_fetch(srcs=None, tries=None, prefer=None):
    """(price, source name, raw fields). Every source is asked; a price that is far from the Nifty spot is rejected,
    and the one with the newest feed time wins (NSE on a tie)."""
    errs, ok = [], []
    T = GN_TRIES if tries is None else tries
    T.clear()
    now = int(time.time())
    spot = gn_nifty_spot()
    for name, fn in (srcs or GN_SRC):
        try:
            px, raw = fn()
        except Exception as e:
            errs.append(f"{name}: {str(e)[:40]}")
            T.append(f"{name}: {str(e)[:40]}")
            continue
        if spot and abs(px / spot - 1) > 0.03:
            errs.append(f"{name}: {px:,.0f} is far from Nifty {spot:,.0f}, rejected")
            T.append(f"{name}: {px:,.0f} rejected (far from Nifty)")
            continue
        ft = gn_feed_time(raw) if name == "NSE" and "timestmp" in raw else None
        raw = dict(raw)
        raw["_ft"] = ft or now - int(raw.get("_lag") or 0)
        T.append(f"{name}: ok {px:,.2f}" + (f" (as of {(datetime.fromtimestamp(ft, timezone.utc) + IST).strftime('%H:%M')})" if ft else ""))
        ok.append((raw["_ft"], -len(ok), px, name, raw))
        if FIX:
            break
    if not ok:
        raise ValueError("; ".join(errs))
    ok.sort(reverse=True)
    pf = [o for o in ok if o[3] == prefer]
    if pf and pf[0][0] >= ok[0][0] - 1800:      # the main source wins unless it is over 30 minutes older than another
        ok.remove(pf[0])
        ok.insert(0, pf[0])
    ft, _, px, name, raw = ok[0]
    raw["_alt"] = {n: round(p, 2) for _, _, p, n, _ in ok[1:]}
    return px, name, raw


def gn_hours(now):
    """Is the Indian cash market open (9:15 to 15:45 IST on weekdays)?"""
    t = now + IST
    return t.weekday() < 5 and (9, 15) <= (t.hour, t.minute) < GN_CLOSE


def gn_bars(hist, kind):
    keys, last = [], {}
    for ts, px in hist:
        dt = datetime.fromtimestamp(ts, timezone.utc) + IST
        k = int(ts // kind) if isinstance(kind, int) else dt.date().isoformat() if kind == "d" else "%d-%02d" % dt.isocalendar()[:2]
        if k not in last:
            keys.append(k)
        last[k] = px
    return [last[k] for k in keys]


GN_MIN = {"15m": 8, "1h": 6}   # fewest own bars for an early estimate


def gn_nifty_proxy(kind, last, ref):
    """Daily or weekly Nifty closes (saved history) with today's point scaled from the GIFT move since its previous close."""
    src = cache_get("yahoo_nifty-50") or []
    if not src or not last or not ref:
        return []
    today = (datetime.now(timezone.utc) + IST).date().isoformat()
    rows = [(x[0][:10], float(x[1])) for x in src if x[0][:10] < today and x[1]]
    if not rows:
        return []
    if kind == "w":
        wk = {}
        for dte, c in rows:
            y = datetime.strptime(dte, "%Y-%m-%d").isocalendar()
            wk["%d-%02d" % y[:2]] = c
        closes = [wk[k] for k in sorted(wk)]
    else:
        closes = [c for _, c in rows]
    return closes + [closes[-1] * last / ref]


def gn_moods(hist, last=None, ref=None, proxy=None, pnote="Nifty history plus GIFT move"):
    out = {}
    for tf, label, kind, p in GN_TF:
        c = gn_bars(hist, kind)
        need = max(p["ma"], p["vl"], p["ret"]) + 2
        note = ""
        r = None
        if len(c) >= need:
            r = mood_g(c, "daily", p)
        elif tf in GN_MIN and len(c) >= GN_MIN[tf]:
            n = len(c)
            q = dict(p, ma=min(p["ma"], n - 2), vl=min(p["vl"], n - 2), range=min(p["range"], n), vw=min(p["vw"], n - 2), ret=min(p["ret"], n - 2))
            r = mood_g(c, "daily", q)
            note = f"early estimate, {n} of {need} bars"
        elif tf in ("1d", "1w"):
            pc = (proxy or gn_nifty_proxy)(kind, last, ref)
            if len(pc) >= need:
                r = mood_g(pc, "daily", p)
                note = pnote
        out[tf] = [round(r[0]), mood_label(r[0]), note] if r else [None, f"{len(c)} of {need} bars", ""]
    return out


OIL_PAIR = "B-CL_USDT"       # CoinDCX crude oil perpetual, trades around the clock including weekends
OIL_URL = "https://public.coindcx.com/market_data/v3/current_prices/futures/rt"


def oil_cdcx():
    """Last price of the CoinDCX crude oil perpetual (public, no key). Returns (price, info)."""
    req = urllib.request.Request(OIL_URL, headers=YUA)
    with urllib.request.urlopen(req, timeout=20) as r:
        j = json.loads(r.read().decode("utf-8"))
    p = (j.get("prices") or {}).get(OIL_PAIR) or {}
    px = float(p.get("ls") or p.get("mp") or 0)
    if px <= 0:
        raise ValueError("no price for " + OIL_PAIR)
    return px, {"pc": p.get("pc")}


def oil_hl():
    """Crude oil perpetual on Hyperliquid (public, no key): the backup, and a cross-check."""
    px = fetch_perps().get("CL")
    if not px:
        raise ValueError("no CL price")
    return float(px), {}


def oil_bybit():
    """Bybit CLUSDT crude oil perpetual (public, trades around the clock)."""
    req = urllib.request.Request("https://api.bybit.com/v5/market/tickers?category=linear&symbol=CLUSDT", headers=YUA)
    with urllib.request.urlopen(req, timeout=12) as r:
        j = json.loads(r.read().decode("utf-8"))
    px = float(((j.get("result") or {}).get("list") or [{}])[0].get("lastPrice") or 0)
    if px <= 0:
        raise ValueError("no price")
    return px, {}


def oil_okx():
    """OKX CL-USDT-SWAP crude oil perpetual (public, trades around the clock)."""
    req = urllib.request.Request("https://www.okx.com/api/v5/market/ticker?instId=CL-USDT-SWAP", headers=YUA)
    with urllib.request.urlopen(req, timeout=12) as r:
        j = json.loads(r.read().decode("utf-8"))
    px = float(((j.get("data") or [{}])[0]).get("last") or 0)
    if px <= 0:
        raise ValueError("no price")
    return px, {}


OIL_SRC = (("CoinDCX", oil_cdcx), ("Hyperliquid", oil_hl), ("Bybit", oil_bybit), ("OKX", oil_okx))


def oil_fetch():
    """Asks every 24/7 crude oil perpetual (CoinDCX first, then Hyperliquid, Bybit, OKX). CoinDCX is used when it answers,
    unless it is over 5% away from the middle value of the others, in which case the first of the others is used."""
    got, errs = {}, []
    for name, fn in OIL_SRC:
        if FIX and name != "Hyperliquid":
            continue
        try:
            got[name] = fn()
        except Exception as e:
            errs.append(f"{name}: {str(e)[:40]}")
    if not got:
        raise ValueError("; ".join(errs) or "no source")
    names = list(got)
    first = names[0]
    others = sorted(got[n][0] for n in names[1:])
    if others:
        mid = others[len(others) // 2]
        if abs(got[first][0] / mid - 1) > 0.05:
            first = names[1]
            return got[first][0], first, got[first][1], names[0] + " differs by over 5%"
    return got[first][0], first, got[first][1], "; ".join(errs)


def oil_proxy(kind, last, ref=None):
    """Daily or weekly WTI closes (saved history) with today's point taken from the 24/7 price."""
    src = cache_get("yahoo_wti-crude") or []
    if not src or not last:
        return []
    today = (datetime.now(timezone.utc) + IST).date().isoformat()
    rows = [(x[0][:10], float(x[1])) for x in src if x[0][:10] < today and x[1]]
    if not rows:
        return []
    if kind == "w":
        wk = {}
        for dte, c in rows:
            y = datetime.strptime(dte, "%Y-%m-%d").isocalendar()
            wk["%d-%02d" % y[:2]] = c
        closes = [wk[k] for k in sorted(wk)]
    else:
        closes = [c for _, c in rows]
    return closes + [last]


def oil_update(d, ts):
    o = d.setdefault("oil", {"hist": []})
    try:
        px, src, info, alt = oil_fetch()
        if not o["hist"] or ts - o["hist"][-1][0] >= 240:
            o["hist"].append([ts, round(px, 2)])
        o.update(last=round(px, 2), t=ts, src=src, alt=alt, pc=info.get("pc"), err="")
    except Exception as e:
        o["err"] = str(e)[:90]
        print("[oil] unavailable:", o["err"], file=sys.stderr)
    o["hist"] = [x for x in o["hist"] if x[0] >= ts - 8 * 86400][-2500:]


def oil_ref(o, ts, secs):
    """The saved price from about `secs` seconds ago (nearest saved point, within 40 minutes of that time)."""
    want = ts - secs
    best = min(o["hist"], key=lambda x: abs(x[0] - want), default=None)
    return best[1] if best and abs(best[0] - want) <= 2400 else None


def oil_weekend(now):
    """True while regular crude oil futures are closed (Friday 22:00 UTC to Sunday 22:00 UTC)."""
    m = now.weekday() * 1440 + now.hour * 60 + now.minute
    return 4 * 1440 + 22 * 60 <= m < 6 * 1440 + 22 * 60


def oil_ts_txt(t):
    return (datetime.fromtimestamp(t, timezone.utc) + timedelta(hours=5, minutes=30)).strftime("%H:%M:%S, %-d %b")


def oil_inner(d, now):
    o = d.get("oil") or {}
    if not o.get("last"):
        return ""
    ts = int(now.timestamp())
    last = o["last"]

    def chg(ref):
        if not ref:
            return ""
        pct = (last / ref - 1) * 100
        return f'<span class="{"up" if pct > 0 else "down" if pct < 0 else ""}">{last - ref:+.2f} ({pct:+.2f}%)</span>'
    rows = ""
    r1 = oil_ref(o, ts, 3600)
    r24 = oil_ref(o, ts, 86400)
    if r1:
        rows += f"<tr><td>1 hour</td><td>{chg(r1)}</td></tr>"
    if r24:
        rows += f"<tr><td>24 hours</td><td>{chg(r24)}</td></tr>"
    elif o.get("pc") not in (None, ""):
        try:
            rows += f'<tr><td>24 hours</td><td><span class="{"up" if float(o["pc"]) > 0 else "down"}">{float(o["pc"]):+.2f}%</span></td></tr>'
        except Exception:
            pass
    wk = oil_weekend(now)
    if wk:
        # since Friday's regular close (22:00 UTC)
        fri = now - timedelta(days=(now.weekday() - 4) % 7)
        fc = int(datetime(fri.year, fri.month, fri.day, 22, 0, tzinfo=timezone.utc).timestamp())
        near = min(o["hist"], key=lambda x: abs(x[0] - fc), default=None)
        if near and abs(near[0] - fc) <= 2400:
            rows += f"<tr><td>Since Friday close</td><td>{chg(near[1])}</td></tr>"
    pts = [x for x in o["hist"] if x[0] >= ts - 86400]
    spark = ""
    if len(pts) >= 6:
        lo, hi = min(x[1] for x in pts), max(x[1] for x in pts)
        span = (hi - lo) or 1
        t0 = pts[0][0]
        tt = (pts[-1][0] - t0) or 1
        poly = " ".join(f"{(x[0] - t0) / tt * 200:.1f},{38 - (x[1] - lo) / span * 36:.1f}" for x in pts[::max(1, len(pts) // 120)])
        col = "#1b7f4a" if pts[-1][1] >= pts[0][1] else "#c0392b"
        spark = (f'<svg viewBox="0 0 200 40" width="100%" height="40" role="img" aria-label="Crude oil, last 24 hours" preserveAspectRatio="none">'
                 f'<polyline fill="none" stroke="{col}" stroke-width="1.6" points="{poly}"/></svg>')
    note = ("Regular oil futures are closed for the weekend; this contract keeps trading." if wk
            else "Regular oil futures are open; this 24/7 contract can differ a little from them.")
    m = gn_moods(o["hist"], last, None, proxy=oil_proxy, pnote="WTI history plus today's price")
    mrows = "".join((f'<tr><td>{esc(lab)}</td><td class="n" style="background:{zone_bg(m[tf][0])}">{m[tf][0]}</td><td>{esc(m[tf][1])}{f" <span class=mut>({esc(m[tf][2])})</span>" if m[tf][2] else ""}</td></tr>'
                     if m[tf][0] is not None else f'<tr><td>{esc(lab)}</td><td colspan="2" class="mut">Collecting history ({esc(m[tf][1])})</td></tr>') for tf, lab, _, _ in GN_TF)
    h = (f'<div class="oilbox"><h4>Crude oil, 24/7</h4><p style="font-size:1.4rem;font-weight:700;margin:.1rem 0">$<span class="oilp">{last:,.2f}</span></p><p class="mut oilts" style="margin:.1rem 0 .3rem">As of <span class="oilt" data-ft="{int(o.get("t") or ts)}">{oil_ts_txt(int(o.get("t") or ts))}</span> IST</p>{spark}'
         f'<table class="gm"><tbody>{rows}</tbody></table>'
         f'<h4>Crude oil mood</h4><table class="gm"><tbody>{mrows}</tbody></table>'
         f'<p class="mut">{note} Source: {esc(o.get("src", ""))} perpetual contract.</p>')
    h += f'<p class="down gstale ostale" data-ft="{int(o.get("t") or ts)}" data-lim="20" hidden></p></div>'
    return h


def run_gift(now):
    """One sample of the GIFT Nifty price. Saves it, notes the price at the Indian close, and writes the panel."""
    d = gn_load()
    ts = int(now.timestamp())
    d["chk"] = ts
    try:
        px, src, raw = gn_fetch(prefer=GN_PREFER)
        if not d["hist"] or ts - d["hist"][-1][0] >= 240:
            d["hist"].append([ts, round(px, 2)])
        if round(px, 2) != d.get("last"):
            d["chg_t"] = ts            # when the price last changed (on a thin day it can stay the same for a while)
        d["last"], d["t"], d["src"], d["raw"] = round(px, 2), ts, src, raw
        d["err"] = ""
    except Exception as e:
        d["err"] = str(e)[:90]
        print("[gift nifty] unavailable:", d["err"], file=sys.stderr)
    d["tries"] = list(GN_TRIES)
    oil_update(d, ts)
    if gn_hours(now):
        try:
            npx, nsrc, nraw = gn_fetch(NF_SRC, NF_TRIES)
            nf = d.setdefault("nf", {"hist": []})
            if not nf["hist"] or ts - nf["hist"][-1][0] >= 240:
                nf["hist"].append([ts, round(npx, 2)])
            nf["hist"] = [x for x in nf["hist"] if x[0] >= ts - 60 * 86400][-6000:]
            if round(npx, 2) != nf.get("last"):
                nf["chg_t"] = ts
            prev = nraw.get("prevClose") or (npx / (1 + float(nraw["change_pct"]) / 100) if nraw.get("change_pct") not in (None, "") else None)
            d["nf_err"] = ""
            nf.update(note=nraw.get("note", ""), last=round(npx, 2), t=ts, src=nsrc, prev=prev, ft=nraw.get("_ft") or ts, tries=list(NF_TRIES), err="")
        except Exception as e:
            d["nf_err"] = str(e)[:120] + " | " + " | ".join(NF_TRIES)
            if d.get("nf"):
                d["nf"]["err"] = str(e)[:90]
                d["nf"]["tries"] = list(NF_TRIES)
            print("[nifty futures] unavailable:", str(e)[:90], file=sys.stderr)
    d["by"] = os.environ.get("GITHUB_WORKFLOW", "local")
    # the price at the Indian close: the last sample from 15:15 to 15:45 IST, or the first one up to 3 hours after
    t = now + IST
    day = t.date().isoformat()
    if t.weekday() < 5 and (t.hour, t.minute) >= GN_CLOSE and day not in d["closes"]:
        base = datetime(t.year, t.month, t.day, *GN_CLOSE, tzinfo=timezone.utc) - IST
        b = int(base.timestamp())
        pre = [x for x in d["hist"] if b - 1800 <= x[0] <= b]
        post = [x for x in d["hist"] if b < x[0] <= b + 10800]
        pick = pre[-1] if pre else post[0] if post else None
        if pick:
            d["closes"][day] = pick[1]
            d.setdefault("close_t", {})[day] = pick[0]
    cut = ts - 120 * 86400
    d["hist"] = [x for x in d["hist"] if x[0] >= cut][-12000:]
    d["closes"] = dict(sorted(d["closes"].items())[-60:])
    d["close_t"] = {k: v for k, v in d.get("close_t", {}).items() if k in d["closes"]}
    os.makedirs(DATA, exist_ok=True)
    d["html"] = None
    panel = gift_inner(d, now) + oil_inner(d, now)
    d["html"] = panel          # the finished panel is saved in the data file too: pages can read it straight from GitHub, without waiting for the site to be published
    with open(GN_PATH, "w", encoding="utf-8") as fh:
        json.dump(d, fh, separators=(",", ":"))
    write("movers/gift.html", panel)
    gift_sync_live()


def gift_sync_live():
    """Copy the GIFT panel into live.json too, the file every page already reads every minute, so the panel cannot lag behind the other prices."""
    try:
        gp = os.path.join(OUT, "movers", "gift.html")
        lp = os.path.join(OUT, "live.json")
        if not (os.path.exists(gp) and os.path.exists(lp)):
            return
        j = json.load(open(lp, encoding="utf-8"))
        j["gift"] = open(gp, encoding="utf-8").read()
        with open(lp, "w", encoding="utf-8") as f:
            json.dump(j, f, separators=(",", ":"))
    except Exception as e:
        print("[gift nifty] could not add the panel to live.json:", e, file=sys.stderr)


def run_gift_panel():
    """Panel only, no self-heal of the main prices (used by the separate GIFT Nifty workflow)."""
    os.makedirs(os.path.join(OUT, "movers"), exist_ok=True)
    run_gift(datetime.now(timezone.utc))


def run_gift_only():
    """Quick refresh of the GIFT Nifty panel alone (used every few minutes between full live refreshes)."""
    os.makedirs(os.path.join(OUT, "movers"), exist_ok=True)
    now = datetime.now(timezone.utc)
    run_gift(now)
    # self-heal: if the prices on the main page have gone stale (a failed full refresh), run the full refresh now
    try:
        cur = json.load(open(os.path.join(OUT, "live.json"), encoding="utf-8"))
        ts = cur.get("ts", {})
        age = lambda k: (int(now.timestamp()) - ts[k]) / 60 if ts.get(k) else 999
        stale = age("crypto") > 22 or (market_open(now) and age("idx") > 22)
    except Exception:
        stale = True
    if stale:
        print("[gift] main-page prices are stale, running the full live refresh", file=sys.stderr)
        run_live()


def gn_spot_line():
    """A reference line: the Nifty 50 index itself, so the futures and GIFT prices can be compared with the market."""
    try:
        lj = json.load(open(os.path.join(OUT, "live.json"), encoding="utf-8"))
        q = lj["idx"]["nifty-50"]
        t_ = (lj.get("ts") or {}).get("idx") or 0
        lt = datetime.fromtimestamp(t_, timezone.utc) + IST if t_ else None
        if lt and gn_hours(datetime.now(timezone.utc)):
            when = " as of " + lt.strftime("%H:%M") + " IST"
        elif lt:
            while lt.weekday() > 4:
                lt -= timedelta(days=1)          # weekend: the last trading day
            when = " as of market close, " + lt.strftime("%d %b")
        else:
            when = ""
        return f'<p class="mut">Nifty 50 index (for comparison): {q["last"]:,.2f} ({q.get("pct", 0):+.2f}%){when}.</p>'
    except Exception:
        return ""


def wkend_ist(now):
    """Saturday or Sunday in India: no live price stamp then, the panel shows last-close figures only."""
    return (now + IST).weekday() >= 5


def nf_inner(d, now):
    """During Indian market hours the panel shows the near-month Nifty futures; GIFT Nifty takes over after the close."""
    nf = d["nf"]
    last, prev = nf["last"], nf.get("prev")
    hm = lambda x: (datetime.fromtimestamp(x, timezone.utc) + IST).strftime("%H:%M")
    h = f'<h3>Nifty futures <span class="gp">{last:,.2f}</span></h3><p class="gbn">{last:,.2f}</p>'
    if prev:
        diff = last - prev
        h += f'<p class="{"up" if diff > 0 else "down" if diff < 0 else ""}">Change: {diff:+,.2f} ({diff / prev * 100:+.2f}%) from the previous close {prev:,.2f}</p>'
    h += (f'<p class="mut">Near-month contract, live during the Indian market (9:15 am to 3:45 pm IST). Updated {hm(nf["t"])} IST. Source: {esc(nf.get("src", ""))}{esc(" (" + nf["note"] + ")") if nf.get("note") else ""}.</p>')
    if nf.get("err"):
        h += '<p class="mut">The last price fetch failed, so this is the previous price. It retries every few minutes.</p>'
    h += ('<p class="mut" style="font-size:.8rem" hidden>Checked ' + hm(d.get("chk") or nf["t"]) + " IST" + (f' by {esc(d["by"])}' if d.get("by") else "") +
          (f'. The price last changed at {hm(nf["chg_t"])} IST' if nf.get("chg_t") else "") + ". " + esc(" | ".join(nf.get("tries") or [])) + "</p>")
    ft = nf.get("ft") or nf["t"]
    if not wkend_ist(now):
        h += f'<p class="mut" data-ft="{int(ft)}">Price as of {hm(ft)} IST.</p><p class="down gstale" data-ft="{int(ft)}" hidden></p>'
    h += gn_spot_line()
    if d.get("last"):
        g_ = d["last"]
        h += f'<p class="mut">GIFT Nifty now: {g_:,.2f} (as of {hm((d.get("raw") or {}).get("_ft") or d.get("t") or 0)} IST).</p>'
    m = gn_moods(nf.get("hist") or [], last, prev)
    rows = "".join((f'<tr><td>{esc(lab)}</td><td class="n" style="background:{zone_bg(m[tf][0])}">{m[tf][0]}</td><td>{esc(m[tf][1])}{f" <span class=mut>({esc(m[tf][2])})</span>" if m[tf][2] else ""}</td></tr>'
                    if m[tf][0] is not None else f'<tr><td>{esc(lab)}</td><td colspan="2" class="mut">Collecting history ({esc(m[tf][1])})</td></tr>') for tf, lab, _, _ in GN_TF)
    return h + (f'<h4>Nifty futures mood</h4><table class="gm"><tbody>{rows}</tbody></table>'
                '<p class="mut">Our own 0 to 100 estimate, built from this price on shorter windows because history is saved only from when this panel started. Not advice.</p>')


def gift_inner(d, now):
    nf = d.get("nf") or {}
    if gn_hours(now) and nf.get("last") and int(now.timestamp()) - (nf.get("t") or 0) < 1800:
        return nf_inner(d, now)
    last = d.get("last")
    if not last:
        return ('<h3>GIFT Nifty futures</h3><p class="mut">Price not available yet.' + (f' ({esc(d["err"])})' if d.get("err") else "") +
                ' It appears after the next live refresh if NSE allows the request. Run Test data sources to check.</p>' +
                (('<p class="mut" style="font-size:.8rem">Last check ' + (datetime.fromtimestamp(d["chk"], timezone.utc) + IST).strftime("%H:%M") + " IST. " + esc(" | ".join(d.get("tries") or [])) + "</p>") if d.get("chk") else ""))
    t = now + IST
    today = t.date().isoformat()
    cl = d.get("closes", {})
    infl = gn_hours(now)
    pool = [k for k in cl if k < today] if (infl or (t.weekday() < 5 and (t.hour, t.minute) < (9, 15))) else list(cl)
    ck = max(pool) if pool else None
    close = cl.get(ck) if ck else None
    fb = False
    if not close:
        raw_ = d.get("raw") or {}
        try:
            dc = float(str(raw_.get("daychange")).replace(",", ""))
        except ValueError:
            dc = None
        if dc is None and raw_.get("change_pct") not in (None, ""):
            try:
                dc = last - last / (1 + float(raw_["change_pct"]) / 100)
            except (ValueError, ZeroDivisionError):
                dc = None
        if dc is not None and last - dc > 0:
            close, fb, ck = last - dc, True, None
    ago = int(now.timestamp()) - (d.get("t") or 0)
    h = (f'<h3>GIFT Nifty futures <span class="gp">{last:,.2f}</span></h3>')
    h += f'<p class="gb">{last:,.2f}</p>'
    if close:
        diff = last - close
        cls = "up" if diff > 0 else "down" if diff < 0 else ""
        if fb:
            lab, ct, base, apx = "", None, None, ""
        else:
            lab = datetime.strptime(ck, "%Y-%m-%d").strftime("%a %d %b")
            ct = (d.get("close_t") or {}).get(ck)
            base = datetime(int(ck[:4]), int(ck[5:7]), int(ck[8:]), *GN_CLOSE, tzinfo=timezone.utc) - IST
        apx = "" if fb else f", approx., sampled {(datetime.fromtimestamp(ct, timezone.utc) + IST).strftime('%H:%M')} IST" if ct and abs(ct - base.timestamp()) > 900 else ""
        h += (f'<p class="mut">{"Previous close, from the data feed (our own 3:45 pm IST close is saved after the next close)" if fb else ("Previous Indian close" if infl else "At Indian market close") + f" ({esc(lab)}, 3:45 pm IST{apx})"}</p><p><b>{close:,.2f}</b></p>'
              f'<p class="{cls}">{"Now vs that close" if not infl else "Change"}: {diff:+,.2f} ({diff / close * 100:+.2f}%)</p>')
        if not infl:
            pc_ = diff / close * 100
            if abs(pc_) < 0.05:
                bd, bc, bt = "Flat", "", "Indicates a flat open for Nifty"
            elif diff > 0:
                bd, bc, bt = "Green", "up", "Indicates a gap-up (green) open for Nifty"
            else:
                bd, bc, bt = "Red", "down", "Indicates a gap-down (red) open for Nifty"
            h += (f'<p class="{bc}" style="font-weight:700;font-size:1.05em;margin:.4em 0 .1em">{"▲" if bc == "up" else "▼" if bc == "down" else "●"} {bt}</p>'
                  '')
    else:
        h += '<p class="mut">The price at the Indian close has not been captured yet. It is saved by the first live refresh after 3:45 pm IST.</p>'
    h += gn_spot_line()
    if infl and d.get("nf_err"):
        h += f'<p class="mut">Nifty futures could not be read just now, so GIFT Nifty is shown instead ({esc(d["nf_err"])}).</p>'
    if d.get("err"):
        h += '<p class="mut">The last price fetch failed, so this is the previous price. It retries every 3 minutes.</p>'
    if d.get("chk"):
        hm = lambda x: (datetime.fromtimestamp(x, timezone.utc) + IST).strftime("%H:%M")
        h += ('<p class="mut" style="font-size:.8rem" hidden>Checked ' + hm(d["chk"]) + " IST" + (f' by {esc(d["by"])}' if d.get("by") else "") +
              (f'. The price last changed at {hm(d["chg_t"])} IST (it stays the same when few trades happen)' if d.get("chg_t") else "") + ". "
              + esc(" | ".join(d.get("tries") or [])) + "</p>")
    ft = (d.get("raw") or {}).get("_ft")
    if ft and not wkend_ist(now):
        fa = int(now.timestamp()) - int(ft)
        h += f'<p class="mut" data-ft="{int(ft)}">Price as of {(datetime.fromtimestamp(ft, timezone.utc) + IST).strftime("%H:%M")} IST.</p>'
        h += f'<p class="down gstale" data-ft="{int(ft)}" data-lim="{20 if infl else 60}" hidden></p>'
    m = gn_moods(d["hist"], last, close)
    rows = "".join((f'<tr><td>{esc(lab)}</td><td class="n" style="background:{zone_bg(m[tf][0])}">{m[tf][0]}</td><td>{esc(m[tf][1])}{f' <span class="mut">({esc(m[tf][2])})</span>' if m[tf][2] else ''}</td></tr>' if m[tf][0] is not None
                    else f'<tr><td>{esc(lab)}</td><td colspan="2" class="mut">Collecting history ({esc(m[tf][1])})</td></tr>') for tf, lab, _, _ in GN_TF)
    h += (f'<h4>GIFT Nifty mood</h4><table class="gm"><tbody>{rows}</tbody></table>'
          '<p class="mut">Our own 0 to 100 estimate (not the Tickertape MMI), built from this price on shorter windows because history is saved only from when this panel started. '
          'It works after Indian market hours too. Not advice.</p>')
    return h


def gift_html():
    d = gn_load()
    now = datetime.now(timezone.utc)
    return f'<aside class="gn pend" id="gn">{gift_inner(d, now)}{oil_inner(d, now)}</aside>'


def gift_js():
    return """<script>(function(){var g=document.getElementById("gn"),b="__B__",RAW="__RAW__";g.style.visibility="hidden";
var tr=document.getElementById("trend"),os=document.getElementById("oilside");
function wkd(){var q=new Date(Date.now()+19800000),w=q.getUTCDay(),m=q.getUTCHours()*60+q.getUTCMinutes();return w===6||w===0||(w===1&&m<555)}
if(tr&&os&&wkd())tr.hidden=true;
var ready=0,lv=0,lvt=0;
function place(){if(!tr||!os||!ready)return;var o=g.querySelector(".oilbox"),wk=wkd();if(wk&&o){o.style.display="";os.innerHTML=o.outerHTML;os.hidden=false;tr.hidden=true;o.style.display="none";if(!os.getAttribute("data-c")){os.setAttribute("data-c","1");os.addEventListener("click",function(e){if(!e.target.closest("a"))os.classList.toggle("open")})}}else{os.hidden=true;tr.hidden=false;if(o)o.style.display=""}}g.addEventListener("click",function(e){if(e.target.closest("h3"))g.classList.toggle("open")});
function live(){if(!lv)return;document.querySelectorAll(".oilp").forEach(function(e){e.textContent=lv.toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:2})});document.querySelectorAll(".ostale").forEach(function(p){p.setAttribute("data-ft",lvt)});document.querySelectorAll(".oilt").forEach(function(p){var z=new Date((lvt>1e12?lvt:lvt*1000)+19800000),q=function(n){return(n<10?"0":"")+n};p.setAttribute("data-ft",lvt);p.textContent=q(z.getUTCHours())+":"+q(z.getUTCMinutes())+":"+q(z.getUTCSeconds())+", "+z.getUTCDate()+" "+["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"][z.getUTCMonth()]})}
function st(){place();live();document.querySelectorAll(".gn .gstale,#oilside .gstale").forEach(function(p){var m=Math.round((Date.now()/1000-(+p.getAttribute("data-ft")))/60);if(m>(+p.getAttribute("data-lim")||20)){p.textContent="This price is "+m+" minutes old. The automatic refresh may be paused; it recovers on its own at the next successful refresh.";p.hidden=false}else p.hidden=true})}
setInterval(st,20000);
function ft(h){var m=/data-ft="(\\d+)"/.exec(h||"");return m?+m[1]:0}
var first=1,best="",pend=RAW?3:2,tm=setTimeout(flush,3500);
function flush(){if(!first)return;first=0;ready=1;clearTimeout(tm);if(best&&ft(best)>=ft(g.innerHTML)){g.innerHTML=best;st()}st();g.style.visibility="";g.classList.remove("pend")}
function fin(){if(--pend<=0)flush()}
function put(h){if(first){if(h&&ft(h)>=ft(best))best=h;return}if(h&&ft(h)>=ft(g.innerHTML)){g.innerHTML=h;st()}}
var dbg={},dd=document.createElement("p");dd.className="mut gdbg";dd.style.cssText="display:none";g.insertAdjacentElement("afterend",dd);
function note(k,h,why){var m=/Checked (\\d\\d:\\d\\d)/.exec(h||"");dbg[k]=m?m[1]:(why||"none");dd.textContent="Latest check your browser can see (IST): site file "+(dbg.a||"...")+", live data "+(dbg.b||"...")+", GitHub "+(dbg.c||"...")}
function pull(){fetch(b+"movers/gift.html?v="+Date.now()).then(function(r){return r.ok?r.text():Promise.reject(r.status)}).then(function(h){note("a",h);put(h);fin()}).catch(function(e){note("a","","failed "+e);fin()});
fetch(b+"live.json?v="+Date.now()).then(function(r){return r.ok?r.json():Promise.reject(r.status)}).then(function(j){note("b",j.gift,j.gift?"":"no panel in it");put(j.gift);fin()}).catch(function(e){note("b","","failed "+e);fin()});
if(RAW)fetch(RAW+"?v="+Date.now()).then(function(r){return r.ok?r.json():Promise.reject(r.status)}).then(function(j){note("c",j.html,j.html?"":"no panel in it");put(j.html);fin()}).catch(function(e){note("c","","failed "+e);fin()});else note("c","","off")}
function dl(){if(document.hidden)return;var x=g.querySelector(".gb");if(!x)return;var old=+x.textContent.replace(/,/g,"");
fetch("https://scanner.tradingview.com/global/scan",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({symbols:{tickers:["NSEIX:NIFTY1!"],query:{types:[]}},columns:["close","update_mode"]})})
.then(function(r){return r.json()}).then(function(j){var w=j.data&&j.data[0]&&j.data[0].d;if(!w||!w[0]||/delayed/.test(w[1]||""))return;var v=+w[0];if(!(v>1000)||Math.abs(v/old-1)>0.03)return;
x.textContent=v.toLocaleString("en-IN",{minimumFractionDigits:2,maximumFractionDigits:2});var h=g.querySelector("h3 .gp");if(h)h.textContent=x.textContent;
var n=g.querySelector(".gv");if(!n){n=document.createElement("p");n.className="mut gv";x.insertAdjacentElement("afterend",n)}
n.textContent="Live price read from TradingView in your browser at "+new Date().toLocaleTimeString("en-GB",{timeZone:"Asia/Kolkata",hour:"2-digit",minute:"2-digit"})+" IST."}).catch(function(){})}
function dlo(){if(document.hidden)return;var ok=function(px){px=+px;if(!(px>0))return;lv=px;lvt=Math.round(Date.now()/1000);live();st()};
fetch("https://public.coindcx.com/market_data/v3/current_prices/futures/rt").then(function(r){return r.json()}).then(function(j){var p=j.prices&&j.prices["B-CL_USDT"];if(!p)throw 0;ok(p.ls||p.mp)}).catch(function(){fetch("https://api.hyperliquid.xyz/info",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({type:"allMids",dex:"xyz"})}).then(function(r){return r.json()}).then(function(j){ok(j["xyz:CL"])}).catch(function(){})})}
setInterval(dlo,30000);setTimeout(dlo,1800);
setInterval(dl,30000);setTimeout(dl,1500);
setInterval(function(){if(!document.hidden)pull()},45000);
setTimeout(st,300);
setTimeout(pull,1200)})();</script>""".replace("__B__", url("")).replace("__RAW__", gift_raw_url())


def gift_raw_url():
    """GitHub serves repository files straight away (no site publish needed), so the panel can read the newest saved price from there."""
    m = re.match(r"https?://([^./]+)\.github\.io/([^/]+)", BASE_URL)
    return f"https://raw.githubusercontent.com/{m.group(1)}/{m.group(2)}/main/data/gift_nifty.json" if m else ""


def sf_html():
    return ('<aside class="sf" id="sf"><h3>Check a stock or coin</h3><input id="sfq" type="search" placeholder="Type a name, e.g. TCS or Bitcoin" autocomplete="off">'
            '<ul id="sfs"></ul><div id="sfr"><p class="mut">Type a name to see its momentum on 15 min, 1 hour, 4 hours and today, and whether a winning pattern is signalling.</p></div></aside>')


def sf_js():
    return """<script>(function(){var s=document.getElementById("sf"),q=document.getElementById("sfq"),ul=document.getElementById("sfs"),r=document.getElementById("sfr"),D=null,b="__B__",ld=0;
function get(cb){if(D&&Date.now()-ld<300000)return cb();fetch(b+"movers/search.json?v="+Date.now()).then(function(x){return x.json()}).then(function(j){D=j;ld=Date.now();cb()}).catch(function(){r.innerHTML="<p class='mut'>The search data is not available yet. It fills in after the next live refresh.</p>"})}
function esc(t){return String(t).replace(/[&<>"]/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]})}
function sug(){var v=q.value.trim().toLowerCase();ul.innerHTML="";if(v.length<1)return;get(function(){var m=D.a.filter(function(a){return a.n.toLowerCase().indexOf(v)>=0||a.s.toLowerCase().indexOf(v)>=0});
m.sort(function(a,c){return (a.n.toLowerCase().indexOf(v)===0?0:1)-(c.n.toLowerCase().indexOf(v)===0?0:1)});
ul.innerHTML=m.slice(0,8).map(function(a){return "<li data-i='"+D.a.indexOf(a)+"'>"+esc(a.n)+" <span class='mut'>"+esc(a.g)+"</span></li>"}).join("")||"<li class='mut'>Not in the scan list</li>"})}
function pc(x){return x==null?"n/a":(x>0?"+":"")+x.toFixed(2)+"%"}
function show(a){ul.innerHTML="";var up=0,dn=0,h="<h4>"+(a.u?"<a href='"+a.u+"'>"+esc(a.n)+"</a>":esc(a.n))+" <span class='mut'>"+esc(a.g)+"</span></h4>",sigs=[];
D.fr.forEach(function(fr){var e=a.f[fr[0]];if(!e)return;var z=e[2],rt=e[1],ab=z==null?0:Math.abs(z),str=ab>=2?"strong":ab>=1?"moderate":"quiet",dir=rt>0?"up":rt<0?"down":"flat";
if(str!=="quiet"){if(rt>0)up++;else if(rt<0)dn++}
var stale=a.g!=="Crypto"&&e[9]&&Date.now()/1000-e[9]>10800;
var pt=D.p[e[4]]||["No clear pattern",0],ps;
if(!pt[1])ps="No clear pattern right now.";else if(e[8]){ps="<b>"+(e[8]>0?"Signal: up":"Signal: down")+".</b> "+esc(pt[0])+" has been winning lately ("+e[6]+"% right way in "+e[7]+" cases).";sigs.push(fr[1]+": "+(e[8]>0?"up":"down"))}
else if(e[5]==="fail")ps=esc(pt[0])+" is failing lately ("+e[6]+"% right way), so no signal.";else ps=esc(pt[0])+": no proven record yet, so no signal.";
h+="<div class='sfr'><b>"+fr[1]+"</b>"+(stale?" <span class='mut'>(last session)</span>":"")+"<br>"+esc(e[0])+" <span class='tp'>"+pc(rt)+"</span><div class='mut'>"+str.charAt(0).toUpperCase()+str.slice(1)+" move "+dir+(z!=null?" ("+(z>0?"+":"")+z+" normal swings)":"")+(e[3]?", volume "+e[3]+"x normal":"")+"</div><div>"+ps+"</div></div>"});
var tilt=up>dn?"Momentum tilts up":dn>up?"Momentum tilts down":"No clear momentum tilt";
h=h.replace("</h4>","</h4><p><b>"+tilt+"</b> ("+up+" up, "+dn+" down of the time frames with a notable move). "+(sigs.length?"Winning-pattern signals: "+sigs.join(", ")+".":"No winning-pattern signal right now.")+"</p>");
r.innerHTML=h+"<p class='mut'>Based on our own replay of recent bars. A statistical record, not advice or a forecast.</p>"}
q.addEventListener("input",sug);q.addEventListener("keydown",function(e){if(e.key==="Enter"){var l=ul.querySelector("li[data-i]");if(l)show(D.a[+l.getAttribute("data-i")])}});
ul.addEventListener("click",function(e){var l=e.target.closest("li[data-i]");if(l)show(D.a[+l.getAttribute("data-i")])});
s.querySelector("h3").addEventListener("click",function(){s.classList.toggle("open")})})();</script>""".replace("__B__", url(""))


def write_movers_fragments(frames=None):
    write("movers/trend.html", trend_html())
    write("movers/search.json", search_json())
    for f in (frames or [x[0] for x in MV_FRAMES]):
        write(f"movers/{f}.html", mv_panel(f))


def mv_js():
    return """<script>(function(){var s=document.getElementById('mv');if(!s)return;var body=document.getElementById('mv-body'),tabs=s.querySelectorAll('.tabs button'),chips=s.querySelectorAll('.chips button');
var cur='1d',grp='all',base=s.getAttribute('data-base'),N=%d;
function render(){body.querySelectorAll('.lst').forEach(function(l){var rows=[].slice.call(l.querySelectorAll('tbody tr[data-g]')),open=l.getAttribute('data-open')==='1',vis=rows.filter(function(r){return grp==='all'||(' '+r.getAttribute('data-g')+' ').indexOf(' '+grp+' ')>=0}),k=0;
rows.forEach(function(r){var m=vis.indexOf(r)>=0;if(m)k++;r.hidden=!(m&&(open||k<=N))});
var t=l.querySelector('table'),e=l.querySelector('.empty'),b=l.querySelector('.more');if(t)t.hidden=vis.length===0;if(e)e.hidden=vis.length>0;
if(b){if(vis.length>N){b.hidden=false;b.textContent=open?'Show fewer':'Show all '+vis.length}else b.hidden=true}});
body.querySelectorAll('.near').forEach(function(n){n.hidden=n.getAttribute('data-g')!==grp})}
body.addEventListener('click',function(ev){var b=ev.target.closest&&ev.target.closest('.more');if(!b)return;var l=b.parentNode;l.setAttribute('data-open',l.getAttribute('data-open')==='1'?'0':'1');render()});
function load(f){cur=f;tabs.forEach(function(b){b.className=b.getAttribute('data-f')===f?'on':''});
fetch(base+'movers/'+f+'.html?v='+Date.now()).then(function(r){return r.ok?r.text():Promise.reject()}).then(function(h){if(cur===f){var o=[].map.call(body.querySelectorAll('.st[open]'),function(){return 0});body.innerHTML=h;render()}}).catch(function(){})}
tabs.forEach(function(b){b.onclick=function(){load(b.getAttribute('data-f'))}});
var fn=s.querySelector('.fnote');chips.forEach(function(b){b.onclick=function(){grp=b.getAttribute('data-g');chips.forEach(function(x){x.className=x===b?'on':''});if(fn)fn.hidden=grp!=='FO';render()}});
render();setInterval(function(){if(!document.hidden)load(cur)},60000);})();</script>""" % MV_PAGE_N


def movers_html():
    if not movers_on() or not any(ROWS[f] for f in ROWS):
        return ""
    cfg = mvc()
    tabs = "".join(f'<button data-f="{f}"{" class=on" if f == "1d" else ""}>{lab}</button>' for f, lab, _ in MV_FRAMES)
    groups = ["India", "US", "Crypto", "Global"]
    chips = '<button class="on" data-g="all">All</button>' + "".join(f'<button data-g="{g}">{g}</button>' for g in groups[:1]) + \
        '<button data-g="FO">India F&amp;O</button>' + "".join(f'<button data-g="{g}">{g}</button>' for g in groups[1:])
    return f"""<section id="mv" data-base="{esc(url(''))}"><h2>Movers and setups</h2>
<p class="mut">{MV["n"]} stocks, coins, indices and commodities scanned from price and volume data. Pick a time frame; the short ones refresh with the live prices.</p>
{cta("charts", "Want live charts of these?")}<div class="tabs">{tabs}</div><div class="chips">{chips}</div>
<p class="mut fnote" hidden>India F&amp;O shows the cash-market price of every stock and index that has futures and options on NSE, so a big move here is a big move in the underlying of those contracts. Prices of the individual futures and option contracts (premiums, open interest) are not available from free sources, so they are not shown.</p>
<div id="mv-body">{mv_panel("1d")}</div>
<p class="note"><strong>Disclaimer:</strong> these lists are based only on past price and volume data. They are statistical screens, not predictions, recommendations or advice, and they do not guarantee any result. Markets can move against any pattern. Do your own research and speak to a registered adviser before you trade.</p>
<details><summary>How these lists are calculated</summary>
<p><strong>Time frames.</strong> 15 min, 1 hour and 1 day use bars of that size. 4 hours is built from hourly bars, 1 week from five daily bars (seven for crypto) and 1 month from monthly bars. Each frame is judged against the asset's own normal swing for that bar size.</p>
<p><strong>Momentum.</strong> An asset is listed when its latest bar moves at least a set amount (15 min {MV_MIN["15m"][0]}%, 1 hour {MV_MIN["1h"][0]}%, 4 hours {MV_MIN["4h"][0]}%, 1 day {MV_MIN["1d"][0]}%, 1 week {MV_MIN["1w"][0]}%, 1 month {MV_MIN["1m"][0]}%; double for crypto), at least 1.5 times its normal swing, and volume is above its recent average. Indices, commodities, currencies and crypto have no reliable volume here, so they need a move of 2 times the normal swing instead. For the wider crypto list the 1 hour, 1 day, 1 week and 1 month moves come from the exchange-wide figures with at least $5 million traded.</p>
<p><strong>Winning patterns and learning.</strong> At every refresh, each asset's last 5 to 10 sessions of bars are replayed. At each bar the pattern is named (breakout, pullback and so on) and the next {LRN_H} bars are checked, in units of that asset's normal swing. A pattern (alone, or with a refinement such as trend or volatility) issues live signals only while it wins clearly in both the older and the newest part of the window and the win rate is at least 55%. Patterns that fail or are unproven never issue signals; the scoreboard lists them with what changed and which refinement is being tested. Signals we issue are scored {LRN_H} bars later and a pattern that keeps failing live is dropped. The window is short and assets move together, so a winning pattern can stop working at any time.</p>
<p><strong>Potential.</strong> Each asset gets a score from its recent trend (scaled by its normal swing), where it sits in its recent high-low range, whether volume confirms, and an adjustment when it looks overbought (RSI above 75) or oversold (below 25). Only scores of 1.0 or more are listed. "Signals" counts how many of five checks agree. "Possible move" is the asset's own average range per bar over the last 14 bars, shown as half to one full range in the direction of the lean. It describes how far the asset typically moves in that period, not where it will go.</p>{cal_note()}</details>
</section>{mv_js()}"""


def home_page(fx, markets, moods, coins, fng, usd_inr, hist, today):
    hero = mood_hero(moods, fng)
    sections = mood_board(moods, fng)
    mk = ""
    if markets:
        rows = ""
        for s in CONFIG["indian_symbols"]:
            d = markets.get(s["slug"])
            if d:
                m = index_metrics(d["pts"])
                rows += (f'<tr><td><a href="{url(s["slug"] + "-today/")}">{esc(s["name"])}</a></td>'
                         f'<td class="n">{live("i|" + s["slug"] + "|last", "idx", indian(m["last"]))}</td>'
                         f'<td class="n">{pct_html(m["pct"], "i|" + s["slug"] + "|pct")}</td></tr>')
        mk = f'<h2>Indian markets</h2>{stale_note(markets)}<table><thead><tr><th>Index</th><th class="n">Level</th><th class="n">Day</th></tr></thead><tbody>{rows}</tbody></table>'
    cr = ""
    if coins:
        rows = "".join(f'<tr><td><a href="{url(coin_slug(c) + "/")}">{esc(c["name"])}</a></td>'
                       f'<td class="n">{live("c|" + c["id"] + "|usd", "usd", "$" + fmt_usd(c["usd"]))}</td>'
                       f'<td class="n">{pct_html(c["ch24"], "c|" + c["id"] + "|ch24")}</td></tr>' for c in coins[:6])
        cr = (f'<h2 id="crypto-h">Crypto</h2><table><thead><tr><th>Coin</th><th class="n">USD</th><th class="n">24h</th></tr></thead><tbody>{rows}</tbody></table>'
              f'<p><a href="{url("crypto/")}">All crypto prices</a></p>')
    fxs = ""
    if fx:
        rows = ""
        for c in CURS:
            code = c["code"]
            if code in fx:
                pts = fx_series(hist, code, 60)
                chg = pct_html((pts[-1][1] - pts[-2][1]) / pts[-2][1] * 100) if len(pts) >= 2 else ""
                rows += (f'<tr><td><a href="{url(pair_slug(code) + "/")}">{esc(code)} to INR</a><div class="mut">{esc(c["name"])}</div></td>'
                         f'<td class="n">&#8377;{fmt_rate(fx[code])}</td><td class="n">{chg}</td>'
                         f'<td><a href="{url(send_slug(c) + "/")}">Send from {esc(c["country"])}</a></td></tr>')
        fxs = (f'<h2 id="rates">Exchange rates to INR</h2><table><thead><tr><th>Currency</th><th class="n">1 unit in INR</th>'
               f'<th class="n">Day</th><th>Guide</th></tr></thead><tbody>{rows}</tbody></table>')
    jl = [("Mood", "mood", True), ("Movers", "mv", movers_on() and any(ROWS[f] for f in ROWS)), ("Futures and live index options", "fo", bool(FO)),
          ("All mood scores", "moodtable", True), ("Live prices", "prices", True), ("Global markets", "global", bool(G["daily"])), ("Crypto", "crypto-h", bool(coins)),
          ("Rates", "rates", bool(fx))]
    jump = '<nav class="jn" aria-label="Jump to a section">' + "".join(f'<a href="#{i}">{esc(n)}</a>' for n, i, ok in jl if ok) + f'<a href="{url("journal/")}">Signal journal</a></nav>'
    trend = (f'<aside class="trend" id="trend">{trend_html()}</aside><aside class="trend gn" id="oilside" hidden></aside><script>(function(){{var q=new Date(Date.now()+19800000),w=q.getUTCDay(),m=q.getUTCHours()*60+q.getUTCMinutes(),t=document.getElementById("trend");if(t&&(w===6||w===0||(w===1&&m<555)))t.hidden=true}})()</script>{trend_js()}') if movers_on() and ROWS.get("15m") else ""
    left = gift_html() + gift_js()
    if movers_on() and ROWS.get("15m"):
        left += sf_html() + sf_js()
    trend += f'<div class="lside">{left}</div>'
    body = f"""<h1 class="hm">Global Market Mood Index</h1>
{jump}{trend}<div id="mood">{hero}</div>{movers_html()}{fo_html()}<div id="moodtable">{sections}</div><h2 id="prices" style="margin-top:1.4em">Live prices</h2>{mk}{home_global()}{cr}{cta("markets", "Want to invest?")}{cta("crypto", "Buying crypto in India?")}{fxs}{cta("currency", "Sending money to India?")}
{data_status()}<p class="note">{esc(DISC_MARKET)}</p>"""
    tag = CONFIG.get("tagline") or "Market mood for India, crypto, global markets, commodities and currencies"
    return page(f"{SITE}: {tag}", tag + ".",
                "", body, today)


def static_pages(today):
    about = f"""<h1>About {esc(SITE)}</h1>
<p>{esc(SITE)} publishes daily reference data: exchange rates to the Indian rupee, headline Indian index levels, crypto prices and sentiment scores.
Everything is generated automatically once a day from public data feeds.</p>
<p>Sources: open.er-api.com and Frankfurter (exchange rates), CoinPaprika (crypto prices), alternative.me (Crypto Fear &amp; Greed Index), Yahoo Finance (index closes).
The India Market Mood is this site's own estimate and is not the Tickertape Market Mood Index.</p>
<p class="note">{esc(DISC_AFF)} {esc(DISC_RATE)}</p><p class="note">{esc(DISC_MARKET)}</p><p>Contact: {esc(CONFIG.get('contact_email', ''))}</p>"""
    privacy = f"""<h1>Privacy policy</h1>
<p>{esc(SITE)} does not ask you to create an account and does not collect personal information through forms.</p>
<p>If advertising is enabled, third-party vendors such as Google may use cookies to serve ads based on your visits to this and other sites.
You can opt out of personalised advertising in Google's Ads Settings.</p>
<p>Outbound links to partner services may be affiliate links and are marked as such; those sites have their own privacy policies.</p>
<p>Contact: {esc(CONFIG.get('contact_email', ''))}</p>"""
    return {"journal/index.html": journal_page(today), "journal/momentum/": momentum_page(today), "about/": page(f"About {SITE}", f"About {SITE} and its data sources.", "about/", about, today),
            "privacy/": page(f"Privacy policy - {SITE}", f"Privacy policy for {SITE}.", "privacy/", privacy, today)}


# ================================================================ live refresh
def live_label(now):
    return (now + IST).strftime("%d %b %H:%M IST")


def live_from_build(coins, markets, moods, usd_inr, now, prev=None):
    """live.json as of the daily build, so the pages and the file always agree after a rebuild."""
    d = {"t": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "label": live_label(now), "usd_inr": usd_inr,
         "crypto": {}, "idx": {}, "mood": {}}
    for c in coins or []:
        d["crypto"][c["id"]] = {"usd": c["usd"], "ch24": c["ch24"], "ch7d": c["ch7d"]}
    for slug, mk in markets.items():
        m = index_metrics(mk["pts"])
        d["idx"][slug] = {"last": m["last"], "chg": m["chg"], "pct": m["pct"]}
    for tf, m in moods.items():
        d["mood"][tf] = {"score": m["score"], "label": m["label"]}
    d["gl"], d["gm"] = {}, {}
    for a in G["assets"]:
        m = g_metrics(a["slug"])
        d["gl"][a["slug"]] = {"last": m["last"], "chg": m["chg"], "pct": m["pct"]}
        d["gm"][a["slug"]] = {tf: {"score": x["score"], "label": x["label"]} for tf, x in G["moods"].get(a["slug"], {}).items()}
    d["series"] = (prev or {}).get("series", {})
    d["ts"] = dict((prev or {}).get("ts", {}))
    d["ts"]["build"] = int(now.timestamp())
    return d


def market_open(now):
    t = now + IST
    return t.weekday() < 5 and (9, 0) <= (t.hour, t.minute) <= (18, 0)


def yahoo_quote(sym, slug):
    """(latest price, previous close or None) from Yahoo's chart endpoint."""
    if FIX:
        d = fixture(f"yahoo_{slug}.json")
    else:
        time.sleep(0.4)
        d = yahoo_get(sym, "1d", "5m")
    meta = d["chart"]["result"][0].get("meta") or {}
    last = meta.get("regularMarketPrice")
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    if last is None:
        raise RuntimeError(f"no live price for {sym}")
    res = d["chart"]["result"][0]
    ts = res.get("timestamp") or []
    cl = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    QX[slug] = {"series": downsample(ts, cl), "off": int(meta.get("gmtoffset") or 0),
                "rt": int(meta.get("regularMarketTime") or (ts[-1] if ts else time.time()))}
    return float(last), (float(prev) if prev else None)


def period_key(d, tf):
    if TFS[tf].get("intraday"):
        dt = datetime.strptime(d, "%Y-%m-%d %H:%M")
        if tf == "hourly":
            dt -= timedelta(minutes=15)          # NSE hourly bars start at :15
            return (dt.date(), dt.hour)
        return (dt.date(), dt.hour, dt.minute // 15)
    if tf == "daily":
        return d
    y, mth, dd = (int(x) for x in d.split("-"))
    if tf == "weekly":
        iso = date(y, mth, dd).isocalendar()
        return (iso[0], iso[1])
    return (y, mth)


def with_live(series, price, tf, today):
    """Series with its latest bar set to the live price (or a new bar if a new period has started)."""
    out = [list(x) for x in series]
    if out and period_key(out[-1][0], tf) == period_key(today, tf):
        out[-1][1] = price
    else:
        out.append([today, price])
    return out


# ================================================================ price source chain
# Order tried for every live price: 1) Yahoo Finance, 2) CNBC quote feed (no key), 3) derived values
# (rupee pairs from the daily exchange rates; Bitcoin and Ethereum from the crypto source).
# Both Yahoo and CNBC are unofficial public endpoints. Run the "Test data sources" workflow to see which work from GitHub.
CNBC_MAP = {   # our slug -> CNBC symbol. A wrong or unknown symbol is simply skipped; edit here or add "cnbc" to a config entry.
    "nifty-50": ".NSEI", "bank-nifty": ".NSEBANK",   # confirmed working by the source test
    "sensex": [".BSESN", ".SENSEX", "IN:SENSEX"], "india-vix": [".INDIAVIX", ".NIFVIX", "IN:INDIAVIX"],
    "sp500-futures": ["@SP.1", "@ES.1"], "nasdaq-futures": ["@ND.1", "@NQ.1"], "dow-futures": ["@DJ.1", "@YM.1"],
    "gold": "@GC.1", "silver": "@SI.1", "brent-crude": "@LCO.1", "wti-crude": "@CL.1",
    "ftse-100": ".FTSE", "dax": ".GDAXI", "nikkei-225": ".N225", "hang-seng": ".HSI",
    "dxy": ".DXY", "usd-inr-fx": "INR=", "eur-usd": "EUR=",
}
FX_DERIVE = {"usd-inr-fx": ("USD", None), "eur-inr-fx": ("EUR", None), "gbp-inr-fx": ("GBP", None), "eur-usd": ("EUR", "USD")}
_CNBC = {}


def cnbc_list(v):
    return [] if not v else ([v] if isinstance(v, str) else list(v))


def cnbc_pick(slug, override, table):
    """First candidate CNBC symbol that the feed returned, as (symbol, quote) or (None, None)."""
    for c in ([override] if override else cnbc_list(CNBC_MAP.get(slug))):
        if c in table:
            return c, table[c]
    return None, None


def _num(v):
    try:
        return float(str(v).replace(",", "").replace("%", "").replace("+", "").strip())
    except Exception:
        return None


def fetch_cnbc_all():
    """One batched request for every mapped symbol. Returns {cnbc symbol: (last, prev, epoch)}; cached for the run."""
    if _CNBC:
        return _CNBC
    syms = sorted({c for v in CNBC_MAP.values() for c in cnbc_list(v)} | {a["cnbc"] for a in global_assets() if a.get("cnbc")}
                  | {x["cnbc"] for x in CONFIG.get("indian_symbols", []) if x.get("cnbc")})
    if FIX:
        d = fixture("cnbc.json")
    else:
        url_ = ("https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol?symbols="
                + quote("|".join(syms), safe="|@.=") + "&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json&events=1")
        req = urllib.request.Request(url_, headers=YUA)
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.loads(r.read().decode("utf-8"))
    rows = (d or {}).get("FormattedQuoteResult", {}).get("FormattedQuote", [])
    if isinstance(rows, dict):
        rows = [rows]
    for q in rows:
        last = _num(q.get("last"))
        if last is None or last <= 0:
            continue
        prev = _num(q.get("previous_day_closing"))
        if prev is None and _num(q.get("change")) is not None:
            prev = last - _num(q.get("change"))
        ts = int(datetime.now(timezone.utc).timestamp())
        lt = str(q.get("last_time") or "")
        try:
            if len(lt) > 5 and lt[-5] in "+-" and lt[-3] != ":":
                lt = lt[:-2] + ":" + lt[-2:]
            ts = int(datetime.fromisoformat(lt).timestamp())
        except Exception:
            pass
        _CNBC[q.get("symbol")] = (last, prev if prev and prev > 0 else None, ts)
    if not _CNBC:
        raise RuntimeError("CNBC returned no usable quotes")
    return _CNBC


PERP_MAP = {"sp500-futures": "SP500", "nasdaq-futures": "XYZ100", "gold": "GOLD", "silver": "SILVER",
            "wti-crude": "CL", "brent-crude": "BRENTOIL", "nikkei-225": "JP225",
            "natural-gas": "NATGAS", "copper": "COPPER"}
_PERP = {}


def fetch_perps():
    """Mid prices of 24/7 perpetual contracts (index, gold, oil) from Hyperliquid's public, key-free info API.
    Returns {"SP500": 7396.0, ...}; cached for the run. Raises on network failure."""
    if _PERP:
        return _PERP
    if FIX:
        d = fixture("perps.json")
    else:
        req = urllib.request.Request("https://api.hyperliquid.xyz/info", method="POST",
                                     data=json.dumps({"type": "allMids", "dex": "xyz"}).encode(),
                                     headers={**YUA, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.loads(r.read().decode("utf-8"))
    for k, v in (d or {}).items():
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if f > 0:
            _PERP[str(k).split(":")[-1].upper()] = f
    return _PERP


def perp_quote(slug):
    """(last, prev, epoch) from the 24/7 perpetual price; prev is the last regular-session close we hold. None if unavailable."""
    coin = PERP_MAP.get(slug)
    if not coin:
        return None
    last = None
    try:
        last = fetch_perps().get(coin)
    except Exception as e:
        print(f"[live {slug}] perpetual feed failed: {e}", file=sys.stderr)
    if not last and slug in ("wti-crude", "brent-crude"):
        for fn in (oil_cdcx, oil_bybit, oil_okx):   # other 24/7 crude oil perpetuals
            try:
                r = fn()
                last = r[0] if isinstance(r, (tuple, list)) else r
            except Exception as e:
                print(f"[live {slug}] {fn.__name__} failed: {e}", file=sys.stderr)
            if last:
                break
    if not last:
        return None
    dd = cache_get(f"yahoo_{slug}") or []
    prev = dd[-1][1] if dd else None
    return last, prev, int(datetime.now(timezone.utc).timestamp())


def get_quote(sym, slug, cnbc=None):
    """(last, prev) from the first source that works; QX[slug] records the series, time and source used."""
    try:
        r = yahoo_quote(sym, slug)
        QX.setdefault(slug, {})["src"] = "Yahoo Finance"
        return r
    except Exception as e:
        yerr = e
    if cnbc or CNBC_MAP.get(slug):
        try:
            _, q = cnbc_pick(slug, cnbc, fetch_cnbc_all())
            if q:
                last, prev, ts = q
                QX[slug] = {"series": None, "off": 0, "rt": ts, "src": "CNBC"}
                print(f"[live {slug}] Yahoo failed, used CNBC", file=sys.stderr)
                return last, prev
        except Exception as e:
            print(f"[live {slug}] CNBC also failed: {e}", file=sys.stderr)
    raise yerr


def derived_fx(slug):
    """(last, prev, epoch) for a rupee or EUR/USD pair from the daily exchange-rate history, or None."""
    spec = FX_DERIVE.get(slug)
    hist = load_history()
    days = sorted(hist)
    if not spec or not days:
        return None

    def val(day):
        h = hist[day]
        a = h.get(spec[0])
        b = h.get(spec[1]) if spec[1] else 1.0
        return a / b if a and b else None

    last = val(days[-1])
    prev = val(days[-2]) if len(days) > 1 else None
    if not last:
        return None
    ts = int(datetime.strptime(days[-1], "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    return last, prev, ts


# ---- India futures and options, end of day: NSE's public file first, BSE's file as the second source, last saved copy as the third ----
FO_FILE = os.path.join(DATA, "fo_eod.json")
FO_URLS = [("NSE", "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{d}_F_0000.csv.zip"),
           ("BSE", "https://www.bseindia.com/download/Bhavcopy/Derivative/BhavCopy_BSE_FO_0_0_0_{d}_F_0000.CSV")]
FO_COLS = {"tp": ("FinInstrmTp",), "sym": ("TckrSymb",), "xp": ("XpryDt", "FininstrmActlXpryDt"), "k": ("StrkPric",), "ot": ("OptnTp",),
           "c": ("ClsPric", "LastPric"), "p": ("PrvsClsgPric",), "oi": ("OpnIntrst",), "doi": ("ChngInOpnIntrst",),
           "v": ("TtlTradgVol",), "tv": ("TtlTrfVal",), "lot": ("NewBrdLotQty",), "dt": ("TradDt", "BizDt")}
FO_INDEX = ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX", "BANKEX")
FO_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
         "Accept": "*/*", "Referer": "https://www.nseindia.com/"}
FO = {}


def fo_download(url):
    import io, zipfile
    with urllib.request.urlopen(urllib.request.Request(url, headers=FO_UA), timeout=40) as r:
        raw = r.read()
    if url.lower().endswith(".zip"):
        z = zipfile.ZipFile(io.BytesIO(raw))
        raw = z.read(z.namelist()[0])
    return raw.decode("utf-8", "replace")


def fo_iso(x):
    x = (x or "").strip()
    for f in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y", "%d%b%Y", "%Y%m%d"):
        try:
            return datetime.strptime(x[:11] if "%b" in f else x[:10], f).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return x[:10]


def fo_parse(text, ex):
    import csv, io
    rd = csv.DictReader(io.StringIO(text))
    hdr = {h.strip().lower(): h for h in (rd.fieldnames or [])}
    col = {k: next((hdr[a.lower()] for a in names if a.lower() in hdr), None) for k, names in FO_COLS.items()}
    if not (col["sym"] and col["c"] and col["oi"]):
        raise RuntimeError("unexpected columns: " + ", ".join(list(hdr)[:12]))

    def num(r, k):
        try:
            return float(r.get(col[k]) or 0) if col[k] else 0.0
        except ValueError:
            return 0.0
    out = []
    for r in rd:
        ot = (r.get(col["ot"]) or "").strip().upper() if col["ot"] else ""
        out.append({"ex": ex, "sym": (r.get(col["sym"]) or "").strip(), "tp": (r.get(col["tp"]) or "").strip() if col["tp"] else "",
                    "xp": fo_iso(r.get(col["xp"])) if col["xp"] else "", "k": num(r, "k"), "ot": ot if ot in ("CE", "PE") else "",
                    "c": num(r, "c"), "p": num(r, "p"), "oi": num(r, "oi"), "doi": num(r, "doi"), "v": num(r, "v"), "tv": num(r, "tv"),
                    "lot": num(r, "lot"), "dt": fo_iso(r.get(col["dt"])) if col["dt"] else ""})
    return [x for x in out if x["sym"]]


def fo_fetch():
    """(rows, trade date, source text). Tries the last seven weekdays: NSE file first, then the BSE file for the same day."""
    day = datetime.now(timezone.utc) + IST
    if FIX:
        rows = []
        for ex, nm in (("NSE", "fo_nse.csv"), ("BSE", "fo_bse.csv")):
            p = os.path.join(FIX, nm)
            if os.path.exists(p):
                rows += fo_parse(open(p, encoding="utf-8").read(), ex)
        return rows, (rows[0]["dt"] if rows else ""), "NSE and BSE"
    errs = []
    for _ in range(9):
        if day.weekday() < 5:
            d = f"{day:%Y%m%d}"
            rows, srcs = [], []
            for ex, u in FO_URLS:
                try:
                    rows += fo_parse(fo_download(u.format(d=d)), ex)
                    srcs.append(ex)
                except Exception as e:
                    errs.append(f"{ex} {d}: {str(e)[:60]}")
            if rows:
                return rows, f"{day:%Y-%m-%d}", " and ".join(srcs)
        day -= timedelta(days=1)
    raise RuntimeError("; ".join(errs[-4:]))


def fo_analyze(rows, dt):
    def pc(r):
        return (r["c"] - r["p"]) / r["p"] * 100 if r["p"] > 0 else 0.0

    def oic(r):
        prev = r["oi"] - r["doi"]
        return r["doi"] / prev * 100 if prev > 0 else 0.0
    # contracts that expire on the trade date itself are settled at the index level, so their closing price is not a premium: leave them out
    opts = [r for r in rows if r["ot"] and r["xp"] > dt]
    futs = [r for r in rows if not r["ot"] and (r["tp"] in ("STF", "IDF", "") or r["tp"].endswith("F")) and r["xp"] > dt]
    near = {}
    for r in futs:
        if r["sym"] not in near or r["xp"] < near[r["sym"]]["xp"]:
            near[r["sym"]] = r
    # Open interest is summed over every expiry of the contract: in the last days before expiry the traders roll over into the next
    # month, which empties the nearest expiry (OI -50%) and made nearly every stock look like unwinding or covering.
    tot = {}
    for r in futs:
        t = tot.setdefault(r["sym"], [0, 0, 0])
        t[0] += r["oi"]; t[1] += r["doi"]; t[2] += r["v"]
    cls = {"Top futures gainers": [], "Top futures losers": [], "Long buildup": [], "Short buildup": [], "Short covering": [], "Long unwinding": []}
    for r in near.values():
        oi_t, doi_t, v_t = tot[r["sym"]]
        if v_t < 100 or oi_t <= 0:
            continue
        a = pc(r)
        prev = oi_t - doi_t
        b = doi_t / prev * 100 if prev > 0 else 0.0
        item = {"n": r["sym"], "x": r["xp"], "c": r["c"], "a": round(a, 2), "b": round(b, 1), "oi": oi_t}
        if a > 0:
            cls["Top futures gainers"].append(item)
        elif a < 0:
            cls["Top futures losers"].append(item)
        if abs(a) < 0.3 or abs(b) < 1:
            continue
        if a > 0 and b > 0:
            cls["Long buildup"].append(item)
        elif a < 0 and b > 0:
            cls["Short buildup"].append(item)
        elif a > 0 and b < 0:
            cls["Short covering"].append(item)
        else:
            cls["Long unwinding"].append(item)
    for k in cls:
        cls[k] = sorted(cls[k], key=(lambda i: -i["a"]) if k == "Top futures gainers" else (lambda i: i["a"]) if k == "Top futures losers" else (lambda i: -abs(i["b"])))[:8]
    # keep the two nearest expiries per underlying
    exps = {}
    for r in opts:
        exps.setdefault(r["sym"], set()).add(r["xp"])
    keep = {s: sorted(e)[:2] for s, e in exps.items()}
    live = [r for r in opts if r["xp"] in keep[r["sym"]]]

    def nm(r):
        try:
            xp = datetime.strptime(r["xp"], "%Y-%m-%d").strftime("%d %b")
        except ValueError:
            xp = r["xp"]
        return f'{r["sym"]} {xp} {r["k"]:g} {r["ot"]}'
    mov = [r for r in live if r["p"] >= 3 and 0 < r["c"] < max(r["k"], 1) and r["v"] >= 1000]
    gain = sorted(mov, key=lambda r: -pc(r))[:10]
    lose = sorted(mov, key=lambda r: pc(r))[:10]
    oi = sorted([r for r in live if r["oi"] >= 50000 and r["doi"] > 0], key=lambda r: -oic(r))[:10]
    row = lambda r: {"n": nm(r), "c": r["c"], "a": round(pc(r), 1), "b": round(oic(r), 1), "v": r["v"], "oi": r["oi"]}
    idx = []
    for s in FO_INDEX:
        if s not in keep:
            continue
        e = keep[s][0]
        ce = [r for r in opts if r["sym"] == s and r["xp"] == e and r["ot"] == "CE"]
        pe = [r for r in opts if r["sym"] == s and r["xp"] == e and r["ot"] == "PE"]
        if not ce or not pe or sum(r["oi"] for r in ce) <= 0:
            continue
        idx.append({"n": s, "x": e, "pcr": round(sum(r["oi"] for r in pe) / sum(r["oi"] for r in ce), 2),
                    "res": max(ce, key=lambda r: r["oi"])["k"], "sup": max(pe, key=lambda r: r["oi"])["k"]})
    return {"asof": dt, "fut": cls, "gain": [row(r) for r in gain], "lose": [row(r) for r in lose], "oi": [row(r) for r in oi], "idx": idx}


def fo_collect():
    if not mvc().get("india_fo_contracts", True):
        return
    try:
        rows, dt, src = fo_fetch()
        d = fo_analyze(rows, dt)
        d["src"] = src
        d["saved"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        os.makedirs(DATA, exist_ok=True)
        json.dump(d, open(FO_FILE, "w", encoding="utf-8"))
        FO.update(d)
        print(f"futures and options: {len(rows)} contracts for {dt} ({src})")
    except Exception as e:
        print("[futures and options] download failed, using the last saved copy:", e, file=sys.stderr)
        if os.path.exists(FO_FILE):
            FO.update(json.load(open(FO_FILE, encoding="utf-8")))


# ---- live index options from NSE's option chain (needs a browser-like session; may be refused from some cloud servers) ----
FO_LIVE_IDX = ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY")


def nse_open():
    import http.cookiejar
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    op.addheaders = list(FO_UA.items())
    op.open("https://www.nseindia.com/option-chain", timeout=25).read()
    return op


def nse_get(op, path):
    with op.open("https://www.nseindia.com" + path, timeout=25) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def nse_chain(op, sym):
    """Raw option chain for the nearest expiry. Tries the current endpoint, then the older one."""
    try:
        info = nse_get(op, f"/api/option-chain-contract-info?symbol={sym}")
        exp = (info.get("expiryDates") or [None])[0]
        if exp:
            return nse_get(op, f"/api/option-chain-v3?type=Indices&symbol={sym}&expiry={urllib.parse.quote(exp)}")
    except Exception as e:
        print(f"[live options] {sym} v3: {str(e)[:60]}", file=sys.stderr)
    return nse_get(op, f"/api/option-chain-indices?symbol={sym}")


def nse_chain_parse(j, sym):
    """Summary of one chain: PCR, call wall, put floor, at-the-money straddle, and the contracts that moved most."""
    rec = j.get("records") or j
    data = rec.get("data") or []
    under = float(rec.get("underlyingValue") or 0)
    def xkey(x):
        try:
            return datetime.strptime(x, "%d-%b-%Y")
        except ValueError:
            return datetime.max
    exps = sorted({str(d.get("expiryDate") or d.get("expiryDates") or "") for d in data}, key=xkey)
    first = exps[0] if exps else ""
    ce_oi = pe_oi = 0.0
    best_ce = best_pe = None
    atm = None
    con = []
    for d in data:
        xp = str(d.get("expiryDate") or d.get("expiryDates") or "")
        if first and xp != first:
            continue
        k = float(d.get("strikePrice") or 0)
        for side in ("CE", "PE"):
            c = d.get(side)
            if not c:
                continue
            oi = float(c.get("openInterest") or 0)
            if side == "CE":
                ce_oi += oi
                if not best_ce or oi > best_ce[1]:
                    best_ce = (k, oi)
            else:
                pe_oi += oi
                if not best_pe or oi > best_pe[1]:
                    best_pe = (k, oi)
            last = float(c.get("lastPrice") or 0)
            ch = float(c.get("pchange") if c.get("pchange") is not None else c.get("pChange") or 0)
            vol = float(c.get("totalTradedVolume") or 0)
            doi = float(c.get("pchangeinOpenInterest") if c.get("pchangeinOpenInterest") is not None else c.get("pchangeinOI") or 0)
            if last >= 3 and vol >= 1000:
                con.append({"n": f"{sym} {xp[:6]} {k:g} {side}", "c": last, "a": round(ch, 1), "v": vol, "b": round(doi, 1), "oi": oi})
        if under and (atm is None or abs(k - under) < abs(atm["k"] - under)):
            atm = {"k": k, "ce": float((d.get("CE") or {}).get("lastPrice") or 0), "pe": float((d.get("PE") or {}).get("lastPrice") or 0)}
    if not ce_oi or not best_ce or not best_pe:
        raise RuntimeError("no option data in the response")
    return ({"n": sym, "x": first, "u": under, "pcr": round(pe_oi / ce_oi, 2), "res": best_ce[0], "sup": best_pe[0],
             "atm": atm["k"] if atm else None, "str": round(atm["ce"] + atm["pe"], 1) if atm else None},
            con, rec.get("timestamp") or "")


def run_live_fo(now):
    """Live run, India market hours only: index option chains -> docs/movers/fo_live.json."""
    if not mvc().get("india_fo_contracts", True) or not (market_open(now) or os.environ.get("REMIT_FORCE_OPEN")):
        return
    idx, con, stamp = [], [], ""
    try:
        if FIX:
            fx = fixture("fo_live.json")
            parsed = [nse_chain_parse(fx, "NIFTY")]
        else:
            op = nse_open()
            parsed = []
            for sym in FO_LIVE_IDX:
                try:
                    time.sleep(1.5)
                    parsed.append(nse_chain_parse(nse_chain(op, sym), sym))
                except Exception as e:
                    print(f"[live options] {sym} failed: {str(e)[:80]}", file=sys.stderr)
        for s, c, t in parsed:
            idx.append(s)
            con += c
            stamp = stamp or t
    except Exception as e:
        print("[live options] unavailable:", str(e)[:100], file=sys.stderr)
    if not idx:
        return
    out = {"asof": stamp, "t": int(now.timestamp()), "idx": idx,
           "gain": sorted(con, key=lambda r: -r["a"])[:10], "lose": sorted(con, key=lambda r: r["a"])[:10],
           "oi": sorted([r for r in con if r["oi"] >= 50000], key=lambda r: -r["b"])[:10]}
    os.makedirs(os.path.join(OUT, "movers"), exist_ok=True)
    json.dump(out, open(os.path.join(OUT, "movers", "fo_live.json"), "w"), separators=(",", ":"))
    print(f"live options: {len(idx)} indices, {len(con)} liquid contracts")


FO_LIVE_JS = r"""<script>(function(){var b=document.getElementById('fo-live');if(!b)return;
function E(s){return String(s).replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
function P(x){return '<span class="'+(x>=0?'up':'down')+'">'+(x>=0?'+':'')+x.toFixed(1)+'%</span>';}
function T(h,r){return r.length?'<table><thead><tr>'+h+'</tr></thead><tbody>'+r.join('')+'</tbody></table>':'<p class="mut">Nothing meets the test.</p>';}
function ld(){fetch('__U__?v='+Math.floor(Date.now()/60000),{cache:'no-store'}).then(function(r){return r.ok?r.json():null;}).then(function(d){
 if(!d||(Date.now()/1000-d.t)>2700){b.hidden=true;return;}b.hidden=false;
 var mv=function(a){return T('<th>Option</th><th>Price</th><th>Change</th><th>Volume</th>',a.map(function(i){return '<tr><td>'+E(i.n)+'</td><td>'+i.c.toFixed(2)+'</td><td>'+P(i.a)+'</td><td>'+Math.round(i.v).toLocaleString('en-IN')+'</td></tr>';}));};
 b.innerHTML='<h3>Live index options</h3><p class="mut">Updated '+E(d.asof||'')+' (NSE data, delayed). Nearest expiry of each index.</p>'+
 T('<th>Index</th><th>Level</th><th>PCR</th><th>Call wall</th><th>Put floor</th><th>At-the-money straddle</th>',d.idx.map(function(i){return '<tr><td>'+E(i.n)+'<div class="mut">'+E(i.x)+'</div></td><td>'+Math.round(i.u).toLocaleString('en-IN')+'</td><td>'+i.pcr.toFixed(2)+'</td><td>'+Math.round(i.res).toLocaleString('en-IN')+'</td><td>'+Math.round(i.sup).toLocaleString('en-IN')+'</td><td>'+(i.str?i.str.toFixed(0)+' at '+Math.round(i.atm):'')+'</td></tr>';}))+
 '<h4>Biggest option gains today</h4>'+mv(d.gain)+'<h4>Biggest option falls today</h4>'+mv(d.lose);
}).catch(function(){b.hidden=true;});}
ld();setInterval(function(){if(!document.hidden)ld();},60000);})();</script>"""



def fo_dm(x):
    try:
        return datetime.strptime(x, "%Y-%m-%d").strftime("%d %b")
    except ValueError:
        return x


def fo_html():
    if not mvc().get("india_fo_contracts", True):
        return ""
    live = '<div id="fo-live" class="mvc" hidden></div>' + FO_LIVE_JS.replace("__U__", url("movers/fo_live.json"))
    if not FO or not (any(FO["fut"].values()) or FO.get("gain") or FO.get("idx")):
        return f'<section id="fo"><h2>India futures and options</h2>{live}</section>'

    try:
        when = datetime.strptime(FO["asof"], "%Y-%m-%d").strftime("%d %b %Y")
    except ValueError:
        when = FO["asof"]

    def pct(x):
        return f'<span class="{"up" if x >= 0 else "down"}">{x:+.1f}%</span>'

    def tbl(head, rows):
        if not rows:
            return '<p class="mut">Nothing meets the test.</p>'
        return f'<table><thead><tr>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table>'
    fut = ""
    for k, items in FO["fut"].items():
        fut += f"<h4>{esc(k)}</h4>" + tbl("<th>Contract</th><th>Price</th><th>Price chg</th><th>OI chg</th>",
            [f'<tr><td>{esc(i["n"])}<div class="mut">{esc(fo_dm(i["x"]))} futures</div></td><td>{i["c"]:,.2f}</td><td>{pct(i["a"])}</td><td>{pct(i["b"])}</td></tr>' for i in items])
    idx = tbl("<th>Index</th><th>PCR</th><th>Call wall</th><th>Put floor</th>",
              [f'<tr><td>{esc(i["n"])}<div class="mut">expiry {esc(fo_dm(i["x"]))}</div></td><td>{i["pcr"]:.2f}</td><td>{i["res"]:,.0f}</td><td>{i["sup"]:,.0f}</td></tr>' for i in FO["idx"]])
    mv = lambda rows: tbl("<th>Option</th><th>Price</th><th>Change</th><th>Volume</th>",
                          [f'<tr><td>{esc(i["n"])}</td><td>{i["c"]:,.2f}</td><td>{pct(i["a"])}</td><td>{i["v"]:,.0f}</td></tr>' for i in rows])
    oi = tbl("<th>Option</th><th>Price</th><th>OI added</th><th>Open interest</th>",
             [f'<tr><td>{esc(i["n"])}</td><td>{i["c"]:,.2f}</td><td>{pct(i["b"])}</td><td>{i["oi"]:,.0f}</td></tr>' for i in FO["oi"]])
    return f"""<section id="fo"><h2>India futures and options</h2>
<p class="mut">End-of-day data for {esc(when)} from the public {esc(FO.get("src", "NSE"))} derivatives file. Contract prices are not live; they update once a day after the market closes.</p>
{live}<div class="mvg"><div class="mvc"><h3>Futures: where positions are building</h3>
<p class="mut">Price change of the nearest-expiry future together with the change in open interest (OI) summed over all expiries. The first two lists simply rank the day's biggest futures price moves.</p>{fut}</div>
<div class="mvc"><h3>Index options: levels and sentiment</h3>
<p class="mut">PCR is put open interest divided by call open interest. The call wall and put floor are the strikes with the most open interest, often watched as resistance and support.</p>{idx}
<h3>Options that moved most</h3><p class="mut">Nearest two expiries, premium of at least 3 and volume of at least 1,000 contracts.</p><h4>Biggest gains</h4>{mv(FO["gain"])}<h4>Biggest falls</h4>{mv(FO["lose"])}
<h3>Biggest open-interest additions</h3>{oi}</div></div>
<p class="note"><strong>Disclaimer:</strong> this is past end-of-day data shown as a statistical screen. It is not a recommendation or advice, and options can lose their full value quickly. Speak to a registered adviser before you trade derivatives.</p></section>"""



def probe_nse():
    """Can this machine read NSE's free end-of-day futures and options file? (Tells us whether open-interest data is possible.)"""
    out = []
    ua = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
          "Accept": "*/*", "Referer": "https://www.nseindia.com/"}
    day = datetime.now(timezone.utc) + IST
    tried = 0
    while tried < 6:
        day -= timedelta(days=1)
        if day.weekday() >= 5:
            continue
        tried += 1
        u = f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers=ua), timeout=25) as r:
                n = len(r.read())
            out.append((f"F&O end-of-day file {day:%d %b}", f"OK ({n:,} bytes)"))
            break
        except Exception as e:
            out.append((f"F&O end-of-day file {day:%d %b}", f"FAIL ({str(e)[:50]})"))
    try:   # what the parser sees in the files (column names), so a layout change is easy to spot
        for ex, u in FO_URLS:
            d0 = f"{day:%Y%m%d}"
            try:
                txt = fo_download(u.format(d=d0))
                out.append((f"{ex} file columns ({day:%d %b})", esc(txt.splitlines()[0][:230])))
            except Exception as e:
                out.append((f"{ex} file {day:%d %b}", f"FAIL ({str(e)[:50]})"))
    except Exception as e:
        out.append(("file columns", f"FAIL ({str(e)[:50]})"))
    try:   # live option data: NSE needs a browser-like session cookie first. Experimental, often refused from cloud servers.
        import http.cookiejar
        cj = http.cookiejar.CookieJar()
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        op.addheaders = list(ua.items())
        op.open("https://www.nseindia.com/option-chain", timeout=25).read()
        with op.open("https://www.nseindia.com/api/option-chain-contract-info?symbol=NIFTY", timeout=25) as r:
            out.append(("NSE live option data (with cookie)", f"OK ({len(r.read()):,} bytes)"))
        try:
            ch = nse_chain(op, "NIFTY")
            sm, con, ts = nse_chain_parse(ch, "NIFTY")
            out.append(("NSE live option chain NIFTY", f"OK: PCR {sm['pcr']}, call wall {sm['res']:g}, put floor {sm['sup']:g}, {len(con)} liquid contracts, time {ts}"))
        except Exception as e2:
            out.append(("NSE live option chain NIFTY", f"FAIL ({str(e2)[:70]})"))
    except Exception as e:
        out.append(("NSE live option data (with cookie)", f"FAIL ({str(e)[:50]})"))
    return out


def run_probe():
    """Manual test of every source from this machine. Prints a table and writes it to the Actions summary."""
    lines = ["| Market | Yahoo | CNBC |", "| --- | --- | --- |"]
    items = [(x["symbol"], x["slug"], x["name"]) for x in CONFIG.get("indian_symbols", [])] + \
            [(a["symbol"], a["slug"], a["name"]) for a in global_assets()]
    try:
        cn = fetch_cnbc_all()
        cn_err = ""
    except Exception as e:
        cn, cn_err = {}, str(e)
    ok_y = ok_c = 0
    for sym, slug, name in items:
        try:
            last, _ = yahoo_quote(sym, slug)
            y = f"OK {last:,.2f}"
            ok_y += 1
        except Exception as e:
            y = f"FAIL ({str(e)[:40]})"
        c, q = cnbc_pick(slug, None, cn)
        if q:
            cc = f"OK {q[0]:,.2f} ({c}, as of {datetime.fromtimestamp(q[2], timezone.utc) + IST:%d %b %H:%M} IST)"
            ok_c += 1
        else:
            cc = "no symbol" if not CNBC_MAP.get(slug) else f"FAIL ({cn_err[:40] or 'no candidate symbol returned'})"
        lines.append(f"| {name} | {y} | {cc} |")
        print(f"{name:32s} yahoo={y:28s} cnbc={cc}")
    nse = probe_nse()
    for nm, fn in GN_SRC:
        try:
            px, raw = fn()
            nse.append((f"GIFT Nifty via {nm}", f"OK: {px:,.2f}"))
            nse.append((f"GIFT Nifty fields from {nm}", ", ".join(f"{k}={v}" for k, v in list(raw.items())[:12])))
        except Exception as e:
            nse.append((f"GIFT Nifty via {nm}", f"FAIL ({str(e)[:80]})"))
    lines += ["", "| NSE derivatives data | Result |", "| --- | --- |"] + [f"| {a} | {b} |" for a, b in nse]
    for a, b in nse:
        print(f"{a:40s} {b}")
    summary = f"Yahoo worked for {ok_y}/{len(items)}; CNBC worked for {ok_c}/{len(items)}."
    print(summary)
    sp = os.environ.get("GITHUB_STEP_SUMMARY")
    if sp:
        with open(sp, "a", encoding="utf-8") as f:
            f.write("## Data source test\n\n" + summary + "\n\n" + "\n".join(lines) + "\n")


def run_live():
    """Light refresh: crypto prices always, Indian index prices and the mood only in market hours.
    Updates docs/live.json only; the pages themselves are rebuilt by the daily run."""
    now = datetime.now(timezone.utc)
    try:
        run_gift(now)
    except Exception as e:
        print("[gift nifty] skipped:", e, file=sys.stderr)
    path = os.path.join(OUT, "live.json")
    cur = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    out = {k: cur.get(k, {}) for k in ("crypto", "idx", "mood", "gl", "gm", "series", "ts", "gfail")}
    out["usd_inr"] = cur.get("usd_inr")
    hist = load_history()
    if hist:
        out["usd_inr"] = hist[sorted(hist)[-1]].get("USD") or out["usd_inr"]
    done = []

    if MODS.get("crypto", True):
        try:
            out["crypto"] = {c["id"]: {"usd": c["usd"], "ch24": c["ch24"], "ch7d": c["ch7d"]} for c in fetch_crypto()}
            done.append("crypto")
            out["ts"]["crypto"] = int(now.timestamp())
        except Exception as e:
            print("[live crypto] failed:", e, file=sys.stderr)
            print("::warning::Crypto prices could not be refreshed in this run.")

    if MODS.get("indian_markets", True) and (market_open(now) or os.environ.get("REMIT_FORCE_OPEN")):
        today = (now + IST).date().isoformat()
        quotes = {}
        for s in CONFIG["indian_symbols"]:
            try:
                quotes[s["slug"]] = get_quote(s["symbol"], s["slug"], s.get("cnbc"))
            except Exception as e:
                print(f"[live {s['slug']}] failed:", e, file=sys.stderr)
        for slug, (last, prev) in quotes.items():
            if prev is None:
                earlier = [x[1] for x in (cache_get(f"yahoo_{slug}") or []) if x[0] < today]
                prev = earlier[-1] if earlier else None
            out["idx"][slug] = ({"last": last, "chg": last - prev, "pct": (last - prev) / prev * 100}
                                if prev else {"last": last})
            out["idx"][slug]["t"] = QX.get(slug, {}).get("rt", int(now.timestamp()))
            out["idx"][slug]["src"] = QX.get(slug, {}).get("src", "Yahoo Finance")
        if "nifty-50" in quotes:
            for tf in [t for t in TFS if t in CONFIG.get("mood_timeframes", list(TFS))]:
                sfx = "" if tf == "daily" else f"_{tf}"
                stamp = (now + IST).strftime("%Y-%m-%d %H:%M") if TFS[tf].get("intraday") else today
                nsrc = cache_get(f"yahoo_nifty-50{sfx}")
                vsrc = cache_get(f"yahoo_india-vix{sfx}") or []
                if not nsrc:
                    continue
                ns = with_live(nsrc, quotes["nifty-50"][0], tf, stamp)
                vs = with_live(vsrc, quotes["india-vix"][0], tf, stamp) if (vsrc and "india-vix" in quotes) else vsrc
                r = mood_at([x[1] for x in ns], [x[1] for x in vs], tf)
                if r:
                    out["mood"][tf] = {"score": round(r[0], 1), "label": mood_label(r[0])}
        if not quotes:
            print("::warning::Indian index prices could not be refreshed in this run (data feed failed).")
        if quotes:
            done.append("indices")
            out["ts"]["idx"] = int(now.timestamp())
            for slug in quotes:
                if QX.get(slug, {}).get("series"):
                    out["series"][slug] = QX[slug]["series"]

    if global_on():
        run_live_globals(out, now, done)

    if not done and not cur:
        print("live refresh got no data and there is no previous live.json", file=sys.stderr)
        sys.exit(1)
    out["t"] = now.strftime("%Y-%m-%dT%H:%M:%SZ") if done else cur.get("t", now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    out["label"] = live_label(now) if done else cur.get("label", live_label(now))
    os.makedirs(OUT, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"))
    gift_sync_live()
    try:
        run_live_movers(now)
        try:
            run_live_fo(now)
        except Exception as e:
            print('[live options] skipped:', e, file=sys.stderr)
    except Exception as e:
        print("[live movers] failed:", e, file=sys.stderr)
        print("::warning::Movers lists could not be refreshed in this run.")
    print("live refresh:", ", ".join(done) or "nothing new", "|", out["label"])


def run_live_globals(out, now, done):
    force = bool(os.environ.get("REMIT_FORCE_OPEN"))
    now_ist = (now + IST).strftime("%Y-%m-%d %H:%M")
    open_now = globals_open(now) or force
    got = 0
    failed, yahoo_ok, perp_ok = [], 0, 0
    crypto_ok = "crypto" in done
    for a in global_assets():
        slug = a["slug"]
        closed = not (open_now or a["kind"] == "crypto")
        if closed and slug not in PERP_MAP:
            continue
        last = prev = x = px = None
        if closed:
            px = perp_quote(slug)
            if not px:
                continue
        else:
            try:
                last, prev = get_quote(a["symbol"], slug, a.get("cnbc"))
                x = QX[slug]
            except Exception as e:
                print(f"[live {slug}] failed:", e, file=sys.stderr)
                px = perp_quote(slug)   # backup: the 24/7 perpetual price
        coin = out["crypto"].get(a.get("coin_id")) if (crypto_ok and a.get("coin_id")) else None
        if coin and coin.get("usd"):
            # Bitcoin and Ethereum use the CoinPaprika price already fetched, so they stay live even if Yahoo is blocked
            last = coin["usd"]
            prev = last / (1 + coin["ch24"] / 100) if coin.get("ch24") not in (None, -100) else prev
            rt, off, src = int(now.timestamp()), 0, "crypto feed"
        elif px and not x:
            last, prev, rt = px
            off, src = 0, "24/7 perpetual contract (Hyperliquid)"
            perp_ok += 1
        elif x:
            rt, off = x["rt"], x["off"]
            src = x.get("src", "Yahoo Finance")
            yahoo_ok += 1
        elif derived_fx(slug):
            last, prev, rt = derived_fx(slug)
            off, src = 0, "daily exchange rate"
        else:
            failed.append(a["name"])
            continue
        if prev is None:
            dd = cache_get(f"yahoo_{slug}") or []
            prev = dd[-2][1] if len(dd) >= 2 else None
        out["gl"][slug] = {"last": last, "chg": last - prev, "pct": (last - prev) / prev * 100} if prev else {"last": last}
        out["gl"][slug]["t"] = rt
        out["gl"][slug]["src"] = src
        if x and x.get("series"):
            out["series"][slug] = x["series"]
        local = datetime.fromtimestamp(rt + off, timezone.utc).strftime("%Y-%m-%d")
        gm = out["gm"].setdefault(slug, {})
        for tf in frames_for(a):
            src = cache_get(f"yahoo_{slug}" + ("" if tf == "daily" else f"_{tf}"))
            if not src:
                continue
            r = mood_g([p[1] for p in with_live_g(src, last, tf, local, now_ist)], tf)
            if r:
                gm[tf] = {"score": round(r[0], 1), "label": mood_label_g(r[0], a["kind"])}
        got += 1
    if got:
        done.append("global")
        if yahoo_ok or perp_ok:   # only a real Yahoo, CNBC or perpetual quote counts as a fresh global feed
            out["ts"]["global"] = int(now.timestamp())
    out["gfail"] = failed
    if failed:
        print(f"::warning::Global prices not refreshed for: {', '.join(failed)} (data feed failed).")


# ================================================================ main
def write(rel, content):
    p = os.path.join(OUT, rel)
    if rel.endswith("/") or rel == "":
        p = os.path.join(p, "index.html")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(content)


STALE = []   # names of feeds that failed in this build and fell back to a saved copy


def guarded(name, fn):
    """Run a fetcher; on failure fall back to the last good cached copy."""
    try:
        data = fn()
        cache_put(name, data)
        return data
    except Exception as e:
        print(f"[{name}] fetch failed: {e}", file=sys.stderr)
        STALE.append(name)
        old = cache_get(name)
        if old is not None:
            print(f"[{name}] using cached copy", file=sys.stderr)
        return old


def main():
    history = load_history()
    fx, stamp = None, datetime.now(timezone.utc)
    if MODS.get("currency", True) or MODS.get("crypto", True):
        backfill_fx(history)
        try:
            fx, stamp = fetch_fx()
            history[stamp.date().isoformat()] = dict(fx)
            save_history(history)
        except Exception as e:
            print("[fx] fetch failed:", e, file=sys.stderr)
            if history:
                last = sorted(history)[-1]
                fx = history[last]
                stamp = datetime.fromisoformat(last + "T00:00:00+00:00")
    today = stamp.strftime("%d %b %Y")
    usd_inr = fx.get("USD") if fx else None

    coins = fng = None
    if MODS.get("crypto", True):
        coins = guarded("crypto", fetch_crypto)
        fng = guarded("fng", fetch_fng)

    markets, moods = {}, {}
    if MODS.get("indian_markets", True):
        for s in CONFIG["indian_symbols"]:
            pts = guarded(f"yahoo_{s['slug']}", lambda s=s: fetch_yahoo(s["symbol"], s["slug"]))
            if pts:
                markets[s["slug"]] = {"pts": pts}
        symbols = {s["slug"]: s["symbol"] for s in CONFIG["indian_symbols"]}
        for tf in [t for t in TFS if t in CONFIG.get("mood_timeframes", list(TFS))]:
            p = TFS[tf]
            if tf == "daily":
                src = {"nifty": (markets.get("nifty-50") or {}).get("pts"),
                       "vix": (markets.get("india-vix") or {}).get("pts")}
            else:
                src = {key: guarded(f"yahoo_{slug}_{tf}",
                                    lambda slug=slug, tf=tf, p=p: fetch_yahoo(symbols[slug], slug, p["rng"], p["iv"], p["min_pts"], tf))
                       for key, slug in (("nifty", "nifty-50"), ("vix", "india-vix")) if slug in symbols}
            m = build_mood(src, tf)
            if m:
                moods[tf] = m

    collect_globals()
    collect_movers(markets)
    fo_collect()
    if global_on():
        miss = [a['name'] for a in global_assets() if a['slug'] not in G['daily']]
        print(f"global markets: {len(G['daily'])}/{len(global_assets())} loaded" + (f" | missing: {', '.join(miss)}" if miss else ""))

    if not (fx or coins or markets or G["daily"]):
        print("no data from any module; refusing to publish an empty site", file=sys.stderr)
        sys.exit(1)

    keep_live = {}
    for rel in ("movers/fo_live.json",):   # files only the live refresh writes: carry them across the rebuild so the commit does not delete them
        fp = os.path.join(OUT, rel)
        if os.path.exists(fp):
            keep_live[rel] = open(fp, "rb").read()
    prev_live = None
    try:
        prev_live = json.load(open(os.path.join(OUT, "live.json"), encoding="utf-8"))
    except Exception:
        pass
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    for rel, data in keep_live.items():
        os.makedirs(os.path.dirname(os.path.join(OUT, rel)), exist_ok=True)
        open(os.path.join(OUT, rel), "wb").write(data)
    open(os.path.join(OUT, ".nojekyll"), "w").close()
    if CONFIG.get("custom_domain"):
        open(os.path.join(OUT, "CNAME"), "w").write(CONFIG["custom_domain"].strip() + "\n")

    paths = [""]
    write("", home_page(fx if MODS.get("currency", True) else None, markets, moods,
                        coins, fng, usd_inr, history, today))
    try:
        run_gift(datetime.now(timezone.utc))
    except Exception as e:
        print("[gift nifty] skipped:", e, file=sys.stderr)
    if movers_on():
        write_movers_fragments()
        write_coinmood()
        jr_load(); jr_write(datetime.now(timezone.utc))
        mo_load(); mo_write(datetime.now(timezone.utc))
    if fx and MODS.get("currency", True):
        for c in CURS:
            if c["code"] in fx:
                write(pair_slug(c["code"]) + "/", fx_pair_page(c, fx[c["code"]], history, today))
                write(send_slug(c) + "/", fx_send_page(c, fx[c["code"]], today))
                paths += [pair_slug(c["code"]) + "/", send_slug(c) + "/"]
    if markets:
        write("markets/", markets_hub(markets, moods, today))
        paths.append("markets/")
        for s in CONFIG["indian_symbols"]:
            if s["slug"] in markets:
                write(f"{s['slug']}-today/", market_page(s, markets[s["slug"]], moods.get("daily"), today))
                paths.append(f"{s['slug']}-today/")
    if G["daily"]:
        write("global-markets/", global_hub(today))
        paths.append("global-markets/")
        for a in G["assets"]:
            write(f"{a['slug']}-today/", asset_page(a, today))
            paths.append(f"{a['slug']}-today/")
    for tf in moods:
        write(TFS[tf]["slug"] + "/", mood_page(moods, tf, today))
        paths.append(TFS[tf]["slug"] + "/")
    if coins:
        write("crypto/", crypto_hub(coins, fng, usd_inr, today))
        paths.append("crypto/")
        for c in coins:
            write(coin_slug(c) + "/", coin_page(c, usd_inr, fng, today))
            paths.append(coin_slug(c) + "/")
    if fng:
        write("crypto-fear-greed-index/", fng_page(fng, today))
        paths.append("crypto-fear-greed-index/")
    for rel, content in static_pages(today).items():
        write(rel, content)
        paths.append(rel)

    static = os.path.join(ROOT, "static")  # verification files etc. are copied as-is
    if os.path.isdir(static):
        shutil.copytree(static, OUT, dirs_exist_ok=True)

    iso = stamp.date().isoformat()
    sm ="".join(f"<url><loc>{esc(abs_url(p))}</loc><lastmod>{iso}</lastmod></url>\n" for p in paths)
    write("sitemap.xml", f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{sm}</urlset>')
    write("robots.txt", f"User-agent: *\nAllow: /\nSitemap: {abs_url('sitemap.xml')}\n")
    write("live.json", json.dumps(live_from_build(coins, markets, moods, usd_inr, datetime.now(timezone.utc), prev_live),
                                  separators=(",", ":")))
    gift_sync_live()
    print(f"built {len(paths)} pages | fx={'ok' if fx else '-'} crypto={'ok' if coins else '-'} "
          f"fng={'ok' if fng else '-'} markets={len(markets)} moods={len(moods)} global={len(G['daily'])}")
    if STALE:
        print(f"::warning::Used saved data because these feeds failed: {', '.join(STALE)}")


if __name__ == "__main__":
    run_backtest() if "--backtest" in sys.argv else run_probe() if "--probe" in sys.argv else (run_gift_panel() if "--gift-only" in sys.argv else run_gift_only() if "--gift" in sys.argv else run_live() if "--live" in sys.argv else main())
