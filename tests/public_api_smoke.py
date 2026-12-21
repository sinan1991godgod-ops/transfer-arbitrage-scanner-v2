"""Lightweight public-endpoint smoke checks; no credentials or trading actions."""
import sys
import requests

HEADERS = {"User-Agent": "transfer-arbitrage-scanner-smoke/1.0"}
TIMEOUT = 15

CHECKS = [
    ("Nobitex", "https://apiv2.nobitex.ir/v3/orderbook/all"),
    ("Wallex", "https://api.wallex.ir/v2/depth/all"),
    ("Bitpin markets", "https://api.bitpin.org/api/v1/mkt/markets/?page_size=5"),
    ("Tabdeal markets", "https://api1.tabdeal.org/r/api/v1/exchangeInfo"),
    ("Exir", "https://api.exir.io/v2/orderbooks"),
    ("Ramzinex public pairs host", "https://publicapi.ramzinex.com/exchange/api/v1.0/exchange/pairs"),
    ("Ramzinex public currencies host", "https://publicapi.ramzinex.com/exchange/api/v1.0/exchange/currencies"),
    ("Ramzinex legacy pairs host", "https://ramzinex.com/exchange/api/v1.0/exchange/pairs"),
    ("Ramzinex legacy currencies host", "https://ramzinex.com/exchange/api/v1.0/exchange/currencies"),
    ("Ramzinex API host pairs", "https://api.ramzinex.ir/exchange/api/v1.0/exchange/pairs"),
    ("Ramzinex API host currencies", "https://api.ramzinex.ir/exchange/api/v1.0/exchange/currencies"),
    ("OMPFinex", "https://api.ompfinex.com/v1/orderbook"),
]


def main():
    failed = []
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
            else:
                shape = f"list_items={len(payload)}"
            print(f"PASS {name}: HTTP {response.status_code}; {shape}")
        except Exception as exc:
            failed.append(name)
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")

    print(f"\nResult: {len(CHECKS) - len(failed)}/{len(CHECKS)} endpoints responded with non-empty JSON.")
    if failed:
        print("Failed checks: " + ", ".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
