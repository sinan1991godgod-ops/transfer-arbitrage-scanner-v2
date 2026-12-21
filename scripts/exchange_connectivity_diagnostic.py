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


# Inspect real payload shapes and count books using the scanner's current
# list-based bid/ask assumptions. This is diagnostic only.
def sample_book_shape(book):
    if not isinstance(book, dict):
        return {"type": type(book).__name__}
    result = {"keys": list(book.keys())[:15]}
    for side in ("bids", "asks", "bid", "ask"):
        levels = book.get(side)
        result[side + "_type"] = type(levels).__name__
        if isinstance(levels, list) and levels:
            result[side + "_first_level"] = repr(levels[0])[:300]
        elif isinstance(levels, dict) and levels:
            result[side + "_first_level"] = repr(list(levels.items())[:2])[:300]
        elif levels is not None:
            result[side + "_value"] = repr(levels)[:300]
    return result


def current_list_book_ok(book):
    if not isinstance(book, dict):
        return False
    bids, asks = book.get("bids"), book.get("asks")
    if not isinstance(bids, list) or not isinstance(asks, list):
        return False
    def first_price(levels, reverse):
        parsed = []
        for x in levels:
            try:
                if isinstance(x, (list, tuple)) and len(x) >= 2:
                    p, q = float(x[0]), float(x[1])
                elif isinstance(x, dict):
                    p = float(x.get("price", x.get("rate", 0)))
                    q = float(x.get("amount", x.get("quantity", x.get("volume", 0))))
                else:
                    continue
                if p > 0 and q > 0:
                    parsed.append(p)
            except Exception:
                pass
        if not parsed:
            return None
        return max(parsed) if reverse else min(parsed)
    bid, ask = first_price(bids, True), first_price(asks, False)
    return bid is not None and ask is not None and bid < ask


def get_map(payload, keys=()):
    if not isinstance(payload, dict):
        return {}
    for key in keys:
        if isinstance(payload.get(key), dict):
            return payload[key]
    return payload


def map_diagnostic(name, market_map):
    usable = []
    failed_samples = []
    for symbol, book in market_map.items():
        if symbol in ("status", "success", "message"):
            continue
        if current_list_book_ok(book):
            usable.append(symbol)
        elif len(failed_samples) < 3:
            failed_samples.append({"symbol": symbol, "shape": sample_book_shape(book)})
    REPORT.setdefault("parser_diagnostics", {})[name] = {
        "markets_seen": len(market_map),
        "list_based_books_usable": len(usable),
        "usable_symbols_sample": usable[:10],
        "unusable_samples": failed_samples,
    }


map_diagnostic("Nobitex", get_map(nobitex))
map_diagnostic("Wallex", get_map(wallex, ("result", "data")))
map_diagnostic("Exir", get_map(exir))
map_diagnostic("OMPFinex", get_map(omp, ("data",)))

# Bitpin publishes base/quote fields in its market catalogue; report both
# the actual fields and the older field names expected by the app.
if isinstance(bitpin, list):
    rows = bitpin
elif isinstance(bitpin, dict):
    rows = bitpin.get("results", bitpin.get("data", []))
else:
    rows = []
if isinstance(rows, list):
    REPORT.setdefault("parser_diagnostics", {})["Bitpin market metadata"] = {
        "rows": len(rows),
        "first_market": rows[0] if rows else None,
        "rows_with_base_quote": sum(
            isinstance(x, dict) and bool(x.get("base")) and bool(x.get("quote"))
            for x in rows
        ),
        "rows_with_base_currency_quote_currency": sum(
            isinstance(x, dict) and bool(x.get("base_currency")) and bool(x.get("quote_currency"))
            for x in rows
        ),
    }

if isinstance(info, list):
    symbols = info
elif isinstance(info, dict):
    symbols = info.get("symbols", [])
else:
    symbols = []
if isinstance(symbols, list):
    REPORT.setdefault("parser_diagnostics", {})["Tabdeal market metadata"] = {
        "rows": len(symbols),
        "first_market": symbols[0] if symbols else None,
    }

with open("exchange-connectivity-report.json", "w", encoding="utf-8") as handle:
    json.dump(REPORT, handle, ensure_ascii=False, indent=2)

for item in REPORT["checks"]:
    state = "OK" if item.get("ok") else "FAIL"
    print(f'{state} | {item["exchange"]} | {item.get("http_status", "")} | {item.get("error", "")}')

print("PARSER_DIAGNOSTICS_JSON=" + json.dumps(
    REPORT.get("parser_diagnostics", {}), ensure_ascii=False
))
