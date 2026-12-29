import ast
import math
from pathlib import Path
from types import SimpleNamespace


BOT_PATH = Path(__file__).with_name("FluidStochrangeslip2_v203.py")
FUNCTION_NAMES = {
    "get_be_sl_min_profit_pct",
    "get_be_sl_cost_buffer_pct",
    "get_roundtrip_cost_pct",
    "_outward_tick",
    "compute_breakeven_sl",
    "be_sl_trigger_buffer",
    "be_sl_triggered",
    "compute_guaranteed_floor_sl",
    "get_guaranteed_min_profit_pct",
}


class FakeConfig:
    MIN_NET_PROFIT_PCT = 0.0005
    PROFIT_MARGIN_PCT = 0.002
    BE_SL_INCLUDE_PROFIT_MARGIN = True
    FEE_RATE = 0.0002
    BE_SL_EXTRA_BUFFER_PCT = 0.001

    def get_tick_size(self, coin):
        return {"SOL": 0.01, "ADA": 0.0001}.get(coin, 0.01)


def load_functions():
    tree = ast.parse(BOT_PATH.read_text(encoding="utf-8"))
    nodes = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in FUNCTION_NAMES
    ]
    assert {node.name for node in nodes} == FUNCTION_NAMES
    namespace = {
        "math": math,
        "CONFIG": FakeConfig(),
        "get_slippage": lambda coin: 0.0008 if coin == "SOL" else 0.001,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(BOT_PATH), "exec"), namespace)
    return namespace


def main():
    ns = load_functions()
    buffer_pct = ns["get_be_sl_cost_buffer_pct"]("SOL")
    assert math.isclose(buffer_pct, 0.006, rel_tol=0, abs_tol=1e-12), buffer_pct

    short_sl, short_improved = ns["compute_breakeven_sl"](59.11, 59.10, "SHORT", "SOL")
    short_raw = 59.11 * (1.0 - buffer_pct)
    assert short_improved
    assert short_sl < 59.11
    assert short_sl <= short_raw
    assert math.isclose(short_sl, 58.75, rel_tol=0, abs_tol=1e-9), short_sl

    long_sl, long_improved = ns["compute_breakeven_sl"](59.11, 59.00, "LONG", "SOL")
    long_raw = 59.11 * (1.0 + buffer_pct)
    assert long_improved
    assert long_sl > 59.11
    assert long_sl >= long_raw
    assert math.isclose(long_sl, 59.47, rel_tol=0, abs_tol=1e-9), long_sl

    assert math.isclose(ns["_outward_tick"]("SOL", 59.106, "SHORT"), 59.10, abs_tol=1e-9)
    assert math.isclose(ns["_outward_tick"]("SOL", 59.104, "LONG"), 59.11, abs_tol=1e-9)

    old_long = 60.00
    assert ns["compute_breakeven_sl"](59.11, old_long, "LONG", "SOL") == (old_long, False)
    old_short = 58.00
    assert ns["compute_breakeven_sl"](59.11, old_short, "SHORT", "SOL") == (old_short, False)

    assert ns["compute_guaranteed_floor_sl"](59.11, "SHORT", "SOL") == short_sl
    assert ns["compute_guaranteed_floor_sl"](59.11, "LONG", "SOL") == long_sl
    assert ns["compute_breakeven_sl"](float("nan"), 59.0, "SHORT", "SOL") == (59.0, False)
    assert ns["compute_guaranteed_floor_sl"](59.11, "INVALID", "SOL") is None

    assert not ns["be_sl_triggered"](58.80, short_sl, "SHORT", "SOL")
    assert ns["be_sl_triggered"](58.69, short_sl, "SHORT", "SOL")
    assert ns["be_sl_triggered"](59.60, long_sl, "LONG", "SOL")
    assert not ns["be_sl_triggered"](59.20, long_sl, "LONG", "SOL")

    fee = FakeConfig.FEE_RATE
    slip = 0.0008
    for side, entry, sl in (("SHORT", 59.11, short_sl), ("LONG", 59.11, long_sl)):
        adverse_exit = sl * (1.0 + slip) if side == "SHORT" else sl * (1.0 - slip)
        gross_pct = ((entry - adverse_exit) if side == "SHORT" else (adverse_exit - entry)) / entry
        fees_pct = fee * (1.0 + adverse_exit / entry)
        net_pct = gross_pct - fees_pct
        assert net_pct > 0, (side, net_pct)

    print(f"buffer={buffer_pct * 100:.3f}%")
    print(f"SOL SHORT: entry=59.11 old_sl=59.10 new_sl={short_sl:.2f}")
    print(f"SOL LONG: entry=59.11 old_sl=59.00 new_sl={long_sl:.2f}")
    print("ALL BE-SL TESTS PASSED")


if __name__ == "__main__":
    main()
