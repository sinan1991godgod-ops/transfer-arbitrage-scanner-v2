
import time
import requests
import pandas as pd
import streamlit as st
from concurrent.futures import ThreadPoolExecutor, as_completed

st.set_page_config(
    page_title="Transfer Arbitrage Scanner",
    layout="wide"
)

HEADERS = {"User-Agent": "Mozilla/5.0"}
TIMEOUT = 15

EXCHANGES = ["نوبیتکس", "والکس", "بیت‌پین", "تبدیل", "اکسیر"]


def get_json(url, params=None):
    r = requests.get(
        url, params=params, headers=HEADERS, timeout=TIMEOUT
    )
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
                    "amount",
                    item.get("quantity", item.get("volume", 0))
                ))
            else:
                continue

            if p > 0 and q > 0:
                result.append((p, q))
        except (ValueError, TypeError):
            continue

    return result


def find_book(data, depth=0):
    if depth > 5 or not isinstance(data, dict):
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
                    output, "نوبیتکس", symbol, book,
                    rial_scale=True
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
    markets = get_json("https://api.bitpin.org/api/v1/mkt/markets/")

    if isinstance(markets, dict):
        markets = markets.get("results", markets.get("data", []))

    if not isinstance(markets, list):
        return output

    jobs = []
    for m in markets[:100]:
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
    info = get_json(
        "https://api1.tabdeal.org/r/api/v1/exchangeInfo"
    )

    if isinstance(info, dict):
        info = info.get("data", info)

    symbols = info.get("symbols", []) if isinstance(info, dict) else []
    if not isinstance(symbols, list):
        return output

    jobs = []
    for item in symbols[:100]:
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


FETCHERS = {
    "نوبیتکس": fetch_nobitex,
    "والکس": fetch_wallex,
    "بیت‌پین": fetch_bitpin,
    "تبدیل": fetch_tabdeal,
    "اکسیر": fetch_exir,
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
                    buy_fee, sell_fee, withdrawal_fee):
    bought = buy_with_budget(origin_book["asks"], capital)
    if not bought:
        return None

    gross_asset, spent = bought

    # فرض محاسبه: کارمزد خرید از مقدار رمزارز دریافتی کم می‌شود.
    asset = gross_asset * (1 - buy_fee / 100)

    if asset <= withdrawal_fee:
        return None

    asset -= withdrawal_fee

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
        "profit_pct": profit / spent * 100 if spent else -100
    }


def estimate_minimum(origin_book, destination_book, max_capital,
                     buy_fee, sell_fee, withdrawal_fee):
    # جست‌وجوی تقریبی حداقل سرمایه سربه‌سر
    points = 100
    previous = None

    for i in range(1, points + 1):
        amount = max_capital * i / points

        result = calculate_route(
            origin_book, destination_book, amount,
            buy_fee, sell_fee, withdrawal_fee
        )

        if result and result["profit"] >= 0:
            low = previous if previous is not None else amount
            high = amount

            for _ in range(30):
                mid = (low + high) / 2
                test = calculate_route(
                    origin_book, destination_book, mid,
                    buy_fee, sell_fee, withdrawal_fee
                )

                if test and test["profit"] >= 0:
                    high = mid
                else:
                    low = mid

            return high

        previous = amount

    return None


def empty_transfer_table():
    return pd.DataFrame(columns=[
        "مبدأ", "مقصد", "ارز", "شبکه",
        "کارمزد برداشت (واحد ارز)",
        "برداشت فعال", "واریز فعال"
    ])


def transfer_config(table, origin, destination, asset):
    if table.empty:
        return None

    rows = table[
        (table["مبدأ"] == origin)
        & (table["مقصد"] == destination)
        & (table["ارز"].astype(str).str.upper() == asset.upper())
    ]

    for _, row in rows.iterrows():
        network = str(row.get("شبکه", "")).strip()

        try:
            fee = float(row["کارمزد برداشت (واحد ارز)"])
        except (ValueError, TypeError):
            continue

        if (
            network and fee >= 0
            and row["برداشت فعال"] is True
            and row["واریز فعال"] is True
        ):
            return network, fee

    return None


def scan_quote(books, quote, capital, transfer_table,
               buy_fees, sell_fees):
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

                config = transfer_config(
                    transfer_table, origin, destination, asset
                )
                if not config:
                    continue

                network, withdrawal_fee = config

                buy_fee = buy_fees.get(origin, 0)
                sell_fee = sell_fees.get(destination, 0)

                source = books[source_key]
                target = books[target_key]

                result = calculate_route(
                    source, target, capital,
                    buy_fee, sell_fee, withdrawal_fee
                )

                if not result or result["profit"] < 0:
                    continue

                minimum = estimate_minimum(
                    source, target, capital,
                    buy_fee, sell_fee, withdrawal_fee
                )

                results.append({
                    "ارز": asset,
                    "مبدأ": origin,
                    "مقصد": destination,
                    "شبکه": network,
                    "سرمایه مصرفی": round(result["spent"], 4),
                    "مقدار قابل انتقال": round(result["asset"], 8),
                    "فروش خالص": round(result["net_sell"], 4),
                    "سود خالص": round(result["profit"], 4),
                    "درصد سود": round(result["profit_pct"], 3),
                    "حداقل سرمایه سربه‌سر": (
                        round(minimum, 4) if minimum else None
                    )
                })

    return sorted(
        results, key=lambda x: x["سود خالص"], reverse=True
    )


# ---------------- USER INTERFACE ----------------

st.title("اسکنر آربیتراژ انتقالی")
st.caption("فقط پایش بازار عمومی؛ بدون معامله یا انتقال خودکار")

st.warning(
    "نسخه آزمایشی است. اطلاعات شبکه و کارمزد باید از صرافی تأیید شوند. "
    "خروجی هنوز برای معامله واقعی قابل اتکا نیست."
)

c1, c2 = st.columns(2)

with c1:
    capital_irt = st.number_input(
        "سرمایه تومانی",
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

st.subheader("تنظیم شبکه و کارمزد برداشت")
st.info(
    "برای هر مسیر یک ردیف بساز. شبکه مبدأ و مقصد باید دقیقاً یکسان "
    "باشد. کارمزد را به واحد همان رمزارز وارد کن."
)

if "transfer_table" not in st.session_state:
    st.session_state.transfer_table = empty_transfer_table()

transfer_table = st.data_editor(
    st.session_state.transfer_table,
    num_rows="dynamic",
    use_container_width=True,
    hide_index=True,
    key="transfer_editor",
    column_config={
        "مبدأ": st.column_config.SelectboxColumn(
            options=EXCHANGES
        ),
        "مقصد": st.column_config.SelectboxColumn(
            options=EXCHANGES
        ),
        "ارز": st.column_config.TextColumn(),
        "شبکه": st.column_config.TextColumn(),
        "کارمزد برداشت (واحد ارز)": st.column_config.NumberColumn(
            min_value=0.0, format="%.8f"
        ),
        "برداشت فعال": st.column_config.CheckboxColumn(),
        "واریز فعال": st.column_config.CheckboxColumn()
    }
)

st.session_state.transfer_table = transfer_table

st.subheader("شروع اسکن")

if st.button("اسکن بازارها", type="primary", use_container_width=True):
    with st.spinner("در حال دریافت اطلاعات عمومی صرافی‌ها..."):
        books, statuses = fetch_all()

    st.subheader("وضعیت صرافی‌ها")
    st.dataframe(
        pd.DataFrame(statuses),
        use_container_width=True,
        hide_index=True
    )

    st.write("تعداد دفتر سفارش معتبر:", len(books))

    if not books:
        st.error("هیچ دفتر سفارش معتبری دریافت نشد.")
        st.stop()

    st.subheader("فرصت‌های تومانی (IRT)")
    irt_results = scan_quote(
        books, "IRT", capital_irt, transfer_table,
        buy_fees, sell_fees
    )

    if irt_results:
        st.dataframe(
            pd.DataFrame(irt_results),
            use_container_width=True,
            hide_index=True
        )
    else:
        st.info("فرصت تومانی قابل محاسبه‌ای پیدا نشد.")

    st.subheader("فرصت‌های تتری (USDT)")
    usdt_results = scan_quote(
        books, "USDT", capital_usdt, transfer_table,
        buy_fees, sell_fees
    )

    if usdt_results:
        st.dataframe(
            pd.DataFrame(usdt_results),
            use_container_width=True,
            hide_index=True
        )
    else:
        st.info("فرصت تتری قابل محاسبه‌ای پیدا نشد.")

    st.caption(
        "حداقل سرمایه سربه‌سر تخمینی است. حداقل سفارش، دقت مقدار، "
        "تغییر قیمت حین انتقال و محدودیت‌های برداشت هنوز باید "
        "به‌صورت جداگانه بررسی شوند."
    )
