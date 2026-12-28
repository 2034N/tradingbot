import os
import unittest
from unittest import mock

os.environ["OKX_API_KEY"] = ""
os.environ["OKX_API_SECRET"] = ""
os.environ["OKX_API_PASSPHRASE"] = ""

import Scalp7b as bot_module


class OHLCVPaginationTests(unittest.TestCase):
    def test_history_combines_older_batches(self):
        exchange = object.__new__(bot_module.OKXExchange)
        first = [[ts, 1.0, 2.0, 3.0, 4.0, 5.0] for ts in range(1000, 1300)]
        second = [[ts, 1.0, 2.0, 3.0, 4.0, 5.0] for ts in range(800, 1000)]
        calls = []

        def fake_fetch(inst_id, interval, limit=300, before=None):
            calls.append(before)
            return first if before is None else second

        with mock.patch.object(exchange, "fetch_ohlcv", side_effect=fake_fetch):
            rows = exchange.fetch_ohlcv_history("XRP-USD_UM_XPERP", "30m", limit=500)

        self.assertEqual(len(rows), 500)
        self.assertEqual(rows[0][0], 800)
        self.assertEqual(rows[-1][0], 1299)
        self.assertEqual(calls, [None, 1000])

    def test_history_stops_when_no_new_rows_are_returned(self):
        exchange = object.__new__(bot_module.OKXExchange)
        rows = [[ts, 1.0, 2.0, 3.0, 4.0, 5.0] for ts in range(1000, 1300)]
        with mock.patch.object(exchange, "fetch_ohlcv", return_value=rows) as fetch:
            result = exchange.fetch_ohlcv_history("XRP-USD_UM_XPERP", "30m", limit=500)
        self.assertEqual(len(result), 300)
        self.assertEqual(fetch.call_count, 2)


if __name__ == "__main__":
    unittest.main()
