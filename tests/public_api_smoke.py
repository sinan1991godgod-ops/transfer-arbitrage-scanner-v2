"""Live public API smoke checks for the six in-scope exchanges.
No credentials, account access, trading, or transfer actions are used.
Ramzinex is intentionally excluded from this scanner build.
"""
import sys
import requests

HEADERS = {"User-Agent": "transfer-arbitrage-scanner-smoke/1.0"}
TIMEOUT = 15

# (name, URL)
CHECKS = [
    ("Nobitex", "https://apiv2.nobitex.ir/v3/orderbook/all"),
    ("Wallex", "https://api.wallex.ir/v2/depth/all"),
    ("Bitpin markets", "https://api.bitpin.org/api/v1/mkt/markets/?page_size=5"),
    ("Tabdeal markets", "https://api1.tabdeal.org/r/api/v1/exchangeInfo"),
    ("Exir", "https://api.exir.io/v2/orderbooks"),
    ("OMPFinex", "https://api.ompfinex.com/v1/orderbook"),
]


def main():
    failures = []
    passes = 0
    session = requests.Session()
    session.headers.update(HEADERS)

    for name, url in CHECKS:
        try:
            response = session.get(url, timeout=TIMEOUT)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, (dict, list)) or not payload:
                raise ValueError("empty or unexpected JSON root")
            if isinstance(payload, dict):
                shape = "keys=" + ",".join(list(payload.keys())[:8])
                if name == "Nobitex":
                    container = payload.get("orders", payload.get("result", payload))
                    if isinstance(container, dict):
                        market_keys = [
                            key for key, value in container.items()
                            if isinstance(value, dict)
                            and any(book_key in value for book_key in (
                                "bids", "asks", "buy", "sell",
                                "buy_orders", "sell_orders"
                            ))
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
            passes += 1
        except Exception as exc:
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            failures.append(name)

    print(f"\nSupported APIs: {passes}/{len(CHECKS)} passed.")
    if failures:
        print("Failures: " + ", ".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
