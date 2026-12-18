"""Creates fake API responses in tests/fixtures so you can test build.py offline.
   python tests/make_fixtures.py && REMIT_FIXTURE_DIR=tests/fixtures python build.py"""
import json, os, random, time
here = os.path.dirname(os.path.abspath(__file__))
out = os.path.join(here, "fixtures"); os.makedirs(out, exist_ok=True)
random.seed(7)
def w(name, obj): json.dump(obj, open(os.path.join(out, name), "w"))

w("fx.json", {"result": "success", "time_last_update_unix": int(time.time()), "rates": {
    "USD": 1, "INR": 83.5, "AED": 3.6725, "SAR": 3.75, "QAR": 3.64, "KWD": 0.307, "OMR": 0.3845,
    "BHD": 0.376, "GBP": 0.79, "EUR": 0.92, "CAD": 1.36, "AUD": 1.52, "NZD": 1.65, "SGD": 1.34,
    "MYR": 4.4, "JPY": 150.0, "CHF": 0.88}})

names = [("btc-bitcoin","Bitcoin","BTC",97000),("eth-ethereum","Ethereum","ETH",3600),
         ("usdt-tether","Tether","USDT",1.0),("xrp-xrp","XRP","XRP",2.4),("bnb-binance-coin","BNB","BNB",650),
         ("sol-solana","Solana","SOL",210),("doge-dogecoin","Dogecoin","DOGE",0.38),("ada-cardano","Cardano","ADA",1.05),
         ("trx-tron","TRON","TRX",0.27),("avax-avalanche","Avalanche","AVAX",40)]
w("crypto.json", [{"id": i, "name": n, "symbol": s, "rank": r + 1,
    "quotes": {"USD": {"price": p, "percent_change_24h": random.uniform(-5, 5),
                       "percent_change_7d": random.uniform(-12, 12), "market_cap": p * 1e7}}}
    for r, (i, n, s, p) in enumerate(names)] + [{"id": "junk-x", "name": "Junk", "symbol": "J", "rank": 0, "quotes": {"USD": {}}}])

now = int(time.time())
w("fng.json", {"data": [{"value": str(random.randint(20, 80)), "value_classification": "Greed",
                         "timestamp": str(now - 86400 * i)} for i in range(30)]})

def series(start, vol, n=250, drift=0.0004, step=86400, end=None):
    v, ts, cl = start, now - step * n, []
    t = []
    for i in range(n):
        v *= 1 + random.gauss(drift, vol)
        t.append(ts + step * i); cl.append(round(v, 2))
    if end:
        k = end / cl[-1]
        cl = [round(c * k, 2) for c in cl]
    cl[10] = None  # exercise None handling
    meta = {"regularMarketPrice": round(cl[-1] * 1.01, 2), "chartPreviousClose": cl[-2]}
    return {"chart": {"result": [{"meta": meta, "timestamp": t, "indicators": {"quote": [{"close": cl}]}}]}}
daily = {}
for name, args in {"nifty-50": (21000, .008), "sensex": (70000, .008), "bank-nifty": (46000, .01)}.items():
    d = series(*args); daily[name] = d["chart"]["result"][0]["indicators"]["quote"][0]["close"][-1]; w(f"yahoo_{name}.json", d)
d = series(14, .04, drift=0); daily["india-vix"] = d["chart"]["result"][0]["indicators"]["quote"][0]["close"][-1]; w("yahoo_india-vix.json", d)
random.seed(11)
w("yahoo_nifty-50_weekly.json", series(15000, .022, n=260, step=7 * 86400, end=daily["nifty-50"]))
w("yahoo_india-vix_weekly.json", series(15, .08, n=260, drift=0, step=7 * 86400, end=daily["india-vix"]))
w("yahoo_nifty-50_monthly.json", series(9000, .045, n=120, drift=.008, step=30 * 86400, end=daily["nifty-50"]))
w("yahoo_india-vix_monthly.json", series(16, .12, n=120, drift=0, step=30 * 86400, end=daily["india-vix"]))
print("fixtures written to", out)
