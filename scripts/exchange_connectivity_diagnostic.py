"""Read-only connectivity diagnostics for public exchange APIs.

Runs from GitHub Actions, not from Streamlit. No credentials or account endpoints.
Writes a compact JSON report for comparing network reachability by runtime.
"""
import json
import time
import traceback
from datetime import datetime, timezone

import requests

TIMEOUT = 15
HEADERS = {"User-Agent": "transfer-arbitrage-connectivity-diagnostic/1.0"}
SESSION = requests.Session()
SESSION.headers.update(HEADERS)
REPORT = {
    "generated_at_utc": datetime.now(timezone.utc).isoformat(),
    "runtime": "GitHub Actions",
    "checks": [],
}


def error_chain(exc):
    parts = []
    seen = set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        parts.append(f"{type(current).__name__}: {current}")
        current = current.__cause__ or current.__context__
    return " <- ".join(parts)[:1200]


def check(name, url, params=None):
    item = {"exchange": name, "url": url, "ok": False}
    started = time.monotonic()
    try:
        response = SESSION.get(url, params=params, timeout=TIMEOUT)
        item["http_status"] = response.status_code
        item["content_type"] = response.headers.get("content-type", "")
        item["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        response.raise_for_status()
        payload = response.json()
        item["ok"] = True
        item["json_type"] = type(payload).__name__
        if isinstance(payload, dict):
            item["top_level_keys"] = list(payload.keys())[:20]
            data = payload.get("data", payload.get("result", payload))
            if isinstance(data, dict):
                item["data_keys_sample"] = list(data.keys())[:20]
                item["data_key_count"] = len(data)
            elif isinstance(data, list):
                item["data_list_count"] = len(data)
                if data and isinstance(data[0], dict):
                    item["first_item_keys"] = list(data[0].keys())[:20]
        elif isinstance(payload, list):
            item["list_count"] = len(payload)
            if payload and isinstance(payload[0], dict):
                item["first_item_keys"] = list(payload[0].keys())[:20]
        return payload, item
    except Exception as exc:
        item["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        item["error"] = error_chain(exc)
        try:
            if "response" in locals():
                item["body_excerpt"] = response.text[:300]
        except Exception:
            pass
        return None, item
    finally:
        REPORT["checks"].append(item)


# Bulk order-book endpoints
nobitex, _ = check("Nobitex", "https://apiv2.nobitex.ir/v3/orderbook/all")
wallex, _ = check("Wallex", "https://api.wallex.ir/v2/depth/all")
exir, _ = check("Exir", "https://api.exir.io/v2/orderbooks")
omp, _ = check("OMPFinex", "https://api.ompfinex.com/v1/orderbook")

# Bitpin market catalogue, then a few individual books
bitpin, bitpin_item = check(
    "Bitpin market list", "https://api.bitpin.org/api/v1/mkt/markets/",
    {"page_size": 20},
)
if isinstance(bitpin, dict):
    rows = bitpin.get("results", bitpin.get("data", []))
elif isinstance(bitpin, list):
    rows = bitpin
else:
    rows = []
if isinstance(rows, list):
    bitpin_item["market_rows_seen"] = len(rows)
    for market in rows[:3]:
        if not isinstance(market, dict):
            continue
        symbol = market.get("symbol") or market.get("code") or market.get("market")
        if symbol:
            check(
                f"Bitpin orderbook {symbol}",
                f"https://api.bitpin.org/api/v1/mth/orderbook/{symbol}/",
            )

# Tabdeal market catalogue, then a few individual books
tabdeal, tabdeal_item = check(
    "Tabdeal exchangeInfo", "https://api1.tabdeal.org/r/api/v1/exchangeInfo"
)
info = tabdeal.get("data", tabdeal) if isinstance(tabdeal, dict) else tabdeal
if isinstance(info, list):
    symbols = info
elif isinstance(info, dict):
    symbols = info.get("symbols", [])
else:
    symbols = []
if isinstance(symbols, list):
    tabdeal_item["market_rows_seen"] = len(symbols)
    for market in symbols[:3]:
        if not isinstance(market, dict):
            continue
        symbol = market.get("symbol") or market.get("tabdealSymbol")
        if symbol:
            param = "tabdealSymbol" if "_" in symbol else "symbol"
            check(
                f"Tabdeal orderbook {symbol}",
                "https://api1.tabdeal.org/r/api/v1/depth",
                {param: symbol, "limit": 20},
            )

with open("exchange-connectivity-report.json", "w", encoding="utf-8") as handle:
    json.dump(REPORT, handle, ensure_ascii=False, indent=2)

for item in REPORT["checks"]:
    state = "OK" if item.get("ok") else "FAIL"
    print(f'{state} | {item["exchange"]} | {item.get("http_status", "")} | {item.get("error", "")}')
