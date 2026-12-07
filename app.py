
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
import pandas as pd
import streamlit as st


# ==================================================
# تنظیمات برنامه
# ==================================================

st.set_page_config(
    page_title="اسکنر آربیتراژ انتقالی",
    page_icon="🔎",
    layout="wide"
)

HEADERS = {"User-Agent": "Mozilla/5.0"}
TIMEOUT = 15

EXCHANGES = [
    "نوبیتکس",
    "والکس",
    "بیت‌پین",
    "تبدیل",
    "اکسیر"
]


# ==================================================
# دریافت اطلاعات عمومی
# ==================================================

def get_json(url, params=None):
    response = requests.get(
        url,
        params=params,
        headers=HEADERS,
        timeout=TIMEOUT
    )
    response.raise_for_status()
    return response.json()


def normalize_levels(levels):
    result = []

    if not isinstance(levels, list):
        return result

    for item in levels:
        try:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                price = float(item[0])
                quantity = float(item[1])

            elif isinstance(item, dict):
                price = float(
                    item.get("price", item.get("rate", 0))
                )
                quantity = float(
                    item.get(
                        "amount",
                        item.get("quantity", item.get("volume", 0))
                    )
                )
            else:
                continue

            if price > 0 and quantity > 0:
                result.append((price, quantity))

        except (ValueError, TypeError):
            continue

    return result


def find_book(data, depth=0):
    if depth > 6 or not isinstance(data, dict):
        return None

    bids = next(
        (
            data[k] for k in
            ("bids", "bid", "buy", "buy_orders")
            if k in data
        ),
        None
    )

    asks = next(
        (
            data[k] for k in
            ("asks", "ask", "sell", "sell_orders")
            if k in data
        ),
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

    symbol = str(symbol).upper()

    for separator in ("/", "-", "_"):
        symbol = symbol.replace(separator, "")

    for q in ("USDT", "IRT", "TMN", "RLS", "IRR"):
        if symbol.endswith(q) and len(symbol) > len(q):
            return symbol[:-len(q)], q

    return None, None


def normalize_quote(quote):
    quote = str(quote).upper()

    if quote in ("IRT", "TMN", "RLS", "IRR"):
        return "IRT"

    if quote == "USDT":
        return "USDT"

    return None


def add_market(
    output,
    exchange,
    symbol,
    raw,
    base=None,
    quote=None,
    rial_scale=False
):
    book = find_book(raw)

    if not book:
        return

    base, quote = split_symbol(symbol, base, quote)
    quote = normalize_quote(quote)

    if not base or not quote:
        return

    scale = 10 if rial_scale and quote == "IRT" else 1

    book["bids"] = [
        (p / scale, q) for p, q in book["bids"]
    ]

    book["asks"] = [
        (p / scale, q) for p, q in book["asks"]
    ]

    output[(exchange, base, quote)] = book


# ==================================================
# نوبیتکس
# ==================================================

def fetch_nobitex():
    output = {}

    data = get_json(
        "https://apiv2.nobitex.ir/v3/orderbook/all"
    )

    if isinstance(data, dict):
        container = data.get(
            "orders",
            data.get("result", data)
        )

        if isinstance(container, dict):
            for symbol, book in container.items():
                add_market(
                    output,
                    "نوبیتکس",
                    symbol,
                    book,
                    rial_scale=True
                )

    return output


# ==================================================
# والکس
# ==================================================

def fetch_wallex():
    output = {}

    data = get_json(
        "https://api.wallex.ir/v2/depth/all"
    )

    if isinstance(data, dict):
        container = data.get(
            "result",
            data.get("data", data)
        )

        if isinstance(container, dict):
            for symbol, book in container.items():
                add_market(
                    output,
                    "والکس",
                    symbol,
                    book
                )

    return output


# ==================================================
# بیت پین
# ==================================================

def fetch_bitpin():
    output = {}

    markets = get_json(
        "https://api.bitpin.org/api/v1/mkt/markets/"
    )

    if isinstance(markets, dict):
        markets = markets.get(
            "results",
            markets.get("data", [])
        )

    if not isinstance(markets, list):
        return output

    jobs = []

    for market in markets[:100]:
        if not isinstance(market, dict):
            continue

        symbol = (
            market.get("symbol")
            or market.get("code")
            or market.get("market")
        )

        base = market.get(
            "base_currency",
            market.get("baseAsset")
        )

        quote = market.get(
            "quote_currency",
            market.get("quoteAsset")
        )

        if symbol:
            jobs.append((symbol, base, quote))

    def load(item):
        symbol, base, quote = item

        url = (
            "https://api.bitpin.org/api/v1/mth/orderbook/"
            + str(symbol)
            + "/"
        )

        return symbol, base, quote, get_json(url)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(load, item)
            for item in jobs
        ]

        for future in as_completed(futures):
            try:
                symbol, base, quote, book = future.result()

                add_market(
                    output,
                    "بیت‌پین",
                    symbol,
                    book,
                    base,
                    quote
                )

            except Exception:
                continue

    return output


# ==================================================
# تبدیل
# ==================================================

def fetch_tabdeal():
    output = {}

    info = get_json(
        "https://api1.tabdeal.org/r/api/v1/exchangeInfo"
    )

    if isinstance(info, dict):
        info = info.get("data", info)

    symbols = (
        info.get("symbols", [])
        if isinstance(info, dict)
        else []
    )

    if not isinstance(symbols, list):
        return output

    jobs = []

    for item in symbols[:100]:
        if not isinstance(item, dict):
            continue

        symbol = (
            item.get("symbol")
            or item.get("tabdealSymbol")
        )

        base = item.get("baseAsset")
        quote = item.get("quoteAsset")

        if symbol:
            jobs.append((symbol, base, quote))

    def load(item):
        symbol, base, quote = item

        param = (
            "tabdealSymbol"
            if "_" in str(symbol)
            else "symbol"
        )

        book = get_json(
            "https://api1.tabdeal.org/r/api/v1/depth",
            params={
                param: symbol,
                "limit": 100
            }
        )

        return symbol, base, quote, book

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(load, item)
            for item in jobs
        ]

        for future in as_completed(futures):
            try:
                symbol, base, quote, book = future.result()

                add_market(
                    output,
                    "تبدیل",
                    symbol,
                    book,
                    base,
                    quote
                )

            except Exception:
                continue

    return output


# ==================================================
# اکسیر
# ==================================================

def fetch_exir():
    output = {}

    data = get_json(
        "https://api.exir.io/v2/orderbooks"
    )

    if isinstance(data, dict):
        for symbol, book in data.items():
            add_market(
                output,
                "اکسیر",
                symbol,
                book
            )

    return output


FETCHERS = {
    "نوبیتکس": fetch_nobitex,
    "والکس": fetch_wallex,
    "بیت‌پین": fetch_bitpin,
    "تبدیل": fetch_tabdeal,
    "اکسیر": fetch_exir
}


# ==================================================
# دریافت همه دفتر سفارش‌ها
# ==================================================

def fetch_all():
    books = {}
    statuses = []

    for name, function in FETCHERS.items():
        try:
            result = function()
            books.update(result)

            statuses.append({
                "صرافی": name,
                "دفتر سفارش معتبر": len(result),
                "وضعیت": (
                    "موفق"
                    if result
                    else "بدون دفتر سفارش معتبر"
                )
            })

        except Exception as error:
            statuses.append({
                "صرافی": name,
                "دفتر سفارش معتبر": 0,
                "وضعیت": "خطا: " + str(error)[:100]
            })

    return books, statuses


# ==================================================
# شبیه سازی خرید
# ==================================================

def buy_with_budget(asks, budget):
    remaining = float(budget)
    acquired = 0.0
    spent = 0.0

    for price, quantity in asks:
        usable = min(
            remaining,
            price * quantity
        )

        if usable <= 0:
            continue

        acquired += usable / price
        spent += usable
        remaining -= usable

        if remaining <= max(1e-8, budget * 1e-10):
            return acquired, spent

    return None


# ==================================================
# شبیه سازی فروش
# ==================================================

def sell_full(bids, quantity):
    remaining = float(quantity)
    proceeds = 0.0

    for price, available in bids:
        usable = min(remaining, available)

        proceeds += usable * price
        remaining -= usable

        if remaining <= max(1e-8, quantity * 1e-10):
            return proceeds

    return None


# ==================================================
# محاسبه سود اولیه
# ==================================================

def calculate_route(
    origin_book,
    destination_book,
    capital,
    buy_fee,
    sell_fee
):
    bought = buy_with_budget(
        origin_book["asks"],
        capital
    )

    if not bought:
        return None

    gross_asset, spent = bought

    asset = gross_asset * (
        1 - buy_fee / 100
    )

    if asset <= 0:
        return None

    gross_sell = sell_full(
        destination_book["bids"],
        asset
    )

    if gross_sell is None:
        return None

    net_sell = gross_sell * (
        1 - sell_fee / 100
    )

    profit = net_sell - spent

    return {
        "spent": spent,
        "asset": asset,
        "net_sell": net_sell,
        "profit": profit,
        "profit_pct": (
            profit / spent * 100
            if spent > 0
            else 0
        )
    }


# ==================================================
# حداقل سرمایه تقریبی
# ==================================================

def estimate_minimum(
    origin_book,
    destination_book,
    max_capital,
    buy_fee,
    sell_fee
):
    if max_capital <= 0:
        return None

    previous = None

    for i in range(1, 101):
        amount = max_capital * i / 100

        result = calculate_route(
            origin_book,
            destination_book,
            amount,
            buy_fee,
            sell_fee
        )

        if result and result["profit"] >= 0:
            low = (
                previous
                if previous is not None
                else amount * 0.5
            )

            high = amount

            for _ in range(25):
                middle = (low + high) / 2

                test = calculate_route(
                    origin_book,
                    destination_book,
                    middle,
                    buy_fee,
                    sell_fee
                )

                if test and test["profit"] >= 0:
                    high = middle
                else:
                    low = middle

            return high

        previous = amount

    return None


# ==================================================
# شناسایی مسیرهای قابل بررسی
# ==================================================

def scan_quote(
    books,
    quote,
    capital,
    buy_fees,
    sell_fees
):
    results = []

    if capital <= 0:
        return results

    assets = sorted({
        asset
        for exchange, asset, q in books
        if q == quote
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
                    source,
                    target,
                    capital,
                    buy_fee,
                    sell_fee
                )

                if not result:
                    continue

                minimum = estimate_minimum(
                    source,
                    target,
                    capital,
                    buy_fee,
                    sell_fee
                )

                results.append({
                    "ارز": asset,
                    "مبدأ": origin,
                    "مقصد": destination,
                    "وضعیت شبکه": "قابل بررسی",
                    "وضعیت کارمزد برداشت": "تأیید نشده",
                    "سرمایه مصرفی": round(
                        result["spent"], 4
                    ),
                    "مقدار خرید": round(
                        result["asset"], 8
                    ),
                    "فروش پس از کارمزد معامله": round(
                        result["net_sell"], 4
                    ),
                    "سود اولیه قبل از انتقال": round(
                        result["profit"], 4
                    ),
                    "درصد سود اولیه": round(
                        result["profit_pct"], 3
                    ),
                    "حداقل سرمایه تقریبی": (
                        round(minimum, 4)
                        if minimum is not None
                        else "نامشخص"
                    )
                })

    return sorted(
        results,
        key=lambda row: row["سود اولیه قبل از انتقال"],
        reverse=True
    )


# ==================================================
# رابط کاربری
# ==================================================

st.title("🔎 اسکنر آربیتراژ انتقالی")

st.caption(
    "پایش بازار عمومی پنج صرافی؛ بدون معامله یا انتقال خودکار"
)

st.warning(
    "نسخه آزمایشی است. سودهای نمایش داده شده قبل از کسر "
    "کارمزد برداشت و انتقال هستند. مسیرها تا زمان تأیید شبکه "
    "و کارمزد فقط قابل بررسی هستند و سود قطعی محسوب نمی‌شوند."
)


# ==================================================
# سرمایه
# ==================================================

st.subheader("سرمایه")

col1, col2 = st.columns(2)

with col1:
    capital_irt = st.number_input(
        "سرمایه تومانی",
        min_value=0.0,
        value=50_000_000.0,
        step=1_000_000.0
    )

with col2:
    capital_usdt = st.number_input(
        "سرمایه تتری (USDT)",
        min_value=0.0,
        value=200.0,
        step=10.0
    )


# ==================================================
# کارمزد معاملات
# ==================================================

st.subheader("کارمزد خرید و فروش")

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

buy_fees = {}
sell_fees = {}

for _, row in fee_table.iterrows():
    try:
        buy_fees[row["صرافی"]] = max(
            0.0,
            float(row["کارمزد خرید (%)"])
        )

        sell_fees[row["صرافی"]] = max(
            0.0,
            float(row["کارمزد فروش (%)"])
        )

    except (ValueError, TypeError):
        buy_fees[row["صرافی"]] = 0.2
        sell_fees[row["صرافی"]] = 0.2


# ==================================================
# وضعیت شبکه و انتقال
# ==================================================

st.subheader("وضعیت شبکه و کارمزد برداشت")

st.info(
    "دیگر نیازی به ساخت ردیف دستی نیست. مسیرهای دارای بازار "
    "مشترک به‌صورت خودکار شناسایی می‌شوند. اطلاعات شبکه و "
    "کارمزد برداشت در این نسخه هنوز تأیید نشده و با وضعیت "
    "قابل بررسی نمایش داده می‌شوند."
)

st.caption(
    "وجود بازار مشترک به معنی فعال بودن برداشت و واریز "
    "یا یکسان بودن شبکه انتقال نیست."
)


# ==================================================
# اجرای اسکن
# ==================================================

st.subheader("شروع اسکن")

if st.button(
    "شروع اسکن بازارها",
    type="primary",
    use_container_width=True
):

    with st.spinner(
        "در حال دریافت اطلاعات عمومی پنج صرافی..."
    ):
        books, statuses = fetch_all()

    st.subheader("وضعیت صرافی‌ها")

    st.dataframe(
        pd.DataFrame(statuses),
        use_container_width=True,
        hide_index=True
    )

    st.metric(
        "تعداد دفتر سفارش معتبر",
        len(books)
    )

    if not books:
        st.error(
            "هیچ دفتر سفارش معتبری دریافت نشد. "
            "اتصال اینترنت یا API صرافی‌ها را بررسی کنید."
        )
        st.stop()

    # ------------------------------------------------
    # فرصت‌های تومانی
    # ------------------------------------------------

    st.subheader("فرصت‌های تومانی (IRT)")

    irt_results = scan_quote(
        books,
        "IRT",
        capital_irt,
        buy_fees,
        sell_fees
    )

    irt_positive = [
        row for row in irt_results
        if row["سود اولیه قبل از انتقال"] >= 0
    ]

    if irt_positive:
        st.warning(
            "این مسیرها سود اولیه غیرمنفی دارند؛ "
            "اما هنوز کارمزد برداشت و شبکه از آنها کسر نشده است."
        )

        st.dataframe(
            pd.DataFrame(irt_positive),
            use_container_width=True,
            hide_index=True
        )
    else:
        st.info(
            "فرصت تومانی با سود اولیه صفر یا مثبت پیدا نشد."
        )

    # ------------------------------------------------
    # فرصت‌های تتری
    # ------------------------------------------------

    st.subheader("فرصت‌های تتری (USDT)")

    usdt_results = scan_quote(
        books,
        "USDT",
        capital_usdt,
        buy_fees,
        sell_fees
    )

    usdt_positive = [
        row for row in usdt_results
        if row["سود اولیه قبل از انتقال"] >= 0
    ]

    if usdt_positive:
        st.warning(
            "این مسیرها سود اولیه غیرمنفی دارند؛ "
            "اما هنوز کارمزد برداشت و شبکه از آنها کسر نشده است."
        )

        st.dataframe(
            pd.DataFrame(usdt_positive),
            use_container_width=True,
            hide_index=True
        )
    else:
        st.info(
            "فرصت تتری با سود اولیه صفر یا مثبت پیدا نشد."
        )

    # ------------------------------------------------
    # تمام مسیرهای قابل بررسی
    # ------------------------------------------------

    st.subheader("تمام مسیرهای قابل بررسی")

    all_routes = irt_results + usdt_results

    if all_routes:
        st.dataframe(
            pd.DataFrame(all_routes),
            use_container_width=True,
            hide_index=True
        )
    else:
        st.info(
            "مسیر مشترکی بین بازارهای دریافت‌شده پیدا نشد."
        )

    # ------------------------------------------------
    # هشدار نهایی
    # ------------------------------------------------

    st.warning(
        "هیچ‌کدام از فرصت‌های این نسخه تأییدشده نیستند. "
        "قبل از هر تصمیم، شبکه برداشت و واریز، کارمزد واقعی، "
        "فعال بودن انتقال، حداقل سفارش، دقت مقدار و تغییر قیمت "
        "حین انتقال باید بررسی شوند."
    )

    st.caption(
        "حداقل سرمایه سربه‌سر تقریبی است و فقط بر اساس "
        "دفتر سفارش فعلی و کارمزد معاملات محاسبه می‌شود؛ "
        "کارمزد انتقال در آن لحاظ نشده است."
    )
