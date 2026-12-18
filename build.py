#!/usr/bin/env python3
"""
RemitRate India - self-updating static site generator (v2).

Modules (each can be switched off in config.json > modules):
  currency        INR exchange rates         open.er-api.com (+ Frankfurter backfill)
  crypto          prices + Fear & Greed      CoinPaprika, alternative.me
  indian_markets  index levels + own mood    Yahoo Finance chart endpoint (unofficial)

Runs daily on GitHub Actions, writes the site to docs/. Standard library only.
If a source fails, the last good copy (data/cache_*.json) is used and labelled.

Offline test:  python tests/make_fixtures.py && REMIT_FIXTURE_DIR=tests/fixtures python build.py
"""
import html
import json
import os
import shutil
import sys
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
UA = {"User-Agent": "Mozilla/5.0 (compatible; remitrate-builder/2.0)"}


# ================================================================ helpers
def esc(s):
    return html.escape(str(s), quote=True)


def http_json(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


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
    return f"{v:,.2f}" if v >= 1 else f"{v:.6f}".rstrip("0").rstrip(".")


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
    for t in sorted(d, key=lambda x: x.get("rank") or 10 ** 9):
        q = (t.get("quotes") or {}).get("USD") or {}
        if not t.get("rank") or q.get("price") is None:
            continue
        coins.append({"id": t["id"], "name": t["name"], "symbol": t["symbol"], "rank": t["rank"],
                      "usd": q["price"], "ch24": q.get("percent_change_24h"),
                      "ch7d": q.get("percent_change_7d"), "mcap": q.get("market_cap")})
        if len(coins) >= n:
            break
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
        d = http_json("https://query1.finance.yahoo.com/v8/finance/chart/"
                      f"{quote(sym)}?range={rng}&interval={interval}", 30)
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


# ================================================================ html building blocks
CSS = """
:root{--bg:#fafaf7;--fg:#1c1c1a;--mut:#6b6b64;--card:#fff;--line:#e4e2da;--acc:#0b6b4d;--acc2:#e8f3ee;--warn:#fff7e0}
@media(prefers-color-scheme:dark){:root{--bg:#161614;--fg:#ecebe5;--mut:#a3a29a;--card:#1f1f1c;--line:#333330;--acc:#5fd0a1;--acc2:#1c2b25;--warn:#2b2615}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.6 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
a{color:var(--acc)}header,footer,main{max-width:900px;margin:0 auto;padding:16px}
header{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;border-bottom:1px solid var(--line)}
header a.brand{font-weight:700;font-size:1.15rem;text-decoration:none;color:var(--fg)}
nav a{margin-left:14px;font-size:.95rem}
h1{font-size:1.7rem;line-height:1.25;margin:.6em 0 .3em}h2{font-size:1.25rem;margin:1.6em 0 .4em}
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
svg.chart,svg.gauge{width:100%;height:auto}.livebar{max-width:900px;margin:0 auto;padding:6px 16px 0;font-size:.85rem;color:var(--mut)}.livebar b{color:#0b8a4a}footer{color:var(--mut);font-size:.88rem;border-top:1px solid var(--line);margin-top:30px}
"""

DISC_AFF = ("Some links on this site are affiliate links. If you use them we may earn a commission "
            "at no extra cost to you.")
DISC_MARKET = ("This site is not a SEBI-registered investment adviser or research analyst. Nothing here is a "
               "recommendation to buy or sell. Index levels are end-of-day or delayed and may contain errors; "
               "verify on the exchange before acting. Crypto is unregulated in India and carries high risk, "
               "including tax and TDS obligations.")
DISC_RATE = ("Exchange rates shown are mid-market reference rates, not an offer; the rate and fees a provider "
             "gives you will differ.")


LIVE_JS = r"""
(function(){
var els=document.querySelectorAll('[data-l],[data-gauge]');
if(!els.length)return;
var SRC="__LIVE_URL__";
function grp(n,d){return n.toLocaleString('en-IN',{minimumFractionDigits:d,maximumFractionDigits:d});}
function usd(v){return v>=1?v.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}):v.toFixed(6).replace(/0+$/,'').replace(/\.$/,'');}
function inr(v){return v>=1?grp(v,2):v.toFixed(4);}
function fmt(f,v){
 if(f==='usd')return '$'+usd(v);
 if(f==='inr')return '\u20B9'+inr(v);
 if(f==='idx')return grp(v,2);
 if(f==='chg')return (v>=0?'+':'-')+Math.abs(v).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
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
function apply(d){
 els.forEach(function(el){
  var g=el.getAttribute('data-gauge');
  if(g){var s=get(d,g+'|score');if(s!=null)gauge(el,s);return;}
  var v=get(d,el.getAttribute('data-l'));
  if(v==null||v!==v)return;
  var f=el.getAttribute('data-f');
  el.textContent=fmt(f,v);
  if(f==='pct'){el.classList.toggle('up',v>=0);el.classList.toggle('down',v<0);}
 });
 var bar=document.getElementById('live-bar'),t=document.getElementById('live-t');
 if(bar&&t&&d.label){t.textContent=d.label;bar.hidden=false;}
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


def page(title, desc, path, body, today, jsonld=None):
    ads = (f'<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={esc(ADSENSE)}" '
           f'crossorigin="anonymous"></script>') if ADSENSE else ""
    ld = f'<script type="application/ld+json">{json.dumps(jsonld)}</script>' if jsonld else ""
    nav = [("Markets", "markets/"), ("Mood", "india-market-mood/"), ("Crypto", "crypto/"), ("Rates", "#rates")]
    navh = "".join(f'<a href="{url("") + n[1] if n[1].startswith("#") else url(n[1])}">{n[0]}</a>'
                   for n in nav if (n[0] != "Markets" and n[0] != "Mood") or MODS.get("indian_markets", True))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title><meta name="description" content="{esc(desc)}">
<link rel="canonical" href="{esc(abs_url(path))}">
<meta property="og:title" content="{esc(title)}"><meta property="og:description" content="{esc(desc)}">
<style>{CSS}</style>{ads}{ld}</head><body>
<header><a class="brand" href="{url('')}">{esc(SITE)}</a><nav>{navh}<a href="{url('about/')}">About</a><a href="{url('privacy/')}">Privacy</a></nav></header>
<div class="livebar" id="live-bar" hidden><b>&#9679; Live</b> prices updated <span id="live-t"></span>. Crypto and Indian index prices refresh automatically; exchange rates update daily.</div>
<main>{body}</main>
<footer><p>{esc(DISC_AFF)} {esc(DISC_RATE)}</p><p>{esc(DISC_MARKET)}</p>
<p>&copy; {datetime.now(timezone.utc).year} {esc(SITE)}. Data refreshed {esc(today)}.</p></footer>{live_script()}</body></html>"""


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


def gauge(score, label, key=None):
    x = 20 + clip(score) / 100 * 660
    k = f' data-gauge="{esc(key)}"' if key else ""
    return (f'<svg class="gauge"{k} viewBox="0 0 700 90" role="img" aria-label="{esc(label)} {score:.0f} out of 100">'
            '<defs><linearGradient id="g" x1="0" x2="1"><stop offset="0" stop-color="#c0392b"/>'
            '<stop offset=".5" stop-color="#e5b53b"/><stop offset="1" stop-color="#0b8a4a"/></linearGradient></defs>'
            '<rect x="20" y="30" width="660" height="18" rx="9" fill="url(#g)"/>'
            f'<polygon class="gp" points="{x - 9:.1f},22 {x + 9:.1f},22 {x:.1f},36" fill="currentColor"/>'
            f'<text class="gt" x="{x:.1f}" y="16" font-size="15" font-weight="700" text-anchor="middle" fill="currentColor">{score:.0f}</text>'
            '<text x="20" y="72" font-size="12" fill="currentColor">Extreme fear</text>'
            '<text x="680" y="72" font-size="12" text-anchor="end" fill="currentColor">Extreme greed</text></svg>')


def cta(topic, heading):
    items = [a for a in CONFIG.get("affiliates", []) if a.get("url") and topic in a.get("topics", [])]
    if not items:
        return ""
    btns = "".join(f'<div><a class="btn" rel="sponsored nofollow noopener" target="_blank" href="{esc(a["url"])}">'
                   f'{esc(a["name"])}</a><span class="mut">{esc(a.get("blurb", ""))}</span></div>' for a in items)
    return f'<div class="cta"><strong>{esc(heading)}</strong>{btns}<p class="mut">Affiliate links - we may earn a commission.</p></div>'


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
<div class="mut">52-week range: {indian(m['lo'])} to {indian(m['hi'])}</div></div>
<h2>{esc(name)} chart</h2><div class="card">{line_chart([(d, v) for d, v in mk['pts'][-250:]], f"{name} last year", indian)}</div>
<h2>Trend</h2><ul>{trend}</ul>{extra}
{cta("markets", "Want to invest?")}
<p class="note">{esc(DISC_MARKET)}</p>{faq_html(faq)}
<p><a href="{url('markets/')}">All Indian market levels</a></p>"""
    return page(f"{name} today: latest level and chart ({m['date']})",
                f"{name} latest close {indian(m['last'])} ({m['pct']:+.2f}%). 52-week range, trend and 1-year chart.",
                f"{slug}-today/", body, today, faq_ld(faq))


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
<p>Headline index levels, delayed and refreshed automatically during market hours, with 52-week ranges and one-year charts.</p>{mood_html}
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
    body = f"""<h1>Crypto prices today in USD and INR</h1>{f}
<table><thead><tr><th>#</th><th>Coin</th><th class="n">USD</th><th class="n">INR</th><th class="n">24h</th><th class="n">7d</th></tr></thead><tbody>{rows}</tbody></table>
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
<div class="mut">Updated {esc(today)}</div></div>{f}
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


# ================================================================ home + static
def home_page(fx, markets, moods, coins, fng, usd_inr, hist, today):
    blocks = []
    if moods:
        blocks.append(mood_card(moods))
    if fng:
        blocks.append(f'<div class="card"><strong>Crypto Fear &amp; Greed</strong>{gauge(fng[-1]["v"], "Crypto Fear and Greed")}'
                      f'<p>{fng[-1]["v"]}/100: <strong>{esc(fng[-1]["c"])}</strong> &middot; <a href="{url("crypto-fear-greed-index/")}">details</a></p></div>')
    sections = f'<div class="two">{"".join(blocks)}</div>' if blocks else ""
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
        mk = f'<h2>Indian markets</h2><table><thead><tr><th>Index</th><th class="n">Level</th><th class="n">Day</th></tr></thead><tbody>{rows}</tbody></table>'
    cr = ""
    if coins:
        rows = "".join(f'<tr><td><a href="{url(coin_slug(c) + "/")}">{esc(c["name"])}</a></td>'
                       f'<td class="n">{live("c|" + c["id"] + "|usd", "usd", "$" + fmt_usd(c["usd"]))}</td>'
                       f'<td class="n">{pct_html(c["ch24"], "c|" + c["id"] + "|ch24")}</td></tr>' for c in coins[:6])
        cr = (f'<h2>Crypto</h2><table><thead><tr><th>Coin</th><th class="n">USD</th><th class="n">24h</th></tr></thead><tbody>{rows}</tbody></table>'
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
    body = f"""<h1>{esc(CONFIG['tagline'])}</h1>
<p>One page for the numbers Indian savers and NRIs check every day: market levels, sentiment, crypto and rupee exchange rates.</p>
{sections}{mk}{cr}{fxs}{cta("currency", "Sending money to India?")}
<p class="note">{esc(DISC_MARKET)}</p>"""
    return page(f"{SITE}: INR exchange rates, Indian market levels, crypto and market mood",
                "Daily updated INR exchange rates, Nifty and Sensex levels, crypto prices in rupees and market mood scores.",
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
    return {"about/": page(f"About {SITE}", f"About {SITE} and its data sources.", "about/", about, today),
            "privacy/": page(f"Privacy policy - {SITE}", f"Privacy policy for {SITE}.", "privacy/", privacy, today)}


# ================================================================ live refresh
IST = timedelta(hours=5, minutes=30)


def live_label(now):
    return (now + IST).strftime("%d %b %H:%M IST")


def live_from_build(coins, markets, moods, usd_inr, now):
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
    return d


def market_open(now):
    t = now + IST
    return t.weekday() < 5 and (9, 0) <= (t.hour, t.minute) <= (16, 0)


def yahoo_quote(sym, slug):
    """(latest price, previous close or None) from Yahoo's chart endpoint."""
    if FIX:
        d = fixture(f"yahoo_{slug}.json")
    else:
        d = http_json("https://query1.finance.yahoo.com/v8/finance/chart/"
                      f"{quote(sym)}?range=1d&interval=5m", 30)
    meta = d["chart"]["result"][0].get("meta") or {}
    last = meta.get("regularMarketPrice")
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    if last is None:
        raise RuntimeError(f"no live price for {sym}")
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


def run_live():
    """Light refresh: crypto prices always, Indian index prices and the mood only in market hours.
    Updates docs/live.json only; the pages themselves are rebuilt by the daily run."""
    now = datetime.now(timezone.utc)
    path = os.path.join(OUT, "live.json")
    cur = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    out = {k: cur.get(k, {}) for k in ("crypto", "idx", "mood")}
    out["usd_inr"] = cur.get("usd_inr")
    hist = load_history()
    if hist:
        out["usd_inr"] = hist[sorted(hist)[-1]].get("USD") or out["usd_inr"]
    done = []

    if MODS.get("crypto", True):
        try:
            out["crypto"] = {c["id"]: {"usd": c["usd"], "ch24": c["ch24"], "ch7d": c["ch7d"]} for c in fetch_crypto()}
            done.append("crypto")
        except Exception as e:
            print("[live crypto] failed:", e, file=sys.stderr)

    if MODS.get("indian_markets", True) and (market_open(now) or os.environ.get("REMIT_FORCE_OPEN")):
        today = (now + IST).date().isoformat()
        quotes = {}
        for s in CONFIG["indian_symbols"]:
            try:
                quotes[s["slug"]] = yahoo_quote(s["symbol"], s["slug"])
            except Exception as e:
                print(f"[live {s['slug']}] failed:", e, file=sys.stderr)
        for slug, (last, prev) in quotes.items():
            if prev is None:
                earlier = [x[1] for x in (cache_get(f"yahoo_{slug}") or []) if x[0] < today]
                prev = earlier[-1] if earlier else None
            out["idx"][slug] = ({"last": last, "chg": last - prev, "pct": (last - prev) / prev * 100}
                                if prev else {"last": last})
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
        if quotes:
            done.append("indices")

    if not done and not cur:
        print("live refresh got no data and there is no previous live.json", file=sys.stderr)
        sys.exit(1)
    out["t"] = now.strftime("%Y-%m-%dT%H:%M:%SZ") if done else cur.get("t", now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    out["label"] = live_label(now) if done else cur.get("label", live_label(now))
    os.makedirs(OUT, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"))
    print("live refresh:", ", ".join(done) or "nothing new", "|", out["label"])


# ================================================================ main
def write(rel, content):
    p = os.path.join(OUT, rel)
    if rel.endswith("/") or rel == "":
        p = os.path.join(p, "index.html")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(content)


def guarded(name, fn):
    """Run a fetcher; on failure fall back to the last good cached copy."""
    try:
        data = fn()
        cache_put(name, data)
        return data
    except Exception as e:
        print(f"[{name}] fetch failed: {e}", file=sys.stderr)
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

    if not (fx or coins or markets):
        print("no data from any module; refusing to publish an empty site", file=sys.stderr)
        sys.exit(1)

    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    open(os.path.join(OUT, ".nojekyll"), "w").close()
    if CONFIG.get("custom_domain"):
        open(os.path.join(OUT, "CNAME"), "w").write(CONFIG["custom_domain"].strip() + "\n")

    paths = [""]
    write("", home_page(fx if MODS.get("currency", True) else None, markets, moods,
                        coins, fng, usd_inr, history, today))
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
    write("live.json", json.dumps(live_from_build(coins, markets, moods, usd_inr, datetime.now(timezone.utc)),
                                  separators=(",", ":")))
    print(f"built {len(paths)} pages | fx={'ok' if fx else '-'} crypto={'ok' if coins else '-'} "
          f"fng={'ok' if fng else '-'} markets={len(markets)} moods={len(moods)}")


if __name__ == "__main__":
    run_live() if "--live" in sys.argv else main()
