"""
Bitvavo SPOT bot - Fluid5d_HTF v200 strategy.

Strategy: FluidTrades SMC Lite zones + UT Bot Alerts (Key Value 2, ATR 1)
+ Enhanced WaveTrend (10/21) + 4H EMA50 trend filter.
The retained Bitvavo dashboard uses the same analysis for its charts and
status panels. Only spot LONG positions can be opened; shorts, margin and
leverage are disabled in every order path.
"""

import socket as _socket_mod

_orig_gai = _socket_mod.getaddrinfo
def _ipv4_only_gai(host, port, family=0, type=0, proto=0, flags=0):
    try:
        return _orig_gai(host, port, _socket_mod.AF_INET, type, proto, flags)
    except Exception:
        return _orig_gai(host, port, family, type, proto, flags)
_socket_mod.getaddrinfo = _ipv4_only_gai

_orig_create_conn = _socket_mod.create_connection
def _ipv4_create_connection(address, *args, **kwargs):
    host, port = address[0], address[1]
    try:
        return _orig_create_conn((host, port, 0, 0), *args, **kwargs)
    except Exception:
        return _orig_create_conn(address, *args, **kwargs)
_socket_mod.create_connection = _ipv4_create_connection

import os
import sys
import io
import time
import json
import base64
import logging
import threading
import traceback
import warnings
from datetime import datetime, timezone, timedelta
from dataclasses import dataclass, asdict
from typing import Optional, List, Dict, Tuple, Any

import numpy as np
import pandas as pd

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

try:
    from zoneinfo import ZoneInfo
    AMS_TZ = ZoneInfo("Europe/Amsterdam")
except Exception:
    AMS_TZ = timezone(timedelta(hours=1))

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    print("Installeer python-dotenv: pip install python-dotenv")
    sys.exit(1)

try:
    import requests
except ImportError:
    print("Installeer requests: pip install requests")
    sys.exit(1)

try:
    import websocket
    from websocket import WebSocketApp
    HAS_WEBSOCKET = True
except ImportError:
    websocket = None
    WebSocketApp = None
    HAS_WEBSOCKET = False

import dash
from dash import dcc, html, dash_table
from dash.dependencies import Input, Output, State

try:
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    HAS_PLOTLY = True
except Exception:
    go = None
    make_subplots = None
    HAS_PLOTLY = False

warnings.filterwarnings("ignore")

for _name in ("websocket", "websocket-client", "websockets", "werkzeug", "dash", "urllib3"):
    logging.getLogger(_name).setLevel(logging.CRITICAL)


_MPL_LOCK = threading.RLock()


class _AMSFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):
        dt = datetime.fromtimestamp(record.created, tz=AMS_TZ)
        return dt.strftime(datefmt or "%H:%M:%S")


_handler = logging.StreamHandler()
_handler.setFormatter(_AMSFormatter(fmt="%(asctime)s | %(levelname)s | %(message)s",
                                     datefmt="%H:%M:%S"))
logging.basicConfig(level=logging.INFO, handlers=[_handler])

log = logging.getLogger("bot-v48-bitvavo-spot-stdfn45d3")
log.setLevel(logging.INFO)


def ams_now() -> datetime:
    return datetime.now(AMS_TZ)


def ams_str(fmt: str = "%H:%M:%S") -> str:
    return ams_now().strftime(fmt)


# =====================================================================
# CONFIG
# =====================================================================
def _env_clean(name: str, default: str = "") -> str:
    v = os.getenv(name, default)
    if v is None:
        return default
    return v.strip()


def _env_strip_quotes(name: str, default: str = "") -> str:
    v = _env_clean(name, default)
    if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
        v = v[1:-1]
    return v.strip()


BITVAVO_API_KEY    = _env_strip_quotes("BITVAVO_API_KEY", "")
BITVAVO_API_SECRET = _env_strip_quotes("BITVAVO_API_SECRET", "")

_OPERATOR_ID_RAW = _env_clean("BITVAVO_OPERATOR_ID", "12234")
try:
    BITVAVO_OPERATOR_ID = int(_OPERATOR_ID_RAW)
except Exception:
    print(f"[WAARSCHUWING] BITVAVO_OPERATOR_ID='{_OPERATOR_ID_RAW}' ongeldig - val terug op 12234")
    BITVAVO_OPERATOR_ID = 12234

USE_WEBSOCKET = _env_clean("USE_WEBSOCKET", "True").lower() == "true"
STATE_FILE    = _env_clean("STATE_FILE", "bot_state_bitvavo_fluid5d_spot.json")

PAPER_START_USDC = float(_env_clean("PAPER_START_USDC", "150"))

ALLOW_LIVE_SHORT   = False  # Bitvavo spot: shorts zijn niet beschikbaar
RISK_PER_TRADE_PCT = float(_env_clean("RISK_PER_TRADE_PCT", "0.005"))   # v47: 0,5% i.p.v. 1%
MAX_OPEN_POSITIONS = int(_env_clean("MAX_OPEN_POSITIONS", "3"))
DAILY_STOP_LOSS    = float(_env_clean("DAILY_STOP_LOSS", "0.03"))

MAX_RISK_USDC_PER_TRADE = float(_env_clean("MAX_RISK_USDC_PER_TRADE", "0.75"))
MIN_NOTIONAL_USDC       = float(_env_clean("MIN_NOTIONAL_USDC", "6.0"))
FORCE_PAPER_START       = _env_clean("FORCE_PAPER_START", "True").lower() == "true"

# Bitvavo taker fee = 0.25%; round-trip = 0.50%
FEE_RATE_ENV = float(_env_clean("FEE_RATE", "0.0025"))
MIN_NET_PROFIT_PCT_ENV = float(_env_clean("MIN_NET_PROFIT_PCT", "0.0025"))
RISK_REWARD_ENV = float(_env_clean("RISK_REWARD", "1.5"))

# v47 (STDFN45d3/v46-strategie): break-even-SL na TP1 + trailing stop
BE_SL_AFTER_TP1_ENABLED      = _env_clean("BE_SL_AFTER_TP1_ENABLED", "True").lower() == "true"
BE_SL_EXTRA_BUFFER_PCT_ENV   = float(_env_clean("BE_SL_EXTRA_BUFFER_PCT", "0"))
BE_SL_INCLUDE_PROFIT_MARGIN  = _env_clean("BE_SL_INCLUDE_PROFIT_MARGIN", "True").lower() == "true"
BE_SL_MAX_ATTEMPTS           = int(_env_clean("BE_SL_MAX_ATTEMPTS", "5"))

TRAILING_STOP_ENABLED        = _env_clean("TRAILING_STOP_ENABLED", "True").lower() == "true"
TRAILING_STOP_ACTIVATION_PCT = float(_env_clean("TRAILING_STOP_ACTIVATION_PCT", "0.004"))
TRAILING_STOP_DISTANCE_PCT   = float(_env_clean("TRAILING_STOP_DISTANCE_PCT", "0.003"))
TRAILING_STOP_MIN_STEP_PCT   = float(_env_clean("TRAILING_STOP_MIN_STEP_PCT", "0.0005"))

# v47: ATR-trailing (vervangt de vaste afstand indien ATR beschikbaar)
TRAILING_ATR_MULT_ENV        = float(_env_clean("TRAILING_ATR_MULT", "1.5"))
TRAILING_ATR_PERIOD_ENV      = int(_env_clean("TRAILING_ATR_PERIOD", "14"))
TRAILING_DISTANCE_MIN_PCT    = float(_env_clean("TRAILING_DISTANCE_MIN_PCT", "0.002"))
TRAILING_DISTANCE_MAX_PCT    = float(_env_clean("TRAILING_DISTANCE_MAX_PCT", "0.03"))

# v47: time-stop en tegensignaal-exit
TIME_STOP_ENABLED            = _env_clean("TIME_STOP_ENABLED", "True").lower() == "true"
TIME_STOP_BARS_ENV           = int(_env_clean("TIME_STOP_BARS", "10"))     # 10 x 1H-bars
COUNTER_SIGNAL_EXIT_ENABLED  = _env_clean("COUNTER_SIGNAL_EXIT_ENABLED", "True").lower() == "true"

# v47: bar-close gating (repaint-fix)
ENTRY_ONLY_AFTER_CLOSE       = _env_clean("ENTRY_ONLY_AFTER_CLOSE", "True").lower() == "true"
CANDLE_CLOSE_WINDOW_SEC      = int(_env_clean("CANDLE_CLOSE_WINDOW_SEC", "240"))

# Partial-TP in 3 delen (van de ORIGINELE size)
PARTIAL_TP_ENABLED     = _env_clean("PARTIAL_TP_ENABLED", "True").lower() == "true"
PARTIAL_TP_FRACTION_1  = float(_env_clean("PARTIAL_TP_FRACTION_1", "0.50"))
PARTIAL_TP_FRACTION_2  = float(_env_clean("PARTIAL_TP_FRACTION_2", "0.25"))
# v163 (v170/v173): niveaus 25% / 50% van de TP-afstand
PARTIAL_TP_LEVEL_1     = float(_env_clean("PARTIAL_TP_LEVEL_1", "0.25"))
PARTIAL_TP_LEVEL_2     = float(_env_clean("PARTIAL_TP_LEVEL_2", "0.50"))

RESET_DAILY_STOP_ON_START = _env_clean("RESET_DAILY_STOP_ON_START", "True").lower() == "true"

COOLDOWN_SEC = int(_env_clean("COOLDOWN_SEC", "3600"))
GF_SETUP_MAX_AGE_BARS = int(_env_clean("GF_SETUP_MAX_AGE_BARS", "8"))

# v161: ENTRY OP DRIEHOEK-CANDLE ZELF (age 0)
ENTRY_BAR_MIN = int(_env_clean("ENTRY_BAR_MIN", "0"))
ENTRY_BAR_MAX = int(_env_clean("ENTRY_BAR_MAX", "0"))
GF_TOUCH_EXIT_ONLY = _env_clean("GF_TOUCH_EXIT_ONLY", "False").lower() == "true"

CORRELATION_MAX_SAME_DIRECTION = int(_env_clean("CORRELATION_MAX_SAME_DIRECTION", "3"))
ONLY_ONE_DIRECTION_AT_A_TIME   = _env_clean("ONLY_ONE_DIRECTION_AT_A_TIME", "False").lower() == "true"

PSAR_FLIP_LOOKBACK_ENV = int(_env_clean("PSAR_FLIP_LOOKBACK", "20"))
SMC_ZONE_MAX_ENTRY_DISTANCE_PCT_ENV = float(_env_clean("SMC_ZONE_MAX_ENTRY_DISTANCE_PCT", "8.0"))
TP_ZONE_SLACK_PCT_ENV = float(_env_clean("TP_ZONE_SLACK_PCT", "0.025"))

GF_LENGTH_ENV = int(_env_clean("GF_LENGTH", "25"))
GF_POLES_ENV  = int(_env_clean("GF_POLES", "5"))
GF_STD_LENGTH_ENV = int(_env_clean("GF_STD_LENGTH", "10"))
GF_STD_DEV_ENV    = float(_env_clean("GF_STD_DEV", "1.0"))
GF_KAMA_FAST_END_ENV = float(_env_clean("GF_KAMA_FAST_END", "0.666"))
GF_KAMA_SLOW_END_ENV = float(_env_clean("GF_KAMA_SLOW_END", "0.0645"))
GF_AMA_FAST_ENV = int(_env_clean("GF_AMA_FAST", "2"))
GF_AMA_SLOW_ENV = int(_env_clean("GF_AMA_SLOW", "30"))
GF_SIGNAL_LOOKBACK_ENV = int(_env_clean("GF_SIGNAL_LOOKBACK", "30"))

# v161: EMA200 30m trendfilter (uit STDFN30/v166)
# v163 (v171): Stochastic 4H trendfilter
STOCH_4H_ENABLED      = _env_clean("STOCH_4H_ENABLED", "True").lower() == "true"
STOCH_4H_K_LENGTH     = int(_env_clean("STOCH_4H_K_LENGTH", "7"))
STOCH_4H_K_SMOOTHING  = int(_env_clean("STOCH_4H_K_SMOOTHING", "3"))
STOCH_4H_D_SMOOTHING  = int(_env_clean("STOCH_4H_D_SMOOTHING", "3"))

# v163 (v172): MACD-histogram expansiefilter
MACD_HIST_EXPANDING_ENABLED = _env_clean("MACD_HIST_EXPANDING_ENABLED", "True").lower() == "true"

# v163 (v174): dwingende TP-cap tegen de tegenoverliggende SMC-zone
TP_ZONE_CAP_ENABLED = _env_clean("TP_ZONE_CAP_ENABLED", "True").lower() == "true"

# v163 (v167): per-coin risico
RISK_PER_TRADE_PCT_PER_COIN_RAW = _env_clean("RISK_PER_TRADE_PCT_PER_COIN", "AVAX:0.03")

EMA200_30M_ENABLED = _env_clean("EMA200_30M_ENABLED", "True").lower() == "true"
EMA200_30M_PERIOD  = int(_env_clean("EMA200_30M_PERIOD", "200"))

# v161: 30m SMC-zone als SL-bron (uit STDFN30/v166)
SMC_30M_ENABLED            = _env_clean("SMC_30M_ENABLED", "True").lower() == "true"
SMC_30M_ZONE_MAX_DIST_PCT  = float(_env_clean("SMC_30M_ZONE_MAX_DIST_PCT", "10.0"))

DYN_SLIPPAGE_ENABLED       = _env_clean("DYN_SLIPPAGE_ENABLED", "True").lower() == "true"
DYN_SLIPPAGE_BOOK_DEPTH    = int(_env_clean("DYN_SLIPPAGE_BOOK_DEPTH", "5"))
DYN_SLIPPAGE_TTL_SEC       = int(_env_clean("DYN_SLIPPAGE_TTL_SEC", "60"))
DYN_SLIPPAGE_MIN_PCT       = float(_env_clean("DYN_SLIPPAGE_MIN_PCT", "0.0001"))
DYN_SLIPPAGE_MAX_PCT       = float(_env_clean("DYN_SLIPPAGE_MAX_PCT", "0.0050"))
DYN_SLIPPAGE_SAFETY_MULT   = float(_env_clean("DYN_SLIPPAGE_SAFETY_MULT", "1.5"))

NATIVE_TRIGGER_TYPE = _env_clean("NATIVE_TRIGGER_TYPE", "price")
# v165-fix (Bitvavo error 205): triggerReference moet EXACT (camelCase) een
# van de vaste waarden zijn: lastTrade | bestBid | bestAsk.
#  - "midPrice" wordt door Bitvavo NIET geaccepteerd (error 205)
#  - een .lower()-variant zoals "lasttrade" wordt OOK geweigerd (error 205)
#  - zelfgemaakte referenties zoals "sl_XRP-EUR_1234" worden geweigerd (error 205)
_TRIGGER_REF_ALIASES = {
    "lasttrade": "lastTrade", "last_trade": "lastTrade", "last": "lastTrade",
    "bestbid": "bestBid", "best_bid": "bestBid",
    "bestask": "bestAsk", "best_ask": "bestAsk",
}
NATIVE_TRIGGER_REFERENCE_RAW = _env_clean("NATIVE_TRIGGER_REFERENCE", "lastTrade")
NATIVE_TRIGGER_REFERENCE = _TRIGGER_REF_ALIASES.get(
    NATIVE_TRIGGER_REFERENCE_RAW.strip().lower())
if NATIVE_TRIGGER_REFERENCE is None:
    print(f"[WAARSCHUWING] NATIVE_TRIGGER_REFERENCE ongeldig "
          f"('{NATIVE_TRIGGER_REFERENCE_RAW}') - val terug op 'lastTrade' "
          f"(toegestaan: lastTrade, bestBid, bestAsk)")
    NATIVE_TRIGGER_REFERENCE = "lastTrade"
# v165: ladder voor de error-205-retry (andere referentie proberen)
NATIVE_TRIGGER_REFERENCE_LADDER = ("lastTrade", "bestBid", "bestAsk")

RECONCILE_ON_STARTUP = _env_clean("RECONCILE_ON_STARTUP", "True").lower() == "true"
NATIVE_SL_TP = _env_clean("NATIVE_SL_TP", "True").lower() == "true"
SOFTWARE_FALLBACK_IF_NATIVE_FAILS = _env_clean("SOFTWARE_FALLBACK_IF_NATIVE_FAILS", "True").lower() == "true"

# v161: trailing uit (SL is VAST op 30m zone, zoals in STDFN30)
TRAILING_ENABLED_DEFAULT     = _env_clean("TRAILING_ENABLED", "False").lower() == "true"
TRAILING_ACTIVATION_R_ENV    = float(_env_clean("TRAILING_ACTIVATION_R", "0.2"))
TRAILING_DISTANCE_PCT_ENV    = float(_env_clean("TRAILING_DISTANCE_PCT", "0.003"))
TRAILING_MIN_STEP_PCT_ENV    = float(_env_clean("TRAILING_MIN_STEP_PCT", "0.001"))
TRAILING_GF_BUFFER_PCT_ENV   = float(_env_clean("TRAILING_GF_BUFFER_PCT", "0.003"))

_BASE_COINS_RAW = _env_clean("BASE_COINS", "ETH,SOL,ADA,XRP,DOGE")


# Fluid5d_HTF v200 strategy parameters. These are deliberately separate from
# the legacy STDFN parameters, which remain only for dashboard compatibility.
UTBOT_KEY_VALUE = float(_env_clean("UTBOT_KEY_VALUE", "2.0"))
UTBOT_ATR_PERIOD = int(_env_clean("UTBOT_ATR_PERIOD", "1"))
UTBOT_SIGNAL_LOOKBACK = int(_env_clean("UTBOT_SIGNAL_LOOKBACK", "14"))
WT_CHANNEL_LEN = int(_env_clean("WT_CHANNEL_LEN", "10"))
WT_AVG_LEN = int(_env_clean("WT_AVG_LEN", "21"))
WT_OB_LEVEL = float(_env_clean("WT_OB_LEVEL", "60.0"))
WT_OS_LEVEL = float(_env_clean("WT_OS_LEVEL", "-60.0"))
HTF_EMA_PERIOD = int(_env_clean("HTF_EMA_PERIOD", "50"))
HTF_TREND_TF = "4H"
SMC_SWING_LEN = int(_env_clean("SMC_SWING_LEN", "6"))
SMC_HIST_KEEP = int(_env_clean("SMC_HIST_KEEP", "20"))
SMC_BOX_WIDTH = float(_env_clean("SMC_BOX_WIDTH", "10.0"))
SMC_ATR_LEN = int(_env_clean("SMC_ATR_LEN", "50"))
SMC_OVERLAP_ATR_MULT = float(_env_clean("SMC_OVERLAP_ATR_MULT", "1.0"))
SMC_RETEST_BUFFER_PCT = float(_env_clean("SMC_RETEST_BUFFER_PCT", "0.008"))
SMC_SIGNAL_ENABLED = _env_clean("SMC_SIGNAL_ENABLED", "True").lower() == "true"


class Config:
    def __init__(self):
        self.BASE_COINS = [c.strip().upper() for c in _BASE_COINS_RAW.split(",") if c.strip()]
        self.QUOTE = "USDC"
        self.WS_SYMBOLS = {c: f"{c}-{self.QUOTE}" for c in self.BASE_COINS}
        self.REST_SYMBOLS = {c: [f"{c}-{self.QUOTE}"] for c in self.BASE_COINS}
        self.PRICE_DECIMALS = {
            "BTC": 2, "ETH": 2, "SOL": 3, "XRP": 5, "ADA": 5, "DOGE": 5, "APE": 4,
        }
        self.MIN_ORDER_SIZE = {
            "BTC": 0.00001, "ETH": 0.0001, "SOL": 0.001, "XRP": 1.0, "ADA": 1.0, "DOGE": 1.0,
            "APE": 0.1,
        }

        self.AUTO_TRADE_DEFAULT = True
        self.TF = "1H"

        self.RSI_PERIOD = 30
        # v47: RSI_UPPER (70) / RSI_LOWER (30) verwijderd - filterlogica
        # uitsluitend op RSI_MIDDLE (50), zoals STDFN45d3/v46.
        self.RSI_MIDDLE = 50.0
        self.MACD_HTF_FAST = 24
        self.MACD_HTF_SLOW = 52
        self.MACD_HTF_SIG = 9
        self.PSAR_AF = 0.02
        self.PSAR_MAX = 0.2
        self.PSAR_FLIP_LOOKBACK = PSAR_FLIP_LOOKBACK_ENV

        self.GF_LENGTH = GF_LENGTH_ENV
        self.GF_POLES = GF_POLES_ENV
        self.GF_STD_LENGTH = GF_STD_LENGTH_ENV
        self.GF_STD_DEV = GF_STD_DEV_ENV
        self.GF_KAMA_FAST_END = float(np.clip(GF_KAMA_FAST_END_ENV, 0.01, 1.0))
        self.GF_KAMA_SLOW_END = float(np.clip(GF_KAMA_SLOW_END_ENV, 0.001, 1.0))
        if self.GF_KAMA_SLOW_END >= self.GF_KAMA_FAST_END:
            self.GF_KAMA_SLOW_END = min(self.GF_KAMA_SLOW_END, self.GF_KAMA_FAST_END / 2.0)
        self.GF_AMA_FAST = max(1, GF_AMA_FAST_ENV)
        self.GF_AMA_SLOW = max(self.GF_AMA_FAST, GF_AMA_SLOW_ENV)
        self.GF_SIGNAL_LOOKBACK = max(2, GF_SIGNAL_LOOKBACK_ENV)
        self.GF_SETUP_MAX_AGE_BARS = max(1, GF_SETUP_MAX_AGE_BARS)

        # v161: age 0 = driehoek-candle zelf
        self.ENTRY_BAR_MIN = max(0, ENTRY_BAR_MIN)
        self.ENTRY_BAR_MAX = max(self.ENTRY_BAR_MIN, ENTRY_BAR_MAX)
        self.GF_TOUCH_EXIT_ONLY = GF_TOUCH_EXIT_ONLY

        # v161: EMA200 30m trendfilter
        self.EMA200_30M_ENABLED = EMA200_30M_ENABLED
        self.EMA200_30M_PERIOD = max(2, EMA200_30M_PERIOD)
        self.EMA200_30M_TF = "30m"

        # v163 (v171): Stochastic 4H trendfilter
        self.STOCH_4H_ENABLED = STOCH_4H_ENABLED
        self.STOCH_4H_K_LENGTH = max(2, STOCH_4H_K_LENGTH)
        self.STOCH_4H_K_SMOOTHING = max(1, STOCH_4H_K_SMOOTHING)
        self.STOCH_4H_D_SMOOTHING = max(1, STOCH_4H_D_SMOOTHING)
        self.STOCH_4H_TF = "4H"

        # v163 (v172): MACD-histogram expansiefilter
        self.MACD_HIST_EXPANDING_ENABLED = MACD_HIST_EXPANDING_ENABLED

        # v163 (v167): per-coin risico (fallback = RISK_PER_TRADE_PCT)
        risk_per_coin = {}
        for _pair in RISK_PER_TRADE_PCT_PER_COIN_RAW.split(","):
            _pair = _pair.strip()
            if not _pair or ":" not in _pair:
                continue
            _c, _, _v = _pair.partition(":")
            try:
                risk_per_coin[_c.strip().upper()] = float(_v.strip())
            except ValueError:
                continue
        self.RISK_PER_TRADE_PCT_PER_COIN: Dict[str, float] = risk_per_coin

        # v163 (v174): dwingende TP-cap
        self.TP_ZONE_CAP_ENABLED = TP_ZONE_CAP_ENABLED

        # v161: 30m SMC-zone als SL-bron
        self.SMC_30M_ENABLED = SMC_30M_ENABLED
        self.SMC_30M_TF = "30m"
        self.SMC_30M_ZONE_MAX_DIST_PCT = SMC_30M_ZONE_MAX_DIST_PCT

        self.PARTIAL_TP_ENABLED    = PARTIAL_TP_ENABLED
        self.PARTIAL_TP_FRACTION_1 = float(np.clip(PARTIAL_TP_FRACTION_1, 0.0, 0.9))
        self.PARTIAL_TP_FRACTION_2 = float(np.clip(PARTIAL_TP_FRACTION_2, 0.0,
                                                   1.0 - self.PARTIAL_TP_FRACTION_1))
        self.PARTIAL_TP_LEVEL_1    = float(np.clip(PARTIAL_TP_LEVEL_1, 0.01, 0.99))
        self.PARTIAL_TP_LEVEL_2    = float(np.clip(PARTIAL_TP_LEVEL_2,
                                                   self.PARTIAL_TP_LEVEL_1 + 0.0001, 0.999))

        self.RISK_PER_TRADE_PCT = RISK_PER_TRADE_PCT
        self.MAX_RISK_USDC_PER_TRADE = MAX_RISK_USDC_PER_TRADE
        self.MIN_NOTIONAL_USDC = MIN_NOTIONAL_USDC
        self.MAX_POSITIONS = MAX_OPEN_POSITIONS
        self.MAX_DAILY_LOSS_PCT = DAILY_STOP_LOSS
        self.MIN_EQUITY_USDC = 10.0
        self.RISK_REWARD = RISK_REWARD_ENV
        self.CORRELATION_MAX_SAME_DIRECTION = CORRELATION_MAX_SAME_DIRECTION
        self.ONLY_ONE_DIRECTION_AT_A_TIME = ONLY_ONE_DIRECTION_AT_A_TIME

        # v161: fictive_sl = gf_at_tri (geen buffer) - STDFN30
        self.GF_SL_BUFFER_PCT = 0.0
        self.ZONE_SL_BUFFER_PCT = 0.005
        # v47: SL-cap 25% -> 5% plus ATR-cap (SL <= 2 x ATR(30m))
        self.SL_ABS_MAX_DISTANCE_PCT = 0.05
        self.SL_ATR_MAX_MULT = 2.0

        self.FEE_RATE = FEE_RATE_ENV
        self.MIN_NET_PROFIT_PCT = MIN_NET_PROFIT_PCT_ENV
        self.PROFIT_MARGIN_PCT  = 0.002

        self.TP_ZONE_BUFFER_PCT = 0.001
        # v47: 0,2% -> 0,5% (duidelijk boven de round-trip kosten)
        self.TP_ZONE_MIN_DISTANCE_PCT = 0.005
        self.TP_ALLOW_OUTSIDE_ZONE = False
        self.TP_ZONE_SLACK_PCT = TP_ZONE_SLACK_PCT_ENV

        self._tick_sizes: Dict[str, float] = {}
        # v166-fix: per-coin amountPrecision (Bitvavo /markets).
        # De oude code floorte alle amounts op 8 decimalen, maar bijv.
        # XRP-USDC heeft amountPrecision=6 -> error 429 op partial TP's.
        self._amount_precisions: Dict[str, int] = {}
        self.AMOUNT_PRECISIONS = {
            "BTC": 5, "ETH": 8, "SOL": 6, "XRP": 6, "ADA": 6, "DOGE": 8,
            "APE": 6,
        }
        self.TICK_SIZES = {
            "BTC": 0.01, "ETH": 0.01, "SOL": 0.0001, "XRP": 0.0001, "ADA": 0.0001, "DOGE": 0.00001,
            "APE": 0.0001,
        }

        self.SLIPPAGE_BTC = 0.0008
        self.SLIPPAGE_ETH = 0.0010
        self.SLIPPAGE_SOL = 0.0020
        self.SLIPPAGE_XRP = 0.0016
        self.SLIPPAGE_ADA = 0.0025
        self.SLIPPAGE_DOGE = 0.0030
        self.SLIPPAGE_APE = 0.0035

        self.DYN_SLIPPAGE_ENABLED    = DYN_SLIPPAGE_ENABLED
        self.DYN_SLIPPAGE_BOOK_DEPTH = DYN_SLIPPAGE_BOOK_DEPTH
        self.DYN_SLIPPAGE_TTL_SEC    = DYN_SLIPPAGE_TTL_SEC
        self.DYN_SLIPPAGE_MIN_PCT    = DYN_SLIPPAGE_MIN_PCT
        self.DYN_SLIPPAGE_MAX_PCT    = DYN_SLIPPAGE_MAX_PCT
        self.DYN_SLIPPAGE_SAFETY_MULT = DYN_SLIPPAGE_SAFETY_MULT

        # v161->v47: trailing is nu AAN (STDFN45d3/v179+v46 ATR-trailing)
        self.TRAILING_ENABLED = TRAILING_STOP_ENABLED
        self.TRAILING_ACTIVATION_R = TRAILING_ACTIVATION_R_ENV
        self.TRAILING_DISTANCE_PCT = TRAILING_DISTANCE_PCT_ENV
        self.TRAILING_MIN_STEP_PCT = TRAILING_MIN_STEP_PCT_ENV
        self.TRAILING_GF_BUFFER_PCT = TRAILING_GF_BUFFER_PCT_ENV
        self.TRAILING_MODE = "ATR"

        # v47 (v179): trailing stop met gegarandeerde min-profit vloer
        self.TRAILING_STOP_ENABLED = TRAILING_STOP_ENABLED
        self.TRAILING_STOP_ACTIVATION_PCT = max(0.0, TRAILING_STOP_ACTIVATION_PCT)
        self.TRAILING_STOP_DISTANCE_PCT = max(0.0001, TRAILING_STOP_DISTANCE_PCT)
        self.TRAILING_STOP_MIN_STEP_PCT = max(0.0, TRAILING_STOP_MIN_STEP_PCT)

        # v47 (v46): ATR-trailing
        self.TRAILING_ATR_MULT = max(0.1, TRAILING_ATR_MULT_ENV)
        self.TRAILING_ATR_PERIOD = max(2, TRAILING_ATR_PERIOD_ENV)
        self.TRAILING_DISTANCE_MIN_PCT = max(0.0005, TRAILING_DISTANCE_MIN_PCT)
        self.TRAILING_DISTANCE_MAX_PCT = max(self.TRAILING_DISTANCE_MIN_PCT,
                                             TRAILING_DISTANCE_MAX_PCT)

        # v47 (v178): break-even-SL met kostenbuffer na TP1
        self.BE_SL_AFTER_TP1_ENABLED = BE_SL_AFTER_TP1_ENABLED
        self.BE_SL_EXTRA_BUFFER_PCT = max(0.0, BE_SL_EXTRA_BUFFER_PCT_ENV)
        self.BE_SL_INCLUDE_PROFIT_MARGIN = BE_SL_INCLUDE_PROFIT_MARGIN
        self.BE_SL_MAX_ATTEMPTS = max(1, BE_SL_MAX_ATTEMPTS)

        # v47 (v46): time-stop + tegensignaal-exit
        self.TIME_STOP_ENABLED = TIME_STOP_ENABLED
        self.TIME_STOP_BARS = max(1, TIME_STOP_BARS_ENV)
        self.COUNTER_SIGNAL_EXIT_ENABLED = COUNTER_SIGNAL_EXIT_ENABLED

        # v47 (v46): bar-close gating (repaint-fix)
        self.ENTRY_ONLY_AFTER_CLOSE = ENTRY_ONLY_AFTER_CLOSE
        self.CANDLE_CLOSE_WINDOW_SEC = max(30, CANDLE_CLOSE_WINDOW_SEC)
        self.GF_WARMUP_BARS = max(20, int(_env_clean("GF_WARMUP_BARS", "40")))

        # v47 (v46): risico schalen bij lage RR i.p.v. weigeren
        self.RISK_SCALE_ON_LOW_RR_ENABLED = _env_clean(
            "RISK_SCALE_ON_LOW_RR_ENABLED", "True").lower() == "true"
        self.RISK_SCALE_MIN_FACTOR = float(np.clip(
            float(_env_clean("RISK_SCALE_MIN_FACTOR", "0.5")), 0.1, 1.0))

        self.COOLDOWN_SEC = max(0, COOLDOWN_SEC)

        self.SMC_SWING_LENGTH = 10
        self.SMC_HISTORY = 20
        self.SMC_BOX_WIDTH = 2.5
        self.SMC_ATR_PERIOD = 50
        self.SMC_OVERLAP_ATR_MULT = 2.0
        self.SMC_BOS_MAX = 5
        self.SMC_ZONE_REQUIRE_FRESH = True
        self.SMC_ZONE_SKIP_BOS = True
        self.SMC_ZONE_MAX_ENTRY_DISTANCE_PCT = SMC_ZONE_MAX_ENTRY_DISTANCE_PCT_ENV

        # Fluid5d_HTF v200: SMC Lite + UT Bot Alerts + WaveTrend + 4H EMA50.
        self.HTF_EMA_PERIOD = max(2, HTF_EMA_PERIOD)
        self.HTF_TREND_TF = HTF_TREND_TF
        self.UTBOT_KEY_VALUE = max(0.1, UTBOT_KEY_VALUE)
        self.UTBOT_ATR_PERIOD = max(1, UTBOT_ATR_PERIOD)
        self.UTBOT_SIGNAL_LOOKBACK = max(2, UTBOT_SIGNAL_LOOKBACK)
        self.WT_CHANNEL_LEN = max(2, WT_CHANNEL_LEN)
        self.WT_AVG_LEN = max(2, WT_AVG_LEN)
        self.WT_OB_LEVEL = WT_OB_LEVEL
        self.WT_OS_LEVEL = WT_OS_LEVEL

        self.SMC_SWING_LEN = max(2, min(50, SMC_SWING_LEN))
        self.SMC_HIST_KEEP = max(2, min(50, SMC_HIST_KEEP))
        self.SMC_BOX_WIDTH = max(1.0, min(10.0, SMC_BOX_WIDTH))
        self.SMC_ATR_LEN = max(5, SMC_ATR_LEN)
        self.SMC_OVERLAP_ATR_MULT = max(0.0, SMC_OVERLAP_ATR_MULT)
        self.SMC_RETEST_BUFFER_PCT = max(0.0, SMC_RETEST_BUFFER_PCT)
        self.SMC_SIGNAL_ENABLED = SMC_SIGNAL_ENABLED
        # Legacy aliases used by the retained dashboard/chart code.
        self.SMC_SWING_LENGTH = self.SMC_SWING_LEN
        self.SMC_HISTORY = self.SMC_HIST_KEEP
        self.SMC_ATR_PERIOD = self.SMC_ATR_LEN

        self.SETUP_MAX_AGE_BARS = max(1, int(_env_clean("SETUP_MAX_AGE_BARS", "12")))
        self.GF_SETUP_MAX_AGE_BARS = self.SETUP_MAX_AGE_BARS
        self.ENTRY_BAR_MIN = max(0, int(_env_clean("ENTRY_BAR_MIN", "0")))
        self.ENTRY_BAR_MAX = max(self.ENTRY_BAR_MIN, int(_env_clean("ENTRY_BAR_MAX", "10")))
        self.ENTRY_SIGNAL_CLOSED_BAR = _env_clean("ENTRY_SIGNAL_CLOSED_BAR", "True").lower() == "true"
        self.ENTRY_SIGNATURE_TTL_SEC = max(0, int(_env_clean("ENTRY_SIGNATURE_TTL_SEC", "43200")))
        self.SWING_SL_LOOKBACK = max(2, int(_env_clean("SWING_SL_LOOKBACK", "5")))

        self.ZONE_SL_BUFFER_TICKS = max(0, int(_env_clean("ZONE_SL_BUFFER_TICKS", "1")))
        self.SL_ZONE_ATR_MIN_MULT = max(0.0, float(_env_clean("SL_ZONE_ATR_MIN_MULT", "0.3")))
        self.SL_ABS_MAX_DISTANCE_PCT = float(np.clip(
            float(_env_clean("SL_ABS_MAX_DISTANCE_PCT", "0.25")), 0.01, 1.0))
        self.TP1_MIN_ROUNDTRIP_MULT = max(0.0, float(_env_clean("TP1_MIN_ROUNDTRIP_MULT", "1.5")))
        self.TP_ZONE_CAP_ENABLED = False
        self.TP_ZONE_MIN_DISTANCE_PCT = 0.002

        self.PARTIAL_TP_LEVEL_1 = float(np.clip(
            float(_env_clean("PARTIAL_TP_LEVEL_1", "0.5")), 0.01, 0.99))
        self.PARTIAL_TP_LEVEL_2 = float(np.clip(
            float(_env_clean("PARTIAL_TP_LEVEL_2", "0.75")),
            self.PARTIAL_TP_LEVEL_1 + 0.0001, 0.999))
        self.RISK_REWARD = float(_env_clean("RISK_REWARD", "1.5"))
        self.COOLDOWN_SEC = max(0, int(_env_clean("COOLDOWN_SEC", "300")))

        self.BE_TRIGGER_BEFORE_TP1 = _env_clean("BE_TRIGGER_BEFORE_TP1", "True").lower() == "true"
        self.BE_TRIGGER_ATR_MULT = max(0.1, float(_env_clean("BE_TRIGGER_ATR_MULT", "0.5")))
        self.BE_TRIGGER_MIN_R = max(0.1, float(_env_clean("BE_TRIGGER_MIN_R", "0.3")))
        self.TRAILING_STOP_ENABLED = _env_clean("TRAILING_STOP_ENABLED", "True").lower() == "true"
        self.TRAILING_ENABLED = self.TRAILING_STOP_ENABLED
        self.TRAILING_ACTIVATION_R = max(0.1, float(_env_clean("TRAILING_ACTIVATION_R", "1.0")))
        self.TRAILING_ATR_MULT = max(0.2, float(_env_clean("TRAILING_ATR_MULT", "1.0")))
        self.TRAILING_STOP_MIN_STEP_PCT = max(0.0, float(_env_clean("TRAILING_STOP_MIN_STEP_PCT", "0.0005")))

        # Fluid5d exits are TP/SL, partial-TP, BE-SL and trailing only.
        self.TIME_STOP_ENABLED = False
        self.COUNTER_SIGNAL_EXIT_ENABLED = False
        self.GF_TOUCH_EXIT_ONLY = False
        self.ALLOW_LIVE_SHORT = False
        self.SPOT_ONLY = True

        self.DASHBOARD_REFRESH_MS = 10000
        self.DASHBOARD_HOST = "127.0.0.1"
        self.DASHBOARD_PORT = int(_env_clean("DASHBOARD_PORT", "8071"))
        self.CHART_LOOKBACK_CANDLES = 100

        self.CHART_RENDER_TTL_SEC = 30
        self.CHART_REFRESH_SEC = 30
        self.CHART_MIN_RENDER_ROWS = 20

        self.LOOP_SLEEP = 45
        self.FETCH_LIMIT = 500
        self.BALANCE_REFRESH_SEC = 60
        self.OPEN_ORDERS_REFRESH_SEC = 15

        self.OHLC_TTL = {
            "1m": 30, "5m": 60, "15m": 120, "30m": 90,
            "1H": 300, "4H": 900, "12H": 1800, "1D": 3600,
            "60": 300, "240": 900, "720": 1800, "1440": 3600,
        }

        self.BITVAVO_REST = "https://api.bitvavo.com/v2"
        self.WS_URL = "wss://ws.bitvavo.com/v2/"
        self.WS_RECONNECT_DELAY = 8

        self.ALLOW_LIVE_SHORT = False  # Bitvavo spot: shorts zijn niet beschikbaar
        self.PAPER_START_USDC = PAPER_START_USDC
        self.OPERATOR_ID = BITVAVO_OPERATOR_ID
        self.FORCE_PAPER_START = FORCE_PAPER_START

        self.NATIVE_SL_TP = NATIVE_SL_TP
        self.NATIVE_TRIGGER_TYPE = NATIVE_TRIGGER_TYPE
        # v164-fix: vaste, door Bitvavo toegestane triggerReference
        self.NATIVE_TRIGGER_REFERENCE = NATIVE_TRIGGER_REFERENCE
        self.SOFTWARE_FALLBACK_IF_NATIVE_FAILS = SOFTWARE_FALLBACK_IF_NATIVE_FAILS

        self.RECONCILE_ON_STARTUP = RECONCILE_ON_STARTUP
        self.RESET_DAILY_STOP_ON_START = RESET_DAILY_STOP_ON_START

    def slippage_map(self):
        return {
            "BTC": self.SLIPPAGE_BTC, "ETH": self.SLIPPAGE_ETH,
            "SOL": self.SLIPPAGE_SOL, "XRP": self.SLIPPAGE_XRP,
            "ADA": self.SLIPPAGE_ADA, "DOGE": self.SLIPPAGE_DOGE,
            "APE": self.SLIPPAGE_APE,
        }

    def price_decimals(self, coin):
        return self.PRICE_DECIMALS.get(coin.upper(), 4)

    def ws_symbol(self, coin):
        return self.WS_SYMBOLS.get(coin.upper(), f"{coin.upper()}-{self.QUOTE}")

    def rest_symbols(self, coin):
        v = self.REST_SYMBOLS.get(coin.upper())
        if isinstance(v, str):
            return [v]
        if isinstance(v, list) and v:
            return v
        return [f"{coin.upper()}-{self.QUOTE}"]

    def rest_symbol(self, coin):
        syms = self.rest_symbols(coin)
        return syms[0] if syms else f"{coin.upper()}-{self.QUOTE}"

    def set_dynamic_tick_size(self, coin: str, tick: float):
        if tick and tick > 0:
            self._tick_sizes[coin.upper()] = float(tick)

    # v166-fix: per-coin amountPrecision
    def set_dynamic_amount_precision(self, market: str, precision: int):
        try:
            base = str(market).split("-")[0].upper()
            p = int(precision)
            if base and p > 0:
                self._amount_precisions[base] = p
        except Exception:
            pass

    def get_amount_precision(self, coin_or_market) -> int:
        s = str(coin_or_market).upper()
        base = s.split("-")[0]
        if base in self._amount_precisions:
            return self._amount_precisions[base]
        return self.AMOUNT_PRECISIONS.get(base, 8)

    def get_tick_size(self, coin):
        c = coin.upper()
        if c in self._tick_sizes:
            return self._tick_sizes[c]
        return self.TICK_SIZES.get(c, 0.0001)

    def get_risk_pct(self, coin: str) -> float:
        """v163 (v167): per-coin risicopercentage."""
        return float(self.RISK_PER_TRADE_PCT_PER_COIN.get(
            str(coin).upper(), self.RISK_PER_TRADE_PCT))

    def get_min_order_size(self, coin):
        return float(self.MIN_ORDER_SIZE.get(coin.upper(), 0.0001))

    def partial_tp_summary(self) -> str:
        rest = max(0.0, 1.0 - self.PARTIAL_TP_FRACTION_1 - self.PARTIAL_TP_FRACTION_2)
        return (f"{self.PARTIAL_TP_FRACTION_1*100:.0f}% @ {self.PARTIAL_TP_LEVEL_1*100:.0f}% "
                f"| {self.PARTIAL_TP_FRACTION_2*100:.0f}% @ {self.PARTIAL_TP_LEVEL_2*100:.0f}% "
                f"| {rest*100:.0f}% @ TP")


CONFIG = Config()


# =====================================================================
# API KEY VALIDATIE
# =====================================================================
def validate_api_keys():
    key_ok = bool(BITVAVO_API_KEY) and BITVAVO_API_KEY != "your_api_key_here"
    sec_ok = bool(BITVAVO_API_SECRET) and BITVAVO_API_SECRET != "your_secret_here"

    def mask(s: str) -> str:
        if not s:
            return "(leeg)"
        if len(s) <= 6:
            return "***"
        return f"{s[:4]}...{s[-4:]} (len={len(s)})"

    log.info("=" * 60)
    log.info("BITVAVO API-KEY VALIDATIE (Fluid5d HTF - SPOT-ONLY)")
    log.info(f"  BITVAVO_API_KEY    : {'OK' if key_ok else 'MIST'} {mask(BITVAVO_API_KEY)}")
    log.info(f"  BITVAVO_API_SECRET : {'OK' if sec_ok else 'MIST'} {mask(BITVAVO_API_SECRET)}")
    log.info(f"  BITVAVO_OPERATOR_ID: {BITVAVO_OPERATOR_ID}")
    log.info(f"  NATIVE_TRIGGER_TYPE: {NATIVE_TRIGGER_TYPE}")
    log.info(f"  NATIVE_TRIGGER_REFERENCE: {NATIVE_TRIGGER_REFERENCE} (exact camelCase: lastTrade|bestBid|bestAsk)")
    log.info(f"  NATIVE_SL_TP       : {NATIVE_SL_TP}")
    log.info(f"  FEE_RATE           : {FEE_RATE_ENV*100:.3f}% (round-trip {2*FEE_RATE_ENV*100:.3f}%)")
    log.info(f"  RISK_REWARD        : {CONFIG.RISK_REWARD:.2f}")
    log.info(f"  ENTRY_BAR          : {CONFIG.ENTRY_BAR_MIN}..{CONFIG.ENTRY_BAR_MAX} (gesloten 1H-signaalbar)")
    log.info(f"  HTF_EMA50          : {CONFIG.HTF_TREND_TF} (period={CONFIG.HTF_EMA_PERIOD})")
    log.info(f"  SMC_LITE (SL-bron) : swing={CONFIG.SMC_SWING_LEN}, box={CONFIG.SMC_BOX_WIDTH}")
    log.info(f"  TRAILING           : {CONFIG.TRAILING_STOP_ENABLED} (na {CONFIG.TRAILING_ACTIVATION_R:.1f}R, {CONFIG.TRAILING_ATR_MULT:.1f}xATR)")
    log.info(f"  MAX_RISK_USDC      : ${MAX_RISK_USDC_PER_TRADE:.2f}/trade")
    log.info(f"  MIN_NOTIONAL       : ${MIN_NOTIONAL_USDC:.2f}")
    log.info(f"  COINS              : {CONFIG.BASE_COINS}")
    log.info("=" * 60)

    return key_ok and sec_ok


API_KEYS_VALID = validate_api_keys()


# =====================================================================
# HELPERS
# =====================================================================
def get_static_slippage(coin):
    return CONFIG.slippage_map().get(coin.upper(), 0.001)


def get_slippage(coin):
    return DYN_SLIPPAGE.get_slippage(coin)


def get_cost_pct(coin):
    return 2 * CONFIG.FEE_RATE + 2 * get_slippage(coin) + CONFIG.MIN_NET_PROFIT_PCT


def get_min_tp_distance_pct(coin):
    return get_cost_pct(coin) + CONFIG.PROFIT_MARGIN_PCT


def get_roundtrip_cost_pct(coin):
    return 2 * CONFIG.FEE_RATE + 2 * get_slippage(coin)


def format_price(coin, price):
    d = CONFIG.price_decimals(coin)
    return f"{price:.{d}f}"


def safe_float(x, default=0.0):
    try:
        if x is None:
            return default
        v = float(x)
        if np.isnan(v) or np.isinf(v):
            return default
        return v
    except Exception:
        return default


def round_to_tick(price, tick_size):
    if tick_size <= 0:
        return price
    return round(price / tick_size) * tick_size


def quantize_price(coin, price):
    tick = CONFIG.get_tick_size(coin)
    return round_to_tick(price, tick)


def bitvavo_round_price(price: float) -> str:
    return f"{float(price):.8f}"


def bitvavo_round_amount(amount: float, market=None) -> str:
    """v166-fix: flooren op de per-coin amountPrecision van Bitvavo.

    De v165-fix floorte universeel op 8 decimalen, maar Bitvavo gebruikt
    per markt een eigen amountPrecision (ETH=8, maar XRP/SOL/ADA=6,
    BTC=5). Bij een partial-TP (50% van de size) komt er dan een amount
    met >6 decimalen uit en wijst Bitvavo die af met errorCode 429
    ("Field 'amount' has too many decimal digits").

    Nu: flooren (nooit meer sell-amount dan beschikbaar) op de precision
    van de markt (bijv. "XRP-USDC" -> 6), met fallback op 8 decimalen.
    Trailing zeros worden gestript."""
    a = float(amount)
    if a <= 0:
        return "0"
    prec = CONFIG.get_amount_precision(market) if market else 8
    prec = max(0, min(int(prec), 8))
    scale = 10 ** prec
    a = int(a * scale) / scale
    if a <= 0:
        return "0"
    s = f"{a:.{prec}f}".rstrip("0").rstrip(".")
    return s if s else "0"


# =====================================================================
# DYNAMISCHE SLIPPAGE (Bitvavo book)
# =====================================================================
class DynamicSlippage:
    def __init__(self):
        self._cache: Dict[str, Tuple[float, float]] = {}
        self._lock = threading.RLock()
        self._session = requests.Session()
        self._session.headers.update({
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        self._reference_notional = {
            "BTC": 150.0, "ETH": 150.0, "SOL": 100.0, "XRP": 75.0, "ADA": 75.0, "DOGE": 50.0,
            "APE": 50.0,
        }

    def get_slippage(self, coin: str) -> float:
        coin = coin.upper()
        if not CONFIG.DYN_SLIPPAGE_ENABLED:
            return get_static_slippage(coin)

        now = time.time()
        with self._lock:
            hit = self._cache.get(coin)
            if hit and (now - hit[0]) < CONFIG.DYN_SLIPPAGE_TTL_SEC:
                return hit[1]

        try:
            slip = self._fetch_dynamic(coin)
        except Exception:
            slip = None

        if slip is None or slip <= 0:
            slip = get_static_slippage(coin)

        with self._lock:
            self._cache[coin] = (now, slip)
        return slip

    def _fetch_dynamic(self, coin: str) -> Optional[float]:
        market = CONFIG.rest_symbol(coin)
        depth = max(1, min(int(CONFIG.DYN_SLIPPAGE_BOOK_DEPTH), 20))
        url = f"{CONFIG.BITVAVO_REST}/{market}/book"
        try:
            r = self._session.get(url, timeout=8)
            if r.status_code != 200:
                return None
            j = r.json()
        except Exception:
            return None
        if not isinstance(j, dict):
            return None
        bids = j.get("bids", []) or []
        asks = j.get("asks", []) or []
        if not bids or not asks:
            return None

        try:
            best_bid = float(bids[0][0])
            best_ask = float(asks[0][0])
        except Exception:
            return None
        if best_bid <= 0 or best_ask <= 0 or best_ask <= best_bid:
            return None

        mid = (best_bid + best_ask) / 2.0
        spread_pct = (best_ask - best_bid) / mid if mid > 0 else 0.0

        ref_notional = self._reference_notional.get(coin, 100.0)
        depth_slip_buy = self._walk_book(asks[:depth], ref_notional, mid, side="buy")
        depth_slip_sell = self._walk_book(bids[:depth], ref_notional, mid, side="sell")
        depth_slip = (depth_slip_buy + depth_slip_sell) / 2.0

        raw = max(spread_pct / 2.0, depth_slip)
        eff = raw * CONFIG.DYN_SLIPPAGE_SAFETY_MULT
        eff = max(CONFIG.DYN_SLIPPAGE_MIN_PCT, min(CONFIG.DYN_SLIPPAGE_MAX_PCT, eff))
        return eff

    def _walk_book(self, levels, target_notional, mid, side):
        if not levels or target_notional <= 0 or mid <= 0:
            return 0.0
        filled_notional = 0.0
        filled_size = 0.0
        for lvl in levels:
            try:
                px = float(lvl[0])
                sz = float(lvl[1])
            except Exception:
                continue
            lvl_notional = px * sz
            take_notional = min(lvl_notional, target_notional - filled_notional)
            if take_notional <= 0:
                break
            take_size = take_notional / px if px > 0 else 0.0
            filled_notional += take_notional
            filled_size += take_size
            if filled_notional >= target_notional:
                break
        if filled_size <= 0:
            return 0.0
        avg_px = filled_notional / filled_size
        if side == "buy":
            slip = (avg_px - mid) / mid
        else:
            slip = (mid - avg_px) / mid
        return max(0.0, slip)

    def snapshot(self) -> Dict[str, float]:
        return {c: self.get_slippage(c) for c in CONFIG.BASE_COINS}


DYN_SLIPPAGE = DynamicSlippage()


# =====================================================================
# SPOT SIZING (fee-inclusief, geen leverage)
# =====================================================================
def compute_size_for_risk_spot(equity, entry, sl, risk_pct, coin,
                                max_risk_usdc=None, min_notional=None):
    if equity <= 0 or entry <= 0 or sl <= 0 or risk_pct <= 0:
        return None

    risk_per_unit = abs(entry - sl)
    if risk_per_unit <= 0:
        return None

    roundtrip_pct = get_roundtrip_cost_pct(coin)
    sl_pct_of_price = risk_per_unit / entry

    risk_budget = equity * risk_pct
    if max_risk_usdc is not None and max_risk_usdc > 0:
        risk_budget = min(risk_budget, float(max_risk_usdc))

    loss_pct_per_notional = sl_pct_of_price + roundtrip_pct
    if loss_pct_per_notional <= 0:
        return None

    notional_raw = risk_budget / loss_pct_per_notional
    max_notional = equity * 0.98
    if notional_raw > max_notional:
        notional = max_notional
    else:
        notional = notional_raw

    if min_notional is not None and notional < min_notional:
        return None

    size = notional / entry
    if size <= 0:
        return None

    price_risk = notional * sl_pct_of_price
    fees_est   = notional * roundtrip_pct

    return {
        "size": size,
        "notional": notional,
        "risk_usdc": risk_budget,
        "risk_after_fees": price_risk,
        "roundtrip_pct": roundtrip_pct,
        "fees_est": fees_est,
        "total_risk_actual": price_risk + fees_est,
    }


def compute_gross_pnl(coin, side, entry, price, size):
    if side == "LONG":
        return (price - entry) * size
    return (entry - price) * size


def estimate_close_costs(coin, price, size):
    notional_exit = price * size
    slip = get_slippage(coin)
    return notional_exit * (CONFIG.FEE_RATE + slip)


def estimate_net_unrealized_pnl(coin, side, entry, price, size):
    gross = compute_gross_pnl(coin, side, entry, price, size)
    return gross - estimate_close_costs(coin, price, size)


# =====================================================================
# OHLC CACHE
# =====================================================================
class OHLCache:
    def __init__(self):
        self._store = {}
        self._lock = threading.RLock()
        self._inflight = {}

    def get(self, symbol_rest, tf, fetch_fn):
        key = (symbol_rest, tf)
        ttl = CONFIG.OHLC_TTL.get(str(tf), 60)
        now = time.time()
        with self._lock:
            hit = self._store.get(key)
            if hit and (now - hit[0]) < ttl:
                return hit[1]
            inflight = self._inflight.get(key)
            if inflight is None:
                inflight = threading.Lock()
                self._inflight[key] = inflight
        with inflight:
            with self._lock:
                hit = self._store.get(key)
                if hit and (time.time() - hit[0]) < ttl:
                    return hit[1]
            df = fetch_fn()
            if df is not None and len(df) > 0:
                with self._lock:
                    self._store[key] = (time.time(), df)
                return df
            with self._lock:
                hit = self._store.get(key)
                return hit[1] if hit else None


OHLC_CACHE = OHLCache()


# =====================================================================
# INDICATORS  (identiek aan STDFN21/STDFN30)
# =====================================================================
def ema(close, period):
    return close.ewm(span=period, adjust=False).mean()


def atr_wilder(high, low, close, period=14):
    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs()
    ], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / period, adjust=False).mean()


def compute_chart_analysis(ex, coin, df) -> Dict:
    """Build the Fluid5d chart analysis without changing entry gating."""
    if df is None or len(df) < 60:
        return {"ok": False}
    try:
        df_4h, _ = fetch_df_cached_multi(
            ex, coin, CONFIG.HTF_TREND_TF, CONFIG.FETCH_LIMIT)
        return analyse_entry_1h(df, coin=coin, df_4h=df_4h)
    except Exception as e:
        log.error(f"chart analyse {coin}: {e}")
        return {"ok": False}


def htf_ema50_direction(df_4h, period=50):
    result = {
        "available": False,
        "direction": 0,
        "ema50": None,
        "ema50_prev": None,
        "price": None,
        "timestamp": None,
        "reason": "4H data missing",
    }
    if df_4h is None:
        return result
    try:
        period = max(2, int(period))
        eval_offset = 2 if CONFIG.ENTRY_SIGNAL_CLOSED_BAR else 1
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
            "available": True,
            "direction": direction,
            "ema50": current,
            "ema50_prev": previous,
            "price": price,
            "timestamp": str(df_4h.index[-eval_offset]),
            "reason": "ok" if direction else "neutral",
        })
    except Exception as exc:
        result["reason"] = f"4H EMA50 fout: {exc}"
    return result

class SMCLiteZone:
    """Eén zone uit FluidTrades - SMC Lite (Pmgjiv).

    Attribuut-namen zijn identiek aan de oude OBZone, zodat de chart-
    en dashboardcode ongewijzigd blijven werken:
      side ('bull' = DEMAND / 'bear' = SUPPLY), kind, top, bottom,
      buy_pct, sell_pct, volume, bar_from_end, created_idx, violated.
    Nieuw: poi (Point of Interest = midden van de zone) en pivot_idx
    (absolute bar-index van de pivot waar de zone op gebaseerd is).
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


# v193: per-coin SMC-diagnose (laatste smc_lite_zones_compute-call)
_SMC_DIAG: Dict[str, Dict[str, Any]] = {}

def utbot_compute(df, key_value=None, atr_period=None):
    """UT Bot Alerts (QuantNomad-port) - ATR trailing stop + signalen.

    Strategie-instellingen: Key Value = 2 (gevoeligheid),
    ATR Period = 1.

    Retourneert (stop_series, buy_series, sell_series, pos_series):
      stop_series : de ATR-trailing-stop (onder (long) / boven (short)
                    de prijs; groen = long, rood = short)
      buy_series  : True op bars waar close boven de stop kruist (BUY)
      sell_series : True op bars waar close onder de stop kruist (SELL)
      pos_series  : +1 long / -1 short / 0 neutraal
    """
    kv = float(key_value if key_value is not None else UTBOT_KEY_VALUE)
    ap = int(atr_period or UTBOT_ATR_PERIOD)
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

def smc_lite_zones_compute(df, swing_len=None, hist_keep=None, box_width=None,
                           atr_len=None, overlap_mult=None, coin=None):
    """FluidTrades - SMC Lite (Pmgjiv) supply/demand-zones (1:1 port).

    - PIVOT: een swing high/low is pas bevestigd na swing_len bars aan
      elke kant (confirmatie = pivot_idx + swing_len). Bij een gelijke
      confirmatie-bar gaat de high-pivot vóór de low-pivot (zoals het
      origineel: ELSIF).
    - GEOMETRIE:
        supply: top = pivot-high,  bottom = top - ATR(atr_len)*box_width/10
        demand: bottom = pivot-low, top = bottom + ATR(atr_len)*box_width/10
        POI = (top + bottom) / 2
      De ATR wordt genomen op de bar vóór de confirmatie-bar (atrV[1]
      in het origineel).
    - OVERLAP-FILTER: een nieuwe zone wordt geweigerd als zijn POI
      binnen overlap_mult x ATR van de POI van een nog LEVENDE zone
      (zelfde kant) ligt.
    - BREAK (BOS): een zone sterft ALLEEN op een body-close door de
      zone (close >= supply.top / close <= demand.bottom). Een wick
      laat de zone staan.
    - HISTKEEP: max hist_keep zones per kant; de oudste valt eerst weg.
      Alleen levende zones blokkeren het overlap-filter.

    Retourneert een lijst (nieuwste eerst) met SMCLiteZone-objecten.
    """
    swing_len = max(2, int(swing_len or SMC_SWING_LEN))
    hist_keep = max(2, int(hist_keep or SMC_HIST_KEEP))
    box_width = max(1.0, float(box_width if box_width is not None else SMC_BOX_WIDTH))
    atr_len = max(5, int(atr_len or SMC_ATR_LEN))
    overlap_mult = max(0.0, float(overlap_mult if overlap_mult is not None else SMC_OVERLAP_ATR_MULT))

    h = df["high"].astype(float).values
    l = df["low"].astype(float).values
    c = df["close"].astype(float).values
    v = (df["volume"].astype(float).values
         if "volume" in df.columns else np.ones(len(c)))
    n = len(c)

    diag = {
        "bars": int(n),
        "pivots": 0,
        "zones_raw": 0,
        "rejected_overlap": 0,
        "bos_killed": 0,
        "alive": 0,
        "kept_after_cap": 0,
        "swing_len": int(swing_len),
        "atr_len": int(atr_len),
    }

    warmup = atr_len + 2 * swing_len + 3
    if n <= warmup + 2:
        diag["error"] = f"te weinig data ({n} bars <= warmup {warmup})"
        _SMC_DIAG[str(coin or "?").upper()] = diag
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
    diag["pivots"] = len(pivots)

    # ---- 2) zones bouwen + BOS-kills in dezelfde chronologische pass --
    supply: List[Dict[str, Any]] = []
    demand: List[Dict[str, Any]] = []

    def _kill_pass(zones, upto_bar):
        """Body-close-breaks t/m upto_bar verwerken (close van die bar)."""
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
        # eerst de kills t/m de bar vóór de confirmatie-bar (close[1])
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
            ok = all(abs(mid - z["poi"]) > atr_thr
                     for z in supply if z["on"])
            if not ok:
                diag["rejected_overlap"] += 1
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
            ok = all(abs(mid - z["poi"]) > atr_thr
                     for z in demand if z["on"])
            if not ok:
                diag["rejected_overlap"] += 1
                continue
            if len(demand) >= hist_keep:
                demand.pop(0)
            demand.append({"side": "bull", "top": top, "bottom": bottom,
                           "poi": mid, "x1": p, "on": True,
                           "checked": confirm - 1, "died_bar": None})

    # resterende kills tot en met de laatste bar
    diag["bos_killed"] = _kill_pass(supply, n - 1) + _kill_pass(demand, n - 1)

    zones = []
    for z in supply + demand:
        diag["zones_raw"] += 1
        zones.append(SMCLiteZone(
            side=z["side"], top=z["top"], bottom=z["bottom"], poi=z["poi"],
            bar_from_end=int(n - 1 - z["x1"]), created_idx=int(z["x1"]),
            pivot_idx=int(z["x1"]),
            volume=float(v[z["x1"]]) if np.isfinite(v[z["x1"]]) else 0.0,
            violated=(not z["on"])))

    # nieuwste eerst (bar_from_end oplopend), zoals de v190/v191-selectie
    zones.sort(key=lambda z: z.bar_from_end)
    diag["alive"] = sum(1 for z in zones if not z.violated)
    diag["kept_after_cap"] = len(zones)

    try:
        _SMC_DIAG[str(coin or "?").upper()] = diag
        if diag["alive"] == 0:
            if "error" in diag:
                _reason = diag["error"]
            elif diag["pivots"] == 0:
                _reason = "geen bevestigde pivots (warmup nog niet voorbij)"
            elif diag["rejected_overlap"] > 0 and diag["bos_killed"] == 0:
                _reason = (f"alle zones geweigerd door het overlap-filter "
                           f"({diag['rejected_overlap']} rejects)")
            elif diag["bos_killed"] > 0:
                _reason = (f"alle {diag['bos_killed']} zones als BOS "
                           f"(body-close) doorbroken")
            else:
                _reason = "onbekende reden"
            log.info(f"[{coin or '?'}] SMC-diagnose: 0 actieve zones -> {_reason}")
    except Exception:
        pass
    return zones

def wavetrend_compute(df, channel_len=None, avg_len=None):
    """Enhanced Wave Trend Oscillator (Eli Cobra) - signaalfilter.

    Strategie: tabblad Inputs op de defaults laten staan (Channel
    Length 10, Average Length 21). De signaallijn is BLAUW (bullish)
    zolang wt1 boven wt2 loopt en PAARS (bearish) zolang wt1 onder
    wt2 loopt. De OB/OS-niveaus (+60 paars / -60 blauw punten) worden
    meegeleverd voor het dashboard (alleen informatief).

    Retourneert (wt1, wt2, ob_series, os_series).
    """
    n1 = int(channel_len or WT_CHANNEL_LEN)
    n2 = int(avg_len or WT_AVG_LEN)
    hlc3 = (df["high"].astype(float) + df["low"].astype(float)
            + df["close"].astype(float)) / 3.0
    esa = ema(hlc3, n1)
    d = ema((hlc3 - esa).abs(), n1)
    ci = (hlc3 - esa) / (0.015 * d).replace(0.0, np.nan)
    wt1 = ema(ci, n2)
    wt2 = wt1.rolling(4).mean()
    ob = wt1 > WT_OB_LEVEL
    os_ = wt1 < WT_OS_LEVEL
    return wt1, wt2, ob, os_

def swing_sl_level(df, direction, swing_len=5, max_bars=60):
    """Meest recente bevestigde swing low (LONG) / swing high (SHORT).

    Behouden uit v186 (wordt o.a. door de exit-logica gebruikt).
    Strikte vergelijkingen (< / >): plateau-lows/highs tellen niet
    dubbel. Retourneert (level, age_bars) of (None, None).
    """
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

def _bar_ts_str(df, bar_from_end):
    """ISO-timestamp van de bar 'bar_from_end' posities vanaf het einde
    (1 = laatste bar). None als niet beschikbaar."""
    try:
        if bar_from_end is None or bar_from_end < 1 or len(df) < bar_from_end:
            return None
        return str(df.index[-bar_from_end])
    except Exception:
        return None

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
    res = (utbot_stop, utbot_buy, utbot_sell, utbot_pos,
           wt1, wt2, wt_ob, wt_os, zones)
    if len(_ANALYSIS_IND_CACHE) >= _ANALYSIS_IND_CACHE_MAX:
        try:
            _ANALYSIS_IND_CACHE.pop(next(iter(_ANALYSIS_IND_CACHE)))
        except Exception:
            _ANALYSIS_IND_CACHE.clear()
    _ANALYSIS_IND_CACHE[key] = res
    return res


def analyse_entry_1h(df, coin=None, df_4h=None):
    if df is None or len(df) < 60:
        # v193: diagnose bij te weinig data (verklaart zones_count=0)
        try:
            _nbars = 0 if df is None else int(len(df))
            _SMC_DIAG[str(coin or "?").upper()] = {
                "bars": _nbars, "pivots": 0, "zones_raw": 0,
                "rejected_overlap": 0, "bos_killed": 0,
                "alive": 0, "kept_after_cap": 0,
                "error": "te weinig data (<60 bars)"}
            log.info(f"[{coin or '?'}] SMC-diagnose: te weinig data "
                     f"({_nbars} bars < 60) -> geen analyse mogelijk")
        except Exception:
            pass
        return {"ok": False}

    coin = (coin or "ETH").upper()
    htf_trend = htf_ema50_direction(df_4h, CONFIG.HTF_EMA_PERIOD)
    htf_long_ok = bool(htf_trend.get("available") and htf_trend.get("direction") > 0)
    htf_short_ok = bool(htf_trend.get("available") and htf_trend.get("direction") < 0)

    try:
        # v186 behouden: evaluatie op de laatste GESLOTEN bar (iloc[-2])
        closed_shift = 1 if CONFIG.ENTRY_SIGNAL_CLOSED_BAR else 0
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
        sig_lb = max(2, UTBOT_SIGNAL_LOOKBACK)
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

        # ---- Candellichaam-check op de signaal-bar (strategie: alleen
        #      entry op een bullish (LONG) / bearish (SHORT) candle) ----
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

        # ---- Swing-SL niveaus (behouden) ----
        swing_sl_long, swing_age_long = swing_sl_level(
            df, "LONG", CONFIG.SWING_SL_LOOKBACK)
        swing_sl_short, swing_age_short = swing_sl_level(
            df, "SHORT", CONFIG.SWING_SL_LOOKBACK)

        def smc_zone_qualifies(zone, side, sig_bar):
            """Geldige SMC Lite-zone voor een setup (v195):
            frisse (niet-violated) zone van het juiste type, gevormd
            vóór het UT Bot-signaal, en door de koers aangeraakt
            (candle terug in de zone) of genaderd."""
            if zone is None or zone.violated:
                return False
            if zone.side != side:
                return False
            z_bar = int(zone.bar_from_end)
            if z_bar < sig_bar - 1:
                return False
            # retest of nabij: laagste low (LONG) / hoogste high (SHORT)
            # sinds de zone moet het zone-niveau hebben geraakt
            lo_idx = max(0, len(df) - max(z_bar, sig_bar) - 1)
            lows_seg = df["low"].iloc[lo_idx: len(df) - sig_bar + 1].values.astype(float)
            highs_seg = df["high"].iloc[lo_idx: len(df) - sig_bar + 1].values.astype(float)
            buf = max(0.0, SMC_RETEST_BUFFER_PCT)
            if side == "bull":
                touched = len(lows_seg) > 0 and float(np.min(lows_seg)) <= zone.top * (1.0 + buf)
                near = len(lows_seg) > 0 and float(np.min(lows_seg)) <= zone.top * (1.0 + buf * 5.0)
            else:
                touched = len(highs_seg) > 0 and float(np.max(highs_seg)) >= zone.bottom * (1.0 - buf)
                near = len(highs_seg) > 0 and float(np.max(highs_seg)) >= zone.bottom * (1.0 - buf * 5.0)
            return bool(touched or (SMC_SIGNAL_ENABLED and near))

        def _zone_sl_for(zone, side, ref_price, atr_now, tick_size):
            """PRIMAIRE SL uit de SMC supply/demand-zone (strategie:
            SL op de ondergrens van de demand-zone (LONG) / de
            bovengrens van de supply-zone (SHORT)).

            LONG : demand_zone.bottom - (ZONE_SL_BUFFER_TICKS * tick_size)
            SHORT: supply_zone.top   + (ZONE_SL_BUFFER_TICKS * tick_size)

            De min-afstandsregel (risk >= SL_ZONE_ATR_MIN_MULT * atr_now)
            wordt pas in _resolve_sl_chain afgedwongen (v199), zodat ook
            de fallback-SL's (pullback-extreme / swing-SL) onder die
            regel vallen.

            Retourneert (sl, source) of (None, reden):
              source = SMC_DEMAND_ZONE / SMC_SUPPLY_ZONE
              reden  = ZONE_SL_INVALID (SL aan verkeerde kant van de
                       prijs) of None (geen zone).
            """
            if zone is None:
                return None, None
            buf = max(0, CONFIG.ZONE_SL_BUFFER_TICKS) * max(0.0, float(tick_size or 0.0))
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

        def _resolve_sl_chain(zone, side, sig_bar, ref_price, atr_now,
                              tick_size, pullback_extreme, swing_level):
            """Fallback-keten: 1) SMC-zone-SL (strategie), 2) pullback-
            extreme, 3) swing-SL. Retourneert (sl, source) - (None, None)
            als geen van de bronnen een SL aan de juiste kant van de
            prijs geeft.

            v199: de min-afstandsregel (SL nooit dichter dan
            SL_ZONE_ATR_MIN_MULT x ATR) wordt HIER voor ALLE bronnen
            afgedwongen (zone-SL, pullback-extreme EN swing-SL): een te
            krappe SL wordt naar buiten geschoven tot precies min_risk.
            Door het grotere risico wordt de TP-afstand
            (RISK_REWARD x risk) automatisch groter."""
            min_risk = max(0.0, CONFIG.SL_ZONE_ATR_MIN_MULT) * max(
                0.0, float(atr_now or 0.0))

            def _apply_min_risk(sl, src):
                if sl is None:
                    return None, src
                if abs(ref_price - sl) < min_risk:
                    sl = ref_price - min_risk if side == "bull" else ref_price + min_risk
                return float(sl), src

            sl, src = _zone_sl_for(zone, side, ref_price, atr_now, tick_size)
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

        # ---- ATR + tick-size (nodig voor de zone-SL-regels) ----
        atr_now = safe_float(atr_wilder(df["high"], df["low"], df["close"],
                                        14).iloc[-1])
        tick_size = CONFIG.get_tick_size(coin)

        # ================= LONG setup =================
        long_cond_ok = False
        long_tp_ref = None
        long_fictive_sl_ref = None
        long_entry_ref = None
        long_setup_consumed = False
        long_tp_reached = False
        long_tp_dist_pct = None
        long_tp_capped = False
        long_tp_cap_reason = None
        long_pullback_ok = None
        long_zone_used = None
        long_pullback_low = None
        long_sl_source = None
        long_sl_too_far_pct = None

        if utbot_signal_bar_long is not None and wt_long_ok and htf_long_ok:
            sig_bar = utbot_signal_bar_long
            # SETUP_MAX_AGE_BARS afdwingen: een signaal ouder dan
            # SETUP_MAX_AGE_BARS bars t.o.v. de evaluatie-bar geeft GEEN
            # entry meer.
            if (sig_bar - eval_bar) > CONFIG.SETUP_MAX_AGE_BARS:
                sig_bar = 10 ** 9  # setup verlopen -> geen zone komt door smc_zone_qualifies
            elif not _candle_bullish(sig_bar):
                # strategie: alleen entry zodra de bullish candle is gesloten
                sig_bar = 10 ** 9
            for z in zones:
                if smc_zone_qualifies(z, "bull", sig_bar):
                    long_zone_used = z
                    break
            if long_zone_used is not None:
                # koers is terug in de vraagzone (zone-aanraking genade)
                long_pullback_low = _pullback_extreme(long_zone_used, "bull", sig_bar)
                long_pullback_ok = True
                # fallback-keten - 1) SMC zone-SL (primair),
                # 2) pullback-extreme, 3) swing-SL
                sl_ref, sl_src = _resolve_sl_chain(
                    long_zone_used, "bull", sig_bar, price, atr_now,
                    tick_size, long_pullback_low, swing_sl_long)
                long_sl_source = sl_src
                if sl_ref is not None:
                    entry_ref = price
                    risk = abs(entry_ref - sl_ref)
                    if risk > 0:
                        # max-afstandscap: risk/price > cap -> geen trade
                        if risk / price > CONFIG.SL_ABS_MAX_DISTANCE_PCT:
                            long_sl_too_far_pct = risk / price * 100.0
                            log.info(f"[{coin}] LONG skip: zone-SL te ver "
                                     f"({long_sl_too_far_pct:.1f}% > "
                                     f"{CONFIG.SL_ABS_MAX_DISTANCE_PCT * 100.0:.0f}%)")
                        else:
                            tp_ref = entry_ref + CONFIG.RISK_REWARD * risk
                            long_tp_ref = tp_ref
                            long_fictive_sl_ref = sl_ref
                            long_entry_ref = entry_ref
                            long_tp_dist_pct = (tp_ref - price) / price * 100.0
                            # setup verbruikt als de TP sinds het signaal bereikt is
                            try:
                                tp_start_idx = max(0, len(df) - sig_bar)
                                highs_since = df["high"].iloc[tp_start_idx:]
                                if len(highs_since) > 0 and float(np.max(highs_since.values)) >= tp_ref:
                                    long_tp_reached = True
                                    long_setup_consumed = True
                            except Exception:
                                pass
                            if not long_setup_consumed:
                                # v199: netto-verwachtingscheck bij entry:
                                # skip als de TP1-afstand (PARTIAL_TP_LEVEL_1
                                # x TP-afstand) < 1.5x roundtrip-kosten is.
                                tp1_dist_pct = (abs(tp_ref - entry_ref)
                                                * CONFIG.PARTIAL_TP_LEVEL_1 / entry_ref)
                                min_tp1_pct = (CONFIG.TP1_MIN_ROUNDTRIP_MULT
                                               * get_roundtrip_cost_pct(coin))
                                if tp1_dist_pct < min_tp1_pct:
                                    log.info(f"[{coin}] LONG skip: TP1-afstand "
                                             f"{tp1_dist_pct * 100.0:.3f}% < "
                                             f"{CONFIG.TP1_MIN_ROUNDTRIP_MULT:g}x roundtrip-kosten "
                                             f"({min_tp1_pct * 100.0:.3f}%) -> geen entry")
                                else:
                                    long_cond_ok = True

        # ================= SHORT setup =================
        short_cond_ok = False
        short_tp_ref = None
        short_fictive_sl_ref = None
        short_entry_ref = None
        short_setup_consumed = False
        short_tp_reached = False
        short_tp_dist_pct = None
        short_tp_capped = False
        short_tp_cap_reason = None
        short_pullback_ok = None
        short_zone_used = None
        short_pullback_high = None
        short_sl_source = None
        short_sl_too_far_pct = None

        if utbot_signal_bar_short is not None and wt_short_ok and htf_short_ok:
            sig_bar = utbot_signal_bar_short
            # SETUP_MAX_AGE_BARS afdwingen (gespiegeld)
            if (sig_bar - eval_bar) > CONFIG.SETUP_MAX_AGE_BARS:
                sig_bar = 10 ** 9  # setup verlopen -> geen zone komt door smc_zone_qualifies
            elif not _candle_bearish(sig_bar):
                # strategie: alleen entry zodra de bearish candle is gesloten
                sig_bar = 10 ** 9
            for z in zones:
                if smc_zone_qualifies(z, "bear", sig_bar):
                    short_zone_used = z
                    break
            if short_zone_used is not None:
                # koers is terug in de aanbodzone
                short_pullback_high = _pullback_extreme(short_zone_used, "bear", sig_bar)
                short_pullback_ok = True
                # fallback-keten - 1) SMC zone-SL (primair),
                # 2) pullback-extreme, 3) swing-SL
                sl_ref, sl_src = _resolve_sl_chain(
                    short_zone_used, "bear", sig_bar, price, atr_now,
                    tick_size, short_pullback_high, swing_sl_short)
                short_sl_source = sl_src
                if sl_ref is not None:
                    entry_ref = price
                    risk = abs(entry_ref - sl_ref)
                    if risk > 0:
                        # max-afstandscap: risk/price > cap -> geen trade
                        if risk / price > CONFIG.SL_ABS_MAX_DISTANCE_PCT:
                            short_sl_too_far_pct = risk / price * 100.0
                            log.info(f"[{coin}] SHORT skip: zone-SL te ver "
                                     f"({short_sl_too_far_pct:.1f}% > "
                                     f"{CONFIG.SL_ABS_MAX_DISTANCE_PCT * 100.0:.0f}%)")
                        else:
                            tp_ref = entry_ref - CONFIG.RISK_REWARD * risk
                            short_tp_ref = tp_ref
                            short_fictive_sl_ref = sl_ref
                            short_entry_ref = entry_ref
                            short_tp_dist_pct = (price - tp_ref) / price * 100.0
                            try:
                                tp_start_idx = max(0, len(df) - sig_bar)
                                lows_since = df["low"].iloc[tp_start_idx:]
                                if len(lows_since) > 0 and float(np.min(lows_since.values)) <= tp_ref:
                                    short_tp_reached = True
                                    short_setup_consumed = True
                            except Exception:
                                pass
                            if not short_setup_consumed:
                                # v199: netto-verwachtingscheck bij entry
                                # (gespiegeld): TP1-afstand moet minstens
                                # 1.5x de roundtrip-kosten beslaan.
                                tp1_dist_pct = (abs(entry_ref - tp_ref)
                                                * CONFIG.PARTIAL_TP_LEVEL_1 / entry_ref)
                                min_tp1_pct = (CONFIG.TP1_MIN_ROUNDTRIP_MULT
                                               * get_roundtrip_cost_pct(coin))
                                if tp1_dist_pct < min_tp1_pct:
                                    log.info(f"[{coin}] SHORT skip: TP1-afstand "
                                             f"{tp1_dist_pct * 100.0:.3f}% < "
                                             f"{CONFIG.TP1_MIN_ROUNDTRIP_MULT:g}x roundtrip-kosten "
                                             f"({min_tp1_pct * 100.0:.3f}%) -> geen entry")
                                else:
                                    short_cond_ok = True

        long_entry = bool(long_cond_ok)
        short_entry = bool(short_cond_ok)

        # v186 behouden: expliciete conflictafvanging (meest recente
        # UT Bot-signaal wint; bij gelijke leeftijd: geen entry).
        long_entry_conflict = None
        if long_entry and short_entry and not CONFIG.SPOT_ONLY:
            _la = utbot_signal_bar_long if utbot_signal_bar_long is not None else 10 ** 9
            _sa = utbot_signal_bar_short if utbot_signal_bar_short is not None else 10 ** 9
            if _la < _sa:
                short_entry = False
                long_entry_conflict = "LONG wint conflict (meest recente UT Bot-crossing)"
            elif _sa < _la:
                long_entry = False
                long_entry_conflict = "SHORT wint conflict (meest recente UT Bot-crossing)"
            else:
                long_entry = False
                short_entry = False
                long_entry_conflict = "gelijktijdig long+short signaal: beide overgeslagen"
            log.info(f"[{coin}] entry-conflict opgelost: {long_entry_conflict}")

        # signaal-leeftijden t.o.v. de evaluatiebar (vensterlogica behouden)
        sig_age_long = (utbot_signal_bar_long - eval_bar) \
            if utbot_signal_bar_long is not None else None
        sig_age_short = (utbot_signal_bar_short - eval_bar) \
            if utbot_signal_bar_short is not None else None
        long_on_time = (CONFIG.ENTRY_BAR_MIN <= sig_age_long <= CONFIG.ENTRY_BAR_MAX) \
            if sig_age_long is not None else False
        short_on_time = (CONFIG.ENTRY_BAR_MIN <= sig_age_short <= CONFIG.ENTRY_BAR_MAX) \
            if sig_age_short is not None else False

        long_entry = bool(long_entry and long_on_time)
        short_entry = False
        short_cond_ok = False

        # dichtstbijzijnde zone (dashboard)
        nearest_zone = zones[0] if zones else None

        return {
            "ok": True,
            "coin": coin,
            "price": price,
            # UT Bot Alerts (ATR trailing stop + BUY/SELL-signalen)
            "utbot_stop": stop_now,
            "utbot_stop_series": utbot_stop_s,
            "utbot_is_long_series": (utbot_pos_s == 1),
            "utbot_pos_series": utbot_pos_s,
            "utbot_buy_series": utbot_buy_s,
            "utbot_sell_series": utbot_sell_s,
            "go_long_series": utbot_buy_s,
            "go_short_series": utbot_sell_s,
            "utbot_is_long": bool(safe_float(utbot_pos_s.iloc[-eval_bar]) == 1.0),
            # WaveTrend-signaalfilter (blauw = wt1 > wt2, paars = wt1 < wt2)
            "wt_long_ok": wt_long_ok,
            "wt_short_ok": wt_short_ok,
            # SMC Lite supply/demand-zones
            "zones_all": zones,
            # v191 FIX C: zones_count telt alleen ACTIEVE (niet-violated) zones
            "zones_count": sum(1 for z in zones if not z.violated),
            "zones_count_all": len(zones),
            "smc_diag": dict(_SMC_DIAG.get(coin, {})),
            "ob_diag": dict(_SMC_DIAG.get(coin, {})),
            "nearest_zone_buy_pct": safe_float(nearest_zone.buy_pct) if nearest_zone else 0.0,
            "entry_long_zone": long_zone_used,
            "entry_short_zone": short_zone_used,
            "opposite_supply": None,
            "opposite_demand": None,
            # UT Bot-signaal (BUY/SELL-crossing van de trailing stop)
            "utbot_sig_seen_long": utbot_signal_bar_long is not None,
            "utbot_sig_seen_short": utbot_signal_bar_short is not None,
            "long_on_time": long_on_time,
            "short_on_time": short_on_time,
            "utbot_sig_bar_long": utbot_signal_bar_long,
            "utbot_sig_bar_short": utbot_signal_bar_short,
            "utbot_sig_age_long": sig_age_long,
            "utbot_sig_age_short": sig_age_short,
            "utbot_sig_ts_long": _bar_ts_str(df, utbot_signal_bar_long),
            "utbot_sig_ts_short": _bar_ts_str(df, utbot_signal_bar_short),
            "long_entry_conflict": long_entry_conflict,
            # WaveTrend-oscillator (10/21)
            "wt1_now": wt1_now,
            "wt2_now": wt2_now,
            "wt1_series": wt1,
            "wt2_series": wt2,
            "wt_overbought_series": wt_ob,
            "wt_oversold_series": wt_os,
            "wt_bull": wt_bull,
            "wt_bear": wt_bear,
            "htf_trend": htf_trend,
            "htf_available": bool(htf_trend.get("available")),
            "htf_direction": int(htf_trend.get("direction", 0)),
            "htf_ema50": htf_trend.get("ema50"),
            "htf_ema50_prev": htf_trend.get("ema50_prev"),
            "htf_4h_price": htf_trend.get("price"),
            "htf_4h_ts": htf_trend.get("timestamp"),
            "htf_long_ok": htf_long_ok,
            "htf_short_ok": htf_short_ok,
            # voorwaarden
            "long_pullback_ok": bool(long_pullback_ok) if long_pullback_ok is not None else False,
            "short_pullback_ok": bool(short_pullback_ok) if short_pullback_ok is not None else False,
            "long_setup_confirmed": bool(wt_long_ok and long_zone_used is not None),
            "short_setup_confirmed": bool(wt_short_ok and short_zone_used is not None),
            "long_cond_ok": long_cond_ok,
            "short_cond_ok": short_cond_ok,
            "long_entry": long_entry,
            "short_entry": short_entry,
            # v191 FIX B: bar (vanaf het einde) waar de ECHTE setup gold,
            # uitsluitend gevuld bij een daadwerkelijke entry -> de chart
            # plot hierop de driehoekjes.
            "long_entry_bar_from_end": (utbot_signal_bar_long
                                        if long_entry and utbot_signal_bar_long is not None
                                        else None),
            "short_entry_bar_from_end": (utbot_signal_bar_short
                                         if short_entry and utbot_signal_bar_short is not None
                                         else None),
            "long_tp_ref": long_tp_ref,
            "long_fictive_sl_ref": long_fictive_sl_ref,
            "long_entry_ref": long_entry_ref,
            "long_setup_consumed": long_setup_consumed,
            "long_tp_reached": long_tp_reached,
            "long_tp_dist_pct": long_tp_dist_pct,
            "long_tp_capped": long_tp_capped,
            "long_tp_cap_reason": long_tp_cap_reason,
            "short_tp_ref": short_tp_ref,
            "short_fictive_sl_ref": short_fictive_sl_ref,
            "short_entry_ref": short_entry_ref,
            "short_setup_consumed": short_setup_consumed,
            "short_tp_reached": short_tp_reached,
            "short_tp_dist_pct": short_tp_dist_pct,
            "short_tp_capped": short_tp_capped,
            "short_tp_cap_reason": short_tp_cap_reason,
            # swing-SL + pullback-extremen
            "swing_sl_long": swing_sl_long,
            "swing_sl_short": swing_sl_short,
            "swing_age_long": swing_age_long,
            "swing_age_short": swing_age_short,
            "pullback_low_long": long_pullback_low,
            "pullback_high_short": short_pullback_high,
            # v193: gebruikte SL-bron + max-afstandscap-diagnose
            "long_sl_source": long_sl_source,
            "short_sl_source": short_sl_source,
            "long_sl_too_far_pct": long_sl_too_far_pct,
            "short_sl_too_far_pct": short_sl_too_far_pct,
            "atr": atr_now,
            # Compatibility series for the retained Bitvavo dashboard/charts.
            "spot_only": True,
            "short_blocked_reason": "Bitvavo spot: alleen LONG-posities",
            "gf_line": stop_now,
            "gf_is_up": bool(safe_float(utbot_pos_s.iloc[-eval_bar]) == 1.0),
            "gf_series": utbot_stop_s,
            "gf_up_series": (utbot_pos_s == 1),
            "macd_hist_series": (wt1 - wt2),
            "macd_line_series": wt1,
            "macd_signal_series": wt2,
            "rsi_series": wt1,
            "rsi": wt1_now,
            "long_triangle": utbot_signal_bar_long is not None,
            "short_triangle": utbot_signal_bar_short is not None,
            "triangle_bar_long": utbot_signal_bar_long,
            "triangle_bar_short": utbot_signal_bar_short,
            "triangle_age_long": sig_age_long,
            "triangle_age_short": sig_age_short,
            "ema200_30m_enabled": True,
            "ema200_30m_valid": bool(htf_trend.get("available")),
            "ema200_30m_close": htf_trend.get("price"),
            "ema200_30m_value": htf_trend.get("ema50"),
            "ema200_30m_long_ok": htf_long_ok,
            "ema200_30m_short_ok": htf_short_ok,
            "stoch_4h_enabled": False,
            "stoch_4h_valid": True,
            "stoch_4h_k": None,
            "stoch_4h_d": None,
            "stoch_4h_long_ok": True,
            "stoch_4h_short_ok": True,
            "macd_hist": wt1_now - wt2_now,
            "macd_hist_prev": (safe_float((wt1 - wt2).iloc[-2]) if len(wt1) >= 2 else None),
            "macd_hist_expanding_up": wt_long_ok,
            "macd_hist_expanding_down": wt_bear,
            "long_macd_rsi_ok": wt_long_ok,
            "short_macd_rsi_ok": wt_short_ok,
            "psar_trend": int(htf_trend.get("direction", 0)),
            "psar_flip_age_long": sig_age_long,
            "psar_flip_age_short": sig_age_short,
            "high_series": df["high"],
            "low_series": df["low"],
        }
    except Exception as e:
        log.error(f"analyse_entry_1h fout: {e}")
        return {"ok": False}

# =====================================================================
# SL / TP  (v162: labels ZONE30M_*)
# =====================================================================
def compute_tp_rr(entry, sl, direction, rr=1.5):
    if entry <= 0 or sl is None or sl <= 0:
        return None, None, "INVALID_INPUT"

    risk = abs(entry - sl)
    if risk <= 0:
        return None, None, "INVALID_RISK"

    if direction == "LONG":
        tp = entry + rr * risk
        if tp <= entry:
            return None, None, "TP_BELOW_ENTRY"
    else:
        tp = entry - rr * risk
        if tp >= entry:
            return None, None, "TP_ABOVE_ENTRY"

    return tp, rr, "RR_FIXED_FICTIVE"


# =====================================================================
# v47 (v178/v179): BREAK-EVEN-SL MET KOSTENBUFFER + MIN-PROFIT VLOER
# =====================================================================
def compute_breakeven_sl(entry, old_sl, direction, coin):
    """Berekent de break-even-SL die de volledige round-trip kosten dekt
    EN per coin gegarandeerd minimale nettowinst oplevert bij een hit.

    LONG : new_sl = max(oude_sl, entry * (1 + roundtrip_pct + minwinst))
    SHORT: new_sl = min(oude_sl, entry * (1 - roundtrip_pct - minwinst))

    De max/min-garantie maakt de SL nooit slechter dan de oude SL.
    Retourneert (new_sl_gequantiseerd, verbeterd_bool).
    """
    if entry is None or entry <= 0:
        return old_sl, False

    rt = get_roundtrip_cost_pct(coin)
    # v179: gegarandeerde minimale nettowinst bij break-even-hit
    rt += CONFIG.MIN_NET_PROFIT_PCT + CONFIG.PROFIT_MARGIN_PCT
    # optionele EXTRA minimale winstmarge (double-count met opzet)
    if CONFIG.BE_SL_INCLUDE_PROFIT_MARGIN:
        rt += CONFIG.MIN_NET_PROFIT_PCT
    rt += CONFIG.BE_SL_EXTRA_BUFFER_PCT

    tick = CONFIG.get_tick_size(coin)
    old_sl_valid = (old_sl is not None and np.isfinite(old_sl) and old_sl > 0)
    old_q = quantize_price(coin, old_sl) if old_sl_valid else old_sl
    if direction == "LONG":
        # rond naar BOVEN: kostenbuffer mag nooit door afronding wegvallen
        be = (tick * np.ceil((entry * (1.0 + rt)) / tick)) if tick > 0 else (entry * (1.0 + rt))
        new_sl = max(old_q, be) if old_sl_valid else be
        improved = (not old_sl_valid) or new_sl > old_sl
    else:
        # rond naar BENEDEN
        be = (tick * np.floor((entry * (1.0 - rt)) / tick)) if tick > 0 else (entry * (1.0 - rt))
        new_sl = min(old_q, be) if old_sl_valid else be
        improved = (not old_sl_valid) or new_sl < old_sl

    new_sl = quantize_price(coin, new_sl)
    return new_sl, improved


def compute_guaranteed_floor_sl(entry, direction, coin):
    """v47 (v179): het absolute vloerniveau voor de trailing stop.

    Elke SL die de trailing stop zet komt nooit onder (LONG) / boven
    (SHORT) dit niveau, dus een hit op de trailing-SL levert per coin
    ALTIJD minimaal MIN_NET_PROFIT_PCT + PROFIT_MARGIN_PCT nettowinst op.
    """
    if entry is None or entry <= 0:
        return None
    floor, _improved = compute_breakeven_sl(
        entry,
        0.0 if direction == "LONG" else float("inf"),
        direction, coin)
    return floor


def get_guaranteed_min_profit_pct(coin):
    """De netto-winstmarge die bij elke BE-/trailing-SL-hit gegarandeerd is."""
    rt = get_roundtrip_cost_pct(coin)
    rt += CONFIG.MIN_NET_PROFIT_PCT + CONFIG.PROFIT_MARGIN_PCT
    if CONFIG.BE_SL_INCLUDE_PROFIT_MARGIN:
        rt += CONFIG.MIN_NET_PROFIT_PCT
    rt += CONFIG.BE_SL_EXTRA_BUFFER_PCT
    return rt


# =====================================================================
# PERSISTENTIE
# =====================================================================
def serialize_position(p):
    d = asdict(p)
    d["entry_time"] = p.entry_time.isoformat() if p.entry_time else None
    return d


def serialize_trade(t):
    d = asdict(t)
    d["entry_time"] = t.entry_time.isoformat() if t.entry_time else None
    d["exit_time"] = t.exit_time.isoformat() if t.exit_time else None
    return d


def save_state(bot):
    try:
        with bot.lock:
            state = {
                "saved_at": ams_now().isoformat(),
                "version": "v200-bitvavo-fluid5d-spot",
                "paper_balance": bot.paper_balance,
                "live_balance": bot.live_balance,
                "mode": bot.mode,
                "auto_trade": bot.auto_trade,
                "day_start_equity": bot.day_start_equity,
                "day_start_date": bot.day_start_date.isoformat() if bot.day_start_date else None,
                "realized_today": bot.realized_today,
                "halted_for_day": bot.halted_for_day,
                "positions": [serialize_position(p) for p in bot.positions],
                "closed_trades": [serialize_trade(t) for t in bot.closed_trades],
                "last_close_ts": {k: float(v) for k, v in bot._last_close_ts.items()},
            }
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(state, f, indent=2)
        os.replace(tmp, STATE_FILE)
    except Exception as e:
        log.error(f"save_state fout: {e}")


def load_state():
    try:
        if not os.path.exists(STATE_FILE):
            return None
        with open(STATE_FILE, "r") as f:
            return json.load(f)
    except Exception:
        return None


# =====================================================================
# STATE
# =====================================================================
@dataclass
class Position:
    coin: str
    symbol: str
    side: str
    entry_price: float
    size: float
    sl_price: float
    tp_price: float
    sl_source: str
    rr: float
    entry_time: datetime
    entry_zone_kind: str = ""
    entry_zone_top: float = 0.0
    entry_zone_bottom: float = 0.0
    trailing_active: bool = False      # v161: trailing UIT
    current_price: float = 0.0
    unrealized_pnl: float = 0.0
    tp_source: str = ""
    tp_capped: bool = False            # v174: TP geklemd tegen tegenzone
    tp_cap_reason: str = ""            # v174: reden van de cap
    flip_start_level: float = 0.0
    reserved_usdc: float = 0.0
    risk_usdc_at_entry: float = 0.0
    risk_pct_at_entry: float = 0.0
    sl_distance_pct_at_entry: float = 0.0
    slippage_assumption_pct: float = 0.0
    roundtrip_cost_pct: float = 0.0
    risk_usdc_after_fees: float = 0.0
    entry_reason: str = ""
    adopted_from_okx: bool = False
    flip_age_at_entry: int = -1
    net_unrealized_pnl: float = 0.0
    reduce_only: bool = False
    gf_line_at_entry: float = 0.0
    fictive_sl_at_entry: float = 0.0
    entry_ref_at_setup: float = 0.0
    triangle_bar_offset: int = 0
    tp_dist_pct_at_entry: float = 0.0
    gf_trailing_sl: float = 0.0        # legacy veld, blijft 0.0 (geen trailing)
    initial_size: float = 0.0
    tp1_done: bool = False
    tp2_done: bool = False
    partial_pnl_usdc: float = 0.0
    partial_count: int = 0
    # v47 (v178/v179): break-even-SL + trailing stop
    be_sl_applied: bool = False
    be_sl_price: float = 0.0
    be_sl_attempts: int = 0
    be_sl_waiting: bool = False
    be_sl_wait_reason: str = ""
    trailing_peak_price: float = 0.0
    trailing_sl_price: float = 0.0

    exchange_order_id: str = ""
    exchange_sl_order_id: str = ""
    exchange_tp_order_id: str = ""
    exchange_sl_trigger: float = 0.0
    exchange_tp_trigger: float = 0.0
    native_orders_placed: bool = False
    actual_filled_size: float = 0.0
    actual_entry_price: float = 0.0
    atr_at_entry: float = 0.0

    def update_pnl(self, price):
        self.current_price = price
        if self.side == "LONG":
            self.unrealized_pnl = (price - self.entry_price) * self.size
        else:
            self.unrealized_pnl = (self.entry_price - price) * self.size
        try:
            exit_costs = estimate_close_costs(self.coin, price, self.size)
            self.net_unrealized_pnl = self.unrealized_pnl - exit_costs
        except Exception:
            self.net_unrealized_pnl = self.unrealized_pnl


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
    rr: float
    risk_usdc_at_entry: float = 0.0
    risk_pct_at_entry: float = 0.0
    sl_distance_pct_at_entry: float = 0.0
    slippage_assumption_pct: float = 0.0
    entry_reason: str = ""
    flip_age_at_entry: int = -1
    net_unrealized_at_exit: float = 0.0
    reduce_only_close: bool = False
    partial_take: bool = False
    fictive_sl_at_entry: float = 0.0
    entry_ref_at_setup: float = 0.0
    triangle_bar_offset: int = 0
    fees_estimated_usdc: float = 0.0
    tp_capped: bool = False            # v174
    tp_cap_reason: str = ""            # v174


# =====================================================================
# BITVAVO TICKER (WebSocket)
# =====================================================================
class BitvavoTicker:
    def __init__(self, symbols):
        self.symbols = symbols
        self.prices = {}
        self.lock = threading.RLock()
        self._ws = None
        self._thread = None
        self._stop = False
        self._last_error = ""
        self._connected = False
        self._last_msg_time = 0.0

    def start(self):
        if not HAS_WEBSOCKET:
            log.warning("websocket-client niet geinstalleerd - fallback naar REST prijzen")
            return
        self._stop = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop = True
        try:
            if self._ws:
                self._ws.close()
        except Exception:
            pass

    def get_price(self, symbol):
        with self.lock:
            return self.prices.get(symbol)

    def is_connected(self):
        return self._connected

    def get_ws_info(self):
        return {
            "connected": self._connected,
            "last_error": self._last_error,
            "last_msg_age_sec": (time.time() - self._last_msg_time)
                                 if self._last_msg_time > 0 else -1,
            "symbols_seen": len(self.prices),
        }

    def _run(self):
        while not self._stop:
            try:
                self._ws = WebSocketApp(
                    CONFIG.WS_URL,
                    on_open=self._on_open,
                    on_message=self._on_message,
                    on_error=self._on_error,
                    on_close=self._on_close,
                )
                self._ws.run_forever(ping_interval=20, ping_timeout=10)
            except Exception as e:
                self._last_error = f"{type(e).__name__}: {e}"
            finally:
                self._connected = False
                try:
                    if self._ws:
                        self._ws.close()
                except Exception:
                    pass
            if self._stop:
                break
            time.sleep(CONFIG.WS_RECONNECT_DELAY)

    def _on_open(self, ws):
        self._connected = True
        self._last_msg_time = time.time()
        sub = {"action": "subscribe",
               "channels": [{"name": "ticker", "markets": self.symbols}]}
        try:
            ws.send(json.dumps(sub))
            log.info(f"WS verbonden - {len(self.symbols)} Bitvavo tickers: {self.symbols}")
        except Exception as e:
            self._last_error = f"subscribe fail: {e}"

    def _on_message(self, ws, message):
        try:
            self._last_msg_time = time.time()
            data = json.loads(message)
            if data.get("event") != "ticker":
                return
            sym = data.get("market")
            price = data.get("lastPrice") or data.get("bestBid") or data.get("bestAsk")
            if sym and price is not None:
                with self.lock:
                    self.prices[sym] = float(price)
        except Exception:
            pass

    def _on_error(self, ws, error):
        try:
            self._last_error = f"{type(error).__name__}: {error}"
        except Exception:
            self._last_error = str(error)

    def _on_close(self, ws, *args):
        self._connected = False


# =====================================================================
# BITVAVO EXCHANGE
# =====================================================================
class BitvavoExchange:
    SPOT_ONLY = True

    @staticmethod
    def _validate_spot_order(side, order_type, order_body, spot_close=False):
        if side not in ("buy", "sell"):
            return "alleen buy/sell spot-orders zijn toegestaan"
        if order_type not in ("market", "stopLoss", "takeProfit"):
            return f"orderType {order_type} is niet spot-toegestaan"
        if order_type in ("stopLoss", "takeProfit") and (not spot_close or side != "sell"):
            return "trigger-orders zijn alleen toegestaan als sell-close van een LONG-spotpositie"
        if side == "sell" and not spot_close:
            return "sell is alleen toegestaan als expliciete spot-close van een LONG-positie"
        forbidden = {"leverage", "marginMode", "tdMode", "posSide", "liquidationPrice"}
        if forbidden.intersection(order_body or {}):
            return "leverage/margin-velden zijn niet toegestaan op Bitvavo spot"
        return None

    def __init__(self, api_key, api_secret):
        self.api_key = api_key
        self.api_secret = api_secret
        self.base = CONFIG.BITVAVO_REST
        self.last_error = None
        self._client = None
        self.operator_id = int(CONFIG.OPERATOR_ID)

        if api_key and api_secret:
            try:
                from python_bitvavo_api.bitvavo import Bitvavo
                self._client = Bitvavo({
                    'APIKEY': api_key,
                    'APISECRET': api_secret,
                })
            except ImportError:
                log.error("python-bitvavo-api niet geinstalleerd! pip install python-bitvavo-api")
                self._client = None
        # v166-fix: echte per-market amountPrecision ophalen (fallback =
        # statische AMOUNT_PRECISIONS map)
        self.fetch_market_precisions()
    @property
    def apiKey(self):
        return self.api_key

    def _public_get(self, path, params=None):
        try:
            r = requests.get(self.base + path, params=params or {}, timeout=15)
            if r.status_code != 200:
                return None
            return r.json()
        except Exception:
            return None

    def fetch_market_precisions(self):
        """v166-fix: haal de echte amountPrecision per markt op van Bitvavo
        (/markets is een publiek endpoint) en cache die in CONFIG."""
        try:
            data = self._public_get("/markets")
            if isinstance(data, list):
                for m in data:
                    if not isinstance(m, dict):
                        continue
                    market = m.get("market", "")
                    prec = m.get("amountPrecision")
                    if market and prec is not None:
                        CONFIG.set_dynamic_amount_precision(market, prec)
        except Exception as ex_err:
            log.debug(f"fetch_market_precisions fout: {ex_err}")

    def _tf_bitvavo(self, interval):
        m = {
            "1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m",
            "1H": "1h", "4H": "4h", "12H": "12h", "1D": "1d",
            "60": "1h", "240": "4h", "720": "12h", "1440": "1d",
        }
        return m.get(str(interval), "1h")

    def fetch_ohlcv(self, market, interval, limit=500):
        iv = self._tf_bitvavo(interval)
        data = self._public_get(f"/{market}/candles",
                                {"interval": iv, "limit": min(limit, 1440)})
        if not data or not isinstance(data, list):
            return []
        out = []
        for row in data:
            if len(row) < 6:
                continue
            try:
                out.append([int(row[0]), float(row[1]), float(row[2]),
                            float(row[3]), float(row[4]), float(row[5])])
            except Exception:
                continue
        out.sort(key=lambda r: r[0])
        return out[-limit:]

    def fetch_ticker_price(self, market):
        data = self._public_get(f"/{market}/ticker/price")
        if isinstance(data, dict) and "price" in data:
            try:
                return float(data["price"])
            except Exception:
                return None
        return None

    def _call_bitvavo(self, method_name, *args, **kwargs):
        if self._client is None:
            self.last_error = "python-bitvavo-api niet beschikbaar"
            return None
        try:
            method = getattr(self._client, method_name)
            result = method(*args, **kwargs)
            if isinstance(result, dict) and result.get("errorCode"):
                self.last_error = f"errorCode {result.get('errorCode')}: {result.get('error')}"
                log.error(f"Bitvavo API fout: {self.last_error}")
                return None
            self.last_error = None
            return result
        except Exception as e:
            self.last_error = f"Exception: {e}"
            log.error(f"Bitvavo API exception: {e}")
            return None

    def fetch_balance(self):
        data = self._call_bitvavo("balance", {})
        result = {}
        if isinstance(data, list):
            for item in data:
                sym = item.get("symbol")
                try:
                    available = float(item.get("available", 0))
                    in_order = float(item.get("inOrder", 0))
                    total = available + in_order
                except Exception:
                    available = 0.0
                    in_order = 0.0
                    total = 0.0
                if sym:
                    result[sym] = {"total": total, "available": available, "inOrder": in_order}
        return result

    def fetch_usdc_balance_detailed(self):
        bal = self.fetch_balance()
        result = {"total": 0.0, "available": 0.0, "inOrder": 0.0, "error": self.last_error}
        if isinstance(bal, dict) and "USDC" in bal:
            result["total"] = float(bal["USDC"].get("total", 0.0))
            result["available"] = float(bal["USDC"].get("available", 0.0))
            result["inOrder"] = float(bal["USDC"].get("inOrder", 0.0))
            result["error"] = None
        return result

    def fetch_usdc_balance(self):
        bal = self.fetch_balance()
        if isinstance(bal, dict) and "USDC" in bal:
            return float(bal["USDC"].get("total", 0.0))
        return 0.0

    def fetch_coin_available(self, coin):
        bal = self.fetch_balance()
        if isinstance(bal, dict) and coin in bal:
            return float(bal[coin].get("available", 0.0))
        return 0.0

    def create_market_order(self, market, side, volume, spot_close=False):
        if self._client is None:
            self.last_error = "python-bitvavo-api niet beschikbaar"
            return {"ok": False, "error": self.last_error}
        side_norm = side
        order_body = {
            "amount": bitvavo_round_amount(volume, market),
            "operatorId": int(self.operator_id),
        }
        guard = self._validate_spot_order(side_norm, "market", order_body, spot_close)
        if guard:
            self.last_error = guard
            return {"ok": False, "error": guard}
        resp = self._call_bitvavo("placeOrder", market, side_norm, "market", order_body)
        if resp is None:
            return {"ok": False, "error": self.last_error or "no_response"}
        return {"ok": True, "result": resp}

    def create_market_buy_quote(self, market, quote_amount, fallback_price=None):
        if self._client is None:
            self.last_error = "python-bitvavo-api niet beschikbaar"
            return {"ok": False, "error": self.last_error}
        order_body = {
            "amountQuote": f"{quote_amount:.2f}",
            "operatorId": int(self.operator_id),
        }
        guard = self._validate_spot_order("buy", "market", order_body)
        if guard:
            self.last_error = guard
            return {"ok": False, "error": guard}
        resp = self._call_bitvavo("placeOrder", market, "buy", "market", order_body)
        if resp is not None:
            return {"ok": True, "result": resp}
        if fallback_price and fallback_price > 0:
            volume = quote_amount / fallback_price
            order_body2 = {
                "amount": bitvavo_round_amount(volume, market),
                "operatorId": int(self.operator_id),
            }
            guard2 = self._validate_spot_order("buy", "market", order_body2)
            if guard2:
                self.last_error = guard2
                return {"ok": False, "error": guard2}
            resp2 = self._call_bitvavo("placeOrder", market, "buy", "market", order_body2)
            if resp2 is not None:
                return {"ok": True, "result": resp2}
        return {"ok": False, "error": self.last_error or "no_response"}

    def _place_trigger_order(self, market, side, order_type, volume, trigger_price, spot_close=False):
        """v165-fix: gedeelde placer voor stopLoss/takeProfit.

        Bouwt het body met de gevalideerde, exact-gecasseerde
        triggerReference. Krijgt Bitvavo error 205 (triggerReference
        invalid), dan wordt automatisch de ladder lastTrade -> bestBid ->
        bestAsk doorlopen met dezelfde order."""
        if self._client is None:
            self.last_error = "python-bitvavo-api niet beschikbaar"
            return {"ok": False, "error": self.last_error}
        ladder = []
        ref0 = str(CONFIG.NATIVE_TRIGGER_REFERENCE)
        for ref in NATIVE_TRIGGER_REFERENCE_LADDER:
            if ref not in ladder:
                ladder.append(ref)
        if ref0 in ladder:
            ladder.remove(ref0)
        ladder.insert(0, ref0)

        last_err = None
        for ref in ladder:
            order_body = {
                "amount": bitvavo_round_amount(volume, market),
                "triggerType": CONFIG.NATIVE_TRIGGER_TYPE,
                "triggerAmount": bitvavo_round_price(trigger_price),
                "triggerReference": ref,
                "operatorId": int(self.operator_id),
            }
            guard = self._validate_spot_order(side, order_type, order_body, spot_close)
            if guard:
                return {"ok": False, "error": guard}
            resp = self._call_bitvavo("placeOrder", market, side, order_type, order_body)
            if resp is not None:
                self.last_error = None
                return {"ok": True, "result": resp, "triggerReference": ref}
            last_err = self.last_error or "no_response"
            if last_err and "errorCode 205" in str(last_err):
                log.warning(f"[trigger-order] {market} {order_type}: error 205 met "
                            f"triggerReference='{ref}' - probeer volgende referentie...")
                continue
            break
        return {"ok": False, "error": last_err or "no_response"}

    def create_stop_loss(self, market, side, volume, trigger_price, spot_close=False):
        if self._client is None:
            self.last_error = "python-bitvavo-api niet beschikbaar"
            return {"ok": False, "error": self.last_error}
        # v165-fix (error 205): via _place_trigger_order met retry-ladder en
        # exacte camelCase-referenties (lastTrade/bestBid/bestAsk).
        return self._place_trigger_order(market, side, "stopLoss", volume, trigger_price, spot_close)

    def create_take_profit(self, market, side, volume, trigger_price, spot_close=False):
        if self._client is None:
            self.last_error = "python-bitvavo-api niet beschikbaar"
            return {"ok": False, "error": self.last_error}
        return self._place_trigger_order(market, side, "takeProfit", volume, trigger_price, spot_close)

    def cancel_order(self, market, order_id):
        if self._client is None:
            self.last_error = "python-bitvavo-api niet beschikbaar"
            return {"ok": False, "error": self.last_error}
        resp = self._call_bitvavo("cancelOrder", market, str(order_id))
        if resp is None:
            return {"ok": False, "error": self.last_error or "no_response"}
        return {"ok": True, "result": resp}

    def get_order(self, market, order_id):
        if self._client is None:
            return None
        return self._call_bitvavo("getOrder", market, str(order_id))

    def get_open_orders(self, market):
        if self._client is None:
            return []
        resp = self._call_bitvavo("getOrders", market, {})
        if not isinstance(resp, list):
            return []
        open_status = {"new", "partiallyFilled", "active", "open"}
        return [o for o in resp if o.get("status") in open_status]


def make_exchange():
    return BitvavoExchange(BITVAVO_API_KEY, BITVAVO_API_SECRET)


def parse_order_result(result):
    if not isinstance(result, dict):
        return None, None
    filled_amount = None
    avg_price = None
    fills = result.get("fills")
    if isinstance(fills, list) and fills:
        total_amount = 0.0
        total_quote = 0.0
        for fill in fills:
            try:
                fp = float(fill.get("price", 0))
                fa = float(fill.get("amount", 0))
                if fp > 0 and fa > 0:
                    total_amount += fa
                    total_quote += fp * fa
            except (ValueError, TypeError):
                continue
        if total_amount > 0:
            filled_amount = total_amount
            avg_price = total_quote / total_amount
    if filled_amount is None:
        for key in ("filledAmount", "amountFilled", "amount"):
            v = result.get(key)
            if v is not None:
                try:
                    filled_amount = float(v)
                    break
                except (ValueError, TypeError):
                    pass
    if avg_price is None:
        for key in ("averagePrice", "avgPrice", "price"):
            v = result.get(key)
            if v is not None:
                try:
                    avg_price = float(v)
                    break
                except (ValueError, TypeError):
                    pass
    return filled_amount, avg_price


def _fetch_df_one_symbol(ex, market, tf, limit=500):
    try:
        o = ex.fetch_ohlcv(market, tf, limit=limit)
        if not o:
            return None
        df = pd.DataFrame(o, columns=["ts", "open", "high", "low", "close", "volume"])
        df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True).dt.tz_convert(AMS_TZ)
        df.set_index("ts", inplace=True)
        if len(df) == 0:
            return None
        return df
    except Exception:
        return None


def fetch_df_cached_multi(ex, coin, tf, limit=500):
    for sym in CONFIG.rest_symbols(coin):
        def _fetch(sym=sym):
            return _fetch_df_one_symbol(ex, sym, tf, limit)
        df = OHLC_CACHE.get(sym, tf, _fetch)
        if df is not None and len(df) > 0:
            return df, sym
    return None, None


# =====================================================================
# CHART RENDERER (matplotlib fallback)
# =====================================================================
class ChartRenderer:
    def __init__(self):
        self._cache: Dict[str, Tuple[float, str]] = {}
        self._last_good: Dict[str, str] = {}
        self._locks: Dict[str, threading.RLock] = {}
        self._meta_lock = threading.RLock()

    def _get_lock(self, coin):
        with self._meta_lock:
            lk = self._locks.get(coin)
            if lk is None:
                lk = threading.RLock()
                self._locks[coin] = lk
            return lk

    def invalidate(self, coin):
        with self._meta_lock:
            self._cache.pop(coin, None)

    def get_last_good(self, coin):
        with self._meta_lock:
            return self._last_good.get(coin)

    def get_png_base64(self, coin, df_1h, analysis, position=None,
                       status_reason=""):
        lock = self._get_lock(coin)
        with lock:
            now = time.time()
            with self._meta_lock:
                hit = self._cache.get(coin)
                if hit and (now - hit[0]) < CONFIG.CHART_RENDER_TTL_SEC:
                    return hit[1]
            b64 = None
            try:
                if df_1h is not None and len(df_1h) >= CONFIG.CHART_MIN_RENDER_ROWS:
                    b64 = self._render(coin, df_1h, analysis or {}, position)
            except Exception as e:
                log.error(f"[chart] {coin}: render fout: {type(e).__name__}: {e}")
                b64 = None
            if not b64:
                try:
                    b64 = self._render_placeholder(coin, df_1h, analysis, position,
                                                   status_reason or "geen live render")
                except Exception as e:
                    log.error(f"[chart] {coin}: placeholder fout: {type(e).__name__}: {e}")
                    b64 = None
            with self._meta_lock:
                if b64:
                    self._cache[coin] = (now, b64)
                    self._last_good[coin] = b64
                    return b64
                if coin in self._last_good:
                    return self._last_good[coin]
            try:
                return self._render_minimal(coin)
            except Exception:
                return "data:image/png;base64,"

    def _render_minimal(self, coin):
        with _MPL_LOCK:
            fig, ax = plt.subplots(figsize=(8, 3.2), dpi=80)
            try:
                fig.patch.set_facecolor("#0a0a1a")
                ax.set_facecolor("#0a0a1a")
                ax.text(0.5, 0.55, f"{coin}", color="#00ff88",
                        fontsize=26, ha="center", va="center", fontweight="bold")
                ax.text(0.5, 0.28, "chart initialiseren...", color="#88ddff",
                        fontsize=12, ha="center", va="center")
                ax.set_xticks([]); ax.set_yticks([])
                for s in ax.spines.values():
                    s.set_color("#333")
                fig.tight_layout()
                buf = io.BytesIO()
                fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
                return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
            finally:
                plt.close(fig)

    def _render_placeholder(self, coin, df, analysis, position, reason):
        with _MPL_LOCK:
            fig, ax = plt.subplots(figsize=(13, 6.2), dpi=100)
            try:
                fig.patch.set_facecolor("#0a0a1a")
                ax.set_facecolor("#0a0a1a")
                rows = 0
                if df is not None and len(df) > 0:
                    df_plot = df.tail(CONFIG.CHART_LOOKBACK_CANDLES).copy()
                    rows = len(df_plot)
                    x = np.arange(rows)
                    for i in x:
                        o = float(df_plot["open"].iloc[i])
                        c = float(df_plot["close"].iloc[i])
                        h = float(df_plot["high"].iloc[i])
                        l = float(df_plot["low"].iloc[i])
                        col = "#2ecc71" if c >= o else "#e74c3c"
                        ax.plot([i, i], [l, h], color=col, linewidth=0.9, alpha=0.85)
                        ax.add_patch(Rectangle((i - 0.32, min(o, c)), 0.64,
                                                max(abs(c - o), 1e-9),
                                                facecolor=col, edgecolor=col, alpha=0.9))
                    if rows > 1:
                        pad = (df_plot["high"].max() - df_plot["low"].min()) * 0.08
                        if pad <= 0:
                            pad = df_plot["close"].iloc[-1] * 0.01
                        ax.set_xlim(-2, rows + 2)
                        ax.set_ylim(df_plot["low"].min() - pad, df_plot["high"].max() + pad)
                    ax.tick_params(colors="#aaa", labelsize=8)
                    for s in ax.spines.values():
                        s.set_color("#444")
                    ax.grid(True, alpha=0.10, color="#666", linestyle="-", linewidth=0.5)
                else:
                    ax.text(0.5, 0.6, f"{coin}", color="#00ff88",
                            fontsize=26, ha="center", va="center", fontweight="bold")
                    ax.text(0.5, 0.35, "geen marktdata beschikbaar", color="#ffaa44",
                            fontsize=12, ha="center", va="center")
                    ax.set_xticks([]); ax.set_yticks([])
                    for s in ax.spines.values():
                        s.set_color("#333")
                sub = f"placeholder - {reason}"
                if rows:
                    sub += f" | candles: {rows}"
                ax.set_title(f"{coin}-USDC - 1H (Bitvavo v163)  |  {sub}  |  {ams_str('%d-%m %H:%M')} AMS",
                             color="#ffaa44", fontsize=12, fontweight="bold", pad=10)
                fig.tight_layout()
                buf = io.BytesIO()
                fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
                return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
            finally:
                plt.close(fig)

    def _render(self, coin, df, analysis, position):
        with _MPL_LOCK:
            n = CONFIG.CHART_LOOKBACK_CANDLES
            df_plot = df.tail(n).copy()
            rows = len(df_plot)
            dec = CONFIG.price_decimals(coin)

            gf_series = analysis.get("gf_series")
            gf_up_series = analysis.get("gf_up_series")
            go_long_series = analysis.get("go_long_series")
            go_short_series = analysis.get("go_short_series")
            macd_hist_series = analysis.get("macd_hist_series")
            rsi_series = analysis.get("rsi_series")
            # v48: macd-lijn + signaallijn voor het MACD-paneel
            macd_line_series = analysis.get("macd_line_series")
            macd_sig_series = analysis.get("macd_signal_series")

            gf_plot = gf_series.tail(rows).values if gf_series is not None else None
            gf_up_plot = gf_up_series.tail(rows).values if (gf_up_series is not None and gf_series is not None) else None
            go_long_plot = go_long_series.tail(rows).values if (go_long_series is not None and gf_series is not None) else None
            go_short_plot = go_short_series.tail(rows).values if (go_short_series is not None and gf_series is not None) else None
            hist_plot = macd_hist_series.tail(rows).values if macd_hist_series is not None else None
            rsi_plot = rsi_series.tail(rows).values if rsi_series is not None else None

            direction = None
            if position is not None:
                direction = position.side
            elif analysis.get("ok"):
                if analysis.get("long_entry"):
                    direction = "LONG"
                elif analysis.get("short_entry"):
                    direction = "SHORT"
                elif analysis.get("utbot_is_long", analysis.get("gf_is_up")):
                    direction = "LONG"
                else:
                    direction = None

            zones_all = analysis.get("zones_all", []) if analysis.get("ok") else []
            zones_vis = []
            offset = len(df) - rows
            for z in zones_all:
                zi = z.created_idx - offset
                if -20 <= zi <= rows:
                    zones_vis.append((z, max(0, zi)))

            entry_zone = None
            opposite_zone = None
            if analysis.get("ok") and direction:
                if direction == "LONG":
                    entry_zone = analysis.get("entry_long_zone")
                    opposite_zone = analysis.get("opposite_supply")
                else:
                    entry_zone = analysis.get("entry_short_zone")
                    opposite_zone = analysis.get("opposite_demand")

            sl = tp = None
            if position is not None:
                sl = position.sl_price
                tp = position.tp_price
                entry = position.entry_price
            else:
                entry = float(df_plot["close"].iloc[-1])

            fig = plt.figure(figsize=(14, 10), dpi=90)
            try:
                fig.patch.set_facecolor("#0a0a1a")
                gs = fig.add_gridspec(3, 1, height_ratios=[3, 1, 1], hspace=0.08)
                ax = fig.add_subplot(gs[0])
                ax_macd = fig.add_subplot(gs[1], sharex=ax)
                ax_rsi = fig.add_subplot(gs[2], sharex=ax)
                for a in (ax, ax_macd, ax_rsi):
                    a.set_facecolor("#0a0a1a")
                    a.tick_params(colors="#aaa", labelsize=8)
                    for s in a.spines.values():
                        s.set_color("#444")
                    a.grid(True, alpha=0.10, color="#666", linestyle="-", linewidth=0.5)

                x = np.arange(rows)
                for i in x:
                    o = float(df_plot["open"].iloc[i])
                    c = float(df_plot["close"].iloc[i])
                    h = float(df_plot["high"].iloc[i])
                    l = float(df_plot["low"].iloc[i])
                    color = "#2ecc71" if c >= o else "#e74c3c"
                    ax.plot([i, i], [l, h], color=color, linewidth=0.9, alpha=0.8)
                    ax.add_patch(Rectangle((i - 0.32, min(o, c)), 0.64,
                                            max(abs(c - o), 1e-9),
                                            facecolor=color, edgecolor=color, alpha=0.9))

                for z, zx in zones_vis:
                    if z.kind == "SUPPLY":
                        fill, edge = "#e74c3c", "#ff2222"
                        label = "SUPPLY"
                    else:
                        fill, edge = "#2ecc71", "#22ff66"
                        label = "DEMAND"
                    x1 = rows - 1
                    if x1 > zx:
                        ax.add_patch(Rectangle(
                            (zx, z.bottom), x1 - zx, z.top - z.bottom,
                            facecolor=fill, edgecolor=edge, linewidth=1.6,
                            alpha=0.22, zorder=2, linestyle="-"
                        ))
                        ax.text((zx + x1) / 2, (z.top + z.bottom) / 2, label,
                                color=edge, fontsize=8, fontweight="bold",
                                ha="center", va="center",
                                bbox=dict(boxstyle="round,pad=0.2",
                                          facecolor="#000", edgecolor=edge, alpha=0.75),
                                zorder=3)

                if entry_zone is not None:
                    edge = "#22ff66" if entry_zone.kind == "DEMAND" else "#ff2222"
                    ax.add_patch(Rectangle(
                        (0, entry_zone.bottom), rows - 1,
                        entry_zone.top - entry_zone.bottom,
                        facecolor=edge, edgecolor=edge, linewidth=2.4,
                        alpha=0.16, zorder=3, linestyle="--",
                    ))
                if opposite_zone is not None:
                    edge = "#ff2222" if opposite_zone.kind == "SUPPLY" else "#22ff66"
                    ax.add_patch(Rectangle(
                        (0, opposite_zone.bottom), rows - 1,
                        opposite_zone.top - opposite_zone.bottom,
                        facecolor=edge, edgecolor=edge, linewidth=2.4,
                        alpha=0.16, zorder=3, linestyle="--",
                    ))

                if gf_plot is not None and gf_up_plot is not None and not np.all(np.isnan(gf_plot)):
                    seg_start = 0
                    for i in range(1, len(gf_up_plot) + 1):
                        if i == len(gf_up_plot) or bool(gf_up_plot[i]) != bool(gf_up_plot[seg_start]):
                            seg = slice(seg_start, i)
                            col = "#00ff88" if bool(gf_up_plot[seg_start]) else "#ff3333"
                            ax.plot(x[seg], gf_plot[seg], color=col, linewidth=2.0,
                                    alpha=0.9, zorder=6)
                            seg_start = i

                    y_range_lo = float(df_plot["low"].min())
                    y_range_hi = float(df_plot["high"].max())
                    tri_off = (y_range_hi - y_range_lo) * 0.02
                    if tri_off <= 0:
                        tri_off = max(y_range_hi, 1.0) * 0.004
                    for i in range(0, rows):
                        is_go_long = bool(go_long_plot[i]) if go_long_plot is not None else (
                            i > 0 and bool(gf_up_plot[i]) and not bool(gf_up_plot[i - 1]))
                        is_go_short = bool(go_short_plot[i]) if go_short_plot is not None else (
                            i > 0 and (not bool(gf_up_plot[i])) and bool(gf_up_plot[i - 1]))
                        if is_go_long:
                            y = float(df_plot["low"].iloc[i]) - tri_off
                            ax.scatter([i], [y], color="#ffd700", s=190,
                                       marker="^", zorder=12, edgecolor="black",
                                       linewidth=1.2)
                        if is_go_short:
                            y = float(df_plot["high"].iloc[i]) + tri_off
                            ax.scatter([i], [y], color="#ff00ff", s=190,
                                       marker="v", zorder=12, edgecolor="black",
                                       linewidth=1.2)

                x1 = rows - 1
                xlabel = x1 + 1.5

                if entry is not None:
                    ax.axhline(entry, color="white", lw=2.4, ls="--", alpha=1.0, zorder=10)
                    ax.text(xlabel, entry, f"ENTRY\n{entry:,.{dec}f}",
                            color="white", fontsize=10, fontweight="bold",
                            va="center", ha="left",
                            bbox=dict(boxstyle="round,pad=0.4",
                                      facecolor="#000", edgecolor="white", lw=2.0),
                            zorder=11)
                if sl is not None:
                    ax.axhline(sl, color="#ff2222", lw=2.6, alpha=1.0, zorder=10)
                    ax.text(xlabel, sl, f"SL (vast/30m)\n{sl:,.{dec}f}",
                            color="#ff8888", fontsize=10, fontweight="bold",
                            va="center", ha="left",
                            bbox=dict(boxstyle="round,pad=0.4",
                                      facecolor="#2a0000", edgecolor="#ff2222", lw=2.0),
                            zorder=11)
                if tp is not None:
                    ax.axhline(tp, color="#22cc66", lw=2.6, alpha=1.0, zorder=10)
                    ax.text(xlabel, tp, f"TP (vast)\n{tp:,.{dec}f}",
                            color="#88ff88", fontsize=10, fontweight="bold",
                            va="center", ha="left",
                            bbox=dict(boxstyle="round,pad=0.4",
                                      facecolor="#002a00", edgecolor="#22cc66", lw=2.0),
                            zorder=11)

                title = f"{coin}-USDC (Bitvavo Fluid5d HTF 1H) | SMC Lite + UT Bot + WaveTrend | 4H EMA{CONFIG.HTF_EMA_PERIOD} | SPOT-ONLY | {ams_str('%d-%m %H:%M')} AMS"
                if direction:
                    title += f" | {direction}"
                if position is not None:
                    title += f" | uPnL ${position.unrealized_pnl:.2f}"
                    if position.native_orders_placed:
                        title += " | NATIVE"
                    if position.tp1_done:
                        title += " | TP1-OK"
                    if position.tp2_done:
                        title += " | TP2-OK"
                ax.set_title(title, color="#00ff88", fontsize=10, fontweight="bold", pad=10)

                ax.set_xlim(-2, rows + 14)
                price_candidates = [float(df_plot["high"].max()), float(df_plot["low"].min())]
                for v in (entry, sl, tp):
                    if v is not None and v > 0:
                        price_candidates.append(float(v))
                if entry_zone is not None:
                    price_candidates += [float(entry_zone.top), float(entry_zone.bottom)]
                if gf_plot is not None:
                    valid_gf = gf_plot[~np.isnan(gf_plot)]
                    if len(valid_gf) > 0:
                        price_candidates.append(float(valid_gf[-1]))
                pmin = min(price_candidates)
                pmax = max(price_candidates)
                pad = max((pmax - pmin) * 0.06, pmax * 0.002)
                ax.set_ylim(pmin - pad, pmax + pad)

                if hist_plot is not None and not np.all(np.isnan(hist_plot)):
                    colors = ["#2ecc71" if (v is not None and not np.isnan(v) and v >= 0) else "#e74c3c"
                               for v in hist_plot]
                    ax_macd.bar(x, hist_plot, color=colors, width=0.7, alpha=0.85)
                    ax_macd.axhline(0, color="#888", linewidth=1.0, linestyle="-")
                    # v48: macd-lijn (cyaan) + signaallijn (oranje)
                    if macd_line_series is not None and macd_sig_series is not None:
                        ml = np.asarray(macd_line_series.tail(rows).values, dtype=float)
                        ms = np.asarray(macd_sig_series.tail(rows).values, dtype=float)
                        if len(ml) == rows and len(ms) == rows and not np.all(np.isnan(ml)):
                            ax_macd.plot(x, ml, color="#00ccff", linewidth=1.2, alpha=0.9, label="MACD")
                            ax_macd.plot(x, ms, color="#ffaa00", linewidth=1.2, alpha=0.9, label="Signal")
                    ax_macd.set_ylabel("WaveTrend (10/21)", color="#aaa", fontsize=8)

                if rsi_plot is not None and not np.all(np.isnan(rsi_plot)):
                    ax_rsi.plot(x, rsi_plot, color="#ff66ff", linewidth=1.8, alpha=0.9)
                    # v47: RSI_UPPER/RSI_LOWER verwijderd uit de STRATEGIE (alleen RSI_MIDDLE);
                    # v48: 30/70 uitsluitend als visuele hulplijn op de chart.
                    ax_rsi.axhline(0, color="#ffffff", linestyle="-", linewidth=0.8, alpha=0.5)
                    ax_rsi.axhline(CONFIG.WT_OB_LEVEL, color="#aa66ff", linestyle="--", linewidth=0.6, alpha=0.5)
                    ax_rsi.axhline(CONFIG.WT_OS_LEVEL, color="#4db8ff", linestyle="--", linewidth=0.6, alpha=0.5)
                    ax_rsi.set_ylabel("WaveTrend signaal", color="#aaa", fontsize=8)

                ax.tick_params(labelbottom=False)
                ax_macd.tick_params(labelbottom=False)

                fig.tight_layout()
                buf = io.BytesIO()
                fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
                return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
            finally:
                plt.close(fig)


CHART_RENDERER = ChartRenderer()


# =====================================================================
# INTERACTIEVE PLOTLY CHART
# =====================================================================
def build_interactive_figure(coin, df, analysis, position=None, view=None):
    if not HAS_PLOTLY:
        return None
    n = CONFIG.CHART_LOOKBACK_CANDLES
    df_plot = df.tail(n).copy()
    rows = len(df_plot)
    if rows < 2:
        return go.Figure()
    analysis = analysis or {}

    gf_series = analysis.get("gf_series")
    gf_up_series = analysis.get("gf_up_series")
    go_long_series = analysis.get("go_long_series")
    go_short_series = analysis.get("go_short_series")
    macd_hist_series = analysis.get("macd_hist_series")
    rsi_series = analysis.get("rsi_series")
    # v48: macd-lijn + signaallijn voor het MACD-paneel
    macd_line_series = analysis.get("macd_line_series")
    macd_sig_series = analysis.get("macd_signal_series")

    gf_plot = gf_series.tail(rows) if gf_series is not None else None
    gf_up_plot = gf_up_series.tail(rows) if (gf_up_series is not None and gf_series is not None) else None
    go_long_plot = go_long_series.tail(rows) if (go_long_series is not None and gf_series is not None) else None
    go_short_plot = go_short_series.tail(rows) if (go_short_series is not None and gf_series is not None) else None
    hist_plot = macd_hist_series.tail(rows) if macd_hist_series is not None else None
    rsi_plot = rsi_series.tail(rows) if rsi_series is not None else None

    direction = None
    if position is not None:
        direction = position.side
    elif analysis.get("ok"):
        if analysis.get("long_entry"):
            direction = "LONG"
        elif analysis.get("short_entry"):
            direction = "SHORT"
        elif analysis.get("utbot_is_long", analysis.get("gf_is_up")):
            direction = "LONG"
        else:
            direction = None

    zones_all = analysis.get("zones_all", []) if analysis.get("ok") else []
    zones_vis = []
    offset = len(df) - rows
    for z in zones_all:
        zi = z.created_idx - offset
        if -20 <= zi <= rows:
            zones_vis.append((z, max(0, zi)))

    entry_zone = opposite_zone = None
    if analysis.get("ok") and direction:
        if direction == "LONG":
            entry_zone = analysis.get("entry_long_zone")
            opposite_zone = analysis.get("opposite_supply")
        else:
            entry_zone = analysis.get("entry_short_zone")
            opposite_zone = analysis.get("opposite_demand")

    sl = tp = None
    if position is not None:
        sl = position.sl_price
        tp = position.tp_price
        entry = position.entry_price
    else:
        entry = float(df_plot["close"].iloc[-1])

    x = list(df_plot.index)
    fig = make_subplots(rows=3, cols=1, shared_xaxes=True,
                        row_heights=[0.60, 0.20, 0.20],
                        vertical_spacing=0.03,
                        subplot_titles=(f"{coin}-USDC Bitvavo Fluid5d HTF - 1H", "WaveTrend (10/21)", "WaveTrend signaal"))

    fig.add_trace(go.Candlestick(
        x=x, open=df_plot["open"], high=df_plot["high"],
        low=df_plot["low"], close=df_plot["close"], name="OHLC",
        increasing=dict(line=dict(color="#2ecc71", width=1.2)),
        decreasing=dict(line=dict(color="#e74c3c", width=1.2)),
    ), row=1, col=1)

    if gf_plot is not None and gf_up_plot is not None and not np.all(np.isnan(gf_plot.values)):
        xg = list(gf_plot.index)
        vseg_up, vseg_dn = [], []
        seg_start = 0
        gu = list(gf_up_plot.values)
        def _flush(s, e, arr):
            for k in range(s, e):
                arr.append((xg[k], float(gf_plot.iloc[k])))
            arr.append((None, None))
        for i in range(1, len(gu) + 1):
            if i == len(gu) or bool(gu[i]) != bool(gu[seg_start]):
                arr = vseg_up if bool(gu[seg_start]) else vseg_dn
                _flush(seg_start, i, arr)
                seg_start = i
        if vseg_up:
            fig.add_trace(go.Scatter(x=[p[0] for p in vseg_up], y=[p[1] for p in vseg_up],
                                      mode="lines", line=dict(color="#00ff88", width=2),
                                      name="GF (groen)", hoverinfo="skip"), row=1, col=1)
        if vseg_dn:
            fig.add_trace(go.Scatter(x=[p[0] for p in vseg_dn], y=[p[1] for p in vseg_dn],
                                      mode="lines", line=dict(color="#ff3333", width=2),
                                      name="GF (rood)", hoverinfo="skip"), row=1, col=1)

        y_lo = float(df_plot["low"].min())
        y_hi = float(df_plot["high"].max())
        tri_off = (y_hi - y_lo) * 0.02
        if tri_off <= 0:
            tri_off = max(y_hi, 1.0) * 0.004
        gl_vals = list(go_long_plot.values) if go_long_plot is not None else None
        gs_vals = list(go_short_plot.values) if go_short_plot is not None else None
        up_flips = list(gf_up_plot.values)
        tri_long_x, tri_long_y, tri_short_x, tri_short_y = [], [], [], []
        for i in range(rows):
            is_go_long = bool(gl_vals[i]) if gl_vals is not None else (
                i > 0 and bool(up_flips[i]) and not bool(up_flips[i - 1]))
            is_go_short = bool(gs_vals[i]) if gs_vals is not None else (
                i > 0 and (not bool(up_flips[i])) and bool(up_flips[i - 1]))
            if is_go_long:
                tri_long_x.append(x[i])
                tri_long_y.append(float(df_plot["low"].iloc[i]) - tri_off)
            if is_go_short:
                tri_short_x.append(x[i])
                tri_short_y.append(float(df_plot["high"].iloc[i]) + tri_off)
        if tri_long_x:
            fig.add_trace(go.Scatter(x=tri_long_x, y=tri_long_y, mode="markers+text",
                                      marker=dict(symbol="triangle-up", size=13, color="#ffd700",
                                                  line=dict(color="black", width=1)),
                                      text=["L"] * len(tri_long_x), textposition="bottom center",
                                      textfont=dict(color="#ffd700", size=10),
                                      name="goLong", hoverinfo="skip"), row=1, col=1)
        if tri_short_x:
            fig.add_trace(go.Scatter(x=tri_short_x, y=tri_short_y, mode="markers+text",
                                      marker=dict(symbol="triangle-down", size=13, color="#ff00ff",
                                                  line=dict(color="black", width=1)),
                                      text=["S"] * len(tri_short_x), textposition="top center",
                                      textfont=dict(color="#ff00ff", size=10),
                                      name="goShort", hoverinfo="skip"), row=1, col=1)

    def _zone_shape(x0, x1, bottom, top, color, dash=None):
        return dict(type="rect", xref="x", yref="y",
                    x0=x0, x1=x1, y0=bottom, y1=top,
                    fillcolor=color, line=dict(color=color, width=1.5, dash=dash or "solid"),
                    opacity=0.18, layer="below")

    for z, zi in zones_vis:
        color = "#e74c3c" if z.kind == "SUPPLY" else "#2ecc71"
        if rows - 1 > zi:
            fig.add_shape(_zone_shape(x[max(0, zi)], x[rows - 1],
                                      z.bottom, z.top, color))

    if entry_zone is not None:
        color = "#22ff66" if entry_zone.kind == "DEMAND" else "#ff2222"
        fig.add_shape(_zone_shape(x[0], x[-1], entry_zone.bottom, entry_zone.top,
                                  color, dash="dash"))
    if opposite_zone is not None:
        color = "#ff2222" if opposite_zone.kind == "SUPPLY" else "#22ff66"
        fig.add_shape(_zone_shape(x[0], x[-1], opposite_zone.bottom, opposite_zone.top,
                                  color, dash="dash"))

    if entry is not None and entry > 0:
        fig.add_hline(y=entry, line=dict(color="white", width=2, dash="dash"), row=1, col=1)
    if sl is not None and sl > 0:
        fig.add_hline(y=sl, line=dict(color="#ff2222", width=2), row=1, col=1)
    if tp is not None and tp > 0:
        fig.add_hline(y=tp, line=dict(color="#22cc66", width=2), row=1, col=1)

    if hist_plot is not None and not np.all(np.isnan(hist_plot.values)):
        colors = ["#2ecc71" if (not np.isnan(v)) and v >= 0 else "#e74c3c"
                  for v in hist_plot.values]
        fig.add_trace(go.Bar(x=list(hist_plot.index), y=hist_plot.values,
                             marker_color=colors, name="WT histogram",
                             showlegend=False), row=2, col=1)
        fig.add_hline(y=0, line=dict(color="#888", width=1), row=2, col=1)
        # v48: macd-lijn (cyaan) + signaallijn (oranje)
        if macd_line_series is not None and macd_sig_series is not None:
            ml = macd_line_series.tail(rows)
            ms = macd_sig_series.tail(rows)
            if len(ml) == rows and not np.all(np.isnan(ml.values)):
                fig.add_trace(go.Scatter(x=list(ml.index), y=ml.values,
                                         mode="lines", line=dict(color="#00ccff", width=1.2),
                                         name="WT1", showlegend=False), row=2, col=1)
                fig.add_trace(go.Scatter(x=list(ms.index), y=ms.values,
                                         mode="lines", line=dict(color="#ffaa00", width=1.2),
                                         name="WT2", showlegend=False), row=2, col=1)

    if rsi_plot is not None and not np.all(np.isnan(rsi_plot.values)):
        fig.add_trace(go.Scatter(x=list(rsi_plot.index), y=rsi_plot.values,
                                 mode="lines", line=dict(color="#ff66ff", width=1.6),
                                 name="WT1 signaal", showlegend=False), row=3, col=1)
        # v47: RSI_UPPER/RSI_LOWER verwijderd uit de STRATEGIE (alleen RSI_MIDDLE);
        # v48: 30/70 uitsluitend als visuele hulplijn op de chart.
        for lvl, colr, dash_style in ((0, "#ffffff", "solid"),
                                      (CONFIG.WT_OB_LEVEL, "#aa66ff", "dash"),
                                      (CONFIG.WT_OS_LEVEL, "#4db8ff", "dash")):
            fig.add_hline(y=lvl, line=dict(color=colr, width=1, dash=dash_style),
                          row=3, col=1)

    title = f"{coin}-USDC (Bitvavo Fluid5d HTF 1H) | SMC Lite + UT Bot + WaveTrend | 4H EMA{CONFIG.HTF_EMA_PERIOD} | SPOT-ONLY | {ams_str('%d-%m %H:%M')} AMS"
    if direction:
        title += f" | {direction}"
    if position is not None:
        title += f" | uPnL ${position.unrealized_pnl:.2f}"
        if position.native_orders_placed:
            title += " | NATIVE"
        if position.tp1_done:
            title += " | TP1-OK"
        if position.tp2_done:
            title += " | TP2-OK"

    fig.update_layout(
        title=dict(text=title, font=dict(color="#00ff88", size=13)),
        template="plotly_dark",
        paper_bgcolor="#0a0a1a", plot_bgcolor="#0a0a1a",
        height=640, margin=dict(l=40, r=110, t=60, b=30),
        legend=dict(orientation="h", bgcolor="rgba(17,17,17,0.9)",
                    bordercolor="#333", borderwidth=1, font=dict(size=9)),
        xaxis=dict(rangeslider=dict(visible=False), showgrid=True, gridcolor="#222"),
        xaxis2=dict(showgrid=True, gridcolor="#222"),
        xaxis3=dict(showgrid=True, gridcolor="#222"),
        yaxis=dict(showgrid=True, gridcolor="#222"),
        yaxis2=dict(showgrid=True, gridcolor="#222"),
        yaxis3=dict(showgrid=True, gridcolor="#222"),
        hovermode="x unified",
    )

    if view:
        try:
            if view.get("x"):
                fig.layout.xaxis.range = list(view["x"])
                fig.layout.xaxis.autorange = False
            if view.get("y"):
                fig.layout.yaxis.range = list(view["y"])
                fig.layout.yaxis.autorange = False
        except Exception:
            pass

    return fig


def extract_relayout_ranges(relayout):
    if not isinstance(relayout, dict):
        return None
    view = {}
    def _rng(prefix):
        lo = relayout.get(f"{prefix}.range[0]")
        hi = relayout.get(f"{prefix}.range[1]")
        if lo is None or hi is None:
            r = relayout.get(f"{prefix}.range")
            if isinstance(r, (list, tuple)) and len(r) == 2:
                lo, hi = r[0], r[1]
        if lo is None or hi is None:
            return None
        return [lo, hi]
    for prefix, key in (("xaxis", "x"), ("yaxis", "y")):
        r = _rng(prefix)
        if r is not None:
            view[key] = r
    return view if view else None


# =====================================================================
# TRADING BOT  (v161: strategie = STDFN30)
# =====================================================================
class TradingBot:
    def __init__(self, config):
        self.cfg = config
        self.ex = make_exchange()
        self.running = False
        self.mode = "PAPER"
        self.auto_trade = config.AUTO_TRADE_DEFAULT
        self.allow_live_short = config.ALLOW_LIVE_SHORT

        self.lock = threading.RLock()
        self.positions: List[Position] = []
        self.closed_trades: List[ClosedTrade] = []

        self.thread: Optional[threading.Thread] = None

        self.last_tick_status: Dict[str, Dict] = {}
        self.log_lines: List[str] = []
        self.last_order_error: str = ""
        self.reconcile_report: Dict[str, Any] = {}
        self.mode_msg: str = ""

        self._last_close_ts: Dict[str, float] = {}
        self._last_open_orders_refresh = 0.0
        self._close_fail_count: Dict[str, int] = {}

        self.paper_balance = float(config.PAPER_START_USDC)
        self.live_balance = 0.0
        self.live_balance_details: Dict[str, float] = {
            "total": 0.0, "available": 0.0, "inOrder": 0.0
        }
        self.live_balance_last_error: str = ""
        self._balance_last_refresh = 0.0
        self._balance_logged = False

        self.day_start_equity = self.paper_balance
        self.day_start_date = ams_now().date()
        self.realized_today = 0.0
        self.halted_for_day = False

        self.skip_counters: Dict[str, Dict[str, int]] = {}
        # v165: anti-spam voor herhalende native order-fouten
        self._native_err_last: Dict[str, str] = {}
        self._last_entry_signature: Dict[str, str] = {}
        self._last_entry_signature_ts: Dict[str, float] = {}

        self._df_cache: Dict[str, pd.DataFrame] = {}
        self._df_symbol_used: Dict[str, str] = {}
        self._df_cache_lock = threading.RLock()
        self._analysis_cache: Dict[str, Dict] = {}
        # v48: aparte cache voor de chart-analyse (RSI/MACD/GF), zodat de
        # entry-gating de panelen op de charts niet meer leeg kan laten.
        self._chart_analysis_cache: Dict[str, Dict] = {}

        self._ws_symbols = [config.ws_symbol(c) for c in config.BASE_COINS]
        self.ticker = BitvavoTicker(self._ws_symbols)
        if USE_WEBSOCKET:
            self.ticker.start()

        self._load_state_file()

        if self.cfg.FORCE_PAPER_START and not self.positions:
            self.mode = "PAPER"

        self._refresh_balance(force=True)

        if self.cfg.RECONCILE_ON_STARTUP and API_KEYS_VALID and self.mode == "LIVE":
            try:
                self._reconcile_startup()
            except Exception as e:
                log.error(f"Reconciliation fout: {e}")
                self.reconcile_report = {"error": str(e)}

        self._reset_daily_stop()

        self.log(f"Bot Fluid5d HTF gestart - BITVAVO SPOT-ONLY - mode={self.mode} - "
                 f"paper=${self.paper_balance:.2f} - live=${self.live_balance:.2f} - "
                 f"strategy=SMC Lite+UT Bot+WaveTrend+4H EMA{CONFIG.HTF_EMA_PERIOD} - "
                 f"UTBot KV={config.UTBOT_KEY_VALUE}/ATR={config.UTBOT_ATR_PERIOD} - "
                 f"WT={config.WT_CHANNEL_LEN}/{config.WT_AVG_LEN} - "
                 f"RR=1:{config.RISK_REWARD:.1f} - COOLDOWN={config.COOLDOWN_SEC}s - "
                 f"SHORT=UIT - LEVERAGE=UIT")

        threading.Thread(target=self._warmup, daemon=True).start()
        if not HAS_PLOTLY:
            threading.Thread(target=self._chart_refresh_loop, daemon=True).start()

    def _reset_daily_stop(self):
        if not self.cfg.RESET_DAILY_STOP_ON_START:
            self.log("DAGSTOP RESET: UITGESCHAKELD via RESET_DAILY_STOP_ON_START=False")
            return
        with self.lock:
            old_realized = self.realized_today
            old_halted = self.halted_for_day
            self.day_start_date = ams_now().date()
            if self.mode == "PAPER":
                self.day_start_equity = self.paper_balance
            else:
                self.day_start_equity = self.live_balance if self.live_balance > 0 else self.paper_balance
            self.realized_today = 0.0
            self.halted_for_day = False
        self.log(f"DAGSTOP GERESET: realized ${old_realized:.4f} -> $0.00 | "
                 f"halted {old_halted} -> nee | dagstart equity ${self.day_start_equity:.2f}")
        save_state(self)

    def _reconcile_startup(self):
        log.info("=" * 60)
        log.info("STARTUP RECONCILIATION - Bitvavo SPOT")
        log.info("=" * 60)
        try:
            bal = self.ex.fetch_balance()
        except Exception as e:
            log.error(f"Kon balans niet ophalen: {e}")
            return
        if not isinstance(bal, dict):
            log.warning("Kon balans niet ophalen - reconciliatie overgeslagen")
            return

        tracked = {p.coin for p in self.positions}
        orphans = []
        for coin in self.cfg.BASE_COINS:
            if coin in tracked:
                continue
            if coin in bal:
                total = float(bal[coin].get("total", 0))
                if total > 0.00000001:
                    log.warning(f"  ORPHAN {coin}: balans={total:.8f} maar geen lokale positie")
                    orphans.append(coin)

        self.reconcile_report = {
            "orphans": orphans,
            "local_positions": sorted(tracked),
            "usdc": float(bal.get("USDC", {}).get("total", 0)) if "USDC" in bal else 0.0,
            "ts": ams_now().isoformat(),
        }
        log.info(f"Reconciliation klaar: {self.reconcile_report}")
        log.info("=" * 60)

    def _load_state_file(self):
        st = load_state()
        if not st:
            return
        try:
            self.paper_balance = float(st.get("paper_balance", self.paper_balance))
            self.live_balance = float(st.get("live_balance", self.live_balance))
            if st.get("mode") in ("PAPER", "LIVE"):
                self.mode = st["mode"]
            self.auto_trade = bool(st.get("auto_trade", self.auto_trade))
            self.day_start_equity = float(st.get("day_start_equity", self.paper_balance))
            if st.get("day_start_date"):
                try:
                    self.day_start_date = datetime.fromisoformat(st["day_start_date"]).date()
                except Exception:
                    pass
            self.realized_today = float(st.get("realized_today", 0.0))
            self.halted_for_day = bool(st.get("halted_for_day", False))

            lct = st.get("last_close_ts", {}) or {}
            for c, ts in lct.items():
                try:
                    self._last_close_ts[str(c).upper()] = float(ts)
                except Exception:
                    pass

            for p in st.get("positions", []):
                p["entry_time"] = (datetime.fromisoformat(p["entry_time"])
                                   if p.get("entry_time") else ams_now())
                allowed = {f for f in Position.__dataclass_fields__}
                p = {k: v for k, v in p.items() if k in allowed}
                if not p.get("initial_size"):
                    p["initial_size"] = float(p.get("size", 0) or 0)
                if p.get("side") != "LONG":
                    log.warning(f"Oude niet-LONG positie {p.get('coin')} niet geladen - Bitvavo spot-only")
                    continue
                self.positions.append(Position(**p))
            for t in st.get("closed_trades", []):
                t["entry_time"] = (datetime.fromisoformat(t["entry_time"])
                                   if t.get("entry_time") else ams_now())
                t["exit_time"] = (datetime.fromisoformat(t["exit_time"])
                                  if t.get("exit_time") else ams_now())
                allowed = {f for f in ClosedTrade.__dataclass_fields__}
                t = {k: v for k, v in t.items() if k in allowed}
                self.closed_trades.append(ClosedTrade(**t))
        except Exception as e:
            log.error(f"_load_state_file fout: {e}")

    @property
    def balance(self):
        if self.mode == "PAPER":
            return self.paper_balance
        return self.live_balance

    def _refresh_balance(self, force=False):
        now = time.time()
        if not force and (now - self._balance_last_refresh) < self.cfg.BALANCE_REFRESH_SEC:
            return self.live_balance
        if self.mode == "PAPER" and not API_KEYS_VALID:
            return self.paper_balance
        try:
            detail = self.ex.fetch_usdc_balance_detailed()
            self.live_balance_details = detail
            total = float(detail.get("total", 0.0))
            self.live_balance = total
            if detail.get("error"):
                self.live_balance_last_error = detail["error"]
            else:
                self.live_balance_last_error = ""
                if total > 0 and not self._balance_logged:
                    log.info(f"Bitvavo USDC: ${total:.2f} "
                             f"(avail ${detail.get('available', 0):.2f}, "
                             f"inOrder ${detail.get('inOrder', 0):.2f})")
                    self._balance_logged = True
        except Exception as e:
            self.live_balance_last_error = str(e)
            log.error(f"balance ophalen mislukt: {e}")
        self._balance_last_refresh = now
        return self.live_balance

    def get_equity(self):
        with self.lock:
            pos_value = sum(p.size * (p.current_price or p.entry_price)
                            for p in self.positions)
        if self.mode == "PAPER":
            return self.paper_balance + pos_value - sum(
                p.size * p.entry_price for p in self.positions
            ) + sum(p.unrealized_pnl for p in self.positions)
        self._refresh_balance()
        return self.live_balance + pos_value

    def log(self, msg):
        line = f"[{ams_str('%H:%M:%S')} AMS] {msg}"
        self.log_lines.append(line)
        self.log_lines = self.log_lines[-300:]
        log.info(msg)

    def get_position(self, coin):
        with self.lock:
            for p in self.positions:
                if p.coin == coin:
                    return p
        return None

    def _has_position(self, coin):
        with self.lock:
            return any(p.coin == coin for p in self.positions)

    def _check_daily_reset(self):
        today = ams_now().date()
        if today != self.day_start_date:
            eq_now = self.get_equity()
            with self.lock:
                self.day_start_date = today
                self.day_start_equity = eq_now
                self.realized_today = 0.0
                self.halted_for_day = False
            self.log(f"Nieuwe handelsdag (AMS) - start equity ${self.day_start_equity:.2f}")

    def _check_risk_limits(self, direction: Optional[str] = None):
        eq = self.get_equity()
        with self.lock:
            if eq < self.cfg.MIN_EQUITY_USDC:
                return False, f"Equity ${eq:.2f} < MIN ${self.cfg.MIN_EQUITY_USDC:.2f}"
            if self.day_start_equity > 0:
                loss_pct = self.realized_today / self.day_start_equity
                if loss_pct <= -self.cfg.MAX_DAILY_LOSS_PCT:
                    if not self.halted_for_day:
                        self.halted_for_day = True
                        self.log(f"DAGSTOP: verlies {loss_pct*100:.2f}%")
                    return False, f"Dagverlies {loss_pct*100:.2f}%"
            if self.halted_for_day:
                return False, "Dagstop actief"
            if len(self.positions) >= self.cfg.MAX_POSITIONS:
                return False, f"Max posities ({self.cfg.MAX_POSITIONS})"
            if direction and self.cfg.ONLY_ONE_DIRECTION_AT_A_TIME and self.positions:
                dirs = {p.side for p in self.positions}
                if direction not in dirs and len(dirs) > 0:
                    return False, f"Correlatie: alleen {','.join(dirs)} toegestaan"
            if direction:
                same = [p for p in self.positions if p.side == direction]
                if len(same) >= self.cfg.CORRELATION_MAX_SAME_DIRECTION:
                    return False, f"Max {self.cfg.CORRELATION_MAX_SAME_DIRECTION} posities in {direction}"
        return True, ""

    def start(self):
        with self.lock:
            if self.running:
                return
            self.running = True
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()
        self.log(f"Bot gestart (mode={self.mode})")

    def stop(self):
        self.running = False
        save_state(self)
        self.log("Bot gestopt")

    def _warmup(self):
        for coin in self.cfg.BASE_COINS:
            try:
                self._prefetch_coin(coin)
            except Exception as e:
                log.error(f"warmup {coin}: {e}")

    def _chart_refresh_loop(self):
        time.sleep(2)
        while True:
            for coin in self.cfg.BASE_COINS:
                try:
                    self.get_chart_image(coin, force_refresh=True)
                except Exception as e:
                    log.error(f"chart loop {coin}: {e}")
            time.sleep(self.cfg.CHART_REFRESH_SEC)

    def _prefetch_coin(self, coin):
        df_1h, sym1h = fetch_df_cached_multi(self.ex, coin, self.cfg.TF, self.cfg.FETCH_LIMIT)
        if df_1h is None or len(df_1h) < CONFIG.CHART_MIN_RENDER_ROWS:
            self.last_tick_status[coin] = {
                "error": f"geen 1H data ({sym1h})", "price": 0.0,
            }
            return
        with self._df_cache_lock:
            self._df_cache[coin] = df_1h
            if sym1h:
                self._df_symbol_used[coin] = sym1h
        try:
            df_4h, _ = fetch_df_cached_multi(
                self.ex, coin, self.cfg.HTF_TREND_TF, self.cfg.FETCH_LIMIT)
            entry = analyse_entry_1h(df_1h, coin=coin, df_4h=df_4h)
        except Exception as e:
            log.error(f"prefetch analyse {coin}: {e}")
            entry = {"ok": False}
        with self._df_cache_lock:
            self._analysis_cache[coin] = entry
        self.last_tick_status[coin] = {
            "ts": time.time(),
            "price": entry.get("price", 0.0) if entry.get("ok") else 0.0,
            "entry": entry,
            "has_position": self._has_position(coin),
            "symbol_used": sym1h or "",
        }
        try:
            self.get_chart_image(coin, force_refresh=True)
        except Exception as e:
            log.error(f"prefetch chart {coin}: {e}")

    def _loop(self):
        while self.running:
            try:
                self.tick()
            except Exception as e:
                log.error(f"Tick fout: {e}")
                traceback.print_exc()
            time.sleep(self.cfg.LOOP_SLEEP)

    def _current_price(self, coin, df_1h):
        ws_sym = self.cfg.ws_symbol(coin)
        p = self.ticker.get_price(ws_sym)
        if p is not None and p > 0:
            return p
        try:
            p2 = self.ex.fetch_ticker_price(self.cfg.rest_symbol(coin))
            if p2 is not None and p2 > 0:
                return p2
        except Exception:
            pass
        if df_1h is not None and len(df_1h) > 0:
            return float(df_1h["close"].iloc[-1])
        return None

    def tick(self):
        self._check_daily_reset()
        if self.mode == "LIVE":
            self._refresh_balance()

        try:
            self._monitor_native_orders()
        except Exception as e:
            log.error(f"native order monitor fout: {e}")

        for coin in self.cfg.BASE_COINS:
            try:
                self._tick_coin(coin)
            except Exception as e:
                log.error(f"tick {coin}: {e}")

        if int(time.time()) % 60 < self.cfg.LOOP_SLEEP:
            save_state(self)

    def _monitor_native_orders(self):
        if self.mode != "LIVE" or not self.cfg.NATIVE_SL_TP:
            return
        if not self.ex.apiKey or self.ex._client is None:
            return
        now = time.time()
        if (now - self._last_open_orders_refresh) < self.cfg.OPEN_ORDERS_REFRESH_SEC:
            return
        self._last_open_orders_refresh = now

        for pos in list(self.positions):
            if not pos.native_orders_placed:
                continue
            if pos.exchange_sl_order_id:
                try:
                    od = self.ex.get_order(pos.symbol, pos.exchange_sl_order_id)
                    if od and od.get("status") == "filled":
                        fill_price = safe_float(
                            od.get("price") or od.get("filledPrice") or od.get("triggerPrice"))
                        if fill_price <= 0:
                            fill_price = pos.sl_price
                        self.log(f"NATIVE SL gehit {pos.coin} @ ${format_price(pos.coin, fill_price)}")
                        if pos.exchange_tp_order_id:
                            try:
                                self.ex.cancel_order(pos.symbol, pos.exchange_tp_order_id)
                            except Exception:
                                pass
                        self._close_position_native(pos, fill_price, "SL_NATIVE")
                        continue
                except Exception as e:
                    log.debug(f"[monitor SL] {pos.coin}: {e}")
            if pos.exchange_tp_order_id and pos in self.positions:
                try:
                    od = self.ex.get_order(pos.symbol, pos.exchange_tp_order_id)
                    if od and od.get("status") == "filled":
                        fill_price = safe_float(
                            od.get("price") or od.get("filledPrice") or od.get("triggerPrice"))
                        if fill_price <= 0:
                            fill_price = pos.tp_price
                        self.log(f"NATIVE TP gehit {pos.coin} @ ${format_price(pos.coin, fill_price)}")
                        if pos.exchange_sl_order_id:
                            try:
                                self.ex.cancel_order(pos.symbol, pos.exchange_sl_order_id)
                            except Exception:
                                pass
                        self._close_position_native(pos, fill_price, "TP_NATIVE")
                        continue
                except Exception as e:
                    log.debug(f"[monitor TP] {pos.coin}: {e}")

    def _close_position_native(self, p, price, reason):
        with self.lock:
            if p not in self.positions:
                return
            try:
                self._cancel_native_orders_for(p)
            except Exception:
                pass
            if p.side == "LONG":
                pnl = (price - p.entry_price) * p.size
            else:
                pnl = (p.entry_price - price) * p.size
            slip = get_slippage(p.coin)
            fees = (p.entry_price * p.size * (self.cfg.FEE_RATE + slip) +
                    price * p.size * (self.cfg.FEE_RATE + slip))
            net = pnl - fees
            if self.mode == "PAPER":
                self.paper_balance += net
            else:
                self.live_balance += net
            self.realized_today += net

            self.closed_trades.append(ClosedTrade(
                coin=p.coin, side=p.side, entry_price=p.entry_price,
                exit_price=price, size=p.size, entry_time=p.entry_time,
                exit_time=ams_now(), realized_pnl=net, fees=fees,
                exit_reason=reason, sl_source=p.sl_source, rr=p.rr,
                risk_usdc_at_entry=p.risk_usdc_at_entry,
                risk_pct_at_entry=p.risk_pct_at_entry,
                sl_distance_pct_at_entry=p.sl_distance_pct_at_entry,
                slippage_assumption_pct=p.slippage_assumption_pct,
                fees_estimated_usdc=fees,
                entry_reason=p.entry_reason,
            tp_capped=p.tp_capped,
            tp_cap_reason=p.tp_cap_reason,
                flip_age_at_entry=p.flip_age_at_entry,
                fictive_sl_at_entry=p.fictive_sl_at_entry,
                entry_ref_at_setup=p.entry_ref_at_setup,
                triangle_bar_offset=p.triangle_bar_offset,
            ))
            self.positions.remove(p)
            self._last_close_ts[p.coin] = time.time()
            self.log(f"{reason} CLOSE {p.coin} @ ${format_price(p.coin, price)} | PnL=${net:.4f}")
            CHART_RENDERER.invalidate(p.coin)
            save_state(self)
            try:
                self._refresh_balance(force=True)
            except Exception:
                pass

    def _cancel_native_orders_for(self, p):
        if self.mode != "LIVE" or not self.cfg.NATIVE_SL_TP:
            return
        if not self.ex.apiKey or self.ex._client is None:
            return
        market = p.symbol
        for oid in (p.exchange_sl_order_id, p.exchange_tp_order_id):
            if not oid:
                continue
            try:
                res = self.ex.cancel_order(market, oid)
                if res.get("ok"):
                    self.log(f"native order {oid[:10]} geannuleerd voor {p.coin}")
            except Exception as e:
                log.debug(f"[cancel native] {p.coin} {oid}: {e}")
        p.exchange_sl_order_id = ""
        p.exchange_tp_order_id = ""
        p.native_orders_placed = False

    def _log_native_err(self, key: str, msg: str):
        """v165: logt een native-orderfout alleen als de tekst is gewijzigd,
        zodat error 205 niet elke 45s de log vervuilt."""
        if self._native_err_last.get(key) != msg:
            self._native_err_last[key] = msg
            self.log(msg)
        else:
            log.warning(msg)

    def _clear_native_err(self, key: str):
        if key in self._native_err_last:
            del self._native_err_last[key]

    def _sync_native_orders_for(self, p):
        if self.mode != "LIVE" or not self.cfg.NATIVE_SL_TP:
            return
        if not self.ex.apiKey or self.ex._client is None:
            return
        market = p.symbol
        close_side = "sell" if p.side == "LONG" else "buy"

        need_sl = (not p.exchange_sl_order_id) or (
            abs(p.exchange_sl_trigger - p.sl_price) / max(p.sl_price, 1e-9) > 1e-5
        )
        need_tp = (not p.exchange_tp_order_id) or (
            abs(p.exchange_tp_trigger - p.tp_price) / max(p.tp_price, 1e-9) > 1e-5
        )
        if not need_sl and not need_tp:
            p.native_orders_placed = True
            return

        if need_sl and p.exchange_sl_order_id:
            try:
                self.ex.cancel_order(market, p.exchange_sl_order_id)
            except Exception:
                pass
            p.exchange_sl_order_id = ""
        if need_tp and p.exchange_tp_order_id:
            try:
                self.ex.cancel_order(market, p.exchange_tp_order_id)
            except Exception:
                pass
            p.exchange_tp_order_id = ""

        if need_sl:
            res = self.ex.create_stop_loss(market, close_side, p.size, p.sl_price, spot_close=(p.side == "LONG"))
            if res.get("ok"):
                result = res.get("result") or {}
                oid = result.get("orderId") if isinstance(result, dict) else None
                p.exchange_sl_order_id = str(oid) if oid else ""
                p.exchange_sl_trigger = p.sl_price
                self._clear_native_err(f"{p.coin}:sl")
                self.log(f"native SL {p.coin} @ ${format_price(p.coin, p.sl_price)}"
                         f" (ref={res.get('triggerReference', CONFIG.NATIVE_TRIGGER_REFERENCE)})")
            else:
                self._log_native_err(f"{p.coin}:sl",
                                     f"native SL {p.coin} mislukt: {res.get('error')}")

        if need_tp:
            res = self.ex.create_take_profit(market, close_side, p.size, p.tp_price, spot_close=(p.side == "LONG"))
            if res.get("ok"):
                result = res.get("result") or {}
                oid = result.get("orderId") if isinstance(result, dict) else None
                p.exchange_tp_order_id = str(oid) if oid else ""
                p.exchange_tp_trigger = p.tp_price
                self._clear_native_err(f"{p.coin}:tp")
                self.log(f"native TP {p.coin} @ ${format_price(p.coin, p.tp_price)}"
                         f" (ref={res.get('triggerReference', CONFIG.NATIVE_TRIGGER_REFERENCE)})")
            else:
                self._log_native_err(f"{p.coin}:tp",
                                     f"native TP {p.coin} mislukt: {res.get('error')}")

        p.native_orders_placed = bool(p.exchange_sl_order_id or p.exchange_tp_order_id)

    def _cooldown_remaining(self, coin: str) -> float:
        if self.cfg.COOLDOWN_SEC <= 0:
            return 0.0
        last = self._last_close_ts.get(coin.upper(), 0.0)
        if last <= 0:
            return 0.0
        elapsed = time.time() - last
        remaining = self.cfg.COOLDOWN_SEC - elapsed
        return max(0.0, remaining)

    def _tick_coin(self, coin):
        df_1h, sym1h = fetch_df_cached_multi(self.ex, coin, self.cfg.TF, self.cfg.FETCH_LIMIT)

        if df_1h is None or len(df_1h) < CONFIG.CHART_MIN_RENDER_ROWS:
            self.last_tick_status[coin] = {"error": "no data 1H", "price": 0.0}
            return

        with self._df_cache_lock:
            self._df_cache[coin] = df_1h
            if sym1h:
                self._df_symbol_used[coin] = sym1h

        price = self._current_price(coin, df_1h)
        if price is None:
            return

        entry = {"ok": False}
        df_4h, _ = fetch_df_cached_multi(
            self.ex, coin, self.cfg.HTF_TREND_TF, self.cfg.FETCH_LIMIT)

        try:
            # v174: coin= meegeven
            entry = analyse_entry_1h(
                df_1h,
                coin=coin,
                df_4h=df_4h,
            )
        except Exception as e:
            log.error(f"analyse {coin}: {e}")

        with self._df_cache_lock:
            self._analysis_cache[coin] = entry

        # v193: SL komt primair uit de SMC supply/demand-zone
        # (FluidTrades SMC Lite); fallback = pullback-extreme / swing-SL.
        sl_zone_long = entry.get("entry_long_zone") if entry.get("ok") else None
        sl_zone_short = entry.get("entry_short_zone") if entry.get("ok") else None

        pos = self.get_position(coin)
        if pos is not None:
            pos.update_pnl(price)
            self._manage_position(pos, price, df_1h=df_1h, e=entry)
            pos = self.get_position(coin)

        long_entry = bool(entry.get("long_entry")) if entry.get("ok") else False
        short_entry = bool(entry.get("short_entry")) if entry.get("ok") else False

        short_entry = False  # Bitvavo spot: geen short-entries

        if long_entry and entry.get("ok"):
            tb = entry.get("utbot_sig_age_long")
            tb = 0 if tb is None else int(tb)
            if tb > self.cfg.SETUP_MAX_AGE_BARS:
                self.log(f"skip {coin}: LONG setup te oud ({tb} bars > {self.cfg.SETUP_MAX_AGE_BARS})")
                self._record_skip(coin, f"LONG setup te oud (>{self.cfg.SETUP_MAX_AGE_BARS} bars)")
                long_entry = False
        if short_entry and entry.get("ok"):
            tb = entry.get("utbot_sig_age_short")
            tb = 0 if tb is None else int(tb)
            if tb > self.cfg.SETUP_MAX_AGE_BARS:
                self.log(f"skip {coin}: SHORT setup te oud ({tb} bars > {self.cfg.SETUP_MAX_AGE_BARS})")
                self._record_skip(coin, f"SHORT setup te oud (>{self.cfg.SETUP_MAX_AGE_BARS} bars)")
                short_entry = False

        cd_remaining = self._cooldown_remaining(coin)
        if cd_remaining > 0:
            if long_entry or short_entry:
                self._record_skip(coin, f"cooldown {int(cd_remaining)}s")
            long_entry = False
            short_entry = False

        slip_now = get_slippage(coin)
        roundtrip_now = get_roundtrip_cost_pct(coin)

        skip_reasons = []
        if not self.auto_trade:
            skip_reasons.append("auto_trade OFF")
        else:
            ok_risk, reason_risk = self._check_risk_limits()
            if not ok_risk:
                skip_reasons.append(reason_risk)
            if self._has_position(coin):
                skip_reasons.append("already has position")
            if not entry.get("ok"):
                skip_reasons.append("1H entry data missing")
            if cd_remaining > 0:
                skip_reasons.append(f"cooldown {int(cd_remaining)}s")
            if entry.get("ok") and not long_entry and not short_entry:
                if not entry.get("htf_available", False):
                    skip_reasons.append("HTF: geen bruikbare 4H EMA50-data")
                elif entry.get("htf_direction", 0) == 0:
                    skip_reasons.append("HTF: 4H EMA50-richting neutraal")
                else:
                    if entry.get("utbot_sig_seen_long") and not entry.get("htf_long_ok"):
                        skip_reasons.append("HTF: LONG geblokkeerd (4H EMA50 loopt niet op)")
                    if entry.get("utbot_sig_seen_short") and not entry.get("htf_short_ok"):
                        skip_reasons.append("HTF: SHORT geblokkeerd (4H EMA50 loopt niet af)")
                if entry.get("utbot_sig_seen_long") or entry.get("utbot_sig_seen_short"):
                    if (not entry.get("long_on_time")) and (not entry.get("short_on_time")):
                        skip_reasons.append(
                            f"signaal buiten entry-venster "
                            f"({self.cfg.ENTRY_BAR_MIN}..{self.cfg.ENTRY_BAR_MAX} bars na signaal)")
                    # v195: UT Bot + SMC-zone voorwaarden
                    if not entry.get("long_pullback_ok") and not entry.get("short_pullback_ok"):
                        skip_reasons.append("SMC/UTBOT-bevestiging niet geldig op de signaal-candle")
                    if entry.get("utbot_sig_seen_long") and entry.get("long_on_time") \
                            and not entry.get("long_pullback_ok"):
                        if not entry.get("wt_long_ok", False):
                            skip_reasons.append("WAVETREND: LONG geblokkeerd (signaallijn niet blauw/bullish)")
                        if not entry.get("long_setup_confirmed", False):
                            skip_reasons.append("SMC/UTBOT: LONG geblokkeerd (geen geldige frisse demand-zone of zone-retest)")
                    if entry.get("utbot_sig_seen_short") and entry.get("short_on_time") \
                            and not entry.get("short_pullback_ok"):
                        if not entry.get("wt_short_ok", False):
                            skip_reasons.append("WAVETREND: SHORT geblokkeerd (signaallijn niet paars/bearish)")
                        if not entry.get("short_setup_confirmed", False):
                            skip_reasons.append("SMC/UTBOT: SHORT geblokkeerd (geen geldige frisse supply-zone of zone-retest)")
                    if entry.get("long_sl_too_far_pct") is not None:
                        skip_reasons.append(
                            f"LONG zone-SL te ver ({entry.get('long_sl_too_far_pct'):.1f}% > "
                            f"{CONFIG.SL_ABS_MAX_DISTANCE_PCT * 100.0:.0f}%)")
                    if entry.get("short_sl_too_far_pct") is not None:
                        skip_reasons.append(
                            f"SHORT zone-SL te ver ({entry.get('short_sl_too_far_pct'):.1f}% > "
                            f"{CONFIG.SL_ABS_MAX_DISTANCE_PCT * 100.0:.0f}%)")
                    if entry.get("long_setup_consumed"):
                        skip_reasons.append("LONG setup opgebruikt")
                    if entry.get("short_setup_consumed"):
                        skip_reasons.append("SHORT setup opgebruikt")
                    if entry.get("long_tp_reached"):
                        skip_reasons.append("LONG setup verbruikt (prijs al >= TP geweest sinds signaal)")
                    if entry.get("short_tp_reached"):
                        skip_reasons.append("SHORT setup verbruikt (prijs al <= TP geweest sinds signaal)")
                else:
                    skip_reasons.append("geen UT Bot-signaal binnen lookback")

        with self.lock:
            if coin not in self.skip_counters:
                self.skip_counters[coin] = {}
            for r in skip_reasons:
                key = r.split("(")[0].strip()[:60]
                self.skip_counters[coin][key] = self.skip_counters[coin].get(key, 0) + 1

        entry_reason = ""
        if long_entry:
            entry_reason = "SMC_DEMAND_ZONE_UTBOT_BUY_WT_BULL"
        elif short_entry:
            entry_reason = "SMC_SUPPLY_ZONE_UTBOT_SELL_WT_BEAR"

        self.last_tick_status[coin] = {
            "ts": time.time(),
            "price": price,
            "entry": entry,
            "has_position": pos is not None,
            "min_tp_pct": get_min_tp_distance_pct(coin) * 100,
            "slippage": slip_now,
            "slippage_source": "dyn" if self.cfg.DYN_SLIPPAGE_ENABLED else "static",
            "roundtrip_cost_pct": roundtrip_now,
            "utbot_stop": entry.get("utbot_stop", 0) if entry.get("ok") else 0,
            "utbot_is_long": bool(entry.get("utbot_is_long")) if entry.get("ok") else False,
            "utbot_sig_seen_long": bool(entry.get("utbot_sig_seen_long")) if entry.get("ok") else False,
            "utbot_sig_seen_short": bool(entry.get("utbot_sig_seen_short")) if entry.get("ok") else False,
            "utbot_sig_bar_long": entry.get("utbot_sig_bar_long") if entry.get("ok") else None,
            "utbot_sig_bar_short": entry.get("utbot_sig_bar_short") if entry.get("ok") else None,
            "wt1_now": entry.get("wt1_now", 0) if entry.get("ok") else 0,
            "htf_available": bool(entry.get("htf_available")) if entry.get("ok") else False,
            "htf_direction": entry.get("htf_direction", 0) if entry.get("ok") else 0,
            "htf_ema50": entry.get("htf_ema50") if entry.get("ok") else None,
            "htf_ema50_prev": entry.get("htf_ema50_prev") if entry.get("ok") else None,
            "htf_4h_ts": entry.get("htf_4h_ts") if entry.get("ok") else None,
            "htf_long_ok": bool(entry.get("htf_long_ok")) if entry.get("ok") else False,
            "htf_short_ok": bool(entry.get("htf_short_ok")) if entry.get("ok") else False,
            "long_pullback_ok": bool(entry.get("long_pullback_ok")) if entry.get("ok") else False,
            "short_pullback_ok": bool(entry.get("short_pullback_ok")) if entry.get("ok") else False,
            "long_cond_ok": bool(entry.get("long_cond_ok")) if entry.get("ok") else False,
            "short_cond_ok": bool(entry.get("short_cond_ok")) if entry.get("ok") else False,
            "long_entry": long_entry,
            "short_entry": short_entry,
            "long_tp_ref": entry.get("long_tp_ref") if entry.get("ok") else None,
            "long_setup_consumed": bool(entry.get("long_setup_consumed")) if entry.get("ok") else False,
            "long_tp_reached": bool(entry.get("long_tp_reached")) if entry.get("ok") else False,
            "long_tp_dist_pct": entry.get("long_tp_dist_pct") if entry.get("ok") else None,
            "long_tp_capped": bool(entry.get("long_tp_capped")) if entry.get("ok") else False,
            "long_tp_cap_reason": entry.get("long_tp_cap_reason") if entry.get("ok") else None,
            "short_tp_ref": entry.get("short_tp_ref") if entry.get("ok") else None,
            "short_setup_consumed": bool(entry.get("short_setup_consumed")) if entry.get("ok") else False,
            "short_tp_reached": bool(entry.get("short_tp_reached")) if entry.get("ok") else False,
            "short_tp_dist_pct": entry.get("short_tp_dist_pct") if entry.get("ok") else None,
            "short_tp_capped": bool(entry.get("short_tp_capped")) if entry.get("ok") else False,
            "short_tp_cap_reason": entry.get("short_tp_cap_reason") if entry.get("ok") else None,
            "entry_long_zone_ok": entry.get("entry_long_zone") is not None if entry.get("ok") else False,
            "entry_short_zone_ok": entry.get("entry_short_zone") is not None if entry.get("ok") else False,
            "long_sl_source": entry.get("long_sl_source") if entry.get("ok") else None,
            "short_sl_source": entry.get("short_sl_source") if entry.get("ok") else None,
            "long_sl_too_far_pct": entry.get("long_sl_too_far_pct") if entry.get("ok") else None,
            "short_sl_too_far_pct": entry.get("short_sl_too_far_pct") if entry.get("ok") else None,
            "swing_sl_long": entry.get("swing_sl_long") if entry.get("ok") else None,
            "swing_sl_short": entry.get("swing_sl_short") if entry.get("ok") else None,
            "entry_reason": entry_reason,
            "skip_reasons": list(skip_reasons),
            "skip_counters": dict(self.skip_counters.get(coin, {})),
            "symbol_used": sym1h or "",
            "spot_only": True,
            "risk_per_trade_pct": self.cfg.RISK_PER_TRADE_PCT,
            "risk_pct_coin": self.cfg.get_risk_pct(coin),
            "partial_tp_enabled": self.cfg.PARTIAL_TP_ENABLED,
            "partial_tp_fraction_1": self.cfg.PARTIAL_TP_FRACTION_1,
            "partial_tp_fraction_2": self.cfg.PARTIAL_TP_FRACTION_2,
            "partial_tp_level_1": self.cfg.PARTIAL_TP_LEVEL_1,
            "partial_tp_level_2": self.cfg.PARTIAL_TP_LEVEL_2,
            "max_positions": self.cfg.MAX_POSITIONS,
            "daily_stop_loss_pct": self.cfg.MAX_DAILY_LOSS_PCT,
            "setup_max_age_bars": self.cfg.SETUP_MAX_AGE_BARS,
            "cooldown_sec": self.cfg.COOLDOWN_SEC,
            "cooldown_remaining_sec": cd_remaining,
            "sl_source_30m": "SMC zone-SL (FluidTrades SMC Lite, 1H) | fallback: pullback-extreme / swing-SL",
            "sl_zone_30m_long": (sl_zone_long.top, sl_zone_long.bottom) if sl_zone_long else None,
            "sl_zone_30m_short": (sl_zone_short.top, sl_zone_short.bottom) if sl_zone_short else None,
            "last_order_error": self.last_order_error,
            "ws_price": self.ticker.get_price(
                self.cfg.ws_symbol(coin)
            ) or 0.0,
        }

        # Keep the retained dashboard callbacks informed by the new strategy.
        _lt = self.last_tick_status[coin]
        _lt.update({
            "gf_line": _lt.get("utbot_stop", 0),
            "gf_is_up": _lt.get("utbot_is_long", False),
            "long_triangle": _lt.get("utbot_sig_seen_long", False),
            "short_triangle": _lt.get("utbot_sig_seen_short", False),
            "triangle_bar_long": _lt.get("utbot_sig_bar_long"),
            "triangle_bar_short": _lt.get("utbot_sig_bar_short"),
            "triangle_age_long": entry.get("utbot_sig_age_long") if entry.get("ok") else None,
            "triangle_age_short": entry.get("utbot_sig_age_short") if entry.get("ok") else None,
            "ema200_30m_enabled": True,
            "ema200_30m_valid": _lt.get("htf_available", False),
            "ema200_30m_close": entry.get("htf_4h_price") if entry.get("ok") else None,
            "ema200_30m_value": _lt.get("htf_ema50"),
            "ema200_30m_long_ok": _lt.get("htf_long_ok", False),
            "ema200_30m_short_ok": _lt.get("htf_short_ok", False),
            "rsi": _lt.get("wt1_now", 0),
            "long_macd_rsi_ok": bool(entry.get("wt_long_ok")) if entry.get("ok") else False,
            "short_macd_rsi_ok": bool(entry.get("wt_short_ok")) if entry.get("ok") else False,
            "wt_long_ok": bool(entry.get("wt_long_ok")) if entry.get("ok") else False,
            "wt_short_ok": bool(entry.get("wt_short_ok")) if entry.get("ok") else False,
            "wt1_now": _lt.get("wt1_now", 0),
            "wt2_now": entry.get("wt2_now", 0) if entry.get("ok") else 0,
            "htf_4h_price": entry.get("htf_4h_price") if entry.get("ok") else None,
            "spot_only": True,
        })

        if not self.auto_trade:
            return

        if long_entry:
            ok, _ = self._check_risk_limits(direction="LONG")
            if not ok or self._has_position(coin):
                return
            if not entry.get("ok"):
                return
            # v186 (fix 3.8) + v198: entry-signature - dezelfde signaal-bar
            # kan niet tweemaal een entry geven. v198: de check geldt alleen
            # binnen de signature-TTL en de signature wordt PAS na een
            # geslaagde order vastgelegd (was: vooraf, waardoor een
            # mislukte order de coin voor de hele signaal-bar blokkeerde).
            _sig = f"LONG:{entry.get('utbot_sig_ts_long')}"
            _sig_age = time.time() - self._last_entry_signature_ts.get(coin, 0.0)
            if (self._last_entry_signature.get(coin) == _sig
                    and _sig_age < self.cfg.ENTRY_SIGNATURE_TTL_SEC):
                self.log(f"skip {coin}: LONG reeds geentrant op deze signaal-bar (signature)")
                self._record_skip(coin, "reeds geentrant op deze signaal-bar")
                return
            zone = entry.get("entry_long_zone")
            self._open_position(
                coin, price, "LONG", zone,
                opposite_zone=entry.get("opposite_supply"),
                swing_sl_fallback=entry.get("swing_sl_long"),
                atr_value=entry.get("atr", 0.0),
                entry_reason=entry_reason,
                flip_age=None,
                tp_ref=entry.get("long_tp_ref"),
                fictive_sl_ref=entry.get("long_fictive_sl_ref"),
                sl_source=entry.get("long_sl_source"),
                entry_ref=entry.get("long_entry_ref"),
                signal_bar_offset=entry.get("utbot_sig_bar_long"),
                zone_sl_30m=sl_zone_long,
                df_4h=df_4h,
            )
            # v198: signature pas vastzetten NA een geslaagde order
            if self._has_position(coin):
                self._last_entry_signature[coin] = _sig
                self._last_entry_signature_ts[coin] = time.time()
            else:
                self.log(f"skip {coin}: LONG order niet uitgevoerd - "
                         f"signature NIET vastgezet (retry op volgende tick mogelijk)")
            return

        return

    def _open_position(self, coin, price, direction, zone,
                       zone_sl_30m=None, gf_line=0.0, force=False,
                       entry_reason="", flip_age=None, tp_ref=None,
                       fictive_sl_ref=None, entry_ref=None,
                       triangle_bar_offset=None, opposite_zone=None,
                       atr_30m=None, swing_sl_fallback=0.0, atr_value=0.0,
                       sl_source=None, signal_bar_offset=None, df_4h=None):
        """Open one Bitvavo SPOT long. No margin or leverage path exists."""
        with self.lock:
            if direction != "LONG":
                self.log(f"skip {coin}: {direction} geblokkeerd - Bitvavo is spot-only")
                self._record_skip(coin, "alleen LONG op Bitvavo spot toegestaan")
                return
            if self._has_position(coin):
                self.log(f"skip {coin}: heeft al een positie")
                return

            if df_4h is None:
                df_4h, _ = fetch_df_cached_multi(
                    self.ex, coin, self.cfg.HTF_TREND_TF, self.cfg.FETCH_LIMIT)
            if not force:
                htf_trend = htf_ema50_direction(df_4h, self.cfg.HTF_EMA_PERIOD)
                if not htf_trend.get("available") or htf_trend.get("direction") != 1:
                    msg = f"HTF: LONG geblokkeerd (4H EMA50-richting {htf_trend.get('direction', 0)})"
                    self.log(f"skip {coin}: {msg}")
                    self._record_skip(coin, msg)
                    return

            cd_remaining = self._cooldown_remaining(coin)
            if cd_remaining > 0 and not force:
                self.log(f"skip {coin}: cooldown {int(cd_remaining)}s")
                return
            ok_corr, reason_corr = self._check_risk_limits(direction="LONG")
            if not ok_corr and not force:
                self.log(f"skip {coin}: {reason_corr}")
                self._record_skip(coin, f"risk: {reason_corr}")
                return

            # Primary SL: the SMC demand-zone bottom. Fallbacks are the
            # pullback/swing level supplied by analyse_entry_1h.
            real_sl = None
            sl_src = sl_source or "SMC_DEMAND_ZONE"
            if fictive_sl_ref is not None and float(fictive_sl_ref) > 0:
                real_sl = float(fictive_sl_ref)
            elif zone is not None and float(zone.bottom) > 0:
                real_sl = float(zone.bottom) - self.cfg.ZONE_SL_BUFFER_TICKS * self.cfg.get_tick_size(coin)
                sl_src = "SMC_DEMAND_ZONE"
            else:
                df_1h, _ = fetch_df_cached_multi(
                    self.ex, coin, self.cfg.TF, self.cfg.FETCH_LIMIT)
                swing_level = swing_sl_fallback
                if df_1h is not None and len(df_1h) > 20:
                    swing_level, _ = swing_sl_level(
                        df_1h, "LONG", self.cfg.SWING_SL_LOOKBACK)
                if swing_level is not None and float(swing_level) > 0:
                    real_sl = float(swing_level)
                    sl_src = "SWING_SL"

            if real_sl is None or real_sl <= 0:
                self.log(f"skip {coin}: SL=None ({sl_src})")
                self._record_skip(coin, f"SL=None ({sl_src})")
                return
            if atr_value and atr_value > 0:
                min_risk = self.cfg.SL_ZONE_ATR_MIN_MULT * float(atr_value)
                if abs(price - real_sl) < min_risk:
                    real_sl = price - min_risk
            real_sl = quantize_price(coin, real_sl)
            if real_sl <= 0 or real_sl >= price:
                self.log(f"skip {coin}: SL ligt niet onder de LONG-entry")
                self._record_skip(coin, "ongeldige LONG SL")
                return
            sl_dist_pct = abs(price - real_sl) / price
            if sl_dist_pct > self.cfg.SL_ABS_MAX_DISTANCE_PCT:
                msg = f"LONG zone-SL te ver ({sl_dist_pct * 100:.1f}%)"
                self.log(f"skip {coin}: {msg}")
                self._record_skip(coin, msg)
                return

            # TP is risk-reward based on the actual spot entry and SL.
            if tp_ref is not None and float(tp_ref) > 0:
                tp = float(tp_ref)
                tp_src = f"RR_FIXED_{sl_src}"
            else:
                tp, _rr, tp_src = compute_tp_rr(
                    price, real_sl, "LONG", self.cfg.RISK_REWARD)
            if tp is None or tp <= price:
                self.log(f"skip {coin}: TP ligt niet boven de LONG-entry")
                self._record_skip(coin, "ongeldige LONG TP")
                return
            tp = quantize_price(coin, tp)
            risk_at_entry = abs(price - real_sl)
            rr = abs(tp - price) / risk_at_entry if risk_at_entry > 0 else self.cfg.RISK_REWARD
            actual_tp_dist = abs(tp - price) / price
            min_tp = get_min_tp_distance_pct(coin)
            if actual_tp_dist < min_tp and not force:
                self.log(f"skip {coin}: TP te dichtbij ({actual_tp_dist * 100:.3f}%)")
                self._record_skip(coin, "TP te dichtbij")
                return
            if not force:
                tp1_dist_pct = actual_tp_dist * self.cfg.PARTIAL_TP_LEVEL_1
                min_tp1_pct = self.cfg.TP1_MIN_ROUNDTRIP_MULT * get_roundtrip_cost_pct(coin)
                if tp1_dist_pct < min_tp1_pct:
                    self.log(f"skip {coin}: TP1-afstand te klein voor netto-verwachting")
                    self._record_skip(coin, "TP1 netto-verwachting te klein")
                    return

            equity = self.get_equity()
            risk_pct_coin = self.cfg.get_risk_pct(coin)
            size_info = compute_size_for_risk_spot(
                equity=equity, entry=price, sl=real_sl,
                risk_pct=risk_pct_coin, coin=coin,
                max_risk_usdc=self.cfg.MAX_RISK_USDC_PER_TRADE,
                min_notional=self.cfg.MIN_NOTIONAL_USDC,
            )
            if size_info is None:
                self.log(f"skip {coin}: spot-size berekening faalde")
                self._record_skip(coin, "size < Bitvavo min_notional")
                return
            size = size_info["size"]
            notional = size_info["notional"]
            risk_usd = size_info["risk_usdc"]
            roundtrip_pct = size_info["roundtrip_pct"]
            actual_risk_pct = risk_usd / equity if equity > 0 else 0
            min_sz = self.cfg.get_min_order_size(coin)
            if size < min_sz and not force:
                self.log(f"skip {coin}: size {size:.8f} < min {min_sz}")
                self._record_skip(coin, "size < Bitvavo min_amount")
                return

            offset = signal_bar_offset if signal_bar_offset is not None else triangle_bar_offset
            pos = Position(
                coin=coin, symbol=self.cfg.rest_symbol(coin), side="LONG",
                entry_price=price, size=size, sl_price=real_sl, tp_price=tp,
                sl_source=sl_src, rr=rr, entry_time=ams_now(),
                entry_zone_kind=getattr(zone, "kind", "") if zone is not None else "",
                entry_zone_top=getattr(zone, "top", 0.0) if zone is not None else 0.0,
                entry_zone_bottom=getattr(zone, "bottom", 0.0) if zone is not None else 0.0,
                current_price=price, tp_source=tp_src, reserved_usdc=notional,
                risk_usdc_at_entry=risk_usd, risk_pct_at_entry=actual_risk_pct,
                sl_distance_pct_at_entry=sl_dist_pct,
                slippage_assumption_pct=get_slippage(coin),
                roundtrip_cost_pct=roundtrip_pct,
                risk_usdc_after_fees=size_info["risk_after_fees"],
                entry_reason=entry_reason,
                flip_age_at_entry=int(flip_age) if flip_age is not None else -1,
                initial_size=float(size), gf_line_at_entry=gf_line,
                fictive_sl_at_entry=real_sl,
                entry_ref_at_setup=float(entry_ref) if entry_ref is not None else price,
                triangle_bar_offset=int(offset) if offset is not None else 0,
                tp_dist_pct_at_entry=actual_tp_dist, atr_at_entry=float(atr_value or 0.0),
            )
            pos.update_pnl(price)
            self.positions.append(pos)
            self.log(f"OPEN LONG {coin} SPOT @ ${format_price(coin, price)} | "
                     f"SL=${format_price(coin, real_sl)} ({sl_src}) | "
                     f"TP=${format_price(coin, tp)} | RR=1:{rr:.2f} | "
                     f"size={size:.8f} | notional=${notional:.2f} | "
                     f"risk=${risk_usd:.4f} | fees~${size_info['fees_est']:.4f} | entry={entry_reason}")

            if self.mode == "LIVE" and self.ex.apiKey:
                # Spot buy only: never submit a sell-to-open or margin order.
                res = self.ex.create_market_buy_quote(
                    self.cfg.rest_symbol(coin), notional, fallback_price=price)
                if not res.get("ok"):
                    self.last_order_error = str(res.get("error"))
                    self.log(f"LIVE spot order mislukt: {res.get('error')}")
                    self.positions.remove(pos)
                    save_state(self)
                    return
                result = res.get("result") or {}
                oid = result.get("orderId") if isinstance(result, dict) else None
                pos.exchange_order_id = str(oid) if oid else ""
                self.last_order_error = ""
                filled_amount, avg_price = parse_order_result(result)
                if filled_amount and filled_amount > 0:
                    pos.actual_filled_size = filled_amount
                    pos.size = filled_amount
                if avg_price and avg_price > 0:
                    pos.actual_entry_price = avg_price
                    pos.entry_price = avg_price
                time.sleep(1.0)
                self._refresh_balance(force=True)
                if self.cfg.NATIVE_SL_TP:
                    try:
                        self._sync_native_orders_for(pos)
                    except Exception as e:
                        log.error(f"[native place] {coin}: {e}")
            CHART_RENDERER.invalidate(coin)
            save_state(self)

    def _partial_progress(self, p, price):
        if p.tp_price <= 0 or p.entry_price <= 0:
            return 0.0
        if p.side == "LONG":
            dist = p.tp_price - p.entry_price
            if dist <= 0:
                return 0.0
            return (price - p.entry_price) / dist
        else:
            dist = p.entry_price - p.tp_price
            if dist <= 0:
                return 0.0
            return (p.entry_price - price) / dist

    def _take_partial_locked(self, p, price, close_size, label):
        if close_size <= 0 or close_size >= p.size:
            return False

        # v166-fix: floor op exchange-precision VOOR de min-size checks,
        # zodat de daadwerkelijk verstuurde amount niet onder de
        # min-order-size of de precision-eis valt.
        close_size = float(bitvavo_round_amount(close_size, p.symbol))
        if close_size <= 0 or close_size >= p.size:
            return False

        min_sz = self.cfg.get_min_order_size(p.coin)
        if close_size < min_sz or (p.size - close_size) < min_sz:
            return False

        initial = p.initial_size if getattr(p, "initial_size", 0) > 0 else p.size

        if self.mode == "LIVE" and self.ex.apiKey:
            market = p.symbol
            for oid in (p.exchange_sl_order_id, p.exchange_tp_order_id):
                if oid:
                    try:
                        self.ex.cancel_order(market, oid)
                    except Exception as ex_err:
                        log.debug(f"cancel {oid[:8]} {p.coin}: {ex_err}")
            p.exchange_sl_order_id = ""
            p.exchange_tp_order_id = ""
            p.native_orders_placed = False

            close_side = "sell" if p.side == "LONG" else "buy"
            res = self.ex.create_market_order(market, close_side, close_size, spot_close=(p.side == "LONG"))
            if not res.get("ok"):
                self.log(f"waarschuwing {p.coin}: {label} partial order mislukt: {res.get('error')}")
                try:
                    self._sync_native_orders_for(p)
                except Exception:
                    pass
                return False

            result = res.get("result") or {}
            filled, avg = parse_order_result(result)
            if avg and avg > 0:
                price = avg
            if filled and filled > 0:
                close_size = filled

            time.sleep(0.4)

            remaining = p.size - close_size
            if remaining > min_sz:
                try:
                    self._sync_native_orders_for(p)
                except Exception:
                    pass

            self._refresh_balance(force=True)

        if p.side == "LONG":
            pnl = (price - p.entry_price) * close_size
        else:
            pnl = (p.entry_price - price) * close_size

        slip = get_slippage(p.coin)
        fees = (p.entry_price * close_size * (self.cfg.FEE_RATE + slip) +
                price * close_size * (self.cfg.FEE_RATE + slip))
        net = pnl - fees

        if self.mode == "PAPER":
            self.paper_balance += net
        else:
            self.live_balance += net
        self.realized_today += net

        p.size = p.size - close_size
        p.partial_pnl_usdc += net
        p.partial_count += 1
        p.update_pnl(price)

        self.closed_trades.append(ClosedTrade(
            coin=p.coin, side=p.side, entry_price=p.entry_price,
            exit_price=price, size=close_size, entry_time=p.entry_time,
            exit_time=ams_now(), realized_pnl=net, fees=fees,
            exit_reason=label, sl_source=p.sl_source, rr=p.rr,
            risk_usdc_at_entry=p.risk_usdc_at_entry,
            risk_pct_at_entry=p.risk_pct_at_entry,
            sl_distance_pct_at_entry=p.sl_distance_pct_at_entry,
            slippage_assumption_pct=p.slippage_assumption_pct,
            entry_reason=p.entry_reason,
            tp_capped=p.tp_capped,
            tp_cap_reason=p.tp_cap_reason,
            flip_age_at_entry=p.flip_age_at_entry,
            net_unrealized_at_exit=p.net_unrealized_pnl,
            reduce_only_close=True,
            partial_take=True,
            fictive_sl_at_entry=p.fictive_sl_at_entry,
            entry_ref_at_setup=p.entry_ref_at_setup,
            triangle_bar_offset=p.triangle_bar_offset,
        ))

        self.log(f"{label} {p.coin} @ ${format_price(p.coin, price)} | "
                 f"{close_size:.6f}/{initial:.6f} coins gesloten | "
                 f"PnL=${net:.4f} | restant={p.size:.6f} | "
                 f"partial-totaal ${p.partial_pnl_usdc:.4f}")

        if self.mode == "LIVE" and self.cfg.NATIVE_SL_TP:
            try:
                self._sync_native_orders_for(p)
            except Exception:
                pass

        CHART_RENDERER.invalidate(p.coin)
        save_state(self)
        return True

    def _manage_position(self, p, price, df_1h=None, e=None):
        with self.lock:
            if p.side != "LONG":
                self.log(f"{p.coin}: niet-LONG positie geblokkeerd - Bitvavo spot-only")
                return
            try:
                self._ensure_breakeven_sl_locked(p, price)
            except Exception as _be_err:
                log.warning(f"BE-SL check fout {p.coin}: {_be_err}\n{traceback.format_exc()}")
            try:
                self._update_trailing_stop_locked(p, price)
            except Exception as _trail_err:
                log.warning(f"TRAIL check fout {p.coin}: {_trail_err}\n{traceback.format_exc()}")

            if self.cfg.PARTIAL_TP_ENABLED and p.tp_price > 0 and p.size > 0:
                try:
                    progress = self._partial_progress(p, price)
                    initial = p.initial_size if getattr(p, "initial_size", 0) > 0 else p.size
                    min_sz = self.cfg.get_min_order_size(p.coin)
                    if initial >= 2 * min_sz:
                        if progress >= self.cfg.PARTIAL_TP_LEVEL_1 and not p.tp1_done:
                            close_size = initial * self.cfg.PARTIAL_TP_FRACTION_1
                            if self._take_partial_locked(p, price, close_size, "TP1_PARTIAL"):
                                p.tp1_done = True
                                save_state(self)
                            elif close_size < min_sz or p.size - close_size < min_sz:
                                p.tp1_done = True
                        if (p.tp1_done and not p.tp2_done
                                and progress >= self.cfg.PARTIAL_TP_LEVEL_2):
                            close_size = initial * self.cfg.PARTIAL_TP_FRACTION_2
                            if self._take_partial_locked(p, price, close_size, "TP2_PARTIAL"):
                                p.tp2_done = True
                                save_state(self)
                            elif close_size < min_sz or p.size - close_size < min_sz:
                                p.tp2_done = True
                except Exception as _err:
                    log.warning(f"PARTIAL-TP check fout {p.coin}: {_err}\n{traceback.format_exc()}")

            use_software_sl_tp = (
                self.mode == "PAPER"
                or not self.cfg.NATIVE_SL_TP
                or (self.cfg.SOFTWARE_FALLBACK_IF_NATIVE_FAILS and not p.native_orders_placed)
            )
            if use_software_sl_tp:
                if price <= p.sl_price:
                    self._close_position_locked(p, price, "SL")
                    return
                if price >= p.tp_price:
                    self._close_position_locked(p, price, "TP")
                    return
            if self.mode == "LIVE" and self.cfg.NATIVE_SL_TP:
                try:
                    self._sync_native_orders_for(p)
                except Exception:
                    log.error(f"[native sync] {p.coin}: {traceback.format_exc()}")

    def _ensure_breakeven_sl_locked(self, p, price):
        """Fluid5d BE-SL: independent of TP1, with an ATR/R buffer."""
        if not self.cfg.BE_SL_AFTER_TP1_ENABLED or p.side != "LONG":
            return
        if getattr(p, "be_sl_applied", False):
            return
        if p.entry_price <= 0 or p.sl_price <= 0:
            return
        risk_at_entry = abs(p.entry_price - p.sl_price)
        if risk_at_entry <= 0:
            risk_at_entry = abs(p.entry_price - getattr(p, "fictive_sl_at_entry", p.sl_price))
        if risk_at_entry <= 0:
            return
        be_target, _ = compute_breakeven_sl(p.entry_price, p.sl_price, p.side, p.coin)
        if be_target is None or not np.isfinite(be_target) or be_target <= 0:
            return
        atr_ref = safe_float(getattr(p, "atr_at_entry", 0.0))
        if atr_ref <= 0:
            atr_ref = risk_at_entry
        buffer = max(self.cfg.BE_TRIGGER_ATR_MULT * atr_ref,
                     self.cfg.BE_TRIGGER_MIN_R * risk_at_entry)
        if price < be_target + buffer:
            p.be_sl_waiting = True
            p.be_sl_wait_reason = "wachten op BE-trigger met ATR/R-buffer"
            return
        new_sl, improved = compute_breakeven_sl(
            p.entry_price, p.sl_price, p.side, p.coin)
        if new_sl is None or new_sl <= 0:
            return
        if not improved:
            p.be_sl_applied = True
            p.be_sl_price = p.sl_price
            p.be_sl_waiting = False
            return
        if new_sl >= p.tp_price:
            p.be_sl_applied = True
            p.be_sl_wait_reason = "BE-vloer voorbij TP; TP vuurt eerst"
            return
        eps = 0.0002
        if new_sl >= price * (1.0 - eps):
            p.be_sl_waiting = True
            p.be_sl_wait_reason = "BE-vloer te dicht bijaktuële prijs"
            return
        p.sl_price = new_sl
        p.be_sl_applied = True
        p.be_sl_price = new_sl
        p.be_sl_waiting = False
        p.be_sl_wait_reason = ""
        self.log(f"BE-SL {p.coin} LONG: SL -> ${format_price(p.coin, new_sl)}")
        CHART_RENDERER.invalidate(p.coin)
        save_state(self)

    def _update_trailing_stop_locked(self, p, price, atr_value=None):
        """Fluid5d trailing: activate at 1R and trail at 1x 1H ATR."""
        if not self.cfg.TRAILING_STOP_ENABLED or p.side != "LONG":
            return
        if p.entry_price <= 0 or p.sl_price <= 0 or p.tp_price <= 0:
            return
        if p.size <= 0 or price is None or price <= 0:
            return
        risk_frac = safe_float(getattr(p, "sl_distance_pct_at_entry", 0.0))
        if risk_frac <= 0:
            risk_frac = abs(p.entry_price - p.sl_price) / p.entry_price
        if risk_frac <= 0:
            return
        profit_r = ((price - p.entry_price) / p.entry_price) / risk_frac
        if profit_r < self.cfg.TRAILING_ACTIVATION_R:
            return
        atr_entry = safe_float(getattr(p, "atr_at_entry", 0.0))
        if atr_entry <= 0 and atr_value is not None:
            atr_entry = safe_float(atr_value)
        dist_abs = (self.cfg.TRAILING_ATR_MULT * atr_entry
                    if atr_entry > 0 else risk_frac * p.entry_price)
        if dist_abs <= 0:
            return
        peak = max(getattr(p, "trailing_peak_price", 0.0) or 0.0, price)
        p.trailing_peak_price = peak
        floor_sl = compute_guaranteed_floor_sl(p.entry_price, p.side, p.coin)
        if floor_sl is None or floor_sl <= 0:
            return
        candidate = peak - dist_abs
        tick = self.cfg.get_tick_size(p.coin)
        if tick > 0:
            candidate = tick * np.ceil(candidate / tick)
        if candidate >= p.tp_price:
            return
        new_sl = max(floor_sl, candidate)
        if new_sl <= p.sl_price:
            return
        if new_sl - p.sl_price < p.entry_price * self.cfg.TRAILING_STOP_MIN_STEP_PCT:
            return
        eps = 0.0002
        if new_sl >= price * (1.0 - eps) or new_sl >= p.tp_price:
            return
        p.sl_price = new_sl
        p.trailing_sl_price = new_sl
        p.trailing_active = True
        self.log(f"TRAIL {p.coin} LONG: SL -> ${format_price(p.coin, new_sl)} "
                 f"(peak=${format_price(p.coin, peak)})")
        CHART_RENDERER.invalidate(p.coin)
        save_state(self)

    def _close_position_locked(self, p, price, reason):
        if p not in self.positions:
            return
        try:
            self._cancel_native_orders_for(p)
        except Exception:
            pass

        sell_size = p.size
        if self.mode == "LIVE" and self.ex.apiKey:
            try:
                bal = self.ex.fetch_balance()
                if isinstance(bal, dict) and p.coin in bal:
                    available = float(bal[p.coin].get("available", 0.0))
                    if available <= 0:
                        self.log(f"{reason} CLOSE {p.coin}: beschikbaar = 0 - skip")
                        return
                    candidate = min(p.size, available * 0.999)
                    if candidate < p.size * 0.99:
                        self.log(f"{reason} CLOSE {p.coin}: size verlaagd "
                                 f"{p.size:.6f} -> {candidate:.6f}")
                    sell_size = candidate
            except Exception as e:
                log.error(f"[close] balance check {p.coin}: {e}")

        if sell_size <= 0:
            return

        if self.mode == "LIVE" and self.ex.apiKey:
            market = self.cfg.rest_symbol(p.coin)
            if p.side == "LONG":
                res = self.ex.create_market_order(market, "sell", sell_size, spot_close=(p.side == "LONG"))
            else:
                res = self.ex.create_market_order(market, "buy", sell_size, spot_close=False)

            if not res.get("ok"):
                self.last_order_error = str(res.get("error"))
                self.log(f"{reason} CLOSE {p.coin} MISLUKT: {res.get('error')}")
                return

            result = res.get("result") or {}
            actual_exit, avg_exit = parse_order_result(result)
            if avg_exit and avg_exit > 0:
                price = avg_exit
            if actual_exit and actual_exit > 0:
                sell_size = actual_exit

        if p.side == "LONG":
            pnl = (price - p.entry_price) * sell_size
        else:
            pnl = (p.entry_price - price) * sell_size

        slip = get_slippage(p.coin)
        fees = (p.entry_price * sell_size * (self.cfg.FEE_RATE + slip) +
                price * sell_size * (self.cfg.FEE_RATE + slip))
        net = pnl - fees

        if self.mode == "PAPER":
            self.paper_balance += net
        else:
            self.live_balance += net
        self.realized_today += net

        fees_estimated = (p.entry_price * sell_size *
                          (self.cfg.FEE_RATE + p.slippage_assumption_pct) +
                          price * sell_size *
                          (self.cfg.FEE_RATE + p.slippage_assumption_pct))

        self.closed_trades.append(ClosedTrade(
            coin=p.coin, side=p.side, entry_price=p.entry_price,
            exit_price=price, size=sell_size, entry_time=p.entry_time,
            exit_time=ams_now(), realized_pnl=net, fees=fees,
            exit_reason=reason, sl_source=p.sl_source, rr=p.rr,
            risk_usdc_at_entry=p.risk_usdc_at_entry,
            risk_pct_at_entry=p.risk_pct_at_entry,
            sl_distance_pct_at_entry=p.sl_distance_pct_at_entry,
            slippage_assumption_pct=p.slippage_assumption_pct,
            fees_estimated_usdc=fees_estimated,
            entry_reason=p.entry_reason,
            tp_capped=p.tp_capped,
            tp_cap_reason=p.tp_cap_reason,
            flip_age_at_entry=p.flip_age_at_entry,
            net_unrealized_at_exit=p.net_unrealized_pnl,
            reduce_only_close=False,
            fictive_sl_at_entry=p.fictive_sl_at_entry,
            entry_ref_at_setup=p.entry_ref_at_setup,
            triangle_bar_offset=p.triangle_bar_offset,
        ))
        self.positions.remove(p)
        self._last_close_ts[p.coin] = time.time()

        self.log(f"{reason} CLOSE {p.coin} @ ${format_price(p.coin, price)} | "
                 f"size={sell_size:.6f} | PnL=${net:.4f}")

        if self.mode == "LIVE" and self.ex.apiKey:
            self._refresh_balance(force=True)

        CHART_RENDERER.invalidate(p.coin)
        save_state(self)

    def _close_position(self, p, price, reason):
        with self.lock:
            self._close_position_locked(p, price, reason)

    def close_all(self):
        with self.lock:
            for p in list(self.positions):
                self._close_position_locked(p, p.current_price or p.entry_price, "MANUAL")

    def close_coin(self, coin):
        with self.lock:
            p = self.get_position(coin)
            if p is None:
                return False
            self._close_position_locked(p, p.current_price or p.entry_price, "MANUAL")
            return True

    def set_mode(self, mode: str):
        mode = mode.upper()
        if mode not in ("PAPER", "LIVE"):
            self.mode_msg = f"Ongeldige modus: {mode}"
            return self.mode
        if mode == self.mode:
            self.mode_msg = f"Al in {mode}-modus"
            return self.mode

        with self.lock:
            if self.positions:
                n = len(self.positions)
                self.log(f"Mode switch naar {mode}: {n} open posities worden gesloten")
                for p in list(self.positions):
                    try:
                        self._close_position_locked(p, p.current_price or p.entry_price,
                                                     f"MODE_SWITCH_{mode}")
                    except Exception as e:
                        self.log(f"Fout bij sluiten {p.coin}: {e}")

            old = self.mode
            self.mode = mode

            if mode == "LIVE":
                self._refresh_balance(force=True)
                if not self.ex.apiKey or self.ex._client is None:
                    self.mode = old
                    self.mode_msg = "LIVE mislukt: geen geldige API key/secret"
                    self.log(self.mode_msg)
                    return self.mode
                if self.live_balance < self.cfg.MIN_EQUITY_USDC:
                    self.mode = old
                    self.mode_msg = f"LIVE mislukt: USDC ${self.live_balance:.2f} < MIN ${self.cfg.MIN_EQUITY_USDC:.2f}"
                    self.log(self.mode_msg)
                    return self.mode
                self.mode_msg = (f"LIVE actief - USDC ${self.live_balance:.2f} - "
                                 f"native={'AAN' if self.cfg.NATIVE_SL_TP else 'UIT'} - "
                                 f"short=UIT (spot-only)")
                self.log(f"Mode: {old} -> LIVE | USDC ${self.live_balance:.2f}")
            else:
                self.mode_msg = f"PAPER actief - virtueel ${self.paper_balance:.2f}"
                self.log(f"Mode: {old} -> PAPER | paper ${self.paper_balance:.2f}")

            self._reset_daily_stop()
            save_state(self)
            return self.mode

    def toggle_auto(self):
        with self.lock:
            self.auto_trade = not self.auto_trade
        save_state(self)
        return self.auto_trade

    def toggle_live_short(self):
        self.allow_live_short = False
        self.log("Short blijft UIT: Bitvavo spot-only")
        return False

    def update_position_sl_tp(self, coin, sl, tp):
        with self.lock:
            p = self.get_position(coin)
            if p is None:
                return False
            changed = False
            if sl is not None and sl > 0:
                p.sl_price = quantize_price(coin, float(sl))
                changed = True
            if tp is not None and tp > 0:
                p.tp_price = quantize_price(coin, float(tp))
                changed = True
            if changed:
                self.log(f"SL/TP {coin} -> SL ${format_price(coin, p.sl_price)} "
                         f"TP ${format_price(coin, p.tp_price)}")
                if self.mode == "LIVE" and self.cfg.NATIVE_SL_TP:
                    try:
                        self._sync_native_orders_for(p)
                    except Exception as e:
                        log.error(f"[update sl/tp] {coin}: {e}")
                CHART_RENDERER.invalidate(coin)
                save_state(self)
            return changed

    def update_position_price(self, coin, entry):
        with self.lock:
            p = self.get_position(coin)
            if p is None or entry is None or entry <= 0:
                return False
            p.entry_price = float(entry)
            CHART_RENDERER.invalidate(coin)
            save_state(self)
            return True

    def manual_open(self, coin, direction):
        if direction != "LONG":
            self.log(f"manual {coin}: {direction} geblokkeerd - Bitvavo is spot-only")
            return
        with self.lock:
            if self._has_position(coin):
                return
        df_1h, _ = fetch_df_cached_multi(self.ex, coin, self.cfg.TF, self.cfg.FETCH_LIMIT)
        if df_1h is None or len(df_1h) < CONFIG.CHART_MIN_RENDER_ROWS:
            return
        df_4h, _ = fetch_df_cached_multi(
            self.ex, coin, self.cfg.HTF_TREND_TF, self.cfg.FETCH_LIMIT)
        price = self._current_price(coin, df_1h)
        if price is None:
            return
        try:
            analysis = analyse_entry_1h(df_1h, coin=coin, df_4h=df_4h)
        except Exception:
            analysis = {"ok": False}
        zone = analysis.get("entry_long_zone") if analysis.get("ok") else None
        self._open_position(
            coin, price, "LONG", zone,
            swing_sl_fallback=analysis.get("swing_sl_long"),
            atr_value=analysis.get("atr", 0.0),
            force=True, entry_reason="MANUAL_SPOT_LONG",
            tp_ref=analysis.get("long_tp_ref"),
            fictive_sl_ref=analysis.get("long_fictive_sl_ref"),
            sl_source=analysis.get("long_sl_source"),
            entry_ref=analysis.get("long_entry_ref"),
            signal_bar_offset=analysis.get("utbot_sig_bar_long"),
            df_4h=df_4h,
        )

    def get_chart_image(self, coin, force_refresh=False):
        with self._df_cache_lock:
            df = self._df_cache.get(coin)
            analysis = self._analysis_cache.get(coin)
        if df is None or len(df) < CONFIG.CHART_MIN_RENDER_ROWS:
            try:
                df_new, sym = fetch_df_cached_multi(
                    self.ex, coin, self.cfg.TF, self.cfg.FETCH_LIMIT)
                if df_new is not None and len(df_new) >= CONFIG.CHART_MIN_RENDER_ROWS:
                    with self._df_cache_lock:
                        self._df_cache[coin] = df_new
                        if sym:
                            self._df_symbol_used[coin] = sym
                    df = df_new
                    if analysis is None:
                        try:
                            df_4h, _ = fetch_df_cached_multi(
                                self.ex, coin, self.cfg.HTF_TREND_TF, self.cfg.FETCH_LIMIT)
                            analysis = analyse_entry_1h(df, coin=coin, df_4h=df_4h)
                            with self._df_cache_lock:
                                self._analysis_cache[coin] = analysis
                        except Exception:
                            pass
            except Exception as e:
                log.error(f"chart fetch {coin}: {e}")
        if force_refresh:
            CHART_RENDERER.invalidate(coin)
        # v48: chart-analyse-fallback. Als de entry-analyse niet beschikbaar
        # is (buiten het candle-sluitingsvenster of bij een lege cache),
        # bereken dan een aparte analyse op gesloten candles uitsluitend
        # voor de charts, zodat MACD/RSI/GF altijd op de chart staan.
        if df is not None and len(df) >= 60 and (analysis is None or not analysis.get("ok")):
            try:
                with self._df_cache_lock:
                    ca = self._chart_analysis_cache.get(coin)
                if ca is None or not ca.get("ok"):
                    ca = compute_chart_analysis(self.ex, coin, df)
                    with self._df_cache_lock:
                        self._chart_analysis_cache[coin] = ca
                if ca and ca.get("ok"):
                    analysis = ca
            except Exception as e:
                log.error(f"[chart] fallback analyse {coin}: {e}")
        pos = self.get_position(coin)
        status_reason = ""
        if df is None or len(df) < CONFIG.CHART_MIN_RENDER_ROWS:
            status_reason = "geen marktdata"
        elif analysis is None or not analysis.get("ok"):
            status_reason = "analyse niet beschikbaar"
        return CHART_RENDERER.get_png_base64(coin, df, analysis, pos,
                                              status_reason=status_reason)

    def get_chart_image_safe(self, coin) -> str:
        try:
            b = self.get_chart_image(coin)
            if b and b.startswith("data:image/png;base64,") and len(b) > 500:
                return b
            return CHART_RENDERER._render_minimal(coin)
        except Exception as e:
            log.error(f"chart safe {coin}: {e}")
            try:
                return CHART_RENDERER._render_minimal(coin)
            except Exception:
                return CHART_RENDERER.get_last_good(coin) or ""

    def get_status(self):
        with self.lock:
            total_pnl = sum(t.realized_pnl for t in self.closed_trades)
            total_fees = sum(t.fees for t in self.closed_trades)
            wins = sum(1 for t in self.closed_trades if t.realized_pnl > 0)
            win_rate = (wins / len(self.closed_trades) * 100) if self.closed_trades else 0
            ws_info = self.ticker.get_ws_info()
            partial_takes = sum(1 for t in self.closed_trades
                                if getattr(t, "partial_take", False))
            positions_snapshot = [asdict(p) for p in self.positions]
            closed_snapshot = [asdict(t) for t in self.closed_trades]
            logs_snapshot = list(self.log_lines[-80:])
            reconcile = dict(self.reconcile_report)

        return {
            "running": self.running,
            "mode": self.mode,
            "auto_trade": self.auto_trade,
            "allow_live_short": self.allow_live_short,
            "mode_msg": self.mode_msg,
            "balance": self.balance,
            "paper_balance": self.paper_balance,
            "live_balance": self.live_balance,
            "live_balance_details": dict(self.live_balance_details),
            "live_balance_last_error": self.live_balance_last_error,
            "balance_age_sec": max(0.0, time.time() - self._balance_last_refresh)
                               if self._balance_last_refresh else -1,
            "equity": self.get_equity(),
            "day_start_equity": self.day_start_equity,
            "realized_today": self.realized_today,
            "halted_for_day": self.halted_for_day,
            "max_daily_loss_pct": self.cfg.MAX_DAILY_LOSS_PCT,
            "ws_info": ws_info,
            "positions": positions_snapshot,
            "closed_trades": closed_snapshot,
            "stats": {
                "total_trades": len(self.closed_trades),
                "win_rate": win_rate,
                "net_pnl": total_pnl,
                "total_fees": total_fees,
                "open_positions": len(self.positions),
                "partial_takes": partial_takes,
            },
            "last_tick": self.last_tick_status,
            "logs": logs_snapshot,
            "dyn_slippage_snapshot": DYN_SLIPPAGE.snapshot(),
            "last_order_error": self.last_order_error,
            "api_keys_valid": API_KEYS_VALID,
            "reconcile_report": reconcile,
            "entry_config": {
                "exchange": "Bitvavo SPOT (USDC)",
                "timezone": "Europe/Amsterdam",
                "quote": self.cfg.QUOTE,
                "mode": "SPOT - geen leverage",
                "timeframe": self.cfg.TF,
                "strategy": "Fluid5d_HTF v200 (SMC Lite + UT Bot + WaveTrend + 4H EMA50) - SPOT-ONLY",
                "paper_start_usdc": self.cfg.PAPER_START_USDC,
                "allow_live_short": self.allow_live_short,
                "native_sl_tp": self.cfg.NATIVE_SL_TP,
                "native_trigger_type": self.cfg.NATIVE_TRIGGER_TYPE,
                "operator_id": self.cfg.OPERATOR_ID,
                "gf_length": self.cfg.GF_LENGTH,
                "gf_poles": self.cfg.GF_POLES,
                "gf_std_length": self.cfg.GF_STD_LENGTH,
                "gf_std_dev": self.cfg.GF_STD_DEV,
                "gf_signal_lookback": self.cfg.GF_SIGNAL_LOOKBACK,
                "gf_setup_max_age_bars": self.cfg.GF_SETUP_MAX_AGE_BARS,
                "entry_bar_min": self.cfg.ENTRY_BAR_MIN,
                "entry_bar_max": self.cfg.ENTRY_BAR_MAX,
                "gf_touch_exit_only": self.cfg.GF_TOUCH_EXIT_ONLY,
                # v163: nieuwe strategie-vlaggen (STDFN40/v174)
                "stoch_4h_enabled": self.cfg.STOCH_4H_ENABLED,
                "stoch_4h_k_length": self.cfg.STOCH_4H_K_LENGTH,
                "stoch_4h_k_smoothing": self.cfg.STOCH_4H_K_SMOOTHING,
                "stoch_4h_d_smoothing": self.cfg.STOCH_4H_D_SMOOTHING,
                "macd_hist_expanding_enabled": self.cfg.MACD_HIST_EXPANDING_ENABLED,
                "tp_zone_cap_enabled": self.cfg.TP_ZONE_CAP_ENABLED,
                "tp_zone_buffer_pct": self.cfg.TP_ZONE_BUFFER_PCT,
                "tp_zone_min_distance_pct": self.cfg.TP_ZONE_MIN_DISTANCE_PCT,
                "risk_per_trade_pct_per_coin": dict(self.cfg.RISK_PER_TRADE_PCT_PER_COIN),
                "cooldown_sec": self.cfg.COOLDOWN_SEC,
                "rsi_period": self.cfg.RSI_PERIOD,
                "rsi_middle": self.cfg.RSI_MIDDLE,
                "macd_fast": self.cfg.MACD_HTF_FAST,
                "macd_slow": self.cfg.MACD_HTF_SLOW,
                "macd_sig": self.cfg.MACD_HTF_SIG,
                "fee_rate": self.cfg.FEE_RATE,
                "min_net_profit_pct": self.cfg.MIN_NET_PROFIT_PCT,
                "profit_margin_pct": self.cfg.PROFIT_MARGIN_PCT,
                "risk_reward": self.cfg.RISK_REWARD,
                "risk_per_trade_pct": self.cfg.RISK_PER_TRADE_PCT,
                "max_risk_usdc_per_trade": self.cfg.MAX_RISK_USDC_PER_TRADE,
                "min_notional_usdc": self.cfg.MIN_NOTIONAL_USDC,
                "partial_tp_enabled": self.cfg.PARTIAL_TP_ENABLED,
                "partial_tp_fraction_1": self.cfg.PARTIAL_TP_FRACTION_1,
                "partial_tp_fraction_2": self.cfg.PARTIAL_TP_FRACTION_2,
                "partial_tp_level_1": self.cfg.PARTIAL_TP_LEVEL_1,
                "partial_tp_level_2": self.cfg.PARTIAL_TP_LEVEL_2,
                "partial_tp_summary": self.cfg.partial_tp_summary(),
                "max_positions": self.cfg.MAX_POSITIONS,
                "daily_stop_loss_pct": self.cfg.MAX_DAILY_LOSS_PCT,
                "reset_daily_stop_on_start": self.cfg.RESET_DAILY_STOP_ON_START,
                "only_one_direction": self.cfg.ONLY_ONE_DIRECTION_AT_A_TIME,
                "correlation_max_same_direction": self.cfg.CORRELATION_MAX_SAME_DIRECTION,
                "entry_timing": "LONG: verse SMC demand-zone + UT Bot BUY + WaveTrend bullish + bullish candle + 4H EMA50 opwaarts; SHORT is geblokkeerd op spot",
                "sl_mode": "REAL=1H SMC demand-zone-SL | fallback=pullback/swing | BE-SL los van TP1 | ATR-trailing na 1R",
                "tp_mode": f"RR 1:{self.cfg.RISK_REWARD:.1f} (TP op basis van SMC-SL)",
                "trailing_mode": "ATR-trailing na 1R met min-profit vloer (Fluid5d)",
                "ema200_30m_enabled": self.cfg.EMA200_30M_ENABLED,
                "ema200_30m_period": self.cfg.EMA200_30M_PERIOD,
                "smc_30m_enabled": self.cfg.SMC_30M_ENABLED,
                "smc_30m_tf": self.cfg.SMC_30M_TF,
                "smc_30m_zone_max_dist_pct": self.cfg.SMC_30M_ZONE_MAX_DIST_PCT,
                "dashboard_port": self.cfg.DASHBOARD_PORT,
                "api_key_present": bool(self.ex.apiKey),
                "api_keys_valid": API_KEYS_VALID,
                "signature_version": "v200-bitvavo-fluid5d-spot",
                "spot_only": True,
                "htf_trend_tf": self.cfg.HTF_TREND_TF,
                "htf_ema_period": self.cfg.HTF_EMA_PERIOD,
                "utbot_key_value": self.cfg.UTBOT_KEY_VALUE,
                "utbot_atr_period": self.cfg.UTBOT_ATR_PERIOD,
                "utbot_signal_lookback": self.cfg.UTBOT_SIGNAL_LOOKBACK,
                "wt_channel_len": self.cfg.WT_CHANNEL_LEN,
                "wt_avg_len": self.cfg.WT_AVG_LEN,
                "smc_swing_len": self.cfg.SMC_SWING_LEN,
                "smc_hist_keep": self.cfg.SMC_HIST_KEEP,
                "smc_box_width": self.cfg.SMC_BOX_WIDTH,
                "smc_atr_len": self.cfg.SMC_ATR_LEN,
                "smc_overlap_atr_mult": self.cfg.SMC_OVERLAP_ATR_MULT,
                "smc_retest_buffer_pct": self.cfg.SMC_RETEST_BUFFER_PCT,
                "sl_zone_atr_min_mult": self.cfg.SL_ZONE_ATR_MIN_MULT,
                "tp1_min_roundtrip_mult": self.cfg.TP1_MIN_ROUNDTRIP_MULT,
                "setup_max_age_bars": self.cfg.SETUP_MAX_AGE_BARS,
                "entry_signal_closed_bar": self.cfg.ENTRY_SIGNAL_CLOSED_BAR,
                "be_trigger_atr_mult": self.cfg.BE_TRIGGER_ATR_MULT,
                "be_trigger_min_r": self.cfg.BE_TRIGGER_MIN_R,
                "trailing_activation_r": self.cfg.TRAILING_ACTIVATION_R,
                "trailing_atr_mult": self.cfg.TRAILING_ATR_MULT,
                "force_paper_start": self.cfg.FORCE_PAPER_START,
                "gf_sl_buffer_pct": self.cfg.GF_SL_BUFFER_PCT,
                "zone_sl_buffer_pct": self.cfg.ZONE_SL_BUFFER_PCT,
            },
        }


# =====================================================================
# DASHBOARD  (v161: SL-bron-30m / geen trailing / EMA200 30m status)
# =====================================================================
def create_dashboard(bot):
    app = dash.Dash(
        __name__,
        suppress_callback_exceptions=True,
        external_stylesheets=["https://codepen.io/chriddyp/pen/bWLwgP.css"],
    )
    app.logger.setLevel(logging.ERROR)
    app.server.logger.setLevel(logging.ERROR)

    def btn(label, color, id_, disabled=False):
        return html.Button(label, id=id_, n_clicks=0, disabled=disabled,
                           style={"backgroundColor": color, "color": "white",
                                  "padding": "6px 14px", "margin": "2px",
                                  "border": "none", "borderRadius": "4px",
                                  "cursor": "pointer", "fontWeight": "bold"})

    def coin_card(coin, idx):
        bg = "#1a2a1a" if idx % 2 == 0 else "#1a1a2e"
        return html.Div(
            [
                html.Div(
                    [
                        html.Span(coin, style={"color": "#00ff88", "fontWeight": "bold",
                                                "fontSize": "15px", "marginRight": "8px"}),
                        html.Span(id=f"card_{coin}_side", style={"fontSize": "11px",
                                                                    "fontWeight": "bold",
                                                                    "marginRight": "8px"}),
                        html.Span(id=f"card_{coin}_price", style={"fontSize": "12px",
                                                                    "color": "#88ddff"}),
                    ],
                    style={"marginBottom": "4px"},
                ),
                html.Div(id=f"card_{coin}_body",
                         style={"fontSize": "10px", "minHeight": "60px"}),
                html.Div(id=f"card_{coin}_diag",
                         style={"fontSize": "10px", "minHeight": "40px",
                                "backgroundColor": "#0a0a0a",
                                "padding": "4px", "borderRadius": "3px",
                                "marginTop": "4px"}),
                html.Div(
                    ([
                        dcc.Checklist(
                            id=f"pin_{coin}",
                            options=[{"label": " 📌 vastzetten (zoom bewaren)", "value": "pin"}],
                            value=[],
                            style={"color": "#00ffff", "fontSize": "10px",
                                   "marginBottom": "2px"},
                            labelStyle={"display": "inline-block"},
                        ),
                        dcc.Graph(
                            id=f"chart_{coin}",
                            style={"width": "100%", "height": "660px"},
                            config={
                                "scrollZoom": True,
                                "displayModeBar": True,
                                "doubleClick": "reset",
                                "displaylogo": False,
                                "modeBarButtonsToRemove": ["lasso2d", "toggleSpikelines"],
                                "toImageButtonOptions": {"format": "png", "scale": 1.5},
                            },
                        ),
                        dcc.Store(id=f"zoom_{coin}"),
                    ]) if HAS_PLOTLY else (
                        html.Img(id=f"chart_{coin}",
                                 src=CHART_RENDERER._render_minimal(coin),
                                 style={"width": "100%", "maxWidth": "720px",
                                        "marginTop": "6px", "borderRadius": "4px",
                                        "border": "1px solid #333",
                                        "backgroundColor": "#000"}),
                    ),
                    style={"textAlign": "center"},
                ),
                html.Div(
                    [
                        html.Label("SL:", style={"color": "white", "fontSize": "10px", "marginRight": "2px"}),
                        dcc.Input(id=f"inp_{coin}_sl", type="number", value=None, placeholder="SL",
                                  style={"width": "70px", "fontSize": "10px", "marginRight": "4px"}),
                        html.Label("TP:", style={"color": "white", "fontSize": "10px", "marginRight": "2px"}),
                        dcc.Input(id=f"inp_{coin}_tp", type="number", value=None, placeholder="TP",
                                  style={"width": "70px", "fontSize": "10px", "marginRight": "4px"}),
                        html.Label("Entry:", style={"color": "white", "fontSize": "10px", "marginRight": "2px"}),
                        dcc.Input(id=f"inp_{coin}_entry", type="number", value=None, placeholder="Entry",
                                  style={"width": "70px", "fontSize": "10px", "marginRight": "4px"}),
                    ],
                    style={"marginTop": "4px"},
                ),
                html.Div(
                    [
                        html.Button("Save SL/TP", id=f"btn_{coin}_save", n_clicks=0,
                                    style={"backgroundColor": "#3498db", "color": "white",
                                           "padding": "2px 8px", "fontSize": "10px",
                                           "border": "none", "borderRadius": "3px",
                                           "cursor": "pointer", "fontWeight": "bold",
                                           "marginRight": "4px"}),
                        html.Button("Long", id=f"btn_{coin}_long", n_clicks=0,
                                    style={"backgroundColor": "#27ae60", "color": "white",
                                           "padding": "2px 8px", "fontSize": "10px",
                                           "border": "none", "borderRadius": "3px",
                                           "cursor": "pointer", "fontWeight": "bold",
                                           "marginRight": "4px"}),
                        html.Button("Short (spot: UIT)", id=f"btn_{coin}_short", n_clicks=0, disabled=True,
                                    style={"backgroundColor": "#c0392b", "color": "white",
                                           "padding": "2px 8px", "fontSize": "10px",
                                           "border": "none", "borderRadius": "3px",
                                           "cursor": "pointer", "fontWeight": "bold",
                                           "marginRight": "4px"}),
                        html.Button("Close", id=f"btn_{coin}_close", n_clicks=0,
                                    style={"backgroundColor": "#7f8c8d", "color": "white",
                                           "padding": "2px 8px", "fontSize": "10px",
                                           "border": "none", "borderRadius": "3px",
                                           "cursor": "pointer", "fontWeight": "bold"}),
                    ],
                    style={"marginTop": "4px"},
                ),
                html.Div(id=f"msg_{coin}",
                         style={"fontSize": "10px", "color": "#88ff88",
                                "marginTop": "2px", "minHeight": "12px"}),
            ],
            style={"backgroundColor": bg, "padding": "8px", "borderRadius": "6px",
                   "display": "inline-block", "margin": "4px",
                   "minWidth": "500px", "maxWidth": "760px", "verticalAlign": "top",
                   "border": "1px solid #333"},
        )

    app.layout = html.Div(
        [
            html.H1(
                "Fluid5d HTF - Bitvavo SPOT (USDC) - SMC Lite + UT Bot + WaveTrend",
                style={"color": "#00ff88", "textAlign": "center",
                       "fontSize": "14px", "marginBottom": "8px"},
            ),
            html.Div(id="api_status_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="reconcile_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="usdc_balance_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="order_error_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="ws_status_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="fee_status_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="dyn_slip_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="gf_signal_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="ema200_30m_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="partial_tp_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="risk_status_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="sl_status_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="sl_zone30m_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="trailing_status_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="mode_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(
                [
                    btn("PAPER MODE", "#9b59b6", "btn_paper"),
                    btn("LIVE MODE", "#e67e22", "btn_live"),
                    btn("Short UIT (spot-only)", "#8e44ad", "btn_live_short", disabled=True),
                ],
                style={"textAlign": "center", "marginBottom": "6px"},
            ),
            html.Div(
                [
                    btn("Start", "#2ecc71", "btn_start"),
                    btn("Stop", "#e74c3c", "btn_stop"),
                    btn("Toggle Auto", "#f39c12", "btn_auto"),
                    btn("Close All", "#7f8c8d", "btn_close"),
                ],
                style={"textAlign": "center"},
            ),
            html.Div(id="stats_bar", style={"backgroundColor": "#1a1a2e", "padding": "10px",
                                             "borderRadius": "6px", "margin": "10px auto",
                                             "maxWidth": "1800px", "textAlign": "center",
                                             "fontSize": "13px"}),
            html.Div(
                [coin_card(c, i) for i, c in enumerate(CONFIG.BASE_COINS)],
                style={"textAlign": "center", "maxWidth": "1800px", "margin": "0 auto"},
            ),
            html.Hr(),
            html.H3("Open Positions", style={"color": "white", "textAlign": "center", "fontSize": "14px"}),
            dash_table.DataTable(
                id="tbl_pos",
                columns=[
                    {"name": "Coin", "id": "coin"},
                    {"name": "Side", "id": "side"},
                    {"name": "Entry", "id": "entry"},
                    {"name": "Current", "id": "current"},
                    {"name": "Size", "id": "size"},
                    {"name": "Notional", "id": "notional"},
                    {"name": "SL (30m/vast)", "id": "sl"},
                    {"name": "SL-bron", "id": "gftrail"},
                    {"name": "FICTIVE", "id": "fictive"},
                    {"name": "TP (vast)", "id": "tp"},
                    {"name": "TP-afst@entry", "id": "tpdist"},
                    {"name": "Driehoek", "id": "tri"},
                    {"name": "RR", "id": "rr"},
                    {"name": "uPnL", "id": "upnl"},
                    {"name": "Netto-PnL", "id": "netpnl"},
                    {"name": "Partials", "id": "partials"},
                    {"name": "Partial-PnL", "id": "partialpnl"},
                    {"name": "Native", "id": "native"},
                    {"name": "Reason", "id": "reason"},
                ],
                style_cell={"backgroundColor": "#111", "color": "white", "fontSize": "11px",
                            "textAlign": "center", "padding": "4px"},
                style_header={"backgroundColor": "#333", "color": "white",
                              "fontWeight": "bold", "fontSize": "11px"},
                page_size=10,
            ),
            html.H3("Closed Trades", style={"color": "white", "textAlign": "center",
                                             "fontSize": "14px", "marginTop": "12px"}),
            dash_table.DataTable(
                id="tbl_closed",
                columns=[
                    {"name": "Coin", "id": "coin"},
                    {"name": "Side", "id": "side"},
                    {"name": "Entry", "id": "entry"},
                    {"name": "Exit", "id": "exit"},
                    {"name": "PnL", "id": "pnl"},
                    {"name": "Fees", "id": "fees"},
                    {"name": "Reason", "id": "reason"},
                    {"name": "Partial", "id": "partial"},
                    {"name": "Entry-reason", "id": "entryreason"},
                    {"name": "Driehoek", "id": "tri"},
                    {"name": "RR", "id": "rr"},
                ],
                style_cell={"backgroundColor": "#111", "color": "white", "fontSize": "11px",
                            "textAlign": "center", "padding": "4px"},
                style_header={"backgroundColor": "#333", "color": "white",
                              "fontWeight": "bold", "fontSize": "11px"},
                page_size=15,
            ),
            html.H3("Log", style={"color": "white", "textAlign": "center",
                                   "fontSize": "14px", "marginTop": "12px"}),
            html.Pre(id="log_box", style={"backgroundColor": "#0a0a1a", "color": "#88ff88",
                                           "padding": "10px", "fontSize": "11px",
                                           "maxHeight": "280px", "overflowY": "auto",
                                           "borderRadius": "6px", "maxWidth": "1800px",
                                           "margin": "0 auto"}),
            dcc.Interval(id="tick", interval=CONFIG.DASHBOARD_REFRESH_MS, n_intervals=0),
        ],
        style={"backgroundColor": "#0a0a1a", "color": "white",
               "padding": "12px", "minHeight": "100vh"},
    )

    @app.callback(Output("api_status_bar", "children"), Input("tick", "n_intervals"))
    def update_api_status(_):
        st = bot.get_status()
        ec = st.get("entry_config", {})
        valid = ec.get("api_keys_valid", False) and ec.get("api_key_present", False)
        color = "#00ff88" if valid else "#ff4444"
        bg = "#0a2a1a" if valid else "#2a0000"
        border = "#22ff66" if valid else "#ff4444"
        icon = "OK" if valid else "MIST"
        return html.Div(
            [
                html.Span("BITVAVO API KEYS: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span(icon, style={"color": color, "fontWeight": "bold", "fontSize": "14px", "marginRight": "14px"}),
                html.Span(f"operatorId={ec.get('operator_id', '?')}  ", style={"color": "#88ff88", "fontSize": "11px", "fontFamily": "monospace"}),
                html.Span(f"native SL/TP={ec.get('native_sl_tp', False)}", style={"color": "#66ff99", "fontSize": "11px", "marginRight": "14px"}),
                html.Span(f"STRATEGIE={ec.get('strategy', '?')}", style={"color": "#ff66ff", "fontSize": "11px", "fontWeight": "bold", "marginRight": "14px"}),
                html.Span(f"RR=1:{ec.get('risk_reward', 1.5):.1f}", style={"color": "#ffdd00", "fontSize": "11px", "fontWeight": "bold"}),
                html.Span(f"  | ENTRY-BAR: {ec.get('entry_bar_min')}..{ec.get('entry_bar_max')} (gesloten 1H-signaalbar)", style={"color": "#00ffff", "fontSize": "11px", "fontWeight": "bold"}),
                html.Span(f"  | 4H EMA{ec.get('htf_ema_period', 50)}", style={"color": "#88ff88" if ec.get('ema200_30m_enabled', True) else "#ff8888", "fontSize": "11px", "fontWeight": "bold"}),
                html.Span("  | SL=1H-SMC | BE-SL+ATR-trailing | SPOT-ONLY", style={"color": "#00ff88", "fontSize": "11px", "fontWeight": "bold"}),
            ],
            style={"backgroundColor": bg, "padding": "6px", "borderRadius": "6px", "border": f"1px solid {border}", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
        )

    @app.callback(Output("reconcile_bar", "children"), Input("tick", "n_intervals"))
    def update_reconcile(_):
        st = bot.get_status()
        rep = st.get("reconcile_report", {}) or {}
        if not rep or "orphans" not in rep:
            return html.Div(
                html.Span("Reconciliatie: niet uitgevoerd (PAPER of geen keys)", style={"color": "#888", "fontSize": "12px"}),
                style={"backgroundColor": "#1a1a1a", "padding": "6px", "borderRadius": "6px", "border": "1px solid #444", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
            )
        orphans = rep.get("orphans", [])
        local = rep.get("local_positions", [])
        color = "#ffaa44" if orphans else "#00ff88"
        return html.Div(
            [
                html.Span("RECONCILE: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span(f"lokaal={local or 'geen'} | ", style={"color": "#88ff88", "fontSize": "11px", "fontFamily": "monospace"}),
                html.Span(f"orphans={orphans or 'geen'}", style={"color": "#ff6666", "fontSize": "11px", "fontFamily": "monospace"}),
            ],
            style={"backgroundColor": "#0a1a2a", "padding": "6px", "borderRadius": "6px", "border": f"1px solid {color}", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
        )

    @app.callback(Output("order_error_bar", "children"), Input("tick", "n_intervals"))
    def update_order_error(_):
        st = bot.get_status()
        err = st.get("last_order_error", "") or ""
        if not err:
            return html.Div(
                html.Span("Laatste order-fout: geen (alles OK)", style={"color": "#00ff88", "fontSize": "12px"}),
                style={"backgroundColor": "#0a2a1a", "padding": "6px", "borderRadius": "6px", "border": "1px solid #00ff88", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
            )
        return html.Div(
            [
                html.Span("Laatste order-fout: ", style={"color": "#ff8888", "fontWeight": "bold", "fontSize": "12px"}),
                html.Span(err, style={"color": "#ff4444", "fontSize": "11px", "fontFamily": "monospace"}),
            ],
            style={"backgroundColor": "#2a0000", "padding": "6px", "borderRadius": "6px", "border": "1px solid #ff4444", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center", "wordBreak": "break-all"},
        )

    @app.callback(Output("usdc_balance_bar", "children"), Input("tick", "n_intervals"))
    def update_usdc_balance(_):
        st = bot.get_status()
        det = st.get("live_balance_details", {}) or {}
        total = float(det.get("total", 0.0))
        avail = float(det.get("available", 0.0))
        frozen = float(det.get("inOrder", 0.0))
        err = st.get("live_balance_last_error", "") or ""
        age = st.get("balance_age_sec", -1)
        mode = st.get("mode", "PAPER")
        if mode == "PAPER":
            ct = ca = cf = "#aaa"
            label = "Bitvavo USDC (PAPER)"
        else:
            ct = "#00ff88"; ca = "#88ff88"; cf = "#ffaa44"
            label = "Bitvavo USDC LIVE"
        if err:
            status_txt = f"FOUT {err[:80]}"; sc = "#ff4444"
        elif age >= 0:
            status_txt = f"ververst {age:.0f}s geleden"; sc = "#88ff88"
        else:
            status_txt = "..."; sc = "#888"
        return html.Div(
            [
                html.Span(f"{label}: ", style={"color": "#ff66ff", "fontWeight": "bold", "fontSize": "14px"}),
                html.Span(f"Trading ${total:,.2f}", style={"color": ct, "fontWeight": "bold", "fontSize": "15px", "marginRight": "14px"}),
                html.Span(f"Beschikbaar ${avail:,.2f}", style={"color": ca, "fontSize": "13px", "marginRight": "14px"}),
                html.Span(f"In orders ${frozen:,.2f}", style={"color": cf, "fontSize": "13px", "marginRight": "14px"}),
                html.Span(f"| {status_txt}", style={"color": sc, "fontSize": "12px"}),
            ],
            style={"backgroundColor": "#1a1a3e", "padding": "10px", "borderRadius": "6px", "border": "1px solid #444", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
        )

    @app.callback(Output("fee_status_bar", "children"), Input("tick", "n_intervals"))
    def update_fee_status(_):
        fee_pct = CONFIG.FEE_RATE * 100
        rt_pct = 2 * CONFIG.FEE_RATE * 100
        min_net = CONFIG.MIN_NET_PROFIT_PCT * 100
        return html.Div(
            [
                html.Span("Bitvavo Fee: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span(f"Taker {fee_pct:.3f}% / order", style={"color": "#ffaa44", "fontWeight": "bold", "fontSize": "13px", "marginRight": "10px"}),
                html.Span(f"(round-trip {rt_pct:.3f}%)", style={"color": "#aaa", "fontSize": "12px", "marginRight": "14px"}),
                html.Span(f"MIN_NET: {min_net:.2f}%", style={"color": "#ff66ff", "fontWeight": "bold", "fontSize": "13px", "marginRight": "14px"}),
                html.Span(f"MAX_RISK: ${CONFIG.MAX_RISK_USDC_PER_TRADE:.2f}/trade", style={"color": "#ff66ff", "fontWeight": "bold", "fontSize": "13px", "marginRight": "14px"}),
                html.Span(f"MIN_NOTIONAL: ${CONFIG.MIN_NOTIONAL_USDC:.2f}", style={"color": "#ff66ff", "fontWeight": "bold", "fontSize": "13px", "marginRight": "14px"}),
                html.Span(f"RR: 1:{CONFIG.RISK_REWARD:.1f}", style={"color": "#ffdd00", "fontWeight": "bold", "fontSize": "13px", "marginRight": "14px"}),
                html.Span(f"PARTIAL-TP: {CONFIG.partial_tp_summary()}", style={"color": "#00ff88", "fontWeight": "bold", "fontSize": "13px"}),
            ],
            style={"backgroundColor": "#2a1a00", "padding": "8px", "borderRadius": "6px", "border": "1px solid #ffaa44", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
        )

    @app.callback(Output("dyn_slip_bar", "children"), Input("tick", "n_intervals"))
    def update_dyn_slip(_):
        st = bot.get_status()
        snap = st.get("dyn_slippage_snapshot", {}) or {}
        enabled = CONFIG.DYN_SLIPPAGE_ENABLED
        color = "#00ff88" if enabled else "#ffaa44"
        lbl = "AAN" if enabled else "UIT (statisch)"
        parts = [
            html.Span("Dynamische slippage: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
            html.Span(lbl, style={"color": color, "fontWeight": "bold", "fontSize": "13px", "marginRight": "14px"}),
        ]
        for c in CONFIG.BASE_COINS:
            v = snap.get(c, 0.0)
            parts.append(html.Span(f"{c} {v*100:.3f}%  ", style={"color": "#88ff88", "fontWeight": "bold", "fontSize": "11px", "marginRight": "6px"}))
        return html.Div(parts, style={"backgroundColor": "#0a2a2a", "padding": "6px", "borderRadius": "6px", "border": f"1px solid {color}", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"})

    @app.callback(Output("gf_signal_bar", "children"), Input("tick", "n_intervals"))
    def update_gf_signal(_):
        st = bot.get_status()
        lt_all = st.get("last_tick", {}) or {}
        parts = [
            html.Span("Fluid5d 1H: SMC Lite + UT Bot + WaveTrend | ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
            html.Span("SHORT UIT (spot-only)", style={"color": "#ff8888", "fontWeight": "bold", "fontSize": "12px"}),
        ]
        for c in CONFIG.BASE_COINS:
            lt = lt_all.get(c, {}) if isinstance(lt_all, dict) else {}
            if not isinstance(lt, dict):
                lt = {}
            ut = "BUY" if lt.get("utbot_sig_seen_long") else ("SELL" if lt.get("utbot_sig_seen_short") else "-")
            wt = "bull" if lt.get("wt_long_ok") else ("bear" if lt.get("wt_short_ok") else "neutral")
            smc = "zone" if lt.get("entry_long_zone_ok") else "fallback"
            le = "OK" if lt.get("long_entry") else "no"
            parts.append(html.Span(
                f"{c}: UT={ut} WT={wt} SMC={smc} L={le}  ",
                style={"color": "#00ff88" if lt.get("long_entry") else "#aaa",
                       "fontWeight": "bold", "fontSize": "11px", "marginRight": "8px"}))
        return html.Div(parts, style={"backgroundColor": "#1a0a2a", "padding": "8px", "borderRadius": "6px", "border": "1px solid #aa44ff", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"})

    @app.callback(Output("ema200_30m_bar", "children"), Input("tick", "n_intervals"))
    def update_ema200_30m(_):
        st = bot.get_status()
        lt_all = st.get("last_tick", {}) or {}
        parts = [
            html.Span(f"4H EMA{CONFIG.HTF_EMA_PERIOD} HTF-trendfilter: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
            html.Span("LONG alleen bij opwaartse richting", style={"color": "#ffdd00", "fontSize": "12px"}),
        ]
        for c in CONFIG.BASE_COINS:
            lt = lt_all.get(c, {}) if isinstance(lt_all, dict) else {}
            if not isinstance(lt, dict):
                lt = {}
            valid = bool(lt.get("htf_available", False))
            direction = lt.get("htf_direction", 0)
            ema_v = lt.get("htf_ema50")
            txt = f"{c}: {'OK' if valid else 'GEEN 4H DATA'} dir={direction}"
            if ema_v is not None:
                txt += f" EMA={ema_v:.4f}"
            parts.append(html.Span(txt + "  ", style={"color": "#22ff66" if valid and direction > 0 else "#ff8888" if valid else "#888", "fontSize": "11px", "fontWeight": "bold", "marginRight": "6px"}))
        return html.Div(parts, style={"backgroundColor": "#0a1a0a", "padding": "8px", "borderRadius": "6px", "border": "1px solid #00ff88", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"})

    @app.callback(Output("partial_tp_bar", "children"), Input("tick", "n_intervals"))
    def update_partial_tp(_):
        st = bot.get_status()
        ec = st.get("entry_config", {}); s = st.get("stats", {})
        enabled = ec.get("partial_tp_enabled", True)
        f1 = ec.get("partial_tp_fraction_1", 0.50)
        f2 = ec.get("partial_tp_fraction_2", 0.25)
        l1 = ec.get("partial_tp_level_1", 0.3333)
        l2 = ec.get("partial_tp_level_2", 0.6667)
        rest = max(0.0, 1.0 - f1 - f2)
        takes = s.get("partial_takes", 0)
        color = "#00ff88" if enabled else "#ff6666"
        lbl = "AAN" if enabled else "UIT"
        parts = [
            html.Span("PARTIAL-TP (3 DELEN): ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
            html.Span(lbl, style={"color": color, "fontWeight": "bold", "fontSize": "13px", "marginRight": "14px"}),
            html.Span(f"TP1: {f1*100:.0f}% @ {l1*100:.0f}% | ", style={"color": "#00ff88", "fontWeight": "bold", "fontSize": "12px"}),
            html.Span(f"TP2: {f2*100:.0f}% @ {l2*100:.0f}% | ", style={"color": "#ffdd00", "fontWeight": "bold", "fontSize": "12px"}),
            html.Span(f"TP3: {rest*100:.0f}% op TP", style={"color": "#88ff88", "fontWeight": "bold", "fontSize": "12px"}),
            html.Span(f" | partial-closes: {takes}", style={"color": "#ffaa44", "fontWeight": "bold", "fontSize": "12px"}),
        ]
        for p in st.get("positions", []):
            if not p.get("tp1_done") and not p.get("tp2_done"):
                continue
            marks = ("TP1-OK " if p.get("tp1_done") else "") + ("TP2-OK" if p.get("tp2_done") else "")
            ppnl = p.get("partial_pnl_usdc", 0.0) or 0.0
            parts.append(html.Span(f" | {p.get('coin','')}: {marks} (${ppnl:.4f})", style={"color": "#00ff88", "fontSize": "12px"}))
        return html.Div(parts, style={"backgroundColor": "#0a2a0a", "padding": "8px", "borderRadius": "6px", "border": f"1px solid {color}", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"})

    @app.callback(Output("risk_status_bar", "children"), Input("tick", "n_intervals"))
    def update_risk_status(_):
        st = bot.get_status()
        ec = st.get("entry_config", {})
        risk_pct = ec.get("risk_per_trade_pct", 0.01) * 100
        cap = ec.get("max_risk_usdc_per_trade", 0.75)
        max_pos = ec.get("max_positions", 3)
        day_stop = ec.get("daily_stop_loss_pct", 0.03) * 100
        cd = ec.get("cooldown_sec", 300)
        max_age = ec.get("gf_setup_max_age_bars", 8)
        min_not = ec.get("min_notional_usdc", 6.0)
        return html.Div(
            [
                html.Span("RISICO: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span(f"Risk/trade: {risk_pct:.2f}% (cap ${cap:.2f})", style={"color": "#ffdd00", "fontWeight": "bold", "fontSize": "12px", "marginRight": "12px"}),
                html.Span(f"MinNotional: ${min_not:.2f}", style={"color": "#ff66ff", "fontWeight": "bold", "fontSize": "12px", "marginRight": "12px"}),
                html.Span(f"Max pos: {max_pos}", style={"color": "#ffdd00", "fontWeight": "bold", "fontSize": "12px", "marginRight": "12px"}),
                html.Span(f"Dagstop: -{day_stop:.1f}%", style={"color": "#ff6666", "fontWeight": "bold", "fontSize": "12px", "marginRight": "12px"}),
                html.Span(f"COOLDOWN: {cd}s", style={"color": "#ffaa44", "fontWeight": "bold", "fontSize": "12px", "marginRight": "12px"}),
                html.Span(f"SETUP-MAX-AGE: {max_age}b", style={"color": "#ffaa44", "fontWeight": "bold", "fontSize": "12px"}),
            ],
            style={"backgroundColor": "#1a0a2a", "padding": "8px", "borderRadius": "6px", "border": "1px solid #aa44ff", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
        )

    @app.callback(Output("sl_status_bar", "children"), Input("tick", "n_intervals"))
    def update_sl_status(_):
        st = bot.get_status()
        rows = []
        for p in st.get("positions", []):
            coin = p.get("coin", "?"); side = p.get("side", "?")
            sl = p.get("sl_price", 0.0)
            fictive = p.get("fictive_sl_at_entry", 0.0)
            tp = p.get("tp_price", 0.0)
            sl_src = p.get("sl_source", "?")
            native = p.get("native_orders_placed", False)
            sl_oid = p.get("exchange_sl_order_id", "")
            tp_oid = p.get("exchange_tp_order_id", "")
            native_txt = f"native(sl={sl_oid[:8]}, tp={tp_oid[:8]})" if native else "software"
            rows.append(html.Span(
                f"{coin} {side}: SL ${format_price(coin, sl)} ({sl_src}) | FICTIVE ${format_price(coin, fictive)} | "
                f"TP ${format_price(coin, tp)} | {native_txt} | ",
                style={"color": "#00ff88", "fontWeight": "bold", "fontSize": "11px", "marginRight": "8px"}))
        if not rows:
            rows = [html.Span("geen open posities", style={"color": "#888", "fontSize": "12px"})]
        return html.Div(
            [
                html.Span("SL-CONTRACT v161: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span("REAL=1H SMC-ZONE-SL | BE-SL LOS VAN TP1 | ATR-TRAILING NA 1R | SPOT-ONLY ", style={"color": "#00ff88", "fontWeight": "bold", "fontSize": "12px", "marginRight": "14px"}),
                *rows,
            ],
            style={"backgroundColor": "#0a2a2a", "padding": "8px", "borderRadius": "6px", "border": "1px solid #00ff88", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
        )

    @app.callback(Output("sl_zone30m_bar", "children"), Input("tick", "n_intervals"))
    def update_sl_zone30m_status(_):
        rows = []
        for coin, ts in bot.last_tick_status.items():
            if not isinstance(ts, dict):
                continue
            zl = ts.get("sl_zone_30m_long")
            if zl:
                rows.append(html.Span(
                    f"{coin}: DEMAND(1H) ${zl[1]:.6f}..${zl[0]:.6f} | ",
                    style={"color": "#ffdd00", "fontWeight": "bold", "fontSize": "12px", "marginRight": "10px"}))
        if not rows:
            rows = [html.Span("geen actieve demand-zone; fallback=pullback/swing", style={"color": "#888", "fontSize": "12px"})]
        return html.Div(
            [
                html.Span("SL-ZONE 1H SMC Lite: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span("LONG SL onder demand | fallback pullback/swing | SHORT UIT", style={"color": "#22ff66", "fontWeight": "bold", "fontSize": "12px", "marginRight": "12px"}),
                html.Span(f"max-dist: {CONFIG.SL_ABS_MAX_DISTANCE_PCT * 100:.1f}% | min-risk: {CONFIG.SL_ZONE_ATR_MIN_MULT:.1f}xATR", style={"color": "#ffaa44", "fontSize": "12px"}),
                *rows,
            ],
            style={"backgroundColor": "#0a1a2a", "padding": "8px", "borderRadius": "6px", "border": "1px solid #00ff88", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
        )

    @app.callback(Output("trailing_status_bar", "children"), Input("tick", "n_intervals"))
    def update_trailing_status(_):
        enabled = CONFIG.TRAILING_STOP_ENABLED
        return html.Div(
            [
                html.Span("TRAILING/BE-SL (Fluid5d): ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span("AAN" if enabled else "UIT", style={"color": "#00ff88" if enabled else "#ff6666", "fontWeight": "bold", "fontSize": "13px", "marginRight": "14px"}),
                html.Span(f"activatie={CONFIG.TRAILING_ACTIVATION_R:.1f}R | afstand={CONFIG.TRAILING_ATR_MULT:.1f}xATR(1H) | BE los van TP1", style={"color": "#ffaa44", "fontWeight": "bold", "fontSize": "12px"}),
            ],
            style={"backgroundColor": "#0a2a2a" if enabled else "#2a0a0a", "padding": "8px", "borderRadius": "6px", "border": "1px solid #00ff88" if enabled else "1px solid #ff6666", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
        )

    @app.callback(Output("ws_status_bar", "children"), Input("tick", "n_intervals"))
    def update_ws_status(_):
        st = bot.get_status()
        ws = st.get("ws_info", {}) or {}
        connected = bool(ws.get("connected"))
        age = ws.get("last_msg_age_sec", -1)
        symbols_seen = ws.get("symbols_seen", 0)
        if connected and age >= 0 and age < 30:
            color = "#00ff88"; txt = f"WS LIVE - {symbols_seen}/{len(CONFIG.BASE_COINS)} tickers, {age:.0f}s"
            border = "#22ff66"; bg = "#0a2a1a"
        elif connected:
            color = "#ffaa44"; txt = f"WS verbonden maar stil ({age:.0f}s)"
            border = "#ffaa44"; bg = "#2a1a00"
        else:
            color = "#ffaa44"; txt = "WS geen verbinding - REST-fallback"
            border = "#ffaa44"; bg = "#2a1000"
        return html.Div(
            [
                html.Span("Bitvavo WebSocket: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span(txt, style={"color": color, "fontWeight": "bold", "fontSize": "12px"}),
                html.Span(f"  | URL: {CONFIG.WS_URL}", style={"color": "#aaa", "fontSize": "11px"}),
            ],
            style={"backgroundColor": bg, "padding": "6px", "borderRadius": "6px", "border": f"1px solid {border}", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
        )

    @app.callback(Output("mode_bar", "children"), Input("tick", "n_intervals"))
    def update_mode(_):
        st = bot.get_status()
        mode = st["mode"]; color = "#9b59b6" if mode == "PAPER" else "#e67e22"
        auto = "ON" if st["auto_trade"] else "OFF"; acolor = "#2ecc71" if st["auto_trade"] else "#e74c3c"
        run = "RUNNING" if st["running"] else "STOPPED"; rcolor = "#2ecc71" if st["running"] else "#ff4444"
        halt = st.get("halted_for_day", False); hcolor = "#ff4444" if halt else "#888888"
        short_state = "AAN" if st.get("allow_live_short") else "UIT"
        return html.Div([
            html.Span(f"{mode}", style={"color": color, "fontWeight": "bold", "fontSize": "16px", "marginRight": "14px"}),
            html.Span(f"{run}", style={"color": rcolor, "fontWeight": "bold", "fontSize": "16px", "marginRight": "14px"}),
            html.Span(f"Auto: {auto}", style={"color": acolor, "fontWeight": "bold", "fontSize": "16px", "marginRight": "14px"}),
            html.Span("Short: UIT (spot-only)", style={"color": "#8e44ad" if short_state == "AAN" else "#666", "fontWeight": "bold", "fontSize": "16px", "marginRight": "14px"}),
            html.Span(f"Dagstop: {'JA' if halt else 'nee'}", style={"color": hcolor, "fontWeight": "bold", "fontSize": "16px", "marginRight": "14px"}),
            html.Span(f"{ams_str('%d-%m %H:%M:%S')} AMS", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "16px"}),
        ])

    @app.callback(Output("stats_bar", "children"), Input("tick", "n_intervals"))
    def update_stats(_):
        st = bot.get_status(); s = st["stats"]
        day_eq = st.get("day_start_equity", 0) or 1
        day_pnl = st.get("realized_today", 0)
        day_pct = (day_pnl / day_eq) * 100 if day_eq else 0
        max_loss = st.get("max_daily_loss_pct", 0.03) * 100
        day_color = "#ff4444" if day_pct <= -max_loss else ("#2ecc71" if day_pct >= 0 else "#ffaa44")
        return html.Div([
            html.Span(f"Mode: {st['mode']}  ", style={"color": "#9b59b6" if st['mode']=="PAPER" else "#e67e22", "fontSize": "13px", "fontWeight": "bold"}),
            html.Span(f"Balance: ${st['balance']:.2f}  ", style={"color": "#00ff88", "fontSize": "13px"}),
            html.Span(f"Equity: ${st['equity']:.2f}  ", style={"color": "#88ddff", "fontSize": "13px"}),
            html.Span(f"Open: {s['open_positions']}/{CONFIG.MAX_POSITIONS}  ", style={"color": "#ffaa44", "fontSize": "13px"}),
            html.Span(f"Trades: {s['total_trades']}  ", style={"color": "#ffffff", "fontSize": "13px"}),
            html.Span(f"WinRate: {s['win_rate']:.1f}%  ", style={"color": "#2ecc71" if s["win_rate"] > 50 else "#ff4444", "fontSize": "13px", "fontWeight": "bold"}),
            html.Span(f"PnL: ${s['net_pnl']:.4f}  ", style={"color": "#2ecc71" if s["net_pnl"] >= 0 else "#ff4444", "fontSize": "13px", "fontWeight": "bold"}),
            html.Span(f"Dag: ${day_pnl:.2f} ({day_pct:+.2f}%)  ", style={"color": day_color, "fontSize": "13px", "fontWeight": "bold"}),
            html.Span(f"Partial: {s.get('partial_takes', 0)}  ", style={"color": "#00ffff", "fontSize": "12px", "fontWeight": "bold"}),
            html.Span(f"Fees: ${s['total_fees']:.4f}", style={"color": "#ffaa44", "fontSize": "12px"}),
        ])

    def _coin_card_update(coin, _, relayout=None, pin=None, zoom_saved=None):
        st = bot.get_status()
        lt_all = st.get("last_tick", {}) or {}
        lt = lt_all.get(coin, {}) if isinstance(lt_all, dict) else {}
        if not isinstance(lt, dict): lt = {}
        pos = None
        for p in st["positions"]:
            if p["coin"] == coin: pos = p; break
        price = lt.get("price", 0)
        gf_line = lt.get("gf_line", 0)
        tbl = lt.get("triangle_bar_long")
        tbs = lt.get("triangle_bar_short")
        ltp = lt.get("long_tp_ref")
        cd_rem = lt.get("cooldown_remaining_sec", 0) or 0

        if pos:
            side_txt = pos["side"]
            if pos.get("native_orders_placed"): side_txt += " [NATIVE]"
            if pos.get("tp1_done"): side_txt += " [TP1]"
            if pos.get("tp2_done"): side_txt += " [TP2]"
            side_color = "#2ecc71" if pos["side"] == "LONG" else "#e74c3c"
            side_style = {"fontSize": "11px", "fontWeight": "bold", "marginRight": "8px", "color": side_color}
        else:
            side_txt = "-"
            side_style = {"fontSize": "11px", "marginRight": "8px", "color": "#666"}

        price_txt = f"${format_price(coin, price)}" if price else "-"

        sl_txt = ""
        if pos:
            sl_txt = f"SL(1H SMC)=${format_price(coin, pos['sl_price'])} ({pos.get('sl_source', '?')})"

        body_parts = [
            html.Div(f"UT Bot stop: ${format_price(coin, gf_line)} | BUY bar={tbl if tbl is not None else '-'} | SELL bar={tbs if tbs is not None else '-'}",
                     style={"color": "#00ffff", "fontWeight": "bold"}),
            html.Div(f"WaveTrend: {lt.get('wt1_now', 0):.2f}/{lt.get('wt2_now', 0):.2f} | "
                     f"4H EMA{CONFIG.HTF_EMA_PERIOD}: {lt.get('htf_ema50') if lt.get('htf_ema50') is not None else '-'}",
                     style={"color": "#ffdd00"}),
        ]
        valid_4h = lt.get("htf_available", False)
        direction_4h = lt.get("htf_direction", 0)
        body_parts.append(html.Div(
            f"HTF: {'OK' if valid_4h and direction_4h > 0 else 'GEBLOKKEERD/NEUTRAAL'} | "
            f"WT={'bull' if lt.get('wt_long_ok') else 'bear' if lt.get('wt_short_ok') else 'neutral'}",
            style={"color": "#88ff88" if valid_4h and direction_4h > 0 else "#ffaa44", "fontWeight": "bold", "fontSize": "10px"}))
        if cd_rem > 0:
            body_parts.append(html.Div(f"COOLDOWN: {int(cd_rem)}s", style={"color": "#ffaa44", "fontWeight": "bold"}))
        if sl_txt:
            body_parts.append(html.Div(sl_txt, style={"color": "#00ff88", "fontWeight": "bold"}))
        if ltp is not None:
            cons_txt = ""
            if lt.get("long_tp_reached"): cons_txt = " SETUP VERBRUIKT (TP al geraakt)"
            elif lt.get("long_setup_consumed"): cons_txt = " SETUP OPGEBRUIKT"
            else: cons_txt = " SETUP ACTIEF"
            body_parts.append(html.Div(f"LONG TP(vast): ${format_price(coin, ltp)}{cons_txt}",
                                        style={"color": "#ff8888" if (lt.get("long_setup_consumed") or lt.get("long_tp_reached")) else "#88ff88", "fontWeight": "bold"}))
        body_parts.append(html.Div("SHORT: UIT (Bitvavo spot-only)",
                                   style={"color": "#ff8888", "fontWeight": "bold"}))
        body_parts.append(html.Div(
            f"LONG: {'OK' if lt.get('long_entry') else 'no'} | SHORT: UIT (spot-only) | "
            f"UT Bot + WaveTrend + SMC + 4H EMA{CONFIG.HTF_EMA_PERIOD}",
            style={"color": "#ff66ff", "fontWeight": "bold"}))
        body = html.Div(body_parts)

        skip_reasons = lt.get("skip_reasons", []) or []
        diag_parts = []
        if skip_reasons:
            diag_parts.append(html.Div("SKIP " + " | ".join(skip_reasons), style={"color": "#ffaa44", "fontSize": "10px", "fontWeight": "bold"}))
        diag = html.Div(diag_parts) if diag_parts else html.Div("-", style={"color": "#666", "fontSize": "10px"})

        if HAS_PLOTLY:
            view = zoom_saved or {}
            new_ranges = extract_relayout_ranges(relayout)
            if new_ranges:
                view = dict(view or {})
                view.update(new_ranges)
            pinned = isinstance(pin, (list, tuple)) and "pin" in pin
            if not pinned:
                view = {}
            with bot._df_cache_lock:
                df_c = bot._df_cache.get(coin)
                an_c = bot._analysis_cache.get(coin)
            # v48: chart-analyse-fallback voor de interactieve plotly-chart,
            # zodat de MACD- en RSI-panelen altijd gevuld zijn, ook buiten
            # het candle-sluitingsvenster van de entry-gating.
            if (an_c is None or not an_c.get("ok")) and df_c is not None and len(df_c) >= 60:
                try:
                    with bot._df_cache_lock:
                        ca = bot._chart_analysis_cache.get(coin)
                    if ca is None or not ca.get("ok"):
                        ca = compute_chart_analysis(bot.ex, coin, df_c)
                        with bot._df_cache_lock:
                            bot._chart_analysis_cache[coin] = ca
                    if ca and ca.get("ok"):
                        an_c = ca
                except Exception as e:
                    log.error(f"[plotly chart] fallback analyse {coin}: {e}")
                    an_c = {"ok": False}
            pos_obj = bot.get_position(coin)
            fig = go.Figure()
            try:
                if df_c is not None and len(df_c) >= CONFIG.CHART_MIN_RENDER_ROWS:
                    fig = build_interactive_figure(coin, df_c, an_c or {}, pos_obj,
                                                   view if pinned else None)
            except Exception as e:
                log.error(f"[plotly chart] {coin}: {type(e).__name__}: {e}")
            return side_txt, side_style, price_txt, body, diag, fig, view
        else:
            chart_src = bot.get_chart_image_safe(coin)
            if not chart_src:
                try: chart_src = CHART_RENDERER._render_minimal(coin)
                except Exception: chart_src = ""
            return side_txt, side_style, price_txt, body, diag, chart_src

    def _make_coin_card_cb(coin):
        if HAS_PLOTLY:
            @app.callback(
                [
                    Output(f"card_{coin}_side", "children"),
                    Output(f"card_{coin}_side", "style"),
                    Output(f"card_{coin}_price", "children"),
                    Output(f"card_{coin}_body", "children"),
                    Output(f"card_{coin}_diag", "children"),
                    Output(f"chart_{coin}", "figure"),
                    Output(f"zoom_{coin}", "data"),
                ],
                Input("tick", "n_intervals"),
                Input(f"chart_{coin}", "relayoutData"),
                State(f"pin_{coin}", "value"),
                State(f"zoom_{coin}", "data"),
            )
            def _cb(_, relayout, pin, zoom_saved, coin=coin):
                return _coin_card_update(coin, _, relayout, pin, zoom_saved)
        else:
            @app.callback(
                [
                    Output(f"card_{coin}_side", "children"),
                    Output(f"card_{coin}_side", "style"),
                    Output(f"card_{coin}_price", "children"),
                    Output(f"card_{coin}_body", "children"),
                    Output(f"card_{coin}_diag", "children"),
                    Output(f"chart_{coin}", "src"),
                ],
                Input("tick", "n_intervals"),
            )
            def _cb(_, coin=coin):
                return _coin_card_update(coin, _, None, None, None)
    for c in CONFIG.BASE_COINS:
        _make_coin_card_cb(c)

    def _make_save_cb(coin):
        @app.callback(
            Output(f"msg_{coin}", "children", allow_duplicate=True),
            Input(f"btn_{coin}_save", "n_clicks"),
            State(f"inp_{coin}_sl", "value"),
            State(f"inp_{coin}_tp", "value"),
            State(f"inp_{coin}_entry", "value"),
            prevent_initial_call=True,
        )
        def _cb(n, sl, tp, entry, coin=coin):
            if not n: return ""
            ok1 = bot.update_position_sl_tp(coin, sl, tp)
            ok2 = bot.update_position_price(coin, entry)
            if ok1 or ok2: return f"{coin} SL/TP bijgewerkt"
            return f"Geen positie {coin}"
    for c in CONFIG.BASE_COINS:
        _make_save_cb(c)

    def _make_long_cb(coin):
        @app.callback(Output(f"btn_{coin}_long", "n_clicks"), Input(f"btn_{coin}_long", "n_clicks"), prevent_initial_call=True)
        def _cb(n, coin=coin):
            if n and n > 0: bot.manual_open(coin, "LONG")
            return 0

    def _make_short_cb(coin):
        @app.callback(Output(f"btn_{coin}_short", "n_clicks"), Input(f"btn_{coin}_short", "n_clicks"), prevent_initial_call=True)
        def _cb(n, coin=coin):
            if n and n > 0: bot.log(f"{coin}: SHORT geblokkeerd - Bitvavo spot-only")
            return 0

    def _make_close_cb(coin):
        @app.callback(Output(f"btn_{coin}_close", "n_clicks"), Input(f"btn_{coin}_close", "n_clicks"), prevent_initial_call=True)
        def _cb(n, coin=coin):
            if n and n > 0: bot.close_coin(coin)
            return 0
    for c in CONFIG.BASE_COINS:
        _make_long_cb(c); _make_short_cb(c); _make_close_cb(c)

    @app.callback(Output("tbl_pos", "data"), Input("tick", "n_intervals"))
    def update_pos(_):
        st = bot.get_status()
        rows = []
        for p in st["positions"]:
            coin = p["coin"]
            reason = p.get("entry_reason", "-") or "-"
            net_pnl = p.get("net_unrealized_pnl", 0.0)
            fictive = p.get("fictive_sl_at_entry", 0.0)
            sl_src = p.get("sl_source", "-") or "-"
            tpd = p.get("tp_dist_pct_at_entry", 0.0)
            tri = p.get("triangle_bar_offset", 0)
            init_sz = p.get("initial_size", 0) or p.get("size", 0)
            notional = p.get("reserved_usdc", 0.0)
            native = "native" if p.get("native_orders_placed") else "sw"
            ptags = []
            if p.get("tp1_done"): ptags.append("TP1")
            if p.get("tp2_done"): ptags.append("TP2")
            partials = f"{'+'.join(ptags)} ({p.get('partial_count', 0)})" if ptags else "-"
            rows.append({
                "coin": coin, "side": p["side"],
                "entry": f"${format_price(coin, p['entry_price'])}",
                "current": f"${format_price(coin, p['current_price'])}",
                "size": f"{p['size']:.6f}/{init_sz:.6f}",
                "notional": f"${notional:.2f}",
                "sl": f"${format_price(coin, p['sl_price'])}",
                "gftrail": sl_src,
                "fictive": f"${format_price(coin, fictive)}" if fictive > 0 else "-",
                "tp": f"${format_price(coin, p['tp_price'])}",
                "tpdist": f"{tpd*100:.3f}%" if tpd > 0 else "-",
                "tri": f"{tri}b" if tri > 0 else "-",
                "rr": f"1:{p['rr']:.1f}",
                "upnl": f"${p['unrealized_pnl']:.4f}",
                "netpnl": f"${net_pnl:.4f}",
                "partials": partials,
                "partialpnl": f"${p.get('partial_pnl_usdc', 0.0):.4f}",
                "native": native,
                "reason": reason,
            })
        return rows

    @app.callback(Output("tbl_closed", "data"), Input("tick", "n_intervals"))
    def update_closed(_):
        st = bot.get_status()
        rows = []
        for t in st["closed_trades"][-50:]:
            coin = t["coin"]
            tri = t.get("triangle_bar_offset", 0)
            rows.append({
                "coin": coin, "side": t["side"],
                "entry": f"${format_price(coin, t['entry_price'])}",
                "exit": f"${format_price(coin, t['exit_price'])}",
                "pnl": f"${t['realized_pnl']:.4f}",
                "fees": f"${t['fees']:.4f}",
                "reason": t["exit_reason"],
                "partial": "JA" if t.get("partial_take", False) else "nee",
                "entryreason": t.get("entry_reason", "-") or "-",
                "tri": f"{tri}b" if tri > 0 else "-",
                "rr": f"1:{t['rr']:.1f}",
            })
        return rows

    @app.callback(Output("log_box", "children"), Input("tick", "n_intervals"))
    def update_log(_):
        st = bot.get_status()
        return "\n".join(st["logs"][-40:])

    @app.callback(Output("btn_start", "n_clicks"), Input("btn_start", "n_clicks"), prevent_initial_call=True)
    def on_start(n):
        if n and n > 0: bot.start()
        return 0

    @app.callback(Output("btn_stop", "n_clicks"), Input("btn_stop", "n_clicks"), prevent_initial_call=True)
    def on_stop(n):
        if n and n > 0: bot.stop()
        return 0

    @app.callback(Output("btn_paper", "n_clicks"), Input("btn_paper", "n_clicks"), prevent_initial_call=True)
    def on_paper(n):
        if n and n > 0: bot.set_mode("PAPER")
        return 0

    @app.callback(Output("btn_live", "n_clicks"), Input("btn_live", "n_clicks"), prevent_initial_call=True)
    def on_live(n):
        if n and n > 0: bot.set_mode("LIVE")
        return 0

    @app.callback(Output("btn_auto", "n_clicks"), Input("btn_auto", "n_clicks"), prevent_initial_call=True)
    def on_auto(n):
        if n and n > 0: bot.toggle_auto()
        return 0

    @app.callback(Output("btn_live_short", "n_clicks"), Input("btn_live_short", "n_clicks"), prevent_initial_call=True)
    def on_live_short(n):
        if n and n > 0: bot.toggle_live_short()
        return 0

    @app.callback(Output("btn_close", "n_clicks"), Input("btn_close", "n_clicks"), prevent_initial_call=True)
    def on_close(n):
        if n and n > 0: bot.close_all()
        return 0

    return app


# =====================================================================
# MAIN
# =====================================================================
def main():
    print("=" * 70)
    print("  Fluid5d HTF - BITVAVO SPOT (USDC) - SPOT-ONLY")
    print("  SMC Lite + UT Bot Alerts + WaveTrend + 4H EMA50")
    print(" LONG: SMC demand + UT Bot BUY + WT bullish + bullish candle + HTF opwaarts")
    print("  SHORT, margin en leverage zijn uitgeschakeld")
    print("=" * 70)
    print(f"  Coins            : {', '.join(CONFIG.BASE_COINS)} (quote: {CONFIG.QUOTE})")
    print(f"  Dashboard        : http://{CONFIG.DASHBOARD_HOST}:{CONFIG.DASHBOARD_PORT}")
    print(f"  Persistentie     : {STATE_FILE}")
    print(f"  Paper start      : ${CONFIG.PAPER_START_USDC:.2f}")
    print(f"  FORCE_PAPER_START: {CONFIG.FORCE_PAPER_START}")
    print(f"  FEE_RATE         : {CONFIG.FEE_RATE*100:.3f}% per order")
    print(f"  RISK_REWARD      : 1:{CONFIG.RISK_REWARD:.2f}")
    print(f"  RISK/trade       : {CONFIG.RISK_PER_TRADE_PCT*100:.2f}% of ${CONFIG.MAX_RISK_USDC_PER_TRADE:.2f}")
    print(f"  MIN_NOTIONAL     : ${CONFIG.MIN_NOTIONAL_USDC:.2f}")
    print(f"  MAX posities     : {CONFIG.MAX_POSITIONS}")
    print(f"  Dagstop          : -{CONFIG.MAX_DAILY_LOSS_PCT*100:.1f}%")
    print(f"  UT Bot           : KV={CONFIG.UTBOT_KEY_VALUE}, ATR={CONFIG.UTBOT_ATR_PERIOD}, lookback={CONFIG.UTBOT_SIGNAL_LOOKBACK}")
    print(f"  WaveTrend        : {CONFIG.WT_CHANNEL_LEN}/{CONFIG.WT_AVG_LEN}")
    print(f"  HTF              : {CONFIG.HTF_TREND_TF} EMA{CONFIG.HTF_EMA_PERIOD}")
    print(f"  SMC Lite         : swing={CONFIG.SMC_SWING_LEN}, box={CONFIG.SMC_BOX_WIDTH}, ATR={CONFIG.SMC_ATR_LEN}")
    print(f"  SL/TP            : SMC-SL, RR 1:{CONFIG.RISK_REWARD:.1f}, partial 50/25/25")
    print(f"  BE/trailing      : BE los van TP1; trail na {CONFIG.TRAILING_ACTIVATION_R:.1f}R, {CONFIG.TRAILING_ATR_MULT:.1f}xATR")
    print("  Live short       : UIT (Bitvavo spot-only, alleen LONG)")
    print("  Leverage         : UIT - er wordt geen margin-order geplaatst")
    print(f"  Native SL/TP     : {'AAN' if CONFIG.NATIVE_SL_TP else 'UIT'} (spot-close orders)")
    print("=" * 70)

    if not API_KEYS_VALID:
        print("  WAARSCHUWING: Bitvavo API keys niet (volledig) ingesteld")
        print("  LIVE mode werkt niet tot dit opgelost is")

    try:
        ex = make_exchange()
        det = ex.fetch_usdc_balance_detailed()
        if det.get("error"):
            print(f"  Bitvavo API fout: {det['error']}")
        else:
            print(f"  Bitvavo USDC: trading=${det.get('total', 0):.2f} | "
                  f"beschikbaar=${det.get('available', 0):.2f} | "
                  f"inOrder=${det.get('inOrder', 0):.2f}")
    except Exception as e:
        print(f"  (kon USDC-saldo niet ophalen: {e})")

    bot = TradingBot(CONFIG)
    bot.start()
    app = create_dashboard(bot)
    print(f"  Dashboard draait op: http://{CONFIG.DASHBOARD_HOST}:{CONFIG.DASHBOARD_PORT}")
    try:
        app.run(host=CONFIG.DASHBOARD_HOST, port=CONFIG.DASHBOARD_PORT,
                debug=False, use_reloader=False)
    except KeyboardInterrupt:
        bot.stop()
        print("Shutdown.")


if __name__ == "__main__":
    main()