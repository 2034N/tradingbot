import unittest
from unittest import mock

import numpy as np
import pandas as pd

import fluidtrades_smc as smc


def make_zone(kind, top, bottom):
    return {
        "kind": kind,
        "top": float(top),
        "bottom": float(bottom),
        "poi": float((top + bottom) / 2.0),
        "left_bar": 1,
        "right_bar": 100,
    }


def make_smc(supply=None, demand=None, last=None):
    return {
        "ok": True,
        "error": "",
        "atr": 1.0,
        "supply_zones": supply or [],
        "demand_zones": demand or [],
        "last_closed": last or {"high": 106.0, "low": 99.0, "close": 101.0, "open": 102.0},
    }


class SMCEntryFilterTests(unittest.TestCase):
    def test_short_allowed_with_bearish_supply_rejection(self):
        smc_data = make_smc(
            supply=[make_zone("supply", 105, 100)],
            demand=[make_zone("demand", 90, 85)],
        )
        result = smc.evaluate_smc_entry(smc_data, 100, "SHORT")
        self.assertTrue(result["allowed"])
        self.assertEqual(result["reason"], "SMC bearish supplybevestiging")

    def test_short_blocked_inside_demand_zone(self):
        smc_data = make_smc(
            supply=[make_zone("supply", 105, 100)],
            demand=[make_zone("demand", 101, 96)],
        )
        result = smc.evaluate_smc_entry(smc_data, 100, "SHORT")
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "SMC demandzone blokkeert SHORT")
        self.assertEqual(result["blocking_zone"]["kind"], "demand")

    def test_short_blocked_without_supply_confirmation(self):
        smc_data = make_smc(
            supply=[make_zone("supply", 105, 100)],
            last={"high": 106.0, "low": 99.0, "close": 104.0, "open": 103.0},
        )
        result = smc.evaluate_smc_entry(smc_data, 100, "SHORT")
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "SMC geen bearish supplybevestiging")

    def test_long_allowed_with_bullish_demand_rejection(self):
        smc_data = make_smc(
            supply=[make_zone("supply", 110, 105)],
            demand=[make_zone("demand", 95, 90)],
            last={"high": 96.0, "low": 89.0, "close": 94.0, "open": 91.0},
        )
        result = smc.evaluate_smc_entry(smc_data, 100, "LONG")
        self.assertTrue(result["allowed"])
        self.assertEqual(result["reason"], "SMC bullish demandbevestiging")

    def test_long_blocked_directly_below_supply_zone(self):
        smc_data = make_smc(
            supply=[make_zone("supply", 106, 101)],
            demand=[make_zone("demand", 95, 90)],
        )
        result = smc.evaluate_smc_entry(smc_data, 100, "LONG")
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "SMC supplyzone blokkeert LONG")

    def test_long_blocked_without_demand_confirmation(self):
        smc_data = make_smc(
            demand=[make_zone("demand", 95, 90)],
            last={"high": 96.0, "low": 89.0, "close": 91.0, "open": 92.0},
        )
        result = smc.evaluate_smc_entry(smc_data, 100, "LONG")
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "SMC geen bullish demandbevestiging")

    def test_confirmation_can_be_disabled(self):
        result = smc.evaluate_smc_entry(
            make_smc(), 100, "SHORT", require_confirmation=False)
        self.assertTrue(result["allowed"])
        self.assertEqual(result["reason"], "SMC filter OK")

    def test_missing_smc_data_fails_closed(self):
        result = smc.evaluate_smc_entry({"ok": False, "error": "geen data"}, 100, "LONG")
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "geen data")


class SMCZoneTests(unittest.TestCase):
    def make_frame(self, close_overrides=None):
        n = 80
        index = pd.date_range("2026-01-01", periods=n, freq="30min")
        close = np.full(n, 100.0)
        high = np.full(n, 105.0)
        low = np.full(n, 90.0)
        high[10] = 110.0
        low[10] = 85.0
        if close_overrides:
            for index_value, value in close_overrides.items():
                close[index_value] = value
                high[index_value] = max(high[index_value], value + 1.0)
                low[index_value] = min(low[index_value], value - 1.0)
        return pd.DataFrame({
            "open": close,
            "high": high,
            "low": low,
            "close": close,
        }, index=index)

    def run_analysis(self, frame):
        with mock.patch.object(smc, "_is_pivot_high", side_effect=lambda high, index, length: index == 12), \
                mock.patch.object(smc, "_is_pivot_low", return_value=False), \
                mock.patch.object(smc, "atr_wilder", side_effect=lambda high, low, close, period: pd.Series(1.0, index=close.index)):
            return smc.analyse_smc_30m(frame, swing_length=2, history_of_demand_to_keep=5)

    def test_supply_zone_is_created_from_pivot(self):
        result = self.run_analysis(self.make_frame())
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["supply_zones"]), 1)
        zone = result["supply_zones"][0]
        self.assertEqual(zone["top"], 110.0)
        self.assertAlmostEqual(zone["bottom"], 109.75)

    def test_broken_supply_zone_becomes_bos(self):
        result = self.run_analysis(self.make_frame({20: 111.0}))
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["supply_zones"]), 0)
        self.assertEqual(len(result["supply_bos"]), 1)
        self.assertEqual(result["supply_bos"][0]["top"], 110.0)

    def test_demand_zone_is_created_and_broken(self):
        frame = self.make_frame({20: 84.0})
        with mock.patch.object(smc, "_is_pivot_high", return_value=False), \
                mock.patch.object(smc, "_is_pivot_low", side_effect=lambda low, index, length: index == 12), \
                mock.patch.object(smc, "atr_wilder", side_effect=lambda high, low, close, period: pd.Series(1.0, index=close.index)):
            result = smc.analyse_smc_30m(frame, swing_length=2, history_of_demand_to_keep=5)
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["demand_zones"]), 0)
        self.assertEqual(len(result["demand_bos"]), 1)
        self.assertEqual(result["demand_bos"][0]["bottom"], 85.0)


if __name__ == "__main__":
    unittest.main()
