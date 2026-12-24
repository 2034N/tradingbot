# ============================================================
# KRAKEN FLUID5D_HTF BOT v1.0
# Fluid5d_HTF v200 strategy port on Kraken futures.
# Dashboard, paper/live modes and order management retained
# from the STDFN41 Kraken bot.
#
# ENTRY (1H, evaluated on the last CLOSED bar):
#   LONG : UT Bot BUY cross + WaveTrend bullish (wt1>wt2)
#          + 4H EMA50 rising + bullish signal candle
#          + fresh SMC demand zone (touched or near)
#   SHORT: UT Bot SELL cross + WaveTrend bearish (wt1<wt2)
#          + 4H EMA50 falling + bearish signal candle
#          + fresh SMC supply zone (touched or near)
# SL  : chain 1) SMC zone (demand.bottom / supply.top +/- 1 tick)
#         2) pullback extreme  3) swing SL
#       min risk = 0.3 x ATR(14), max risk = 25% of price
# TP  : entry +/- RISK_REWARD (1.5) x risk
#       TP1 distance must be >= 1.5x round-trip costs
# PARTIAL TPs (reduce-only, placed at entry):
#   50% @ 50% of entry->TP path | 25% @ 75% | 25% @ TP
# ============================================================

import os, sys, time, threading, json, sqlite3, signal, atexit
import numpy as np
import pandas as pd
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple, Any
from pathlib import Path
import logging, logging.handlers
import warnings
warnings.filterwarnings('ignore')

import pytz
import krakenex
import requests
import websocket
import ssl

import dash
from dash import dcc, html, Input, Output, State, MATCH
from dash.dash_table import DataTable
from dash.exceptions import PreventUpdate

from dotenv import load_dotenv
load_dotenv()

# ============================================================
# LOGGING
# ============================================================
def setup_logging():
    log_dir = Path("logs"); log_dir.mkdir(exist_ok=True)
    logger = logging.getLogger('kraken_fluid5d')
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
    ch = logging.StreamHandler(); ch.setLevel(logging.INFO); ch.setFormatter(fmt)
    fh = logging.handlers.RotatingFileHandler(log_dir/'bot.log', maxBytes=10*1024*1024, backupCount=10)
    fh.setLevel(logging.DEBUG); fh.setFormatter(fmt)
    eh = logging.handlers.RotatingFileHandler(log_dir/'errors.log', maxBytes=5*1024*1024, backupCount=5)
    eh.setLevel(logging.ERROR); eh.setFormatter(fmt)
    logger.addHandler(ch); logger.addHandler(fh); logger.addHandler(eh)
    return logger
logger = setup_logging()

# ============================================================
# CONFIG (Kraken + Fluid5d_HTF v200 strategy)
# ============================================================
class Config:
    TZ = pytz.timezone("Europe/Amsterdam")
    UTC = pytz.UTC
    QUOTE_ASSET = "USD"

    BASE_COINS = ["ETH", "AAVE", "LINK", "SOL", "ADA", "AVAX", "XRP", "APE"]

    CANONICAL_PAIRS = {
        "ETH": "XETHZUSD", "AAVE": "AAVEUSD", "LINK": "LINKUSD",
        "SOL": "SOLUSD", "ADA": "ADAUSD", "AVAX": "AVAXUSD",
        "XRP": "XXRPZUSD", "APE": "APEUSD",
    }
    PAIR_VARIANTS = {
        "ETH": ["XETHZUSD", "ETHUSD"], "AAVE": ["AAVEUSD"], "LINK": ["LINKUSD"],
        "SOL": ["SOLUSD"], "ADA": ["ADAUSD"], "AVAX": ["AVAXUSD"],
        "XRP": ["XXRPZUSD", "XRPUSD"], "APE": ["APEUSD"],
    }
    WEBSOCKET_PAIRS = {
        "ETH": "XETH/ZUSD", "AAVE": "AAVE/USD", "LINK": "LINK/USD",
        "SOL": "SOL/USD", "ADA": "ADA/USD", "AVAX": "AVAX/USD",
        "XRP": "XXRP/ZUSD", "APE": "APE/USD",
    }
    WEBSOCKET_TO_COIN = {v: k for k, v in WEBSOCKET_PAIRS.items()}

    TIMEFRAME_1H = 60
    TIMEFRAME_4H = 240

    # --- Fluid5d_HTF v200 strategy parameters ---
    UTBOT_KEY_VALUE = 2.0
    UTBOT_ATR_PERIOD = 1
    UTBOT_SIGNAL_LOOKBACK = 14

    WT_CHANNEL_LEN = 10
    WT_AVG_LEN = 21
    WT_OB_LEVEL = 60.0
    WT_OS_LEVEL = -60.0

    HTF_EMA_PERIOD = 50
    HTF_TREND_TF = "4H"

    SMC_SWING_LEN = 6
    SMC_HIST_KEEP = 20
    SMC_BOX_WIDTH = 10.0
    SMC_ATR_LEN = 50
    SMC_OVERLAP_ATR_MULT = 1.0
    SMC_RETEST_BUFFER_PCT = 0.008
    SMC_SIGNAL_ENABLED = True

    ENTRY_SIGNAL_CLOSED_BAR = True       # evaluate on last closed 1H bar
    SETUP_MAX_AGE_BARS = 12
    ENTRY_BAR_MIN = 0
    ENTRY_BAR_MAX = 10
    SWING_SL_LOOKBACK = 5

    ZONE_SL_BUFFER_TICKS = 1
    SL_ZONE_ATR_MIN_MULT = 0.3
    SL_ABS_MAX_DISTANCE_PCT = 0.25
    RISK_REWARD = 1.5
    TP1_MIN_ROUNDTRIP_MULT = 1.5

    # Partial TPs (fractions of original size / levels of entry->TP path)
    PARTIAL_TP_ENABLED = True
    PARTIAL_TP_FRACTION_1 = 0.50
    PARTIAL_TP_FRACTION_2 = 0.25
    PARTIAL_TP_LEVEL_1 = 0.50
    PARTIAL_TP_LEVEL_2 = 0.75

    # --- risk ---
    RISK_PER_TRADE_PCT = 0.01
    RISK_PER_TRADE_PCT_PER_COIN = {"AVAX": 0.03}
    MAX_OPEN_POSITIONS = 3
    DAILY_STOP_LOSS = 0.03
    DEFAULT_LEVERAGE = 2
    MAX_LEVERAGE_HARD = 10
    MIN_TRADE_SIZE_USD = 5.0
    COOLDOWN_SEC = 300

    FEE_RATE = 0.0026
    MIN_NET_PROFIT_PCT = 0.0005
    PROFIT_MARGIN_PCT = 0.002

    TICK_SIZES = {
        "ETH": 0.01, "AAVE": 0.01, "APE": 0.001, "SOL": 0.01,
        "ADA": 0.0001, "AVAX": 0.01, "XRP": 0.0001, "LINK": 0.01,
    }
    PRICE_DECIMALS = {
        "ETH": 2, "AAVE": 2, "APE": 3, "SOL": 2,
        "ADA": 4, "AVAX": 2, "XRP": 4, "LINK": 2,
    }
    SLIPPAGE_MAP = {
        "ETH": 0.0010, "AAVE": 0.0025, "APE": 0.0035, "SOL": 0.0020,
        "ADA": 0.0025, "AVAX": 0.0020, "XRP": 0.0025, "LINK": 0.0020,
    }

    def get_risk_pct(self, coin: str) -> float:
        return float(self.RISK_PER_TRADE_PCT_PER_COIN.get(
            coin.upper(), self.RISK_PER_TRADE_PCT))

    def get_tick_size(self, coin: str) -> float:
        return self.TICK_SIZES.get(coin.upper(), 0.01)

    def price_decimals(self, coin: str) -> int:
        return self.PRICE_DECIMALS.get(coin.upper(), 2)

    def get_slippage(self, coin: str) -> float:
        return self.SLIPPAGE_MAP.get(coin.upper(), 0.001)

    def get_roundtrip_cost_pct(self, coin: str) -> float:
        return 2 * self.FEE_RATE + 2 * self.get_slippage(coin)

    def get_min_tp_distance_pct(self, coin: str) -> float:
        return (self.get_roundtrip_cost_pct(coin)
                + self.MIN_NET_PROFIT_PCT + self.PROFIT_MARGIN_PCT)

    def partial_tp_summary(self):
        rest = max(0.0, 1.0 - self.PARTIAL_TP_FRACTION_1 - self.PARTIAL_TP_FRACTION_2)
        return (f"{self.PARTIAL_TP_FRACTION_1*100:.0f}% @ {self.PARTIAL_TP_LEVEL_1*100:.0f}% | "
                f"{self.PARTIAL_TP_FRACTION_2*100:.0f}% @ {self.PARTIAL_TP_LEVEL_2*100:.0f}% | "
                f"{rest*100:.0f}% @ TP")

config = Config()
os.makedirs("models", exist_ok=True)

# ============================================================
# HELPERS
# ============================================================
def get_now_aware() -> datetime: return datetime.now(config.TZ)
def get_now_utc()   -> datetime: return datetime.now(config.UTC)

_shutdown_requested = False
_shutdown_lock = threading.Lock()
def is_shutdown_requested() -> bool:
    with _shutdown_lock: return _shutdown_requested
def request_shutdown():
    global _shutdown_requested
    with _shutdown_lock: _shutdown_requested = True
    logger.info("Shutdown requested")

def safe_float(x, default=0.0):
    try:
        if x is None: return default
        v = float(x)
        if np.isnan(v) or np.isinf(v): return default
        return v
    except Exception: return default

def compute_partial_tp_prices(entry, tp, side, level1, level2):
    """Returns (tp1_price, tp2_price, tp3_price=TP)."""
    if entry is None or tp is None: return None, None, None
    try: entry = float(entry); tp = float(tp)
    except Exception: return None, None, None
    if entry <= 0 or tp <= 0 or side not in ("LONG", "SHORT"): return None, None, None
    if side == "LONG":
        dist = tp - entry
        if dist <= 0: return None, None, None
        return entry + dist*level1, entry + dist*level2, tp
    else:
        dist = entry - tp
        if dist <= 0: return None, None, None
        return entry - dist*level1, entry - dist*level2, tp

def round_to_tick(price, tick_size):
    if tick_size <= 0: return price
    return round(price / tick_size) * tick_size

def quantize_price(coin, price):
    return round_to_tick(price, config.get_tick_size(coin))

# ============================================================
# INDICATORS (Fluid5d_HTF v200)
# ============================================================
def ema(close, period):
    return close.ewm(span=period, adjust=False).mean()

def atr_wilder(high, low, close, period=14):
    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high-prev_close).abs(), (low-prev_close).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1/period, adjust=False).mean()

def utbot_compute(df, key_value=None, atr_period=None):
    """UT Bot Alerts (QuantNomad port) - ATR trailing stop + signals.

    Strategie: Key Value = 2, ATR Period = 1.
    Retourneert (stop_series, buy_series, sell_series, pos_series).
    """
    kv = float(key_value if key_value is not None else config.UTBOT_KEY_VALUE)
    ap = int(atr_period or config.UTBOT_ATR_PERIOD)
    close = df["close"].astype(float)
    c = close.values
    atr = atr_wilder(df["high"], df["low"], df["close"], ap).values
    n = len(c)
    stop = np.full(n, np.nan)
    pos = np.zeros(n)
    buy = np.zeros(n, dtype=bool)
    sell = np.zeros(n, dtype=bool)
    for i in range(1, n):
        if not np.isfinite(c[i]) or not np.isfinite(c[i - 1]):
            continue
        if np.isnan(atr[i]) or not np.isfinite(atr[i]) or atr[i] <= 0:
            continue
        nloss = kv * atr[i]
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
    return (pd.Series(stop, index=idx), pd.Series(buy, index=idx),
            pd.Series(sell, index=idx), pd.Series(pos, index=idx))

def wavetrend_compute(df, channel_len=None, avg_len=None):
    """Enhanced Wave Trend Oscillator (Eli Cobra).

    Signaallijn BLAUW (bullish) zolang wt1 boven wt2 loopt en
    PAARS (bearish) zolang wt1 onder wt2 loopt.
    Retourneert (wt1, wt2, ob_series, os_series).
    """
    n1 = int(channel_len or config.WT_CHANNEL_LEN)
    n2 = int(avg_len or config.WT_AVG_LEN)
    hlc3 = (df["high"].astype(float) + df["low"].astype(float)
            + df["close"].astype(float)) / 3.0
    esa = ema(hlc3, n1)
    d = ema((hlc3 - esa).abs(), n1)
    ci = (hlc3 - esa) / (0.015 * d).replace(0.0, np.nan)
    wt1 = ema(ci, n2)
    wt2 = wt1.rolling(4).mean()
    ob = wt1 > config.WT_OB_LEVEL
    os_ = wt1 < config.WT_OS_LEVEL
    return wt1, wt2, ob, os_

class SMCLiteZone:
    """Een zone uit FluidTrades - SMC Lite (Pmgjiv).

    side 'bull' = DEMAND / 'bear' = SUPPLY. Bevat top, bottom, poi,
    bar_from_end, created_idx, pivot_idx en violated (BOS-break).
    """
    def __init__(self, side, top, bottom, poi, bar_from_end, created_idx,
                 pivot_idx, volume=0.0, violated=False):
        self.side = side
        self.kind = "DEMAND" if side == "bull" else "SUPPLY"
        self.top = float(top)
        self.bottom = float(bottom)
        self.poi = float(poi)
        self.buy_pct = 50.0
        self.sell_pct = 50.0
        self.volume = float(volume)
        self.bar_from_end = int(bar_from_end)
        self.created_idx = int(created_idx)
        self.pivot_idx = int(pivot_idx)
        self.violated = bool(violated)
        self.fresh = not self.violated

    def __repr__(self):
        return f"SMCLiteZone({self.kind} {self.bottom:.4f}-{self.top:.4f} violated={self.violated})"

def smc_lite_zones_compute(df, swing_len=None, hist_keep=None, box_width=None,
                           atr_len=None, overlap_mult=None, coin=None):
    """FluidTrades - SMC Lite supply/demand zones (1:1 port).

    - PIVOT: swing high/low bevestigd na swing_len bars aan elke kant;
      bij gelijke confirmatie-bar gaat de high-pivot voor de low-pivot.
    - GEOMETRIE: supply top = pivot-high, bottom = top - ATR*box_width/10;
      demand bottom = pivot-low, top = bottom + ATR*box_width/10.
      ATR op de bar voor de confirmatie-bar.
    - OVERLAP-FILTER: nieuwe zone geweigerd als POI binnen
      overlap_mult x ATR van een LEVENDE zone (zelfde kant) ligt.
    - BREAK (BOS): zone sterft alleen op body-close door de zone.
    Retourneert lijst (nieuwste eerst) van SMCLiteZone.
    """
    swing_len = max(2, int(swing_len or config.SMC_SWING_LEN))
    hist_keep = max(2, int(hist_keep or config.SMC_HIST_KEEP))
    box_width = max(1.0, float(box_width if box_width is not None else config.SMC_BOX_WIDTH))
    atr_len = max(5, int(atr_len or config.SMC_ATR_LEN))
    overlap_mult = max(0.0, float(overlap_mult if overlap_mult is not None else config.SMC_OVERLAP_ATR_MULT))

    h = df["high"].astype(float).values
    l = df["low"].astype(float).values
    c = df["close"].astype(float).values
    v = (df["volume"].astype(float).values
         if "volume" in df.columns else np.ones(len(c)))
    n = len(c)

    warmup = atr_len + 2 * swing_len + 3
    if n <= warmup + 2:
        return []

    atr = atr_wilder(df["high"], df["low"], df["close"], atr_len).values

    # ---- 1) pivots bevestigen (chronologisch op confirmatie-bar) ----
    pivots = []
    for p in range(swing_len, n - swing_len):
        confirm = p + swing_len
        if confirm <= warmup:
            continue
        w_high = h[p - swing_len: p + swing_len + 1]
        w_low = l[p - swing_len: p + swing_len + 1]
        if not np.isfinite(w_high).all() or not np.isfinite(w_low).all():
            continue
        if h[p] >= w_high.max():
            pivots.append((confirm, p, 1, float(h[p])))
        elif l[p] <= w_low.min():
            pivots.append((confirm, p, -1, float(l[p])))

    # ---- 2) zones bouwen + BOS-kills in dezelfde chronologische pass ----
    supply: List[Dict[str, Any]] = []
    demand: List[Dict[str, Any]] = []

    def _kill_pass(zones, upto_bar):
        killed = 0
        for z in zones:
            if not z["on"]:
                continue
            start = max(z["x1"] + 1, z["checked"] + 1)
            if start > upto_bar:
                continue
            seg = c[start: upto_bar + 1]
            if len(seg) == 0:
                continue
            if z["side"] == "bear":
                hit = np.nonzero(seg >= z["top"])[0]
            else:
                hit = np.nonzero(seg <= z["bottom"])[0]
            if len(hit) > 0:
                z["on"] = False
                z["died_bar"] = start + int(hit[0])
                killed += 1
            else:
                z["checked"] = upto_bar
        return killed

    for confirm, p, ptype, price in pivots:
        _kill_pass(supply, confirm - 1)
        _kill_pass(demand, confirm - 1)

        a_prev = float(atr[confirm - 1]) if confirm - 1 < len(atr) else 0.0
        if not np.isfinite(a_prev) or a_prev <= 0.0:
            continue
        atr_buf = a_prev * box_width / 10.0
        atr_thr = a_prev * overlap_mult

        if ptype == 1:
            top = price
            bottom = top - atr_buf
            mid = (top + bottom) / 2.0
            ok = all(abs(mid - z["poi"]) > atr_thr for z in supply if z["on"])
            if not ok:
                continue
            if len(supply) >= hist_keep:
                supply.pop(0)
            supply.append({"side": "bear", "top": top, "bottom": bottom,
                           "poi": mid, "x1": p, "on": True,
                           "checked": confirm - 1, "died_bar": None})
        else:
            bottom = price
            top = bottom + atr_buf
            mid = (top + bottom) / 2.0
            ok = all(abs(mid - z["poi"]) > atr_thr for z in demand if z["on"])
            if not ok:
                continue
            if len(demand) >= hist_keep:
                demand.pop(0)
            demand.append({"side": "bull", "top": top, "bottom": bottom,
                           "poi": mid, "x1": p, "on": True,
                           "checked": confirm - 1, "died_bar": None})

    _kill_pass(supply, n - 1)
    _kill_pass(demand, n - 1)

    zones = []
    for z in supply + demand:
        zones.append(SMCLiteZone(
            side=z["side"], top=z["top"], bottom=z["bottom"], poi=z["poi"],
            bar_from_end=int(n - 1 - z["x1"]), created_idx=int(z["x1"]),
            pivot_idx=int(z["x1"]),
            volume=float(v[z["x1"]]) if np.isfinite(v[z["x1"]]) else 0.0,
            violated=(not z["on"])))

    zones.sort(key=lambda z: z.bar_from_end)
    return zones

def swing_sl_level(df, direction, swing_len=5, max_bars=60):
    """Meest recente bevestigde swing low (LONG) / swing high (SHORT)."""
    n = len(df)
    if n < swing_len * 2 + 2:
        return None, None
    highs = df["high"].values.astype(float)
    lows = df["low"].values.astype(float)
    start = max(swing_len, n - 1 - int(max_bars))
    if direction == "LONG":
        for i in range(n - 1 - swing_len, start - 1, -1):
            w = lows[i - swing_len: i + swing_len + 1]
            if lows[i] < w.min():
                return float(lows[i]), (n - 1 - i)
        return float(np.min(lows[-swing_len * 2:])), None
    else:
        for i in range(n - 1 - swing_len, start - 1, -1):
            w = highs[i - swing_len: i + swing_len + 1]
            if highs[i] > w.max():
                return float(highs[i]), (n - 1 - i)
        return float(np.max(highs[-swing_len * 2:])), None

def htf_ema50_direction(df_4h, period=50):
    """4H EMA50 trendfilter: richting van de EMA op de laatste gesloten 4H-bar."""
    result = {
        "available": False, "direction": 0, "ema50": None, "ema50_prev": None,
        "price": None, "timestamp": None, "reason": "4H data missing",
    }
    if df_4h is None:
        return result
    try:
        period = max(2, int(period))
        eval_offset = 2 if config.ENTRY_SIGNAL_CLOSED_BAR else 1
        if len(df_4h) < period + eval_offset:
            result["reason"] = "te weinig 4H bars voor EMA50"
            return result
        close = df_4h["close"].astype(float)
        ema_series = ema(close, period)
        current = float(ema_series.iloc[-eval_offset])
        previous = float(ema_series.iloc[-eval_offset - 1])
        price = float(close.iloc[-eval_offset])
        if not all(np.isfinite(v) for v in (current, previous, price)):
            result["reason"] = "ongeldige 4H EMA50-waarden"
            return result
        direction = 1 if current > previous else (-1 if current < previous else 0)
        result.update({
            "available": True, "direction": direction,
            "ema50": current, "ema50_prev": previous, "price": price,
            "timestamp": str(df_4h.index[-eval_offset]),
            "reason": "ok" if direction else "neutral",
        })
    except Exception as exc:
        result["reason"] = f"4H EMA50 fout: {exc}"
    return result

_ANALYSIS_IND_CACHE: Dict[tuple, tuple] = {}
_ANALYSIS_IND_CACHE_MAX = 32

def _cached_core_indicators(coin, df):
    try:
        key = (coin, str(df.index[-1]), len(df))
    except Exception:
        key = (coin, len(df))
    hit = _ANALYSIS_IND_CACHE.get(key)
    if hit is not None:
        return hit
    utbot_stop, utbot_buy, utbot_sell, utbot_pos = utbot_compute(df)
    wt1, wt2, wt_ob, wt_os = wavetrend_compute(df)
    zones = smc_lite_zones_compute(df, coin=coin)
    res = (utbot_stop, utbot_buy, utbot_sell, utbot_pos, wt1, wt2, wt_ob, wt_os, zones)
    if len(_ANALYSIS_IND_CACHE) >= _ANALYSIS_IND_CACHE_MAX:
        try:
            _ANALYSIS_IND_CACHE.pop(next(iter(_ANALYSIS_IND_CACHE)))
        except Exception:
            _ANALYSIS_IND_CACHE.clear()
    _ANALYSIS_IND_CACHE[key] = res
    return res

# ============================================================
# ANALYSIS (Fluid5d_HTF v200 analyse_entry_1h, beide richtingen)
# ============================================================
def analyse_entry_1h(df, coin=None, df_4h=None):
    if df is None or len(df) < 60:
        return {"ok": False}
    coin = (coin or "ETH").upper()
    htf_trend = htf_ema50_direction(df_4h, config.HTF_EMA_PERIOD)
    htf_long_ok = bool(htf_trend.get("available") and htf_trend.get("direction") > 0)
    htf_short_ok = bool(htf_trend.get("available") and htf_trend.get("direction") < 0)

    try:
        # Evaluatie op de laatste GESLOTEN bar (iloc[-2]) bij
        # ENTRY_SIGNAL_CLOSED_BAR=True (repaint-fix).
        closed_shift = 1 if config.ENTRY_SIGNAL_CLOSED_BAR else 0
        eval_bar = 1 + closed_shift   # 1 = laatste bar, 2 = laatste gesloten bar
        price = float(df["close"].iloc[-eval_bar])

        (utbot_stop_s, utbot_buy_s, utbot_sell_s, utbot_pos_s,
         wt1, wt2, wt_ob, wt_os, zones) = _cached_core_indicators(coin, df)

        stop_now = safe_float(utbot_stop_s.iloc[-eval_bar])
        wt1_now = safe_float(wt1.iloc[-eval_bar])
        wt2_now = safe_float(wt2.iloc[-eval_bar])

        # WaveTrend-signaalfilter: BLAUW (bullish) als wt1 > wt2,
        # PAARS (bearish) als wt1 < wt2.
        wt_bull = bool(wt1_now > wt2_now)
        wt_bear = bool(wt1_now < wt2_now)
        wt_long_ok = wt_bull
        wt_short_ok = wt_bear

        # ---- Fris UT Bot-signaal zoeken (alleen gesloten bars) ----
        sig_lb = max(2, config.UTBOT_SIGNAL_LOOKBACK)
        utbot_signal_bar_long = None    # bars vanaf het einde (>= eval_bar)
        utbot_signal_bar_short = None
        for i in range(eval_bar, eval_bar + sig_lb):
            if len(utbot_buy_s) <= i or len(utbot_sell_s) <= i:
                break
            if utbot_signal_bar_long is None and bool(utbot_buy_s.iloc[-i]):
                utbot_signal_bar_long = i
            if utbot_signal_bar_short is None and bool(utbot_sell_s.iloc[-i]):
                utbot_signal_bar_short = i
            if utbot_signal_bar_long is not None and utbot_signal_bar_short is not None:
                break

        def _candle_bullish(bar_from_end):
            try:
                o = float(df["open"].iloc[-int(bar_from_end)])
                c = float(df["close"].iloc[-int(bar_from_end)])
                return c > o
            except Exception:
                return False

        def _candle_bearish(bar_from_end):
            try:
                o = float(df["open"].iloc[-int(bar_from_end)])
                c = float(df["close"].iloc[-int(bar_from_end)])
                return c < o
            except Exception:
                return False

        swing_sl_long, swing_age_long = swing_sl_level(df, "LONG", config.SWING_SL_LOOKBACK)
        swing_sl_short, swing_age_short = swing_sl_level(df, "SHORT", config.SWING_SL_LOOKBACK)

        def smc_zone_qualifies(zone, side, sig_bar):
            """Geldige SMC Lite-zone voor een setup: frisse zone van het
            juiste type, gevormd voor het UT Bot-signaal, en door de koers
            aangeraakt of genaderd."""
            if zone is None or zone.violated:
                return False
            if zone.side != side:
                return False
            z_bar = int(zone.bar_from_end)
            if z_bar < sig_bar - 1:
                return False
            lo_idx = max(0, len(df) - max(z_bar, sig_bar) - 1)
            lows_seg = df["low"].iloc[lo_idx: len(df) - sig_bar + 1].values.astype(float)
            highs_seg = df["high"].iloc[lo_idx: len(df) - sig_bar + 1].values.astype(float)
            buf = max(0.0, config.SMC_RETEST_BUFFER_PCT)
            if side == "bull":
                touched = len(lows_seg) > 0 and float(np.min(lows_seg)) <= zone.top * (1.0 + buf)
                near = len(lows_seg) > 0 and float(np.min(lows_seg)) <= zone.top * (1.0 + buf * 5.0)
            else:
                touched = len(highs_seg) > 0 and float(np.max(highs_seg)) >= zone.bottom * (1.0 - buf)
                near = len(highs_seg) > 0 and float(np.max(highs_seg)) >= zone.bottom * (1.0 - buf * 5.0)
            return bool(touched or (config.SMC_SIGNAL_ENABLED and near))

        def _zone_sl_for(zone, side, ref_price, tick_size):
            """PRIMAIRE SL uit de SMC zone:
            LONG : demand_zone.bottom - ZONE_SL_BUFFER_TICKS*tick
            SHORT: supply_zone.top    + ZONE_SL_BUFFER_TICKS*tick
            """
            if zone is None:
                return None, None
            buf = max(0, config.ZONE_SL_BUFFER_TICKS) * max(0.0, float(tick_size or 0.0))
            if side == "bull":
                sl = float(zone.bottom) - buf
                if not (sl > 0.0 and sl < ref_price):
                    return None, "ZONE_SL_INVALID"
                source = "SMC_DEMAND_ZONE"
            else:
                sl = float(zone.top) + buf
                if not (sl > 0.0 and sl > ref_price):
                    return None, "ZONE_SL_INVALID"
                source = "SMC_SUPPLY_ZONE"
            return float(sl), source

        def _resolve_sl_chain(zone, side, ref_price, atr_now, tick_size,
                              pullback_extreme, swing_level):
            """Fallback-keten: 1) SMC-zone-SL, 2) pullback-extreme,
            3) swing-SL. Min-afstandsregel (SL nooit dichter dan
            SL_ZONE_ATR_MIN_MULT x ATR) wordt voor ALLE bronnen
            afgedwongen."""
            min_risk = max(0.0, config.SL_ZONE_ATR_MIN_MULT) * max(0.0, float(atr_now or 0.0))

            def _apply_min_risk(sl, src):
                if sl is None:
                    return None, src
                if abs(ref_price - sl) < min_risk:
                    sl = ref_price - min_risk if side == "bull" else ref_price + min_risk
                return float(sl), src

            sl, src = _zone_sl_for(zone, side, ref_price, tick_size)
            if sl is not None and src != "ZONE_SL_INVALID":
                return _apply_min_risk(sl, src)
            if pullback_extreme is not None and pullback_extreme > 0:
                if side == "bull" and pullback_extreme < ref_price:
                    return _apply_min_risk(float(pullback_extreme), "PULLBACK_SWING")
                if side == "bear" and pullback_extreme > ref_price:
                    return _apply_min_risk(float(pullback_extreme), "PULLBACK_SWING")
            if swing_level is not None and swing_level > 0:
                if side == "bull" and swing_level < ref_price:
                    return _apply_min_risk(float(swing_level), "PULLBACK_SWING")
                if side == "bear" and swing_level > ref_price:
                    return _apply_min_risk(float(swing_level), "PULLBACK_SWING")
            return None, None

        def _pullback_extreme(zone, side, sig_bar):
            """Laagste low (LONG) / hoogste high (SHORT) van de pullback."""
            z_bar = int(zone.bar_from_end) if zone else sig_bar
            start_idx = max(0, len(df) - max(z_bar, sig_bar) - 1)
            end_idx = len(df) - sig_bar + 1
            if side == "bull":
                seg = df["low"].iloc[start_idx:end_idx].values.astype(float)
                return float(np.min(seg)) if len(seg) else None
            seg = df["high"].iloc[start_idx:end_idx].values.astype(float)
            return float(np.max(seg)) if len(seg) else None

        atr_now = safe_float(atr_wilder(df["high"], df["low"], df["close"], 14).iloc[-1])
        tick_size = config.get_tick_size(coin)

        # ================= LONG setup =================
        long_cond_ok = False
        long_tp_ref = None
        long_fictive_sl_ref = None
        long_entry_ref = None
        long_setup_consumed = False
        long_tp_reached = False
        long_zone_used = None
        long_sl_source = None

        if utbot_signal_bar_long is not None and wt_long_ok and htf_long_ok:
            sig_bar = utbot_signal_bar_long
            if (sig_bar - eval_bar) > config.SETUP_MAX_AGE_BARS:
                sig_bar = 10 ** 9          # setup verlopen
            elif not _candle_bullish(sig_bar):
                sig_bar = 10 ** 9          # alleen entry op bullish candle
            for z in zones:
                if smc_zone_qualifies(z, "bull", sig_bar):
                    long_zone_used = z
                    break
            if long_zone_used is not None:
                long_pullback_low = _pullback_extreme(long_zone_used, "bull", sig_bar)
                sl_ref, sl_src = _resolve_sl_chain(
                    long_zone_used, "bull", price, atr_now, tick_size,
                    long_pullback_low, swing_sl_long)
                long_sl_source = sl_src
                if sl_ref is not None:
                    entry_ref = price
                    risk = abs(entry_ref - sl_ref)
                    if risk > 0:
                        if risk / price > config.SL_ABS_MAX_DISTANCE_PCT:
                            logger.info(f"[{coin}] LONG skip: SL te ver "
                                        f"({risk / price * 100.0:.1f}%)")
                        else:
                            tp_ref = entry_ref + config.RISK_REWARD * risk
                            long_tp_ref = tp_ref
                            long_fictive_sl_ref = sl_ref
                            long_entry_ref = entry_ref
                            try:
                                tp_start_idx = max(0, len(df) - sig_bar)
                                highs_since = df["high"].iloc[tp_start_idx:]
                                if len(highs_since) > 0 and float(np.max(highs_since.values)) >= tp_ref:
                                    long_tp_reached = True
                                    long_setup_consumed = True
                            except Exception:
                                pass
                            if not long_setup_consumed:
                                # netto-verwachtingscheck: TP1-afstand moet
                                # >= TP1_MIN_ROUNDTRIP_MULT x roundtrip-kosten
                                tp1_dist_pct = (abs(tp_ref - entry_ref)
                                                * config.PARTIAL_TP_LEVEL_1 / entry_ref)
                                min_tp1_pct = (config.TP1_MIN_ROUNDTRIP_MULT
                                               * config.get_roundtrip_cost_pct(coin))
                                if tp1_dist_pct >= min_tp1_pct:
                                    long_cond_ok = True
                                else:
                                    logger.info(f"[{coin}] LONG skip: TP1-afstand te klein")

        # ================= SHORT setup =================
        short_cond_ok = False
        short_tp_ref = None
        short_fictive_sl_ref = None
        short_entry_ref = None
        short_setup_consumed = False
        short_tp_reached = False
        short_zone_used = None
        short_sl_source = None

        if utbot_signal_bar_short is not None and wt_short_ok and htf_short_ok:
            sig_bar = utbot_signal_bar_short
            if (sig_bar - eval_bar) > config.SETUP_MAX_AGE_BARS:
                sig_bar = 10 ** 9
            elif not _candle_bearish(sig_bar):
                sig_bar = 10 ** 9          # alleen entry op bearish candle
            for z in zones:
                if smc_zone_qualifies(z, "bear", sig_bar):
                    short_zone_used = z
                    break
            if short_zone_used is not None:
                short_pullback_high = _pullback_extreme(short_zone_used, "bear", sig_bar)
                sl_ref, sl_src = _resolve_sl_chain(
                    short_zone_used, "bear", price, atr_now, tick_size,
                    short_pullback_high, swing_sl_short)
                short_sl_source = sl_src
                if sl_ref is not None:
                    entry_ref = price
                    risk = abs(entry_ref - sl_ref)
                    if risk > 0:
                        if risk / price > config.SL_ABS_MAX_DISTANCE_PCT:
                            logger.info(f"[{coin}] SHORT skip: SL te ver "
                                        f"({risk / price * 100.0:.1f}%)")
                        else:
                            tp_ref = entry_ref - config.RISK_REWARD * risk
                            short_tp_ref = tp_ref
                            short_fictive_sl_ref = sl_ref
                            short_entry_ref = entry_ref
                            try:
                                tp_start_idx = max(0, len(df) - sig_bar)
                                lows_since = df["low"].iloc[tp_start_idx:]
                                if len(lows_since) > 0 and float(np.min(lows_since.values)) <= tp_ref:
                                    short_tp_reached = True
                                    short_setup_consumed = True
                            except Exception:
                                pass
                            if not short_setup_consumed:
                                tp1_dist_pct = (abs(entry_ref - tp_ref)
                                                * config.PARTIAL_TP_LEVEL_1 / entry_ref)
                                min_tp1_pct = (config.TP1_MIN_ROUNDTRIP_MULT
                                               * config.get_roundtrip_cost_pct(coin))
                                if tp1_dist_pct >= min_tp1_pct:
                                    short_cond_ok = True
                                else:
                                    logger.info(f"[{coin}] SHORT skip: TP1-afstand te klein")

        long_entry = bool(long_cond_ok)
        short_entry = bool(short_cond_ok)

        # Conflictafvanging: meest recente UT Bot-signaal wint;
        # bij gelijke leeftijd: geen entry.
        long_entry_conflict = None
        if long_entry and short_entry:
            _la = utbot_signal_bar_long if utbot_signal_bar_long is not None else 10 ** 9
            _sa = utbot_signal_bar_short if utbot_signal_bar_short is not None else 10 ** 9
            if _la < _sa:
                short_entry = False
                long_entry_conflict = "LONG wint (meest recente UT Bot-crossing)"
            elif _sa < _la:
                long_entry = False
                long_entry_conflict = "SHORT wint (meest recente UT Bot-crossing)"
            else:
                long_entry = False
                short_entry = False
                long_entry_conflict = "gelijktijdig long+short: beide overgeslagen"
            logger.info(f"[{coin}] entry-conflict: {long_entry_conflict}")

        sig_age_long = (utbot_signal_bar_long - eval_bar) \
            if utbot_signal_bar_long is not None else None
        sig_age_short = (utbot_signal_bar_short - eval_bar) \
            if utbot_signal_bar_short is not None else None
        long_on_time = (config.ENTRY_BAR_MIN <= sig_age_long <= config.ENTRY_BAR_MAX) \
            if sig_age_long is not None else False
        short_on_time = (config.ENTRY_BAR_MIN <= sig_age_short <= config.ENTRY_BAR_MAX) \
            if sig_age_short is not None else False

        long_entry = bool(long_entry and long_on_time)
        short_entry = bool(short_entry and short_on_time)

        return {
            "ok": True, "coin": coin, "price": price,
            # UT Bot Alerts
            "utbot_stop": stop_now,
            "utbot_stop_series": utbot_stop_s,
            "utbot_pos": safe_float(utbot_pos_s.iloc[-eval_bar]),
            "utbot_is_long": bool(safe_float(utbot_pos_s.iloc[-eval_bar]) == 1.0),
            "utbot_buy_series": utbot_buy_s, "utbot_sell_series": utbot_sell_s,
            "utbot_sig_seen_long": utbot_signal_bar_long is not None,
            "utbot_sig_seen_short": utbot_signal_bar_short is not None,
            "utbot_sig_bar_long": utbot_signal_bar_long,
            "utbot_sig_bar_short": utbot_signal_bar_short,
            "utbot_sig_age_long": sig_age_long, "utbot_sig_age_short": sig_age_short,
            # WaveTrend
            "wt1_now": wt1_now, "wt2_now": wt2_now,
            "wt_bull": wt_bull, "wt_bear": wt_bear,
            "wt_long_ok": wt_long_ok, "wt_short_ok": wt_short_ok,
            # 4H EMA50 trendfilter
            "htf_trend": htf_trend,
            "htf_available": bool(htf_trend.get("available")),
            "htf_direction": int(htf_trend.get("direction", 0)),
            "htf_ema50": htf_trend.get("ema50"),
            "htf_long_ok": htf_long_ok, "htf_short_ok": htf_short_ok,
            # SMC Lite zones
            "zones_all": zones,
            "zones_count": sum(1 for z in zones if not z.violated),
            "entry_long_zone": long_zone_used, "entry_short_zone": short_zone_used,
            # entries
            "long_cond_ok": long_cond_ok, "short_cond_ok": short_cond_ok,
            "long_entry": long_entry, "short_entry": short_entry,
            "long_on_time": long_on_time, "short_on_time": short_on_time,
            "long_entry_conflict": long_entry_conflict,
            # SL/TP refs (fictive_sl_ref = opgeloste SL uit de keten)
            "long_tp_ref": long_tp_ref, "short_tp_ref": short_tp_ref,
            "long_fictive_sl_ref": long_fictive_sl_ref,
            "short_fictive_sl_ref": short_fictive_sl_ref,
            "long_entry_ref": long_entry_ref, "short_entry_ref": short_entry_ref,
            "long_sl_source": long_sl_source, "short_sl_source": short_sl_source,
            "long_setup_consumed": long_setup_consumed,
            "short_setup_consumed": short_setup_consumed,
            "long_tp_reached": long_tp_reached, "short_tp_reached": short_tp_reached,
            "swing_sl_long": swing_sl_long, "swing_sl_short": swing_sl_short,
            "atr": atr_now,
            # --- compatibility aliases voor het behouden dashboard ---
            "gf_line": stop_now, "gf_is_up": bool(safe_float(utbot_pos_s.iloc[-eval_bar]) == 1.0),
            "macd_hist": wt1_now - wt2_now, "rsi": wt1_now,
            "long_triangle": utbot_signal_bar_long is not None,
            "short_triangle": utbot_signal_bar_short is not None,
            "triangle_bar_long": utbot_signal_bar_long,
            "triangle_bar_short": utbot_signal_bar_short,
        }
    except Exception as e:
        logger.error(f"analyse_entry_1h: {e}")
        return {"ok": False}

# ============================================================
# SL/TP DERIVATIE VOOR ORDERS
# ============================================================
def derive_sl_tp(coin, side, price, analysis, df_1h, manual=False):
    """Haalt SL/TP uit de analyse (Fluid5d-keten). Bij handmatige trades
    zonder geldig setup wordt teruggevallen op swing-SL + RR-TP.

    Retourneert (sl, sl_source, tp, fictive_sl, entry_ref, reason).
    """
    if side == "LONG":
        sl = analysis.get("long_fictive_sl_ref")
        tp = analysis.get("long_tp_ref")
        sl_src = analysis.get("long_sl_source") or "SMC_ZONE"
        entry_ref = analysis.get("long_entry_ref") or price
    else:
        sl = analysis.get("short_fictive_sl_ref")
        tp = analysis.get("short_tp_ref")
        sl_src = analysis.get("short_sl_source") or "SMC_ZONE"
        entry_ref = analysis.get("short_entry_ref") or price

    sl_ok = sl is not None and sl > 0 and ((side == "LONG" and sl < price) or (side == "SHORT" and sl > price))
    tp_ok = tp is not None and tp > 0 and ((side == "LONG" and tp > price) or (side == "SHORT" and tp < price))
    if sl_ok and tp_ok:
        reason = ("UTBOT_WT_SMC_HTF_LONG" if side == "LONG" else "UTBOT_WT_SMC_HTF_SHORT")
        return sl, sl_src, tp, sl, entry_ref, reason

    if not manual:
        return None, "NO_VALID_SETUP_SL_TP", None, sl or 0, entry_ref, "NO_VALID_SETUP_SL_TP"

    # Manual fallback: swing-SL (of 2% buffer) + RR-TP
    swing, _age = swing_sl_level(df_1h, side, config.SWING_SL_LOOKBACK)
    if side == "LONG":
        sl = swing if (swing and 0 < swing < price) else price * 0.98
        tp = price + config.RISK_REWARD * abs(price - sl)
    else:
        sl = swing if (swing and swing > price) else price * 1.02
        tp = price - config.RISK_REWARD * abs(sl - price)
    if abs(price - sl) / price > config.SL_ABS_MAX_DISTANCE_PCT:
        return None, "SL_TOO_FAR", None, sl, price, "SL_TOO_FAR"
    return sl, "SWING_FALLBACK", tp, sl, price, "MANUAL_SWING_FALLBACK"

# ============================================================
# DATABASE
# ============================================================
class Database:
    def __init__(self):
        self.lock = threading.RLock(); self.conn = None; self._connect()
    def _connect(self):
        self.conn = sqlite3.connect("trading_logs.db", check_same_thread=False, timeout=60)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self._create_tables()
    def _create_tables(self):
        with self.lock:
            c = self.conn.cursor()
            c.execute('''CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entry_time TEXT, exit_time TEXT, coin TEXT, side TEXT,
                entry REAL, exit REAL, size REAL, size_usd REAL,
                pnl REAL, pnl_percent REAL, fee REAL,
                reason TEXT, slippage REAL, leverage INTEGER,
                sl_txid TEXT, sl_source TEXT, tp_source TEXT,
                risk_pct REAL, tp_dist_pct REAL, triangle_bar_offset INTEGER,
                fictive_sl REAL, entry_ref REAL, gf_line REAL,
                trading_mode TEXT DEFAULT 'LIVE', partial_pnl REAL DEFAULT 0,
                partial_count INTEGER DEFAULT 0
            )''')
            c.execute('''CREATE TABLE IF NOT EXISTS ohlc_data (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                coin TEXT, timeframe INTEGER, timestamp INTEGER,
                open REAL, high REAL, low REAL, close REAL, volume REAL,
                UNIQUE(coin, timeframe, timestamp)
            )''')
            c.execute('CREATE INDEX IF NOT EXISTS idx_ohlc ON ohlc_data(coin, timeframe, timestamp)')
            self.conn.commit()
    def log_trade(self, data: Tuple):
        with self.lock:
            try:
                c = self.conn.cursor()
                c.execute('''INSERT INTO trades (entry_time, exit_time, coin, side, entry, exit,
                           size, size_usd, pnl, pnl_percent, fee, reason, slippage, leverage,
                           sl_txid, sl_source, tp_source, risk_pct, tp_dist_pct, triangle_bar_offset,
                           fictive_sl, entry_ref, gf_line, trading_mode, partial_pnl, partial_count)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''', data)
                self.conn.commit()
            except Exception as e: logger.error(f"DB log_trade: {e}")
    def log_ohlc(self, coin, tf, ts, o, h, l, c, v):
        with self.lock:
            try:
                cur = self.conn.cursor()
                cur.execute('''INSERT OR REPLACE INTO ohlc_data (coin, timeframe, timestamp,
                            open, high, low, close, volume) VALUES (?,?,?,?,?,?,?,?)''',
                            (coin, tf, ts, o, h, l, c, v))
                self.conn.commit()
            except Exception: pass
    def get_ohlc(self, coin, tf, limit=500):
        with self.lock:
            try:
                cur = self.conn.cursor()
                cur.execute('''SELECT timestamp, open, high, low, close, volume FROM ohlc_data
                              WHERE coin=? AND timeframe=? ORDER BY timestamp ASC LIMIT ?''',
                            (coin, tf, limit))
                rows = cur.fetchall()
                if not rows: return None
                df = pd.DataFrame(rows, columns=['timestamp','open','high','low','close','volume'])
                df['timestamp'] = pd.to_datetime(df['timestamp'], unit='s', utc=True).dt.tz_convert(config.TZ)
                df.set_index('timestamp', inplace=True)
                return df
            except Exception: return None
    def get_last_trades(self, limit=100):
        with self.lock:
            cur = self.conn.cursor()
            cur.execute('''SELECT entry_time, exit_time, coin, side, entry, exit, pnl, pnl_percent,
                          reason, leverage, risk_pct, tp_dist_pct, triangle_bar_offset,
                          sl_source, tp_source, fictive_sl, entry_ref, trading_mode, partial_pnl,
                          partial_count FROM trades ORDER BY entry_time DESC LIMIT ?''', (limit,))
            return [dict(zip(['entry_time','exit_time','coin','side','entry','exit','pnl',
                              'pnl_percent','reason','leverage','risk_pct','tp_dist_pct',
                              'triangle_bar_offset','sl_source','tp_source','fictive_sl',
                              'entry_ref','trading_mode','partial_pnl','partial_count'], r))
                    for r in cur.fetchall()]

db = Database()

# ============================================================
# KRAKEN API
# ============================================================
class KrakenAPI:
    def __init__(self):
        self.api = krakenex.API()
        self.api.key = os.getenv("KRAKEN_API_KEY", "")
        self.api.secret = os.getenv("KRAKEN_API_SECRET", "")
        self.has_keys = bool(self.api.key and len(self.api.key) > 10)
        self._cached_balance = 0.0; self._cached_equity = 0.0
        self._last_balance_update = 0; self._balance_lock = threading.RLock()
        self.ws = None; self.ws_connected = False; self.ws_prices: Dict[str, float] = {}
        self.ws_lock = threading.RLock()
        self.ws_shutdown = False; self.pair_mapping: Dict[str, Dict] = {}
        self._pair_mapping_built = False
        self._last_trading_api_call = 0; self._last_balance_api_call = 0
        self._last_public_api_call = 0
        self._trading_lock = threading.RLock(); self._public_lock = threading.RLock()

    def _build_accurate_pair_mapping(self) -> Dict[str, Dict]:
        try:
            r = self.api.query_public("AssetPairs")
            if not r or not r.get("result"): return {}
            mapping = {}
            for pk, info in r["result"].items():
                wsname = info.get("wsname", ""); altname = info.get("altname", "")
                base = info.get("base", "")
                coin = None
                for c in config.BASE_COINS:
                    if c in base or c in altname or c in wsname or c in pk: coin = c; break
                if coin:
                    mapping[pk] = {"coin": coin}
                    if wsname:
                        mapping[wsname] = {"coin": coin, "pair_key": pk}
                        mapping[wsname.upper()] = {"coin": coin, "pair_key": pk}
                    if altname:
                        mapping[altname] = {"coin": coin, "pair_key": pk}
                        mapping[altname.upper()] = {"coin": coin, "pair_key": pk}
                    mapping[pk.lower()] = {"coin": coin}; mapping[pk.upper()] = {"coin": coin}
            return mapping
        except Exception as e: logger.error(f"pair_mapping: {e}"); return {}

    def build_pair_mapping(self):
        if self._pair_mapping_built: return self.pair_mapping
        self.pair_mapping = self._build_accurate_pair_mapping(); self._pair_mapping_built = True
        return self.pair_mapping

    def get_coin_from_pair(self, pair):
        if not pair: return None
        if self.pair_mapping:
            pu = pair.upper()
            if pu in self.pair_mapping: return self.pair_mapping[pu].get('coin')
            if pair in self.pair_mapping: return self.pair_mapping[pair].get('coin')
        pu = pair.upper()
        for c, cp in config.CANONICAL_PAIRS.items():
            if cp.upper() == pu: return c
        for c, vs in config.PAIR_VARIANTS.items():
            for v in vs:
                if v.upper() == pu or v.upper() in pu or pu in v.upper(): return c
        for c in config.BASE_COINS:
            if c in pu: return c
        return None

    def _throttle_trading(self):
        with self._trading_lock:
            el = time.time()-self._last_trading_api_call
            if el < 2.0: time.sleep(2.0-el)
            self._last_trading_api_call = time.time()
    def _throttle_balance(self):
        with self._balance_lock:
            el = time.time()-self._last_balance_api_call
            if el < 1.0: time.sleep(1.0-el)
            self._last_balance_api_call = time.time()
    def _throttle_public(self):
        with self._public_lock:
            el = time.time()-self._last_public_api_call
            if el < 0.5: time.sleep(0.5-el)
            self._last_public_api_call = time.time()

    def _query_private(self, method, params=None):
        if params is None: params = {}
        self._throttle_trading()
        for attempt in range(3):
            try: return self.api.query_private(method, params)
            except Exception as e:
                logger.warning(f"Private API call failed ({attempt+1}): {e}")
                if attempt < 2: time.sleep(1+attempt)
        return {}

    def _query_public(self, method, params=None):
        if params is None: params = {}
        self._throttle_public()
        for attempt in range(3):
            try: return self.api.query_public(method, params)
            except Exception as e:
                logger.warning(f"Public API call failed ({attempt+1}): {e}")
                if attempt < 2: time.sleep(1+attempt)
        return {}

    def check_connection(self):
        try:
            r = self._query_public("Time")
            return bool(r and r.get("result"))
        except Exception: return False

    def get_balance(self, force=False):
        if not self.has_keys: return 0.0
        now = time.time()
        if not force and (now-self._last_balance_update) < 60:
            return self._cached_balance
        with self._balance_lock:
            try:
                self._throttle_balance()
                r = self._query_private("TradeBalance", {"asset": "USD"})
                if r and r.get("result"):
                    tb = float(r["result"].get("tb", 0))
                    if tb > 0: self._cached_balance = tb
                    self._cached_equity = float(r["result"].get("equity", tb or 0))
                    self._last_balance_update = now
                    return self._cached_balance or self._cached_equity
            except Exception as e: logger.error(f"Balance: {e}")
            return self._cached_balance

    def get_equity(self, force=False):
        if not self.has_keys: return 10000.0
        now = time.time()
        if not force and (now-self._last_balance_update) < 60:
            return self._cached_equity if self._cached_equity > 0 else 10000.0
        with self._balance_lock:
            try:
                self._throttle_balance()
                r = self._query_private("TradeBalance", {"asset": "USD"})
                if r and r.get("result"):
                    self._cached_equity = float(r["result"].get("equity", 0))
                    self._cached_balance = float(r["result"].get("tb", 0))
                    self._last_balance_update = now
                    return self._cached_equity if self._cached_equity > 0 else 10000.0
            except Exception as e: logger.error(f"Equity: {e}")
            return self._cached_equity if self._cached_equity > 0 else 10000.0

    def get_margin_info(self):
        if not self.has_keys:
            return {"equity": 10000.0, "balance": 10000.0,
                    "margin_free": 10000.0, "margin_used": 0.0}
        try:
            self._throttle_balance()
            r = self._query_private("TradeBalance", {"asset": "USD"})
            if r and r.get("result"):
                return {"equity": float(r["result"].get("equity", 0)),
                        "balance": float(r["result"].get("tb", 0)),
                        "margin_free": float(r["result"].get("mf", 0)),
                        "margin_used": float(r["result"].get("mu", 0))}
        except Exception as e: logger.error(f"Margin: {e}")
        return {"equity": 0, "balance": 0, "margin_free": 0, "margin_used": 0}

    def get_price(self, coin):
        with self.ws_lock:
            if coin in self.ws_prices:
                ts = self.ws_prices.get(f"{coin}_timestamp", 0)
                if ts > time.time()-2: return self.ws_prices[coin]
        try:
            pair = config.CANONICAL_PAIRS.get(coin, f"{coin}USD")
            r = self._query_public("Ticker", {"pair": pair})
            if r and r.get("result"):
                for k in r["result"]:
                    price = float(r["result"][k]["c"][0])
                    with self.ws_lock:
                        self.ws_prices[coin] = price
                        self.ws_prices[f"{coin}_timestamp"] = time.time()
                    return price
        except Exception as e: logger.error(f"Price {coin}: {e}")
        return None

    def get_ohlc(self, coin, interval, limit=500):
        try:
            pair = config.CANONICAL_PAIRS.get(coin, f"{coin}USD")
            r = self._query_public("OHLC", {"pair": pair, "interval": interval})
            if r and r.get("result"):
                for k in r["result"]:
                    if k == "last": continue
                    data = r["result"][k]
                    if not data: return None
                    df = pd.DataFrame(data, columns=["t","o","h","l","c","vwap","v","cnt"])
                    df = df.astype({"t": int, "o": float, "h": float, "l": float, "c": float, "v": float})
                    df["t"] = pd.to_datetime(df["t"], unit="s", utc=True).dt.tz_convert(config.TZ)
                    df = df.set_index("t")[["o","h","l","c","v"]]
                    df.columns = ["open","high","low","close","volume"]
                    for idx, row in df.iterrows():
                        try:
                            db.log_ohlc(coin, interval, int(idx.timestamp()),
                                         float(row["open"]), float(row["high"]),
                                         float(row["low"]), float(row["close"]), float(row["volume"]))
                        except Exception: pass
                    return df.tail(limit)
        except Exception as e: logger.error(f"OHLC {coin} {interval}: {e}")
        return None

    def get_open_positions(self):
        """Kraken OpenPositions dict; None bij API-fout."""
        if not self.has_keys:
            return {}
        try:
            r = self._query_private("OpenPositions")
            if not r or not isinstance(r, dict):
                return None
            if r.get("error"):
                logger.warning(f"OpenPositions error: {r.get('error')}")
                return None
            return r.get("result", {}) or {}
        except Exception as e:
            logger.error(f"OpenPositions: {e}")
            return None

    def get_open_orders(self):
        """Kraken OpenOrders dict (txid -> order); None bij API-fout."""
        if not self.has_keys:
            return {}
        try:
            r = self._query_private("OpenOrders")
            if not r or not isinstance(r, dict):
                return None
            if r.get("error"):
                logger.warning(f"OpenOrders error: {r.get('error')}")
                return None
            return r.get("result", {}).get("open", {}) or {}
        except Exception as e:
            logger.error(f"OpenOrders: {e}")
            return None

    def cancel_order(self, txid):
        if not self.has_keys: return True
        try:
            r = self._query_private("CancelOrder", {"txid": txid})
            return bool(r and not r.get("error"))
        except Exception: return False

    def place_market_order(self, coin, side, size, leverage):
        if not self.has_keys: return False, "No API keys"
        if not self.check_connection(): return False, "No connection"
        pair = config.CANONICAL_PAIRS.get(coin, f"{coin}USD")
        if side.upper() == "LONG": order_side = "buy"
        elif side.upper() == "SHORT": order_side = "sell"
        else: order_side = side.lower()
        try:
            params = {"pair": pair, "type": order_side, "ordertype": "market",
                      "volume": str(round(size, 8))}
            if leverage > 1: params["leverage"] = str(leverage)
            r = self._query_private("AddOrder", params)
            if r:
                if r.get("error"): return False, str(r["error"])
                if r.get("result") and r["result"].get("txid"):
                    txid = r["result"]["txid"][0]
                    logger.info(f"Market order placed: {txid}")
                    return True, txid
            return False, "No response"
        except Exception as e: return False, str(e)

    def place_reduce_only_stop_loss(self, coin, side, size, leverage, stop_price):
        if not self.has_keys: return False, "No API keys"
        pair = config.CANONICAL_PAIRS.get(coin, f"{coin}USD")
        if side.upper() == "LONG": order_side = "sell"
        elif side.upper() == "SHORT": order_side = "buy"
        else: order_side = "sell"
        try:
            params = {"pair": pair, "type": order_side, "ordertype": "stop-loss",
                      "volume": str(round(size, 8)), "price": str(round(stop_price, 2)),
                      "reduce_only": True, "trigger": "last"}
            if leverage > 1: params["leverage"] = str(leverage)
            r = self._query_private("AddOrder", params)
            if r:
                if r.get("error"): return False, str(r["error"])
                if r.get("result") and r["result"].get("txid"):
                    txid = r["result"]["txid"][0]
                    logger.info(f"Reduce-only SL placed: {txid[:8]}...")
                    return True, txid
            return False, "No response"
        except Exception as e: return False, str(e)

    def place_reduce_only_take_profit(self, coin, side, size, leverage, tp_price):
        if not self.has_keys: return False, "No API keys"
        pair = config.CANONICAL_PAIRS.get(coin, f"{coin}USD")
        if side.upper() == "LONG": order_side = "sell"
        elif side.upper() == "SHORT": order_side = "buy"
        else: order_side = "sell"
        try:
            params = {"pair": pair, "type": order_side, "ordertype": "limit",
                      "volume": str(round(size, 8)), "price": str(round(tp_price, 2)),
                      "reduce_only": True}
            if leverage > 1: params["leverage"] = str(leverage)
            r = self._query_private("AddOrder", params)
            if r:
                if r.get("error"): return False, str(r["error"])
                if r.get("result") and r["result"].get("txid"):
                    txid = r["result"]["txid"][0]
                    logger.info(f"Reduce-only TP placed: {txid[:8]}...")
                    return True, txid
            return False, "No response"
        except Exception as e: return False, str(e)

    def start_websocket(self):
        self.ws_shutdown = False; self._ws_reconnect_loop()

    def _ws_reconnect_loop(self):
        delays = [1,2,4,8,16,30,60]; idx = 0
        while not self.ws_shutdown and not is_shutdown_requested():
            try:
                self._ws_connect(); idx = 0
                while self.ws_connected and not self.ws_shutdown and not is_shutdown_requested():
                    time.sleep(1)
                if not self.ws_shutdown and not is_shutdown_requested():
                    time.sleep(delays[min(idx, len(delays)-1)]); idx = min(idx+1, len(delays)-1)
            except Exception as e:
                logger.error(f"WS reconnect: {e}"); time.sleep(5)

    def _ws_connect(self):
        def on_message(ws, message):
            try:
                data = json.loads(message)
                if isinstance(data, list) and len(data) > 1 and data[1] == "ticker":
                    pair = data[3]; price_data = data[4]
                    if isinstance(price_data, dict) and "c" in price_data:
                        price = float(price_data["c"][0])
                        for ws_pair, coin in config.WEBSOCKET_TO_COIN.items():
                            if ws_pair in pair:
                                with self.ws_lock:
                                    self.ws_prices[coin] = price
                                    self.ws_prices[f"{coin}_timestamp"] = time.time()
                                break
            except Exception: pass
        def on_error(ws, error):
            logger.error(f"WS error: {error}"); self.ws_connected = False
        def on_close(ws, *args):
            self.ws_connected = False
        def on_open(ws):
            self.ws_connected = True
            sub = {"event": "subscribe", "pair": list(config.WEBSOCKET_PAIRS.values()),
                   "subscription": {"name": "ticker"}}
            ws.send(json.dumps(sub))
            logger.info("WebSocket connected")
        try:
            websocket.enableTrace(False)
            self.ws = websocket.WebSocketApp("wss://ws.kraken.com",
                on_open=on_open, on_message=on_message, on_error=on_error, on_close=on_close)
            self.ws.run_forever(sslopt={"cert_reqs": ssl.CERT_NONE})
        except Exception as e:
            logger.error(f"WS start: {e}"); self.ws_connected = False

    def shutdown_websocket(self):
        self.ws_shutdown = True
        try:
            if self.ws: self.ws.close()
        except Exception: pass

kraken = KrakenAPI()

# ============================================================
# PAPER TRADING ENGINE
# ============================================================
class PaperTradingEngine:
    def __init__(self):
        self.balance = 10000.0
        self.positions: Dict[str, Dict] = {}
        self.trade_history: List[Dict] = []
        self.daily_pnl = 0.0; self.total_pnl = 0.0
        self.peak_balance = 10000.0
        self.starting_balance = 10000.0
        self.current_drawdown = 0.0
        self.lock = threading.RLock()

    def get_balance(self): return self.balance
    def get_equity(self):
        with self.lock:
            upl = 0.0
            for posid, pos in self.positions.items():
                cp = kraken.get_price(pos['coin'])
                if cp:
                    if pos['side'] == "LONG": upl += (cp-pos['entry'])*pos['size']
                    else: upl += (pos['entry']-cp)*pos['size']
            return self.balance + upl
    def get_margin_info(self):
        with self.lock:
            mu = sum(p.get('margin_used', 0) for p in self.positions.values())
            return {'equity': self.get_equity(), 'balance': self.balance,
                    'margin_free': self.balance-mu, 'margin_used': mu}
    def get_daily_pnl(self): return self.daily_pnl
    def get_total_pnl(self): return self.total_pnl
    def get_drawdown(self): return self.current_drawdown

    def place_market_order(self, coin, side, size, leverage):
        with self.lock:
            price = kraken.get_price(coin)
            if not price: return False, "No price"
            slip = 0.001
            if side.upper() in ("LONG","buy"): price = price*(1+slip)
            else: price = price*(1-slip)
            pos_value = price*size; req_margin = pos_value/leverage
            if req_margin > self.balance: return False, f"Insufficient: ${self.balance:.2f}"
            posid = f"paper_{int(time.time())}_{coin}"
            self.positions[posid] = {
                'posid': posid, 'coin': coin, 'side': "LONG" if side.upper() in ("LONG","buy") else "SHORT",
                'size': size, 'initial_size': size, 'entry': price, 'entry_time': get_now_aware(),
                'leverage': leverage, 'margin_used': req_margin,
                'sl_price': None, 'sl_txid': None, 'partials': [],
                'partial_pnl': 0.0, 'partial_count': 0,
            }
            self.balance -= req_margin
            return True, posid

    def place_reduce_only_stop_loss(self, coin, side, size, leverage, stop_price, posid):
        with self.lock:
            if posid not in self.positions: return False, "No position"
            self.positions[posid]['sl_price'] = stop_price
            self.positions[posid]['sl_txid'] = f"paper_sl_{int(time.time())}"
            return True, self.positions[posid]['sl_txid']

    def place_reduce_only_take_profit(self, coin, side, size, leverage, tp_price, posid):
        with self.lock:
            if posid not in self.positions: return False, "No position"
            txid = f"paper_tp_{int(time.time()*1000)}"
            self.positions[posid]['partials'].append({
                'price': tp_price, 'size': size, 'txid': txid, 'filled': False
            })
            return True, txid

    def check_reduce_only_orders(self):
        with self.lock:
            for posid, pos in list(self.positions.items()):
                price = kraken.get_price(pos['coin'])
                if not price: continue
                sl = pos.get('sl_price')
                if sl:
                    hit = (pos['side'] == "LONG" and price <= sl) or (pos['side'] == "SHORT" and price >= sl)
                    if hit:
                        self._close_position_simulated(posid, price, "SL")
                        continue
                for po in pos.get('partials', []):
                    if po['filled']: continue
                    hit = (pos['side'] == "LONG" and price >= po['price']) or (pos['side'] == "SHORT" and price <= po['price'])
                    if hit:
                        po['filled'] = True
                        take = min(po['size'], pos['size'])
                        if take > 0:
                            if pos['side'] == "LONG": gp = (po['price']-pos['entry'])*take
                            else: gp = (pos['entry']-po['price'])*take
                            fee = (pos['entry']*take + po['price']*take)*config.FEE_RATE
                            net = gp-fee
                            self.balance += net; self.total_pnl += net; self.daily_pnl += net
                            pos['partial_pnl'] += net; pos['partial_count'] += 1
                            pos['size'] -= take
                            if pos['size'] <= 1e-10:
                                self.balance += pos['margin_used']
                                del self.positions[posid]
                                break

    def _close_position_simulated(self, posid, exit_price, reason):
        pos = self.positions[posid]
        if pos['side'] == "LONG": gp = (exit_price-pos['entry'])*pos['size']
        else: gp = (pos['entry']-exit_price)*pos['size']
        fee = (pos['entry']*pos['size'] + exit_price*pos['size'])*config.FEE_RATE
        net = gp-fee
        self.balance += pos['margin_used'] + net
        self.total_pnl += net; self.daily_pnl += net
        eq = self.get_equity()
        if eq > self.peak_balance: self.peak_balance = eq
        self.current_drawdown = (self.peak_balance-eq)/self.peak_balance if self.peak_balance > 0 else 0
        self.trade_history.append({'coin': pos['coin'], 'side': pos['side'],
            'entry': pos['entry'], 'exit': exit_price, 'size': pos['size'],
            'pnl': net, 'entry_time': pos['entry_time'], 'exit_time': get_now_aware(),
            'reason': reason})
        del self.positions[posid]

    def close_position(self, posid, reason="MANUAL"):
        with self.lock:
            if posid not in self.positions: return False, 0
            price = kraken.get_price(self.positions[posid]['coin'])
            if not price: return False, 0
            self._close_position_simulated(posid, price, reason)
            return True, 0

    def get_open_positions(self):
        with self.lock: return dict(self.positions)
    def reset(self):
        with self.lock:
            self.balance = 10000.0
            self.positions.clear(); self.trade_history.clear()
            self.daily_pnl = 0.0; self.total_pnl = 0.0
            self.peak_balance = 10000.0; self.current_drawdown = 0.0

paper_engine = PaperTradingEngine()

# ============================================================
# TRADING MODE + MODE-AWARE WRAPPERS
# ============================================================
class TradingModeManager:
    def __init__(self): self.mode = "PAPER"; self.lock = threading.RLock()
    def set_mode(self, mode):
        with self.lock:
            if mode in ("LIVE","PAPER"):
                self.mode = mode; logger.info(f"Mode: {mode}")
                return True
            return False
    def get_mode(self): return self.mode
    def is_paper(self): return self.mode == "PAPER"
    def is_live(self): return self.mode == "LIVE"

trading_mode_manager = TradingModeManager()

def place_market_order_with_mode(coin, side, size, leverage):
    if trading_mode_manager.is_paper():
        return paper_engine.place_market_order(coin, side, size, leverage)
    return kraken.place_market_order(coin, side, size, leverage)

def get_open_positions_with_mode():
    if trading_mode_manager.is_paper():
        return paper_engine.get_open_positions()
    r = kraken.get_open_positions()
    return r if r is not None else {}

def get_equity_with_mode(force=False):
    if trading_mode_manager.is_paper():
        return paper_engine.get_equity()
    return kraken.get_equity(force)

def get_margin_info_with_mode():
    if trading_mode_manager.is_paper():
        return paper_engine.get_margin_info()
    return kraken.get_margin_info()

def place_reduce_only_stop_loss(coin, side, size, leverage, stop_price, posid):
    if trading_mode_manager.is_paper():
        return paper_engine.place_reduce_only_stop_loss(coin, side, size, leverage, stop_price, posid)
    return kraken.place_reduce_only_stop_loss(coin, side, size, leverage, stop_price)

def place_reduce_only_take_profit(coin, side, size, leverage, tp_price, posid):
    if trading_mode_manager.is_paper():
        return paper_engine.place_reduce_only_take_profit(coin, side, size, leverage, tp_price, posid)
    return kraken.place_reduce_only_take_profit(coin, side, size, leverage, tp_price)

# ============================================================
# EMAIL
# ============================================================
def send_email(subject, body):
    if os.getenv("ENABLE_EMAIL_ALERTS", "True").lower() != "true": return
    sender = os.getenv("EMAIL_SENDER", "")
    pw = os.getenv("EMAIL_PASSWORD", "")
    recipient = os.getenv("EMAIL_RECIPIENT", "") or sender
    if not sender or not pw or not recipient: return
    try:
        import smtplib
        from email.mime.text import MIMEText
        from email.mime.multipart import MIMEMultipart
        msg = MIMEMultipart(); msg['From'] = sender
        msg['To'] = recipient; msg['Subject'] = subject
        msg.attach(MIMEText(body, 'plain'))
        s = smtplib.SMTP(os.getenv("EMAIL_SMTP_SERVER","smtp.gmail.com"),
                         int(os.getenv("EMAIL_SMTP_PORT","587")))
        s.starttls(); s.login(sender, pw); s.send_message(msg); s.quit()
        logger.info(f"Email sent: {subject}")
    except Exception as e: logger.error(f"Email: {e}")

def send_trade_alert(coin, side, entry, sl, tp, size_usd, leverage, entry_reason,
                     triangle_bar_offset, tp1, tp2, mode="LIVE"):
    prefix = "📝 PAPER - " if mode == "PAPER" else "💰 LIVE - "
    subject = f"{prefix}🔔 {coin} {side} @ ${entry:.2f}"
    body = f"""{prefix}Trade opened
Coin: {coin}
Side: {side}
Entry: ${entry:.4f}
SL (reduce-only): ${sl:.4f}
TP1 ({config.PARTIAL_TP_FRACTION_1*100:.0f}%): ${tp1:.4f} ({config.PARTIAL_TP_LEVEL_1*100:.0f}% to TP)
TP2 ({config.PARTIAL_TP_FRACTION_2*100:.0f}%): ${tp2:.4f} ({config.PARTIAL_TP_LEVEL_2*100:.0f}% to TP)
TP3 (rest): ${tp:.4f} (fixed TP)
Size: ${size_usd:.2f}
Leverage: {leverage}x
Reason: {entry_reason}
UT Bot signal: {triangle_bar_offset} bars ago
"""
    send_email(subject, body)

def send_close_alert(coin, side, entry, exit_price, pnl, pnl_pct, reason, mode="LIVE"):
    emoji = "✅" if pnl > 0 else "❌"
    prefix = "📝 PAPER - " if mode == "PAPER" else "💰 LIVE - "
    subject = f"{prefix}{emoji} CLOSED: {coin} {side} {reason}"
    body = f"""{prefix}Trade closed
Coin: {coin} | Side: {side}
Entry: ${entry:.4f} | Exit: ${exit_price:.4f}
PnL: ${pnl:+.4f} ({pnl_pct:+.2f}%)
Reason: {reason}
"""
    send_email(subject, body)

# ============================================================
# STATE
# ============================================================
class TradingState:
    def __init__(self):
        self.leverages: Dict[str, int] = {c: config.DEFAULT_LEVERAGE for c in config.BASE_COINS}
        self.closed_trades: List[Dict] = []
        self.live_trades: Dict[str, Dict] = {}
        self.last_trade_time: Dict[str, datetime] = {
            c: get_now_aware()-timedelta(seconds=config.COOLDOWN_SEC) for c in config.BASE_COINS}
        self.trades_this_hour: Dict[str, List[datetime]] = {c: [] for c in config.BASE_COINS}
        self.real_equity = 0.0; self.real_balance = 0.0
        self.real_margin_free = 0.0; self.real_margin_used = 0.0
        self.portfolio = {'equity':0,'margin_free':0,'margin_used':0,'balance':0,
                          'daily_change':0,'daily_change_pct':0}
        self.last_portfolio_value = 0.0; self.portfolio_update_time = 0.0
        self.daily_pnl = 0.0
        self.daily_reset_time = get_now_aware()
        self.current_drawdown = 0.0; self.peak_equity = 0.0; self.starting_equity = 0.0
        self.is_trading_enabled = True
        self.total_trades = 0; self.wins_total = 0; self.losses_total = 0; self.total_pnl = 0.0
        self._lock = threading.RLock()
        self.market_analysis: Dict[str, Dict] = {}

    def can_trade(self, coin) -> Tuple[bool, str]:
        now = get_now_aware()
        with self._lock:
            last = self.last_trade_time.get(coin, now-timedelta(seconds=config.COOLDOWN_SEC))
            if (now-last).total_seconds() < config.COOLDOWN_SEC:
                return False, f"Cooldown ({int(config.COOLDOWN_SEC - (now-last).total_seconds())}s)"
            if self.current_drawdown > config.DAILY_STOP_LOSS * 2:
                return False, f"Drawdown {self.current_drawdown:.1%}"
            starting = self.starting_equity if self.starting_equity > 0 else get_equity_with_mode()
            daily_thr = config.DAILY_STOP_LOSS * starting
            dp = paper_engine.get_daily_pnl() if trading_mode_manager.is_paper() else self.daily_pnl
            if dp < -daily_thr:
                return False, f"Daily loss: ${dp:+.2f} (limit ${daily_thr:.2f})"
            if len(self.live_trades) >= config.MAX_OPEN_POSITIONS:
                return False, f"Max {config.MAX_OPEN_POSITIONS} positions"
            return True, "OK"

    def record_trade(self, coin):
        now = get_now_aware()
        with self._lock:
            self.last_trade_time[coin] = now
            if coin not in self.trades_this_hour: self.trades_this_hour[coin] = []
            self.trades_this_hour[coin].append(now)

    def update_portfolio(self, force=False):
        now = time.time()
        if not force and (now-self.portfolio_update_time) < 60:
            return self.portfolio
        with self._lock:
            try:
                mi = get_margin_info_with_mode()
                if mi.get('equity', 0) > 0:
                    self.real_equity = mi['equity']; self.real_balance = mi['balance']
                    self.real_margin_free = mi.get('margin_free', 0)
                    self.real_margin_used = mi.get('margin_used', 0)
                    if self.starting_equity == 0: self.starting_equity = self.real_equity
                    if self.real_equity > self.peak_equity: self.peak_equity = self.real_equity
                    if self.peak_equity > 0:
                        self.current_drawdown = (self.peak_equity-self.real_equity)/self.peak_equity
                    dc = 0.0; dcp = 0.0
                    if self.last_portfolio_value > 0:
                        dc = self.real_equity - self.last_portfolio_value
                        dcp = dc/self.last_portfolio_value*100
                    self.last_portfolio_value = self.real_equity
                    self.portfolio = {'equity': self.real_equity, 'balance': self.real_balance,
                                      'margin_free': self.real_margin_free,
                                      'margin_used': self.real_margin_used,
                                      'daily_change': dc, 'daily_change_pct': dcp}
            except Exception as e: logger.error(f"Portfolio: {e}")
            self.portfolio_update_time = now
            return self.portfolio

    def update_balance(self, pnl):
        with self._lock:
            self.total_pnl += pnl; self.daily_pnl += pnl
            eq = get_equity_with_mode()
            if eq > self.peak_equity: self.peak_equity = eq
            if self.peak_equity > 0:
                self.current_drawdown = (self.peak_equity-eq)/self.peak_equity

    def update_global_stats(self):
        with self._lock:
            self.total_trades = self.wins_total + self.losses_total
            return (self.wins_total/self.total_trades*100) if self.total_trades > 0 else 0.0

    def load_closed_from_db(self):
        try:
            trades = db.get_last_trades(100)
            with self._lock:
                self.closed_trades = trades
                for t in trades:
                    if t.get("pnl", 0) > 0: self.wins_total += 1
                    else: self.losses_total += 1
                    self.total_pnl += t.get("pnl", 0)
                self.total_trades = len(trades)
        except Exception as e: logger.error(f"load_closed: {e}")

    def save_state(self):
        with self._lock:
            try:
                data = {'leverages': self.leverages,
                        'total_trades': self.total_trades,
                        'wins_total': self.wins_total,
                        'losses_total': self.losses_total,
                        'total_pnl': self.total_pnl,
                        'starting_equity': self.starting_equity,
                        'peak_equity': self.peak_equity,
                        'current_drawdown': self.current_drawdown,
                        'last_trade_time': {k: v.isoformat() for k, v in self.last_trade_time.items() if v}}
                with open("state.json", 'w') as f:
                    json.dump(data, f, default=str)
            except Exception as e: logger.error(f"save_state: {e}")

    def load_state(self):
        if os.path.exists("state.json"):
            try:
                with open("state.json", 'r') as f: data = json.load(f)
                with self._lock:
                    self.leverages = data.get('leverages', self.leverages)
                    self.total_trades = data.get('total_trades', 0)
                    self.wins_total = data.get('wins_total', 0)
                    self.losses_total = data.get('losses_total', 0)
                    self.total_pnl = data.get('total_pnl', 0)
                    self.starting_equity = data.get('starting_equity', 0)
                    self.peak_equity = data.get('peak_equity', 0)
                    self.current_drawdown = data.get('current_drawdown', 0)
                    for coin, dt in data.get('last_trade_time', {}).items():
                        if coin in self.last_trade_time:
                            try: self.last_trade_time[coin] = datetime.fromisoformat(dt)
                            except Exception: pass
                return True
            except Exception as e: logger.error(f"load_state: {e}")
        return False

state = TradingState()

# ============================================================
# POSITION SIZING (risk-based, Kraken leverage)
# ============================================================
def calculate_position_size(coin, price, sl_price, leverage=None):
    try:
        mi = get_margin_info_with_mode()
        equity = mi.get('equity', 0); free = mi.get('margin_free', 0)
        if equity <= 0 or free <= 0: return 0.0
        lev = leverage if leverage else state.leverages.get(coin, config.DEFAULT_LEVERAGE)
        lev = max(1, min(config.MAX_LEVERAGE_HARD, lev))
        sl_dist_pct = abs(price-sl_price)/price if price > 0 else 0
        if sl_dist_pct < 0.003: sl_dist_pct = 0.02
        if sl_dist_pct > 0.10: sl_dist_pct = 0.05
        risk_usd = equity * config.get_risk_pct(coin)
        fees = equity * (2*config.FEE_RATE)
        risk_after = risk_usd - fees
        if risk_after <= 0: return 0.0
        pos_value_usd = risk_after / sl_dist_pct
        req_margin = pos_value_usd / lev
        if req_margin > free:
            pos_value_usd = pos_value_usd * (free*0.95/req_margin)
        if pos_value_usd < config.MIN_TRADE_SIZE_USD: return 0.0
        size = pos_value_usd / price
        return max(round(size, 8), 0.00000001)
    except Exception as e:
        logger.error(f"size {coin}: {e}"); return 0.0

# ============================================================
# PARTIAL TP STRATEGY
# ============================================================
class PartialTPStrategy:
    def __init__(self):
        self.f1 = config.PARTIAL_TP_FRACTION_1
        self.f2 = config.PARTIAL_TP_FRACTION_2
        self.f3 = max(0.0, 1.0 - self.f1 - self.f2)
        self.l1 = config.PARTIAL_TP_LEVEL_1
        self.l2 = config.PARTIAL_TP_LEVEL_2

    def compute_prices(self, entry, tp, side):
        return compute_partial_tp_prices(entry, tp, side, self.l1, self.l2)

    def place_all(self, coin, posid, side, total_size, leverage, entry, tp):
        tp1, tp2, tp3 = self.compute_prices(entry, tp, side)
        if tp1 is None: return []
        placed = []
        for frac, price in [(self.f1, tp1), (self.f2, tp2), (self.f3, tp3)]:
            size = total_size * frac
            if size < 1e-10: continue
            ok, txid = place_reduce_only_take_profit(coin, side, size, leverage, price, posid)
            if ok:
                placed.append({"level": frac, "price": price, "size": size, "txid": txid, "filled": False})
        return placed

partial_tp_strategy = PartialTPStrategy()

# ============================================================
# TRADE EXECUTION
# ============================================================
def place_trade(coin, side, size, tp, sl, leverage, entry_reason="",
                triangle_bar_offset=0, fictive_sl=0.0, entry_ref=0.0, gf_line=0.0,
                sl_source="SMC_ZONE"):
    price = kraken.get_price(coin)
    if not price: return False
    mode = trading_mode_manager.get_mode()

    # 1. Market entry
    ok, result = place_market_order_with_mode(coin, side, size, leverage)
    if not ok:
        logger.error(f"Market order failed for {coin}: {result}")
        return False
    posid = result

    # 2. Reduce-only SL (full size)
    sl_ok, sl_txid = place_reduce_only_stop_loss(coin, side, size, leverage, sl, posid)
    if not sl_ok:
        logger.warning(f"SL placement failed for {coin}: {sl_txid}")
        sl_txid = None

    # 3. Three reduce-only partial TPs
    partials = partial_tp_strategy.place_all(coin, posid, side, size, leverage, price, tp)

    # 4. Track in state
    tp1, tp2, tp3 = partial_tp_strategy.compute_prices(price, tp, side)
    with state._lock:
        state.live_trades[posid] = {
            "posid": posid, "coin": coin, "side": side,
            "size": size, "initial_size": size, "entry": price,
            "entry_time": get_now_aware(), "tp": tp, "sl": sl,
            "leverage": leverage, "trading_mode": mode,
            "entry_reason": entry_reason, "triangle_bar_offset": triangle_bar_offset,
            "fictive_sl": fictive_sl, "entry_ref": entry_ref, "gf_line": gf_line,
            "sl_source": sl_source, "sl_txid": sl_txid,
            "partials": partials,
            "tp1_price": tp1, "tp2_price": tp2, "tp3_price": tp3,
        }

    # 5. Email
    send_trade_alert(coin, side, price, sl, tp, size*price, leverage,
                     entry_reason, triangle_bar_offset, tp1 or 0, tp2 or 0, mode)

    logger.info(f"OPEN {side} {coin} @ ${price:.4f} | size={size:.8f} | lev={leverage}x")
    logger.info(f"  SL(RO)=${sl:.4f} ({sl_source}) | TP=${tp:.4f}")
    logger.info(f"  PARTIAL TPs: {config.partial_tp_summary()}")
    return True

def close_trade(posid, reason="MANUAL"):
    with state._lock:
        if posid not in state.live_trades:
            return False
        trade = state.live_trades[posid]
        coin = trade["coin"]; side = trade["side"]; entry = trade["entry"]
        size = trade["size"]; leverage = trade["leverage"]
        mode = trade.get("trading_mode", "LIVE")
        try:
            exit_price = kraken.get_price(coin) or entry

            # Cancel SL and any remaining partials (best-effort)
            if not trading_mode_manager.is_paper():
                if trade.get("sl_txid"):
                    try: kraken.cancel_order(trade["sl_txid"])
                    except Exception as e: logger.warning(f"cancel SL {coin}: {e}")
                for p in trade.get("partials", []):
                    if not p.get("filled") and p.get("txid"):
                        try: kraken.cancel_order(p["txid"])
                        except Exception as e: logger.warning(f"cancel partial {coin}: {e}")

            # EXCHANGE_CLOSED => exchange is already flat: no market order.
            if reason == "EXCHANGE_CLOSED":
                logger.info(f"close_trade {coin}: exchange already flat, skipping market order")
            elif trading_mode_manager.is_paper():
                paper_engine.close_position(posid, reason)
            else:
                close_side = "sell" if side == "LONG" else "buy"
                ok, err = place_market_order_with_mode(coin, close_side, size, leverage)
                if not ok:
                    logger.error(f"close_trade {coin}: market order failed: {err}")
                    return False

            if side == "LONG":
                gp = (exit_price - entry) * size
            else:
                gp = (entry - exit_price) * size
            fee = (entry * size + exit_price * size) * config.FEE_RATE
            net = gp - fee
            pnl_pct = (net / (entry * size)) * 100 if entry * size > 0 else 0
            if net > 0:
                state.wins_total += 1
            else:
                state.losses_total += 1
            state.update_balance(net)
            state.closed_trades.insert(0, {
                "entry_time": trade.get("entry_time", get_now_aware()).strftime("%H:%M:%S"),
                "exit_time": get_now_aware().strftime("%H:%M:%S"),
                "coin": coin, "side": side, "entry": entry, "exit": exit_price,
                "pnl": net, "pnl_percent": pnl_pct,
                "reason": reason, "leverage": leverage,
                "risk_percent": config.RISK_PER_TRADE_PCT,
                "tp_dist_pct": trade.get("entry_reason", ""),
                "triangle_bar_offset": trade.get("triangle_bar_offset", 0),
                "sl_source": trade.get("sl_source", ""),
                "tp_source": "RR_FIXED",
                "fictive_sl": trade.get("fictive_sl", 0),
                "entry_ref": trade.get("entry_ref", 0),
                "trading_mode": mode,
                "partial_pnl": trade.get("partial_pnl", 0),
                "partial_count": trade.get("partial_count", 0),
            })
            state.closed_trades = state.closed_trades[:100]
            send_close_alert(coin, side, entry, exit_price, net, pnl_pct, reason, mode)
            try:
                db.log_trade((trade["entry_time"].isoformat(), get_now_aware().isoformat(),
                              coin, side, entry, exit_price, size, entry * size,
                              net, pnl_pct, fee, reason, 0, leverage,
                              trade.get("sl_txid"), trade.get("sl_source"), "RR_FIXED",
                              config.RISK_PER_TRADE_PCT, 0, trade.get("triangle_bar_offset", 0),
                              trade.get("fictive_sl", 0), trade.get("entry_ref", 0),
                              trade.get("gf_line", 0), mode, trade.get("partial_pnl", 0),
                              trade.get("partial_count", 0)))
            except Exception as e:
                logger.error(f"DB log close: {e}")
            del state.live_trades[posid]
            logger.info(f"CLOSE {coin} {side} @ ${exit_price:.4f} | "
                        f"PnL=${net:+.4f} ({pnl_pct:+.2f}%) | {reason}")
            return True
        except Exception as e:
            logger.exception(f"close_trade {coin}: {e}")
            return False

# ============================================================
# LIVE POSITION RECONCILIATION LOOP
# ============================================================
def reconcile_live_positions_loop():
    """Poll OpenOrders/OpenPositions to detect partial fills and closures."""
    while not is_shutdown_requested():
        try:
            if not trading_mode_manager.is_paper() and kraken.has_keys:
                _reconcile_live()
        except Exception as e:
            logger.error(f"reconcile: {e}")
        time.sleep(20)

def _reconcile_live():
    open_orders = kraken.get_open_orders()
    open_positions = kraken.get_open_positions()

    # API failure => skip iteration. Do NOT treat as "flat".
    if open_orders is None or open_positions is None:
        logger.debug("reconcile: skipping iteration (exchange query failed)")
        return

    position_coins = set()
    for p in open_positions.values():
        coin = kraken.get_coin_from_pair(p.get('pair', ''))
        if coin:
            position_coins.add(coin)

    with state._lock:
        for posid in list(state.live_trades.keys()):
            trade = state.live_trades[posid]
            coin = trade["coin"]

            # 1. Partial TP fills
            for p in trade.get("partials", []):
                if p.get("filled"):
                    continue
                if p.get("txid") and p["txid"] not in open_orders:
                    p["filled"] = True
                    entry = trade["entry"]; price = p["price"]; sz = p["size"]
                    if trade["side"] == "LONG":
                        gp = (price - entry) * sz
                    else:
                        gp = (entry - price) * sz
                    fee = (entry * sz + price * sz) * config.FEE_RATE
                    net = gp - fee
                    trade["partial_pnl"] = trade.get("partial_pnl", 0) + net
                    trade["partial_count"] = trade.get("partial_count", 0) + 1
                    trade["size"] = max(0.0, trade["size"] - sz)
                    state.update_balance(net)
                    logger.info(f"{coin}: partial filled @ ${price:.4f}, PnL ${net:+.4f}")

            # 2. Position still open on the exchange?
            if coin in position_coins:
                trade.pop("_reconcile_attempts", None)
                continue

            # Position is gone. Guard against infinite loop.
            attempts = trade.get("_reconcile_attempts", 0) + 1
            trade["_reconcile_attempts"] = attempts

            if attempts > 5:
                logger.error(f"{coin}: reconcile failed {attempts}x, force local close")
                if not trading_mode_manager.is_paper():
                    if trade.get("sl_txid"):
                        try: kraken.cancel_order(trade["sl_txid"])
                        except Exception as e: logger.warning(f"force-close cancel SL {coin}: {e}")
                    for p in trade.get("partials", []):
                        if not p.get("filled") and p.get("txid"):
                            try: kraken.cancel_order(p["txid"])
                            except Exception as e: logger.warning(f"force-close cancel partial {coin}: {e}")
                state.live_trades.pop(posid, None)
                continue

            logger.info(f"{coin}: position gone from exchange -> reconciling close "
                        f"(attempt {attempts})")
            try:
                close_trade(posid, "EXCHANGE_CLOSED")
            except Exception as e:
                logger.exception(f"reconcile close {coin}: {e}")

# ============================================================
# SIGNAL LOOP (Fluid5d_HTF strategy)
# ============================================================
def signal_loop():
    logger.info("Signal loop started (Fluid5d_HTF v200 strategy)")

    def prefetch(coin):
        try:
            df_1h = kraken.get_ohlc(coin, config.TIMEFRAME_1H, 500)
            df_4h = kraken.get_ohlc(coin, config.TIMEFRAME_4H, 500)
            return df_1h, df_4h
        except Exception as e:
            logger.debug(f"prefetch {coin}: {e}"); return None, None

    while not is_shutdown_requested():
        try:
            if not state.is_trading_enabled:
                time.sleep(60); continue

            # Daily reset
            now = get_now_aware()
            if now.date() != state.daily_reset_time.date():
                state.daily_pnl = 0.0; state.daily_reset_time = now
                if trading_mode_manager.is_paper(): paper_engine.daily_pnl = 0.0
                logger.info("Daily PnL reset")

            if len(state.live_trades) >= config.MAX_OPEN_POSITIONS:
                time.sleep(45); continue

            for coin in config.BASE_COINS:
                try:
                    df_1h, df_4h = prefetch(coin)
                    if df_1h is None or len(df_1h) < 60:
                        continue
                    analysis = analyse_entry_1h(df_1h, coin=coin, df_4h=df_4h)
                    if not analysis.get("ok"): continue

                    with state._lock:
                        state.market_analysis[coin] = {
                            "price": analysis.get("price", 0),
                            "gf_line": analysis.get("gf_line", 0),
                            "gf_is_up": analysis.get("gf_is_up", False),
                            "utbot_stop": analysis.get("utbot_stop", 0),
                            "utbot_is_long": analysis.get("utbot_is_long", False),
                            "wt1": analysis.get("wt1_now", 0),
                            "wt2": analysis.get("wt2_now", 0),
                            "wt_bull": analysis.get("wt_bull", False),
                            "wt_bear": analysis.get("wt_bear", False),
                            "htf_direction": analysis.get("htf_direction", 0),
                            "htf_available": analysis.get("htf_available", False),
                            "htf_ema50": analysis.get("htf_ema50"),
                            "long_triangle": analysis.get("long_triangle", False),
                            "short_triangle": analysis.get("short_triangle", False),
                            "triangle_bar_long": analysis.get("triangle_bar_long"),
                            "triangle_bar_short": analysis.get("triangle_bar_short"),
                            "long_entry": analysis.get("long_entry", False),
                            "short_entry": analysis.get("short_entry", False),
                            "entry_long_zone": analysis.get("entry_long_zone"),
                            "entry_short_zone": analysis.get("entry_short_zone"),
                            "long_tp_ref": analysis.get("long_tp_ref"),
                            "short_tp_ref": analysis.get("short_tp_ref"),
                            "long_sl_source": analysis.get("long_sl_source"),
                            "short_sl_source": analysis.get("short_sl_source"),
                            "zones_count": analysis.get("zones_count", 0),
                        }

                    # Already has a position for this coin?
                    has_pos = False
                    with state._lock:
                        for t in state.live_trades.values():
                            if t.get("coin") == coin: has_pos = True; break
                    if has_pos: continue

                    long_entry = analysis.get("long_entry", False)
                    short_entry = analysis.get("short_entry", False)
                    if not (long_entry or short_entry): continue

                    # Cooldown / daily stop / max positions
                    can, reason = state.can_trade(coin)
                    if not can:
                        logger.info(f"{coin}: skip signal - {reason}")
                        continue

                    price = kraken.get_price(coin)
                    if not price or price <= 0: continue
                    leverage = state.leverages.get(coin, config.DEFAULT_LEVERAGE)

                    side = "LONG" if long_entry else "SHORT"
                    sl, sl_src, tp, fictive_sl, entry_ref, entry_reason = \
                        derive_sl_tp(coin, side, price, analysis, df_1h, manual=False)
                    if sl is None:
                        logger.info(f"{coin}: {side} skip - {sl_src}")
                        continue
                    triangle_bar_offset = analysis.get("triangle_bar_long" if side == "LONG"
                                                       else "triangle_bar_short", 0) or 0
                    size = calculate_position_size(coin, price, sl, leverage)
                    if size <= 0:
                        logger.info(f"{coin}: size=0, skip"); continue

                    if place_trade(coin, side, size, tp, sl, leverage, entry_reason,
                                    triangle_bar_offset, fictive_sl, entry_ref,
                                    analysis.get("gf_line", 0), sl_src):
                        state.record_trade(coin)
                        logger.info(f"AUTO {side} {coin} @ ${price:.4f} | "
                                    f"SL=${sl:.4f} ({sl_src}) | TP=${tp:.4f}")
                except Exception as e:
                    logger.error(f"signal {coin}: {e}")

            state.save_state()
        except Exception as e:
            logger.error(f"signal_loop: {e}")
        time.sleep(45)

# ============================================================
# DASHBOARD (retained from STDFN41)
# ============================================================
def create_coin_card(coin):
    return html.Div([
        html.H4(coin, style={"color": "#00ff88", "textAlign": "center", "marginBottom": "8px"}),
        html.Div([
            html.Label("LEV:", style={"color": "#ffaa44", "fontSize": "11px", "marginRight": "6px"}),
            dcc.Slider(id={"type": "lev_slider", "index": coin},
                       min=1, max=config.MAX_LEVERAGE_HARD, step=1,
                       value=state.leverages.get(coin, config.DEFAULT_LEVERAGE),
                       marks={i: f"{i}x" for i in range(1, config.MAX_LEVERAGE_HARD+1)},
                       tooltip={"placement": "bottom", "always_visible": True}),
        ], style={"margin": "8px 0"}),
        html.Div([
            html.Button("🔼 LONG", id={"type":"long_btn","index":coin}, n_clicks=0,
                       style={"backgroundColor":"#2ecc71","color":"white","fontWeight":"bold",
                              "margin":"2px","width":"80px"}),
            html.Button("🔽 SHORT", id={"type":"short_btn","index":coin}, n_clicks=0,
                       style={"backgroundColor":"#e74c3c","color":"white","fontWeight":"bold",
                              "margin":"2px","width":"80px"}),
            html.Button("❌ CLOSE", id={"type":"close_btn","index":coin}, n_clicks=0,
                       style={"backgroundColor":"#f39c12","color":"white","fontWeight":"bold",
                              "margin":"2px","width":"80px"}),
        ], style={"textAlign":"center"}),
        html.Div(id={"type":"info","index":coin},
                 style={"color":"#88ff88","fontSize":"11px","marginTop":"6px","textAlign":"center"}),
        html.Div(id={"type":"signal","index":coin},
                 style={"color":"#00ffff","fontSize":"11px","marginTop":"4px","textAlign":"center",
                        "fontWeight":"bold","minHeight":"40px"}),
    ], style={"border":"1px solid #444","margin":"6px","padding":"10px","width":"320px",
              "backgroundColor":"#1a1a2e","display":"inline-block","verticalAlign":"top",
              "borderRadius":"8px"})

app = dash.Dash(__name__, suppress_callback_exceptions=True)

app.layout = html.Div([
    html.Div([
        html.H1("Kraken Fluid5d_HTF Bot v1.0", style={"color":"#00ff88","display":"inline-block"}),
        html.Div(id="mode_status", style={"display":"inline-block","marginLeft":"20px",
                                           "fontSize":"18px","fontWeight":"bold"}),
    ], style={"textAlign":"center"}),
    html.H3("UT Bot(2,1) + WaveTrend(10/21) + SMC Lite + 4H EMA50 | "
            "Entry op UT Bot-cross op gesloten 1H-bar | SL uit SMC-zone-keten | "
            "TP = 1.5R | Partial TPs: 50%@50% / 25%@75% / 25%@TP",
            style={"color":"cyan","textAlign":"center","fontSize":"13px"}),
    html.H3(f"PARTIAL TPs: {config.partial_tp_summary()} | RR=1:{config.RISK_REWARD}",
            style={"color":"#ffaa44","textAlign":"center","fontSize":"12px"}),
    html.Div([
        html.Button("📝 PAPER", id="paper_btn", n_clicks=0,
                   style={"backgroundColor":"#3498db","color":"white","fontWeight":"bold",
                          "padding":"10px 20px","margin":"5px","borderRadius":"6px"}),
        html.Button("💰 LIVE", id="live_btn", n_clicks=0,
                   style={"backgroundColor":"#e74c3c","color":"white","fontWeight":"bold",
                          "padding":"10px 20px","margin":"5px","borderRadius":"6px"}),
        html.Button("🔄 RESET PAPER", id="reset_btn", n_clicks=0,
                   style={"backgroundColor":"#f39c12","color":"white","fontWeight":"bold",
                          "padding":"10px 20px","margin":"5px","borderRadius":"6px"}),
    ], style={"textAlign":"center"}),
    html.Hr(),
    html.Div([
        html.Div(id="portfolio_card", style={"backgroundColor":"#1a472a","padding":"12px",
                                             "borderRadius":"8px","display":"inline-block",
                                             "margin":"8px","minWidth":"280px"}),
        html.Div(id="stats_card", style={"backgroundColor":"#1a1a2e","padding":"12px",
                                          "borderRadius":"8px","display":"inline-block",
                                          "margin":"8px","minWidth":"250px"}),
    ], style={"textAlign":"center"}),
    html.Hr(),
    html.Div([create_coin_card(c) for c in config.BASE_COINS],
             style={"display":"flex","flexWrap":"wrap","justifyContent":"center"}),
    html.Hr(),
    html.H3("Open Positions", style={"color":"white"}),
    DataTable(id="open_table",
              columns=[
                  {"name":"Time","id":"entry_time"},{"name":"Coin","id":"coin"},
                  {"name":"Side","id":"side"},{"name":"Entry","id":"entry"},
                  {"name":"Size","id":"size"},{"name":"SL","id":"sl"},
                  {"name":"SL Source","id":"sl_source"},
                  {"name":"Fictive SL","id":"fictive"},
                  {"name":"TP1 (50%)","id":"tp1"},{"name":"TP2 (75%)","id":"tp2"},
                  {"name":"TP3 (fixed)","id":"tp"},
                  {"name":"UT bar","id":"tri"},{"name":"Lev","id":"lev"},
                  {"name":"uPnL","id":"upnl"},{"name":"Partials","id":"partials"},
                  {"name":"Mode","id":"mode"},
              ],
              style_cell={"backgroundColor":"#111","color":"white","textAlign":"center","fontSize":"11px"},
              style_header={"backgroundColor":"#333","color":"white","fontWeight":"bold","fontSize":"11px"},
              page_size=10),
    html.H3("Closed Trades", style={"color":"white","marginTop":"20px"}),
    DataTable(id="closed_table",
              columns=[
                  {"name":"Entry","id":"entry_time"},{"name":"Exit","id":"exit_time"},
                  {"name":"Coin","id":"coin"},{"name":"Side","id":"side"},
                  {"name":"Entry","id":"entry"},{"name":"Exit","id":"exit"},
                  {"name":"PnL","id":"pnl"},{"name":"PnL%","id":"pnl_percent"},
                  {"name":"Reason","id":"reason"},{"name":"Lev","id":"leverage"},
                  {"name":"Partial PnL","id":"partial_pnl"},
                  {"name":"Mode","id":"trading_mode"},
              ],
              style_cell={"backgroundColor":"#111","color":"white","textAlign":"center","fontSize":"11px"},
              style_header={"backgroundColor":"#333","color":"white","fontWeight":"bold","fontSize":"11px"},
              page_size=15),
    dcc.Interval(id="refresh", interval=10000),
])

# ============================================================
# DASHBOARD CALLBACKS
# ============================================================
@app.callback(Output("mode_status", "children"),
              Input("paper_btn","n_clicks"), Input("live_btn","n_clicks"),
              prevent_initial_call=True)
def switch_mode(p, l):
    ctx = dash.callback_context
    if not ctx.triggered: raise PreventUpdate
    btn = ctx.triggered[0]["prop_id"].split(".")[0]
    if btn == "paper_btn": trading_mode_manager.set_mode("PAPER")
    elif btn == "live_btn": trading_mode_manager.set_mode("LIVE")
    return f"Mode: {trading_mode_manager.get_mode()}"

@app.callback(Output("reset_btn","children"),
              Input("reset_btn","n_clicks"), prevent_initial_call=True)
def reset_paper(n):
    if n:
        paper_engine.reset()
        with state._lock:
            state.closed_trades = []; state.wins_total = 0
            state.losses_total = 0; state.total_pnl = 0.0
            state.daily_pnl = 0.0; state.live_trades.clear()
        return "✅ RESET"
    return "🔄 RESET PAPER"

@app.callback(
    Output("portfolio_card","children"),
    Output("stats_card","children"),
    Output("open_table","data"),
    Output("closed_table","data"),
    Input("refresh","n_intervals"))
def update_dashboard(_):
    p = state.update_portfolio(force=True)
    eq = p.get('equity',0); bal = p.get('balance',0)
    mode = trading_mode_manager.get_mode()
    if mode == "PAPER":
        dp = paper_engine.get_daily_pnl(); tp = paper_engine.get_total_pnl()
        wr = state.update_global_stats(); dd = paper_engine.get_drawdown()
    else:
        dp = state.daily_pnl; tp = state.total_pnl
        wr = state.update_global_stats(); dd = state.current_drawdown
    pf_card = html.Div([
        html.H4("💰 PORTFOLIO", style={"color":"white"}),
        html.P(f"Equity: ${eq:,.2f}", style={"color":"#00ff88"}),
        html.P(f"Balance: ${bal:,.2f}", style={"color":"#aaa"}),
    ])
    st_card = html.Div([
        html.H4("📊 STATS", style={"color":"white"}),
        html.P(f"Winrate: {wr:.1f}%", style={"color":"#88ff88"}),
        html.P(f"Total PnL: ${tp:+,.4f}", style={"color":"#ffaa44"}),
        html.P(f"Daily PnL: ${dp:+,.4f}", style={"color":"#ffaa44"}),
        html.P(f"Drawdown: {dd:.1%}", style={"color":"#ff8888"}),
    ])
    open_rows = []
    for posid, t in state.live_trades.items():
        cp = kraken.get_price(t["coin"]) or t["entry"]
        upl = (cp-t["entry"])*t["size"] if t["side"]=="LONG" else (t["entry"]-cp)*t["size"]
        filled = sum(1 for p in t.get("partials",[]) if p.get("filled"))
        open_rows.append({
            "entry_time": t.get("entry_time", get_now_aware()).strftime("%H:%M:%S"),
            "coin": t["coin"], "side": t["side"],
            "entry": f"${t['entry']:.4f}",
            "size": f"{t['size']:.8f}",
            "sl": f"${t.get('sl',0):.4f}",
            "sl_source": t.get("sl_source",""),
            "fictive": f"${t.get('fictive_sl',0):.4f}",
            "tp1": f"${t.get('tp1_price',0):.4f}" if t.get('tp1_price') else "-",
            "tp2": f"${t.get('tp2_price',0):.4f}" if t.get('tp2_price') else "-",
            "tp": f"${t.get('tp',0):.4f}",
            "tri": f"{t.get('triangle_bar_offset',0)}b",
            "lev": f"{t['leverage']}x",
            "upnl": f"${upl:+.4f}",
            "partials": f"{filled}/{len(t.get('partials',[]))}",
            "mode": t.get("trading_mode","LIVE"),
        })
    closed_rows = [{
        "entry_time": t.get("entry_time",""), "exit_time": t.get("exit_time",""),
        "coin": t.get("coin",""), "side": t.get("side",""),
        "entry": f"${t.get('entry',0):.4f}", "exit": f"${t.get('exit',0):.4f}",
        "pnl": f"${t.get('pnl',0):+.4f}",
        "pnl_percent": f"{t.get('pnl_percent',0):+.2f}%",
        "reason": t.get("reason",""), "leverage": f"{t.get('leverage',1)}x",
        "partial_pnl": f"${t.get('partial_pnl',0):.4f}",
        "trading_mode": t.get("trading_mode",""),
    } for t in state.closed_trades[:40]]
    return pf_card, st_card, open_rows, closed_rows

@app.callback(Output({"type":"lev_slider","index":MATCH},"value"),
              Input({"type":"lev_slider","index":MATCH},"value"),
              prevent_initial_call=True)
def set_leverage(v):
    if v is None: raise PreventUpdate
    coin = dash.callback_context.triggered[0]["prop_id"].split('"')[3]
    if coin in state.leverages:
        state.leverages[coin] = int(v); state.save_state()
        return v
    raise PreventUpdate

@app.callback(
    Output({"type":"info","index":MATCH},"children"),
    Output({"type":"signal","index":MATCH},"children"),
    Input({"type":"long_btn","index":MATCH},"n_clicks"),
    Input({"type":"short_btn","index":MATCH},"n_clicks"),
    Input({"type":"close_btn","index":MATCH},"n_clicks"),
    State({"type":"info","index":MATCH},"id"),
    prevent_initial_call=True)
def manual_action(lc, sc, cc, state_id):
    ctx = dash.callback_context
    if not ctx.triggered: raise PreventUpdate
    button = ctx.triggered[0]["prop_id"]
    coin = state_id["index"] if state_id else "ETH"

    if "long_btn" in button or "short_btn" in button:
        side = "LONG" if "long_btn" in button else "SHORT"
        price = kraken.get_price(coin)
        if not price: return "No price", ""
        df_1h = kraken.get_ohlc(coin, config.TIMEFRAME_1H, 500)
        df_4h = kraken.get_ohlc(coin, config.TIMEFRAME_4H, 500)
        if df_1h is None: return "No 1H data", ""
        analysis = analyse_entry_1h(df_1h, coin=coin, df_4h=df_4h)
        if not analysis.get("ok"): return "Analysis failed", ""
        leverage = state.leverages.get(coin, config.DEFAULT_LEVERAGE)
        sl, sl_src, tp, fictive_sl, entry_ref, reason = \
            derive_sl_tp(coin, side, price, analysis, df_1h, manual=True)
        if sl is None: return sl_src, ""
        size = calculate_position_size(coin, price, sl, leverage)
        if size <= 0: return "Size=0", ""
        if place_trade(coin, side, size, tp, sl, leverage, reason, 0,
                       fictive_sl, entry_ref, analysis.get("gf_line",0), sl_src):
            state.record_trade(coin)
            return f"✅ {side} opened @ ${price:.4f}", f"SL=${sl:.4f} | TP=${tp:.4f} | {sl_src}"
        return f"❌ {side} failed", ""

    elif "close_btn" in button:
        found = False
        with state._lock:
            for posid, t in list(state.live_trades.items()):
                if t["coin"] == coin:
                    close_trade(posid, "MANUAL_CLOSE"); found = True
        return f"{'✅ Closed' if found else 'No position'} {coin}", ""
    return dash.no_update, dash.no_update

@app.callback(
    Output({"type":"info","index":MATCH},"children", allow_duplicate=True),
    Input("refresh","n_intervals"),
    State({"type":"info","index":MATCH},"id"),
    prevent_initial_call=True)
def update_coin_display(_, state_id):
    coin = state_id["index"] if state_id else "ETH"
    a = state.market_analysis.get(coin, {})
    if not a: return "⏳ waiting for analysis..."
    price = a.get("price", 0)
    stop = a.get("utbot_stop", 0)
    is_long = a.get("utbot_is_long", False)
    ut_pos = "LONG" if is_long else "SHORT"
    wt_bull = a.get("wt_bull", False)
    wt = "bullish" if wt_bull else ("bearish" if a.get("wt_bear") else "neutral")
    htf_dir = a.get("htf_direction", 0)
    htf = "↑" if htf_dir > 0 else ("↓" if htf_dir < 0 else "→")
    tri_l = "▲" if a.get("long_triangle") else "△"
    tri_s = "▼" if a.get("short_triangle") else "▽"
    bar_l = a.get("triangle_bar_long") or "-"
    bar_s = a.get("triangle_bar_short") or "-"
    l_entry = "✅" if a.get("long_entry") else "no"
    s_entry = "✅" if a.get("short_entry") else "no"
    return (f"${price:.4f} | UT Bot stop=${stop:.4f} ({ut_pos}) | WT={wt}\n"
            f"4H EMA50:{htf} | UT: {tri_l}@{bar_l} {tri_s}@{bar_s} | L:{l_entry} S:{s_entry}")

@app.callback(
    Output({"type":"signal","index":MATCH},"children", allow_duplicate=True),
    Input("refresh","n_intervals"),
    State({"type":"info","index":MATCH},"id"),
    prevent_initial_call=True)
def update_coin_signal(_, state_id):
    coin = state_id["index"] if state_id else "ETH"
    a = state.market_analysis.get(coin, {})
    if not a: return ""
    zl = a.get("entry_long_zone"); zs = a.get("entry_short_zone")
    parts = []
    if zl: parts.append(f"DEMAND: ${zl.bottom:.4f}-${zl.top:.4f}")
    if zs: parts.append(f"SUPPLY: ${zs.bottom:.4f}-${zs.top:.4f}")
    ltp = a.get("long_tp_ref"); stp = a.get("short_tp_ref")
    if ltp: parts.append(f"L-TP: ${ltp:.4f}")
    if stp: parts.append(f"S-TP: ${stp:.4f}")
    zc = a.get("zones_count", 0)
    parts.append(f"zones:{zc}")
    return " | ".join(parts)

# ============================================================
# MAIN
# ============================================================
def graceful_shutdown(signum=None, frame=None):
    logger.info("Shutdown...")
    request_shutdown()
    if not trading_mode_manager.is_paper():
        try:
            for posid in list(state.live_trades.keys()):
                close_trade(posid, "SHUTDOWN")
        except Exception as e: logger.error(f"shutdown close: {e}")
    kraken.shutdown_websocket()
    state.save_state()
    logger.info("Shutdown complete")
    sys.exit(0)

signal.signal(signal.SIGINT, graceful_shutdown)
signal.signal(signal.SIGTERM, graceful_shutdown)
atexit.register(graceful_shutdown)

def main():
    print("=" * 70)
    print("  KRAKEN FLUID5D_HTF BOT v1.0")
    print("  UT Bot(2,1) + WaveTrend(10/21) + SMC Lite + 4H EMA50")
    print("  Entry on UT Bot cross (closed 1H bar) | SL zone chain | TP 1.5R")
    print("=" * 70)

    logger.info("Starting Kraken Fluid5d_HTF bot")

    threading.Thread(target=kraken.start_websocket, daemon=True).start()
    logger.info("WebSocket thread started")

    def paper_check():
        while not is_shutdown_requested():
            if trading_mode_manager.is_paper():
                try: paper_engine.check_reduce_only_orders()
                except Exception as e: logger.error(f"paper check: {e}")
            time.sleep(1)
    threading.Thread(target=paper_check, daemon=True).start()

    threading.Thread(target=reconcile_live_positions_loop, daemon=True).start()

    state.load_state()
    state.load_closed_from_db()

    threading.Thread(target=signal_loop, daemon=True).start()

    time.sleep(2)

    print(f"""
╔══════════════════════════════════════════════════════════════════╗
║  KRAKEN FLUID5D_HTF BOT v1.0 - STARTED                           ║
╠══════════════════════════════════════════════════════════════════╣
║  Strategy (1H, last closed bar):                                 ║
║    LONG : UT Bot BUY + WT bullish + 4H EMA50 up + demand zone    ║
║    SHORT: UT Bot SELL + WT bearish + 4H EMA50 down + supply zone ║
║  SL: SMC zone -> pullback -> swing chain (min 0.3xATR)           ║
║  TP: 1:{config.RISK_REWARD} van risico | TP1 >= 1.5x roundtrip   ║
║    {config.partial_tp_summary():<60} ║
║  Coins: {', '.join(config.BASE_COINS):<55}║
║  Mode: {trading_mode_manager.get_mode():<56}║
║  WebSocket: {'✅ connected' if kraken.ws_connected else '⚠️  reconnecting':<49}║
╚══════════════════════════════════════════════════════════════════╝
    """)

    logger.info("Dashboard on http://localhost:8060")
    try:
        app.run(host="0.0.0.0", port=8060, debug=False, use_reloader=False)
    except Exception as e:
        logger.error(f"Dashboard: {e}")
    finally:
        graceful_shutdown()

if __name__ == "__main__":
    main()
