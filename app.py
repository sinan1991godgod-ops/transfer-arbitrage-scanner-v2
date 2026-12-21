
import time
import requests
import pandas as pd
import streamlit as st
from concurrent.futures import ThreadPoolExecutor, as_completed

st.set_page_config(page_title="Transfer Arbitrage Scanner", layout="wide")

HEADERS = {"User-Agent": "Mozilla/5.0"}
TIMEOUT = 15
EXCHANGES = ["نوبیتکس", "والکس", "بیت‌پین", "تبدیل", "اکسیر", "رمزینکس", "او ام پی فینکس", "بیت ۲۴"]


def get_json(url, params=None):
    r = requests.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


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
        b = normalize_levels(bids)
        a = normalize_levels(asks)

        if b and a:
            return {
                "bids": sorted(b, reverse=True),
                "asks": sorted(a),
                "fetched_at": time.time()
            }

    for key in ("data", "result", "orders", "orderbook"):
        child = data.get(key)
        if isinstance(child, dict):
            found = find_book(child, depth + 1)
            if found:
                return found

    return None


def split_symbol(symbol, base=None, quote=None):
    if base and quote:
        return str(base).upper(), str(quote).upper()

    s = str(symbol).upper()
    for sep in ("/", "-", "_"):
        s = s.replace(sep, "")

    for q in ("USDT", "IRT", "TMN", "RLS", "IRR"):
        if s.endswith(q) and len(s) > len(q):
            return s[:-len(q)], q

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

    base, quote = split_symbol(symbol, base, quote)
    quote = normalize_quote(quote)

    if not base or not quote:
        return

    scale = 10 if rial_scale and quote == "IRT" else 1

    book["bids"] = [(p / scale, q) for p, q in book["bids"]]
    book["asks"] = [(p / scale, q) for p, q in book["asks"]]

    output[(exchange, base, quote)] = book


def fetch_nobitex():
    output = {}
    data = get_json("https://apiv2.nobitex.ir/v3/orderbook/all")

    if isinstance(data, dict):
        container = data.get("orders", data.get("result", data))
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
        container = data.get("result", data.get("data", data))
        if isinstance(container, dict):
            for symbol, book in container.items():
                add_market(output, "والکس", symbol, book)
    return output


def fetch_bitpin():
    output = {}
    markets = get_json(
        "https://api.bitpin.org/api/v1/mkt/markets/",
        params={"page_size": 100}
    )

    if isinstance(markets, dict):
        rows = list(markets.get("results", []))
        next_url = markets.get("next")
        if not rows and isinstance(markets.get("data"), list):
            rows = list(markets["data"])
        while next_url:
            page = get_json(next_url)
            rows.extend(page.get("results", page.get("data", [])))
            next_url = page.get("next")
        markets = rows
    if not isinstance(markets, list):
        return output

    jobs = []
    for m in markets:
        if not isinstance(m, dict):
            continue

        symbol = m.get("symbol") or m.get("code") or m.get("market")
        base = m.get("base_currency", m.get("baseAsset"))
        quote = m.get("quote_currency", m.get("quoteAsset"))

        if symbol:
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
                add_market(output, "بیت‌پین", symbol, book, base, quote)
            except Exception:
                pass

    return output


def fetch_tabdeal():
    output = {}
    info = get_json("https://api1.tabdeal.org/r/api/v1/exchangeInfo")

    if isinstance(info, dict):
        info = info.get("data", info)

    symbols = info.get("symbols", []) if isinstance(info, dict) else []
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
                add_market(output, "تبدیل", symbol, book, base, quote)
            except Exception:
                pass

    return output


def fetch_exir():
    output = {}
    data = get_json("https://api.exir.io/v2/orderbooks")

    if isinstance(data, dict):
        for symbol, book in data.items():
            add_market(output, "اکسیر", symbol, book)

    return output



def fetch_ramzinex():
    output = {}
    payload = get_json("https://api.ramzinex.ir/exchange/api/v1.0/exchange/pairs")
    pairs = payload.get("data", []) if isinstance(payload, dict) else []
    jobs = []
    for pair in pairs:
        if not isinstance(pair, dict) or pair.get("is_delist"):
            continue
        base = str((pair.get("base_currency_symbol") or {}).get("en", "")).split()[0].upper()
        qraw = str((pair.get("quote_currency_symbol") or {}).get("en", "")).upper()
        quote = "IRT" if qraw in ("IRR", "RIAL", "IRT") else qraw
        if base and quote in ("IRT", "USDT") and pair.get("pair_id"):
            jobs.append((base, quote, pair["pair_id"]))
    def load(item):
        base, quote, pair_id = item
        raw = get_json(f"https://publicapi.ramzinex.ir/exchange/api/v1.0/exchange/orderbooks/{pair_id}/buys_sells")
        data = raw.get("data", {})
        return base, quote, {"bids": data.get("buys", []), "asks": data.get("sells", [])}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for future in as_completed([pool.submit(load, x) for x in jobs]):
            try:
                base, quote, book = future.result()
                add_market(output, "رمزینکس", base + quote, book, base, quote, rial_scale=True)
            except Exception:
                continue
    return output


def fetch_ompfinex():
    output = {}
    payload = get_json("https://api.ompfinex.com/v2/market")
    markets = payload.get("data", []) if isinstance(payload, dict) else []
    jobs = []
    for market in markets:
        if not isinstance(market, dict) or market.get("status") != "LISTED":
            continue
        base = str(market.get("baseCurrencyId", "")).upper()
        qraw = str(market.get("quoteCurrencyId", "")).upper()
        quote = "IRT" if qraw in ("IRR", "IRT", "RIAL") else qraw
        if base and quote in ("IRT", "USDT") and market.get("id"):
            jobs.append((base, quote, market["id"]))
    def load(item):
        base, quote, market_id = item
        raw = get_json(f"https://api.ompfinex.com/v1/market/{market_id}/depth")
        return base, quote, raw.get("data", raw)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for future in as_completed([pool.submit(load, x) for x in jobs]):
            try:
                base, quote, book = future.result()
                add_market(output, "او ام پی فینکس", base + quote, book, base, quote, rial_scale=True)
            except Exception:
                continue
    return output


def fetch_bit24():
    output = {}
    url = "https://pro.bit24.cash/api/v3/markets"
    first = get_json(url, params={"per_page": 100, "page": 1})
    data = first.get("data", {}) if isinstance(first, dict) else {}
    pages = [data.get("results", [])]
    last_page = int(data.get("last_page", 1) or 1)
    for page_no in range(2, last_page + 1):
        page = get_json(url, params={"per_page": 100, "page": page_no})
        pages.append((page.get("data", {}) or {}).get("results", []))
    jobs = []
    for rows in pages:
        for market in rows:
            if not isinstance(market, dict):
                continue
            base = str((market.get("base_coin") or {}).get("symbol", "")).upper()
            quote = str((market.get("quote_coin") or {}).get("symbol", "")).upper()
            if base and quote in ("IRT", "USDT"):
                jobs.append((base, quote))
    def load(item):
        base, quote = item
        raw = get_json(f"https://pro.bit24.cash/api/v3/markets/{base}-{quote}/order-books")
        data = raw.get("data", raw)
        return base, quote, {"bids": data.get("buy_orders", []), "asks": data.get("sell_orders", [])}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for future in as_completed([pool.submit(load, x) for x in jobs]):
            try:
                base, quote, book = future.result()
                add_market(output, "بیت ۲۴", base + quote, book, base, quote)
            except Exception:
                continue
    return output


FETCHERS = {
    "نوبیتکس": fetch_nobitex,
    "والکس": fetch_wallex,
    "بیت‌پین": fetch_bitpin,
    "تبدیل": fetch_tabdeal,
    "اکسیر": fetch_exir,
    "رمزینکس": fetch_ramzinex,
    "او ام پی فینکس": fetch_ompfinex,
    "بیت ۲۴": fetch_bit24,
}


def fetch_all():
    books = {}
    statuses = []

    for name, func in FETCHERS.items():
        try:
            result = func()
            books.update(result)
            statuses.append({
                "صرافی": name,
                "بازار معتبر": len(result),
                "وضعیت": "موفق" if result else "بدون دفتر سفارش معتبر"
            })
        except Exception as e:
            statuses.append({
                "صرافی": name,
                "بازار معتبر": 0,
                "وضعیت": "خطا: " + str(e)[:100]
            })

    return books, statuses


def market_coverage(books):
    by_exchange, assets_by_quote = {}, {}
    for exchange, asset, quote in books:
        by_exchange.setdefault(exchange, set()).add((asset, quote))
        assets_by_quote.setdefault(quote, set()).add(asset)
    return by_exchange, assets_by_quote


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


def scan_quote(books, quote, capital, buy_fees, sell_fees):
    results = []

    if capital <= 0:
        return results

    assets = sorted({
        asset for _, asset, q in books if q == quote
    })

    for asset in assets:
        for origin in EXCHANGES:
            source_key = (origin, asset, quote)
            if source_key not in books:
                continue

            for destination in EXCHANGES:
                if destination == origin:
                    continue

                target_key = (destination, asset, quote)
                if target_key not in books:
                    continue

                source = books[source_key]
                target = books[target_key]

                buy_fee = buy_fees.get(origin, 0)
                sell_fee = sell_fees.get(destination, 0)

                result = calculate_route(
                    source, target, capital, buy_fee, sell_fee
                )

                if not result:
                    continue

                # فقط فرصت‌های با سود برآوردی صفر یا مثبت
                if result["profit"] < 0:
                    continue

                profit = result["profit"]
                status = "سربه‌سر" if abs(profit) < 0.000001 else "سود مثبت"

                results.append({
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
                    "وضعیت فرصت": status,
                    "حداقل سرمایه واقعی": "نامشخص",
                    "توضیح": "کارمزد انتقال و حداقل سفارش تأیید نشده"
                })

    return sorted(
        results,
        key=lambda x: x["سود برآوردی قبل از انتقال"],
        reverse=True
    )


# ---------------- رابط کاربری ----------------

st.title("اسکنر آربیتراژ انتقالی")
st.caption("اسکن بازار عمومی هشت صرافی؛ بدون معامله یا انتقال خودکار")

st.warning(
    "سودهای این نسخه قبل از کسر کارمزد برداشت و انتقال هستند. "
    "تمام مسیرها نیاز به بررسی شبکه و کارمزد دارند. "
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

    by_exchange, assets_by_quote = market_coverage(books)
    st.metric("کل دفترهای سفارش معتبر", len(books))
    coverage_rows = [
        {"صرافی": name, "بازارهای معتبر": len(by_exchange.get(name, set()))}
        for name in EXCHANGES
    ]
    st.dataframe(pd.DataFrame(coverage_rows), use_container_width=True, hide_index=True)
    st.write(
        "تعداد رمزارزهای یکتای دارای دفتر سفارش:",
        f"تومانی: {len(assets_by_quote.get('IRT', set()))} | "
        f"تتری: {len(assets_by_quote.get('USDT', set()))}"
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
        st.dataframe(
            pd.DataFrame(irt_results),
            use_container_width=True,
            hide_index=True
        )
    else:
        st.info("فرصت تومانی با سود برآوردی صفر یا مثبت پیدا نشد.")

    st.subheader("فرصت‌های تتری (USDT)")
    usdt_results = scan_quote(
        books, "USDT", capital_usdt, buy_fees, sell_fees
    )

    if usdt_results:
        st.dataframe(
            pd.DataFrame(usdt_results),
            use_container_width=True,
            hide_index=True
        )
    else:
        st.info("فرصت تتری با سود برآوردی صفر یا مثبت پیدا نشد.")

    st.warning(
        "توجه: فرصت‌های نمایش‌داده‌شده فقط بر اساس دفتر سفارش و "
        "کارمزد معاملات محاسبه شده‌اند. چون شبکه، کارمزد برداشت، "
        "حداقل سفارش و وضعیت واریز/برداشت تأیید نشده‌اند، "
        "سود خالص واقعی و حداقل سرمایه واقعی مشخص نیست. "
        "پیش از هر معامله باید این موارد بررسی شوند."
    )
