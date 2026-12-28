"""Python port of FluidTrades - SMC Lite by Pmgjiv.

Original Pine script: MPL-2.0, https://mozilla.org/MPL/2.0/
"""

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd


def atr_wilder(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 50) -> pd.Series:
    previous_close = close.shift(1)
    true_range = pd.concat([
        high - low,
        (high - previous_close).abs(),
        (low - previous_close).abs(),
    ], axis=1).max(axis=1)
    return true_range.ewm(alpha=1 / period, adjust=False).mean()


def _push_front(values: List[Any], value: Any, limit: int) -> List[Any]:
    return [value] + values[:max(0, limit - 1)]


def _is_pivot_high(high: np.ndarray, index: int, length: int) -> bool:
    pivot = index - length
    if pivot - length < 0 or pivot + length >= len(high):
        return False
    window = high[pivot - length:pivot + length + 1]
    if not np.isfinite(window).all():
        return False
    return bool(window[length] == window.max() and np.sum(window == window[length]) == 1)


def _is_pivot_low(low: np.ndarray, index: int, length: int) -> bool:
    pivot = index - length
    if pivot - length < 0 or pivot + length >= len(low):
        return False
    window = low[pivot - length:pivot + length + 1]
    if not np.isfinite(window).all():
        return False
    return bool(window[length] == window.min() and np.sum(window == window[length]) == 1)


def _make_zone(kind: str, value: float, left_bar: int, right_bar: int,
               atr: float, box_width: float) -> Optional[Dict[str, Any]]:
    if not np.isfinite(value) or not np.isfinite(atr) or atr <= 0:
        return None
    buffer_size = atr * (box_width / 10.0)
    if kind == "supply":
        top = float(value)
        bottom = top - buffer_size
    else:
        bottom = float(value)
        top = bottom + buffer_size
    return {
        "kind": kind,
        "top": float(top),
        "bottom": float(bottom),
        "poi": float((top + bottom) / 2.0),
        "left_bar": int(left_bar),
        "right_bar": int(right_bar),
    }


def _overlaps(zone: Dict[str, Any], zones: List[Dict[str, Any]], atr: float) -> bool:
    return any(abs(zone["poi"] - other["poi"]) <= 2.0 * atr for other in zones)


def _remove_broken(zones: List[Dict[str, Any]], close: float,
                   bos_zones: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    remaining = []
    for zone in zones:
        broken = ((zone["kind"] == "supply" and close >= zone["top"])
                  or (zone["kind"] == "demand" and close <= zone["bottom"]))
        if broken:
            bos_zones[:] = _push_front(bos_zones, zone, 5)
        else:
            remaining.append(zone)
    return remaining


def analyse_smc_30m(df: Optional[pd.DataFrame], swing_length: int = 10,
                    history_of_demand_to_keep: int = 20,
                    box_width: float = 2.5) -> Dict[str, Any]:
    result: Dict[str, Any] = {"ok": False, "error": "init"}
    if df is None or len(df) < 2:
        result["error"] = "geen 30m data"
        return result
    swing_length = max(1, int(swing_length))
    history_of_demand_to_keep = max(1, int(history_of_demand_to_keep))
    box_width = max(0.1, float(box_width))
    closed = df.iloc[:-1]
    minimum_bars = max(60, swing_length * 4 + 20)
    if len(closed) < minimum_bars:
        result["error"] = f"te weinig gesloten 30m bars ({len(closed)} < {minimum_bars})"
        return result
    try:
        high = closed["high"].astype(float).to_numpy()
        low = closed["low"].astype(float).to_numpy()
        close_values = closed["close"].astype(float).to_numpy()
        atr_values = atr_wilder(
            closed["high"].astype(float),
            closed["low"].astype(float),
            closed["close"].astype(float),
            50,
        ).to_numpy()
        supply_zones: List[Dict[str, Any]] = []
        demand_zones: List[Dict[str, Any]] = []
        supply_bos: List[Dict[str, Any]] = []
        demand_bos: List[Dict[str, Any]] = []
        swing_high_values: List[float] = []
        swing_low_values: List[float] = []
        swing_high_bns: List[int] = []
        swing_low_bns: List[int] = []
        for index in range(len(closed)):
            pivot_high = _is_pivot_high(high, index, swing_length)
            pivot_low = _is_pivot_low(low, index, swing_length)
            atr = float(atr_values[index]) if np.isfinite(atr_values[index]) else 0.0
            if pivot_high:
                pivot_index = index - swing_length
                swing_high_values = _push_front(swing_high_values, float(high[pivot_index]), 5)
                swing_high_bns = _push_front(swing_high_bns, pivot_index, 5)
                zone = _make_zone(
                    "supply", swing_high_values[0], swing_high_bns[0], index,
                    atr, box_width,
                )
                if zone is not None and not _overlaps(zone, supply_zones, atr):
                    supply_zones = _push_front(supply_zones, zone, history_of_demand_to_keep)
            elif pivot_low:
                pivot_index = index - swing_length
                swing_low_values = _push_front(swing_low_values, float(low[pivot_index]), 5)
                swing_low_bns = _push_front(swing_low_bns, pivot_index, 5)
                zone = _make_zone(
                    "demand", swing_low_values[0], swing_low_bns[0], index,
                    atr, box_width,
                )
                if zone is not None and not _overlaps(zone, demand_zones, atr):
                    demand_zones = _push_front(demand_zones, zone, history_of_demand_to_keep)
            close = float(close_values[index])
            supply_zones = _remove_broken(supply_zones, close, supply_bos)
            demand_zones = _remove_broken(demand_zones, close, demand_bos)
            for zone in supply_zones + demand_zones:
                zone["right_bar"] = index + 100
        finite_atr = atr_values[np.isfinite(atr_values)]
        last_atr = float(finite_atr[-1]) if len(finite_atr) else 0.0
        last = closed.iloc[-1]
        result.update({
            "ok": True,
            "error": "",
            "supply_zones": supply_zones,
            "demand_zones": demand_zones,
            "supply_bos": supply_bos,
            "demand_bos": demand_bos,
            "atr": last_atr,
            "last_closed": {
                "ts": str(closed.index[-1]),
                "open": float(last["open"]),
                "high": float(last["high"]),
                "low": float(last["low"]),
                "close": float(last["close"]),
            },
            "bars": int(len(closed)),
            "swing_length": swing_length,
            "history_of_demand_to_keep": history_of_demand_to_keep,
            "box_width": box_width,
        })
        return result
    except Exception as exc:
        result["error"] = f"SMC analyse fout: {exc}"
        return result


def evaluate_smc_entry(smc: Dict[str, Any], price: float, direction: str,
                       require_confirmation: bool = True,
                       buffer_atr: float = 1.0) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "allowed": False,
        "reason": "",
        "confirmation": None,
        "blocking_zone": None,
    }
    if not smc.get("ok"):
        result["reason"] = smc.get("error") or "SMC 30m data niet beschikbaar"
        return result
    if direction not in ("LONG", "SHORT"):
        result["reason"] = "ongeldige richting"
        return result
    try:
        price = float(price)
        atr = max(0.0, float(smc.get("atr", 0.0) or 0.0))
        buffer_size = atr * max(0.0, float(buffer_atr))
        last = smc["last_closed"]
        if direction == "SHORT":
            for zone in smc.get("demand_zones", []):
                inside = zone["bottom"] <= price <= zone["top"]
                directly_above = 0.0 <= price - zone["top"] <= buffer_size
                if inside or directly_above:
                    result["reason"] = "SMC demandzone blokkeert SHORT"
                    result["blocking_zone"] = zone
                    return result
            if require_confirmation:
                for zone in smc.get("supply_zones", []):
                    if zone["top"] < price:
                        continue
                    touched_supply = float(last["high"]) >= zone["top"]
                    rejected = touched_supply and float(last["close"]) < zone["poi"]
                    broken_down = float(last["close"]) <= zone["bottom"]
                    if rejected or broken_down:
                        result["allowed"] = True
                        result["reason"] = "SMC bearish supplybevestiging"
                        result["confirmation"] = zone
                        return result
                result["reason"] = "SMC geen bearish supplybevestiging"
                return result
        else:
            for zone in smc.get("supply_zones", []):
                inside = zone["bottom"] <= price <= zone["top"]
                directly_below = 0.0 <= zone["bottom"] - price <= buffer_size
                if inside or directly_below:
                    result["reason"] = "SMC supplyzone blokkeert LONG"
                    result["blocking_zone"] = zone
                    return result
            if require_confirmation:
                for zone in smc.get("demand_zones", []):
                    if zone["bottom"] > price:
                        continue
                    touched_demand = float(last["low"]) <= zone["bottom"]
                    rejected = touched_demand and float(last["close"]) > zone["poi"]
                    broken_up = float(last["close"]) >= zone["top"]
                    if rejected or broken_up:
                        result["allowed"] = True
                        result["reason"] = "SMC bullish demandbevestiging"
                        result["confirmation"] = zone
                        return result
                result["reason"] = "SMC geen bullish demandbevestiging"
                return result
        result["allowed"] = True
        result["reason"] = "SMC filter OK"
        return result
    except Exception as exc:
        result["reason"] = f"SMC filter fout: {exc}"
        return result
