"""Deterministic unit tests for market parsing and arbitrage calculations.

The Streamlit UI is stubbed so these tests exercise pure helpers without
starting a server or making any exchange/network requests.
"""
import importlib
import sys
import types
import unittest
from contextlib import nullcontext


class FakeStreamlit(types.ModuleType):
    def __getattr__(self, name):
        if name == "columns":
            return lambda count: [nullcontext() for _ in range(count)]
        if name == "number_input":
            return lambda *args, **kwargs: kwargs.get("value", 0)
        if name == "data_editor":
            return lambda data, *args, **kwargs: data
        if name == "button":
            return lambda *args, **kwargs: False
        if name == "stop":
            raise RuntimeError("Unexpected Streamlit stop during unit test")
        return lambda *args, **kwargs: None


sys.modules.setdefault("streamlit", FakeStreamlit("streamlit"))
app = importlib.import_module("app")


class MarketParsingTests(unittest.TestCase):
    def test_normalize_levels_accepts_list_and_dict_levels(self):
        levels = [
            ["100", "2"],
            {"price": "99", "amount": "3"},
            {"rate": "98", "quantity": "4"},
            {"price": 0, "amount": 5},
            ["bad", 1],
            "invalid",
        ]
        self.assertEqual(
            app.normalize_levels(levels),
            [(100.0, 2.0), (99.0, 3.0), (98.0, 4.0)],
        )

    def test_find_book_accepts_wallex_bid_ask_quantity_shape(self):
        raw = {
            "bid": [{"price": "60561", "quantity": 396.16, "sum": "23992013"}],
            "ask": [{"price": "61224", "quantity": 208.70, "sum": "12777470"}],
        }
        book = app.find_book(raw)
        self.assertIsNotNone(book)
        self.assertEqual(book["bids"], [(60561.0, 396.16)])
        self.assertEqual(book["asks"], [(61224.0, 208.70)])

    def test_find_book_rejects_crossed_orderbook(self):
        raw = {
            "bids": [["102", "1"]],
            "asks": [["101", "1"]],
        }
        self.assertIsNone(app.find_book(raw))

    def test_find_book_preserves_exchange_timestamp(self):
        raw = {
            "timestamp": "2026-12-22T12:00:00Z",
            "bids": [["99", "1"]],
            "asks": [["100", "1"]],
        }
        book = app.find_book(raw)
        self.assertIsNotNone(book["source_timestamp"])
        self.assertGreater(book["source_timestamp"], 1_700_000_000)

    def test_snapshots_reject_stale_and_far_apart_books(self):
        now = __import__("time").time()
        a = {"bids": [(99, 1)], "asks": [(100, 1)], "received_at": now - 30}
        b = {"bids": [(100, 1)], "asks": [(101, 1)], "received_at": now}
        self.assertFalse(app.snapshots_are_comparable(a, b))

    def test_snapshots_reject_suspicious_quote_unit_difference(self):
        now = __import__("time").time()
        a = {"bids": [(50_000_000, 1)], "asks": [(50_100_000, 1)], "received_at": now}
        b = {"bids": [(500_000_000, 1)], "asks": [(501_000_000, 1)], "received_at": now}
        self.assertFalse(app.snapshots_are_comparable(a, b))

    def test_find_book_recurses_and_sorts(self):
        raw = {
            "data": {
                "orders": {
                    "buy": [["99", "1"], ["101", "2"]],
                    "sell": [["103", "1"], ["102", "2"]],
                }
            }
        }
        book = app.find_book(raw)
        self.assertEqual(book["bids"], [(101.0, 2.0), (99.0, 1.0)])
        self.assertEqual(book["asks"], [(102.0, 2.0), (103.0, 1.0)])
        self.assertIn("fetched_at", book)

    def test_split_symbol_and_explicit_currency_fields(self):
        self.assertEqual(app.split_symbol("btc-usdt"), ("BTC", "USDT"))
        self.assertEqual(app.split_symbol("ETH_IRT"), ("ETH", "IRT"))
        self.assertEqual(app.split_symbol(" XBT / USDT "), ("BTC", "USDT"))
        self.assertEqual(app.split_symbol("ignored", " xbt ", " usdt "), ("BTC", "USDT"))
        self.assertEqual(app.split_symbol("ignored", "btc", "irr"), ("BTC", "IRR"))
        self.assertEqual(app.split_symbol("UNKNOWN"), (None, None))

    def test_split_symbol_accepts_nested_currency_metadata(self):
        self.assertEqual(
            app.split_symbol(
                "BTC_IRT",
                {"code": "BTC", "name": "Bitcoin"},
                {"code": "IRT", "name": "Toman"},
            ),
            ("BTC", "IRT"),
        )

    def test_normalize_quote(self):
        for quote in ("IRT", "TMN", "RLS", "IRR"):
            self.assertEqual(app.normalize_quote(quote), "IRT")
        self.assertEqual(app.normalize_quote("usdt"), "USDT")
        self.assertIsNone(app.normalize_quote("USD"))

    def test_add_market_converts_rial_to_toman_only_when_requested(self):
        raw = {"bids": [["10000", "2"]], "asks": [["11000", "3"]]}
        converted = {}
        app.add_market(converted, "X", "BTCIRR", raw, rial_scale=True)
        self.assertEqual(converted[("X", "BTC", "IRT")]["bids"], [(1000.0, 2.0)])
        unchanged = {}
        app.add_market(unchanged, "Y", "BTCIRT", raw, rial_scale=False)
        self.assertEqual(unchanged[("Y", "BTC", "IRT")]["asks"], [(11000.0, 3.0)])


    def test_fetch_ompfinex_normalizes_btc_irr_book(self):
        original_get_json = app.get_json
        app.get_json = lambda url, params=None: {
            "data": {"BTCIRR": {
                "bids": [["500000000", "0.1"]],
                "asks": [["510000000", "0.2"]],
            }}
        }
        try:
            markets = app.fetch_ompfinex()
        finally:
            app.get_json = original_get_json

        key = ("او ام پی فینکس", "BTC", "IRT")
        self.assertIn(key, markets)
        self.assertEqual(markets[key]["bids"], [(50000000.0, 0.1)])
        self.assertEqual(markets[key]["asks"], [(51000000.0, 0.2)])

    def test_market_coverage_requires_two_distinct_exchanges(self):
        books = {
            ("A", "BTC", "IRT"): {},
            ("B", "BTC", "IRT"): {},
            ("A", "ETH", "IRT"): {},
            ("A", "SOL", "USDT"): {},
            ("C", "SOL", "USDT"): {},
        }
        by_exchange, assets_by_quote, shared = app.market_coverage(books)
        self.assertEqual(len(by_exchange["A"]), 3)
        self.assertEqual(assets_by_quote["IRT"], {"BTC", "ETH"})
        self.assertEqual(shared["IRT"], {"BTC"})
        self.assertEqual(shared["USDT"], {"SOL"})


    def test_fetch_bitpin_uses_live_base_and_quote_metadata_fields(self):
        original_get_json = app.get_json

        def fake_get_json(url, params=None):
            if url.endswith("/markets/"):
                return [{
                    "symbol": "BTC_IRT",
                    "base": "BTC",
                    "quote": "IRT",
                    "tradable": True,
                    "suspended": False,
                }]
            return {
                "bids": [["5000000000", "0.2"]],
                "asks": [["5010000000", "0.3"]],
            }

        app.get_json = fake_get_json
        try:
            markets = app.fetch_bitpin()
        finally:
            app.get_json = original_get_json

        key = ("بیت‌پین", "BTC", "IRT")
        self.assertIn(key, markets)
        self.assertEqual(markets[key]["bids"], [(5000000000.0, 0.2)])

    def test_fetch_bitpin_follows_all_market_pages(self):
        original_get_json = app.get_json
        calls = []

        def fake_get_json(url, params=None):
            calls.append((url, params))
            if url.endswith("/markets/"):
                return {
                    "results": [{"symbol": "BTC_IRT"}],
                    "next": "https://api.bitpin.org/api/v1/mkt/markets/?page=2",
                }
            if "page=2" in url:
                return {"results": [{"symbol": "ETH_IRT"}], "next": None}
            return {
                "bids": [["100", "1"]],
                "asks": [["101", "1"]],
            }

        app.get_json = fake_get_json
        try:
            markets = app.fetch_bitpin()
        finally:
            app.get_json = original_get_json

        self.assertIn(("بیت‌پین", "BTC", "IRT"), markets)
        self.assertIn(("بیت‌پین", "ETH", "IRT"), markets)
        self.assertTrue(any("page=2" in url for url, _ in calls))

    def test_fetch_bitpin_stops_repeated_next_page_url(self):
        original_get_json = app.get_json
        calls = []

        def fake_get_json(url, params=None):
            calls.append(url)
            if url.endswith("/markets/"):
                return {
                    "results": [{"symbol": "BTC_IRT"}],
                    "next": "https://api.bitpin.org/api/v1/mkt/markets/?page=2",
                }
            if "page=2" in url:
                return {
                    "results": [{"symbol": "ETH_IRT"}],
                    "next": "https://api.bitpin.org/api/v1/mkt/markets/?page=2",
                }
            return {
                "bids": [["100", "1"]],
                "asks": [["101", "1"]],
            }

        app.get_json = fake_get_json
        try:
            markets = app.fetch_bitpin()
        finally:
            app.get_json = original_get_json

        self.assertIn(("بیت‌پین", "BTC", "IRT"), markets)
        self.assertIn(("بیت‌پین", "ETH", "IRT"), markets)
        self.assertEqual(calls.count("https://api.bitpin.org/api/v1/mkt/markets/?page=2"), 1)

    def test_fetch_bitpin_ignores_malformed_pagination_page(self):
        original_get_json = app.get_json

        def fake_get_json(url, params=None):
            if url.endswith("/markets/"):
                return {
                    "results": [{"symbol": "BTC_IRT"}],
                    "next": "https://api.bitpin.org/api/v1/mkt/markets/?page=bad",
                }
            if "page=bad" in url:
                return ["unexpected", "list"]
            return {
                "bids": [["100", "1"]],
                "asks": [["101", "1"]],
            }

        app.get_json = fake_get_json
        try:
            markets = app.fetch_bitpin()
        finally:
            app.get_json = original_get_json

        self.assertIn(("بیت‌پین", "BTC", "IRT"), markets)

    def test_fetch_tabdeal_accepts_direct_list_exchange_info(self):
        original_get_json = app.get_json
        calls = []

        def fake_get_json(url, params=None):
            calls.append((url, params))
            if "exchangeInfo" in url:
                return [{
                    "symbol": "BTCIRT",
                    "baseAsset": "BTC",
                    "quoteAsset": "IRT",
                }]
            return {
                "bids": [["100", "1"]],
                "asks": [["101", "1"]],
            }

        app.get_json = fake_get_json
        try:
            markets = app.fetch_tabdeal()
        finally:
            app.get_json = original_get_json

        self.assertIn(("تبدیل", "BTC", "IRT"), markets)
        self.assertTrue(any("depth" in url for url, _ in calls))


    def test_fetch_nobitex_reads_all_books_and_converts_rial_to_toman(self):
        original_get_json = app.get_json
        app.get_json = lambda url, params=None: {
            "status": "ok",
            "BTCIRT": {
                "bids": [["5000000000", "0.1"]],
                "asks": [["5010000000", "0.2"]],
            },
            "ETHUSDT": {
                "bids": [["3000", "1"]],
                "asks": [["3010", "1"]],
            },
        }
        try:
            markets = app.fetch_nobitex()
        finally:
            app.get_json = original_get_json

        self.assertIn(("نوبیتکس", "BTC", "IRT"), markets)
        self.assertEqual(markets[("نوبیتکس", "BTC", "IRT")]["bids"], [(500000000.0, 0.1)])
        self.assertIn(("نوبیتکس", "ETH", "USDT"), markets)
        self.assertEqual(markets[("نوبیتکس", "ETH", "USDT")]["asks"], [(3010.0, 1.0)])

    def test_fetch_wallex_reads_nested_result_orderbook(self):
        original_get_json = app.get_json
        app.get_json = lambda url, params=None: {
            "result": {
                "BTC/USDT": {
                    "bids": [["60000", "0.5"]],
                    "asks": [["60100", "0.4"]],
                }
            }
        }
        try:
            markets = app.fetch_wallex()
        finally:
            app.get_json = original_get_json

        key = ("والکس", "BTC", "USDT")
        self.assertIn(key, markets)
        self.assertEqual(markets[key]["bids"], [(60000.0, 0.5)])

    def test_fetch_exir_reads_direct_orderbook_map(self):
        original_get_json = app.get_json
        app.get_json = lambda url, params=None: {
            "btc-irt": {
                "bids": [["5100000000", "0.2"]],
                "asks": [["5110000000", "0.3"]],
            }
        }
        try:
            markets = app.fetch_exir()
        finally:
            app.get_json = original_get_json

        key = ("اکسیر", "BTC", "IRT")
        self.assertIn(key, markets)
        self.assertEqual(markets[key]["asks"], [(5110000000.0, 0.3)])


class ArbitrageCalculationTests(unittest.TestCase):
    def test_buy_with_budget_handles_partial_depth(self):
        bought = app.buy_with_budget([(10, 5), (11, 10)], 80)
        self.assertIsNotNone(bought)
        quantity, spent = bought
        self.assertAlmostEqual(quantity, 5 + 30 / 11)
        self.assertAlmostEqual(spent, 80)
        self.assertIsNone(app.buy_with_budget([(10, 2)], 30))

    def test_sell_full_requires_complete_depth(self):
        self.assertAlmostEqual(app.sell_full([(12, 2), (11, 3)], 4), 46)
        self.assertIsNone(app.sell_full([(12, 2)], 3))

    def test_calculate_route_applies_both_trading_fees(self):
        origin = {"asks": [(100, 10)]}
        destination = {"bids": [(103, 10)]}
        result = app.calculate_route(origin, destination, 100, 0.1, 0.1)
        self.assertIsNotNone(result)
        self.assertAlmostEqual(result["spent"], 100)
        self.assertAlmostEqual(result["asset"], 0.999)
        self.assertAlmostEqual(result["net_sell"], 102.794103)
        self.assertAlmostEqual(result["profit"], 2.794103)

    def test_scan_quote_suppresses_unverified_exir_omp_pair(self):
        now = __import__("time").time()
        books = {
            ("اکسیر", "BTC", "IRT"): {
                "asks": [(100, 5)], "bids": [(99, 5)], "received_at": now
            },
            ("او ام پی فینکس", "BTC", "IRT"): {
                "asks": [(101, 5)], "bids": [(100, 5)], "received_at": now
            },
        }
        rows = app.scan_quote(
            books, "IRT", 100,
            {name: 0 for name in app.EXCHANGES},
            {name: 0 for name in app.EXCHANGES},
        )
        self.assertEqual(rows, [])

    def test_scan_quote_suppresses_both_directions_if_both_look_profitable(self):
        now = __import__("time").time()
        books = {
            ("نوبیتکس", "BTC", "IRT"): {
                "asks": [(100, 5)], "bids": [(99, 5)], "received_at": now
            },
            ("والکس", "BTC", "IRT"): {
                "asks": [(101, 5)], "bids": [(100, 5)], "received_at": now
            },
        }
        original = app.calculate_route
        app.calculate_route = lambda *args, **kwargs: {
            "spent": 100, "asset": 1, "net_sell": 101,
            "profit": 1, "profit_pct": 1
        }
        try:
            rows = app.scan_quote(
                books, "IRT", 100,
                {name: 0 for name in app.EXCHANGES},
                {name: 0 for name in app.EXCHANGES},
            )
        finally:
            app.calculate_route = original
        self.assertEqual(rows, [])

    def test_scan_quote_uses_shared_books_and_sorts_positive_routes(self):
        books = {
            ("نوبیتکس", "BTC", "IRT"): {"asks": [(100, 5)], "bids": [(99, 5)]},
            ("والکس", "BTC", "IRT"): {"asks": [(105, 5)], "bids": [(103, 5)]},
            ("بیت‌پین", "ETH", "IRT"): {"asks": [(100, 5)], "bids": [(99, 5)]},
        }
        fees = {name: 0.1 for name in app.EXCHANGES}
        rows = app.scan_quote(books, "IRT", 100, fees, fees)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ارز"], "BTC")
        self.assertEqual(rows[0]["مبدأ خرید"], "نوبیتکس")
        self.assertEqual(rows[0]["مقصد فروش"], "والکس")
        self.assertGreater(rows[0]["سود برآوردی قبل از انتقال"], 0)


if __name__ == "__main__":
    unittest.main()
