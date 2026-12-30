#!/usr/bin/env python3
"""Backtest van FluidStochrangeslip2c v203 over een configureerbare periode."""

from __future__ import annotations

import argparse
import calendar
import json
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

DEFAULT_COINS = ["ETH", "AAVE", "APE", "SOL", "ADA", "AVAX", "XRP", "LINK"]
DEFAULT_CONTRACT_SIZE = {
    "ETH": 0.01,
    "AAVE": 0.1,
    "APE": 10.0,
    "SOL": 1.0,
    "ADA": 100.0,
    "AVAX": 1.0,
    "XRP": 100.0,
    "LINK": 1.0,
}
DEFAULT_TICK_SIZE = {
    "ETH": 0.01,
    "AAVE": 0.01,
    "APE": 0.001,
    "SOL": 0.01,
    "ADA": 0.0001,
    "AVAX": 0.01,
    "XRP": 0.0001,
    "LINK": 0.01,
}
DEFAULT_SLIPPAGE = {
    "ETH": 0.0004,
    "AAVE": 0.0010,
    "APE": 0.0014,
    "SOL": 0.0008,
    "ADA": 0.0010,
    "AVAX": 0.0008,
    "XRP": 0.0010,
    "LINK": 0.0008,
}
AMS_TZ = ZoneInfo("Europe/Amsterdam")


@dataclass
class Settings:
    start_equity: float = 150.0
    risk_per_trade: float = 0.005
    min_contracts: int = 4
    max_positions: int = 3
    daily_stop: float = 0.03
    leverage: int = 2
    fee_rate: float = 0.0002
    risk_reward: float = 1.5
    partial_tp_enabled: bool = True
    partial_fraction_1: float = 0.50
    partial_fraction_2: float = 0.25
    partial_level_1: float = 0.50
    partial_level_2: float = 0.75
    range_tp_level_2: float = 0.60
    min_net_profit: float = 0.0005
    profit_margin: float = 0.002
    be_extra_buffer: float = 0.001
    be_sl_enabled: bool = True
    trailing_enabled: bool = True
    trailing_activation_r: float = 1.0
    trailing_atr_mult: float = 1.0
    trailing_min_step: float = 0.0005
    zone_sl_buffer_ticks: int = 4
    sl_zone_atr_min_mult: float = 0.3
    sl_abs_max_distance_pct: float = 0.25
    tp1_min_roundtrip_mult: float = 1.5
    range_detection_enabled: bool = False
    range_atr_pct_threshold: float = 0.008
    range_price_change_pct_threshold: float = 0.015
    range_lookback_bars: int = 14
    tp3_zone_cap_enabled: bool = True
    setup_max_age_bars: int = 3
    entry_bar_min: int = 0
    entry_bar_max: int = 3
    utbot_signal_lookback: int = 14
    cooldown_sec: int = 300
    entry_signature_ttl_sec: int = 43200
    liq_mmr: float = 0.008
    dynamic_zone_sl: bool = True
    cap_zone_sl_widening: bool = False


@dataclass
class Zone:
    side: str
    top: float
    bottom: float
    poi: float
    bar_from_end: int
    created_idx: int
    pivot_idx: int
    violated: bool = False

    @property
    def kind(self) -> str:
        return "DEMAND" if self.side == "bull" else "SUPPLY"


@dataclass
class Position:
    coin: str
    side: str
    entry_price: float
    size: float
    initial_size: float
    sl_price: float
    tp_price: float
    sl_source: str
    entry_time: datetime
    contract_size: float
    tick_size: float
    slippage: float
    leverage: int
    margin_used: float
    liq_price: float
    atr_entry: float
    risk_distance_pct: float
    effective_tp_level_2: float
    is_range: bool
    tp_capped: bool
    signal_ts: str
    pnl: float = 0.0
    partial_count: int = 0
    tp1_done: bool = False
    tp2_done: bool = False
    be_sl_applied: bool = False
    be_sl_price: float = 0.0
    trailing_active: bool = False
    trailing_peak_price: float = 0.0
    trailing_sl_price: float = 0.0
    entry_zone_top: float = 0.0
    entry_zone_bottom: float = 0.0


@dataclass
class Trade:
    coin: str
    side: str
    entry_time: datetime
    exit_time: datetime
    entry_price: float
    exit_price: float
    initial_size: float
    pnl: float
    reason: str
    sl_source: str
    partial_count: int
    tp_capped: bool
    is_range: bool


def ema(close: pd.Series, period: int) -> pd.Series:
    return close.ewm(span=period, adjust=False).mean()


def atr_wilder(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    prev_close = close.shift(1)
    tr = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)
    return tr.ewm(alpha=1 / period, adjust=False).mean()


def utbot_compute(df: pd.DataFrame, key_value: float = 2.0, atr_period: int = 1):
    close = df["close"].astype(float)
    c = close.values
    atr = atr_wilder(df["high"], df["low"], df["close"], atr_period).values
    n = len(c)
    stop = np.full(n, np.nan)
    pos = np.zeros(n)
    buy = np.zeros(n, dtype=bool)
    sell = np.zeros(n, dtype=bool)
    for i in range(1, n):
        if not np.isfinite(c[i]) or not np.isfinite(c[i - 1]):
            continue
        if not np.isfinite(atr[i]) or atr[i] <= 0:
            continue
        nloss = key_value * atr[i]
        prev_stop = stop[i - 1]
        if np.isnan(prev_stop):
            stop[i] = c[i] - nloss if c[i] >= c[i - 1] else c[i] + nloss
            continue
        if c[i] > prev_stop and c[i - 1] > prev_stop:
            stop[i] = max(prev_stop, c[i] - nloss)
        elif c[i] < prev_stop and c[i - 1] < prev_stop:
            stop[i] = min(prev_stop, c[i] + nloss)
        elif c[i] > prev_stop:
            stop[i] = c[i] - nloss
        else:
            stop[i] = c[i] + nloss
        if c[i - 1] < prev_stop and c[i] > stop[i]:
            buy[i] = True
            pos[i] = 1.0
        elif c[i - 1] > prev_stop and c[i] < stop[i]:
            sell[i] = True
            pos[i] = -1.0
        else:
            pos[i] = pos[i - 1]
    idx = close.index
    return (
        pd.Series(stop, index=idx),
        pd.Series(buy, index=idx),
        pd.Series(sell, index=idx),
        pd.Series(pos, index=idx),
    )


def wavetrend_compute(df: pd.DataFrame, channel_len: int = 10, avg_len: int = 21):
    hlc3 = (df["high"].astype(float) + df["low"].astype(float) + df["close"].astype(float)) / 3.0
    esa = ema(hlc3, channel_len)
    d = ema((hlc3 - esa).abs(), channel_len)
    ci = (hlc3 - esa) / (0.015 * d).replace(0.0, np.nan)
    wt1 = ema(ci, avg_len)
    wt2 = wt1.rolling(4).mean()
    return wt1, wt2


def htf_stochastic_direction(df_4h: Optional[pd.DataFrame]):
    result = {"available": False, "direction": 0, "sto_k": None, "sto_d": None}
    if df_4h is None or len(df_4h) < 14:
        return result
    high = df_4h["high"].astype(float)
    low = df_4h["low"].astype(float)
    close = df_4h["close"].astype(float)
    lowest = low.rolling(window=7, min_periods=7).min()
    highest = high.rolling(window=7, min_periods=7).max()
    denom = (highest - lowest).replace(0, np.nan)
    raw_k = (close - lowest) / denom * 100.0
    k_series = raw_k.rolling(window=3, min_periods=3).mean()
    d_series = k_series.rolling(window=3, min_periods=3).mean()
    k_current = float(k_series.iloc[-1])
    d_current = float(d_series.iloc[-1])
    if not np.isfinite(k_current) or not np.isfinite(d_current):
        return result
    direction = 1 if k_current > d_current else (-1 if k_current < d_current else 0)
    result.update(
        {
            "available": True,
            "direction": direction,
            "sto_k": k_current,
            "sto_d": d_current,
        }
    )
    return result


def detect_range_regime(df: pd.DataFrame, settings: Settings, atr_value: Optional[float] = None):
    result = {"is_range": False, "reason": "onvoldoende data"}
    if df is None or len(df) < max(20, settings.range_lookback_bars + 2):
        return result
    close = df["close"].astype(float)
    price = float(close.iloc[-1])
    if price <= 0:
        return result
    atr_val = atr_value
    if atr_val is None or not np.isfinite(atr_val) or atr_val <= 0:
        atr_val = float(atr_wilder(df["high"], df["low"], df["close"], 14).iloc[-1])
    atr_pct = atr_val / price
    lb = min(settings.range_lookback_bars, len(close) - 1)
    old_price = float(close.iloc[-1 - lb]) if lb >= 1 else price
    price_change_pct = abs(price - old_price) / old_price if old_price > 0 else 0.0
    atr_low = atr_pct < settings.range_atr_pct_threshold
    price_low = price_change_pct < settings.range_price_change_pct_threshold
    result.update(
        {
            "is_range": bool(atr_low or price_low),
            "atr_pct": atr_pct,
            "price_change_pct": price_change_pct,
            "reason": "range" if atr_low or price_low else "geen range",
        }
    )
    return result


def smc_lite_zones_compute(
    df: pd.DataFrame,
    swing_len: int = 6,
    hist_keep: int = 20,
    box_width: float = 10.0,
    atr_len: int = 50,
    overlap_mult: float = 1.0,
):
    swing_len = max(2, int(swing_len))
    hist_keep = max(2, int(hist_keep))
    box_width = max(1.0, float(box_width))
    atr_len = max(5, int(atr_len))
    overlap_mult = max(0.0, float(overlap_mult))
    h = df["high"].astype(float).values
    l = df["low"].astype(float).values
    c = df["close"].astype(float).values
    n = len(c)
    warmup = atr_len + 2 * swing_len + 3
    if n <= warmup + 2:
        return []
    atr = atr_wilder(df["high"], df["low"], df["close"], atr_len).values
    pivots = []
    for p in range(swing_len, n - swing_len):
        confirm = p + swing_len
        if confirm <= warmup:
            continue
        w_high = h[p - swing_len : p + swing_len + 1]
        w_low = l[p - swing_len : p + swing_len + 1]
        if not np.isfinite(w_high).all() or not np.isfinite(w_low).all():
            continue
        if h[p] >= w_high.max():
            pivots.append((confirm, p, 1, float(h[p])))
        elif l[p] <= w_low.min():
            pivots.append((confirm, p, -1, float(l[p])))
    supply: list[dict] = []
    demand: list[dict] = []

    def kill_pass(zones: list[dict], upto_bar: int):
        for z in zones:
            if not z["on"]:
                continue
            start = max(z["x1"] + 1, z["checked"] + 1)
            if start > upto_bar:
                continue
            seg = c[start : upto_bar + 1]
            if len(seg) == 0:
                continue
            if z["side"] == "bear":
                hit = np.nonzero(seg >= z["top"])[0]
            else:
                hit = np.nonzero(seg <= z["bottom"])[0]
            if len(hit) > 0:
                z["on"] = False
                z["died_bar"] = start + int(hit[0])
            else:
                z["checked"] = upto_bar

    for confirm, p, ptype, price in pivots:
        kill_pass(supply, confirm - 1)
        kill_pass(demand, confirm - 1)
        a_prev = float(atr[confirm - 1]) if confirm - 1 < len(atr) else 0.0
        if not np.isfinite(a_prev) or a_prev <= 0.0:
            continue
        atr_buf = a_prev * box_width / 10.0
        atr_thr = a_prev * overlap_mult
        if ptype == 1:
            top = price
            bottom = top - atr_buf
            mid = (top + bottom) / 2.0
            if not all(abs(mid - z["poi"]) > atr_thr for z in supply if z["on"]):
                continue
            if len(supply) >= hist_keep:
                supply.pop(0)
            supply.append(
                {
                    "side": "bear",
                    "top": top,
                    "bottom": bottom,
                    "poi": mid,
                    "x1": p,
                    "on": True,
                    "checked": confirm - 1,
                }
            )
        else:
            bottom = price
            top = bottom + atr_buf
            mid = (top + bottom) / 2.0
            if not all(abs(mid - z["poi"]) > atr_thr for z in demand if z["on"]):
                continue
            if len(demand) >= hist_keep:
                demand.pop(0)
            demand.append(
                {
                    "side": "bull",
                    "top": top,
                    "bottom": bottom,
                    "poi": mid,
                    "x1": p,
                    "on": True,
                    "checked": confirm - 1,
                }
            )
    kill_pass(supply, n - 1)
    kill_pass(demand, n - 1)
    zones = []
    for z in supply + demand:
        zones.append(
            Zone(
                side=z["side"],
                top=z["top"],
                bottom=z["bottom"],
                poi=z["poi"],
                bar_from_end=int(n - 1 - z["x1"]),
                created_idx=int(z["x1"]),
                pivot_idx=int(z["x1"]),
                violated=not z["on"],
            )
        )
    zones.sort(key=lambda z: z.bar_from_end)
    return zones


def swing_sl_level(df: pd.DataFrame, direction: str, swing_len: int = 5, max_bars: int = 60):
    n = len(df)
    if n < swing_len * 2 + 2:
        return None
    highs = df["high"].values.astype(float)
    lows = df["low"].values.astype(float)
    start = max(swing_len, n - 1 - int(max_bars))
    if direction == "LONG":
        for i in range(n - 1 - swing_len, start - 1, -1):
            w = lows[i - swing_len : i + swing_len + 1]
            if lows[i] < w.min():
                return float(lows[i])
        return float(np.min(lows[-swing_len * 2 :]))
    for i in range(n - 1 - swing_len, start - 1, -1):
        w = highs[i - swing_len : i + swing_len + 1]
        if highs[i] > w.max():
            return float(highs[i])
    return float(np.max(highs[-swing_len * 2 :]))


def quantize(price: float, tick_size: float) -> float:
    if tick_size <= 0:
        return float(price)
    return round(round(float(price) / tick_size) * tick_size, 10)


def roundtrip_cost_pct(coin: str, settings: Settings) -> float:
    return 2 * settings.fee_rate + 2 * DEFAULT_SLIPPAGE.get(coin.upper(), 0.001)


def min_tp_distance_pct(coin: str, settings: Settings) -> float:
    return roundtrip_cost_pct(coin, settings) + settings.min_net_profit + settings.profit_margin


def compute_size_for_risk(
    equity: float,
    entry: float,
    sl: float,
    risk_pct: float,
    leverage: int,
    coin: str,
    contract_size: float,
    settings: Settings,
):
    if equity <= 0 or entry <= 0 or sl <= 0 or risk_pct <= 0:
        return None
    risk_per_unit = abs(entry - sl)
    if risk_per_unit <= 0:
        return None
    roundtrip_pct = roundtrip_cost_pct(coin, settings)
    risk_usdc = equity * risk_pct
    fees_usdc = equity * roundtrip_pct
    risk_after_fees = risk_usdc - fees_usdc
    if risk_after_fees <= 0:
        return None
    size_raw = risk_after_fees / (risk_per_unit * contract_size)
    raw_size = max(0, int(size_raw))
    min_size = max(1, int(settings.min_contracts))
    size = max(1, raw_size, min_size)
    if size > raw_size:
        notional = size * contract_size * entry
        margin = notional / max(leverage, 1)
        if margin > equity * 0.98:
            return None
        bumped_risk_after_fees = max(
            0.0, risk_per_unit * size * contract_size - notional * roundtrip_pct
        )
        if bumped_risk_after_fees > risk_usdc:
            return None
    notional = size * contract_size * entry
    margin = notional / max(leverage, 1)
    if margin > equity:
        return None
    return float(size), notional, margin


def compute_breakeven_sl(
    entry: float, old_sl: float, side: str, coin: str, tick_size: float, settings: Settings
):
    min_profit = 2 * settings.min_net_profit + settings.profit_margin
    if settings.be_extra_buffer < 0:
        return old_sl, False
    buffer_pct = roundtrip_cost_pct(coin, settings) + min_profit + settings.be_extra_buffer
    if not np.isfinite(buffer_pct) or buffer_pct < 0:
        return old_sl, False
    if side == "LONG":
        raw = entry * (1.0 + buffer_pct)
    else:
        raw = entry * (1.0 - buffer_pct)
        if raw <= 0:
            return old_sl, False
    tick = float(tick_size)
    if side == "LONG":
        be = math.ceil((raw - tick * 1e-9) / tick) * tick if tick > 0 else raw
    else:
        be = math.floor((raw + tick * 1e-9) / tick) * tick if tick > 0 else raw
    old_valid = old_sl is not None and old_sl > 0
    if old_valid:
        if side == "LONG" and old_sl >= be:
            return old_sl, False
        if side == "SHORT" and old_sl <= be:
            return old_sl, False
    return float(be), True


def guaranteed_floor_sl(entry: float, side: str, coin: str, tick_size: float, settings: Settings):
    if side not in ("LONG", "SHORT"):
        return None
    floor, _ = compute_breakeven_sl(
        entry, 0.0 if side == "LONG" else float("inf"), side, coin, tick_size, settings
    )
    return floor if floor and floor > 0 else None


def analyse_entry(
    df: pd.DataFrame,
    df_4h: Optional[pd.DataFrame],
    coin: str,
    tick_size: float,
    settings: Settings,
):
    if df is None or len(df) < 60:
        return {"ok": False}
    coin = coin.upper()
    htf = htf_stochastic_direction(df_4h)
    htf_long_ok = bool(htf.get("available") and htf.get("direction") > 0)
    htf_short_ok = bool(htf.get("available") and htf.get("direction") < 0)
    try:
        price = float(df["close"].iloc[-1])
        utbot_stop, utbot_buy, utbot_sell, utbot_pos = utbot_compute(df)
        wt1, wt2 = wavetrend_compute(df)
        zones = smc_lite_zones_compute(df)
        eval_bar = 1
        wt_bull_reversal_bar = None
        wt_bear_reversal_bar = None
        for i in range(eval_bar, eval_bar + settings.entry_bar_max + 1):
            if len(wt1) <= i + 1 or len(wt2) <= i + 1:
                break
            x1_new = float(wt1.iloc[-i])
            x2_new = float(wt2.iloc[-i])
            x1_old = float(wt1.iloc[-i - 1])
            x2_old = float(wt2.iloc[-i - 1])
            if not all(math.isfinite(v) for v in (x1_new, x2_new, x1_old, x2_old)):
                continue
            if wt_bull_reversal_bar is None and x1_old <= x2_old and x1_new > x2_new:
                wt_bull_reversal_bar = i
            if wt_bear_reversal_bar is None and x1_old >= x2_old and x1_new < x2_new:
                wt_bear_reversal_bar = i
        wt_long_ok = wt_bull_reversal_bar is not None
        wt_short_ok = wt_bear_reversal_bar is not None
        sig_lb = max(2, settings.utbot_signal_lookback)
        utbot_signal_bar_long = None
        utbot_signal_bar_short = None
        for i in range(eval_bar, eval_bar + sig_lb):
            if len(utbot_buy) <= i or len(utbot_sell) <= i:
                break
            if utbot_signal_bar_long is None and bool(utbot_buy.iloc[-i]):
                utbot_signal_bar_long = i
            if utbot_signal_bar_short is None and bool(utbot_sell.iloc[-i]):
                utbot_signal_bar_short = i
            if utbot_signal_bar_long is not None and utbot_signal_bar_short is not None:
                break

        def candle_bullish(bar_from_end: int) -> bool:
            try:
                return float(df["close"].iloc[-int(bar_from_end)]) > float(
                    df["open"].iloc[-int(bar_from_end)]
                )
            except Exception:
                return False

        def candle_bearish(bar_from_end: int) -> bool:
            try:
                return float(df["close"].iloc[-int(bar_from_end)]) < float(
                    df["open"].iloc[-int(bar_from_end)]
                )
            except Exception:
                return False

        swing_sl_long = swing_sl_level(df, "LONG", 5)
        swing_sl_short = swing_sl_level(df, "SHORT", 5)

        def smc_zone_qualifies(zone: Zone, side: str, sig_bar: int) -> bool:
            if zone is None or zone.violated or zone.side != side or sig_bar > len(df):
                return False
            z_bar = int(zone.bar_from_end)
            if z_bar < sig_bar - 1:
                return False
            lo_idx = max(0, len(df) - max(z_bar, sig_bar) - 1)
            lows_seg = df["low"].iloc[lo_idx : len(df) - sig_bar + 1].values.astype(float)
            highs_seg = df["high"].iloc[lo_idx : len(df) - sig_bar + 1].values.astype(float)
            buf = 0.008
            if side == "bull":
                touched = len(lows_seg) > 0 and float(np.min(lows_seg)) <= zone.top * (1.0 + buf)
                near = len(lows_seg) > 0 and float(np.min(lows_seg)) <= zone.top * (1.0 + buf * 5.0)
            else:
                touched = len(highs_seg) > 0 and float(np.max(highs_seg)) >= zone.bottom * (1.0 - buf)
                near = len(highs_seg) > 0 and float(np.max(highs_seg)) >= zone.bottom * (1.0 - buf * 5.0)
            return bool(touched or near)

        def zone_sl_for(zone: Zone, side: str, ref_price: float, tick_size: float):
            if zone is None:
                return None, None
            buf = max(0, settings.zone_sl_buffer_ticks) * max(0.0, float(tick_size or 0.0))
            if side == "bull":
                sl = float(zone.bottom) - buf
                if not (sl > 0.0 and sl < ref_price):
                    return None, "ZONE_SL_INVALID"
                return float(sl), "SMC_DEMAND_ZONE"
            sl = float(zone.top) + buf
            if not (sl > 0.0 and sl > ref_price):
                return None, "ZONE_SL_INVALID"
            return float(sl), "SMC_SUPPLY_ZONE"

        def resolve_sl_chain(
            zone: Zone,
            side: str,
            ref_price: float,
            atr_now: float,
            tick_size: float,
            pullback_extreme: Optional[float],
            swing_level: Optional[float],
        ):
            min_risk = max(0.0, settings.sl_zone_atr_min_mult) * max(0.0, float(atr_now or 0.0))

            def apply_min_risk(sl, src):
                if sl is None:
                    return None, src
                if abs(ref_price - sl) < min_risk:
                    sl = ref_price - min_risk if side == "bull" else ref_price + min_risk
                return float(sl), src

            sl, src = zone_sl_for(zone, side, ref_price, tick_size)
            if sl is not None and src != "ZONE_SL_INVALID":
                return apply_min_risk(sl, src)
            if pullback_extreme is not None and pullback_extreme > 0:
                if side == "bull" and pullback_extreme < ref_price:
                    return apply_min_risk(float(pullback_extreme), "PULLBACK_SWING")
                if side == "bear" and pullback_extreme > ref_price:
                    return apply_min_risk(float(pullback_extreme), "PULLBACK_SWING")
            if swing_level is not None and swing_level > 0:
                if side == "bull" and swing_level < ref_price:
                    return apply_min_risk(float(swing_level), "PULLBACK_SWING")
                if side == "bear" and swing_level > ref_price:
                    return apply_min_risk(float(swing_level), "PULLBACK_SWING")
            return None, None

        def pullback_extreme(zone: Zone, side: str, sig_bar: int):
            z_bar = int(zone.bar_from_end) if zone else sig_bar
            start_idx = max(0, len(df) - max(z_bar, sig_bar) - 1)
            end_idx = len(df) - sig_bar + 1
            if side == "bull":
                seg = df["low"].iloc[start_idx:end_idx].values.astype(float)
                return float(np.min(seg)) if len(seg) else None
            seg = df["high"].iloc[start_idx:end_idx].values.astype(float)
            return float(np.max(seg)) if len(seg) else None

        atr_now = float(atr_wilder(df["high"], df["low"], df["close"], 14).iloc[-1])
        tick_size = float(tick_size)
        range_info = detect_range_regime(df, settings, atr_value=atr_now)
        is_range = bool(range_info.get("is_range"))
        range_filter_active = settings.range_detection_enabled and is_range
        effective_tp_level_2 = settings.range_tp_level_2 if is_range else settings.partial_level_2
        result = {
            "ok": True,
            "coin": coin,
            "price": price,
            "atr": atr_now,
            "tick_size": tick_size,
            "zones_all": zones,
            "is_range": is_range,
            "effective_tp_level_2": effective_tp_level_2,
            "htf": htf,
            "long_entry": False,
            "short_entry": False,
        }
        long_cond_ok = False
        long_tp_ref = None
        long_sl_ref = None
        long_entry_ref = None
        long_zone_used = None
        long_sl_source = None
        long_tp_capped = False
        long_sig_bar = None
        if utbot_signal_bar_long is not None and wt_long_ok and htf_long_ok:
            sig_bar = utbot_signal_bar_long
            if sig_bar - eval_bar <= settings.setup_max_age_bars and candle_bullish(sig_bar):
                long_sig_bar = sig_bar
                for z in zones:
                    if smc_zone_qualifies(z, "bull", sig_bar):
                        long_zone_used = z
                        break
                if long_zone_used is not None:
                    pb = pullback_extreme(long_zone_used, "bull", sig_bar)
                    sl_ref, sl_src = resolve_sl_chain(
                        long_zone_used, "bull", price, atr_now, tick_size, pb, swing_sl_long
                    )
                    long_sl_source = sl_src
                    if sl_ref is not None:
                        entry_ref = price
                        risk = abs(entry_ref - sl_ref)
                        if risk > 0 and risk / price <= settings.sl_abs_max_distance_pct:
                            tp_ref = entry_ref + settings.risk_reward * risk
                            if settings.tp3_zone_cap_enabled:
                                supply_zones_above = [
                                    z
                                    for z in zones
                                    if z.side == "bear" and not z.violated and z.bottom > entry_ref
                                ]
                                if supply_zones_above:
                                    nearest_supply = min(supply_zones_above, key=lambda z: z.bottom)
                                    cap_level = nearest_supply.bottom
                                    if tp_ref >= cap_level:
                                        tp_ref = cap_level - tick_size
                                        long_tp_capped = True
                            tp_start_idx = max(0, len(df) - sig_bar)
                            highs_since = df["high"].iloc[tp_start_idx:]
                            tp_reached = len(highs_since) > 0 and float(np.max(highs_since.values)) >= tp_ref
                            if not tp_reached:
                                tp1_dist_pct = abs(tp_ref - entry_ref) * settings.partial_level_1 / entry_ref
                                min_tp1_pct = settings.tp1_min_roundtrip_mult * roundtrip_cost_pct(coin, settings)
                                if tp1_dist_pct >= min_tp1_pct and not range_filter_active:
                                    long_cond_ok = True
                                    long_tp_ref = tp_ref
                                    long_sl_ref = sl_ref
                                    long_entry_ref = entry_ref
        short_cond_ok = False
        short_tp_ref = None
        short_sl_ref = None
        short_entry_ref = None
        short_zone_used = None
        short_sl_source = None
        short_tp_capped = False
        short_sig_bar = None
        if utbot_signal_bar_short is not None and wt_short_ok and htf_short_ok:
            sig_bar = utbot_signal_bar_short
            if sig_bar - eval_bar <= settings.setup_max_age_bars and candle_bearish(sig_bar):
                short_sig_bar = sig_bar
                for z in zones:
                    if smc_zone_qualifies(z, "bear", sig_bar):
                        short_zone_used = z
                        break
                if short_zone_used is not None:
                    pb = pullback_extreme(short_zone_used, "bear", sig_bar)
                    sl_ref, sl_src = resolve_sl_chain(
                        short_zone_used, "bear", price, atr_now, tick_size, pb, swing_sl_short
                    )
                    short_sl_source = sl_src
                    if sl_ref is not None:
                        entry_ref = price
                        risk = abs(entry_ref - sl_ref)
                        if risk > 0 and risk / price <= settings.sl_abs_max_distance_pct:
                            tp_ref = entry_ref - settings.risk_reward * risk
                            if settings.tp3_zone_cap_enabled:
                                demand_zones_below = [
                                    z
                                    for z in zones
                                    if z.side == "bull" and not z.violated and z.top < entry_ref
                                ]
                                if demand_zones_below:
                                    nearest_demand = max(demand_zones_below, key=lambda z: z.top)
                                    cap_level = nearest_demand.top
                                    if tp_ref <= cap_level:
                                        tp_ref = cap_level + tick_size
                                        short_tp_capped = True
                            tp_start_idx = max(0, len(df) - sig_bar)
                            lows_since = df["low"].iloc[tp_start_idx:]
                            tp_reached = len(lows_since) > 0 and float(np.min(lows_since.values)) <= tp_ref
                            if not tp_reached:
                                tp1_dist_pct = abs(entry_ref - tp_ref) * settings.partial_level_1 / entry_ref
                                min_tp1_pct = settings.tp1_min_roundtrip_mult * roundtrip_cost_pct(coin, settings)
                                if tp1_dist_pct >= min_tp1_pct and not range_filter_active:
                                    short_cond_ok = True
                                    short_tp_ref = tp_ref
                                    short_sl_ref = sl_ref
                                    short_entry_ref = entry_ref
        long_entry = long_cond_ok
        short_entry = short_cond_ok
        if long_entry and short_entry:
            la = utbot_signal_bar_long if utbot_signal_bar_long is not None else 10**9
            sa = utbot_signal_bar_short if utbot_signal_bar_short is not None else 10**9
            if la < sa:
                short_entry = False
            elif sa < la:
                long_entry = False
            else:
                long_entry = False
                short_entry = False
        if long_entry:
            result.update(
                {
                    "long_entry": True,
                    "long_tp_ref": long_tp_ref,
                    "long_fictive_sl_ref": long_sl_ref,
                    "long_entry_ref": long_entry_ref,
                    "long_sl_source": long_sl_source,
                    "long_tp_capped": long_tp_capped,
                    "entry_long_zone": long_zone_used,
                    "long_signal_ts": str(df.index[-long_sig_bar]) if long_sig_bar else None,
                }
            )
        if short_entry:
            result.update(
                {
                    "short_entry": True,
                    "short_tp_ref": short_tp_ref,
                    "short_fictive_sl_ref": short_sl_ref,
                    "short_entry_ref": short_entry_ref,
                    "short_sl_source": short_sl_source,
                    "short_tp_capped": short_tp_capped,
                    "entry_short_zone": short_zone_used,
                    "short_signal_ts": str(df.index[-short_sig_bar]) if short_sig_bar else None,
                }
            )
        return result
    except Exception:
        return {"ok": False}


class EntryPrefilter:
    def __init__(self, df_1h: pd.DataFrame, df_4h: pd.DataFrame, settings: Settings):
        self.df_1h = df_1h
        self.df_4h = df_4h
        self.settings = settings
        _, self.buy, self.sell, _ = utbot_compute(df_1h)
        self.wt1, self.wt2 = wavetrend_compute(df_1h)
        if len(df_4h) < 14:
            self.sto_k = pd.Series(np.nan, index=df_4h.index)
            self.sto_d = pd.Series(np.nan, index=df_4h.index)
        else:
            high = df_4h["high"].astype(float)
            low = df_4h["low"].astype(float)
            close = df_4h["close"].astype(float)
            lowest = low.rolling(window=7, min_periods=7).min()
            highest = high.rolling(window=7, min_periods=7).max()
            denom = (highest - lowest).replace(0, np.nan)
            raw_k = (close - lowest) / denom * 100.0
            self.sto_k = raw_k.rolling(window=3, min_periods=3).mean()
            self.sto_d = self.sto_k.rolling(window=3, min_periods=3).mean()

    def reversal(self, index: int, bullish: bool) -> bool:
        wt1 = self.wt1.values
        wt2 = self.wt2.values
        for j in range(max(1, index - self.settings.entry_bar_max), index + 1):
            values = (wt1[j], wt2[j], wt1[j - 1], wt2[j - 1])
            if not all(np.isfinite(value) for value in values):
                continue
            x1_new, x2_new, x1_old, x2_old = values
            if bullish and x1_old <= x2_old and x1_new > x2_new:
                return True
            if not bullish and x1_old >= x2_old and x1_new < x2_new:
                return True
        return False

    def htf_direction(self, ts_pd: pd.Timestamp) -> int:
        if self.df_4h.empty:
            return 0
        close_ts = ts_pd + pd.Timedelta(hours=1)
        cutoff = close_ts - pd.Timedelta(hours=4)
        index = self.df_4h.index.searchsorted(cutoff, side="right") - 1
        if index < 0:
            return 0
        k_value = float(self.sto_k.iloc[index])
        d_value = float(self.sto_d.iloc[index])
        if not np.isfinite(k_value) or not np.isfinite(d_value):
            return 0
        return 1 if k_value > d_value else (-1 if k_value < d_value else 0)

    def potential(self, ts_pd: pd.Timestamp) -> bool:
        index = self.df_1h.index.get_loc(ts_pd)
        if not isinstance(index, (int, np.integer)):
            return False
        index = int(index)
        ut_window = max(0, int(self.settings.setup_max_age_bars))
        recent_buy = bool(self.buy.iloc[max(0, index - ut_window) : index + 1].any())
        recent_sell = bool(self.sell.iloc[max(0, index - ut_window) : index + 1].any())
        htf_direction = self.htf_direction(ts_pd)
        long_possible = recent_buy and htf_direction > 0 and self.reversal(index, True)
        short_possible = recent_sell and htf_direction < 0 and self.reversal(index, False)
        return bool(long_possible or short_possible)


def parse_dt(value: Optional[str], end: bool = False) -> Optional[datetime]:
    if not value:
        return None
    date_only = len(value) == 10
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    if end and date_only:
        dt += timedelta(days=1)
    return dt


def subtract_months(dt: datetime, months: int) -> datetime:
    month_index = dt.year * 12 + dt.month - 1 - months
    year = month_index // 12
    month = month_index % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


class OKXClient:
    def __init__(self, pause: float = 0.05):
        self.session = requests.Session()
        self.pause = pause
        self.base_url = "https://www.okx.com"

    def get(self, path: str, params: dict):
        for attempt in range(3):
            response = self.session.get(self.base_url + path, params=params, timeout=30)
            if response.status_code == 429 and attempt < 2:
                time.sleep(60)
                continue
            response.raise_for_status()
            payload = response.json()
            if payload.get("code") != "0":
                raise RuntimeError(payload.get("msg") or str(payload))
            return payload.get("data") or []
        raise RuntimeError("OKX request failed after retries")

    def instrument(self, inst_id: str, coin: str):
        try:
            data = self.get(
                "/api/v5/public/instruments", params={"instType": "SWAP", "instId": inst_id}
            )
            if data:
                row = data[0]
                return {
                    "contract_size": float(row["ctVal"]),
                    "tick_size": float(row["tickSz"]),
                    "lot_size": float(row.get("lotSz") or 1.0),
                }
        except Exception:
            pass
        return {
            "contract_size": DEFAULT_CONTRACT_SIZE.get(coin, 1.0),
            "tick_size": DEFAULT_TICK_SIZE.get(coin, 0.01),
            "lot_size": 1.0,
        }

    def ohlcv(self, inst_id: str, bar: str, start: datetime, end: datetime) -> pd.DataFrame:
        interval_ms = 3600_000 if bar == "1H" else 4 * 3600_000
        start_ms = int(start.timestamp() * 1000)
        end_ms = int(end.timestamp() * 1000)
        params = {"instId": inst_id, "bar": bar, "limit": 100, "after": end_ms}
        rows_by_ts = {}
        while True:
            data = self.get("/api/v5/market/history-candles", params=params)
            if not data:
                break
            for row in data:
                ts = int(row[0])
                if row[8] != "1":
                    continue
                if ts + interval_ms > end_ms or ts < start_ms:
                    continue
                rows_by_ts[ts] = row
            oldest = min(int(row[0]) for row in data)
            if oldest <= start_ms or len(data) < 100:
                break
            params["after"] = oldest
            time.sleep(self.pause)
        rows = [rows_by_ts[ts] for ts in sorted(rows_by_ts)]
        if not rows:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        index = pd.to_datetime([int(row[0]) for row in rows], unit="ms", utc=True)
        df = pd.DataFrame(
            {
                "open": [float(row[1]) for row in rows],
                "high": [float(row[2]) for row in rows],
                "low": [float(row[3]) for row in rows],
                "close": [float(row[4]) for row in rows],
                "volume": [float(row[5]) for row in rows],
            },
            index=index,
        )
        return df[~df.index.duplicated(keep="last")].sort_index()


class BacktestEngine:
    def __init__(self, settings: Settings, instruments: dict):
        self.settings = settings
        self.instruments = instruments
        self.cash = settings.start_equity
        self.positions: dict[str, Position] = {}
        self.pending: dict[str, dict] = {}
        self.trades: list[Trade] = []
        self.last_prices: dict[str, float] = {}
        self.last_close_time: dict[str, datetime] = {}
        self.last_signature: dict[str, tuple[str, datetime]] = {}
        self.equity_curve: list[tuple[datetime, float]] = []
        self.day_start_date = None
        self.day_start_equity = settings.start_equity
        self.realized_today = 0.0
        self.halted_for_day = False
        self.skip_reasons: dict[str, int] = {}

    def record_skip(self, reason: str):
        self.skip_reasons[reason] = self.skip_reasons.get(reason, 0) + 1

    def tick_size(self, coin: str) -> float:
        return self.instruments[coin]["tick_size"]

    def contract_size(self, coin: str) -> float:
        return self.instruments[coin]["contract_size"]

    def slippage(self, coin: str) -> float:
        return DEFAULT_SLIPPAGE.get(coin.upper(), 0.001)

    def current_equity(self) -> float:
        equity = self.cash
        for coin, p in self.positions.items():
            price = self.last_prices.get(coin, p.entry_price)
            exit_price = price * (1.0 - p.slippage) if p.side == "LONG" else price * (1.0 + p.slippage)
            gross = self.gross_pnl(p, exit_price, p.size)
            exit_fee = exit_price * p.size * p.contract_size * self.settings.fee_rate
            equity += gross - exit_fee
        return equity

    def gross_pnl(self, p: Position, price: float, size: float) -> float:
        if p.side == "LONG":
            return (price - p.entry_price) * size * p.contract_size
        return (p.entry_price - price) * size * p.contract_size

    def reset_day_if_needed(self, ts: datetime):
        day = ts.astimezone(AMS_TZ).date()
        if day != self.day_start_date:
            self.day_start_date = day
            self.day_start_equity = max(self.current_equity(), 0.01)
            self.realized_today = 0.0
            self.halted_for_day = False

    def daily_stop_active(self) -> bool:
        if self.day_start_equity <= 0:
            return False
        if self.realized_today / self.day_start_equity <= -self.settings.daily_stop:
            self.halted_for_day = True
        return self.halted_for_day

    def signature_allowed(self, coin: str, signature: str, ts: datetime) -> bool:
        previous = self.last_signature.get(coin)
        if previous is None:
            return True
        old_sig, old_ts = previous
        return old_sig != signature or (ts - old_ts).total_seconds() >= self.settings.entry_signature_ttl_sec

    def schedule_entry(self, coin: str, side: str, analysis: dict, signal_ts: datetime, entry_ts: datetime):
        if coin in self.positions or coin in self.pending:
            self.record_skip("position_of_pending")
            return
        if self.daily_stop_active():
            self.record_skip("daily_stop")
            return
        if len(self.positions) >= self.settings.max_positions:
            self.record_skip("max_positions")
            return
        last_close = self.last_close_time.get(coin)
        if last_close and (entry_ts - last_close).total_seconds() < self.settings.cooldown_sec:
            self.record_skip("cooldown")
            return
        signature = f"{side}:{analysis.get(f'{side.lower()}_signal_ts')}"
        if not self.signature_allowed(coin, signature, entry_ts):
            self.record_skip("entry_signature")
            return
        self.pending[coin] = {
            "side": side,
            "analysis": analysis,
            "signal_ts": signal_ts,
            "entry_ts": entry_ts,
            "signature": signature,
        }

    def execute_pending(self, coin: str, bar: pd.Series, ts: datetime):
        pending = self.pending.pop(coin, None)
        if pending is None:
            return
        if self.daily_stop_active() or len(self.positions) >= self.settings.max_positions:
            self.record_skip("risk_limits_at_execution")
            return
        side = pending["side"]
        analysis = pending["analysis"]
        raw_price = float(bar["open"])
        if raw_price <= 0:
            self.record_skip("invalid_entry_price")
            return
        tick = self.tick_size(coin)
        sl = quantize(float(analysis[f"{side.lower()}_fictive_sl_ref"]), tick)
        tp = quantize(float(analysis[f"{side.lower()}_tp_ref"]), tick)
        if side == "LONG":
            if not sl < raw_price or tp <= raw_price:
                self.record_skip("stale_sl_or_tp")
                return
            entry = raw_price * (1.0 + self.slippage(coin))
        else:
            if not sl > raw_price or tp >= raw_price:
                self.record_skip("stale_sl_or_tp")
                return
            entry = raw_price * (1.0 - self.slippage(coin))
        if abs(entry - sl) / entry > self.settings.sl_abs_max_distance_pct:
            self.record_skip("sl_too_far")
            return
        actual_tp_dist = abs(tp - entry) / entry
        if actual_tp_dist < min_tp_distance_pct(coin, self.settings):
            self.record_skip("tp_too_close")
            return
        if actual_tp_dist * self.settings.partial_level_1 < self.settings.tp1_min_roundtrip_mult * roundtrip_cost_pct(
            coin, self.settings
        ):
            self.record_skip("tp1_too_small")
            return
        contract_size = self.contract_size(coin)
        sized = compute_size_for_risk(
            self.current_equity(),
            entry,
            sl,
            self.settings.risk_per_trade,
            self.settings.leverage,
            coin,
            contract_size,
            self.settings,
        )
        if sized is None:
            self.record_skip("sizing_failed")
            return
        size, notional, margin = sized
        if side == "LONG":
            liq = entry * (1.0 - 1.0 / self.settings.leverage + self.settings.liq_mmr)
        else:
            liq = entry * (1.0 + 1.0 / self.settings.leverage - self.settings.liq_mmr)
        entry_fee = entry * size * contract_size * self.settings.fee_rate
        zone = analysis.get(f"entry_{side.lower()}_zone")
        p = Position(
            coin=coin,
            side=side,
            entry_price=entry,
            size=size,
            initial_size=size,
            sl_price=sl,
            tp_price=tp,
            sl_source=analysis.get(f"{side.lower()}_sl_source") or "UNKNOWN",
            entry_time=ts,
            contract_size=contract_size,
            tick_size=tick,
            slippage=self.slippage(coin),
            leverage=self.settings.leverage,
            margin_used=margin,
            liq_price=liq,
            atr_entry=float(analysis.get("atr") or 0.0),
            risk_distance_pct=abs(entry - sl) / entry,
            effective_tp_level_2=float(analysis.get("effective_tp_level_2") or self.settings.partial_level_2),
            is_range=bool(analysis.get("is_range")),
            tp_capped=bool(analysis.get(f"{side.lower()}_tp_capped")),
            signal_ts=str(pending["signal_ts"]),
            pnl=-entry_fee,
            entry_zone_top=float(getattr(zone, "top", 0.0)),
            entry_zone_bottom=float(getattr(zone, "bottom", 0.0)),
        )
        self.cash -= entry_fee
        self.realized_today -= entry_fee
        self.positions[coin] = p
        self.last_signature[coin] = (pending["signature"], ts)
        self.last_prices[coin] = entry

    def update_zone_sl(self, p: Position, df_prev: pd.DataFrame, price: float):
        if not self.settings.dynamic_zone_sl or df_prev is None or len(df_prev) < 70:
            return
        zones = smc_lite_zones_compute(df_prev)
        wanted = "bull" if p.side == "LONG" else "bear"
        candidates = [z for z in zones if not z.violated and z.side == wanted and z.top > 0 and z.bottom > 0]
        if not candidates:
            return
        reference = (p.entry_zone_top + p.entry_zone_bottom) / 2.0 if p.entry_zone_top > 0 else p.entry_price
        zone = min(
            candidates,
            key=lambda z: abs((z.poi if z.poi > 0 else (z.top + z.bottom) / 2.0) - reference),
        )
        buffer_size = self.settings.zone_sl_buffer_ticks * p.tick_size
        if p.side == "LONG":
            candidate = zone.bottom - buffer_size
            if candidate < p.tick_size:
                return
            candidate = math.floor((candidate + p.tick_size * 1e-9) / p.tick_size) * p.tick_size
            wider = candidate < p.sl_price
            valid = candidate < price and candidate < p.tp_price
        else:
            candidate = zone.top + buffer_size
            candidate = math.ceil((candidate - p.tick_size * 1e-9) / p.tick_size) * p.tick_size
            wider = candidate > p.sl_price
            valid = candidate > price and candidate > p.tp_price
        if self.settings.cap_zone_sl_widening:
            max_distance = p.risk_distance_pct * p.entry_price
            if abs(p.entry_price - candidate) > max_distance:
                return
        if wider and valid:
            p.sl_price = float(candidate)
            p.entry_zone_top = zone.top
            p.entry_zone_bottom = zone.bottom

    def update_be_sl(self, p: Position, high: float, low: float):
        if not self.settings.be_sl_enabled or p.be_sl_applied:
            return
        be_target, improved = compute_breakeven_sl(
            p.entry_price, p.sl_price, p.side, p.coin, p.tick_size, self.settings
        )
        if not improved or be_target <= 0:
            return
        tick = p.tick_size
        buffer_size = max(tick, p.entry_price * 0.0002, p.entry_price * p.slippage)
        if p.side == "LONG":
            triggered = high >= be_target + buffer_size
            if be_target >= p.tp_price:
                p.be_sl_applied = True
                return
            if triggered:
                p.sl_price = max(p.sl_price, be_target)
                p.be_sl_price = be_target
                p.be_sl_applied = True
        else:
            triggered = low <= be_target - buffer_size
            if be_target <= p.tp_price:
                p.be_sl_applied = True
                return
            if triggered:
                p.sl_price = min(p.sl_price, be_target)
                p.be_sl_price = be_target
                p.be_sl_applied = True

    def update_trailing(self, p: Position, high: float, low: float):
        if not self.settings.trailing_enabled or p.atr_entry <= 0 or p.risk_distance_pct <= 0:
            return
        if p.side == "LONG":
            profit_pct = (high - p.entry_price) / p.entry_price
        else:
            profit_pct = (p.entry_price - low) / p.entry_price
        profit_r = profit_pct / p.risk_distance_pct
        if profit_r < self.settings.trailing_activation_r:
            return
        if p.side == "LONG":
            p.trailing_peak_price = max(p.trailing_peak_price, high)
            candidate = p.trailing_peak_price - self.settings.trailing_atr_mult * p.atr_entry
            candidate = math.ceil((candidate - p.tick_size * 1e-9) / p.tick_size) * p.tick_size
            floor_sl = guaranteed_floor_sl(p.entry_price, p.side, p.coin, p.tick_size, self.settings)
            if floor_sl is None or candidate >= p.tp_price:
                return
            new_sl = max(floor_sl, candidate)
            if new_sl <= p.sl_price:
                return
            if new_sl - p.sl_price < p.entry_price * self.settings.trailing_min_step:
                return
        else:
            p.trailing_peak_price = min(p.trailing_peak_price, low) if p.trailing_peak_price > 0 else low
            candidate = p.trailing_peak_price + self.settings.trailing_atr_mult * p.atr_entry
            candidate = math.floor((candidate + p.tick_size * 1e-9) / p.tick_size) * p.tick_size
            floor_sl = guaranteed_floor_sl(p.entry_price, p.side, p.coin, p.tick_size, self.settings)
            if floor_sl is None or candidate <= p.tp_price:
                return
            new_sl = min(floor_sl, candidate)
            if new_sl >= p.sl_price:
                return
            if p.sl_price - new_sl < p.entry_price * self.settings.trailing_min_step:
                return
        p.sl_price = float(new_sl)
        p.trailing_sl_price = float(new_sl)
        p.trailing_active = True

    def partial_tp_prices(self, p: Position):
        dist = abs(p.tp_price - p.entry_price)
        if dist <= 0:
            return None, None
        if p.side == "LONG":
            tp1 = p.entry_price + dist * self.settings.partial_level_1
            tp2 = p.entry_price + dist * p.effective_tp_level_2
        else:
            tp1 = p.entry_price - dist * self.settings.partial_level_1
            tp2 = p.entry_price - dist * p.effective_tp_level_2
        return tp1, tp2

    def exit_fill(self, p: Position, raw_price: float, extreme: Optional[float], reason: str) -> float:
        if reason in ("SL", "LIQUIDATED") and extreme is not None:
            if p.side == "LONG":
                raw_price = min(raw_price, extreme)
                fill = raw_price * (1.0 - p.slippage)
            else:
                raw_price = max(raw_price, extreme)
                fill = raw_price * (1.0 + p.slippage)
        else:
            fill = raw_price * (1.0 - p.slippage) if p.side == "LONG" else raw_price * (1.0 + p.slippage)
        return max(fill, p.tick_size)

    def close_contracts(
        self, p: Position, fill: float, target: float, reason: str, ts: datetime, exit_ts: Optional[datetime] = None
    ):
        target = min(float(target), p.size)
        if target <= 0:
            return
        gross = self.gross_pnl(p, fill, target)
        exit_fee = fill * target * p.contract_size * self.settings.fee_rate
        net = gross - exit_fee
        p.pnl += net
        p.size -= target
        self.cash += net
        self.realized_today += net
        if reason in ("TP1_PARTIAL", "TP2_PARTIAL"):
            p.partial_count += 1
        if p.size <= 1e-9:
            final_reason = "TP3" if reason in ("TP1_PARTIAL", "TP2_PARTIAL") else reason
            self.finalize_position(p, fill, final_reason, ts, exit_ts)

    def finalize_position(
        self, p: Position, exit_price: float, reason: str, ts: datetime, exit_ts: Optional[datetime] = None
    ):
        self.trades.append(
            Trade(
                coin=p.coin,
                side=p.side,
                entry_time=p.entry_time,
                exit_time=exit_ts or ts,
                entry_price=p.entry_price,
                exit_price=exit_price,
                initial_size=p.initial_size,
                pnl=p.pnl,
                reason=reason,
                sl_source=p.sl_source,
                partial_count=p.partial_count,
                tp_capped=p.tp_capped,
                is_range=p.is_range,
            )
        )
        self.positions.pop(p.coin, None)
        self.last_close_time[p.coin] = ts
        self.last_prices[p.coin] = exit_price

    def take_partials(self, p: Position, progress: float, ts: datetime, exit_ts: Optional[datetime] = None):
        if not self.settings.partial_tp_enabled or p.tp_price <= 0 or p.size <= 0:
            return
        initial = p.initial_size
        tp1, tp2 = self.partial_tp_prices(p)
        if initial < 2:
            p.tp1_done = True
            p.tp2_done = True
            return
        if progress >= self.settings.partial_level_1 and not p.tp1_done and tp1 is not None:
            if initial == 2:
                target = 1
                max_target = p.size - 1
            elif initial == 3:
                target = 1
                max_target = p.size - 2
            else:
                target = int(round(initial * self.settings.partial_fraction_1))
                max_target = p.size - 2
            if max_target >= 1:
                target = max(1, min(target, max_target, p.size))
                fill = self.exit_fill(p, tp1, None, "TP1")
                self.close_contracts(p, fill, target, "TP1_PARTIAL", ts, exit_ts)
                p.tp1_done = True
                if p.size <= 1e-9 or p.coin not in self.positions:
                    return
        if p.tp1_done and not p.tp2_done and progress >= p.effective_tp_level_2 and tp2 is not None:
            if initial == 2:
                target = p.size
            else:
                target = int(round(initial * self.settings.partial_fraction_2))
                max_target = p.size - 1
                if max_target < 1:
                    p.tp2_done = True
                    target = 0
                else:
                    target = max(1, min(target, max_target, p.size))
            if target > 0 and p.size > 0:
                fill = self.exit_fill(p, tp2, None, "TP2")
                self.close_contracts(p, fill, target, "TP2_PARTIAL", ts, exit_ts)
                p.tp2_done = True

    def manage_position(self, coin: str, bar: pd.Series, ts: datetime, df_prev: Optional[pd.DataFrame]):
        p = self.positions.get(coin)
        if p is None:
            return
        exit_ts = ts + timedelta(hours=1)
        high = float(bar["high"])
        low = float(bar["low"])
        if p.side == "LONG":
            if low <= p.liq_price:
                fill = self.exit_fill(p, p.liq_price, low, "LIQUIDATED")
                self.close_contracts(p, fill, p.size, "LIQUIDATED", ts, exit_ts)
                return
            if low <= p.sl_price:
                fill = self.exit_fill(p, p.sl_price, low, "SL")
                self.close_contracts(p, fill, p.size, "SL", ts, exit_ts)
                return
            if high >= p.tp_price:
                if self.settings.partial_tp_enabled:
                    self.take_partials(p, 2.0, ts, exit_ts)
                if p.size > 0:
                    fill = self.exit_fill(p, p.tp_price, None, "TP")
                    self.close_contracts(p, fill, p.size, "TP3" if p.partial_count else "TP", ts, exit_ts)
                return
            self.update_zone_sl(p, df_prev, float(bar["open"]))
            self.update_be_sl(p, high, low)
            self.update_trailing(p, high, low)
            if low <= p.sl_price:
                fill = self.exit_fill(p, p.sl_price, low, "SL")
                self.close_contracts(p, fill, p.size, "SL", ts, exit_ts)
                return
            if self.settings.partial_tp_enabled:
                tp1, tp2 = self.partial_tp_prices(p)
                progress = max(0.0, min(2.0, (high - p.entry_price) / abs(p.tp_price - p.entry_price)))
                if (tp1 is not None and high >= tp1) or (tp2 is not None and high >= tp2):
                    self.take_partials(p, progress, ts, exit_ts)
        else:
            if high >= p.liq_price:
                fill = self.exit_fill(p, p.liq_price, high, "LIQUIDATED")
                self.close_contracts(p, fill, p.size, "LIQUIDATED", ts, exit_ts)
                return
            if high >= p.sl_price:
                fill = self.exit_fill(p, p.sl_price, high, "SL")
                self.close_contracts(p, fill, p.size, "SL", ts, exit_ts)
                return
            if low <= p.tp_price:
                if self.settings.partial_tp_enabled:
                    self.take_partials(p, 2.0, ts, exit_ts)
                if p.size > 0:
                    fill = self.exit_fill(p, p.tp_price, None, "TP")
                    self.close_contracts(p, fill, p.size, "TP3" if p.partial_count else "TP", ts, exit_ts)
                return
            self.update_zone_sl(p, df_prev, float(bar["open"]))
            self.update_be_sl(p, high, low)
            self.update_trailing(p, high, low)
            if high >= p.sl_price:
                fill = self.exit_fill(p, p.sl_price, high, "SL")
                self.close_contracts(p, fill, p.size, "SL", ts, exit_ts)
                return
            if self.settings.partial_tp_enabled:
                tp1, tp2 = self.partial_tp_prices(p)
                progress = max(0.0, min(2.0, (p.entry_price - low) / abs(p.tp_price - p.entry_price)))
                if (tp1 is not None and low <= tp1) or (tp2 is not None and low <= tp2):
                    self.take_partials(p, progress, ts, exit_ts)

    def record_equity(self, ts: datetime):
        self.equity_curve.append((ts, self.current_equity()))

    def close_all(self, ts: datetime):
        for coin in list(self.positions.keys()):
            p = self.positions[coin]
            price = self.last_prices.get(coin, p.entry_price)
            fill = self.exit_fill(p, price, None, "END_OF_DATA")
            self.close_contracts(p, fill, p.size, "END_OF_DATA", ts)

    def summary(self, start: datetime, end: datetime) -> dict:
        if self.equity_curve:
            final_ts, final_equity = self.equity_curve[-1]
        else:
            final_ts, final_equity = end, self.cash
        curve = pd.Series([value for _, value in self.equity_curve], dtype=float)
        max_drawdown = 0.0
        if len(curve) > 1:
            drawdown = curve / curve.cummax() - 1.0
            max_drawdown = max(0.0, float(-drawdown.min() * 100.0))
        returns = curve.pct_change().dropna()
        sharpe = None
        if len(returns) > 1 and float(returns.std()) > 0:
            sharpe = float(returns.mean() / returns.std() * math.sqrt(365 * 24))
        pnl_values = [trade.pnl for trade in self.trades]
        winners = [value for value in pnl_values if value > 0]
        losers = [value for value in pnl_values if value < 0]
        profit_factor = None
        if losers:
            profit_factor = float(sum(winners) / abs(sum(losers)))
        return {
            "period_start": start.isoformat(),
            "period_end": end.isoformat(),
            "start_equity_usdc": self.settings.start_equity,
            "end_equity_usdc": round(final_equity, 6),
            "net_pnl_usdc": round(final_equity - self.settings.start_equity, 6),
            "return_pct": round((final_equity / self.settings.start_equity - 1.0) * 100.0, 4),
            "trades": len(self.trades),
            "winning_trades": len(winners),
            "win_rate_pct": round(len(winners) / len(self.trades) * 100.0, 2) if self.trades else 0.0,
            "profit_factor": profit_factor,
            "max_drawdown_pct": round(max_drawdown, 4),
            "sharpe_ratio_1h": sharpe,
            "entry_skips": dict(sorted(self.skip_reasons.items())),
            "final_curve_timestamp": final_ts.isoformat(),
        }


def load_market_data(
    client: OKXClient,
    coins: list[str],
    start: datetime,
    end: datetime,
    warmup_days: int,
    inst_template: str,
    use_okx_specs: bool = False,
):
    data = {}
    fetch_start = start - timedelta(days=warmup_days)
    for coin in coins:
        inst_id = inst_template.format(coin=coin)
        if use_okx_specs:
            print(f"[{coin}] instrument {inst_id} ophalen", flush=True)
            instrument = client.instrument(inst_id, coin)
        else:
            instrument = {
                "contract_size": DEFAULT_CONTRACT_SIZE.get(coin, 1.0),
                "tick_size": DEFAULT_TICK_SIZE.get(coin, 0.01),
                "lot_size": 1.0,
            }
        print(f"[{coin}] 1H candles ophalen", flush=True)
        df_1h = client.ohlcv(inst_id, "1H", fetch_start, end)
        print(f"[{coin}] 4H candles ophalen", flush=True)
        df_4h = client.ohlcv(inst_id, "4H", fetch_start, end)
        if df_1h.empty or df_4h.empty:
            raise RuntimeError(f"Geen geldige candle-data voor {coin} ({inst_id})")
        data[coin] = {"inst_id": inst_id, "instrument": instrument, "1h": df_1h, "4h": df_4h}
        print(f"[{coin}] 1H={len(df_1h)} bars, 4H={len(df_4h)} bars", flush=True)
    return data


def run_backtest(data: dict, settings: Settings, start: datetime, end: datetime) -> BacktestEngine:
    instruments = {coin: item["instrument"] for coin, item in data.items()}
    engine = BacktestEngine(settings, instruments)
    frames_1h = {coin: item["1h"] for coin, item in data.items()}
    frames_4h = {coin: item["4h"] for coin, item in data.items()}
    prefilters = {
        coin: EntryPrefilter(df, frames_4h[coin], settings) for coin, df in frames_1h.items()
    }
    all_times = sorted(
        {
            ts
            for df in frames_1h.values()
            for ts in df.index
            if start <= ts.to_pydatetime() < end
        }
    )
    if not all_times:
        raise RuntimeError("Geen 1H-bars binnen de backtestperiode")
    for ts_pd in all_times:
        ts = ts_pd.to_pydatetime()
        engine.reset_day_if_needed(ts)
        for coin, df in frames_1h.items():
            if ts_pd in df.index and coin in engine.pending:
                engine.execute_pending(coin, df.loc[ts_pd], ts)
        for coin, df in frames_1h.items():
            if ts_pd not in df.index or coin not in engine.positions:
                continue
            prev = df.loc[: ts_pd - pd.Timedelta(hours=1)]
            engine.manage_position(coin, df.loc[ts_pd], ts, prev)
        for coin, df in frames_1h.items():
            if ts_pd not in df.index:
                continue
            engine.last_prices[coin] = float(df.loc[ts_pd, "close"])
            if coin in engine.positions or coin in engine.pending:
                continue
            if not prefilters[coin].potential(ts_pd):
                continue
            df_upto = df.loc[:ts_pd]
            close_ts = ts_pd + pd.Timedelta(hours=1)
            df4_upto = frames_4h[coin].loc[: close_ts - pd.Timedelta(hours=4)]
            analysis = analyse_entry(
                df_upto, df4_upto, coin, instruments[coin]["tick_size"], settings
            )
            if not analysis.get("ok"):
                continue
            entry_ts = (ts_pd + pd.Timedelta(hours=1)).to_pydatetime()
            if analysis.get("long_entry"):
                signal_ts = pd.Timestamp(analysis["long_signal_ts"]).to_pydatetime()
                engine.schedule_entry(coin, "LONG", analysis, signal_ts, entry_ts)
            elif analysis.get("short_entry"):
                signal_ts = pd.Timestamp(analysis["short_signal_ts"]).to_pydatetime()
                engine.schedule_entry(coin, "SHORT", analysis, signal_ts, entry_ts)
        engine.record_equity(ts + timedelta(hours=1))
    engine.close_all(end)
    engine.record_equity(end)
    return engine


def write_results(engine: BacktestEngine, summary: dict, output_dir: Path):
    output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = output_dir / "summary.json"
    trades_path = output_dir / "trades.csv"
    curve_path = output_dir / "equity_curve.csv"
    summary_path.write_text(json.dumps(summary, indent=2, allow_nan=False), encoding="utf-8")
    rows = []
    for trade in engine.trades:
        rows.append(
            {
                "coin": trade.coin,
                "side": trade.side,
                "entry_time": trade.entry_time.isoformat(),
                "exit_time": trade.exit_time.isoformat(),
                "entry_price": trade.entry_price,
                "exit_price": trade.exit_price,
                "initial_size": trade.initial_size,
                "pnl_usdc": trade.pnl,
                "reason": trade.reason,
                "sl_source": trade.sl_source,
                "partial_count": trade.partial_count,
                "tp_capped": trade.tp_capped,
                "is_range": trade.is_range,
            }
        )
    pd.DataFrame(rows).to_csv(trades_path, index=False)
    pd.DataFrame(
        [{"timestamp": ts.isoformat(), "equity_usdc": value} for ts, value in engine.equity_curve]
    ).to_csv(curve_path, index=False)
    print(json.dumps(summary, indent=2, allow_nan=False))
    print(f"Resultaatbestanden: {summary_path}, {trades_path}, {curve_path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coins", default=",".join(DEFAULT_COINS))
    parser.add_argument("--months", type=int, default=3)
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--equity", type=float, default=150.0)
    parser.add_argument("--min-contracts", type=int, default=4)
    parser.add_argument("--output-dir", default="backtest_results")
    parser.add_argument("--instrument-template", default="{coin}-USDT-SWAP")
    parser.add_argument("--okx-instrument-specs", action="store_true")
    parser.add_argument("--warmup-days", type=int, default=20)
    parser.add_argument("--request-pause", type=float, default=0.05)
    parser.add_argument("--no-dynamic-zone-sl", action="store_true")
    parser.add_argument("--cap-zone-sl-widening", action="store_true")
    parser.add_argument("--no-partial-tp", action="store_true")
    parser.add_argument("--no-trailing", action="store_true")
    parser.add_argument("--no-be-sl", action="store_true")
    args = parser.parse_args()
    end = parse_dt(args.end, end=True) or datetime.now(timezone.utc)
    start = parse_dt(args.start) or subtract_months(end, args.months)
    if start >= end:
        raise SystemExit("start moet vóór end liggen")
    coins = [coin.strip().upper() for coin in args.coins.split(",") if coin.strip()]
    settings = Settings(
        start_equity=args.equity,
        min_contracts=max(1, args.min_contracts),
        dynamic_zone_sl=not args.no_dynamic_zone_sl,
        cap_zone_sl_widening=args.cap_zone_sl_widening,
        partial_tp_enabled=not args.no_partial_tp,
        trailing_enabled=not args.no_trailing,
        be_sl_enabled=not args.no_be_sl,
    )
    client = OKXClient(pause=args.request_pause)
    data = load_market_data(
        client,
        coins,
        start,
        end,
        args.warmup_days,
        args.instrument_template,
        use_okx_specs=args.okx_instrument_specs,
    )
    engine = run_backtest(data, settings, start, end)
    summary = engine.summary(start, end)
    write_results(engine, summary, Path(args.output_dir))


if __name__ == "__main__":
    main()
