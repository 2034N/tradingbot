#!/usr/bin/env python3
"""WaveTrend-only trading bot for OKX USDC-margined X-Perps.

On the last closed 1H bar, blue (WT1 > WT2) gives LONG and purple
(WT1 < WT2) gives SHORT while flat. An opposite crossover closes the
position. ATR initial stop-loss, cost-aware break-even stop-loss and ATR
trailing stop are retained. PAPER is the default mode.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import ipaddress
import json
import math
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlencode, urlparse
from zoneinfo import ZoneInfo

try:
    import requests
except ImportError:
    requests = None

try:
    AMS_TZ = ZoneInfo("Europe/Amsterdam")
except Exception:
    AMS_TZ = timezone.utc

import logging

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("wavetrend-bot")


def ams_now() -> datetime:
    return datetime.now(AMS_TZ)


def safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        result = float(value)
        if math.isnan(result) or math.isinf(result):
            return default
        return result
    except (TypeError, ValueError):
        return default


def _env(env: Any, name: str, default: str = "") -> str:
    source = env if env is not None else os.environ
    value = source.get(name, default)
    if value is None:
        return default
    return str(value).strip().strip("\"'").strip()


def _env_bool(env: Any, name: str, default: bool = False) -> bool:
    return _env(env, name, str(default)).lower() in ("1", "true", "yes", "on")


def _env_int(env: Any, name: str, default: int) -> int:
    try:
        return int(_env(env, name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(env: Any, name: str, default: float) -> float:
    try:
        return float(_env(env, name, str(default)))
    except (TypeError, ValueError):
        return default


@dataclass
class Candle:
    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


class Config:
    def __init__(self, env: Any = None):
        self._env = env if env is not None else os.environ
        self.BASE_COINS = [
            coin.strip().upper()
            for coin in _env(self._env, "BASE_COINS", "ETH,AAVE,APE,SOL,ADA,AVAX,XRP,LINK").split(",")
            if coin.strip()
        ]
        self.QUOTE = "USD"
        self.TF = "1H"
        self.FETCH_LIMIT = max(60, _env_int(self._env, "FETCH_LIMIT", 300))
        self.LOOP_SLEEP_SEC = max(5.0, _env_float(self._env, "LOOP_SLEEP_SEC", 30.0))
        self.DASHBOARD_ENABLED = _env_bool(self._env, "DASHBOARD_ENABLED", True)
        self.DASHBOARD_HOST = _env(self._env, "DASHBOARD_HOST", "127.0.0.1")
        self.DASHBOARD_PORT = min(65535, max(1, _env_int(self._env, "DASHBOARD_PORT", 8071)))
        self.DASHBOARD_REFRESH_MS = max(1000, _env_int(self._env, "DASHBOARD_REFRESH_MS", 3000))
        self.OKX_REST = _env(self._env, "OKX_REST", "https://my.okx.com").rstrip("/")
        self.OKX_REST_FALLBACK = _env(self._env, "OKX_REST_FALLBACK", "https://eea.okx.com").rstrip("/")
        self.OKX_API_KEY = _env(self._env, "OKX_API_KEY", "")
        self.OKX_API_SECRET = _env(self._env, "OKX_API_SECRET", "")
        self.OKX_API_PASSPHRASE = _env(self._env, "OKX_API_PASSPHRASE", "")
        self.OKX_REGION = _env(self._env, "OKX_REGION", "EEA").upper()
        self.OKX_SIMULATED = _env(self._env, "OKX_SIMULATED", "0")
        self.TRADING_MODE = _env(self._env, "TRADING_MODE", "PAPER").upper()
        self.ALLOW_LIVE = _env_bool(self._env, "ALLOW_LIVE", False)
        self.ALLOW_LIVE_SHORT = _env_bool(self._env, "ALLOW_LIVE_SHORT", True)
        self.PAPER_START_USDC = max(0.0, _env_float(self._env, "PAPER_START_USDC", 150.0))
        self.STATE_FILE = _env(self._env, "STATE_FILE", "bot_state_wavetrend.json")
        self.AUTO_TRADE_DEFAULT = _env_bool(self._env, "AUTO_TRADE", True)
        self.WT_CHANNEL_LEN = max(2, _env_int(self._env, "WT_CHANNEL_LEN", 10))
        self.WT_AVG_LEN = max(2, _env_int(self._env, "WT_AVG_LEN", 21))
        self.WT_OB_LEVEL = _env_float(self._env, "WT_OB_LEVEL", 60.0)
        self.WT_OS_LEVEL = _env_float(self._env, "WT_OS_LEVEL", -60.0)
        self.ENTRY_SIGNAL_CLOSED_BAR = _env_bool(self._env, "ENTRY_SIGNAL_CLOSED_BAR", True)
        self.ATR_LEN = max(2, _env_int(self._env, "ATR_LEN", 14))
        self.INITIAL_SL_ATR_MULT = max(0.1, _env_float(self._env, "INITIAL_SL_ATR_MULT", 1.5))
        self.SL_ABS_MAX_DISTANCE_PCT = min(1.0, max(0.01, _env_float(self._env, "SL_ABS_MAX_DISTANCE_PCT", 0.25)))
        self.FEE_RATE = max(0.0, _env_float(self._env, "FEE_RATE", 0.0002))
        self.MIN_NET_PROFIT_PCT = max(0.0, _env_float(self._env, "MIN_NET_PROFIT_PCT", 0.0005))
        self.PROFIT_MARGIN_PCT = max(0.0, _env_float(self._env, "PROFIT_MARGIN_PCT", 0.002))
        self.BE_SL_ENABLED = _env_bool(self._env, "BE_SL_ENABLED", True)
        self.BE_SL_INCLUDE_PROFIT_MARGIN = _env_bool(self._env, "BE_SL_INCLUDE_PROFIT_MARGIN", True)
        self.BE_SL_EXTRA_BUFFER_PCT = max(0.0, _env_float(self._env, "BE_SL_EXTRA_BUFFER_PCT", 0.001))
        self.BE_SL_MAX_ATTEMPTS = max(1, _env_int(self._env, "BE_SL_MAX_ATTEMPTS", 5))
        self.TRAILING_STOP_ENABLED = _env_bool(self._env, "TRAILING_STOP_ENABLED", True)
        self.TRAILING_ACTIVATION_R = max(0.1, _env_float(self._env, "TRAILING_ACTIVATION_R", 1.0))
        self.TRAILING_ATR_MULT = max(0.1, _env_float(self._env, "TRAILING_ATR_MULT", 1.0))
        self.TRAILING_STOP_MIN_STEP_PCT = max(0.0, _env_float(self._env, "TRAILING_STOP_MIN_STEP_PCT", 0.0005))
        self.RISK_PER_TRADE_PCT = min(0.05, max(0.0001, _env_float(self._env, "RISK_PER_TRADE_PCT", 0.005)))
        self.RISK_PER_TRADE_PCT_PER_COIN = self._parse_risk_overrides()
        self.MAX_POSITIONS = max(1, _env_int(self._env, "MAX_OPEN_POSITIONS", 3))
        self.MAX_DAILY_LOSS_PCT = min(1.0, max(0.001, _env_float(self._env, "DAILY_STOP_LOSS", 0.03)))
        self.DEFAULT_LEVERAGE = max(1, _env_int(self._env, "DEFAULT_LEVERAGE", 2))
        self.MAX_LEVERAGE_HARD = max(1, _env_int(self._env, "MAX_LEVERAGE_HARD", 10))
        self.MARGIN_MODE = _env(self._env, "MARGIN_MODE", "isolated").lower()
        self.MIN_EQUITY_USDC = max(0.0, _env_float(self._env, "MIN_EQUITY_USDC", 10.0))
        self.COOLDOWN_SEC = max(0.0, _env_float(self._env, "COOLDOWN_SEC", 300.0))
        self.ENTRY_SIGNATURE_TTL_SEC = max(0, _env_int(self._env, "ENTRY_SIGNATURE_TTL_SEC", 43200))
        self.NET_REQUEST_ATTEMPTS = max(1, _env_int(self._env, "NET_REQUEST_ATTEMPTS", 3))
        self.NET_TIMEOUT_CONNECT_SEC = max(1.0, _env_float(self._env, "NET_TIMEOUT_CONNECT_SEC", 10.0))
        self.NET_TIMEOUT_READ_SEC = max(1.0, _env_float(self._env, "NET_TIMEOUT_READ_SEC", 30.0))
        self.NET_RETRY_BACKOFF_SEC = max(0.0, _env_float(self._env, "NET_RETRY_BACKOFF_SEC", 1.0))
        self.ORDER_FILL_ATTEMPTS = max(1, _env_int(self._env, "ORDER_FILL_ATTEMPTS", 5))
        self.ORDER_FILL_POLL_SEC = max(0.0, _env_float(self._env, "ORDER_FILL_POLL_SEC", 1.0))
        self.SL_ORDER_RETRY_SEC = max(1.0, _env_float(self._env, "SL_ORDER_RETRY_SEC", 60.0))
        self.RECONCILE_EMPTY_CONFIRM = max(1, _env_int(self._env, "RECONCILE_EMPTY_CONFIRM", 3))
        self._rest_symbols: Dict[str, str] = {}
        self._contract_sizes: Dict[str, float] = {
            "ETH": 0.001, "AAVE": 0.1, "APE": 0.1, "SOL": 0.01,
            "ADA": 10.0, "AVAX": 10.0, "XRP": 1.0, "LINK": 1.0,
        }
        self._tick_sizes: Dict[str, float] = {
            "ETH": 0.01, "AAVE": 0.01, "APE": 0.00001, "SOL": 0.01,
            "ADA": 0.0001, "AVAX": 0.001, "XRP": 0.0001, "LINK": 0.001,
        }
        self._lot_sizes: Dict[str, float] = {}
        self._leverage: Dict[str, int] = {coin: self.DEFAULT_LEVERAGE for coin in self.BASE_COINS}

    def _parse_risk_overrides(self) -> Dict[str, float]:
        result: Dict[str, float] = {}
        for part in _env(self._env, "RISK_PER_TRADE_PCT_PER_COIN", "").split(","):
            if "=" not in part:
                continue
            coin, value = part.split("=", 1)
            try:
                risk = float(value.strip())
            except ValueError:
                continue
            if 0 < risk <= 0.05:
                result[coin.strip().upper()] = risk
        return result

    def rest_symbol(self, coin: str) -> str:
        coin = coin.upper()
        return self._rest_symbols.get(coin, f"{coin}-USD_UM_XPERP")

    def set_rest_symbol(self, coin: str, symbol: str) -> None:
        self._rest_symbols[coin.upper()] = symbol

    def get_contract_size(self, coin: str) -> float:
        return self._contract_sizes.get(coin.upper(), 1.0)

    def set_dynamic_contract_size(self, coin: str, value: float) -> None:
        value = safe_float(value)
        if value > 0:
            self._contract_sizes[coin.upper()] = value

    def get_tick_size(self, coin: str) -> float:
        return self._tick_sizes.get(coin.upper(), 0.0)

    def set_dynamic_tick_size(self, coin: str, value: float) -> None:
        value = safe_float(value)
        if value > 0:
            self._tick_sizes[coin.upper()] = value

    def get_lot_size(self, coin: str) -> float:
        return self._lot_sizes.get(coin.upper(), 1.0)

    def set_dynamic_lot_size(self, coin: str, value: float) -> None:
        value = safe_float(value)
        if value > 0:
            self._lot_sizes[coin.upper()] = value

    def get_leverage(self, coin: str) -> int:
        return max(1, min(self.MAX_LEVERAGE_HARD, self._leverage.get(coin.upper(), self.DEFAULT_LEVERAGE)))

    def set_leverage(self, coin: str, value: int) -> None:
        self._leverage[coin.upper()] = max(1, min(self.MAX_LEVERAGE_HARD, int(value)))

    def get_risk_pct(self, coin: str) -> float:
        return self.RISK_PER_TRADE_PCT_PER_COIN.get(coin.upper(), self.RISK_PER_TRADE_PCT)

    def get_slippage(self, coin: str) -> float:
        return max(0.0, _env_float(self._env, f"SLIPPAGE_{coin.upper()}", 0.001))

    def price_decimals(self, coin: str) -> int:
        tick = self.get_tick_size(coin)
        if tick <= 0:
            return 8
        return max(0, min(10, int(round(-math.log10(tick)))))


CONFIG = Config()


def get_static_slippage(coin: str, cfg: Optional[Config] = None) -> float:
    return (cfg or CONFIG).get_slippage(coin)


def get_slippage(coin: str, cfg: Optional[Config] = None) -> float:
    return (cfg or CONFIG).get_slippage(coin)


def get_roundtrip_cost_pct(coin: str, cfg: Optional[Config] = None) -> float:
    config = cfg or CONFIG
    return 2.0 * config.FEE_RATE + 2.0 * get_slippage(coin, config)


def format_price(coin: str, price: float, cfg: Optional[Config] = None) -> str:
    return f"{price:.{(cfg or CONFIG).price_decimals(coin)}f}"


def round_to_tick(price: float, tick_size: float) -> float:
    price = safe_float(price)
    tick_size = safe_float(tick_size)
    if tick_size <= 0 or not math.isfinite(price):
        return price
    return round(round(price / tick_size) * tick_size, 10)


def quantize_price(coin: str, price: float, cfg: Optional[Config] = None) -> float:
    return round_to_tick(price, (cfg or CONFIG).get_tick_size(coin))


def _outward_tick(coin: str, price: float, direction: str, cfg: Optional[Config] = None) -> float:
    config = cfg or CONFIG
    tick = config.get_tick_size(coin)
    price = safe_float(price)
    if tick <= 0 or not math.isfinite(price):
        return price
    if str(direction).upper() == "LONG":
        return float(math.ceil((price - tick * 1e-9) / tick) * tick)
    return float(math.floor((price + tick * 1e-9) / tick) * tick)


def _rows(df: Any) -> List[Candle]:
    if df is None:
        return []
    if hasattr(df, "to_dict"):
        try:
            raw = df.to_dict("records")
        except TypeError:
            raw = None
    elif isinstance(df, dict):
        if "close" in df and isinstance(df["close"], (list, tuple)):
            raw = [
                {key: df[key][index] if key in df else None for key in ("ts", "open", "high", "low", "close", "volume")}
                for index in range(len(df["close"]))
            ]
        else:
            raw = [df]
    else:
        try:
            raw = list(df)
        except TypeError:
            raw = []
    if raw is None:
        raw = []
    result: List[Candle] = []
    for row in raw:
        if isinstance(row, Candle):
            result.append(row)
            continue
        if isinstance(row, (list, tuple)) and len(row) >= 5:
            row = {"ts": row[0], "open": row[1], "high": row[2], "low": row[3], "close": row[4], "volume": row[5] if len(row) > 5 else 0.0}
        getter = row.get if isinstance(row, dict) else lambda key, default=None, obj=row: getattr(obj, key, default)
        try:
            candle = Candle(
                ts=int(safe_float(getter("ts", getter("timestamp", getter("time", 0))))),
                open=float(getter("open")), high=float(getter("high")),
                low=float(getter("low")), close=float(getter("close")),
                volume=safe_float(getter("volume", 0.0)),
            )
        except (TypeError, ValueError):
            continue
        if all(math.isfinite(value) for value in (candle.open, candle.high, candle.low, candle.close)):
            result.append(candle)
    return result


def ema(values: Sequence[float], period: int) -> List[float]:
    period = max(1, int(period))
    if not values:
        return []
    alpha = 2.0 / (period + 1.0)
    result: List[float] = []
    previous: Optional[float] = None
    for value in values:
        value = safe_float(value, float("nan"))
        if not math.isfinite(value):
            result.append(previous if previous is not None else float("nan"))
            continue
        previous = value if previous is None else alpha * value + (1.0 - alpha) * previous
        result.append(previous)
    return result


def atr_wilder(high: Sequence[float], low: Sequence[float], close: Sequence[float], period: int = 14) -> List[float]:
    period = max(1, int(period))
    result: List[float] = []
    previous_atr: Optional[float] = None
    previous_close: Optional[float] = None
    for index in range(min(len(high), len(low), len(close))):
        current_close = float(close[index])
        if previous_close is None:
            true_range = float(high[index]) - float(low[index])
        else:
            true_range = max(
                float(high[index]) - float(low[index]),
                abs(float(high[index]) - previous_close),
                abs(float(low[index]) - previous_close),
            )
        previous_atr = true_range if previous_atr is None else (true_range + (period - 1) * previous_atr) / period
        result.append(previous_atr)
        previous_close = current_close
    return result


def wavetrend_compute(
    df: Any, channel_len: Optional[int] = None, avg_len: Optional[int] = None,
    cfg: Optional[Config] = None,
) -> Tuple[List[float], List[float], List[bool], List[bool]]:
    config = cfg or CONFIG
    rows = _rows(df)
    n1 = max(2, int(channel_len or config.WT_CHANNEL_LEN))
    n2 = max(2, int(avg_len or config.WT_AVG_LEN))
    if not rows:
        return [], [], [], []
    hlc3 = [(row.high + row.low + row.close) / 3.0 for row in rows]
    esa = ema(hlc3, n1)
    deviation = ema([abs(value - base) for value, base in zip(hlc3, esa)], n1)
    ci: List[float] = []
    for value, base, deviation_value in zip(hlc3, esa, deviation):
        ci.append((value - base) / (0.015 * deviation_value) if math.isfinite(deviation_value) and abs(deviation_value) >= 1e-15 else float("nan"))
    wt1 = ema(ci, n2)
    wt2: List[float] = []
    for index in range(len(wt1)):
        if index < 3:
            wt2.append(float("nan"))
            continue
        window = wt1[index - 3:index + 1]
        wt2.append(sum(window) / 4.0 if all(math.isfinite(value) for value in window) else float("nan"))
    overbought = [bool(math.isfinite(value) and value > config.WT_OB_LEVEL) for value in wt1]
    oversold = [bool(math.isfinite(value) and value < config.WT_OS_LEVEL) for value in wt1]
    return wt1, wt2, overbought, oversold


def wave_trend_analysis(df: Any, coin: Optional[str] = None, cfg: Optional[Config] = None) -> Dict[str, Any]:
    config = cfg or CONFIG
    rows = _rows(df)
    if len(rows) < max(30, config.WT_AVG_LEN + 8):
        return {"ok": False, "reason": "not enough 1H data", "coin": coin}
    wt1, wt2, overbought, oversold = wavetrend_compute(rows, cfg=config)
    eval_index = len(rows) - 2 if config.ENTRY_SIGNAL_CLOSED_BAR else len(rows) - 1
    if eval_index < 1 or eval_index >= len(rows):
        return {"ok": False, "reason": "no closed evaluation bar", "coin": coin}
    current_wt1 = safe_float(wt1[eval_index], float("nan"))
    current_wt2 = safe_float(wt2[eval_index], float("nan"))
    previous_wt1 = safe_float(wt1[eval_index - 1], float("nan"))
    previous_wt2 = safe_float(wt2[eval_index - 1], float("nan"))
    if not all(math.isfinite(value) for value in (current_wt1, current_wt2, previous_wt1, previous_wt2)):
        return {"ok": False, "reason": "WaveTrend is not ready", "coin": coin}
    atr_series = atr_wilder([row.high for row in rows], [row.low for row in rows], [row.close for row in rows], config.ATR_LEN)
    atr = atr_series[eval_index] if eval_index < len(atr_series) else 0.0
    bullish = current_wt1 > current_wt2
    bearish = current_wt1 < current_wt2
    return {
        "ok": True, "coin": (coin or "").upper(), "price": rows[eval_index].close,
        "bar_ts": str(rows[eval_index].ts), "wt1_now": current_wt1, "wt2_now": current_wt2,
        "wt_bull": bullish, "wt_bear": bearish,
        "wt_bull_reversal_now": previous_wt1 <= previous_wt2 and current_wt1 > current_wt2,
        "wt_bear_reversal_now": previous_wt1 >= previous_wt2 and current_wt1 < current_wt2,
        "wt_overbought_now": overbought[eval_index], "wt_oversold_now": oversold[eval_index],
        "atr": safe_float(atr),
    }


def analyse_entry_1h(df: Any, coin: Optional[str] = None, cfg: Optional[Config] = None) -> Dict[str, Any]:
    """Blue is LONG and purple is SHORT on the last closed 1H bar."""
    analysis = wave_trend_analysis(df, coin=coin, cfg=cfg)
    if not analysis.get("ok"):
        return analysis
    analysis.update({
        "wt_long_ok": analysis["wt_bull"], "wt_short_ok": analysis["wt_bear"],
        "long_cond_ok": analysis["wt_bull"], "short_cond_ok": analysis["wt_bear"],
        "long_entry": analysis["wt_bull"], "short_entry": analysis["wt_bear"],
    })
    return analysis


def wavetrend_reversal_exit_side(position_side: str, analysis: Dict[str, Any]) -> Optional[str]:
    if not analysis.get("ok"):
        return None
    side = str(position_side or "").upper()
    if side == "LONG" and analysis.get("wt_bear_reversal_now"):
        return "LONG"
    if side == "SHORT" and analysis.get("wt_bull_reversal_now"):
        return "SHORT"
    return None


def get_be_sl_min_profit_pct(coin: str, cfg: Optional[Config] = None) -> float:
    config = cfg or CONFIG
    value = config.MIN_NET_PROFIT_PCT + config.PROFIT_MARGIN_PCT
    if config.BE_SL_INCLUDE_PROFIT_MARGIN:
        value += config.MIN_NET_PROFIT_PCT
    return value


def get_be_sl_cost_buffer_pct(coin: str, cfg: Optional[Config] = None) -> float:
    config = cfg or CONFIG
    return get_roundtrip_cost_pct(coin, config) + get_be_sl_min_profit_pct(coin, config) + config.BE_SL_EXTRA_BUFFER_PCT


def be_sl_trigger_buffer(coin: str, price: float, cfg: Optional[Config] = None) -> float:
    config = cfg or CONFIG
    return max(config.get_tick_size(coin), price * 0.0002, price * get_slippage(coin, config))


def be_sl_triggered(price: float, be_target: float, direction: str, coin: str, cfg: Optional[Config] = None) -> bool:
    buffer = be_sl_trigger_buffer(coin, price, cfg)
    return price >= be_target + buffer if str(direction).upper() == "LONG" else price <= be_target - buffer


def compute_breakeven_sl(
    entry: float, old_sl: Optional[float], direction: str, coin: str,
    cfg: Optional[Config] = None,
) -> Tuple[Optional[float], bool]:
    config = cfg or CONFIG
    try:
        entry_value = float(entry)
    except (TypeError, ValueError):
        return old_sl, False
    if not math.isfinite(entry_value) or entry_value <= 0:
        return old_sl, False
    direction = str(direction or "").upper()
    if direction not in ("LONG", "SHORT"):
        return old_sl, False
    buffer_pct = get_be_sl_cost_buffer_pct(coin, config)
    if not math.isfinite(buffer_pct) or buffer_pct < 0:
        return old_sl, False
    if direction == "LONG":
        raw = entry_value * (1.0 + buffer_pct)
    else:
        raw = entry_value * (1.0 - buffer_pct)
        if raw <= 0:
            return old_sl, False
    break_even = _outward_tick(coin, raw, direction, config)
    if not math.isfinite(break_even) or break_even <= 0:
        return old_sl, False
    if old_sl is not None:
        try:
            old_value = float(old_sl)
            if math.isfinite(old_value) and old_value > 0:
                if direction == "LONG" and old_value >= break_even:
                    return old_sl, False
                if direction == "SHORT" and old_value <= break_even:
                    return old_sl, False
        except (TypeError, ValueError):
            pass
    return break_even, True


def compute_guaranteed_floor_sl(entry: float, direction: str, coin: str, cfg: Optional[Config] = None) -> Optional[float]:
    if str(direction or "").upper() not in ("LONG", "SHORT") or entry is None or entry <= 0:
        return None
    floor, _ = compute_breakeven_sl(entry, 0.0 if str(direction).upper() == "LONG" else float("inf"), direction, coin, cfg)
    return floor if floor and floor > 0 else None


def normalize_contract_size(coin: str, size: float, cfg: Optional[Config] = None) -> float:
    config = cfg or CONFIG
    lot = safe_float(config.get_lot_size(coin), 1.0)
    if lot <= 0:
        lot = 1.0
    value = math.floor((safe_float(size) + 1e-9) / lot) * lot
    return round(value, 10)


def compute_size_for_risk(
    equity: float, entry: float, sl: float, risk_pct: float, leverage: int,
    coin: str, cfg: Optional[Config] = None,
) -> Tuple[Optional[float], float, float, float, float, float]:
    config = cfg or CONFIG
    equity, entry, sl, risk_pct = safe_float(equity), safe_float(entry), safe_float(sl), safe_float(risk_pct)
    if equity <= 0 or entry <= 0 or sl <= 0 or risk_pct <= 0 or leverage <= 0:
        return None, 0.0, 0.0, 0.0, 0.0, 0.0
    risk_per_unit = abs(entry - sl)
    if risk_per_unit <= 0:
        return None, 0.0, 0.0, 0.0, 0.0, 0.0
    roundtrip_pct = get_roundtrip_cost_pct(coin, config)
    risk_usdc = equity * risk_pct
    contract_size = config.get_contract_size(coin)
    cost_per_contract = entry * contract_size * roundtrip_pct
    denominator = risk_per_unit * contract_size + cost_per_contract
    if denominator <= 0:
        return None, 0.0, 0.0, risk_usdc, 0.0, roundtrip_pct
    size = normalize_contract_size(coin, risk_usdc / denominator, config)
    if size <= 0:
        return None, 0.0, 0.0, risk_usdc, 0.0, roundtrip_pct
    notional = size * contract_size * entry
    margin = notional / max(leverage, 1)
    gross_risk = risk_per_unit * size * contract_size
    estimated_costs = notional * roundtrip_pct
    risk_after_fees = risk_usdc - estimated_costs
    if margin > equity * 0.98 or gross_risk + estimated_costs > risk_usdc * (1.0 + 1e-9) or risk_after_fees <= 0:
        return None, 0.0, 0.0, risk_usdc, 0.0, roundtrip_pct
    return size, notional, margin, risk_usdc, risk_after_fees, roundtrip_pct


def compute_gross_pnl(coin: str, side: str, entry: float, price: float, size: float, cfg: Optional[Config] = None) -> float:
    contract_size = (cfg or CONFIG).get_contract_size(coin)
    return (price - entry) * size * contract_size if str(side).upper() == "LONG" else (entry - price) * size * contract_size


def estimate_close_costs(coin: str, price: float, size: float, cfg: Optional[Config] = None) -> float:
    config = cfg or CONFIG
    return price * size * config.get_contract_size(coin) * (config.FEE_RATE + get_slippage(coin, config))


def estimate_net_unrealized_pnl(coin: str, side: str, entry: float, price: float, size: float, cfg: Optional[Config] = None) -> float:
    config = cfg or CONFIG
    entry_fee = entry * size * config.get_contract_size(coin) * config.FEE_RATE
    return compute_gross_pnl(coin, side, entry, price, size, config) - entry_fee - estimate_close_costs(coin, price, size, config)


@dataclass
class Position:
    coin: str
    symbol: str
    side: str
    entry_price: float
    size: float
    sl_price: float
    initial_sl_price: float
    sl_distance_pct_at_entry: float
    atr_at_entry: float
    entry_time: datetime
    atr_current: float = 0.0
    contract_size: float = 1.0
    tick_size: float = 0.0
    fee_rate: float = 0.0002
    slippage_pct: float = 0.001
    leverage: int = 1
    margin_mode: str = "isolated"
    current_price: float = 0.0
    unrealized_pnl: float = 0.0
    net_unrealized_pnl: float = 0.0
    okx_order_id: str = ""
    okx_algo_id: str = ""
    okx_algo_clord_id: str = ""
    sl_order_attempt_ts: float = 0.0
    entry_reason: str = ""
    sl_source: str = "INITIAL_ATR"
    be_sl_applied: bool = False
    be_sl_price: float = 0.0
    be_sl_attempts: int = 0
    be_sl_waiting: bool = False
    trailing_active: bool = False
    trailing_peak_price: float = 0.0
    trailing_sl_price: float = 0.0

    def update_pnl(self, price: float, cfg: Optional[Config] = None) -> None:
        self.current_price = price
        self.unrealized_pnl = compute_gross_pnl(self.coin, self.side, self.entry_price, price, self.size, cfg)
        self.net_unrealized_pnl = estimate_net_unrealized_pnl(self.coin, self.side, self.entry_price, price, self.size, cfg)


@dataclass
class ClosedTrade:
    coin: str
    side: str
    entry_price: float
    exit_price: float
    size: float
    entry_time: datetime
    exit_time: datetime
    realized_pnl: float
    fees: float
    exit_reason: str
    sl_source: str


def serialize_position(position: Position) -> Dict[str, Any]:
    data = asdict(position)
    data["entry_time"] = position.entry_time.isoformat()
    return data


def serialize_trade(trade: ClosedTrade) -> Dict[str, Any]:
    data = asdict(trade)
    data["entry_time"] = trade.entry_time.isoformat()
    data["exit_time"] = trade.exit_time.isoformat()
    return data


def _position_from_dict(data: Dict[str, Any]) -> Optional[Position]:
    try:
        values = {field.name: data[field.name] for field in fields(Position) if field.name in data}
        values["entry_time"] = datetime.fromisoformat(values["entry_time"])
        return Position(**values)
    except (KeyError, TypeError, ValueError):
        return None


def _trade_from_dict(data: Dict[str, Any]) -> Optional[ClosedTrade]:
    try:
        values = {field.name: data[field.name] for field in fields(ClosedTrade) if field.name in data}
        values["entry_time"] = datetime.fromisoformat(values["entry_time"])
        values["exit_time"] = datetime.fromisoformat(values["exit_time"])
        return ClosedTrade(**values)
    except (KeyError, TypeError, ValueError):
        return None


def api_keys_valid(cfg: Config) -> bool:
    placeholders = {"", "your_api_key_here", "your_secret_here", "your_passphrase_here"}
    return not (cfg.OKX_API_KEY in placeholders or cfg.OKX_API_SECRET in placeholders or cfg.OKX_API_PASSPHRASE in placeholders)


def live_mode_permitted(cfg: Config) -> bool:
    return cfg.TRADING_MODE == "LIVE" and cfg.ALLOW_LIVE and api_keys_valid(cfg)


class OKXExchange:
    def __init__(self, api_key: str = "", api_secret: str = "", passphrase: str = "", cfg: Optional[Config] = None, session: Any = None):
        self.cfg = cfg or CONFIG
        self.api_key = api_key or self.cfg.OKX_API_KEY
        self.api_secret = api_secret or self.cfg.OKX_API_SECRET
        self.passphrase = passphrase or self.cfg.OKX_API_PASSPHRASE
        self.base = self.cfg.OKX_REST
        self.base_fallback = self.cfg.OKX_REST_FALLBACK
        self._active_base = self.base
        self._session = session
        self._last_order_error = ""
        self._xperp_instruments: Dict[str, str] = {}
        if self._session is None:
            if requests is None:
                raise RuntimeError("Install requests before using OKXExchange")
            self._session = requests.Session()
        self._session.headers.update({"Content-Type": "application/json", "Accept": "application/json"})

    @property
    def apiKey(self) -> str:
        return self.api_key

    def _get_base(self) -> str:
        return self._active_base

    def _set_active_base(self, base: str) -> None:
        self._active_base = base

    def _sign_headers(self, method: str, request_path: str, body_str: str) -> Dict[str, str]:
        now = datetime.now(timezone.utc)
        timestamp = now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"
        message = timestamp + method.upper() + request_path + body_str
        signature = base64.b64encode(hmac.new(self.api_secret.encode(), message.encode(), hashlib.sha256).digest()).decode()
        headers = {
            "OK-ACCESS-KEY": self.api_key,
            "OK-ACCESS-SIGN": signature,
            "OK-ACCESS-TIMESTAMP": timestamp,
            "OK-ACCESS-PASSPHRASE": self.passphrase,
            "Content-Type": "application/json",
        }
        if self.cfg.OKX_SIMULATED == "1":
            headers["x-simulated-trading"] = "1"
        return headers

    def _request(self, method: str, path: str, params: Optional[Dict[str, Any]] = None, body: Any = None, private: bool = False, tag: str = "generic") -> Optional[Dict[str, Any]]:
        params = params or {}
        query = urlencode(params) if method.upper() == "GET" and params else ""
        request_path = path + (f"?{query}" if query else "")
        body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
        idempotent = method.upper() in ("GET", "DELETE")
        bases = [self._active_base]
        if idempotent and self.base_fallback not in bases:
            bases.append(self.base_fallback)
        attempts = self.cfg.NET_REQUEST_ATTEMPTS if idempotent else 1
        last_error = ""
        for base in bases:
            for attempt in range(attempts):
                try:
                    headers = self._sign_headers(method, request_path, body_str) if private else {}
                    kwargs: Dict[str, Any] = {
                        "headers": headers,
                        "timeout": (self.cfg.NET_TIMEOUT_CONNECT_SEC, self.cfg.NET_TIMEOUT_READ_SEC),
                    }
                    if method.upper() != "GET" and body is not None:
                        kwargs["data"] = body_str
                    response = self._session.request(method.upper(), base + request_path, **kwargs)
                    if response.status_code != 200:
                        last_error = f"HTTP {response.status_code}"
                        break
                    payload = response.json()
                    if not isinstance(payload, dict):
                        last_error = "invalid JSON response"
                        break
                    if payload.get("code") not in (None, "0"):
                        last_error = f"OKX code={payload.get('code')} msg={payload.get('msg')}"
                        if private:
                            self._last_order_error = last_error
                        break
                    self._set_active_base(base)
                    return payload
                except Exception as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                    if attempt + 1 < attempts:
                        time.sleep(self.cfg.NET_RETRY_BACKOFF_SEC * (2 ** attempt))
        if private:
            self._last_order_error = last_error or "request failed"
        return None

    def _public_get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        return self._request("GET", path, params=params, private=False, tag="public")

    def _private(self, method: str, path: str, params: Optional[Dict[str, Any]] = None, body: Any = None, tag: str = "generic") -> Optional[Dict[str, Any]]:
        if not self.api_key or not self.api_secret or not self.passphrase:
            self._last_order_error = "missing API credentials"
            return None
        return self._request(method, path, params=params, body=body, private=True, tag=tag)

    def fetch_ohlcv(self, inst_id: str, interval: str = "1H", limit: int = 300) -> List[Candle]:
        payload = self._public_get("/api/v5/market/candles", {"instId": inst_id, "bar": interval, "limit": str(min(limit, 300))})
        if not payload or payload.get("code") != "0":
            return []
        result: List[Candle] = []
        for row in payload.get("data", []) or []:
            if len(row) < 6:
                continue
            try:
                result.append(Candle(int(row[0]), float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])))
            except (TypeError, ValueError):
                continue
        result.sort(key=lambda candle: candle.ts)
        return result[-limit:]

    def fetch_ticker_price(self, inst_id: str) -> Optional[float]:
        payload = self._public_get("/api/v5/market/ticker", {"instId": inst_id})
        if not payload or payload.get("code") != "0":
            return None
        rows = payload.get("data", []) or []
        if not rows:
            return None
        return safe_float(rows[0].get("last"), 0.0) or None

    def discover_xperp_instruments(self) -> Dict[str, str]:
        payload = self._public_get("/api/v5/public/instruments", {"instType": "FUTURES"})
        if not payload or payload.get("code") != "0":
            return {}
        result: Dict[str, str] = {}
        for instrument in payload.get("data", []) or []:
            if str(instrument.get("ruleType", "")).lower() != "xperp":
                continue
            inst_id = str(instrument.get("instId", ""))
            coin = inst_id.split("-")[0].upper()
            if coin not in self.cfg.BASE_COINS:
                continue
            if coin in result and len(result[coin]) >= len(inst_id):
                continue
            result[coin] = inst_id
            self.cfg.set_rest_symbol(coin, inst_id)
            self.cfg.set_dynamic_contract_size(coin, instrument.get("ctVal"))
            self.cfg.set_dynamic_tick_size(coin, instrument.get("tickSz"))
            self.cfg.set_dynamic_lot_size(coin, instrument.get("lotSz"))
        self._xperp_instruments = result
        return result

    def get_xperp_instid(self, coin: str) -> Optional[str]:
        coin = coin.upper()
        if not self._xperp_instruments:
            self.discover_xperp_instruments()
        return self._xperp_instruments.get(coin) or self.cfg._rest_symbols.get(coin)

    def fetch_balance(self) -> Optional[Dict[str, Dict[str, float]]]:
        payload = self._private("GET", "/api/v5/account/balance", tag="balance")
        if not payload or payload.get("code") != "0":
            return None
        rows = payload.get("data", []) or []
        if not rows:
            return {}
        result: Dict[str, Dict[str, float]] = {}
        for item in rows[0].get("details", []) or []:
            currency = item.get("ccy")
            if currency:
                result[currency] = {
                    "total": safe_float(item.get("eq")),
                    "avail": safe_float(item.get("availBal")),
                    "frozen": safe_float(item.get("frozenBal")),
                }
        return result

    def fetch_usd_balance_details(self) -> Optional[Dict[str, float]]:
        balances = self.fetch_balance()
        if balances is None:
            return None
        for currency in ("USDC", "USDT", "USD"):
            if currency in balances:
                return {"total": balances[currency]["total"], "avail": balances[currency]["avail"], "frozen": balances[currency]["frozen"], "ccy": currency}
        return {"total": 0.0, "avail": 0.0, "frozen": 0.0, "ccy": "USD"}

    def fetch_positions(self) -> Optional[List[Dict[str, Any]]]:
        payload = self._private("GET", "/api/v5/account/positions", params={"instType": "FUTURES"}, tag="positions")
        if not payload or payload.get("code") != "0":
            return None
        return payload.get("data", []) or []

    def set_leverage(self, inst_id: str, leverage: int, mgn_mode: str = "isolated") -> Dict[str, Any]:
        payload = self._private("POST", "/api/v5/account/set-leverage", body={"instId": inst_id, "lever": str(int(leverage)), "mgnMode": mgn_mode, "posSide": "net"}, tag="leverage")
        if payload is None:
            return {"ok": False, "error": self._last_order_error}
        return self._order_result(payload)

    def create_market_order(
        self, inst_id: str, side: str, size: float, td_mode: str = "isolated",
        leverage: Optional[int] = None, reduce_only: bool = False, cl_ord_id: str = "",
    ) -> Dict[str, Any]:
        coin = inst_id.split("-")[0].upper()
        size = normalize_contract_size(coin, size, self.cfg)
        if size <= 0:
            return {"ok": False, "error": "size is below the instrument lot size"}
        body: Dict[str, Any] = {
            "instId": inst_id, "tdMode": td_mode, "posSide": "net", "side": side,
            "ordType": "market", "sz": self._format_number(size),
        }
        if leverage is not None:
            body["lever"] = str(int(leverage))
        if reduce_only:
            body["reduceOnly"] = "true"
        if cl_ord_id:
            body["clOrdId"] = cl_ord_id
        payload = self._private("POST", "/api/v5/trade/order", body=body, tag="order")
        if payload is None:
            return {"ok": False, "error": self._last_order_error}
        return self._order_result(payload)

    def fetch_order(self, inst_id: str, order_id: str = "", cl_ord_id: str = "") -> Optional[Dict[str, Any]]:
        params: Dict[str, Any] = {"instId": inst_id}
        if order_id:
            params["ordId"] = order_id
        elif cl_ord_id:
            params["clOrdId"] = cl_ord_id
        else:
            return None
        payload = self._private("GET", "/api/v5/trade/order", params=params, tag="order_info")
        if not payload or payload.get("code") != "0":
            return None
        rows = payload.get("data", []) or []
        return rows[0] if rows else None

    def close_position_market(self, inst_id: str, mgn_mode: str = "isolated") -> Dict[str, Any]:
        payload = self._private("POST", "/api/v5/trade/close-position", body={"instId": inst_id, "mgnMode": mgn_mode, "posSide": "net", "autoCxl": True}, tag="close")
        if payload is None:
            return {"ok": False, "error": self._last_order_error}
        return self._order_result(payload)

    @staticmethod
    def _format_number(value: float) -> str:
        return f"{value:.10f}".rstrip("0").rstrip(".")

    def _order_result(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if payload.get("code") == "0":
            return {"ok": True, "result": payload}
        return {"ok": False, "error": payload.get("data") or payload.get("msg") or payload, "result": payload}

    def place_sl_only_algo(
        self, inst_id: str, side: str, size: float, sl_trigger_px: float,
        td_mode: str = "isolated", algo_cl_ord_id: str = "",
    ) -> Dict[str, Any]:
        coin = inst_id.split("-")[0].upper()
        if size <= 0:
            return {"ok": False, "error": "invalid position size"}
        sl = quantize_price(coin, sl_trigger_px, self.cfg)
        last = self.fetch_ticker_price(inst_id)
        if last:
            if side == "sell" and sl >= last:
                return {"ok": False, "error": "SL must be below last price"}
            if side == "buy" and sl <= last:
                return {"ok": False, "error": "SL must be above last price"}
        body = {
            "instId": inst_id, "tdMode": td_mode, "side": side, "posSide": "net",
            "ordType": "conditional", "sz": self._format_number(size), "reduceOnly": "true",
            "slTriggerPx": self._format_number(sl), "slOrdPx": "-1",
        }
        if algo_cl_ord_id:
            body["algoClOrdId"] = algo_cl_ord_id
        payload = self._private("POST", "/api/v5/trade/order-algo", body=body, tag="algo")
        if payload is None:
            return {"ok": False, "error": self._last_order_error}
        return self._order_result(payload)

    def amend_algo(self, inst_id: str, algo_id: str, new_sl: float, close_side: str) -> Dict[str, Any]:
        coin = inst_id.split("-")[0].upper()
        new_sl = quantize_price(coin, new_sl, self.cfg)
        last = self.fetch_ticker_price(inst_id)
        if last:
            if close_side == "sell" and new_sl >= last:
                return {"ok": False, "error": "SL must be below last price"}
            if close_side == "buy" and new_sl <= last:
                return {"ok": False, "error": "SL must be above last price"}
        body = {"instId": inst_id, "algoId": algo_id, "newSlTriggerPx": self._format_number(new_sl)}
        payload = self._private("POST", "/api/v5/trade/amend-algos", body=body, tag="amend_algo")
        if payload is None:
            return {"ok": False, "error": self._last_order_error}
        if payload.get("code") != "0":
            return {"ok": False, "error": payload.get("data") or payload.get("msg") or payload, "result": payload}
        return {"ok": True, "result": payload}

    def cancel_algo(self, inst_id: str, algo_id: str) -> Dict[str, Any]:
        payload = self._private("POST", "/api/v5/trade/cancel-algos", body=[{"instId": inst_id, "algoId": algo_id}], tag="cancel_algo")
        if payload is None:
            return {"ok": False, "error": self._last_order_error}
        return self._order_result(payload)

    def fetch_algo_orders_pending(self, inst_id: Optional[str] = None) -> List[Dict[str, Any]]:
        params: Dict[str, Any] = {"ordType": "conditional"}
        if inst_id:
            params["instId"] = inst_id
        payload = self._private("GET", "/api/v5/trade/orders-algo-pending", params=params, tag="algo_list")
        if not payload or payload.get("code") != "0":
            return []
        return payload.get("data", []) or []

    def find_algo_for_inst(self, inst_id: str, algo_cl_ord_id: str = "") -> Optional[Dict[str, Any]]:
        for order in self.fetch_algo_orders_pending(inst_id):
            if str(order.get("instId", "")) != str(inst_id):
                continue
            if algo_cl_ord_id and str(order.get("algoClOrdId", "")) != algo_cl_ord_id:
                continue
            return order
        return None

    def get_position_row(self, inst_id: str) -> Optional[Dict[str, Any]]:
        positions = self.fetch_positions()
        if positions is None:
            return None
        for position in positions:
            if position.get("instId") == inst_id and safe_float(position.get("pos")) != 0:
                return position
        return None

    def find_recent_fill(self, inst_id: str, side: Optional[str] = None, order_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        if not order_id:
            return None
        params: Dict[str, Any] = {"instId": inst_id, "ordId": order_id, "limit": "10"}
        payload = self._private("GET", "/api/v5/trade/fills", params=params, tag="fills")
        if not payload or payload.get("code") != "0":
            return None
        for row in payload.get("data", []) or []:
            if str(row.get("instId", inst_id)) != str(inst_id):
                continue
            if order_id and str(row.get("ordId", order_id)) != str(order_id):
                continue
            if side and str(row.get("side", "")).lower() != side.lower():
                continue
            if safe_float(row.get("fillPx")) > 0:
                return row
        return None


class TradingBot:
    def __init__(self, cfg: Optional[Config] = None, exchange: Optional[OKXExchange] = None):
        self.cfg = cfg or CONFIG
        self.ex = exchange or OKXExchange(cfg=self.cfg)
        self.mode = "LIVE" if live_mode_permitted(self.cfg) else "PAPER"
        self.auto_trade = self.cfg.AUTO_TRADE_DEFAULT
        self.paper_balance = self.cfg.PAPER_START_USDC
        self.live_balance = 0.0
        self.live_balance_details: Dict[str, float] = {}
        self.positions: List[Position] = []
        self.closed_trades: List[ClosedTrade] = []
        self.last_tick_status: Dict[str, Dict[str, Any]] = {}
        self._last_entry_signature: Dict[str, str] = {}
        self._last_entry_signature_ts: Dict[str, float] = {}
        self._last_exit_bar: Dict[str, str] = {}
        self._last_close_ts: Dict[str, float] = {}
        self._last_prices: Dict[str, float] = {}
        self._external_coins: set[str] = set()
        self._live_positions_unknown = False
        self._live_balance_unknown = False
        self._missing_okx_counts: Dict[str, int] = {}
        self._lock = threading.RLock()
        self.running = False
        self.paused = False
        self.log_history: List[str] = []
        self.day_start_date = datetime.now(timezone.utc).date()
        self.day_start_equity = self.paper_balance
        self.realized_today = 0.0
        self.halted_for_day = False
        self._load_state()
        if self.mode == "LIVE":
            self._refresh_balance()
            self._refresh_okx_positions()

    @property
    def balance(self) -> float:
        return self.live_balance if self.mode == "LIVE" else self.paper_balance

    def log(self, message: str) -> None:
        entry = f"{ams_now().isoformat()} | {message}"
        self.log_history.append(entry)
        del self.log_history[:-200]
        log.info(message)

    def get_position(self, coin: str) -> Optional[Position]:
        coin = coin.upper()
        return next((position for position in self.positions if position.coin == coin), None)

    def _has_position(self, coin: str) -> bool:
        return self.get_position(coin) is not None

    def _refresh_balance(self) -> None:
        if self.mode != "LIVE":
            return
        details = self.ex.fetch_usd_balance_details()
        if details is None:
            self._live_balance_unknown = True
            log.warning("OKX balance unknown; new LIVE entries are paused")
            return
        self._live_balance_unknown = False
        self.live_balance = details["total"]
        self.live_balance_details = details

    def get_equity(self) -> float:
        if self.mode == "LIVE":
            return self.live_balance
        return self.paper_balance + sum(position.net_unrealized_pnl for position in self.positions)

    def _refresh_okx_positions(self) -> None:
        if self.mode != "LIVE":
            return
        rows = self.ex.fetch_positions()
        if rows is None:
            self._live_positions_unknown = True
            log.warning("OKX positions unknown; new LIVE entries are paused")
            return
        self._live_positions_unknown = False
        self._external_coins = set()
        open_rows = [row for row in rows if safe_float(row.get("pos")) != 0]
        rows_by_inst = {str(row.get("instId", "")): row for row in open_rows}
        rows_by_coin = {str(row.get("instId", "")).split("-")[0].upper(): row for row in open_rows}
        for row in open_rows:
            inst_id = str(row.get("instId", ""))
            coin = inst_id.split("-")[0].upper()
            if coin in self.cfg.BASE_COINS and not self._has_position(coin):
                self._external_coins.add(coin)
                log.warning(f"{coin}: OKX position exists without a local position; entry skipped")
        for position in list(self.positions):
            row = rows_by_inst.get(position.symbol) or rows_by_coin.get(position.coin)
            if row is not None and str(row.get("instId", "")) != position.symbol:
                position.symbol = str(row.get("instId", position.symbol))
            actual_pos = safe_float(row.get("pos")) if row is not None else 0.0
            same_side = row is not None and ((position.side == "LONG" and actual_pos > 0) or (position.side == "SHORT" and actual_pos < 0))
            if row is None or not same_side:
                self._missing_okx_counts[position.coin] = self._missing_okx_counts.get(position.coin, 0) + 1
                if self._missing_okx_counts[position.coin] < self.cfg.RECONCILE_EMPTY_CONFIRM:
                    continue
                self._missing_okx_counts[position.coin] = 0
                price = self.ex.fetch_ticker_price(position.symbol) or position.current_price or position.entry_price
                self._close_position_locked(position, price, "RECONCILE_EXTERNAL", external=True)
                continue
            self._missing_okx_counts[position.coin] = 0
            actual_size = abs(actual_pos)
            if actual_size > 0 and actual_size != position.size:
                position.size = actual_size
                position.update_pnl(position.current_price or self.ex.fetch_ticker_price(position.symbol) or position.entry_price, self.cfg)
                log.warning(f"{position.coin}: local size synchronized with OKX ({actual_size})")

    def _check_daily_reset(self) -> None:
        today = datetime.now(timezone.utc).date()
        if today != self.day_start_date:
            self.day_start_date = today
            self.day_start_equity = self.get_equity()
            self.realized_today = 0.0
            self.halted_for_day = False

    def _check_risk_limits(self) -> Tuple[bool, str]:
        self._check_daily_reset()
        equity = self.get_equity()
        if equity < self.cfg.MIN_EQUITY_USDC:
            return False, f"equity {equity:.2f} below minimum"
        if self.day_start_equity > 0:
            loss_pct = self.realized_today / self.day_start_equity
            if loss_pct <= -self.cfg.MAX_DAILY_LOSS_PCT or self.halted_for_day:
                self.halted_for_day = True
                return False, "daily loss limit reached"
        if len(self.positions) + len(self._external_coins) >= self.cfg.MAX_POSITIONS:
            return False, "maximum positions reached"
        if self.mode == "LIVE" and self._live_positions_unknown:
            return False, "OKX positions unknown"
        if self.mode == "LIVE" and self._live_balance_unknown:
            return False, "OKX balance unknown"
        return True, ""

    def _cooldown_remaining(self, coin: str) -> float:
        if self.cfg.COOLDOWN_SEC <= 0:
            return 0.0
        last = self._last_close_ts.get(coin.upper(), 0.0)
        return max(0.0, self.cfg.COOLDOWN_SEC - (time.time() - last)) if last > 0 else 0.0

    def save_state(self) -> None:
        state = {
            "version": "wavetrend-only-1", "saved_at": ams_now().isoformat(), "mode": self.mode,
            "paper_balance": self.paper_balance, "live_balance": self.live_balance,
            "positions": [serialize_position(position) for position in self.positions],
            "closed_trades": [serialize_trade(trade) for trade in self.closed_trades],
            "last_close_ts": self._last_close_ts, "last_exit_bar": self._last_exit_bar,
            "last_entry_signature": self._last_entry_signature, "realized_today": self.realized_today,
            "day_start_equity": self.day_start_equity, "day_start_date": self.day_start_date.isoformat(),
            "halted_for_day": self.halted_for_day,
        }
        path = self.cfg.STATE_FILE
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        temporary = path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2)
        os.replace(temporary, path)

    def _load_state(self) -> None:
        path = self.cfg.STATE_FILE
        if not os.path.exists(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as handle:
                state = json.load(handle)
            state_mode = state.get("mode")
            if state.get("version") != "wavetrend-only-1":
                log.info("Ignoring state from an incompatible bot version")
                return
            if state_mode and state_mode != self.mode:
                log.info(f"Ignoring {state_mode} state while running in {self.mode} mode")
                return
            self.paper_balance = safe_float(state.get("paper_balance"), self.paper_balance)
            self.live_balance = safe_float(state.get("live_balance"), self.live_balance)
            if not state_mode and self.mode == "LIVE":
                self.positions = []
            else:
                self.positions = [position for position in (_position_from_dict(item) for item in state.get("positions", []) if isinstance(item, dict)) if position]
            self.closed_trades = [trade for trade in (_trade_from_dict(item) for item in state.get("closed_trades", []) if isinstance(item, dict)) if trade]
            self._last_close_ts = {str(key): safe_float(value) for key, value in (state.get("last_close_ts") or {}).items()}
            self._last_exit_bar = {str(key): str(value) for key, value in (state.get("last_exit_bar") or {}).items()}
            self._last_entry_signature = {str(key): str(value) for key, value in (state.get("last_entry_signature") or {}).items()}
            self.realized_today = safe_float(state.get("realized_today"))
            self.day_start_equity = safe_float(state.get("day_start_equity"), self.day_start_equity)
            self.halted_for_day = bool(state.get("halted_for_day", False))
            if state.get("day_start_date"):
                self.day_start_date = datetime.fromisoformat(state["day_start_date"]).date()
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            log.warning(f"Could not load state file: {exc}")

    def _initial_sl(self, coin: str, entry: float, direction: str, atr: float) -> Optional[float]:
        if entry <= 0 or atr <= 0:
            return None
        distance = atr * self.cfg.INITIAL_SL_ATR_MULT
        raw = entry - distance if direction == "LONG" else entry + distance
        tick = self.cfg.get_tick_size(coin)
        if tick > 0:
            raw = math.floor((raw + tick * 1e-9) / tick) * tick if direction == "LONG" else math.ceil((raw - tick * 1e-9) / tick) * tick
        if raw <= 0 or (direction == "LONG" and raw >= entry) or (direction == "SHORT" and raw <= entry):
            return None
        if abs(entry - raw) / entry > self.cfg.SL_ABS_MAX_DISTANCE_PCT:
            return None
        return raw

    @staticmethod
    def _new_client_id(prefix: str) -> str:
        return f"{prefix}{uuid.uuid4().hex[:24]}"

    def _wait_for_entry_fill(
        self, inst_id: str, side: str, direction: str, order_id: str, cl_ord_id: str,
    ) -> Tuple[Optional[Dict[str, Any]], str]:
        for attempt in range(self.cfg.ORDER_FILL_ATTEMPTS):
            fill: Optional[Dict[str, Any]] = None
            if order_id:
                fill = self.ex.find_recent_fill(inst_id, side=side, order_id=order_id)
            elif cl_ord_id and hasattr(self.ex, "fetch_order"):
                order = self.ex.fetch_order(inst_id, cl_ord_id=cl_ord_id)
                if order:
                    order_id = str(order.get("ordId", "") or order_id)
                    if order_id:
                        fill = self.ex.find_recent_fill(inst_id, side=side, order_id=order_id)
                    if fill is None and safe_float(order.get("avgPx")) > 0 and safe_float(order.get("accFillSz")) > 0:
                        fill = {
                            "fillPx": order.get("avgPx"), "fillSz": order.get("accFillSz"),
                            "ordId": order_id,
                        }
            if fill is None:
                positions = self.ex.fetch_positions()
                if positions is not None:
                    for row in positions:
                        if str(row.get("instId", "")) != inst_id:
                            continue
                        pos = safe_float(row.get("pos"))
                        if (direction == "LONG" and pos <= 0) or (direction == "SHORT" and pos >= 0):
                            continue
                        fill = {
                            "fillPx": row.get("avgPx") or self.ex.fetch_ticker_price(inst_id),
                            "fillSz": pos, "ordId": order_id,
                        }
                        break
            if fill is not None:
                fill_price = safe_float(fill.get("fillPx"))
                if fill_price <= 0:
                    fill_price = safe_float(fill.get("avgPx"))
                if fill_price > 0:
                    fill["fillPx"] = fill_price
                    return fill, order_id
            if attempt + 1 < self.cfg.ORDER_FILL_ATTEMPTS:
                time.sleep(self.cfg.ORDER_FILL_POLL_SEC)
        return None, order_id

    def _open_position(self, coin: str, direction: str, price: float, atr: float, analysis: Dict[str, Any]) -> bool:
        coin = coin.upper()
        direction = direction.upper()
        if direction not in ("LONG", "SHORT") or self._has_position(coin):
            return False
        if direction == "SHORT" and self.mode == "LIVE" and not self.cfg.ALLOW_LIVE_SHORT:
            self.log(f"skip {coin}: LIVE short disabled")
            return False
        ok, reason = self._check_risk_limits()
        if not ok:
            self.log(f"skip {coin}: {reason}")
            return False
        inst_id = self.cfg.rest_symbol(coin)
        if self.mode == "LIVE":
            inst_id = self.ex.get_xperp_instid(coin) or inst_id
        initial_sl = self._initial_sl(coin, price, direction, atr)
        if initial_sl is None:
            self.log(f"skip {coin}: invalid ATR initial SL")
            return False
        equity = self.get_equity()
        leverage = self.cfg.get_leverage(coin)
        size, notional, margin, risk_usdc, risk_after_fees, roundtrip = compute_size_for_risk(
            equity, price, initial_sl, self.cfg.get_risk_pct(coin), leverage, coin, self.cfg
        )
        if size is None or size <= 0 or risk_after_fees <= 0:
            self.log(f"skip {coin}: risk-based sizing failed")
            return False
        order_id = ""
        algo_id = ""
        algo_clord_id = ""
        sl_attempt_ts = 0.0
        actual_size = size
        entry_price = price
        if self.mode == "LIVE":
            leverage_result = self.ex.set_leverage(inst_id, leverage, self.cfg.MARGIN_MODE)
            if not leverage_result.get("ok"):
                self.log(f"warning {coin}: leverage update failed: {leverage_result.get('error')}")
            entry_clord_id = self._new_client_id("we")
            algo_clord_id = self._new_client_id("wa")
            side = "buy" if direction == "LONG" else "sell"
            order = self.ex.create_market_order(
                inst_id, side, size, self.cfg.MARGIN_MODE, leverage, cl_ord_id=entry_clord_id,
            )
            if not order.get("ok"):
                self.log(f"skip {coin}: market order failed: {order.get('error')}")
                return False
            try:
                order_id = str((order.get("result", {}).get("data") or [{}])[0].get("ordId", "") or "")
            except (IndexError, AttributeError):
                pass
            fill, order_id = self._wait_for_entry_fill(inst_id, side, direction, order_id, entry_clord_id)
            if fill is None:
                self._refresh_okx_positions()
                self.log(f"error {coin}: entry order was accepted but no fill/position could be confirmed")
                return False
            entry_price = safe_float(fill.get("fillPx"), price)
            fill_size = safe_float(fill.get("fillSz"))
            if fill_size <= 0:
                fill_size = safe_float(fill.get("accFillSz"))
            if fill_size > 0:
                actual_size = abs(fill_size)
            initial_sl = self._initial_sl(coin, entry_price, direction, atr)
            if initial_sl is None or actual_size <= 0:
                self.ex.close_position_market(inst_id, self.cfg.MARGIN_MODE)
                self.log(f"skip {coin}: invalid SL or size after fill")
                return False
            close_side = "sell" if direction == "LONG" else "buy"
            sl_order = self.ex.place_sl_only_algo(
                inst_id, close_side, actual_size, initial_sl, self.cfg.MARGIN_MODE, algo_clord_id,
            )
            sl_attempt_ts = time.time()
            if sl_order.get("ok"):
                try:
                    algo_id = str((sl_order["result"].get("data") or [{}])[0].get("algoId", "") or "")
                except (KeyError, IndexError, AttributeError):
                    algo_id = ""
                if not algo_id:
                    algo = self.ex.find_algo_for_inst(inst_id, algo_clord_id)
                    if algo:
                        algo_id = str(algo.get("algoId", "") or "")
            else:
                self.log(f"warning {coin}: SL-only order failed; bot loop will manage SL: {sl_order.get('error')}")
        else:
            slippage = get_slippage(coin, self.cfg)
            entry_price = price * (1.0 + slippage) if direction == "LONG" else price * (1.0 - slippage)
            initial_sl = self._initial_sl(coin, entry_price, direction, atr)
            if initial_sl is None:
                return False
        position = Position(
            coin=coin, symbol=inst_id, side=direction, entry_price=entry_price, size=float(actual_size),
            sl_price=initial_sl, initial_sl_price=initial_sl,
            sl_distance_pct_at_entry=abs(entry_price - initial_sl) / entry_price,
            atr_at_entry=atr, entry_time=ams_now(), atr_current=atr, contract_size=self.cfg.get_contract_size(coin),
            tick_size=self.cfg.get_tick_size(coin), fee_rate=self.cfg.FEE_RATE,
            slippage_pct=get_slippage(coin, self.cfg), leverage=leverage, margin_mode=self.cfg.MARGIN_MODE,
            current_price=entry_price, okx_order_id=order_id, okx_algo_id=algo_id,
            okx_algo_clord_id=algo_clord_id, sl_order_attempt_ts=sl_attempt_ts,
            entry_reason="WT_BLUE" if direction == "LONG" else "WT_PURPLE",
        )
        position.update_pnl(entry_price, self.cfg)
        self.positions.append(position)
        self._last_entry_signature[coin] = f"{direction}:{analysis.get('bar_ts', '')}"
        self._last_entry_signature_ts[coin] = time.time()
        self.save_state()
        self.log(f"OPEN {direction} {coin} size={actual_size:g} @ {format_price(coin, entry_price, self.cfg)} SL={format_price(coin, initial_sl, self.cfg)} ATR={atr:.6g} lev={leverage}x")
        return True

    def _ensure_sl_order(self, position: Position, new_sl: Optional[float] = None) -> bool:
        if self.mode != "LIVE":
            return True
        target = new_sl if new_sl is not None else position.sl_price
        if target is None or target <= 0:
            return False
        created = False
        if not position.okx_algo_id:
            algo = self.ex.find_algo_for_inst(position.symbol, position.okx_algo_clord_id or "")
            if algo and algo.get("algoId"):
                position.okx_algo_id = str(algo["algoId"])
        if not position.okx_algo_id:
            if position.sl_order_attempt_ts and time.time() - position.sl_order_attempt_ts < self.cfg.SL_ORDER_RETRY_SEC:
                return False
            if not position.okx_algo_clord_id:
                position.okx_algo_clord_id = self._new_client_id("wa")
            close_side = "sell" if position.side == "LONG" else "buy"
            result = self.ex.place_sl_only_algo(
                position.symbol, close_side, position.size, target, position.margin_mode,
                position.okx_algo_clord_id,
            )
            position.sl_order_attempt_ts = time.time()
            if not result.get("ok"):
                return False
            created = True
            try:
                position.okx_algo_id = str((result["result"].get("data") or [{}])[0].get("algoId", "") or "")
            except (KeyError, IndexError, AttributeError):
                position.okx_algo_id = ""
            if not position.okx_algo_id:
                algo = self.ex.find_algo_for_inst(position.symbol, position.okx_algo_clord_id)
                if algo:
                    position.okx_algo_id = str(algo.get("algoId", "") or "")
            if not position.okx_algo_id:
                return False
        if new_sl is not None and not created:
            close_side = "sell" if position.side == "LONG" else "buy"
            result = self.ex.amend_algo(position.symbol, position.okx_algo_id, new_sl, close_side)
            if not result.get("ok"):
                error = str(result.get("error", ""))
                if "51527" in error or "51400" in error:
                    position.okx_algo_id = ""
                    position.sl_order_attempt_ts = 0.0
                return False
        return True

    def _ensure_breakeven_sl_locked(self, position: Position, price: float) -> None:
        if not self.cfg.BE_SL_ENABLED or position.be_sl_applied or position.entry_price <= 0 or position.sl_price <= 0:
            return
        target, _ = compute_breakeven_sl(position.entry_price, position.sl_price, position.side, position.coin, self.cfg)
        if target is None or not math.isfinite(target) or target <= 0 or not be_sl_triggered(price, target, position.side, position.coin, self.cfg):
            return
        new_sl, improved = compute_breakeven_sl(position.entry_price, position.sl_price, position.side, position.coin, self.cfg)
        if not improved or new_sl is None or new_sl <= 0:
            position.be_sl_applied = True
            position.be_sl_price = position.sl_price
            return
        if position.side == "LONG" and new_sl <= position.entry_price:
            return
        if position.side == "SHORT" and new_sl >= position.entry_price:
            return
        epsilon = max(0.0002, self.cfg.get_tick_size(position.coin) / max(price, 1e-9))
        if position.side == "LONG" and not new_sl < price * (1.0 - epsilon):
            position.be_sl_waiting = True
            return
        if position.side == "SHORT" and not new_sl > price * (1.0 + epsilon):
            position.be_sl_waiting = True
            return
        position.be_sl_waiting = False
        if not self._ensure_sl_order(position, new_sl):
            position.be_sl_attempts += 1
            if position.be_sl_attempts >= self.cfg.BE_SL_MAX_ATTEMPTS:
                log.warning(f"BE-SL {position.coin}: too many failed amendments")
            return
        position.sl_price = new_sl
        position.be_sl_applied = True
        position.be_sl_price = new_sl
        position.be_sl_attempts = 0
        position.sl_source = "BE_SL"
        self.log(f"BE-SL {position.coin} {position.side}: SL -> {format_price(position.coin, new_sl, self.cfg)}")
        self.save_state()

    def _update_trailing_stop_locked(self, position: Position, price: float) -> None:
        if not self.cfg.TRAILING_STOP_ENABLED or position.entry_price <= 0 or position.sl_price <= 0:
            return
        risk_fraction = position.sl_distance_pct_at_entry or abs(position.entry_price - position.initial_sl_price) / position.entry_price
        if risk_fraction <= 0:
            return
        profit_pct = (price - position.entry_price) / position.entry_price if position.side == "LONG" else (position.entry_price - price) / position.entry_price
        if profit_pct / risk_fraction < self.cfg.TRAILING_ACTIVATION_R:
            return
        current_atr = position.atr_current or position.atr_at_entry
        distance = self.cfg.TRAILING_ATR_MULT * current_atr if current_atr > 0 else risk_fraction * position.entry_price
        if distance <= 0:
            return
        if position.side == "LONG":
            position.trailing_peak_price = max(position.trailing_peak_price, price)
        else:
            position.trailing_peak_price = position.trailing_peak_price or price
            position.trailing_peak_price = min(position.trailing_peak_price, price)
        peak = position.trailing_peak_price
        floor = compute_guaranteed_floor_sl(position.entry_price, position.side, position.coin, self.cfg)
        if floor is None or floor <= 0:
            return
        tick = self.cfg.get_tick_size(position.coin)
        if position.side == "LONG":
            candidate = peak - distance
            if tick > 0:
                candidate = tick * math.ceil(candidate / tick)
            new_sl = max(floor, candidate)
            if new_sl <= position.sl_price or new_sl - position.sl_price < position.entry_price * self.cfg.TRAILING_STOP_MIN_STEP_PCT:
                return
        else:
            candidate = peak + distance
            if tick > 0:
                candidate = tick * math.floor(candidate / tick)
            new_sl = min(floor, candidate)
            if new_sl >= position.sl_price or position.sl_price - new_sl < position.entry_price * self.cfg.TRAILING_STOP_MIN_STEP_PCT:
                return
        epsilon = max(0.0002, tick / max(price, 1e-9))
        if position.side == "LONG" and not new_sl < price * (1.0 - epsilon):
            return
        if position.side == "SHORT" and not new_sl > price * (1.0 + epsilon):
            return
        if not self._ensure_sl_order(position, new_sl):
            return
        position.sl_price = new_sl
        position.trailing_sl_price = new_sl
        position.trailing_active = True
        position.sl_source = "TRAILING_SL"
        self.log(f"TRAIL {position.coin} {position.side}: SL -> {format_price(position.coin, new_sl, self.cfg)} peak={peak:.6g}")
        self.save_state()

    def _sl_hit(self, position: Position, price: float) -> bool:
        return price <= position.sl_price if position.side == "LONG" else price >= position.sl_price

    def _close_position_locked(self, position: Position, price: float, reason: str, external: bool = False) -> bool:
        if position not in self.positions or price <= 0:
            return False
        gross = compute_gross_pnl(position.coin, position.side, position.entry_price, price, position.size, self.cfg)
        entry_notional = position.entry_price * position.size * position.contract_size
        exit_notional = price * position.size * position.contract_size
        fees = entry_notional * position.fee_rate + exit_notional * (position.fee_rate + position.slippage_pct)
        realized = gross - fees
        if self.mode == "LIVE":
            if not external:
                result = self.ex.close_position_market(position.symbol, position.margin_mode)
                if not result.get("ok"):
                    positions = self.ex.fetch_positions()
                    still_open = positions is not None and any(item.get("instId") == position.symbol and safe_float(item.get("pos")) != 0 for item in positions)
                    if still_open or positions is None:
                        self.log(f"warning {position.coin}: close failed: {result.get('error')}")
                        return False
                positions = self.ex.fetch_positions()
                still_open = positions is not None and any(
                    item.get("instId") == position.symbol and safe_float(item.get("pos")) != 0 for item in positions
                )
                if positions is None or still_open:
                    self.log(f"warning {position.coin}: OKX position is not confirmed closed")
                    return False
            if position.okx_algo_id:
                self.ex.cancel_algo(position.symbol, position.okx_algo_id)
            self._refresh_balance()
        else:
            self.paper_balance += realized
        self.realized_today += realized
        self.closed_trades.append(ClosedTrade(
            coin=position.coin, side=position.side, entry_price=position.entry_price,
            exit_price=price, size=position.size, entry_time=position.entry_time,
            exit_time=ams_now(), realized_pnl=realized, fees=fees,
            exit_reason=reason, sl_source=position.sl_source,
        ))
        self.positions.remove(position)
        self._last_close_ts[position.coin] = time.time()
        self._last_exit_bar[position.coin] = self.last_tick_status.get(position.coin, {}).get("bar_ts", "")
        self.save_state()
        self.log(f"CLOSE {position.coin} {position.side} @ {format_price(position.coin, price, self.cfg)} reason={reason} pnl={realized:.4f}")
        return True

    def _manage_position(self, position: Position, price: float) -> None:
        if self._sl_hit(position, price):
            self._close_position_locked(position, price, "SL")
            return
        if self.mode == "LIVE":
            self._ensure_sl_order(position)
        self._ensure_breakeven_sl_locked(position, price)
        self._update_trailing_stop_locked(position, price)
        if self._sl_hit(position, price):
            self._close_position_locked(position, price, "SL")

    def _tick_coin(self, coin: str) -> None:
        coin = coin.upper()
        inst_id = self.ex.get_xperp_instid(coin) or self.cfg.rest_symbol(coin)
        candles = self.ex.fetch_ohlcv(inst_id, "1H", self.cfg.FETCH_LIMIT)
        if len(candles) < 60:
            self.last_tick_status[coin] = {"ok": False, "reason": "not enough 1H data"}
            return
        analysis = analyse_entry_1h(candles, coin=coin, cfg=self.cfg)
        self.last_tick_status[coin] = analysis
        if not analysis.get("ok"):
            return
        market_price = self.ex.fetch_ticker_price(inst_id) or analysis["price"]
        self._last_prices[coin] = market_price
        position = self.get_position(coin)
        if position is not None:
            position.update_pnl(market_price, self.cfg)
            current_atr = safe_float(analysis.get("atr"))
            if current_atr > 0:
                position.atr_current = current_atr
            if wavetrend_reversal_exit_side(position.side, analysis) is not None:
                self._close_position_locked(position, market_price, "WT_REVERSAL")
                return
            self._manage_position(position, market_price)
            return
        if not self.auto_trade or self._last_exit_bar.get(coin) == analysis["bar_ts"]:
            return
        if self.mode == "LIVE" and (self._live_positions_unknown or self._live_balance_unknown or coin in self._external_coins):
            return
        if self._cooldown_remaining(coin) > 0:
            return
        if analysis["wt_bull"]:
            direction = "LONG"
        elif analysis["wt_bear"]:
            direction = "SHORT"
        else:
            return
        signature = f"{direction}:{analysis['bar_ts']}"
        if self._last_entry_signature.get(coin) == signature:
            return
        self._open_position(coin, direction, market_price, analysis["atr"], analysis)

    def tick(self) -> None:
        with self._lock:
            self._tick_locked()

    def _tick_locked(self) -> None:
        self._check_daily_reset()
        if self.mode == "LIVE":
            self._refresh_balance()
            self._refresh_okx_positions()
        for coin in self.cfg.BASE_COINS:
            try:
                self._tick_coin(coin)
            except Exception as exc:
                log.error(f"tick {coin}: {type(exc).__name__}: {exc}")
        self.save_state()

    def run_forever(self) -> None:
        dashboard: Optional[DashboardServer] = None
        self.running = True
        self.paused = False
        self.log(f"Bot started in {self.mode} mode with {len(self.cfg.BASE_COINS)} coins")
        if self.cfg.DASHBOARD_ENABLED:
            try:
                dashboard = DashboardServer(self, self.cfg.DASHBOARD_HOST, self.cfg.DASHBOARD_PORT)
                dashboard.start()
            except (OSError, ValueError) as exc:
                self.log(f"Dashboard failed to start: {exc}")
        try:
            while self.running:
                if not self.paused:
                    self.tick()
                time.sleep(self.cfg.LOOP_SLEEP_SEC)
        except KeyboardInterrupt:
            self.log("Stopping bot")
        finally:
            self.running = False
            if dashboard is not None:
                dashboard.stop()
            self.save_state()

    def close_coin(self, coin: str) -> bool:
        coin = coin.upper()
        position = self.get_position(coin)
        if position is None:
            if self.mode == "LIVE" and coin in self._external_coins:
                inst_id = self.ex.get_xperp_instid(coin) or self.cfg.rest_symbol(coin)
                result = self.ex.close_position_market(inst_id, self.cfg.MARGIN_MODE)
                if result.get("ok"):
                    self._external_coins.discard(coin)
                    return True
            return False
        price = self._last_prices.get(position.coin) or self.ex.fetch_ticker_price(position.symbol) or position.current_price
        return self._close_position_locked(position, price, "MANUAL")

    def close_all(self) -> None:
        for position in list(self.positions):
            self.close_coin(position.coin)

    def manual_trade(self, coin: str, direction: str) -> bool:
        coin = coin.upper()
        direction = direction.upper()
        if direction not in ("LONG", "SHORT") or self._has_position(coin) or coin in self._external_coins:
            return False
        inst_id = self.ex.get_xperp_instid(coin) or self.cfg.rest_symbol(coin)
        price = self.ex.fetch_ticker_price(inst_id)
        candles = self.ex.fetch_ohlcv(inst_id, "1H", self.cfg.FETCH_LIMIT)
        if price is None or len(candles) < 60:
            return False
        analysis = analyse_entry_1h(candles, coin=coin, cfg=self.cfg)
        atr = safe_float(analysis.get("atr")) if analysis.get("ok") else 0.0
        if atr <= 0:
            return False
        return self._open_position(coin, direction, price, atr, {"bar_ts": f"manual:{int(time.time())}"})

    def handle_dashboard_action(self, action: Dict[str, Any]) -> Dict[str, Any]:
        name = str(action.get("action", ""))
        with self._lock:
            if name == "start":
                self.paused = False
                self.running = True
            elif name == "stop":
                self.paused = True
            elif name == "toggle_auto":
                self.auto_trade = not self.auto_trade
            elif name == "close_all":
                self.close_all()
            elif name in ("close", "long", "short", "leverage"):
                coin = str(action.get("coin", "")).upper()
                if coin not in self.cfg.BASE_COINS:
                    return {"ok": False, "error": "unknown coin"}
                if name == "close":
                    ok = self.close_coin(coin)
                elif name in ("long", "short"):
                    ok = self.manual_trade(coin, name)
                else:
                    try:
                        leverage = int(action.get("leverage", 0))
                    except (TypeError, ValueError):
                        return {"ok": False, "error": "invalid leverage"}
                    if leverage < 1 or leverage > self.cfg.MAX_LEVERAGE_HARD:
                        return {"ok": False, "error": f"leverage must be between 1 and {self.cfg.MAX_LEVERAGE_HARD}"}
                    self.cfg.set_leverage(coin, leverage)
                    if self.mode == "LIVE":
                        inst_id = self.ex.get_xperp_instid(coin) or self.cfg.rest_symbol(coin)
                        result = self.ex.set_leverage(inst_id, self.cfg.get_leverage(coin), self.cfg.MARGIN_MODE)
                        if not result.get("ok"):
                            return {"ok": False, "error": result.get("error", "leverage update failed")}
                    ok = True
                if not ok:
                    return {"ok": False, "error": f"{name} failed for {coin}"}
            else:
                return {"ok": False, "error": "unknown action"}
            self.save_state()
            return {"ok": True, "status": self.get_status()}

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "mode": self.mode, "auto_trade": self.auto_trade, "balance": self.balance,
                "equity": self.get_equity(), "positions": [serialize_position(position) for position in self.positions],
                "closed_trades": len(self.closed_trades), "realized_today": self.realized_today,
                "halted_for_day": self.halted_for_day, "last_tick": self.last_tick_status,
                "running": self.running, "paused": self.paused, "coins": self.cfg.BASE_COINS,
                "leverage": {coin: self.cfg.get_leverage(coin) for coin in self.cfg.BASE_COINS},
                "closed_trade_rows": [serialize_trade(trade) for trade in self.closed_trades[-100:]],
                "log": list(self.log_history[-100:]),
                "dashboard": {"host": self.cfg.DASHBOARD_HOST, "port": self.cfg.DASHBOARD_PORT},
            }


DASHBOARD_HTML = r"""<!doctype html>
<html lang="nl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>WaveTrend Bot</title>
<style>
body{background:#0a0a1a;color:#eee;font:14px Arial,sans-serif;margin:16px}h1{color:#00ff88;font-size:20px}h2{color:#88ddff;font-size:16px;margin-top:22px}.summary,.card,pre{background:#151525;border:1px solid #333;border-radius:6px;padding:10px}.controls{margin:12px 0}button{background:#3498db;color:white;border:0;border-radius:4px;padding:7px 11px;margin:2px;cursor:pointer}button.close{background:#7f8c8d}button.short{background:#c0392b}button.long{background:#27ae60}input{width:55px;background:#111;color:white;border:1px solid #555;padding:4px}.grid{display:flex;flex-wrap:wrap;gap:8px}.card{min-width:260px;vertical-align:top}.muted{color:#aaa}table{border-collapse:collapse;width:100%;font-size:12px}th,td{border:1px solid #333;padding:5px;text-align:left}th{background:#252545}pre{white-space:pre-wrap;max-height:260px;overflow:auto;color:#88ff88}#message{color:#ffaa88;min-height:20px}
</style>
</head>
<body>
<h1>WaveTrend-only Bot — OKX X-Perps</h1>
<div id="summary" class="summary"></div>
<div class="controls">
<button onclick="control('start')">Start</button>
<button onclick="control('stop')">Stop</button>
<button onclick="control('toggle_auto')">Toggle Auto</button>
<button class="close" onclick="control('close_all')">Close All</button>
</div>
<div id="message"></div>
<div id="coins" class="grid"></div>
<h2>Open Posities</h2><div id="positions"></div>
<h2>Gesloten Trades</h2><div id="closed"></div>
<h2>Log</h2><pre id="log"></pre>
<script>
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function control(action,coin,leverage){
  const response=await fetch('/api/control',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action,coin,leverage})});
  const result=await response.json();
  document.getElementById('message').textContent=result.ok?'':'Aktie mislukt: '+(result.error||response.status);
  refresh();
}
function table(rows,columns){
  if(!rows.length)return '<p class="muted">Geen</p>';
  return '<table><thead><tr>'+columns.map(c=>'<th>'+esc(c.label)+'</th>').join('')+'</tr></thead><tbody>'+rows.map(row=>'<tr>'+columns.map(c=>'<td>'+esc(row[c.key]??'')+'</td>').join('')+'</tr>').join('')+'</tbody></table>';
}
function render(s){
  const state=s.paused?'PAUZE':(s.running?'RUNNING':'STOPPED');
  document.getElementById('summary').innerHTML='<b>'+esc(s.mode)+' | '+esc(state)+'</b> | Balance: $'+esc(Number(s.balance).toFixed(2))+' | Equity: $'+esc(Number(s.equity).toFixed(2))+' | Open: '+esc(s.positions.length)+'/'+esc(s.coins.length)+' | Auto: '+(s.auto_trade?'AAN':'UIT')+' | Dag PnL: $'+esc(Number(s.realized_today).toFixed(2));
  document.getElementById('coins').innerHTML=s.coins.map(coin=>{
    const t=s.last_tick[coin]||{};
    const color=t.wt_bull?'BLAUW':(t.wt_bear?'PAARS':'—');
    const signal=t.long_entry?'LONG':(t.short_entry?'SHORT':'—');
    const position=s.positions.find(p=>p.coin===coin);
    const side=position?position.side:'FLAT';
    return '<div class="card"><b style="color:#00ff88">'+esc(coin)+'</b> | '+esc(side)+'<br><span class="muted">Prijs: '+esc(t.price??'—')+' | WT: '+esc(color)+' | Signaal: '+esc(signal)+'</span><br><span class="muted">'+esc(t.reason||'')+'</span><br>Hefboom: <input type="number" min="1" max="10" value="'+esc(s.leverage[coin])+'" onchange="control(\'leverage\',\''+esc(coin)+'\',this.value)"><br><button class="long" onclick="control(\'long\',\''+esc(coin)+'\')">Long</button><button class="short" onclick="control(\'short\',\''+esc(coin)+'\')">Short</button><button class="close" onclick="control(\'close\',\''+esc(coin)+'\')">Close</button></div>';
  }).join('');
  const positions=s.positions.map(p=>({...p,entry:p.entry_price,current:p.current_price,sl:p.sl_price,source:p.sl_source,pnl:p.net_unrealized_pnl}));
  document.getElementById('positions').innerHTML=table(positions,[{key:'coin',label:'Coin'},{key:'side',label:'Side'},{key:'entry',label:'Entry'},{key:'current',label:'Current'},{key:'size',label:'Size'},{key:'sl',label:'SL'},{key:'source',label:'SL-bron'},{key:'pnl',label:'Netto-PnL'},{key:'be_sl_applied',label:'BE-SL'},{key:'trailing_active',label:'Trailing'}]);
  document.getElementById('closed').innerHTML=table(s.closed_trade_rows,[{key:'coin',label:'Coin'},{key:'side',label:'Side'},{key:'entry_price',label:'Entry'},{key:'exit_price',label:'Exit'},{key:'realized_pnl',label:'PnL'},{key:'fees',label:'Fees'},{key:'exit_reason',label:'Reden'},{key:'sl_source',label:'SL-bron'}]);
  document.getElementById('log').textContent=(s.log||[]).join('\n');
}
async function refresh(){
  try{const response=await fetch('/api/status',{cache:'no-store'});render(await response.json());}catch(error){document.getElementById('message').textContent='Dashboard niet bereikbaar: '+error;}
}
refresh();setInterval(refresh,__DASHBOARD_REFRESH_MS__);
</script>
</body>
</html>
"""


class DashboardHandler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: Any, content_type: str) -> None:
        payload = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/":
            page = DASHBOARD_HTML.replace("__DASHBOARD_REFRESH_MS__", str(self.server.bot.cfg.DASHBOARD_REFRESH_MS))
            self._send(200, page, "text/html; charset=utf-8")
        elif path == "/api/status":
            self._send(200, json.dumps(self.server.bot.get_status(), default=str), "application/json; charset=utf-8")
        else:
            self._send(404, "not found", "text/plain; charset=utf-8")

    def do_POST(self) -> None:
        if urlparse(self.path).path != "/api/control":
            self._send(404, "not found", "text/plain; charset=utf-8")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 16384:
                raise ValueError("invalid request size")
            action = json.loads(self.rfile.read(length))
            if not isinstance(action, dict):
                raise ValueError("object expected")
            result = self.server.bot.handle_dashboard_action(action)
            self._send(200 if result.get("ok") else 400, json.dumps(result, default=str), "application/json; charset=utf-8")
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self._send(400, json.dumps({"ok": False, "error": str(exc)}), "application/json; charset=utf-8")
        except Exception as exc:
            log.exception("dashboard request failed")
            self._send(500, json.dumps({"ok": False, "error": str(exc)}), "application/json; charset=utf-8")

    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug("dashboard: " + fmt, *args)


class DashboardServer:
    def __init__(self, bot: TradingBot, host: str = "127.0.0.1", port: int = 8071):
        if host != "localhost":
            try:
                address = ipaddress.ip_address(host)
            except ValueError as exc:
                raise ValueError("dashboard host must be a loopback address") from exc
            if address.version != 4 or not address.is_loopback:
                raise ValueError("dashboard host must be a loopback address")
        self.bot = bot
        self.httpd = ThreadingHTTPServer((host, port), DashboardHandler)
        self.httpd.bot = bot
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="wavetrend-dashboard", daemon=True)
        self._started = False

    def start(self) -> None:
        self.thread.start()
        self._started = True
        log.info(f"Dashboard running on http://{self.httpd.server_address[0]}:{self.port}")

    def stop(self) -> None:
        if self._started:
            self.httpd.shutdown()
            self.thread.join(timeout=5)
            self._started = False
        self.httpd.server_close()


def save_state(bot: TradingBot) -> None:
    bot.save_state()


def load_state() -> Optional[Dict[str, Any]]:
    if not os.path.exists(CONFIG.STATE_FILE):
        return None
    with open(CONFIG.STATE_FILE, "r", encoding="utf-8") as handle:
        return json.load(handle)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="WaveTrend-only OKX bot")
    parser.add_argument("--once", action="store_true", help="run one tick and exit")
    args = parser.parse_args(argv)
    cfg = Config()
    if cfg.TRADING_MODE == "LIVE" and not live_mode_permitted(cfg):
        log.error("LIVE requested but ALLOW_LIVE or API credentials are invalid; using PAPER")
        cfg.TRADING_MODE = "PAPER"
    bot = TradingBot(cfg)
    if args.once:
        bot.tick()
        print(json.dumps(bot.get_status(), indent=2, default=str))
    else:
        bot.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
