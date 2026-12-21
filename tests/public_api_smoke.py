"""Public endpoint smoke checks; no credentials or trading actions.

Core exchange APIs are required for CI. Ramzinex endpoints are optional because
they may reject requests from hosted CI networks (for example, HTTP 403).
A blocked optional endpoint is reported explicitly and never counted as healthy.
"""
import sys
import requests

HEADERS = {"User-Agent": "transfer-arbitrage-scanner-smoke/1.0"}
TIMEOUT = 15

# (name, URL, required_for_ci)
CHECKS = [
    ("Nobitex", "https://apiv2.nobitex.ir/v3/orderbook/all", True),
    ("Wallex", "https://api.wallex.ir/v2/depth/all", True),
    ("Bitpin markets", "https://api.bitpin.org/api/v1/mkt/markets/?page_size=5", True),
    ("Tabdeal markets", "https://api1.tabdeal.org/r/api/v1/exchangeInfo", True),
    ("Exir", "https://api.exir.io/v2/orderbooks", True),
    ("Ramzinex public pairs host", "https://publicapi.ramzinex.com/exchange/api/v1.0/exchange/pairs", False),
    ("Ramzinex public currencies host", "https://publicapi.ramzinex.com/exchange/api/v1.0/exchange/currencies", False),
    ("Ramzinex legacy pairs host", "https://ramzinex.com/exchange/api/v1.0/exchange/pairs", False),
    ("Ramzinex legacy currencies host", "https://ramzinex.com/exchange/api/v1.0/exchange/currencies", False),
    ("Ramzinex API host pairs", "https://api.ramzinex.ir/exchange/api/v1.0/exchange/pairs", False),
    ("Ramzinex API host currencies", "https://api.ramzinex.ir/exchange/api/v1.0/exchange/currencies", False),
    ("OMPFinex", "https://api.ompfinex.com/v1/orderbook", True),
]


def main():
    required_failures = []
    optional_failures = []
    required_passes = 0
    optional_passes = 0
    session = requests.Session()
    session.headers.update(HEADERS)

    for name, url, required in CHECKS:
        try:
            response = session.get(url, timeout=TIMEOUT)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, (dict, list)) or not payload:
                raise ValueError("empty or unexpected JSON root")
            if isinstance(payload, dict):
                shape = "keys=" + ",".join(list(payload.keys())[:8])
                # HTTP 200 alone does not prove that our adapter can parse a book.
                # Report a small, non-sensitive schema summary for adapter follow-up.
                if name == "Nobitex":
                    # v3/orderbook/all may expose market symbols directly at
                    # the root, alongside metadata such as status.
                    container = payload.get("orders", payload.get("result", payload))
                    if isinstance(container, dict):
                        market_keys = [
                            key for key, value in container.items()
                            if isinstance(value, dict)
                            and any(book_key in value for book_key in ("bids", "asks", "buy", "sell", "buy_orders", "sell_orders"))
                        ]
                        shape += f"; parseable_book_candidates={len(market_keys)}"
                elif name == "Wallex":
                    container = payload.get("result", payload.get("data", {}))
                    if isinstance(container, dict):
                        shape += f"; market_count={len(container)}"
                elif name == "Exir":
                    shape += f"; market_count={len(payload)}"
                elif name == "OMPFinex":
                    data = payload.get("data", {})
                    if isinstance(data, dict):
                        shape += "; data_keys=" + ",".join(list(data.keys())[:12])
                        btc = data.get("BTCIRR")
                        if isinstance(btc, dict):
                            shape += "; BTCIRR_book_keys=" + ",".join(list(btc.keys())[:8])
                        else:
                            shape += "; adapter_note=BTCIRR_key_not_found"
            else:
                shape = f"list_items={len(payload)}"
            print(f"PASS {name}: HTTP {response.status_code}; {shape}")
            if required:
                required_passes += 1
            else:
                optional_passes += 1
        except Exception as exc:
            status = "FAIL" if required else "BLOCKED/OPTIONAL"
            print(f"{status} {name}: {type(exc).__name__}: {exc}")
            if required:
                required_failures.append(name)
            else:
                optional_failures.append(name)

    print(
        f"\nRequired APIs: {required_passes}/"
        f"{required_passes + len(required_failures)} passed."
    )
    print(
        f"Optional APIs: {optional_passes}/"
        f"{optional_passes + len(optional_failures)} passed; "
        "blocked optional APIs are not treated as healthy."
    )
    if required_failures:
        print("Required failures: " + ", ".join(required_failures))
        return 1
    if optional_failures:
        print("Optional endpoints need follow-up: " + ", ".join(optional_failures))
    return 0


if __name__ == "__main__":
    sys.exit(main())
