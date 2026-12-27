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


def _cyclic_bands(values: np.ndarray, cycle: int) -> Tuple[np.ndarray, np.ndarray]:
    memory = max(2, int(cycle) * 2)
    low_band = np.full(len(values), np.nan, dtype=float)
    high_band = np.full(len(values), np.nan, dtype=float)
    for index in range(memory - 1, len(values)):
        window = values[index - memory + 1:index + 1]
        window = window[np.isfinite(window)]
        if len(window) != memory:
            continue
        low = float(np.min(window))
        high = float(np.max(window))
        if high <= low:
            low_band[index] = low
            high_band[index] = high
            continue
        step = (high - low) / 100.0
        for steps in range(101):
            test_value = low + step * steps
            if np.count_nonzero(window < test_value) / memory >= 0.10:
                low_band[index] = test_value
                break
        for steps in range(101):
            test_value = high - step * steps
            if np.count_nonzero(window >= test_value) / memory >= 0.10:
                high_band[index] = test_value
                break
    return low_band, high_band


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
    rsi = rsi.mask((average_loss > 0.0) & (average_gain == 0.0), 0.0)

    rsi_values = rsi.to_numpy(dtype=float)
    cyclic_values = np.zeros(len(rsi_values), dtype=float)
    for index in range(len(rsi_values)):
        current = rsi_values[index]
        if not np.isfinite(current):
            cyclic_values[index] = cyclic_values[index - 1] if index else 0.0
            continue
        previous_rsi = rsi_values[index - 4] if index >= 4 else current
        if not np.isfinite(previous_rsi):
            previous_rsi = current
        previous_cyclic = cyclic_values[index - 1] if index else 0.0
        cyclic_values[index] = (2.0 / 11.0) * (2.0 * current - previous_rsi) + (9.0 / 11.0) * previous_cyclic

    low_band, high_band = _cyclic_bands(cyclic_values, cycle)
    cyclic = pd.Series(cyclic_values, index=df.index)
    return {
        "rsi": rsi,
        "cyclic": cyclic,
        "low_band": pd.Series(low_band, index=df.index),
        "high_band": pd.Series(high_band, index=df.index),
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
    size = len(df)
    buy = np.zeros(size, dtype=bool)
    sell = np.zeros(size, dtype=bool)
    cyclic_values = cyclic.to_numpy(dtype=float)
    low_values = low_band.to_numpy(dtype=float)
    high_values = high_band.to_numpy(dtype=float)
    trend_values = trend.to_numpy(dtype=int)
    open_values = df["open"].to_numpy(dtype=float)
    close_values = df["close"].to_numpy(dtype=float)
    long_armed = False
    long_ready = False
    short_armed = False
    short_ready = False

    for index in range(size):
        current = cyclic_values[index]
        low = low_values[index]
        high = high_values[index]
        if not all(np.isfinite(value) for value in (current, low, high)):
            continue
        previous = cyclic_values[index - 1] if index else current
        previous_low = low_values[index - 1] if index else low
        previous_high = high_values[index - 1] if index else high
        low_cross = current >= low and previous < previous_low
        high_cross = current <= high and previous > previous_high
        above_30 = current >= 30.0
        below_70 = current <= 70.0
        cross_above_30 = above_30 and previous < 30.0
        cross_below_70 = below_70 and previous > 70.0
        direction = int(trend_values[index])

        if direction != 1:
            long_armed = False
            long_ready = False
        if direction != -1:
            short_armed = False
            short_ready = False
        if current < 30.0:
            long_armed = True
            short_ready = False
        if current > 70.0:
            short_armed = True
            long_ready = False
        if long_ready and (current < 30.0 or current < low or direction != 1):
            long_ready = False
        if short_ready and (current > 70.0 or current > high or direction != -1):
            short_ready = False
        if long_armed and above_30 and current >= low and (low_cross or cross_above_30 or long_ready):
            long_ready = True
        if short_armed and below_70 and current <= high and (high_cross or cross_below_70 or short_ready):
            short_ready = True

        bullish = close_values[index] > open_values[index]
        bearish = close_values[index] < open_values[index]
        if long_ready and direction == 1 and bullish:
            buy[index] = True
            long_armed = False
            long_ready = False
        if short_ready and direction == -1 and bearish:
            sell[index] = True
            short_armed = False
            short_ready = False

    return pd.Series(buy, index=df.index), pd.Series(sell, index=df.index)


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
        trend_now = int(trend.iloc[eval_index])
        cyclic_now = float(rsi_data["cyclic"].iloc[eval_index])
        low_band_now = float(rsi_data["low_band"].iloc[eval_index])
        high_band_now = float(rsi_data["high_band"].iloc[eval_index])
        atr_now = float(atr_data["atr"].iloc[eval_index])
        tick_size = float(config.get_tick_size(coin)) if config is not None and hasattr(config, "get_tick_size") else 0.0

        long_sl = _quantize(float(atr_data["long_sl"].iloc[eval_index]), tick_size, "LONG", True)
        short_sl = _quantize(float(atr_data["short_sl"].iloc[eval_index]), tick_size, "SHORT", True)
        long_risk = price - long_sl
        short_risk = short_sl - price
        long_tp = _quantize(price + risk_reward * long_risk, tick_size, "LONG", False) if long_risk > 0 else float("nan")
        short_tp = _quantize(price - risk_reward * short_risk, tick_size, "SHORT", False) if short_risk > 0 else float("nan")

        signal_bar_from_end = len(df) - 1 - eval_index
        long_signal = bool(buy_signals.iloc[eval_index])
        short_signal = bool(sell_signals.iloc[eval_index])
        long_valid = bool(long_signal and trend_now == 1 and price > open_price and long_risk > 0 and np.isfinite(long_tp) and long_tp > price)
        short_valid = bool(short_signal and trend_now == -1 and price < open_price and short_risk > 0 and np.isfinite(short_tp) and short_tp < price)

        return {
            "ok": True,
            "coin": coin,
            "price": price,
            "eval_index": eval_index,
            "signal_bar_from_end": signal_bar_from_end,
            "signal_ts": str(df.index[eval_index]),
            "ema_short": short_ema,
            "ema_long": long_ema,
            "ema_cloud_top": cloud["cloud_top"],
            "ema_cloud_bottom": cloud["cloud_bottom"],
            "ema_trend": trend_now,
            "ema_bullish": trend_now == 1,
            "ema_bearish": trend_now == -1,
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
            "long_signal": long_signal,
            "short_signal": short_signal,
            "atr_series": atr_data["atr"],
            "atr_value": atr_now,
            "atr": atr_now,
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
            "long_tp_dist_pct": (long_tp - price) / price * 100.0 if long_valid else None,
            "short_tp_dist_pct": (price - short_tp) / price * 100.0 if short_valid else None,
            "high_series": df["high"],
            "low_series": df["low"],
            "strategy": "5m Ripster EMA Clouds 100/200 + RSI Cyclic Smoothed 34 + Average True Range Stop-Loss Finder 14/1.5",
            "risk_reward": risk_reward,
        }
    except Exception as exc:
        return {"ok": False, "error": f"5m analyse fout: {exc}"}
