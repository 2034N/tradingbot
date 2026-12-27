from typing import Any, Dict, Optional, Tuple

import numpy as np
import pandas as pd


def ema(series: pd.Series, length: int) -> pd.Series:
    return series.ewm(span=max(2, int(length)), adjust=False).mean()


def atr_rma(high: pd.Series, low: pd.Series, close: pd.Series, length: int = 14) -> pd.Series:
    previous_close = close.shift(1)
    true_range = pd.concat([
        high - low,
        (high - previous_close).abs(),
        (low - previous_close).abs(),
    ], axis=1).max(axis=1)
    return true_range.ewm(alpha=1.0 / max(1, int(length)), adjust=False, min_periods=max(1, int(length))).mean()


def ripster_ema_clouds(df: pd.DataFrame, short_length: int = 100, long_length: int = 200) -> Dict[str, pd.Series]:
    close = df["close"].astype(float)
    short_ema = ema(close, short_length)
    long_ema = ema(close, long_length)
    return {
        "short_ema": short_ema,
        "long_ema": long_ema,
        "cloud_top": pd.concat([short_ema, long_ema], axis=1).max(axis=1),
        "cloud_bottom": pd.concat([short_ema, long_ema], axis=1).min(axis=1),
        "bullish": short_ema > long_ema,
        "bearish": short_ema < long_ema,
    }


def rsi_cyclic_smoothed(df: pd.DataFrame, dominant_cycle_length: int = 34) -> Dict[str, pd.Series]:
    cycle = max(10, int(dominant_cycle_length))
    rsi_length = max(2, cycle // 2)
    close = df["close"].astype(float)
    delta = close.diff()
    gains = delta.clip(lower=0.0)
    losses = -delta.clip(upper=0.0)
    average_gain = gains.ewm(alpha=1.0 / rsi_length, adjust=False, min_periods=rsi_length).mean()
    average_loss = losses.ewm(alpha=1.0 / rsi_length, adjust=False, min_periods=rsi_length).mean()
    relative_strength = average_gain / average_loss.replace(0.0, np.nan)
    rsi = 100.0 - 100.0 / (1.0 + relative_strength)
    rsi = rsi.mask((average_loss == 0.0) & (average_gain > 0.0), 100.0)
    rsi = rsi.mask((average_loss == 0.0) & (average_gain == 0.0), 50.0)

    rsi_values = rsi.to_numpy(dtype=float)
    cyclic_values = np.full(len(rsi_values), np.nan, dtype=float)
    for index in range(len(rsi_values)):
        current = rsi_values[index]
        if not np.isfinite(current):
            continue
        if index < 4 or not np.isfinite(cyclic_values[index - 1]):
            cyclic_values[index] = current
        else:
            previous_rsi = rsi_values[index - 4]
            if not np.isfinite(previous_rsi):
                cyclic_values[index] = current
            else:
                cyclic_values[index] = (2.0 / 11.0) * (2.0 * current - previous_rsi) + (9.0 / 11.0) * cyclic_values[index - 1]

    cyclic = pd.Series(cyclic_values, index=df.index)
    band_window = max(20, cycle * 2)
    low_band = cyclic.rolling(band_window, min_periods=band_window).quantile(0.10)
    high_band = cyclic.rolling(band_window, min_periods=band_window).quantile(0.90)
    return {
        "rsi": rsi,
        "cyclic": cyclic,
        "low_band": low_band,
        "high_band": high_band,
        "dominant_cycle_length": cycle,
    }


def atr_stop_loss_finder(df: pd.DataFrame, atr_length: int = 14, multiplier: float = 1.5) -> Dict[str, pd.Series]:
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    atr = atr_rma(high, low, close, atr_length)
    distance = atr * max(0.0, float(multiplier))
    return {
        "atr": atr,
        "long_sl": low - distance,
        "short_sl": high + distance,
    }


def rsi_entry_signals(
    df: pd.DataFrame,
    cyclic: pd.Series,
    low_band: pd.Series,
    high_band: pd.Series,
    trend: pd.Series,
    cycle_length: int = 34,
) -> Tuple[pd.Series, pd.Series]:
    cycle = max(10, int(cycle_length))
    oversold = (cyclic < 30.0).rolling(cycle, min_periods=1).max().fillna(False).astype(bool)
    overbought = (cyclic > 70.0).rolling(cycle, min_periods=1).max().fillna(False).astype(bool)
    low_cross = ((cyclic >= low_band) & (cyclic.shift(1) < low_band.shift(1))).fillna(False).astype(bool)
    high_cross = ((cyclic <= high_band) & (cyclic.shift(1) > high_band.shift(1))).fillna(False).astype(bool)
    low_cross_recent = low_cross.rolling(cycle, min_periods=1).max().fillna(False).astype(bool)
    high_cross_recent = high_cross.rolling(cycle, min_periods=1).max().fillna(False).astype(bool)

    long_ready = oversold & low_cross_recent & (cyclic >= 30.0) & (cyclic >= low_band)
    short_ready = overbought & high_cross_recent & (cyclic <= 70.0) & (cyclic <= high_band)
    long_ready_start = long_ready & ~long_ready.shift(1, fill_value=False)
    short_ready_start = short_ready & ~short_ready.shift(1, fill_value=False)
    cross_above_30 = (cyclic >= 30.0) & (cyclic.shift(1) < 30.0)
    cross_below_70 = (cyclic <= 70.0) & (cyclic.shift(1) > 70.0)
    bullish_candle = df["close"].astype(float) > df["open"].astype(float)
    bearish_candle = df["close"].astype(float) < df["open"].astype(float)

    buy = long_ready & bullish_candle & (trend == 1) & (long_ready_start | low_cross | cross_above_30)
    sell = short_ready & bearish_candle & (trend == -1) & (short_ready_start | high_cross | cross_below_70)
    return pd.Series(buy.to_numpy(dtype=bool), index=df.index), pd.Series(sell.to_numpy(dtype=bool), index=df.index)


def _quantize(value: float, tick_size: float, direction: str, is_stop: bool) -> float:
    if not np.isfinite(value) or tick_size <= 0:
        return float(value)
    if is_stop:
        if direction == "LONG":
            return float(np.floor(value / tick_size) * tick_size)
        return float(np.ceil(value / tick_size) * tick_size)
    if direction == "LONG":
        return float(np.ceil(value / tick_size) * tick_size)
    return float(np.floor(value / tick_size) * tick_size)


def analyse_scalping_5m(df: Optional[pd.DataFrame], coin: Optional[str] = None, config: Any = None) -> Dict[str, Any]:
    if df is None or len(df) < 220:
        return {"ok": False, "error": "minimaal 220 5m-bars nodig voor EMA 100/200 en RSI-banden"}

    coin = (coin or "ETH").upper()
    short_length = int(getattr(config, "RIPSTER_SHORT_EMA", 100))
    long_length = int(getattr(config, "RIPSTER_LONG_EMA", 200))
    cycle_length = int(getattr(config, "RSI_DOMINANT_CYCLE_LENGTH", 34))
    atr_length = int(getattr(config, "ATR_SL_LENGTH", 14))
    atr_multiplier = float(getattr(config, "ATR_SL_MULTIPLIER", 1.5))
    risk_reward = float(getattr(config, "RISK_REWARD", 1.5))
    closed_shift = 1 if bool(getattr(config, "ENTRY_SIGNAL_CLOSED_BAR", True)) else 0
    eval_index = len(df) - 1 - closed_shift
    if eval_index < 1:
        return {"ok": False, "error": "geen gesloten 5m-signaalbar beschikbaar"}

    try:
        cloud = ripster_ema_clouds(df, short_length, long_length)
        rsi_data = rsi_cyclic_smoothed(df, cycle_length)
        atr_data = atr_stop_loss_finder(df, atr_length, atr_multiplier)
        short_ema = cloud["short_ema"]
        long_ema = cloud["long_ema"]
        trend = pd.Series(
            np.select([short_ema > long_ema, short_ema < long_ema], [1, -1], default=0),
            index=df.index,
            dtype=int,
        )
        buy_signals, sell_signals = rsi_entry_signals(
            df,
            rsi_data["cyclic"],
            rsi_data["low_band"],
            rsi_data["high_band"],
            trend,
            cycle_length=cycle_length,
        )

        price = float(df["close"].iloc[eval_index])
        open_price = float(df["open"].iloc[eval_index])
        close_price = float(df["close"].iloc[eval_index])
        trend_now = int(trend.iloc[eval_index])
        cyclic_now = float(rsi_data["cyclic"].iloc[eval_index])
        low_band_now = float(rsi_data["low_band"].iloc[eval_index])
        high_band_now = float(rsi_data["high_band"].iloc[eval_index])
        atr_now = float(atr_data["atr"].iloc[eval_index])
        tick_size = float(config.get_tick_size(coin)) if config is not None and hasattr(config, "get_tick_size") else 0.0

        long_sl_raw = float(atr_data["long_sl"].iloc[eval_index])
        short_sl_raw = float(atr_data["short_sl"].iloc[eval_index])
        long_sl = _quantize(long_sl_raw, tick_size, "LONG", True)
        short_sl = _quantize(short_sl_raw, tick_size, "SHORT", True)
        long_risk = price - long_sl
        short_risk = short_sl - price
        long_tp = _quantize(price + risk_reward * long_risk, tick_size, "LONG", False) if long_risk > 0 else float("nan")
        short_tp = _quantize(price - risk_reward * short_risk, tick_size, "SHORT", False) if short_risk > 0 else float("nan")

        signal_bar_from_end = len(df) - 1 - eval_index
        long_signal = bool(buy_signals.iloc[eval_index])
        short_signal = bool(sell_signals.iloc[eval_index])
        long_valid = bool(long_signal and trend_now == 1 and close_price > open_price and long_risk > 0 and np.isfinite(long_tp) and long_tp > price)
        short_valid = bool(short_signal and trend_now == -1 and close_price < open_price and short_risk > 0 and np.isfinite(short_tp) and short_tp < price)

        combined_stop = atr_data["long_sl"].where(trend == 1, atr_data["short_sl"])
        result = {
            "ok": True,
            "coin": coin,
            "price": price,
            "eval_index": eval_index,
            "signal_bar_from_end": signal_bar_from_end,
            "ema_short": short_ema,
            "ema_long": long_ema,
            "ema_fast": short_ema,
            "ema_slow": long_ema,
            "ema_cloud_top": cloud["cloud_top"],
            "ema_cloud_bottom": cloud["cloud_bottom"],
            "ema_trend": trend_now,
            "ema_bullish": trend_now == 1,
            "ema_bearish": trend_now == -1,
            "ema_trend_series": trend,
            "rsi": rsi_data["rsi"],
            "rsi_cyclic": rsi_data["cyclic"],
            "rsi_signal": rsi_data["cyclic"],
            "rsi_low_band": rsi_data["low_band"],
            "rsi_high_band": rsi_data["high_band"],
            "rsi_now": cyclic_now,
            "rsi_low_band_now": low_band_now,
            "rsi_high_band_now": high_band_now,
            "rsi_oversold": cyclic_now < 30.0,
            "rsi_overbought": cyclic_now > 70.0,
            "buy_signals": buy_signals,
            "sell_signals": sell_signals,
            "atr_series": atr_data["atr"],
            "atr_value": atr_now,
            "atr_long_sl": atr_data["long_sl"],
            "atr_short_sl": atr_data["short_sl"],
            "atr_sl_long_now": long_sl,
            "atr_sl_short_now": short_sl,
            "long_entry": long_valid,
            "short_entry": short_valid,
            "long_cond_ok": long_valid,
            "short_cond_ok": short_valid,
            "long_setup_confirmed": bool(long_signal and trend_now == 1),
            "short_setup_confirmed": bool(short_signal and trend_now == -1),
            "long_entry_bar_from_end": signal_bar_from_end if long_valid else None,
            "short_entry_bar_from_end": signal_bar_from_end if short_valid else None,
            "long_entry_ref": price if long_valid else None,
            "short_entry_ref": price if short_valid else None,
            "long_fictive_sl_ref": long_sl if long_valid else None,
            "short_fictive_sl_ref": short_sl if short_valid else None,
            "long_tp_ref": long_tp if long_valid else None,
            "short_tp_ref": short_tp if short_valid else None,
            "long_sl_source": "ATR_STOP_LOSS_FINDER_LONG" if long_valid else None,
            "short_sl_source": "ATR_STOP_LOSS_FINDER_SHORT" if short_valid else None,
            "long_sl_too_far_pct": None,
            "short_sl_too_far_pct": None,
            "long_tp_dist_pct": (long_tp - price) / price * 100.0 if long_valid else None,
            "short_tp_dist_pct": (price - short_tp) / price * 100.0 if short_valid else None,
            "long_tp_capped": False,
            "short_tp_capped": False,
            "long_tp_cap_reason": None,
            "short_tp_cap_reason": None,
            "long_setup_consumed": False,
            "short_setup_consumed": False,
            "long_tp_reached": False,
            "short_tp_reached": False,
            "long_pullback_ok": bool(long_signal),
            "short_pullback_ok": bool(short_signal),
            "utbot_stop": float(combined_stop.iloc[eval_index]),
            "utbot_stop_series": combined_stop,
            "utbot_is_long_series": trend == 1,
            "utbot_pos_series": trend,
            "utbot_buy_series": buy_signals,
            "utbot_sell_series": sell_signals,
            "utbot_is_long": trend_now == 1,
            "utbot_sig_seen_long": long_signal,
            "utbot_sig_seen_short": short_signal,
            "utbot_sig_bar_long": signal_bar_from_end if long_signal else None,
            "utbot_sig_bar_short": signal_bar_from_end if short_signal else None,
            "utbot_sig_age_long": 0 if long_signal else None,
            "utbot_sig_age_short": 0 if short_signal else None,
            "utbot_sig_ts_long": str(df.index[eval_index]) if long_signal else None,
            "utbot_sig_ts_short": str(df.index[eval_index]) if short_signal else None,
            "long_on_time": long_valid,
            "short_on_time": short_valid,
            "wt_long_ok": trend_now == 1,
            "wt_short_ok": trend_now == -1,
            "wt_bull": trend_now == 1,
            "wt_bear": trend_now == -1,
            "wt1_now": cyclic_now,
            "wt2_now": low_band_now,
            "wt1_series": rsi_data["cyclic"],
            "wt2_series": rsi_data["low_band"],
            "wt_overbought_series": rsi_data["cyclic"] > 70.0,
            "wt_oversold_series": rsi_data["cyclic"] < 30.0,
            "htf_trend": {
                "available": True,
                "direction": trend_now,
                "sto_k": cyclic_now,
                "sto_d": low_band_now,
                "price": price,
                "timestamp": str(df.index[eval_index]),
            },
            "htf_available": True,
            "htf_direction": trend_now,
            "htf_sto_k": cyclic_now,
            "htf_sto_d": low_band_now,
            "htf_4h_price": price,
            "htf_4h_ts": str(df.index[eval_index]),
            "htf_long_ok": trend_now == 1,
            "htf_short_ok": trend_now == -1,
            "zones_all": [],
            "zones_count": 0,
            "zones_count_all": 0,
            "entry_long_zone": None,
            "entry_short_zone": None,
            "opposite_supply": None,
            "opposite_demand": None,
            "nearest_zone_buy_pct": 0.0,
            "smc_diag": {},
            "ob_diag": {},
            "swing_sl_long": None,
            "swing_sl_short": None,
            "swing_age_long": None,
            "swing_age_short": None,
            "pullback_low_long": None,
            "pullback_high_short": None,
            "is_range": False,
            "range_info": {},
            "effective_tp_level_2": float(getattr(config, "PARTIAL_TP_LEVEL_2", 0.75)),
            "atr": atr_now,
            "high_series": df["high"],
            "low_series": df["low"],
            "strategy": "5m Ripster EMA Clouds 100/200 + RSI Cyclic Smoothed 34 + Average True Range Stop-Loss Finder 14/1.5",
        }
        return result
    except Exception as exc:
        return {"ok": False, "error": f"5m analyse fout: {exc}"}
