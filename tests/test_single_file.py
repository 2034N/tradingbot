import os
import unittest

os.environ["OKX_API_KEY"] = ""
os.environ["OKX_API_SECRET"] = ""
os.environ["OKX_API_PASSPHRASE"] = ""

import numpy as np
import pandas as pd

import Scalp7b as modular_bot
import Scalp7d as single_bot


class SingleFileTests(unittest.TestCase):
    def make_frame(self):
        n = 400
        index = pd.date_range("2026-01-01", periods=n, freq="30min")
        x = np.arange(n, dtype=float)
        close = 100 + np.sin(x / 15) * 5 + np.cos(x / 31) * 2
        open_values = close + np.sin(x / 7) * 0.3
        high = np.maximum(open_values, close) + 0.8
        low = np.minimum(open_values, close) - 0.8
        return pd.DataFrame({
            "open": open_values,
            "high": high,
            "low": low,
            "close": close,
        }, index=index)

    def test_single_file_smc_matches_modular_version(self):
        frame = self.make_frame()
        modular = modular_bot.analyse_smc_30m(frame)
        single = single_bot.analyse_smc_30m(frame)
        self.assertTrue(modular["ok"])
        self.assertTrue(single["ok"])
        self.assertEqual(modular["supply_zones"], single["supply_zones"])
        self.assertEqual(modular["demand_zones"], single["demand_zones"])
        price = float(frame["close"].iloc[-2])
        for direction in ("LONG", "SHORT"):
            modular_result = modular_bot.evaluate_smc_entry(modular, price, direction)
            single_result = single_bot.evaluate_smc_entry(single, price, direction)
            self.assertEqual(modular_result["allowed"], single_result["allowed"])
            self.assertEqual(modular_result["reason"], single_result["reason"])

    def test_single_file_has_smc_functions(self):
        self.assertTrue(callable(single_bot.analyse_smc_30m))
        self.assertTrue(callable(single_bot.evaluate_smc_entry))
        self.assertTrue(callable(single_bot.smc_atr_wilder))


if __name__ == "__main__":
    unittest.main()
