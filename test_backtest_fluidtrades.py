import unittest
from datetime import datetime, timedelta, timezone

import pandas as pd

from backtest_fluidtrades import (
    BacktestEngine,
    Position,
    Settings,
    compute_size_for_risk,
    parse_dt,
    subtract_months,
)


class BacktestTests(unittest.TestCase):
    def test_subtract_months(self):
        value = datetime(2026, 12, 30, tzinfo=timezone.utc)
        self.assertEqual(subtract_months(value, 3), datetime(2026, 9, 30, tzinfo=timezone.utc))

    def test_end_date_is_inclusive(self):
        self.assertEqual(
            parse_dt("2026-12-30", end=True), datetime(2026, 12, 31, tzinfo=timezone.utc)
        )

    def test_risk_sizing_uses_bot_contract_size(self):
        settings = Settings()
        result = compute_size_for_risk(150.0, 100.0, 95.0, 0.005, 2, "ETH", 0.01, settings)
        self.assertIsNotNone(result)
        self.assertGreater(result[0], 0)

    def test_risk_sizing_rejects_minimum_size_over_budget(self):
        settings = Settings()
        result = compute_size_for_risk(150.0, 100.0, 70.0, 0.005, 2, "ETH", 0.01, settings)
        self.assertIsNone(result)

    def test_min_contracts_one_allows_smaller_position(self):
        settings = Settings(min_contracts=1)
        result = compute_size_for_risk(150.0, 100.0, 70.0, 0.005, 2, "ETH", 0.01, settings)
        self.assertIsNotNone(result)
        self.assertEqual(result[0], 1.0)

    def make_engine_and_position(self):
        settings = Settings()
        engine = BacktestEngine(settings, {"ETH": {"contract_size": 0.01, "tick_size": 0.01}})
        position = Position(
            coin="ETH",
            side="LONG",
            entry_price=100.0,
            size=4.0,
            initial_size=4.0,
            sl_price=90.0,
            tp_price=110.0,
            sl_source="SMC_DEMAND_ZONE",
            entry_time=datetime(2026, 1, 1, tzinfo=timezone.utc),
            contract_size=0.01,
            tick_size=0.01,
            slippage=0.0004,
            leverage=2,
            margin_used=20.0,
            liq_price=50.0,
            atr_entry=2.0,
            risk_distance_pct=0.1,
            effective_tp_level_2=0.75,
            is_range=False,
            tp_capped=False,
            signal_ts="2026-01-01T00:00:00+00:00",
        )
        engine.positions["ETH"] = position
        engine.last_prices["ETH"] = 100.0
        return engine, position

    def test_partial_tp_reduces_position(self):
        engine, position = self.make_engine_and_position()
        ts = datetime(2026, 1, 1, 1, tzinfo=timezone.utc)
        engine.take_partials(position, 1.0, ts)
        self.assertEqual(position.size, 1.0)
        self.assertEqual(position.partial_count, 2)
        self.assertIn("ETH", engine.positions)

    def test_final_close_creates_trade(self):
        engine, position = self.make_engine_and_position()
        ts = datetime(2026, 1, 1, 2, tzinfo=timezone.utc)
        engine.close_contracts(position, 110.0, position.size, "TP", ts)
        self.assertNotIn("ETH", engine.positions)
        self.assertEqual(len(engine.trades), 1)
        self.assertEqual(engine.trades[0].reason, "TP")
        self.assertEqual(engine.trades[0].partial_count, 0)
        self.assertGreater(engine.trades[0].pnl, 0)

    def test_manage_position_uses_bar_close_for_exit(self):
        engine, position = self.make_engine_and_position()
        ts = datetime(2026, 1, 1, 3, tzinfo=timezone.utc)
        bar = pd.Series({"open": 100.0, "high": 101.0, "low": 89.0, "close": 95.0})
        engine.manage_position("ETH", bar, ts, None)
        self.assertEqual(len(engine.trades), 1)
        self.assertEqual(engine.trades[0].exit_time, ts + timedelta(hours=1))


if __name__ == "__main__":
    unittest.main()
