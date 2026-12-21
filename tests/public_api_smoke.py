"""Live public API and order-book parsing smoke checks for six exchanges.
No credentials, account access, trading, or transfer actions are used.
Ramzinex is intentionally excluded from this scanner build.
"""
import sys
import requests

HEADERS = {"User-Agent": "transfer-arbitrage-scanner-smoke/1.0"}
TIMEOUT = 15
SESSION = requests.Session()
SESSION.headers.update(HEADERS)


def get_json(url, params=None):
    response = SESSION.get(url, params=params, timeout=TIMEOUT)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, (dict, list)) or not payload:
        raise ValueError(f"empty or unexpected JSON from {url}")
    return payload


def valid_levels(levels):
    if not isinstance(levels, list):
        return False
    for item in levels:
        try:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                price, qty = float(item[0]), float(item[1])
            elif isinstance(item, dict):
                price = float(item.get("price", item.get("rate", 0)))
                qty = float(item.get("amount", item.get("quantity", item.get("volume", 0))))
            else:
                continue
            if price > 0 and qty > 0:
                return True
        except (TypeError, ValueError):
            continue
    return False


def find_book(node, depth=0):
    if depth > 6 or not isinstance(node, dict):
        return False
    bids = next((node[k] for k in ("bids", "bid", "buy", "buy_orders") if k in node), None)
    asks = next((node[k] for k in ("asks", "ask", "sell", "sell_orders") if k in node), None)
    if valid_levels(bids) and valid_levels(asks):
        return True
    for key in ("data", "result", "orders", "orderbook"):
        if isinstance(node.get(key), dict) and find_book(node[key], depth + 1):
            return True
    return False


def find_book_payload(node, depth=0):
    if depth > 6 or not isinstance(node, dict):
        return None
    bid_key = next((k for k in ("bids", "bid", "buy", "buy_orders") if k in node), None)
    ask_key = next((k for k in ("asks", "ask", "sell", "sell_orders") if k in node), None)
    if bid_key and ask_key:
        bids, asks = node[bid_key], node[ask_key]
        def sample(value):
            if isinstance(value, list) and value:
                return repr(value[0])[:220]
            if isinstance(value, dict) and value:
                return repr(list(value.items())[:2])[:220]
            return repr(value)[:220]
        return {
            "keys": list(node.keys())[:20],
            "bid_key": bid_key, "ask_key": ask_key,
            "bid_type": type(bids).__name__, "ask_type": type(asks).__name__,
            "bid_sample": sample(bids), "ask_sample": sample(asks),
        }
    for key, value in node.items():
        if isinstance(value, dict):
            found = find_book_payload(value, depth + 1)
            if found:
                return found
    return None


def first_book(container):
    if isinstance(container, dict):
        for value in container.values():
            if find_book(value):
                return True
    return find_book(container)


def check_nobitex():
    data = get_json("https://apiv2.nobitex.ir/v3/orderbook/all")
    books = data.get("orders", data.get("result", data)) if isinstance(data, dict) else {}
    count = sum(1 for v in books.values() if find_book(v)) if isinstance(books, dict) else 0
    if count < 1:
        raise ValueError("no parseable bid/ask order books in all-market response")
    sample = next((find_book_payload(v) for v in books.values() if find_book_payload(v)), None) if isinstance(books, dict) else None
    print("DEBUG_NOBITEX_BOOK_SHAPE=" + repr(sample))
    return f"parseable_books={count}"


def check_wallex():
    data = get_json("https://api.wallex.ir/v2/depth/all")
    books = data.get("result", data.get("data", data)) if isinstance(data, dict) else {}
    if not first_book(books):
        raise ValueError("no parseable bid/ask order book in depth response")
    sample = find_book_payload(books)
    print("DEBUG_WALLEX_BOOK_SHAPE=" + repr(sample))
    return "at least one parseable order book"


def check_bitpin():
    data = get_json("https://api.bitpin.org/api/v1/mkt/markets/", {"page_size": 20})
    rows = data.get("results", data.get("data", [])) if isinstance(data, dict) else data
    if not isinstance(rows, list) or not rows:
        raise ValueError("market list is empty or unexpected")
    errors = []
    for market in rows[:10]:
        if not isinstance(market, dict):
            continue
        symbol = market.get("symbol") or market.get("code") or market.get("market")
        if not symbol:
            continue
        try:
            book = get_json(f"https://api.bitpin.org/api/v1/mth/orderbook/{symbol}/")
            if find_book(book):
                print("DEBUG_BITPIN_MARKET_FIELDS=" + repr({k: market.get(k) for k in ("symbol", "base", "quote", "base_currency", "quote_currency")}))
                print("DEBUG_BITPIN_BOOK_SHAPE=" + repr(find_book_payload(book)))
                return f"parseable order book for {symbol}"
            errors.append(f"{symbol}: bid/ask schema not recognized")
        except Exception as exc:
            errors.append(f"{symbol}: {type(exc).__name__}")
    raise ValueError("no parseable sample order book; " + "; ".join(errors[:4]))


def check_tabdeal():
    data = get_json("https://api1.tabdeal.org/r/api/v1/exchangeInfo")
    info = data.get("data", data) if isinstance(data, dict) else data
    # Spot exchangeInfo may return the market records as a direct array,
    # while other API variants wrap them in a {"symbols": [...]} object.
    if isinstance(info, list):
        symbols = info
    elif isinstance(info, dict):
        symbols = info.get("symbols", [])
    else:
        symbols = []
    if not isinstance(symbols, list) or not symbols:
        raise ValueError(
            "exchangeInfo contains no symbols; "
            f"response_type={type(info).__name__}, "
            f"keys={list(info)[:8] if isinstance(info, dict) else 'n/a'}"
        )
    errors = []
    for market in symbols[:10]:
        if not isinstance(market, dict):
            continue
        symbol = market.get("symbol") or market.get("tabdealSymbol")
        if not symbol:
            continue
        param = "tabdealSymbol" if "_" in symbol else "symbol"
        try:
            book = get_json(
                "https://api1.tabdeal.org/r/api/v1/depth",
                {param: symbol, "limit": 20}
            )
            if find_book(book):
                print("DEBUG_TABDEAL_MARKET_FIELDS=" + repr({k: market.get(k) for k in ("symbol", "tabdealSymbol", "baseAsset", "quoteAsset")}))
                print("DEBUG_TABDEAL_BOOK_SHAPE=" + repr(find_book_payload(book)))
                return f"parseable order book for {symbol}"
            errors.append(f"{symbol}: bid/ask schema not recognized")
        except Exception as exc:
            errors.append(f"{symbol}: {type(exc).__name__}")
    raise ValueError("no parseable sample order book; " + "; ".join(errors[:4]))


def check_exir():
    data = get_json("https://api.exir.io/v2/orderbooks")
    if not first_book(data):
        raise ValueError("no parseable bid/ask order book in response")
    return "at least one parseable order book"


def check_ompfinex():
    data = get_json("https://api.ompfinex.com/v1/orderbook")
    books = data.get("data", {}) if isinstance(data, dict) else {}
    btc = books.get("BTCIRR") if isinstance(books, dict) else None
    if not isinstance(btc, dict) or not find_book(btc):
        raise ValueError("BTCIRR response has no parseable bid/ask levels")
    return "BTCIRR bid/ask levels parseable"


CHECKS = [
    ("Nobitex", check_nobitex),
    ("Wallex", check_wallex),
    ("Bitpin", check_bitpin),
    ("Tabdeal", check_tabdeal),
    ("Exir", check_exir),
    ("OMPFinex", check_ompfinex),
]


def main():
    failures = []
    for name, check in CHECKS:
        try:
            detail = check()
            print(f"PASS {name}: {detail}")
        except Exception as exc:
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            failures.append(name)
    print(f"\nSupported exchange order books: {len(CHECKS) - len(failures)}/{len(CHECKS)} passed.")
    if failures:
        print("Failures: " + ", ".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
