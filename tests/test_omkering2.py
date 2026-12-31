import ast
import math
import unittest
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pandas as pd


BOT_PATH = Path(__file__).resolve().parents[1] / "omkering2.py"


class LogStub:
    def info(self, msg):
        pass

    def error(self, msg):
        pass

    def warning(self, msg):
        pass

    def debug(self, msg):
        pass


class ConfigStub:
    SMC_ZONE_PROXIMITY_ATR = 1.0
    SMC_SWING_LEN = 10
    SMC_HIST_KEEP = 20
    SMC_BOX_WIDTH = 2.5
    SMC_ATR_LEN = 50
    SMC_OVERLAP_ATR_MULT = 2.0
    ENTRY_SIGNAL_CLOSED_BAR = False
    ATR_LEN = 14
    ATR_SL_MULT = 2.0
    FEE_RATE = 0.0002

    def get_contract_size(self, coin):
        return 0.01


class PositionStub:
    def __init__(self, side, entry_price=100.0, size=10.0):
        self.coin = "TEST"
        self.side = side
        self.entry_price = entry_price
        self.size = size


def load_bot_functions():
    source = BOT_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    names = {
        "ema",
        "atr_wilder",
        "wavetrend_compute",
        "_cached_core_indicators",
        "analyse_entry_1h",
        "safe_float",
        "compute_gross_pnl",
        "roundtrip_net_and_fees",
        "projected_net_after_fees",
        "SMCLiteZone",
        "smc_lite_zones_compute",
        "smc_zone_distance",
        "nearest_smc_zone",
        "find_wt_exit_zone",
    }
    pieces = [
        ast.get_source_segment(source, node)
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names
    ]
    env = {
        "np": np,
        "pd": pd,
        "math": math,
        "Any": Any,
        "Dict": Dict,
        "List": List,
        "SMC_SWING_LEN": 10,
        "SMC_HIST_KEEP": 20,
        "SMC_BOX_WIDTH": 2.5,
        "SMC_ATR_LEN": 50,
        "SMC_OVERLAP_ATR_MULT": 2.0,
        "WT_CHANNEL_LEN": 10,
        "WT_AVG_LEN": 21,
        "WT_OB_LEVEL": 60.0,
        "WT_OS_LEVEL": -60.0,
        "_ANALYSIS_IND_CACHE": {},
        "_ANALYSIS_IND_CACHE_MAX": 32,
        "_SMC_DIAG": {},
        "log": LogStub(),
        "CONFIG": ConfigStub(),
        "get_slippage": lambda coin: 0.0004,
    }
    exec("\n\n".join(pieces), env)
    return env


BOT = load_bot_functions()


class Omkering2Tests(unittest.TestCase):
    def test_smc_zones_are_active_and_ordered(self):
        n = 240
        x = np.arange(n)
        close = 100 + 8 * np.sin(x / 9.0) + 0.01 * x
        df = pd.DataFrame({
            "open": close - 0.2,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
            "volume": np.ones(n),
        })
        zones = BOT["smc_lite_zones_compute"](df, coin="TEST")
        self.assertTrue(zones)
        self.assertTrue(all(zone.top > zone.bottom for zone in zones))
        self.assertTrue(all(not zone.violated for zone in zones))
        self.assertEqual(
            [zone.bar_from_end for zone in zones],
            sorted(zone.bar_from_end for zone in zones),
        )

    def test_analysis_returns_smc_zones(self):
        n = 240
        x = np.arange(n)
        close = 100 + 8 * np.sin(x / 9.0) + 0.01 * x
        df = pd.DataFrame({
            "open": close - 0.2,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
            "volume": np.ones(n),
        }, index=pd.date_range("2026-01-01", periods=n, freq="h", tz="UTC"))
        analysis = BOT["analyse_entry_1h"](df, coin="TEST")
        self.assertTrue(analysis["ok"])
        self.assertEqual(analysis["zones_count"], len(analysis["zones_all"]))
        self.assertIn("near_supply_zone", analysis)
        self.assertIn("near_demand_zone", analysis)

    def test_nearest_zone_respects_side_and_distance(self):
        zone_class = BOT["SMCLiteZone"]
        supply = zone_class("bear", 110, 108, 109, 5, 10, 10, 20)
        demand = zone_class("bull", 92, 90, 91, 5, 10, 10, 20)
        nearest = BOT["nearest_smc_zone"]
        self.assertIs(nearest([supply], "bear", 107, 2), supply)
        self.assertIsNone(nearest([supply], "bear", 100, 2))
        self.assertIs(nearest([demand], "bull", 93, 2), demand)
        self.assertIsNone(nearest([demand], "bull", 100, 2))

    def test_wt_exit_requires_opposite_color_and_near_opposite_zone(self):
        zone_class = BOT["SMCLiteZone"]
        supply = zone_class("bear", 110, 108, 109, 5, 10, 10, 20)
        demand = zone_class("bull", 92, 90, 91, 5, 10, 10, 20)
        find_zone = BOT["find_wt_exit_zone"]
        zones = [supply, demand]
        self.assertIs(
            find_zone(PositionStub("LONG"), {"ok": True, "wt_bear": True}, 107, zones, 2),
            supply,
        )
        self.assertIsNone(
            find_zone(PositionStub("LONG"), {"ok": True, "wt_bear": True}, 100, zones, 2)
        )
        self.assertIs(
            find_zone(PositionStub("SHORT"), {"ok": True, "wt_bull": True}, 93, zones, 2),
            demand,
        )
        self.assertIsNone(
            find_zone(PositionStub("LONG"), {"ok": True, "wt_bull": True}, 107, zones, 2)
        )

    def test_projected_net_uses_entry_and_exit_costs(self):
        projected = BOT["projected_net_after_fees"]
        self.assertGreater(projected(PositionStub("LONG"), 102), 0)
        self.assertLess(projected(PositionStub("LONG"), 100.01), 0)
        self.assertGreater(projected(PositionStub("SHORT"), 98), 0)
        self.assertLess(projected(PositionStub("SHORT"), 99.99), 0)
        net, fees = BOT["roundtrip_net_and_fees"](
            "TEST", "LONG", 100, 102, 10, 0.0002, 0.0004
        )
        self.assertTrue(math.isclose(net, 0.18788, rel_tol=1e-9))
        self.assertTrue(math.isclose(fees, 0.01212, rel_tol=1e-9))


if __name__ == "__main__":
    unittest.main()
