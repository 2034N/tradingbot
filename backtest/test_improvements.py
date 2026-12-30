import importlib.util
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.environ.setdefault("BOT_PATH", str(ROOT / "FluidStochrangeslip2b.py"))
SPEC = importlib.util.spec_from_file_location("fluid_backtest", ROOT / "backtest.py")
backtest = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(backtest)


class ImprovementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = backtest.extract_bot_env()
        cls.config = cls.env["CONFIG"]

    def test_size_respects_risk_budget_and_margin(self):
        entries = {
            "ETH": 2000.0,
            "AAVE": 100.0,
            "APE": 0.2,
            "SOL": 100.0,
            "ADA": 0.5,
            "AVAX": 20.0,
            "XRP": 0.5,
            "LINK": 10.0,
        }
        for coin, entry in entries.items():
            for equity in (100.0, 1000.0, 10000.0):
                result = self.env["compute_size_for_risk"](
                    equity, entry, entry * 0.95, 0.003, 2, coin
                )
                if result[0] is None:
                    continue
                size, _notional, margin, risk_budget, _after_fees, roundtrip = result
                contract_size = self.config.get_contract_size(coin)
                cost_rate = roundtrip / 2.0
                reference_exit = max(entry, entry * 0.95)
                fees = (entry + reference_exit) * size * contract_size * cost_rate
                gross_risk = abs(entry - entry * 0.95) * size * contract_size
                self.assertLessEqual(gross_risk + fees, risk_budget + 1e-6)
                self.assertLessEqual(margin, equity)

    def test_break_even_waits_for_configured_progress(self):
        def make_position(threshold):
            self.config.BE_SL_MIN_PROGRESS_R = threshold
            ctx = {
                "fee": self.config.FEE_RATE,
                "slip": self.env["get_slippage"]("ETH"),
                "level1": self.config.PARTIAL_TP_LEVEL_1,
                "level2": self.config.PARTIAL_TP_LEVEL_2,
                "f1": self.config.PARTIAL_TP_FRACTION_1,
                "f2": self.config.PARTIAL_TP_FRACTION_2,
                "atr": 2.0,
                "risk_usdc": 1.0,
                "entry_costs": 0.1,
                "be_target": self.env["compute_guaranteed_floor_sl"](100, "LONG", "ETH"),
                "dt": datetime.now(timezone.utc),
                "tp_prices": self.env["compute_partial_tp_prices"](
                    100, 120, "LONG", 0.5, 0.75
                ),
            }
            return backtest.Pos("ETH", "LONG", 100, 90, 120, 10, ctx)

        bar = {"open": 100, "high": 107.5, "low": 100, "close": 107.5}
        delayed = make_position(1.0)
        backtest.manage_position(
            delayed, bar, datetime.now(timezone.utc), self.env, mode="polyline"
        )
        self.assertFalse(delayed.be_active)
        self.assertEqual(delayed.sl_source, "initial")

        activated = make_position(0.5)
        backtest.manage_position(
            activated, bar, datetime.now(timezone.utc), self.env, mode="polyline"
        )
        self.assertTrue(activated.be_active)
        self.assertEqual(activated.sl_source, "BE")

    def test_improved_defaults_are_explicit(self):
        self.assertEqual(self.config.RISK_REWARD, 2.0)
        self.assertEqual(self.config.BE_SL_MIN_PROGRESS_R, 0.5)
        self.assertTrue(self.config.RANGE_DETECTION_ENABLED)
        self.assertFalse(self.config.TP3_ZONE_CAP_ENABLED)
        self.assertEqual(self.config.MAX_POSITIONS, 2)
        self.assertEqual(self.config.MAX_DAILY_LOSS_PCT, 0.02)


if __name__ == "__main__":
    unittest.main()
