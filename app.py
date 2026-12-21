
import time
import json
from datetime import datetime, timezone
import requests
import pandas as pd
import streamlit as st
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from urllib.parse import urlparse
from concurrent.futures import ThreadPoolExecutor, as_completed

st.set_page_config(page_title="Transfer Arbitrage Scanner", layout="wide")

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; TransferArbitrageScanner/1.1)"}
APP_BUILD_ID = "nobitex-diagnostics-2026-12-22"
NOBITEX_ORDERBOOK_URL = "https://apiv2.nobitex.ir/v3/orderbook/all"
TIMEOUT = 20
EXCHANGES = ["نوبیتکس", "والکس", "بیت‌پین", "تبدیل", "اکسیر", "او ام پی فینکس"]

# Retry transient HTTP failures, but do not hide DNS/connection errors.
_RETRY = Retry(
    total=2, connect=2, read=1, status=2, backoff_factor=0.4,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset(["GET"]),
    raise_on_status=False,
)
_HTTP = requests.Session()
_HTTP.mount("https://", HTTPAdapter(max_retries=_RETRY))
_HTTP.mount("http://", HTTPAdapter(max_retries=_RETRY))
FETCH_DIAGNOSTICS = {}


def describe_request_error(exc, url=None):
    host = urlparse(url).hostname if url else None
    detail = str(exc)
    root = getattr(exc, "reason", None) or getattr(exc, "__cause__", None)
    if root and str(root) not in detail:
        detail += f" | علت اصلی: {type(root).__name__}: {root}"
    if isinstance(exc, requests.exceptions.Timeout):
        kind = "Timeout"
    elif isinstance(exc, requests.exceptions.ConnectionError):
        low = str(exc).lower()
        if "name resolution" in low or "getaddrinfo" in low or "nodename" in low:
            kind = "DNS"
        elif "ssl" in low or "certificate" in low:
            kind = "SSL"
        else:
            kind = "Connection"
    elif isinstance(exc, requests.exceptions.HTTPError):
        kind = "HTTP"
    else:
        kind = type(exc).__name__
    return f"{kind}{' @ ' + host if host else ''}: {detail[:320]}"


BITPIN_API_HOSTS = ("api.bitpin.org", "api.bitpin.ir", "api.bitpin.market")


def get_json(url, params=None):
    # Bitpin officially serves the same public REST API on three domains.
    # Try the documented mirrors only after a connection-level failure.
    parsed = urlparse(url)
    hosts = [parsed.hostname]
    if parsed.hostname in BITPIN_API_HOSTS:
        hosts.extend(host for host in BITPIN_API_HOSTS if host != parsed.hostname)

    errors = []
    for host in hosts:
        candidate_url = url
        if host != parsed.hostname:
            candidate_url = url.replace(parsed.netloc, host, 1)
        try:
            r = _HTTP.get(candidate_url, params=params, headers=HEADERS, timeout=TIMEOUT)
            r.raise_for_status()
            try:
                return r.json()
            except ValueError as exc:
                errors.append(f"{host}: پاسخ JSON نامعتبر")
                continue
        except requests.exceptions.RequestException as exc:
            errors.append(describe_request_error(exc, candidate_url))

    detail = " | ".join(errors[:3]) or f"عدم دریافت پاسخ از {parsed.hostname}"
    raise RuntimeError(detail)


def record_fetch_diagnostic(exchange, success=False, error=None):
    state = FETCH_DIAGNOSTICS.setdefault(exchange, {"ok": 0, "failed": 0, "errors": []})
    if success:
        state["ok"] += 1
    else:
        state["failed"] += 1
        if error and len(state["errors"]) < 3:
            state["errors"].append(str(error)[:180])


def normalize_levels(levels):
    result = []
    if not isinstance(levels, list):
        return result

    for item in levels:
        try:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                p, q = float(item[0]), float(item[1])
            elif isinstance(item, dict):
                p = float(item.get("price", item.get("rate", 0)))
                q = float(item.get(
                    "amount", item.get("quantity", item.get("volume", 0))
                ))
            else:
                continue

            if p > 0 and q > 0:
                result.append((p, q))
        except (ValueError, TypeError):
            continue

    return result


def parse_book_timestamp(value):
    """Parse common exchange timestamp formats into Unix seconds."""
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            number = float(value)
            return number / 1000 if number > 10_000_000_000 else number
        text = str(value).strip()
        if not text:
            return None
        try:
            number = float(text)
            return number / 1000 if number > 10_000_000_000 else number
        except ValueError:
            pass
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (ValueError, TypeError, OverflowError):
        return None


def extract_book_timestamp(data):
    if not isinstance(data, dict):
        return None
    for key in ("lastUpdate", "timestamp", "updatedAt", "updated_at", "time", "ts"):
        if key in data:
            parsed = parse_book_timestamp(data.get(key))
            if parsed is not None:
                return parsed
    return None


def find_book(data, depth=0):
    if depth > 6 or not isinstance(data, dict):
        return None

    bids = next(
        (data[k] for k in ("bids", "bid", "buy", "buy_orders") if k in data),
        None
    )
    asks = next(
        (data[k] for k in ("asks", "ask", "sell", "sell_orders") if k in data),
        None
    )

    if bids is not None and asks is not None:
        b = sorted(normalize_levels(bids), reverse=True)
        a = sorted(normalize_levels(asks))

        # A normal order book must not be crossed or locked. A crossed book
        # can create impossible two-way arbitrage signals when fields/units
        # are parsed incorrectly.
        if b and a and b[0][0] < a[0][0]:
            return {
                "bids": b,
                "asks": a,
                "fetched_at": time.time(),
                "source_timestamp": extract_book_timestamp(data),
            }

    for key in ("data", "result", "orders", "orderbook"):
        child = data.get(key)
        if isinstance(child, dict):
            found = find_book(child, depth + 1)
            if found:
                return found

    return None


def normalize_asset(asset):
    """Normalize only unambiguous ticker aliases; never merge wrapped/pegged assets."""
    value = str(asset or "").strip().upper()
    aliases = {
        "XBT": "BTC",
    }
    return aliases.get(value, value)


def split_symbol(symbol, base=None, quote=None):
    # Exchange metadata may expose currency objects instead of plain strings.
    def currency_code(value):
        if isinstance(value, dict):
            value = (value.get("code") or value.get("symbol") or
                     value.get("currency") or value.get("name"))
        return str(value).strip().upper() if value is not None else ""

    base_code, quote_code = currency_code(base), currency_code(quote)
    if base_code and quote_code:
        return normalize_asset(base_code), quote_code

    s = str(symbol or "").strip().upper()
    for sep in ("/", "-", "_"):
        s = s.replace(sep, "")

    for q in ("USDT", "IRT", "TMN", "RLS", "IRR"):
        if s.endswith(q) and len(s) > len(q):
            return normalize_asset(s[:-len(q)]), q

    return None, None


def normalize_quote(q):
    q = str(q).upper()
    if q in ("IRT", "TMN", "RLS", "IRR"):
        return "IRT"
    if q == "USDT":
        return "USDT"
    return None


def add_market(output, exchange, symbol, raw, base=None, quote=None,
               rial_scale=False):
    book = find_book(raw)
    if not book:
        return
    # Local receipt time is retained even when the exchange does not expose
    # a source timestamp. It lets us reject widely separated snapshots.
    book["received_at"] = time.time()

    base, quote = split_symbol(symbol, base, quote)
    base = normalize_asset(base)
    quote = normalize_quote(quote)

    if not base or not quote:
        return

    scale = 10 if rial_scale and quote == "IRT" else 1

    book["bids"] = [(p / scale, q) for p, q in book["bids"]]
    book["asks"] = [(p / scale, q) for p, q in book["asks"]]

    output[(exchange, base, quote)] = book


def fetch_nobitex():
    output = {}
    data = get_json(NOBITEX_ORDERBOOK_URL)

    if isinstance(data, dict):
        container = (data.get("orders") or data.get("result") or
                     data.get("data") or data)
        if isinstance(container, dict):
            for symbol, book in container.items():
                add_market(
                    output, "نوبیتکس", symbol, book, rial_scale=True
                )
    return output


def fetch_wallex():
    output = {}
    data = get_json("https://api.wallex.ir/v2/depth/all")

    if isinstance(data, dict):
        container = data.get("result") or data.get("data") or data
        # Some API deployments wrap the symbol map one level deeper.
        if isinstance(container, dict) and isinstance(container.get("orderbooks"), dict):
            container = container["orderbooks"]
        if isinstance(container, dict):
            for symbol, book in container.items():
                add_market(output, "والکس", symbol, book)
    return output


def fetch_bitpin():
    output = {}
    FETCH_DIAGNOSTICS["بیت‌پین"] = {"ok": 0, "failed": 0, "errors": []}
    markets = get_json(
        "https://api.bitpin.org/api/v1/mkt/markets/",
        params={"page_size": 100}
    )

    if isinstance(markets, dict):
        rows = list(markets.get("results", []))
        next_url = markets.get("next")
        if not rows and isinstance(markets.get("data"), list):
            rows = list(markets["data"])
        seen_pages = set()
        while next_url and next_url not in seen_pages:
            seen_pages.add(next_url)
            page = get_json(next_url)
            if not isinstance(page, dict):
                break
            page_rows = page.get("results", page.get("data", []))
            if isinstance(page_rows, list):
                rows.extend(page_rows)
            next_url = page.get("next")
        markets = rows
    if not isinstance(markets, list):
        return output

    jobs = []
    for m in markets:
        if not isinstance(m, dict):
            continue

        symbol = m.get("symbol") or m.get("code") or m.get("market")
        # Bitpin's live market catalogue uses short keys base and quote.
        # Keep older aliases for compatibility with alternate API responses.
        base = (m.get("base_currency") or m.get("baseAsset") or m.get("base"))
        quote = (m.get("quote_currency") or m.get("quoteAsset") or m.get("quote"))

        if symbol:
            base, quote = split_symbol(symbol, base, quote)
            if base and normalize_quote(quote):
                jobs.append((symbol, base, quote))

    def load(item):
        symbol, base, quote = item
        url = f"https://api.bitpin.org/api/v1/mth/orderbook/{symbol}/"
        return symbol, base, quote, get_json(url)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(load, x) for x in jobs]
        for future in as_completed(futures):
            try:
                symbol, base, quote, book = future.result()
                before = len(output)
                add_market(output, "بیت‌پین", symbol, book, base, quote)
                if len(output) > before:
                    record_fetch_diagnostic("بیت‌پین", success=True)
                else:
                    record_fetch_diagnostic("بیت‌پین", error="فرمت دفتر سفارش نامعتبر یا بازار پشتیبانی‌نشده")
            except Exception as exc:
                record_fetch_diagnostic("بیت‌پین", error=exc)

    return output


def fetch_tabdeal():
    output = {}
    FETCH_DIAGNOSTICS["تبدیل"] = {"ok": 0, "failed": 0, "errors": []}
    info = get_json("https://api1.tabdeal.org/r/api/v1/exchangeInfo")

    if isinstance(info, dict):
        info = info.get("data", info)

    # Tabdeal spot exchangeInfo has been documented/observed as either
    # {"symbols": [...]} or a direct list of market records.
    if isinstance(info, list):
        symbols = info
    elif isinstance(info, dict):
        symbols = info.get("symbols", [])
    else:
        symbols = []
    if not isinstance(symbols, list):
        return output

    jobs = []
    for item in symbols:
        if not isinstance(item, dict):
            continue

        symbol = item.get("symbol") or item.get("tabdealSymbol")
        base = item.get("baseAsset")
        quote = item.get("quoteAsset")

        if symbol:
            base, quote = split_symbol(symbol, base, quote)
            if base and normalize_quote(quote):
                jobs.append((symbol, base, quote))

    def load(item):
        symbol, base, quote = item
        param = "tabdealSymbol" if "_" in symbol else "symbol"
        book = get_json(
            "https://api1.tabdeal.org/r/api/v1/depth",
            params={param: symbol, "limit": 100}
        )
        return symbol, base, quote, book

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(load, x) for x in jobs]
        for future in as_completed(futures):
            try:
                symbol, base, quote, book = future.result()
                before = len(output)
                add_market(output, "تبدیل", symbol, book, base, quote)
                if len(output) > before:
                    record_fetch_diagnostic("تبدیل", success=True)
                else:
                    record_fetch_diagnostic("تبدیل", error="فرمت دفتر سفارش نامعتبر یا بازار پشتیبانی‌نشده")
            except Exception as exc:
                record_fetch_diagnostic("تبدیل", error=exc)

    return output


def fetch_exir():
    output = {}
    data = get_json("https://api.exir.io/v2/orderbooks")

    if isinstance(data, dict):
        for symbol, book in data.items():
            add_market(output, "اکسیر", symbol, book)

    return output



def fetch_ompfinex():
    # The public endpoint currently documented in community integrations exposes
    # BTC/IRR. Keep this adapter deliberately narrow rather than guessing market IDs.
    output = {}
    payload = get_json("https://api.ompfinex.com/v1/orderbook")
    data = payload.get("data", {}) if isinstance(payload, dict) else {}
    if isinstance(data, dict):
        book = data.get("BTCIRR")
        if book:
            add_market(output, "او ام پی فینکس", "BTCIRR", book, "BTC", "IRR", rial_scale=True)
    return output


FETCHERS = {
    "نوبیتکس": fetch_nobitex,
    "والکس": fetch_wallex,
    "بیت‌پین": fetch_bitpin,
    "تبدیل": fetch_tabdeal,
    "اکسیر": fetch_exir,
    "او ام پی فینکس": fetch_ompfinex,
}


def fetch_all():
    books = {}
    status_by_name = {}

    def run_exchange(item):
        name, func = item
        FETCH_DIAGNOSTICS.pop(name, None)
        try:
            result = func()
            samples = sorted({f"{asset}/{quote}" for _, asset, quote in result})[:8]
            diag = FETCH_DIAGNOSTICS.get(name, {})
            detail = ""
            if diag.get("failed"):
                detail = f" | دریافت موفق {diag.get('ok', 0)} / ناموفق {diag['failed']}"
                if diag.get("errors"):
                    detail += " | " + " ؛ ".join(diag["errors"][:2])
            status = {
                "صرافی": name,
                "بازار معتبر": len(result),
                "نمونه نمادها": "، ".join(samples) if samples else "—",
                "وضعیت": ("موفق" if result else "بدون دفتر سفارش معتبر") + detail
            }
            return name, result, status
        except Exception as e:
            status = {
                "صرافی": name,
                "بازار معتبر": 0,
                "نمونه نمادها": "—",
                "وضعیت": f"خطا: {str(e)[:220]}"
            }
            return name, {}, status

    # Fetch exchanges concurrently so cross-exchange snapshots are closer
    # in time; each market still carries its own local receipt/source times.
    with ThreadPoolExecutor(max_workers=len(FETCHERS)) as pool:
        futures = [pool.submit(run_exchange, item) for item in FETCHERS.items()]
        for future in as_completed(futures):
            name, result, status = future.result()
            books.update(result)
            status_by_name[name] = status

    statuses = [status_by_name[name] for name in FETCHERS]
    return books, statuses


def market_coverage(books):
    by_exchange, assets_by_quote, exchange_count_by_asset = {}, {}, {}
    for exchange, asset, quote in books:
        by_exchange.setdefault(exchange, set()).add((asset, quote))
        assets_by_quote.setdefault(quote, set()).add(asset)
        exchange_count_by_asset.setdefault(quote, {}).setdefault(asset, set()).add(exchange)

    # Count only assets with a valid order book on at least two exchanges;
    # these are the assets the route scanner can actually compare.
    shared_by_quote = {
        quote: {
            asset for asset, exchanges in asset_map.items()
            if len(exchanges) >= 2
        }
        for quote, asset_map in exchange_count_by_asset.items()
    }
    return by_exchange, assets_by_quote, shared_by_quote


def buy_with_budget(asks, budget):
    remaining = float(budget)
    acquired = 0.0
    spent = 0.0

    for price, quantity in asks:
        use = min(remaining, price * quantity)
        if use <= 0:
            continue

        acquired += use / price
        spent += use
        remaining -= use

        if remaining <= max(1e-8, budget * 1e-10):
            return acquired, spent

    return None


def sell_full(bids, quantity):
    remaining = float(quantity)
    proceeds = 0.0

    for price, available in bids:
        use = min(remaining, available)
        proceeds += use * price
        remaining -= use

        if remaining <= max(1e-8, quantity * 1e-10):
            return proceeds

    return None


def calculate_route(origin_book, destination_book, capital,
                    buy_fee, sell_fee):
    bought = buy_with_budget(origin_book["asks"], capital)
    if not bought:
        return None

    gross_asset, spent = bought
    asset = gross_asset * (1 - buy_fee / 100)

    if asset <= 0:
        return None

    gross_sell = sell_full(destination_book["bids"], asset)
    if gross_sell is None:
        return None

    net_sell = gross_sell * (1 - sell_fee / 100)
    profit = net_sell - spent

    return {
        "spent": spent,
        "asset": asset,
        "net_sell": net_sell,
        "profit": profit,
        "profit_pct": profit / spent * 100 if spent else 0
    }


MAX_BOOK_AGE_SECONDS = 20
MAX_SNAPSHOT_SKEW_SECONDS = 8
MAX_CROSS_EXCHANGE_MID_DEVIATION_PCT = 15


def book_is_usable(book, now=None):
    now = time.time() if now is None else now
    bids, asks = book.get("bids", []), book.get("asks", [])
    if not bids or not asks:
        return False
    if bids[0][0] <= 0 or asks[0][0] <= 0 or bids[0][0] >= asks[0][0]:
        return False
    received = book.get("received_at", now)
    if now - received > MAX_BOOK_AGE_SECONDS or received - now > 2:
        return False
    source_ts = book.get("source_timestamp")
    if source_ts is not None and (now - source_ts > MAX_BOOK_AGE_SECONDS or source_ts - now > 5):
        return False
    return True


def snapshots_are_comparable(book_a, book_b):
    now = time.time()
    if not book_is_usable(book_a, now) or not book_is_usable(book_b, now):
        return False
    received_a = book_a.get("received_at", now)
    received_b = book_b.get("received_at", now)
    if abs(received_a - received_b) > MAX_SNAPSHOT_SKEW_SECONDS:
        return False
    source_a = book_a.get("source_timestamp")
    source_b = book_b.get("source_timestamp")
    if source_a is not None and source_b is not None:
        if abs(source_a - source_b) > MAX_SNAPSHOT_SKEW_SECONDS:
            return False
    mid_a = (book_a["bids"][0][0] + book_a["asks"][0][0]) / 2
    mid_b = (book_b["bids"][0][0] + book_b["asks"][0][0]) / 2
    if min(mid_a, mid_b) <= 0:
        return False
    deviation_pct = (max(mid_a, mid_b) / min(mid_a, mid_b) - 1) * 100
    # A large discrepancy is more likely a quote-unit/parser/data issue than
    # an executable arbitrage. Fail closed instead of displaying it as profit.
    return deviation_pct <= MAX_CROSS_EXCHANGE_MID_DEVIATION_PCT


# Exir's public orderbook denomination is not sufficiently verified against
# OMPFinex's BTCIRR response in this adapter. Suppress this pair until both
# exchange quote units are independently confirmed from live API metadata.
UNVERIFIED_EXCHANGE_PAIRS = {
    frozenset(("اکسیر", "او ام پی فینکس")),
}


def scan_quote(books, quote, capital, buy_fees, sell_fees):
    results = []
    if capital <= 0:
        return results

    assets = sorted({asset for _, asset, q in books if q == quote})

    def build_row(asset, origin, destination, result, snapshot_age):
        profit = result["profit"]
        return {
            "ارز": asset,
            "واحد سرمایه": quote,
            "مبدأ خرید": origin,
            "مقصد فروش": destination,
            "شبکه انتقال": "نیاز به بررسی",
            "کارمزد برداشت": "نامشخص",
            "وضعیت انتقال": "نیاز به بررسی",
            "سرمایه مصرفی": round(result["spent"], 6),
            "مقدار خرید پس از کارمزد": round(result["asset"], 8),
            "مبلغ فروش پس از کارمزد": round(result["net_sell"], 6),
            "سود برآوردی قبل از انتقال": round(profit, 6),
            "درصد سود قبل از انتقال": round(result["profit_pct"], 4),
            "اختلاف زمانی دریافت داده (ثانیه)": round(snapshot_age, 3),
            "وضعیت فرصت": "سربه‌سر" if abs(profit) < 0.000001 else "سود مثبت",
            "حداقل سرمایه واقعی": "نامشخص",
            "توضیح": "کارمزد انتقال و حداقل سفارش تأیید نشده"
        }

    # Evaluate both directions as one pair. If both appear profitable at
    # once, suppress both: this indicates crossed books, bad units or stale
    # /inconsistent data rather than a trustworthy arbitrage signal.
    for asset in assets:
        venues = [name for name in EXCHANGES if (name, asset, quote) in books]
        for i, exchange_a in enumerate(venues):
            for exchange_b in venues[i + 1:]:
                if frozenset((exchange_a, exchange_b)) in UNVERIFIED_EXCHANGE_PAIRS:
                    continue
                book_a = books[(exchange_a, asset, quote)]
                book_b = books[(exchange_b, asset, quote)]
                if not snapshots_are_comparable(book_a, book_b):
                    continue

                route_ab = calculate_route(
                    book_a, book_b, capital,
                    buy_fees.get(exchange_a, 0), sell_fees.get(exchange_b, 0)
                )
                route_ba = calculate_route(
                    book_b, book_a, capital,
                    buy_fees.get(exchange_b, 0), sell_fees.get(exchange_a, 0)
                )

                positive_ab = route_ab is not None and route_ab["profit"] >= 0
                positive_ba = route_ba is not None and route_ba["profit"] >= 0
                if positive_ab and positive_ba:
                    continue

                age_skew = abs(
                    book_a.get("received_at", time.time()) -
                    book_b.get("received_at", time.time())
                )
                if positive_ab:
                    results.append(build_row(asset, exchange_a, exchange_b, route_ab, age_skew))
                if positive_ba:
                    results.append(build_row(asset, exchange_b, exchange_a, route_ba, age_skew))

    return sorted(
        results,
        key=lambda x: x["سود برآوردی قبل از انتقال"],
        reverse=True
    )


# ---------------- رابط کاربری ----------------

st.title("اسکنر آربیتراژ انتقالی")
st.caption(f"اسکن بازار عمومی شش صرافی؛ بدون معامله یا انتقال خودکار | نسخه: {APP_BUILD_ID} | نوبیتکس: {NOBITEX_ORDERBOOK_URL}")

st.warning(
    "سودهای این نسخه قبل از کسر کارمزد برداشت و انتقال هستند. "
    "تمام مسیرها نیاز به بررسی شبکه و کارمزد دارند. "
    "مسیر اکسیر ↔ اوام‌پی تا تأیید مستقل واحد قیمت‌ها غیرفعال است. "
    "این خروجی تأیید سود خالص یا تضمین معامله نیست."
)

c1, c2 = st.columns(2)

with c1:
    capital_irt = st.number_input(
        "سرمایه تومانی (IRT)",
        min_value=0.0,
        value=50_000_000.0,
        step=1_000_000.0
    )

with c2:
    capital_usdt = st.number_input(
        "سرمایه تتری (USDT)",
        min_value=0.0,
        value=200.0,
        step=10.0
    )

st.subheader("کارمزد معاملات")

fee_default = pd.DataFrame({
    "صرافی": EXCHANGES,
    "کارمزد خرید (%)": [0.2] * len(EXCHANGES),
    "کارمزد فروش (%)": [0.2] * len(EXCHANGES)
})

fee_table = st.data_editor(
    fee_default,
    use_container_width=True,
    hide_index=True,
    disabled=["صرافی"],
    key="fee_editor"
)

buy_fees = {
    row["صرافی"]: float(row["کارمزد خرید (%)"])
    for _, row in fee_table.iterrows()
}

sell_fees = {
    row["صرافی"]: float(row["کارمزد فروش (%)"])
    for _, row in fee_table.iterrows()
}

st.info(
    "همه مسیرهای دارای بازار مشترک نمایش داده می‌شوند. "
    "شبکه و کارمزد برداشت در این نسخه خودکار تأیید نشده‌اند "
    "و برای همه مسیرها نیاز به بررسی دارند."
)

if st.button("اسکن بازارها", type="primary", use_container_width=True):
    with st.spinner("در حال دریافت فهرست بازارها و دفتر سفارش صرافی‌ها..."):
        books, statuses = fetch_all()

    st.subheader("وضعیت دریافت اطلاعات صرافی‌ها")
    st.dataframe(
        pd.DataFrame(statuses),
        use_container_width=True,
        hide_index=True
    )
    # st.code renders a copy button, unlike dataframe cells on some mobile clients.
    st.subheader("گزارش قابل کپی وضعیت صرافی‌ها")
    status_text = pd.DataFrame(statuses).to_string(index=False)
    st.code(status_text, language=None)

    # Keep a compact diagnostics text block beside the downloadable JSON.
    diagnostic_lines = []
    for name in EXCHANGES:
        diag = FETCH_DIAGNOSTICS.get(name, {})
        errs = " ؛ ".join(diag.get("errors", [])[:3]) or "—"
        diagnostic_lines.append(
            f"{name} | دریافت موفق: {diag.get('ok', 0)}"
            f" | ناموفق: {diag.get('failed', 0)} | خطا: {errs}"
        )
    st.subheader("جزئیات خطاها (قابل کپی)")
    st.code("\\n".join(diagnostic_lines), language=None)

    # Downloadable runtime report lets support inspect the exact Streamlit
    # environment failures without asking users to transcribe error messages.
    diagnostic_report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "runtime": {
            "python": __import__("sys").version.split()[0],
            "requests": requests.__version__,
            "pandas": pd.__version__,
        },
        "exchange_statuses": statuses,
        "fetch_diagnostics": FETCH_DIAGNOSTICS,
        "valid_orderbooks_total": len(books),
    }
    st.download_button(
        "دانلود گزارش فنی برای بررسی مشکل",
        data=json.dumps(diagnostic_report, ensure_ascii=False, indent=2),
        file_name="transfer-arbitrage-diagnostics.json",
        mime="application/json",
        use_container_width=True,
        help="فقط وضعیت اتصال و تعداد بازارها؛ هیچ رمز یا اطلاعات حسابی در گزارش نیست.",
    )

    by_exchange, assets_by_quote, shared_by_quote = market_coverage(books)
    st.metric("کل دفترهای سفارش معتبر", len(books))
    coverage_rows = [
        {"صرافی": name, "بازارهای معتبر": len(by_exchange.get(name, set()))}
        for name in EXCHANGES
    ]
    coverage_df = pd.DataFrame(coverage_rows)
    st.dataframe(coverage_df, use_container_width=True, hide_index=True)
    st.subheader("جدول تعداد بازارها (قابل کپی)")
    st.code(coverage_df.to_string(index=False), language=None)
    st.write(
        "تعداد رمزارزهای یکتای دارای دفتر سفارش:",
        f"تومانی: {len(assets_by_quote.get('IRT', set()))} | "
        f"تتری: {len(assets_by_quote.get('USDT', set()))}"
    )
    st.write(
        "رمزارزهای مشترک بین حداقل دو صرافی (قابل مقایسه برای آربیتراژ):",
        f"تومانی: {len(shared_by_quote.get('IRT', set()))} | "
        f"تتری: {len(shared_by_quote.get('USDT', set()))}"
    )
    st.write(
        "نمادهای مشترک تومانی:",
        "، ".join(sorted(shared_by_quote.get("IRT", set()))) or "هیچ‌کدام"
    )
    st.write(
        "نمادهای مشترک تتری:",
        "، ".join(sorted(shared_by_quote.get("USDT", set()))) or "هیچ‌کدام"
    )
    st.caption("فقط بازارهایی شمرده می‌شوند که دفتر سفارش معتبر و قابل‌خواندن داشته باشند.")

    if not books:
        st.error("هیچ دفتر سفارش معتبری دریافت نشد.")
        st.stop()

    st.subheader("فرصت‌های تومانی (IRT)")
    irt_results = scan_quote(
        books, "IRT", capital_irt, buy_fees, sell_fees
    )

    if irt_results:
        irt_df = pd.DataFrame(irt_results)
        st.dataframe(irt_df, use_container_width=True, hide_index=True)
        st.subheader("متن قابل کپی فرصت‌های تومانی")
        st.code(irt_df.to_string(index=False), language=None)
    else:
        st.info("فرصت تومانی با سود برآوردی صفر یا مثبت پیدا نشد.")

    st.subheader("فرصت‌های تتری (USDT)")
    usdt_results = scan_quote(
        books, "USDT", capital_usdt, buy_fees, sell_fees
    )

    if usdt_results:
        usdt_df = pd.DataFrame(usdt_results)
        st.dataframe(usdt_df, use_container_width=True, hide_index=True)
        st.subheader("متن قابل کپی فرصت‌های تتری")
        st.code(usdt_df.to_string(index=False), language=None)
    else:
        st.info("فرصت تتری با سود برآوردی صفر یا مثبت پیدا نشد.")

    st.warning(
        "توجه: فرصت‌های نمایش‌داده‌شده فقط بر اساس دفتر سفارش و "
        "کارمزد معاملات محاسبه شده‌اند. چون شبکه، کارمزد برداشت، "
        "حداقل سفارش و وضعیت واریز/برداشت تأیید نشده‌اند، "
        "سود خالص واقعی و حداقل سرمایه واقعی مشخص نیست. "
        "پیش از هر معامله باید این موارد بررسی شوند."
    )
