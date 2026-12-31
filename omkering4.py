"""
=====================================================================
+ waveomkering - v207: WT-KRUISING + ZONE-ENTRY + RR-TP-LADDER + OKX OCO
+
+ LONG alleen bij WaveTrend PAARS -> BLAUW nabij demand.
+ SHORT alleen bij WaveTrend BLAUW -> PAARS nabij supply.
+ RR 1:1.5; TP1/TP2/TP3 op 50%/75%/100% van de TP3-afstand.
+ TP1 sluit 50% en TP2 25% van de oorspronkelijke positie;
+ TP3 sluit het restant. OKX gebruikt OCO met TP3 en zone-SL.
+ BE-SL, trailing stop, zone-SL +/-4 ticks en reconcile blijven actief.
+
+ waveomkering - v206: ZONE-SL (SL boven supply / onder demand + buffer)
+
+ Wijzigingen t.o.v. v205:
+   1) ZONE-SL als primair SL-mechanisme:
+      - SHORT entry: SL boven dichtstbijzijnde supplyzone + buffer ticks
+      - LONG  entry: SL onder dichtstbijzijnde demandzone  - buffer ticks
+      - Buffer = ZONE_SL_BUFFER_TICKS x OKX tick-size (default 4 ticks)
+   2) Bij NIEUWE supply/demand-zones wordt de SL DWINGEND aangepast
+      naar het nieuwe zone-niveau +/- buffer (ook als dit wijder is).
+   3) BE-SL en trailing stop kunnen de SL ONLY strakker maken,
+      nooit wijder dan het zone-niveau.
+   4) OKX SL-only algo-order wordt geamend bij elke zone-SL wijziging.
+   5) Fallback: als er geen zone beschikbaar is, wordt ATR-SL gebruikt.
+
+ waveomkering - v205: SMC LITE + ZONE-GEFILTERDE WT-OMKERING
+
+ Wijzigingen t.o.v. v204:
+   1) FluidTrades - SMC Lite (Pmgjiv) supply/demand-zones toegevoegd als
+      Python-port. De zone-engine is beschikbaar onder MPL 2.0:
+      https://mozilla.org/MPL/2.0/
+   2) Een WaveTrend-omkering sluit/flipt alleen als de prijs nabij de
+      tegenoverliggende actieve SMC-zone is:
+      LONG + PAARS + supplyzone | SHORT + BLAUW + demandzone.
+   3) Bij zo'n zone-exit sluit de bot alleen bij positieve geprojecteerde
+      netto PnL na entry+exit fees en slippage. Bij verlies blijft de
+      positie open en werken BE-SL, trailing en ATR-SL door.
+   4) De omgekeerde entry volgt pas zodra de oude positie dicht is.
+      Zone-afstand = SMC_ZONE_PROXIMITY_ATR x ATR(ATR_LEN), default 1.0 x ATR(14).
+
+ waveomkering - v204: WAVETREND BEPAALT ENTRY EN EXIT
+
+ Strategiewijziging t.o.v. v203:
+   1) VERWIJDERD:
+      - 4H Stochastic HTF-filter (7/3/3)
+      - FluidTrades SMC Lite supply/demand-zones (zone-engine + zone-SL)
+      - RR-TP-ladder (partial TP's TP1/TP2/TP3) en range-detectie
+      - UT Bot (was al uit de signaallogica), entry-venster, setup-age
+      - cooldown (er is GEEN cooldown meer)
+   2) ENTRY (laatste GESLOTEN 1H-bar):
+      - WaveTrend BLAUW (wt1 > wt2) -> LONG
+      - WaveTrend PAARS (wt1 < wt2) -> SHORT
+   3) EXIT: bij de WaveTrend-OMKERING wordt de open positie gesloten
+      (winstname) en direct de omgekeerde positie geopend:
+      - LONG + omslag blauw -> paars  -> long sluiten + SHORT
+      - SHORT + omslag paars -> blauw -> short sluiten + LONG
+      De exit wordt op de KLEUR beoordeeld, niet alleen op de kruising,
+      zodat ook geadopteerde/teruggezette posities correct sluiten.
+   4) SL: initieel ATR_SL_MULT x ATR(14) vanaf de entry (default 2x),
+      plus BE-SL (fees + slippage + min-winst) en trailing stop
+      (ATR-afstand, winstvloer = break-even). Geen vaste TP meer:
+      de exit wordt bepaald door WaveTrend, ATR-SL, BE-SL of trailing.
+   5) OKX: bij entry wordt een protectie-algo-order (SL-only,
+      reduce-only) geplaatst. WaveTrend-omkering is GEEN prijslevel;
+      de winstname bij de omkering voert de bot daarom zelf uit:
+      de working algo-order wordt geannuleerd, de positie wordt tegen
+      de markt gesloten en direct wordt een NIEUWE protectie-order in
+      de omgekeerde richting geplaatst.
+   6) Entry-signature per signaal-bar blijft als dubbele-entry-
+      beveiliging; er is geen tijd-cooldown.
+
+ Behouden: dashboard, charts (WaveTrend), BE-SL, trailing stop,
+ risk-based sizing, dagstop, MAX_POSITIONS, reconcile, DNS-resilience.
=====================================================================
"""

import socket as _socket_mod
import os as _os_mod
import time as _time_mod
import random as _random_mod

# =====================================================================
# v189 FIX 5: DNS-RESILIENCE ("last good" resolv-cache MET TTL)
#   - Elke geslaagde getaddrinfo voor een host:port wordt gecachte MET
#     timestamp; entries verlopen na DNS_CACHE_TTL_SEC (default 600s).
#   - Daardoor geeft een stale IP nooit permanent lock-in: na de TTL
#     wordt opnieuw geprobeerd de host vers te resolven.
#   - Bij een DNS-hik (Errno 11001 getaddrinfo failed) wordt de laatste
#     bekende goed werkende IPv4-antworde gehergebruikt in plaats van
#     meteen te falen. TLS/SNI blijft intact (hostname wordt gewoon
#     meegestuurd, alleen het IP komt uit de cache).
#   - Zet OKX_DNS_PIN_FALLBACK=0 om dit uit te schakelen.
# =====================================================================
OKX_DNS_PIN_FALLBACK = _os_mod.getenv("OKX_DNS_PIN_FALLBACK", "1").lower() == "true"
_DNS_LAST_GOOD = {}
# v189: cache-entries verlopen (default 10 minuten)
DNS_CACHE_TTL_SEC = float(_os_mod.getenv("DNS_CACHE_TTL_SEC", "600"))

def _dns_last_good(key):
    """Gecachte resolutie teruggeven, maar ALLSLECHTS als hij nog niet
    verlopen is (TTL). Verlopen entries worden gewist -> None."""
    hit = _DNS_LAST_GOOD.get(key)
    if hit is None:
        return None
    res, ts = hit
    if (_time_mod.time() - ts) > DNS_CACHE_TTL_SEC:
        # stale IP: niet meer vertrouwen, cache-entry laten verlopen
        _DNS_LAST_GOOD.pop(key, None)
        return None
    return res

_orig_gai = _socket_mod.getaddrinfo
def _ipv4_only_gai(host, port, family=0, type=0, proto=0, flags=0):
    key = (host, port)
    try:
        res = _orig_gai(host, port, _socket_mod.AF_INET, type, proto, flags)
        if res:
            _DNS_LAST_GOOD[key] = (res, _time_mod.time())
        return res
    except Exception:
        if OKX_DNS_PIN_FALLBACK:
            cached = _dns_last_good(key)
            if cached:
                return list(cached)
        try:
            return _orig_gai(host, port, family, type, proto, flags)
        except Exception:
            if OKX_DNS_PIN_FALLBACK:
                cached = _dns_last_good(key)
                if cached:
                    return list(cached)
            raise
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
import math
import re
import hmac
import base64
import hashlib
import logging
import threading
import traceback
import warnings
from datetime import datetime, timezone, timedelta
from dataclasses import dataclass, asdict, field
from typing import Optional, List, Dict, Tuple, Any
from urllib.parse import urlencode

import numpy as np
import pandas as pd

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle, FancyArrowPatch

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

logging.getLogger("websocket").setLevel(logging.CRITICAL)
logging.getLogger("websocket-client").setLevel(logging.CRITICAL)
logging.getLogger("websockets").setLevel(logging.CRITICAL)
logging.getLogger("werkzeug").setLevel(logging.ERROR)
logging.getLogger("dash").setLevel(logging.ERROR)
logging.getLogger("urllib3").setLevel(logging.ERROR)


_MPL_LOCK = threading.RLock()


class _AMSFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):
        dt = datetime.fromtimestamp(record.created, tz=AMS_TZ)
        return dt.strftime(datefmt or "%H:%M:%S")


_handler = logging.StreamHandler()
_handler.setFormatter(_AMSFormatter(fmt="%(asctime)s | %(levelname)s | %(message)s",
                                     datefmt="%H:%M:%S"))
logging.basicConfig(level=logging.INFO, handlers=[_handler])

log = logging.getLogger("bot-v183-single-1h")
log.setLevel(logging.INFO)


def ams_now() -> datetime:
    return datetime.now(AMS_TZ)


def ams_str(fmt: str = "%H:%M:%S") -> str:
    return ams_now().strftime(fmt)


# =====================================================================
# v176 FIX 1: LOG-DEDUPLICATIE (geen 8x dezelfde fout in 1 seconde)
#   - Identieke fouten (zelfde key) worden binnen NET_LOG_DEDUP_SEC
#     slechts 1x gelogd; de rest wordt geteld en periodiek samengevat.
#   - Na herstel wordt 1x een "hersteld"-regel gelogd.
# =====================================================================
NET_LOG_DEDUP_SEC = float(_os_mod.getenv("NET_LOG_DEDUP_SEC", "300"))


class NetworkLogDedup:
    def __init__(self, window_sec: float = NET_LOG_DEDUP_SEC):
        self._window = max(30.0, float(window_sec))
        self._lock = threading.RLock()
        self._state: Dict[str, Dict[str, Any]] = {}

    def error(self, key: str, msg: str):
        now = time.time()
        with self._lock:
            st = self._state.get(key)
            if st is None or (now - st["last_log"]) >= self._window:
                suppressed = st["suppressed"] if st else 0
                first = st["first_seen"] if st else now
                if st is not None and suppressed > 0:
                    dur = now - first
                    log.error(
                        f"{msg} [dedup: {suppressed}x gelijke fouten in de afgelopen "
                        f"{dur:.0f}s, eenmalig samengevat]")
                else:
                    log.error(msg)
                self._state[key] = {"last_log": now, "first_seen": now, "suppressed": 0}
            else:
                st["suppressed"] += 1

    def recovered(self, key: str, ok_msg: str):
        now = time.time()
        with self._lock:
            st = self._state.pop(key, None)
        if st and (now - st["last_log"]) >= 5.0 and st["suppressed"] > 0:
            log.info(f"{ok_msg} [hersteld; {st['suppressed']}x fouten waren onderdrukt]")

    def summary(self) -> Dict[str, int]:
        with self._lock:
            return {k: int(v["suppressed"]) for k, v in self._state.items()
                    if v["suppressed"] > 0}


NET_DEDUP = NetworkLogDedup()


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


# v186: parser voor per-coin risico-overrides: "AVAX=0.01,ETH=0.005"
def _parse_per_coin_risk_overrides() -> Dict[str, float]:
    raw = _env_clean("RISK_PER_TRADE_PCT_PER_COIN", "")
    out: Dict[str, float] = {}
    for part in raw.split(","):
        part = part.strip()
        if not part or "=" not in part:
            continue
        coin, _, val = part.partition("=")
        try:
            pct = float(val.strip())
        except ValueError:
            log.warning(f"RISK_PER_TRADE_PCT_PER_COIN: invalide waarde '{part}' overgeslagen")
            continue
        if 0 < pct <= 0.05:
            out[coin.strip().upper()] = pct
        else:
            log.warning(f"RISK_PER_TRADE_PCT_PER_COIN: '{part}' buiten 0-5% - overgeslagen")
    return out


OKX_API_KEY        = _env_strip_quotes("OKX_API_KEY", "")
OKX_API_SECRET     = _env_strip_quotes("OKX_API_SECRET", "")
OKX_API_PASSPHRASE = _env_strip_quotes("OKX_API_PASSPHRASE", "")
OKX_REGION         = _env_clean("OKX_REGION", "EEA").upper()
OKX_SIMULATED      = _env_clean("OKX_SIMULATED", "0")

USE_WEBSOCKET = _env_clean("USE_WEBSOCKET", "True").lower() == "true"
STATE_FILE    = _env_clean("STATE_FILE", "bot_state_stdfn.json")

PAPER_START_USDC = float(_env_clean("PAPER_START_USDC", "150"))

ALLOW_LIVE_SHORT   = _env_clean("ALLOW_LIVE_SHORT", "True").lower() == "true"
ALLOW_LIVE_MARGIN  = _env_clean("ALLOW_LIVE_MARGIN", "True").lower() == "true"
# v186: 0.5% per trade zodat MAX_POSITIONS=3 samen maximaal 1,5% van de
# 3% dagstop gebruikt (was 1% -> 3 trades fout = dagstop).
RISK_PER_TRADE_PCT = float(_env_clean("RISK_PER_TRADE_PCT", "0.005"))
MAX_OPEN_POSITIONS = int(_env_clean("MAX_OPEN_POSITIONS", "3"))
DAILY_STOP_LOSS    = float(_env_clean("DAILY_STOP_LOSS", "0.03"))
DEFAULT_LEVERAGE   = int(_env_clean("DEFAULT_LEVERAGE", "2"))
MAX_LEVERAGE_HARD  = int(_env_clean("MAX_LEVERAGE_HARD", "10"))


MIN_PARTIAL_SPLIT_SIZE = max(1, int(_env_clean("MIN_PARTIAL_SPLIT_SIZE", "4")))


# v196: break-even-SL met kostenbuffer (LOS van TP1)
BE_SL_AFTER_TP1_ENABLED      = _env_clean("BE_SL_AFTER_TP1_ENABLED", "True").lower() == "true"
BE_SL_EXTRA_BUFFER_PCT_ENV   = float(_env_clean("BE_SL_EXTRA_BUFFER_PCT", "0.001"))
BE_SL_INCLUDE_PROFIT_MARGIN  = _env_clean("BE_SL_INCLUDE_PROFIT_MARGIN", "True").lower() == "true"
BE_SL_MAX_ATTEMPTS           = int(_env_clean("BE_SL_MAX_ATTEMPTS", "5"))

BE_TRIGGER_BEFORE_TP1        = _env_clean("BE_TRIGGER_BEFORE_TP1", "True").lower() == "true"

# v189 FIX 2: trailing stop op 1H-schaal i.p.v. vaste %-waardes die voor
# 1H-bars te krap waren (0,4%/0,3% is binnen 1 bar bereikt en dan direct
# uitgetrapt):
#   - Activatie: pas na TRAILING_ACTIVATION_R * risico (default 1,0R)
#   - Afstand:   TRAILING_ATR_MULT x ATR(14) op de 1H (default 1,0x),
#                per coin adaptief; fallback = de SL-afstand bij entry.
TRAILING_STOP_ENABLED         = _env_clean("TRAILING_STOP_ENABLED", "True").lower() == "true"
TRAILING_ACTIVATION_R         = float(_env_clean("TRAILING_ACTIVATION_R", "1.0"))
TRAILING_ATR_MULT             = float(_env_clean("TRAILING_ATR_MULT", "1.0"))
TRAILING_STOP_MIN_STEP_PCT    = float(_env_clean("TRAILING_STOP_MIN_STEP_PCT", "0.0005"))

RESET_DAILY_STOP_ON_START = _env_clean("RESET_DAILY_STOP_ON_START", "True").lower() == "true"

# v198: entry-signature verloopt na deze tijd (0 = geen TTL, blokkeert dan
# oneindig zolang de signaal-bar-signature gelijk blijft)
ENTRY_SIGNATURE_TTL_SEC = max(0, int(_env_clean("ENTRY_SIGNATURE_TTL_SEC", "43200")))
# v188: GF-touch-exit verwijderd (legacy v183); exits lopen uitsluitend via
# TP/SL, partial-TP, BE-SL en trailing stop.

# v186: signaal-evaluatie op de laatste GESLOTEN bar (iloc[-2]) i.p.v. de
# vormende bar (iloc[-1]). Voorkomt flikkerende signalen binnen 1 candle.
ENTRY_SIGNAL_CLOSED_BAR = _env_clean("ENTRY_SIGNAL_CLOSED_BAR", "True").lower() == "true"

# v186: realistische maintenance margin voor compute_liq_price (OKX: ~0,4-1%).
LIQ_MMR_PCT = float(_env_clean("LIQ_MMR_PCT", "0.008"))

CORRELATION_MAX_SAME_DIRECTION = int(_env_clean("CORRELATION_MAX_SAME_DIRECTION", "3"))
ONLY_ONE_DIRECTION_AT_A_TIME   = _env_clean("ONLY_ONE_DIRECTION_AT_A_TIME", "False").lower() == "true"

FEE_RATE_ENV = float(_env_clean("FEE_RATE", "0.0002"))
MIN_NET_PROFIT_PCT_ENV = float(_env_clean("MIN_NET_PROFIT_PCT", "0.0005"))


DYN_SLIPPAGE_ENABLED       = _env_clean("DYN_SLIPPAGE_ENABLED", "True").lower() == "true"
DYN_SLIPPAGE_BOOK_DEPTH    = int(_env_clean("DYN_SLIPPAGE_BOOK_DEPTH", "5"))
DYN_SLIPPAGE_TTL_SEC       = int(_env_clean("DYN_SLIPPAGE_TTL_SEC", "60"))
DYN_SLIPPAGE_MIN_PCT       = float(_env_clean("DYN_SLIPPAGE_MIN_PCT", "0.0001"))
DYN_SLIPPAGE_MAX_PCT       = float(_env_clean("DYN_SLIPPAGE_MAX_PCT", "0.0050"))
DYN_SLIPPAGE_SAFETY_MULT   = float(_env_clean("DYN_SLIPPAGE_SAFETY_MULT", "1.5"))

MARGIN_MODE_DEFAULT = _env_clean("MARGIN_MODE", "isolated").lower()
MARGIN_LEVERAGE_DEFAULT = DEFAULT_LEVERAGE
MARGIN_LEVERAGE_MAX = MAX_LEVERAGE_HARD

RECONCILE_ON_STARTUP = _env_clean("RECONCILE_ON_STARTUP", "True").lower() == "true"
ADOPT_ORPHANS = _env_clean("ADOPT_ORPHANS", "True").lower() == "true"
CLEANUP_DANGLING_ALGO = _env_clean("CLEANUP_DANGLING_ALGO", "True").lower() == "true"
# v175: aantal opeenvolgende GESLAAGDE lege posities-fetches voordat een
# lokaal-alleen positie als extern wordt gesloten (beschermt tegen timeouts)
RECONCILE_EMPTY_CONFIRM = int(_env_clean("RECONCILE_EMPTY_CONFIRM", "3"))

# =====================================================================

# --- Enhanced Wave Trend Oscillator (Eli Cobra) - signaalfilter --------
# Defaults zoals in de strategie (tabblad Inputs ongewijzigd):
WT_CHANNEL_LEN        = int(_env_clean("WT_CHANNEL_LEN", "10"))
WT_AVG_LEN            = int(_env_clean("WT_AVG_LEN", "21"))
WT_OB_LEVEL           = float(_env_clean("WT_OB_LEVEL", "60.0"))
WT_OS_LEVEL           = float(_env_clean("WT_OS_LEVEL", "-60.0"))

# v204: initiele stop-loss = ATR_SL_MULT x ATR(ATR_LEN) vanaf de entry
ATR_SL_MULT = float(_env_clean("ATR_SL_MULT", "2.0"))
ATR_LEN = int(_env_clean("ATR_LEN", "14"))

SMC_SWING_LEN = int(_env_clean("SMC_SWING_LEN", "10"))
SMC_HIST_KEEP = int(_env_clean("SMC_HIST_KEEP", "20"))
SMC_BOX_WIDTH = float(_env_clean("SMC_BOX_WIDTH", "2.5"))
SMC_ATR_LEN = int(_env_clean("SMC_ATR_LEN", "50"))
SMC_OVERLAP_ATR_MULT = float(_env_clean("SMC_OVERLAP_ATR_MULT", "2.0"))
SMC_ZONE_PROXIMITY_ATR = float(_env_clean("SMC_ZONE_PROXIMITY_ATR", "1.0"))

# v206: ZONE-SL - SL placement boven supply / onder demand zones
# Buffer in ticks (vermenigvuldigd met OKX tick-size per coin)
ZONE_SL_ENABLED = _env_clean("ZONE_SL_ENABLED", "True").lower() == "true"
ZONE_SL_BUFFER_TICKS = int(_env_clean("ZONE_SL_BUFFER_TICKS", "4"))

RR_TARGET = float(_env_clean("RR_TARGET", "1.5"))
TP1_TARGET_PCT = float(_env_clean("TP1_TARGET_PCT", "0.50"))
TP2_TARGET_PCT = float(_env_clean("TP2_TARGET_PCT", "0.75"))
TP3_TARGET_PCT = float(_env_clean("TP3_TARGET_PCT", "1.00"))
PARTIAL_TP_ENABLED = _env_clean("PARTIAL_TP_ENABLED", "True").lower() == "true"
PARTIAL_TP_FRACTION_1 = float(_env_clean("PARTIAL_TP_FRACTION_1", "0.50"))
PARTIAL_TP_FRACTION_2 = float(_env_clean("PARTIAL_TP_FRACTION_2", "0.25"))



class Config:
    def __init__(self):
        self.BASE_COINS = ["ETH", "AAVE", "APE", "SOL", "ADA", "AVAX", "XRP", "LINK"]
        self.QUOTE = "USD"
        self.WS_SYMBOLS = {c: f"{c}-USD_UM_XPERP" for c in self.BASE_COINS}
        self.REST_SYMBOLS = {c: [] for c in self.BASE_COINS}
        self.PRICE_DECIMALS = {
            "BTC": 2, "ETH": 2, "AAVE": 2, "APE": 3,
            "SOL": 2, "ADA": 4, "AVAX": 2, "XRP": 4, "LINK": 2,
        }

        self.AUTO_TRADE_DEFAULT = True
        self.TF = "1H"

        # Enhanced Wave Trend Oscillator (strategie: defaults 10/21):
        self.WT_CHANNEL_LEN = max(2, WT_CHANNEL_LEN)
        self.WT_AVG_LEN = max(2, WT_AVG_LEN)
        self.WT_OB_LEVEL = WT_OB_LEVEL
        self.WT_OS_LEVEL = WT_OS_LEVEL
        # v204: initiele SL op ATR-afstand (geen zone-SL meer)
        self.ATR_SL_MULT = max(0.1, ATR_SL_MULT)
        self.ATR_LEN = max(5, ATR_LEN)
        self.SMC_SWING_LEN = max(1, min(50, SMC_SWING_LEN))
        self.SMC_HIST_KEEP = max(5, min(50, SMC_HIST_KEEP))
        self.SMC_BOX_WIDTH = max(1.0, min(10.0, SMC_BOX_WIDTH))
        self.SMC_ATR_LEN = max(5, SMC_ATR_LEN)
        self.SMC_OVERLAP_ATR_MULT = max(0.0, SMC_OVERLAP_ATR_MULT)
        self.SMC_ZONE_PROXIMITY_ATR = max(0.0, SMC_ZONE_PROXIMITY_ATR)
        # v206: zone-SL configuratie
        self.ZONE_SL_ENABLED = ZONE_SL_ENABLED
        self.ZONE_SL_BUFFER_TICKS = max(0, ZONE_SL_BUFFER_TICKS)
        self.RR_TARGET = max(0.1, RR_TARGET)
        self.TP_TARGET_PCT = tuple(sorted(
            max(0.01, min(1.0, float(v)))
            for v in (TP1_TARGET_PCT, TP2_TARGET_PCT, TP3_TARGET_PCT)
        ))
        self.PARTIAL_TP_ENABLED = PARTIAL_TP_ENABLED
        self.PARTIAL_TP_FRACTION_1 = max(0.0, min(0.9, PARTIAL_TP_FRACTION_1))
        self.PARTIAL_TP_FRACTION_2 = max(
            0.0, min(1.0 - self.PARTIAL_TP_FRACTION_1, PARTIAL_TP_FRACTION_2))


        self.RISK_PER_TRADE_PCT = RISK_PER_TRADE_PCT
        # v186: per-coin overrides env-gestuurd ("AVAX=0.01,SOL=0.004"),
        # default LEEG. De oude hardcoded AVAX=3%-override is verwijderd:
        # die was groter dan de dagstop-relatie toestaat (typo/overblijfsel).
        self.RISK_PER_TRADE_PCT_PER_COIN: Dict[str, float] = _parse_per_coin_risk_overrides()

        self.MAX_POSITIONS = MAX_OPEN_POSITIONS
        self.MAX_DAILY_LOSS_PCT = DAILY_STOP_LOSS
        self.MIN_EQUITY_USDC = 10.0
        self.CORRELATION_MAX_SAME_DIRECTION = CORRELATION_MAX_SAME_DIRECTION
        self.ONLY_ONE_DIRECTION_AT_A_TIME = ONLY_ONE_DIRECTION_AT_A_TIME

        self.FEE_RATE = FEE_RATE_ENV
        self.MIN_NET_PROFIT_PCT = MIN_NET_PROFIT_PCT_ENV
        self.PROFIT_MARGIN_PCT  = 0.002


        # v196: break-even-SL met kostenbuffer (LOS van TP1)
        self.BE_SL_AFTER_TP1_ENABLED = BE_SL_AFTER_TP1_ENABLED
        self.BE_SL_EXTRA_BUFFER_PCT = max(0.0, BE_SL_EXTRA_BUFFER_PCT_ENV)
        self.BE_SL_INCLUDE_PROFIT_MARGIN = BE_SL_INCLUDE_PROFIT_MARGIN
        self.BE_SL_MAX_ATTEMPTS = max(1, BE_SL_MAX_ATTEMPTS)
        # v196: BE los van TP1 - trigger (BE-prijs + buffer) is altijd actief
        self.BE_TRIGGER_BEFORE_TP1 = BE_TRIGGER_BEFORE_TP1

        # v189 FIX 2: trailing op 1H-schaal (R-activatie + ATR-afstand)
        self.TRAILING_STOP_ENABLED = TRAILING_STOP_ENABLED
        self.TRAILING_ACTIVATION_R = max(0.1, TRAILING_ACTIVATION_R)
        self.TRAILING_ATR_MULT = max(0.2, TRAILING_ATR_MULT)
        self.TRAILING_STOP_MIN_STEP_PCT = max(0.0, TRAILING_STOP_MIN_STEP_PCT)

        self._dynamic_contract_sizes: Dict[str, float] = {}
        self._tick_sizes: Dict[str, float] = {}

        self.TICK_SIZES = {
            "BTC": 0.1, "ETH": 0.01, "AAVE": 0.01, "APE": 0.001,
            "SOL": 0.01, "ADA": 0.0001, "AVAX": 0.01, "XRP": 0.0001, "LINK": 0.01,
        }

        # v202: statische slippage per coin, env-overridable via
        # SLIPPAGE_<COIN> (bijv. SLIPPAGE_AAVE=0.0010).
        # AAVE 0.0025 -> 0.0010: bij de kleine trade-sizes van deze bot
        # is de reele fill-slippage typisch 0.01-0.05% per kant; de oude
        # 0.25% aanname liet de roundtrip-kosten (~0.54%) hoger uitkomen
        # dan het risicobudget (0.50%), waardoor elke AAVE-entry werd
        # geskipt met "sizing mislukt (risk_after_fees <= 0)".
        self.SLIPPAGE_ETH  = float(_env_clean("SLIPPAGE_ETH",  "0.0004"))
        self.SLIPPAGE_AAVE = float(_env_clean("SLIPPAGE_AAVE", "0.0010"))
        self.SLIPPAGE_APE  = float(_env_clean("SLIPPAGE_APE",  "0.0014"))
        self.SLIPPAGE_SOL  = float(_env_clean("SLIPPAGE_SOL",  "0.0008"))
        self.SLIPPAGE_ADA  = float(_env_clean("SLIPPAGE_ADA",  "0.0010"))
        self.SLIPPAGE_AVAX = float(_env_clean("SLIPPAGE_AVAX", "0.0008"))
        self.SLIPPAGE_XRP  = float(_env_clean("SLIPPAGE_XRP",  "0.0010"))
        self.SLIPPAGE_LINK = float(_env_clean("SLIPPAGE_LINK", "0.0008"))

        self.DYN_SLIPPAGE_ENABLED    = DYN_SLIPPAGE_ENABLED
        self.DYN_SLIPPAGE_BOOK_DEPTH = DYN_SLIPPAGE_BOOK_DEPTH
        self.DYN_SLIPPAGE_TTL_SEC    = DYN_SLIPPAGE_TTL_SEC
        self.DYN_SLIPPAGE_MIN_PCT    = DYN_SLIPPAGE_MIN_PCT
        self.DYN_SLIPPAGE_MAX_PCT    = DYN_SLIPPAGE_MAX_PCT
        self.DYN_SLIPPAGE_SAFETY_MULT = DYN_SLIPPAGE_SAFETY_MULT



        # v198: entry-signature wordt pas NA een geslaagde order gezet en
        # verloopt na ENTRY_SIGNATURE_TTL_SEC (0 = geen verval).
        self.ENTRY_SIGNATURE_TTL_SEC = ENTRY_SIGNATURE_TTL_SEC

        # v186: signaal op de gesloten bar + realistische liquidatie-MMR
        self.ENTRY_SIGNAL_CLOSED_BAR = ENTRY_SIGNAL_CLOSED_BAR
        self.LIQ_MMR = max(0.0005, LIQ_MMR_PCT)


        self.DASHBOARD_REFRESH_MS = 10000
        self.DASHBOARD_HOST = "127.0.0.1"
        self.DASHBOARD_PORT = int(_env_clean("DASHBOARD_PORT", "8071"))
        self.CHART_LOOKBACK_CANDLES = 100

        self.CHART_RENDER_TTL_SEC = 30
        self.CHART_REFRESH_SEC = 30
        self.CHART_MIN_RENDER_ROWS = 20

        self.LOOP_SLEEP = 45
        self.FETCH_LIMIT = 300
        self.BALANCE_REFRESH_SEC = 15

        self.OHLC_TTL = {
            "1m": 30, "5m": 60, "15m": 120, "30m": 90,
            "1H": 300, "4H": 900, "12H": 1800, "1D": 3600,
        }

        self.MARGIN_MODE = MARGIN_MODE_DEFAULT if MARGIN_MODE_DEFAULT in ("isolated", "cross") else "isolated"
        self.MARGIN_LEVERAGE_DEFAULT = max(1, min(MARGIN_LEVERAGE_MAX, MARGIN_LEVERAGE_DEFAULT))
        self.MARGIN_LEVERAGE_MAX = MARGIN_LEVERAGE_MAX
        self.ALLOW_LIVE_MARGIN = ALLOW_LIVE_MARGIN
        self.LEVERAGE_PER_COIN = {c: self.MARGIN_LEVERAGE_DEFAULT for c in self.BASE_COINS}

        if OKX_REGION == "EEA":
            self.OKX_REST = "https://my.okx.com"
            self.OKX_REST_FALLBACK = "https://eea.okx.com"
            self.WS_PUBLIC_URL = "wss://ws.okx.com:8443/ws/v5/public"
            self.WS_PUBLIC_URL_FALLBACK = "wss://ws.eea.okx.com:8443/ws/v5/public"
        elif OKX_REGION == "US":
            self.OKX_REST = "https://app.okx.com"
            self.OKX_REST_FALLBACK = "https://us.okx.com"
            self.WS_PUBLIC_URL = "wss://ws.okx.com:8443/ws/v5/public"
            self.WS_PUBLIC_URL_FALLBACK = "wss://ws.eea.okx.com:8443/ws/v5/public"
        else:
            self.OKX_REST = "https://www.okx.com"
            self.OKX_REST_FALLBACK = "https://eea.okx.com"
            self.WS_PUBLIC_URL = "wss://ws.okx.com:8443/ws/v5/public"
            self.WS_PUBLIC_URL_FALLBACK = "wss://ws.eea.okx.com:8443/ws/v5/public"

        self.WS_RECONNECT_DELAY = 8

        self.ALLOW_LIVE_SHORT = ALLOW_LIVE_SHORT
        self.PAPER_START_USDC = PAPER_START_USDC
        self.SIMULATED = OKX_SIMULATED
        self.RECONCILE_ON_STARTUP = RECONCILE_ON_STARTUP
        self.ADOPT_ORPHANS = ADOPT_ORPHANS
        self.CLEANUP_DANGLING_ALGO = CLEANUP_DANGLING_ALGO
        self.RECONCILE_EMPTY_CONFIRM = max(2, RECONCILE_EMPTY_CONFIRM)

        self.RESET_DAILY_STOP_ON_START = RESET_DAILY_STOP_ON_START

    def slippage_map(self):
        return {
            "ETH": self.SLIPPAGE_ETH, "AAVE": self.SLIPPAGE_AAVE,
            "APE": self.SLIPPAGE_APE, "SOL": self.SLIPPAGE_SOL,
            "ADA": self.SLIPPAGE_ADA, "AVAX": self.SLIPPAGE_AVAX,
            "XRP": self.SLIPPAGE_XRP, "LINK": self.SLIPPAGE_LINK,
        }

    def price_decimals(self, coin):
        return self.PRICE_DECIMALS.get(coin.upper(), 2)

    def ws_symbol(self, coin):
        return self.WS_SYMBOLS.get(coin.upper(), f"{coin.upper()}-USD_UM_XPERP")

    def rest_symbols(self, coin):
        v = self.REST_SYMBOLS.get(coin.upper())
        if isinstance(v, str):
            return [v]
        if isinstance(v, list) and v:
            return v
        return [f"{coin.upper()}-USD_UM_XPERP"]

    def rest_symbol(self, coin):
        syms = self.rest_symbols(coin)
        return syms[0] if syms else f"{coin.upper()}-USD_UM_XPERP"

    def get_leverage(self, coin):
        return int(self.LEVERAGE_PER_COIN.get(coin.upper(), self.MARGIN_LEVERAGE_DEFAULT))

    def set_leverage(self, coin, lev):
        lev = max(1, min(self.MARGIN_LEVERAGE_MAX, int(lev)))
        self.LEVERAGE_PER_COIN[coin.upper()] = lev
        return lev

    def get_risk_pct(self, coin: str) -> float:
        return float(self.RISK_PER_TRADE_PCT_PER_COIN.get(
            coin.upper(), self.RISK_PER_TRADE_PCT))

    def set_dynamic_contract_size(self, coin: str, ct_val: float):
        self._dynamic_contract_sizes[coin.upper()] = float(ct_val)

    def set_dynamic_tick_size(self, coin: str, tick: float):
        if tick and tick > 0:
            self._tick_sizes[coin.upper()] = float(tick)

    def get_contract_size(self, coin):
        c = coin.upper()
        if c in self._dynamic_contract_sizes:
            return self._dynamic_contract_sizes[c]
        fallback = {
            "ETH": 0.01, "AAVE": 0.1, "APE": 10.0, "SOL": 1.0,
            "ADA": 100.0, "AVAX": 1.0, "XRP": 100.0, "LINK": 1.0,
        }
        return fallback.get(c, 1.0)

    def get_tick_size(self, coin):
        c = coin.upper()
        if c in self._tick_sizes:
            return self._tick_sizes[c]
        return self.TICK_SIZES.get(c, 0.01)



CONFIG = Config()


# =====================================================================
# v176 FIX 3b: DNS-WARMUP THREAD
#   - Houdt de DNS-cache warm door elke NET_DNS_WARMUP_SEC alle OKX
#     hosts resolving te houden buiten de handels-lus. Zo heeft de
#     last-good cache in de getaddrinfo-patch altijd verse data en
#     kan een korte resolver-hik private calls niet blokkeren.
# =====================================================================
NET_DNS_WARMUP_SEC = float(_os_mod.getenv("NET_DNS_WARMUP_SEC", "60"))


def _dns_warmup_loop():
    hosts = set()
    for cfg_attr in ("OKX_REST", "OKX_REST_FALLBACK"):
        try:
            from urllib.parse import urlparse
            h = str(urlparse(getattr(CONFIG, cfg_attr)).hostname)
            if h:
                hosts.add((h, 443))
        except Exception:
            pass
    for ws_url in {getattr(CONFIG, "WS_PUBLIC_URL", ""),
                   getattr(CONFIG, "WS_PUBLIC_URL_FALLBACK", "")}:
        try:
            from urllib.parse import urlparse
            h = str(urlparse(ws_url).hostname)
            p = urlparse(ws_url).port or 8443
            if h:
                hosts.add((h, p))
        except Exception:
            pass
    while True:
        for (h, p) in sorted(hosts):
            try:
                _socket_mod.getaddrinfo(h, p, _socket_mod.AF_INET, _socket_mod.SOCK_STREAM)
            except Exception:
                # cache + patch vangen dit op; geen logspam
                pass
        time.sleep(NET_DNS_WARMUP_SEC)


_dns_warmup_thread = threading.Thread(target=_dns_warmup_loop, daemon=True)
_dns_warmup_thread.start()


# =====================================================================
# API KEY VALIDATIE
# =====================================================================
def validate_api_keys():
    issues = []
    key_ok = bool(OKX_API_KEY) and OKX_API_KEY != "your_api_key_here"
    secret_ok = bool(OKX_API_SECRET) and OKX_API_SECRET != "your_secret_here"
    pass_ok = bool(OKX_API_PASSPHRASE) and OKX_API_PASSPHRASE != "your_passphrase_here"

    def mask(s: str) -> str:
        if not s:
            return "(leeg)"
        if len(s) <= 6:
            return "***"
        return f"{s[:4]}...{s[-4:]} (len={len(s)})"

    log.info("=" * 60)
    log.info("API-KEY VALIDATIE")
    log.info(f"  OKX_API_KEY        : {'OK' if key_ok else 'MIST'} {mask(OKX_API_KEY)}")
    log.info(f"  OKX_API_SECRET     : {'OK' if secret_ok else 'MIST'} {mask(OKX_API_SECRET)}")
    log.info(f"  OKX_API_PASSPHRASE : {'OK' if pass_ok else 'MIST'} {mask(OKX_API_PASSPHRASE)}")
    log.info(f"  OKX_REGION         : {OKX_REGION}")
    log.info(f"  OKX_SIMULATED      : {OKX_SIMULATED}")
    log.info(f"  REST primary       : {CONFIG.OKX_REST}")
    log.info(f"  REST fallback      : {CONFIG.OKX_REST_FALLBACK}")
    log.info("=" * 60)

    if not key_ok:
        issues.append("OKX_API_KEY ontbreekt of is placeholder")
    if not secret_ok:
        issues.append("OKX_API_SECRET ontbreekt of is placeholder")
    if not pass_ok:
        issues.append("OKX_API_PASSPHRASE ontbreekt of is placeholder")

    if issues:
        log.warning("API-KEY PROBLEMEN GEVONDEN:")
        for i in issues:
            log.warning(f"  - {i}")
        log.warning("LIVE mode zal niet werken tot dit opgelost is.")
    else:
        log.info("Alle API keys aanwezig - LIVE mode is beschikbaar.")

    return not issues


API_KEYS_VALID = validate_api_keys()


# =====================================================================
# v189 FIX 4: PAPER-PERIODE EERST
#   - De bot start standaard ALTIJD in PAPER.
#   - LIVE is alleen mogelijk als ALLE drie de voorwaarden kloppen:
#       1) TRADING_MODE=LIVE (expliciet gevraagd)
#       2) ALLOW_LIVE=true (bewuste env-goedkeuring)
#       3) API keys valide
#   - De state-file kan LIVE dus nooit meer stiekem herstellen.
# =====================================================================
TRADING_MODE_REQUESTED = _env_clean("TRADING_MODE", "PAPER").upper()
ALLOW_LIVE_ENV = _env_clean("ALLOW_LIVE", "0").lower() in ("1", "true", "yes", "on")

def live_mode_permitted() -> bool:
    return (TRADING_MODE_REQUESTED == "LIVE"
            and ALLOW_LIVE_ENV
            and API_KEYS_VALID)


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


def compute_liq_price(entry, sl, direction, leverage):
    if leverage <= 1:
        return None
    # v186: realistische maintenance margin (OKX ~0,4-1%); was vast 0.05
    # (5-10x te conservatief, misleidend op het dashboard).
    mmr = getattr(CONFIG, "LIQ_MMR", 0.008)
    if direction == "LONG":
        return entry * (1 - 1.0 / leverage + mmr)
    else:
        return entry * (1 + 1.0 / leverage - mmr)


def round_to_tick(price, tick_size):
    if tick_size <= 0:
        return price
    return round(price / tick_size) * tick_size


def quantize_price(coin, price):
    tick = CONFIG.get_tick_size(coin)
    return round_to_tick(price, tick)




# =====================================================================
# v178.1: RECONCILE-HULPEN (instId-normalisatie + OKX-positie-telling)
# =====================================================================
def normalize_inst_id(inst: str) -> str:
    """'ETH-USD_UM_XPERP-310404' -> 'ETH-USD_UM_XPERP'."""
    return re.sub(r"-\d+$", "", (inst or "").strip())


def coin_from_inst_id(inst: str) -> Optional[str]:
    """Map een OKX instId terug naar de base-coin (ETH, SOL, ...)."""
    norm = normalize_inst_id(inst)
    for c in CONFIG.BASE_COINS:
        if normalize_inst_id(CONFIG.rest_symbol(c)) == norm:
            return c
    # fallback: prefix voor de eerste '-'
    head = norm.split("-")[0].upper()
    return head if head in CONFIG.BASE_COINS else None


# =====================================================================
# v196: BREAK-EVEN-SL MET KOSTENBUFFER (LOS VAN TP1)
# =====================================================================
def get_be_sl_min_profit_pct(coin):
    value = max(0.0, float(CONFIG.MIN_NET_PROFIT_PCT)) + max(0.0, float(CONFIG.PROFIT_MARGIN_PCT))
    if CONFIG.BE_SL_INCLUDE_PROFIT_MARGIN:
        value += max(0.0, float(CONFIG.MIN_NET_PROFIT_PCT))
    return value


def get_be_sl_cost_buffer_pct(coin):
    roundtrip = max(0.0, float(get_roundtrip_cost_pct(coin)))
    extra = max(0.0, float(CONFIG.BE_SL_EXTRA_BUFFER_PCT))
    return roundtrip + get_be_sl_min_profit_pct(coin) + extra


def _outward_tick(coin, price, direction):
    tick = float(CONFIG.get_tick_size(coin) or 0.0)
    price = float(price)
    if not math.isfinite(price):
        return price
    if not math.isfinite(tick) or tick <= 0:
        return price
    if direction == "LONG":
        return float(math.ceil((price - tick * 1e-9) / tick) * tick)
    return float(math.floor((price + tick * 1e-9) / tick) * tick)


def be_sl_trigger_buffer(coin, price):
    tick = float(CONFIG.get_tick_size(coin) or 0.0)
    price = float(price)
    return max(tick, price * 0.0002, price * max(0.0, float(get_slippage(coin))))


def be_sl_triggered(price, be_target, direction, coin):
    buffer = be_sl_trigger_buffer(coin, price)
    if str(direction).upper() == "LONG":
        return float(price) >= float(be_target) + buffer
    return float(price) <= float(be_target) - buffer


def compute_breakeven_sl(entry, old_sl, direction, coin):
    try:
        entry_value = float(entry)
    except (TypeError, ValueError):
        return old_sl, False
    if not math.isfinite(entry_value) or entry_value <= 0:
        return old_sl, False
    direction = str(direction or "").upper()
    if direction not in ("LONG", "SHORT"):
        return old_sl, False
    buffer_pct = get_be_sl_cost_buffer_pct(coin)
    if not math.isfinite(buffer_pct) or buffer_pct < 0:
        return old_sl, False
    if direction == "LONG":
        raw = entry_value * (1.0 + buffer_pct)
    else:
        raw = entry_value * (1.0 - buffer_pct)
        if raw <= 0:
            return old_sl, False
    be = _outward_tick(coin, raw, direction)
    if not math.isfinite(be) or be <= 0:
        return old_sl, False
    old_valid = old_sl is not None
    old_value = None
    if old_valid:
        try:
            old_value = float(old_sl)
            old_valid = math.isfinite(old_value) and old_value > 0
        except (TypeError, ValueError):
            old_valid = False
    if old_valid:
        if direction == "LONG" and old_value >= be:
            return old_sl, False
        if direction == "SHORT" and old_value <= be:
            return old_sl, False
    return be, True


def compute_guaranteed_floor_sl(entry, direction, coin):
    if str(direction or "").upper() not in ("LONG", "SHORT"):
        return None
    if entry is None or entry <= 0:
        return None
    floor, _ = compute_breakeven_sl(
        entry,
        0.0 if str(direction).upper() == "LONG" else float("inf"),
        direction,
        coin,
    )
    return floor if floor and floor > 0 else None


def get_guaranteed_min_profit_pct(coin):
    return get_be_sl_min_profit_pct(coin)


# =====================================================================
# DYNAMISCHE SLIPPAGE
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
            "ETH": 200.0, "AAVE": 100.0, "APE": 100.0,
            "SOL": 100.0, "ADA": 100.0, "AVAX": 100.0, "XRP": 100.0, "LINK": 100.0,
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
        except Exception as e:
            log.debug(f"[dynslip] {coin}: fetch fout: {e}")
            slip = None

        if slip is None or slip <= 0:
            slip = get_static_slippage(coin)

        with self._lock:
            self._cache[coin] = (now, slip)
        return slip

    def _fetch_dynamic(self, coin: str) -> Optional[float]:
        inst = CONFIG.rest_symbol(coin)
        depth = max(1, min(int(CONFIG.DYN_SLIPPAGE_BOOK_DEPTH), 20))
        url = f"{CONFIG.OKX_REST}/api/v5/market/books"
        params = {"instId": inst, "sz": str(depth)}
        r = self._session.get(url, params=params, timeout=8)
        if r.status_code != 200:
            return None
        j = r.json()
        if not isinstance(j, dict) or j.get("code") != "0":
            return None
        rows = j.get("data", []) or []
        if not rows:
            return None
        book = rows[0]
        bids = book.get("bids", []) or []
        asks = book.get("asks", []) or []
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
        depth_slip_buy = self._walk_book(asks, ref_notional, mid, side="buy")
        depth_slip_sell = self._walk_book(bids, ref_notional, mid, side="sell")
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
        out = {}
        for c in CONFIG.BASE_COINS:
            out[c] = self.get_slippage(c)
        return out


DYN_SLIPPAGE = DynamicSlippage()


# =====================================================================
# FEE-INCLUSIEVE RISK-BASED SIZING
# =====================================================================
def compute_size_for_risk(equity, entry, sl, risk_pct, leverage, coin):
    if equity <= 0 or entry <= 0 or sl <= 0 or risk_pct <= 0:
        return None, 0.0, 0.0, 0.0, 0.0, 0.0

    risk_per_unit = abs(entry - sl)
    if risk_per_unit <= 0:
        return None, 0.0, 0.0, 0.0, 0.0, 0.0

    roundtrip_pct = get_roundtrip_cost_pct(coin)
    risk_usdc = equity * risk_pct
    fees_usdc = equity * roundtrip_pct
    risk_after_fees = risk_usdc - fees_usdc

    if risk_after_fees <= 0:
        return None, 0.0, 0.0, risk_usdc, 0.0, roundtrip_pct

    contract_size = CONFIG.get_contract_size(coin)
    size_raw = risk_after_fees / (risk_per_unit * contract_size)
    size = max(1, int(size_raw))

    min_split = max(1, MIN_PARTIAL_SPLIT_SIZE)
    if size < min_split:
        bumped_notional = min_split * contract_size * entry
        bumped_margin = bumped_notional / max(leverage, 1)
        if bumped_margin > equity * 0.98:
            return None, 0.0, 0.0, risk_usdc, 0.0, roundtrip_pct
        # v186: de bump is alleen toegestaan als het ECHTE risico (SL-afstand
        # na fees) binnen risk_usdc blijft. De margin-check alleen was geen
        # risk-check: bij een krappe SL gaf de bump een veel groter verlies
        # dan risk_pct van de equity.
        bumped_risk_after_fees = max(
            0.0, risk_per_unit * min_split * contract_size
            - bumped_notional * roundtrip_pct)
        if bumped_risk_after_fees > risk_usdc:
            return None, 0.0, 0.0, risk_usdc, 0.0, roundtrip_pct
        size = min_split
        risk_after_fees = bumped_risk_after_fees

    notional = size * contract_size * entry
    margin = notional / max(leverage, 1)
    return float(size), notional, margin, risk_usdc, risk_after_fees, roundtrip_pct


def compute_gross_pnl(coin, side, entry, price, size):
    contract_size = CONFIG.get_contract_size(coin)
    if side == "LONG":
        return (price - entry) * size * contract_size
    else:
        return (entry - price) * size * contract_size


def estimate_close_costs(coin, price, size):
    contract_size = CONFIG.get_contract_size(coin)
    notional_exit = price * size * contract_size
    slip = get_slippage(coin)
    return notional_exit * (CONFIG.FEE_RATE + slip)


def estimate_net_unrealized_pnl(coin, side, entry, price, size):
    gross = compute_gross_pnl(coin, side, entry, price, size)
    exit_costs = estimate_close_costs(coin, price, size)
    return gross - exit_costs


def fee_only_net_pnl(coin, side, entry, price, size):
    cs = CONFIG.get_contract_size(coin)
    if side == "LONG":
        gross = (price - entry) * size * cs
    else:
        gross = (entry - price) * size * cs
    fees = (entry * size * cs + price * size * cs) * CONFIG.FEE_RATE
    return gross - fees


def roundtrip_net_and_fees(coin, side, entry, price, size, fee_rate, slippage):
    contract_size = CONFIG.get_contract_size(coin)
    gross = compute_gross_pnl(coin, side, entry, price, size)
    entry_notional = entry * size * contract_size
    exit_notional = price * size * contract_size
    fees = (entry_notional + exit_notional) * (fee_rate + slippage)
    return gross - fees, fees


def projected_net_after_fees(position, price, fee_rate=None, slippage=None):
    if fee_rate is None:
        fee_rate = CONFIG.FEE_RATE
    if slippage is None:
        slippage = get_slippage(position.coin)
    net, _ = roundtrip_net_and_fees(
        position.coin, position.side, position.entry_price, price,
        position.size, fee_rate, slippage)
    return net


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
# INDICATORS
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


class SMCLiteZone:
    """Python-port van FluidTrades - SMC Lite van Pmgjiv (MPL 2.0)."""

    def __init__(self, side, top, bottom, poi, bar_from_end, created_idx,
                 pivot_idx, confirm_idx=None, volume=0.0, violated=False):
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
        self.confirm_idx = int(confirm_idx if confirm_idx is not None else created_idx)
        self.violated = bool(violated)
        self.fresh = not self.violated


_SMC_DIAG: Dict[str, Dict[str, Any]] = {}


def smc_lite_zones_compute(df, swing_len=None, hist_keep=None, box_width=None,
                           atr_len=None, overlap_mult=None, coin=None):
    """Bereken actieve Supply/Demand-zones volgens het SMC Lite-principe."""
    swing_len = max(1, int(swing_len if swing_len is not None else SMC_SWING_LEN))
    hist_keep = max(5, int(hist_keep if hist_keep is not None else SMC_HIST_KEEP))
    box_width = max(1.0, min(10.0, float(box_width if box_width is not None else SMC_BOX_WIDTH)))
    atr_len = max(5, int(atr_len if atr_len is not None else SMC_ATR_LEN))
    overlap_mult = max(0.0, float(overlap_mult if overlap_mult is not None else SMC_OVERLAP_ATR_MULT))

    high = df["high"].astype(float).values
    low = df["low"].astype(float).values
    close = df["close"].astype(float).values
    volume = (df["volume"].astype(float).values
              if "volume" in df.columns else np.ones(len(close)))
    n = len(close)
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
    if n < 3:
        diag["error"] = f"te weinig data ({n} bars)"
        _SMC_DIAG[str(coin or "?").upper()] = diag
        return []

    atr = atr_wilder(df["high"], df["low"], df["close"], atr_len).values
    pivots = []
    for p in range(swing_len, n - swing_len):
        confirm = p + swing_len
        if confirm < atr_len:
            continue
        high_window = high[p - swing_len:p + swing_len + 1]
        low_window = low[p - swing_len:p + swing_len + 1]
        if not np.isfinite(high_window).all() or not np.isfinite(low_window).all():
            continue
        if high[p] >= high_window.max():
            pivots.append((confirm, p, 1, float(high[p])))
        elif low[p] <= low_window.min():
            pivots.append((confirm, p, -1, float(low[p])))
    diag["pivots"] = len(pivots)

    supply: List[Dict[str, Any]] = []
    demand: List[Dict[str, Any]] = []

    def _kill_pass(zones, upto_bar):
        killed = 0
        for zone in zones:
            if not zone["on"]:
                continue
            start = max(zone["confirm"], zone["checked"] + 1)
            if start > upto_bar:
                continue
            segment = close[start:upto_bar + 1]
            if len(segment) == 0:
                continue
            if zone["side"] == "bear":
                hits = np.nonzero(segment >= zone["top"])[0]
            else:
                hits = np.nonzero(segment <= zone["bottom"])[0]
            if len(hits) > 0:
                zone["on"] = False
                zone["died_bar"] = start + int(hits[0])
                killed += 1
            else:
                zone["checked"] = upto_bar
        return killed

    def _cap_active(zones):
        active = [zone for zone in zones if zone["on"]]
        if len(active) >= hist_keep:
            oldest = active[0]
            oldest["on"] = False
            zones.remove(oldest)

    for confirm, p, pivot_type, pivot_price in pivots:
        diag["bos_killed"] += _kill_pass(supply, confirm - 1)
        diag["bos_killed"] += _kill_pass(demand, confirm - 1)
        atr_now = float(atr[confirm])
        if not np.isfinite(atr_now) or atr_now <= 0.0:
            continue
        atr_buffer = atr_now * box_width / 10.0
        atr_threshold = atr_now * overlap_mult

        if pivot_type == 1:
            top = pivot_price
            bottom = top - atr_buffer
            poi = (top + bottom) / 2.0
            if any(abs(poi - zone["poi"]) <= atr_threshold
                   for zone in supply if zone["on"]):
                diag["rejected_overlap"] += 1
                continue
            _cap_active(supply)
            supply.append({
                "side": "bear", "top": top, "bottom": bottom, "poi": poi,
                "confirm": confirm, "on": True, "checked": confirm - 1,
                "died_bar": None,
            })
            diag["zones_raw"] += 1
        else:
            bottom = pivot_price
            top = bottom + atr_buffer
            poi = (top + bottom) / 2.0
            if any(abs(poi - zone["poi"]) <= atr_threshold
                   for zone in demand if zone["on"]):
                diag["rejected_overlap"] += 1
                continue
            _cap_active(demand)
            demand.append({
                "side": "bull", "top": top, "bottom": bottom, "poi": poi,
                "confirm": confirm, "on": True, "checked": confirm - 1,
                "died_bar": None,
            })
            diag["zones_raw"] += 1

    diag["bos_killed"] += _kill_pass(supply, n - 1)
    diag["bos_killed"] += _kill_pass(demand, n - 1)
    active = [zone for zone in supply + demand if zone["on"]]
    zones = []
    for zone in active:
        p = zone["confirm"] - swing_len
        zones.append(SMCLiteZone(
            side=zone["side"], top=zone["top"], bottom=zone["bottom"],
            poi=zone["poi"], bar_from_end=int(n - 1 - p),
            created_idx=int(p), pivot_idx=int(p), confirm_idx=int(zone["confirm"]),
            volume=float(volume[p]) if np.isfinite(volume[p]) else 0.0,
            violated=False))
    zones.sort(key=lambda zone: zone.bar_from_end)
    diag["alive"] = len(zones)
    diag["kept_after_cap"] = len(zones)
    _SMC_DIAG[str(coin or "?").upper()] = diag
    if not zones:
        if diag["pivots"] == 0:
            reason = "geen bevestigde pivots"
        elif diag["rejected_overlap"] > 0 and diag["bos_killed"] == 0:
            reason = f"overlap-filter ({diag['rejected_overlap']} rejects)"
        elif diag["bos_killed"] > 0:
            reason = f"{diag['bos_killed']} zones door BOS gesloten"
        else:
            reason = "geen actieve zones"
        log.info(f"[{coin or '?'}] SMC-diagnose: {reason}")
    return zones


def smc_zone_distance(zone, price):
    if price < zone.bottom:
        return float(zone.bottom - price)
    if price > zone.top:
        return float(price - zone.top)
    return 0.0


def nearest_smc_zone(zones, side, price, max_distance=None):
    best = None
    best_distance = float("inf")
    buffer = max(0.0, float(max_distance)) if max_distance is not None else None
    for zone in zones or []:
        if zone is None or zone.violated or zone.side != side:
            continue
        if buffer is None:
            if side == "bear" and zone.top < price:
                continue
            if side == "bull" and zone.bottom > price:
                continue
        else:
            if side == "bear" and zone.top < price - buffer:
                continue
            if side == "bull" and zone.bottom > price + buffer:
                continue
        distance = smc_zone_distance(zone, price)
        if buffer is not None and distance > buffer:
            continue
        if distance < best_distance:
            best = zone
            best_distance = distance
    return best


# =====================================================================
# v206: ZONE-SL BEREKENING
# SHORT entry -> SL boven dichtstbijzijnde supplyzone + buffer ticks
# LONG  entry -> SL onder dichtstbijzijnde demandzone  - buffer ticks
# Bij nieuwe zones wordt de SL dwingend aangepast.
# =====================================================================

def compute_zone_sl(coin, direction, price, zones, tick_size=None, zone=None):
    """Bereken zone-gebaseerde SL.

    SHORT: SL = dichtstbijzijnde supplyzone.top + buffer_ticks * tick_size
    LONG : SL = dichtstbijzijnde demandzone.bottom - buffer_ticks * tick_size

    Retourneert (sl_price, zone, sl_source) of (None, None, None) als
    er geen passende zone is.
    """
    if not CONFIG.ZONE_SL_ENABLED:
        return None, None, None
    if tick_size is None:
        tick_size = CONFIG.get_tick_size(coin)
    if tick_size <= 0:
        tick_size = 0.0001  # fallback
    buffer_abs = CONFIG.ZONE_SL_BUFFER_TICKS * tick_size

    required_side = "bear" if direction == "SHORT" else "bull"
    if zone is not None and zone.side != required_side:
        zone = None
    if zone is None:
        zone = nearest_smc_zone(zones, required_side, price)
    if zone is None:
        return None, None, None
    if direction == "SHORT":
        sl = zone.top + buffer_abs
        src = f"ZONE_SUPPLY_{CONFIG.ZONE_SL_BUFFER_TICKS}t"
    else:
        sl = zone.bottom - buffer_abs
        src = f"ZONE_DEMAND_{CONFIG.ZONE_SL_BUFFER_TICKS}t"

    sl = quantize_price(coin, sl)
    # Guard: SL moet aan de beschermende kant van de prijs blijven
    if direction == "SHORT" and sl <= price:
        sl = price + tick_size
    if direction == "LONG" and sl >= price:
        sl = price - tick_size
    if sl <= 0:
        return None, None, None
    return sl, zone, src


def tp_levels_from_reward(coin, direction, entry, reward):
    if entry <= 0 or reward <= 0:
        return None
    levels = []
    for fraction in CONFIG.TP_TARGET_PCT:
        raw = entry + (reward * fraction if direction == "LONG" else -reward * fraction)
        levels.append(quantize_price(coin, raw))
    if direction == "LONG":
        if not (entry < levels[0] < levels[1] < levels[2]):
            return None
    else:
        if not (entry > levels[0] > levels[1] > levels[2]):
            return None
    return levels


def compute_rr_tp_levels(coin, direction, entry, sl):
    if entry <= 0 or sl <= 0:
        return None
    risk = abs(entry - sl)
    if risk <= 0:
        return None
    return tp_levels_from_reward(coin, direction, entry, risk * CONFIG.RR_TARGET)


def find_wt_exit_zone(position, entry, price, zones, atr, proximity_atr=None):
    if position is None or not entry.get("ok"):
        return None
    if position.side == "LONG" and entry.get("wt_bear"):
        side = "bear"
    elif position.side == "SHORT" and entry.get("wt_bull"):
        side = "bull"
    else:
        return None
    if proximity_atr is None:
        proximity_atr = getattr(CONFIG, "SMC_ZONE_PROXIMITY_ATR", 1.0)
    buffer = max(0.0, float(proximity_atr)) * max(0.0, safe_float(atr))
    return nearest_smc_zone(zones, side, price, buffer)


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


# =====================================================================
# ANALYSE ENTRY (1H) - WAVETREND + SMC LITE
# =====================================================================
# BLAUW (wt1 > wt2) -> LONG | PAARS (wt1 < wt2) -> SHORT.
# Entries vereisen een WaveTrend-kruising nabij de bijbehorende
# actieve SMC-entryzone. De bestaande WT-zone-exit blijft behouden.
# SL: ATR_SL_MULT x ATR vanaf de entry + BE-SL + trailing stop.
# =====================================================================


# =====================================================================
# CACHE voor de WaveTrend-berekeningen per (coin, bar).
# De cachesleutel bevat de laatste bar-timestamp + aantal rijen, dus de
# cache vervalt automatisch zodra er een nieuwe 1H-bar verschijnt.
# =====================================================================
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
    wt1, wt2, wt_ob, wt_os = wavetrend_compute(df)
    zones = smc_lite_zones_compute(
        df, swing_len=CONFIG.SMC_SWING_LEN, hist_keep=CONFIG.SMC_HIST_KEEP,
        box_width=CONFIG.SMC_BOX_WIDTH, atr_len=CONFIG.SMC_ATR_LEN,
        overlap_mult=CONFIG.SMC_OVERLAP_ATR_MULT, coin=coin)
    res = (wt1, wt2, wt_ob, wt_os, zones)
    if len(_ANALYSIS_IND_CACHE) >= _ANALYSIS_IND_CACHE_MAX:
        try:
            _ANALYSIS_IND_CACHE.pop(next(iter(_ANALYSIS_IND_CACHE)))
        except Exception:
            _ANALYSIS_IND_CACHE.clear()
    _ANALYSIS_IND_CACHE[key] = res
    return res


def analyse_entry_1h(df, coin=None, df_4h=None):
    """Alleen WT-kruisingen nabij de bijbehorende SMC-entryzone."""
    if df is None or len(df) < 60:
        return {"ok": False}

    coin = (coin or "ETH").upper()
    try:
        # evaluatie op de laatste GESLOTEN bar (iloc[-2])
        closed_shift = 1 if CONFIG.ENTRY_SIGNAL_CLOSED_BAR else 0
        eval_bar = 1 + closed_shift   # 1 = laatste bar, 2 = laatste gesloten bar
        price = float(df["close"].iloc[-eval_bar])

        wt1, wt2, wt_ob, wt_os, zones = _cached_core_indicators(coin, df)

        wt1_now = safe_float(wt1.iloc[-eval_bar])
        wt2_now = safe_float(wt2.iloc[-eval_bar])
        if not (math.isfinite(wt1_now) and math.isfinite(wt2_now)):
            return {"ok": False}

        # WaveTrend-kleur: BLAUW (bullish) als wt1 > wt2,
        # PAARS (bearish) als wt1 < wt2.
        wt_bull = bool(wt1_now > wt2_now)
        wt_bear = bool(wt1_now < wt2_now)

        # omkering op de evaluatiebar (kruising wt1/wt2 t.o.v. de bar ervoor)
        x1_prev = safe_float(wt1.iloc[-eval_bar - 1])
        x2_prev = safe_float(wt2.iloc[-eval_bar - 1])
        wt_bull_reversal_now = bool(wt_bull and x1_prev <= x2_prev)
        wt_bear_reversal_now = bool(wt_bear and x1_prev >= x2_prev)

        # ATR-SL (initieel): ATR_SL_MULT x ATR vanaf de entry-prijs
        atr_now = safe_float(atr_wilder(df["high"], df["low"], df["close"],
                                        CONFIG.ATR_LEN).iloc[-eval_bar])
        atr_sl_dist = CONFIG.ATR_SL_MULT * atr_now if atr_now > 0 else 0.0
        long_atr_sl = (price - atr_sl_dist) if atr_sl_dist > 0 else None
        short_atr_sl = (price + atr_sl_dist) if atr_sl_dist > 0 else None

        sig_ts = str(df.index[-eval_bar])
        zone_buffer = max(0.0, CONFIG.SMC_ZONE_PROXIMITY_ATR) * atr_now
        entry_long_zone = nearest_smc_zone(zones, "bull", price, zone_buffer)
        entry_short_zone = nearest_smc_zone(zones, "bear", price, zone_buffer)
        if entry_long_zone is not None and entry_long_zone.bottom > price:
            entry_long_zone = None
        if entry_short_zone is not None and entry_short_zone.top < price:
            entry_short_zone = None
        opposite_supply = nearest_smc_zone(zones, "bear", price, zone_buffer)
        opposite_demand = nearest_smc_zone(zones, "bull", price, zone_buffer)
        long_signal = bool(wt_bull_reversal_now and entry_long_zone is not None)
        short_signal = bool(wt_bear_reversal_now and entry_short_zone is not None)

        return {
            "ok": True,
            "coin": coin,
            "price": price,
            "atr": atr_now,
            # WaveTrend-oscillator (10/21)
            "wt1_now": wt1_now,
            "wt2_now": wt2_now,
            "wt1_series": wt1,
            "wt2_series": wt2,
            "wt_overbought_series": wt_ob,
            "wt_oversold_series": wt_os,
            "wt_bull": wt_bull,
            "wt_bear": wt_bear,
            "wt_bull_reversal_now": wt_bull_reversal_now,
            "wt_bear_reversal_now": wt_bear_reversal_now,
            "long_entry": long_signal,
            "short_entry": short_signal,
            "long_entry_bar_from_end": eval_bar if long_signal else None,
            "short_entry_bar_from_end": eval_bar if short_signal else None,
            "wt_sig_ts_long": sig_ts if long_signal else None,
            "wt_sig_ts_short": sig_ts if short_signal else None,
            # ATR-SL niveau's (dashboard/charts)
            "long_atr_sl": long_atr_sl,
            "short_atr_sl": short_atr_sl,
            "atr_sl_dist": atr_sl_dist,
            "sl_source": f"ATR_{CONFIG.ATR_SL_MULT:g}x{CONFIG.ATR_LEN}",
            "zones_all": zones,
            "zones_count": len(zones),
            "zones_count_all": len(zones),
            "smc_diag": dict(_SMC_DIAG.get(coin, {})),
            "entry_long_zone": entry_long_zone,
            "entry_short_zone": entry_short_zone,
            "opposite_supply": opposite_supply,
            "opposite_demand": opposite_demand,
            "near_supply_zone": opposite_supply is not None,
            "near_demand_zone": opposite_demand is not None,
            "high_series": df["high"],
            "low_series": df["low"],
        }
    except Exception as e:
        log.error(f"analyse_entry_1h fout: {e}")
        return {"ok": False}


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
                "version": "v207-rr-oco",
                "paper_balance": bot.paper_balance,
                "live_balance": bot.live_balance,
                "mode": bot.mode,
                "auto_trade": bot.auto_trade,
                "day_start_equity": bot.day_start_equity,
                "day_start_date": bot.day_start_date.isoformat() if bot.day_start_date else None,
                "realized_today": bot.realized_today,
                "halted_for_day": bot.halted_for_day,
                "leverage_per_coin": dict(CONFIG.LEVERAGE_PER_COIN),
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
    tp1_price: float = 0.0
    tp2_price: float = 0.0
    tp3_price: float = 0.0
    initial_sl_price: float = 0.0
    entry_zone_kind: str = ""
    entry_zone_top: float = 0.0
    entry_zone_bottom: float = 0.0
    zone_sl_last_top: float = 0.0
    zone_sl_last_bottom: float = 0.0
    zone_sl_last_kind: str = ""
    current_price: float = 0.0
    unrealized_pnl: float = 0.0
    tp_source: str = ""
    flip_start_level: float = 0.0
    reserved_usdc: float = 0.0
    leverage: int = 1
    margin_mode: str = "isolated"
    liq_price: float = 0.0
    margin_used_usdc: float = 0.0
    okx_order_id: str = ""
    okx_clord_id: str = ""
    okx_algo_id: str = ""
    okx_algo_clord_id: str = ""
    okx_last_fill_px: float = 0.0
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
    supertrend_line_at_entry: float = 0.0
    fictive_sl_at_entry: float = 0.0
    entry_ref_at_setup: float = 0.0
    signal_bar_offset: int = 0
    tp_dist_pct_at_entry: float = 0.0
    initial_size: float = 0.0
    tp1_done: bool = False
    tp2_done: bool = False
    tp3_done: bool = False
    partial_pnl_usdc: float = 0.0
    partial_count: int = 0
    be_sl_applied: bool = False             # v196: BE-SL actief (los van TP1)
    be_sl_price: float = 0.0                # v178: break-even-SL-niveau
    be_sl_attempts: int = 0                 # v178: amend-pogingen (LIVE)
    be_sl_pending: bool = False             # v178: wacht op OKX-amend
    be_sl_waiting: bool = False             # v180: wacht tot prijs voorbij vloer zit
    be_sl_wait_reason: str = ""             # v180: reden waarom de BE-SL wacht
    tp_capped: bool = False                 # v174
    tp_cap_reason: str = ""                 # v174
    is_range_at_entry: bool = False         # v202: range-regime bij entry
    effective_tp_level_2: float = 0.0       # v202: effektief TP2 level (range-aanpassing)
    trailing_active: bool = False           # v179: trailing stop actief
    trailing_peak_price: float = 0.0        # v179: beste prijs sinds activatie
    trailing_sl_price: float = 0.0          # v179: laatst gezette trailing-SL
    atr_at_entry: float = 0.0               # v189: 1H-ATR bij entry (trailing-afstand)

    def update_pnl(self, price):
        self.current_price = price
        contract_size = CONFIG.get_contract_size(self.coin)
        if self.side == "LONG":
            self.unrealized_pnl = (price - self.entry_price) * self.size * contract_size
        else:
            self.unrealized_pnl = (self.entry_price - price) * self.size * contract_size
        try:
            exit_costs = estimate_close_costs(self.coin, price, self.size)
            self.net_unrealized_pnl = self.unrealized_pnl - exit_costs
        except Exception:
            self.net_unrealized_pnl = self.unrealized_pnl


def ensure_position_tp_levels(p):
    if getattr(p, "tp3_price", 0.0) <= 0:
        p.tp3_price = float(getattr(p, "tp_price", 0.0) or 0.0)
    if getattr(p, "tp_price", 0.0) <= 0:
        p.tp_price = float(getattr(p, "tp3_price", 0.0) or 0.0)
    if getattr(p, "initial_sl_price", 0.0) <= 0:
        p.initial_sl_price = float(getattr(p, "sl_price", 0.0) or 0.0)
    if p.tp3_price > 0 and (p.tp1_price <= 0 or p.tp2_price <= 0):
        levels = tp_levels_from_reward(
            p.coin, p.side, p.entry_price, abs(p.tp3_price - p.entry_price))
        if levels:
            if p.tp1_price <= 0:
                p.tp1_price = levels[0]
            if p.tp2_price <= 0:
                p.tp2_price = levels[1]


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
    leverage: int = 1
    margin_mode: str = "isolated"
    risk_usdc_at_entry: float = 0.0
    risk_pct_at_entry: float = 0.0
    sl_distance_pct_at_entry: float = 0.0
    slippage_assumption_pct: float = 0.0
    entry_slippage_actual_pct: float = 0.0
    exit_slippage_actual_pct: float = 0.0
    total_slippage_actual_pct: float = 0.0
    slippage_ratio: float = 0.0
    fees_estimated_usdc: float = 0.0
    entry_reason: str = ""
    flip_age_at_entry: int = -1
    net_unrealized_at_exit: float = 0.0
    reduce_only_close: bool = False
    partial_take: bool = False
    fictive_sl_at_entry: float = 0.0
    entry_ref_at_setup: float = 0.0
    signal_bar_offset: int = 0
    tp_capped: bool = False                 # v174


# =====================================================================
# OKX TICKER
# =====================================================================
class OKXTicker:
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
        self._url_in_use = ""
        self._url_idx = 0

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

    def is_connected(self) -> bool:
        return self._connected

    def get_ws_info(self) -> Dict[str, Any]:
        return {
            "connected": self._connected,
            "url": self._url_in_use,
            "last_error": self._last_error,
            "last_msg_age_sec": (time.time() - self._last_msg_time)
                                 if self._last_msg_time > 0 else -1,
            "symbols_seen": len(self.prices),
        }

    def _current_url(self) -> str:
        if self._url_idx == 0:
            return CONFIG.WS_PUBLIC_URL
        return CONFIG.WS_PUBLIC_URL_FALLBACK

    def _run(self):
        while not self._stop:
            url = self._current_url()
            self._url_in_use = url
            try:
                self._ws = WebSocketApp(
                    url,
                    on_open=self._on_open,
                    on_message=self._on_message,
                    on_error=self._on_error,
                    on_close=self._on_close,
                )
                self._ws.run_forever(
                    ping_interval=20,
                    ping_timeout=10,
                    skip_utf8_validation=True,
                )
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

            # v176: exponentiele backoff met jitter ipv vaste delay
            self._ws_fail_run = getattr(self, "_ws_fail_run", 0) + 1
            delay = min(300.0, float(CONFIG.WS_RECONNECT_DELAY)
                        * (2.0 ** min(self._ws_fail_run - 1, 6)))
            delay *= (1.0 + _random_mod.random() * 0.25)
            log.info(f"WS herverbind probeer {self._ws_fail_run} over {delay:.0f}s "
                     f"(vorige fout: {self._last_error or 'verbinding gesloten'})")
            time.sleep(delay)

    def _on_open(self, ws):
        self._ws_fail_run = 0
        self._connected = True
        self._last_error = ""
        self._last_msg_time = time.time()
        args = [{"channel": "tickers", "instId": s} for s in self.symbols]
        sub = {"op": "subscribe", "args": args}
        try:
            ws.send(json.dumps(sub))
            log.info(f"WS verbonden ({self._url_in_use}) - "
                     f"{len(self.symbols)} X-Perps tickers: {self.symbols}")
        except Exception as e:
            self._last_error = f"subscribe fail: {e}"

    def _on_message(self, ws, message):
        try:
            self._last_msg_time = time.time()
            data = json.loads(message)
            evt = data.get("event")
            if evt == "error":
                self._last_error = f"WS event=error: {data.get('msg', '')}"
                return
            if evt == "subscribe":
                return
            arg = data.get("arg", {}) or {}
            if arg.get("channel") != "tickers":
                return
            for item in data.get("data", []) or []:
                inst = item.get("instId")
                price = item.get("last")
                if inst and price is not None:
                    try:
                        with self.lock:
                            self.prices[inst] = float(price)
                    except Exception:
                        pass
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
# OKX EXCHANGE (REST v5)  — identiek aan v173
# =====================================================================
# =====================================================================
# v176 FIX 2: CIRCUIT BREAKER + EXPONENTIELE BACKOFF
#   - Na een totale REST-fout (alle bases) stopt de client tijdelijk
#     met spam-callen: NET_BACKOFF_BASE * 2^streak (max NET_BACKOFF_MAX)
#     plus 0..25% jitter. Gedurende de backoff faalt _private direct
#     (fast-fail) zonder de exchange te raken en zonder logspam.
# =====================================================================
NET_BACKOFF_BASE_SEC = float(_os_mod.getenv("NET_BACKOFF_BASE_SEC", "2.0"))
NET_BACKOFF_MAX_SEC = float(_os_mod.getenv("NET_BACKOFF_MAX_SEC", "300.0"))

# =====================================================================
# v198 FIX 3: REQUEST-RETRY + LANGERE TIMEOUTS + VERSE SESSION
#   - _send_with_retry voert NET_REQUEST_ATTEMPTS pogingen uit met backoff.
#   - Bij connectiefouten (RemoteDisconnected / stale keep-alive) wordt
#     een verse requests.Session geopend zodat de kapotte connectie niet
#     opnieuw wordt hergebruikt.
# =====================================================================
NET_REQUEST_ATTEMPTS = max(1, int(_os_mod.getenv("NET_REQUEST_ATTEMPTS", "3")))
NET_TIMEOUT_CONNECT_SEC = float(_os_mod.getenv("NET_TIMEOUT_CONNECT_SEC", "10"))
NET_TIMEOUT_READ_SEC = float(_os_mod.getenv("NET_TIMEOUT_READ_SEC", "30"))
NET_RETRY_BACKOFF_SEC = float(_os_mod.getenv("NET_RETRY_BACKOFF_SEC", "1.0"))
# v198: balans-fetch retryt apart (voorkomt '$0.00 equity' bij een hik)
BALANCE_FETCH_ATTEMPTS = max(1, int(_os_mod.getenv("BALANCE_FETCH_ATTEMPTS", "3")))


class OKXExchange:
    def __init__(self, api_key, api_secret, passphrase):
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self.base = CONFIG.OKX_REST
        self.base_fallback = CONFIG.OKX_REST_FALLBACK
        self._lock = threading.RLock()
        self._session = self._new_session()
        self._last_balance_error = ""
        self._last_order_error = ""
        self._xperp_instruments: Dict[str, str] = {}
        self._active_base = self.base
        self._base_lock = threading.RLock()
        self._contract_sizes: Dict[str, float] = {}
        # v176: circuit breaker / backoff state
        self._cb_lock = threading.RLock()
        self._cb_until = 0.0
        self._fail_streak = 0
        self._net_dedup = NetworkLogDedup()

    @property
    def apiKey(self):
        return self.api_key

    def _get_base(self) -> str:
        with self._base_lock:
            return self._active_base

    def _set_active_base(self, base: str):
        with self._base_lock:
            if self._active_base != base:
                log.info(f"OKX REST base gewisseld: {self._active_base} -> {base}")
            self._active_base = base

    def _new_session(self):
        s = requests.Session()
        s.headers.update({
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        return s

    def _reset_session(self):
        """v198: verse HTTP-session. Gooit stale keep-alive-connecties weg
        die RemoteDisconnected veroorzaken in plaats van ze opnieuw te
        hergebruiken."""
        with self._lock:
            old = self._session
            self._session = self._new_session()
        try:
            old.close()
        except Exception:
            pass

    def _send_with_retry(self, method, url, headers=None, body_str=None,
                         params=None):
        """v198: REST-request met retry met backoff + langere timeouts.

        Bij connectiefouten (o.a. RemoteDisconnected, stale keep-alive)
        wordt de session ververst en opnieuw geprobeerd. Gooit de laatste
        exception als alle pogingen mislukken."""
        last = None
        for attempt in range(NET_REQUEST_ATTEMPTS):
            try:
                with self._lock:
                    timeout = (NET_TIMEOUT_CONNECT_SEC, NET_TIMEOUT_READ_SEC)
                    if method == "GET":
                        return self._session.get(
                            url, headers=headers, params=params,
                            timeout=timeout)
                    return self._session.post(
                        url, headers=headers, data=body_str,
                        timeout=timeout)
            except (requests.exceptions.ConnectionError,
                    requests.exceptions.Timeout) as e:
                last = e
                self._reset_session()
                if attempt + 1 < NET_REQUEST_ATTEMPTS:
                    delay = NET_RETRY_BACKOFF_SEC * (2.0 ** attempt)
                    delay *= (1.0 + _random_mod.random() * 0.25)
                    time.sleep(delay)
        if last is not None:
            raise last
        raise requests.exceptions.ConnectionError(
            f"{method} {url} mislukt zonder response")

    def _public_get(self, path, params=None):
        # v184: public calls krijgen dezelfde base-failover als private calls,
        # zodat OHLCV/instrument-fetches niet hangen aan de actieve base.
        bases_to_try = [self._get_base()]
        alt = self.base_fallback if self._get_base() == self.base else self.base
        if alt and alt not in bases_to_try:
            bases_to_try.append(alt)
        for base in bases_to_try:
            try:
                r = self._send_with_retry("GET", base + path,
                                          params=params or {})
                if r.status_code != 200:
                    continue
                j = r.json()
                if j is not None:
                    self._set_active_base(base)
                return j
            except Exception:
                continue
        return None

    def _tf_okx(self, interval):
        m = {
            "1": "1m", "5": "5m", "15": "15m", "30": "30m",
            "60": "1H", "240": "4H", "720": "12H", "1440": "1D",
            "1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m",
            "1H": "1H", "4H": "4H", "12H": "12H", "1D": "1D",
        }
        return m.get(str(interval), "1H")

    def fetch_ohlcv(self, instId, interval, limit=300):
        bar = self._tf_okx(interval)
        data = self._public_get("/api/v5/market/candles",
                                {"instId": instId, "bar": bar, "limit": min(limit, 300)})
        if not data or data.get("code") != "0":
            return []
        rows = data.get("data", []) or []
        out = []
        for row in rows:
            if len(row) < 6:
                continue
            try:
                out.append([
                    int(row[0]),
                    float(row[1]), float(row[2]), float(row[3]),
                    float(row[4]), float(row[5]),
                ])
            except Exception:
                continue
        out.sort(key=lambda r: r[0])
        return out[-limit:]

    def fetch_ticker_price(self, instId):
        data = self._public_get("/api/v5/market/ticker", {"instId": instId})
        if not data or data.get("code") != "0":
            return None
        rows = data.get("data", []) or []
        if not rows:
            return None
        try:
            return float(rows[0].get("last"))
        except Exception:
            return None

    def discover_xperp_instruments(self) -> Dict[str, str]:
        data = self._public_get("/api/v5/public/instruments",
                                {"instType": "FUTURES"})
        if not data or data.get("code") != "0":
            log.error("Kon X-Perps instrumenten niet ophalen")
            return {}

        result = {}
        rows = data.get("data", []) or []
        for inst in rows:
            rule_type = str(inst.get("ruleType", "")).lower()
            if rule_type != "xperp":
                continue

            inst_id = inst.get("instId", "")
            parts = inst_id.split("-")
            if len(parts) >= 1:
                coin = parts[0].upper()
                if coin in CONFIG.BASE_COINS:
                    ct_val = inst.get("ctVal")
                    if ct_val:
                        try:
                            self._contract_sizes[coin] = float(ct_val)
                            CONFIG.set_dynamic_contract_size(coin, float(ct_val))
                            log.info(f"Contract size {coin}: {ct_val}")
                        except Exception:
                            pass

                    tick_sz = inst.get("tickSz")
                    if tick_sz:
                        try:
                            CONFIG.set_dynamic_tick_size(coin, float(tick_sz))
                            log.info(f"Tick size {coin}: {tick_sz}")
                        except Exception:
                            pass

                    if coin not in result:
                        result[coin] = inst_id
                    else:
                        existing = result[coin]
                        if len(inst_id) > len(existing):
                            result[coin] = inst_id

        self._xperp_instruments = result
        log.info(f"X-Perps instrumenten gevonden: {result}")
        return result

    def get_xperp_instid(self, coin: str) -> Optional[str]:
        if not self._xperp_instruments:
            self.discover_xperp_instruments()
        return self._xperp_instruments.get(coin.upper())

    def _sign_headers(self, method, request_path, body_str):
        now_utc = datetime.now(timezone.utc)
        ts = now_utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now_utc.microsecond // 1000:03d}Z"
        msg = ts + method.upper() + request_path + body_str
        sig = base64.b64encode(
            hmac.new(
                self.api_secret.encode("utf-8"),
                msg.encode("utf-8"),
                hashlib.sha256,
            ).digest()
        ).decode("ascii")
        headers = {
            "OK-ACCESS-KEY": self.api_key,
            "OK-ACCESS-SIGN": sig,
            "OK-ACCESS-TIMESTAMP": ts,
            "OK-ACCESS-PASSPHRASE": self.passphrase,
            "Content-Type": "application/json",
        }
        if CONFIG.SIMULATED == "1":
            headers["x-simulated-trading"] = "1"
        return headers

    def _private(self, method, path, params=None, body=None, tag="generic"):
        if not self.api_key or not self.api_secret or not self.passphrase:
            msg = "geen API keys"
            self._last_balance_error = msg
            self._last_order_error = msg
            return None

        body_str = ""
        if body is not None:
            body_str = json.dumps(body, separators=(",", ":"))

        request_path = path
        if method == "GET" and params:
            qs = urlencode(params)
            request_path = f"{path}?{qs}"

        # v176: fast-fail tijdens backoff-venster (geen call, geen logspam)
        now = time.time()
        with self._cb_lock:
            if now < self._cb_until:
                return None

        bases_to_try = [self._get_base()]
        alt = self.base_fallback if self._get_base() == self.base else self.base
        if alt and alt not in bases_to_try:
            bases_to_try.append(alt)

        last_detail = ""
        for base in bases_to_try:
            try:
                headers = self._sign_headers(method, request_path, body_str)
                url = base + request_path
                r = self._send_with_retry(method, url, headers=headers,
                                          body_str=body_str)
                text = r.text or ""
                if r.status_code != 200:
                    detail = f"HTTP {r.status_code} @ {base} - {text[:400]}"
                    last_detail = detail
                    continue
                try:
                    j = r.json()
                except Exception:
                    last_detail = f"geen JSON @ {base} - {text[:400]}"
                    continue
                if isinstance(j, dict) and j.get("code") not in (None, "0"):
                    detail = f"code={j.get('code')} msg={j.get('msg')} data={j.get('data')}"
                    if tag == "balance":
                        self._last_balance_error = detail
                    else:
                        self._last_order_error = detail
                    log.error(f"[private:{tag}] {path} -> {detail}")
                    if j.get("code") in ("50109", "50110", "50111", "50112"):
                        last_detail = detail
                        continue
                    return j
                else:
                    if tag == "balance":
                        self._last_balance_error = ""
                    else:
                        self._last_order_error = ""
                    self._set_active_base(base)
                    # v176: herstel -> circuit breaker reset + recovery-log
                    with self._cb_lock:
                        had_outage = self._fail_streak > 0
                        self._fail_streak = 0
                        self._cb_until = 0.0
                    if had_outage:
                        self._net_dedup.recovered(
                            f"private:{path}",
                            f"[private:{tag}] {path} -> connectiviteit hersteld @ {base}")
                    return j
            except Exception as e:
                self._net_dedup.error(
                    f"private:{path}:{type(e).__name__}",
                    f"[private:{tag}] {path} -> netwerkfout: {type(e).__name__} @ {base}")
                last_detail = f"{type(e).__name__} @ {base}: {e}"
                continue

        self._last_balance_error = last_detail or "onbekende fout"
        self._last_order_error = last_detail or "onbekende fout"

        # v176: exponentiele backoff met jitter in plaats van direct-opnieuw spam
        with self._cb_lock:
            self._fail_streak += 1
            streak = self._fail_streak
            delay = min(NET_BACKOFF_MAX_SEC,
                        NET_BACKOFF_BASE_SEC * (2.0 ** min(streak - 1, 8)))
            delay *= (1.0 + _random_mod.random() * 0.25)
            self._cb_until = time.time() + delay

        self._net_dedup.error(
            f"private:{path}:total",
            f"[private:{tag}] {path} -> ALLE BASES MISLUKT: {last_detail} "
            f"(backoff {delay:.0f}s, streak {streak})")
        return None

    def fetch_balance(self):
        """v198: None = fetch MISLUKT (netwerk/API-fout), zodat de caller
        de laatste-goede equity kan behouden in plaats van '$0.00' te zien.
        {} = lege account (geslaagde call, geen balances)."""
        data = self._private("GET", "/api/v5/account/balance", tag="balance")
        if not data or data.get("code") != "0":
            return None
        result = {}
        rows = data.get("data", []) or []
        if not rows:
            return result
        details = rows[0].get("details", []) or []
        for item in details:
            sym = item.get("ccy")
            try:
                eq = float(item.get("eq", 0) or 0)
            except Exception:
                eq = 0.0
            try:
                avail = float(item.get("availBal", 0) or 0)
            except Exception:
                avail = 0.0
            try:
                frozen = float(item.get("frozenBal", 0) or 0)
            except Exception:
                frozen = 0.0
            if sym:
                result[sym] = {"total": eq, "avail": avail, "frozen": frozen}
        return result

    def fetch_usd_balance_details(self) -> Optional[Dict[str, float]]:
        """v198: None bij een mislukte fetch; retryt BALANCE_FETCH_ATTEMPTS
        keer met backoff zodat een tijdelijke netwerkhik niet direct als
        'equity $0.00' wordt aangezien. Een geslaagde call zonder USDC/USDT/
        USD-saldo geeft wel een echte nul terug."""
        for attempt in range(BALANCE_FETCH_ATTEMPTS):
            bal = self.fetch_balance()
            if bal is not None:
                for ccy in ("USDC", "USDT", "USD"):
                    if ccy in bal:
                        return {
                            "total": float(bal[ccy].get("total", 0.0)),
                            "avail": float(bal[ccy].get("avail", 0.0)),
                            "frozen": float(bal[ccy].get("frozen", 0.0)),
                            "ccy": ccy,
                        }
                return {"total": 0.0, "avail": 0.0, "frozen": 0.0}
            if attempt + 1 < BALANCE_FETCH_ATTEMPTS:
                delay = NET_RETRY_BACKOFF_SEC * (2.0 ** attempt)
                delay *= (1.0 + _random_mod.random() * 0.25)
                time.sleep(delay)
        return None

    def fetch_positions(self, instType="FUTURES") -> Optional[List[Dict]]:
        """v175: geeft None terug bij FALENDE call (timeout/netwerk),
        zodat een mislukte fetch NOOIT gelijk staat aan 'geen posities'."""
        data = self._private("GET", "/api/v5/account/positions",
                              params={"instType": instType}, tag="positions")
        if not isinstance(data, dict):
            return None
        if data.get("code") != "0":
            return None
        return data.get("data", []) or []

    def close_position_market(self, instId, posSide="net", mgnMode="isolated"):
        body = {
            "instId": instId,
            "mgnMode": mgnMode,
            "posSide": posSide,
            "autoCxl": True,
        }
        resp = self._private("POST", "/api/v5/trade/close-position", body=body, tag="close")
        if resp is None:
            return {"ok": False, "error": self._last_order_error or "no_response"}
        if resp.get("code") != "0":
            return {"ok": False, "error": resp}
        return {"ok": True, "result": resp}

    def set_leverage(self, instId, lever, mgnMode="isolated", posSide="net"):
        body = {
            "instId": instId,
            "lever": str(int(lever)),
            "mgnMode": mgnMode,
            "posSide": posSide,
        }
        resp = self._private("POST", "/api/v5/account/set-leverage", body=body, tag="leverage")
        if resp is None:
            return {"ok": False, "error": self._last_order_error or "no_response"}
        if resp.get("code") != "0":
            return {"ok": False, "error": resp}
        return {"ok": True, "result": resp}

    def create_market_order(self, instId, side, size, tdMode="isolated",
                             posSide=None, lever=None, clOrdId=None,
                             reduce_only=False):
        body = {
            "instId": instId,
            "tdMode": tdMode,
            "side": side,
            "ordType": "market",
            "sz": str(int(size)),
        }
        if lever is not None:
            body["lever"] = str(int(lever))
        if posSide is not None:
            body["posSide"] = posSide
        if clOrdId:
            body["clOrdId"] = clOrdId
        if reduce_only:
            body["reduceOnly"] = "true"

        resp = self._private("POST", "/api/v5/trade/order", body=body, tag="order")
        if resp is None:
            return {"ok": False, "error": self._last_order_error or "no_response"}
        if resp.get("code") != "0":
            return {"ok": False, "error": resp}
        return {"ok": True, "result": resp}

    def fetch_order(self, instId, ordId=None, clOrdId=None) -> Optional[Dict]:
        params = {"instId": instId}
        if ordId:
            params["ordId"] = ordId
        elif clOrdId:
            params["clOrdId"] = clOrdId
        else:
            return None
        data = self._private("GET", "/api/v5/trade/order", params=params, tag="order_info")
        if not data or data.get("code") != "0":
            return None
        rows = data.get("data", []) or []
        return rows[0] if rows else None

    def _oco_ref_price(self, instId, fill_price=None):
        if fill_price is not None and fill_price > 0:
            return float(fill_price)
        return self.fetch_ticker_price(instId)

    def clamp_oco_prices(self, coin, close_side, tp, sl, ref_price,
                         min_gap_pct=0.0015):
        tp = quantize_price(coin, float(tp))
        sl = quantize_price(coin, float(sl))
        gap = max(min_gap_pct, 0.0)
        if ref_price is None or ref_price <= 0:
            return tp, sl, ref_price
        ref = float(ref_price)

        if close_side == "sell":
            tp_min = quantize_price(coin, ref * (1.0 + gap))
            sl_max = quantize_price(coin, ref * (1.0 - gap))
            if tp <= ref:
                tp = tp_min
            if sl >= ref:
                sl = sl_max
        else:
            tp_max = quantize_price(coin, ref * (1.0 - gap))
            sl_min = quantize_price(coin, ref * (1.0 + gap))
            if tp >= ref:
                tp = tp_max
            if sl <= ref:
                sl = sl_min
        return tp, sl, ref

    def _oco_side_ok(self, close_side, last, tp, sl):
        if last is None or last <= 0:
            return True
        if close_side == "sell":
            return sl < last < tp
        return tp < last < sl

    def place_algo_oco(self, instId, side, size, tp_trigger_px, sl_trigger_px,
                       tdMode="isolated", posSide="net", clOrdId=None,
                       fill_price=None):
        coin = str(instId).split("-")[0].upper()
        size_f = float(size)
        if size_f < 1:
            return {"ok": False, "error": "size < 1 contract"}

        ref = self._oco_ref_price(instId, fill_price)
        tp, sl, ref = self.clamp_oco_prices(coin, side, tp_trigger_px,
                                            sl_trigger_px, ref)
        if ref and not self._oco_side_ok(side, ref, tp, sl):
            return {"ok": False,
                    "error": f"OCO-prijzen ongeldig t.o.v. last {ref}: "
                             f"TP={tp} SL={sl} side={side}",
                    "tp_used": tp, "sl_used": sl, "last": ref}

        def _fmt(x):
            return f"{x:.10f}".rstrip("0").rstrip(".")

        body = {
            "instId": instId,
            "tdMode": tdMode,
            "side": side,
            "posSide": posSide,
            "ordType": "oco",
            "sz": f"{size_f:.10g}",
            "tpTriggerPx": _fmt(tp),
            "tpOrdPx": "-1",
            "slTriggerPx": _fmt(sl),
            "slOrdPx": "-1",
            "reduceOnly": "true",
        }
        if clOrdId:
            body["algoClOrdId"] = clOrdId

        resp = self._private("POST", "/api/v5/trade/order-algo", body=body, tag="algo")
        if resp is None:
            return {"ok": False, "error": self._last_order_error or "no_response",
                    "tp_used": tp, "sl_used": sl, "last": ref}
        if resp.get("code") != "0":
            fresh = self.fetch_ticker_price(instId)
            if fresh and fresh != ref:
                tp2, sl2, _ = self.clamp_oco_prices(coin, side, tp, sl, fresh)
                if (tp2, sl2) != (tp, sl) and self._oco_side_ok(side, fresh, tp2, sl2):
                    body["tpTriggerPx"] = _fmt(tp2)
                    body["slTriggerPx"] = _fmt(sl2)
                    resp = self._private("POST", "/api/v5/trade/order-algo",
                                         body=body, tag="algo")
                    if resp and resp.get("code") == "0":
                        return {"ok": True, "result": resp,
                                "tp_used": tp2, "sl_used": sl2, "last": fresh}
            err = resp.get("data") or resp
            return {"ok": False, "error": err, "resp": resp,
                    "tp_used": tp, "sl_used": sl, "last": ref}
        return {"ok": True, "result": resp, "tp_used": tp, "sl_used": sl, "last": ref}

    def place_sl_only_algo(self, instId, side, size, sl_trigger_px,
                           tdMode="isolated", posSide="net", clOrdId=None):
        coin = str(instId).split("-")[0].upper()
        sl = quantize_price(coin, float(sl_trigger_px))
        body = {
            "instId": instId,
            "tdMode": tdMode,
            "side": side,
            "posSide": posSide,
            "ordType": "conditional",
            "sz": f"{float(size):.10g}",
            "reduceOnly": "true",
            "slTriggerPx": f"{sl:.10f}".rstrip("0").rstrip("."),
            "slOrdPx": "-1",
        }
        if clOrdId:
            body["algoClOrdId"] = clOrdId
        resp = self._private("POST", "/api/v5/trade/order-algo", body=body, tag="algo")
        if resp is None:
            return {"ok": False, "error": self._last_order_error or "no_response"}
        if resp.get("code") != "0":
            return {"ok": False, "error": resp.get("data") or resp}
        return {"ok": True, "result": resp}

    def place_oco_protected(self, instId, side, size, tp_trigger_px, sl_trigger_px,
                            tdMode="isolated", posSide="net", clOrdId=None,
                            fill_price=None):
        res = self.place_algo_oco(instId, side, size, tp_trigger_px, sl_trigger_px,
                                  tdMode=tdMode, posSide=posSide,
                                  clOrdId=clOrdId, fill_price=fill_price)
        if res.get("ok"):
            res["mode"] = "oco"
            return res

        sl_used = res.get("sl_used") or sl_trigger_px
        log.warning(f"[oco-protected] OCO geweigerd voor {instId}: "
                    f"{res.get('error')} -> SL-only fallback")
        fb = self.place_sl_only_algo(instId, side, size, sl_used,
                                     tdMode=tdMode, posSide=posSide,
                                     clOrdId=(clOrdId + "s") if clOrdId else None)
        if fb.get("ok"):
            fb["mode"] = "sl_only"
            fb["tp_used"] = res.get("tp_used", tp_trigger_px)
            fb["sl_used"] = sl_used
            fb["oco_error"] = res.get("error")
            return fb
        fb["mode"] = "failed"
        fb["oco_error"] = res.get("error")
        return fb

    def cancel_algo(self, instId, algoId=None, algoClOrdId=None):
        body = {"instId": instId}
        if algoId:
            body["algoId"] = algoId
        elif algoClOrdId:
            body["algoClOrdId"] = algoClOrdId
        else:
            return {"ok": False, "error": "no_algo_id"}
        resp = self._private("POST", "/api/v5/trade/cancel-algos",
                              body=[body], tag="cancel_algo")
        if resp is None:
            return {"ok": False, "error": self._last_order_error or "no_response"}
        if resp.get("code") != "0":
            return {"ok": False, "error": resp}
        return {"ok": True, "result": resp}

    def amend_algo(self, instId, algoId, new_tp=None, new_sl=None, close_side=None):
        if new_tp is None and new_sl is None:
            return {"ok": False, "error": "nothing_to_amend"}

        coin = str(instId).split("-")[0].upper()
        if new_tp:
            new_tp = quantize_price(coin, float(new_tp))
        if new_sl:
            new_sl = quantize_price(coin, float(new_sl))

        if close_side:
            last = self.fetch_ticker_price(instId)
            if last and last > 0:
                if close_side == "sell":
                    if new_sl is not None and new_sl >= last:
                        self._last_order_error = ""
                        log.warning(f"[amend-algo] {instId}: nieuwe SL {new_sl} >= "
                                    f"last {last} -> amend SL overgeslagen")
                        new_sl = None
                    if new_tp is not None and new_tp <= last:
                        log.warning(f"[amend-algo] {instId}: nieuwe TP {new_tp} <= "
                                    f"last {last} -> amend TP overgeslagen")
                        new_tp = None
                else:
                    if new_sl is not None and new_sl <= last:
                        log.warning(f"[amend-algo] {instId}: nieuwe SL {new_sl} <= "
                                    f"last {last} -> amend SL overgeslagen")
                        new_sl = None
                    if new_tp is not None and new_tp >= last:
                        log.warning(f"[amend-algo] {instId}: nieuwe TP {new_tp} >= "
                                    f"last {last} -> amend TP overgeslagen")
                        new_tp = None
                if new_tp is None and new_sl is None:
                    return {"ok": False, "error": "amend_skipped_wrong_side",
                            "last": last}

        body = {"instId": instId, "algoId": algoId}
        if new_tp is not None:
            body["newTpTriggerPx"] = f"{new_tp:.10f}".rstrip("0").rstrip(".")
        if new_sl is not None:
            body["newSlTriggerPx"] = f"{new_sl:.10f}".rstrip("0").rstrip(".")
        resp = self._private("POST", "/api/v5/trade/amend-algos", body=body, tag="amend_algo")
        if resp is None:
            return {"ok": False, "error": self._last_order_error or "no_response"}
        if resp.get("code") != "0":
            return {"ok": False, "error": resp}
        return {"ok": True, "result": resp}

    def fetch_algo_orders_pending(self, instId=None) -> List[Dict]:
        out: List[Dict] = []
        for _ord_type in ("oco", "conditional"):
            params = {"ordType": _ord_type}
            if instId:
                params["instId"] = instId
            data = self._private("GET", "/api/v5/trade/orders-algo-pending",
                                  params=params, tag="algo_list")
            if not data or data.get("code") != "0":
                continue
            out.extend(data.get("data", []) or [])
        return out

    def find_algo_for_inst(self, instId) -> Optional[Dict]:
        orders = self.fetch_algo_orders_pending(instId=instId)
        for o in orders:
            if str(o.get("instId", "")) == str(instId):
                return o
        return None

    def fetch_order_history_recent(self, instId=None, limit=100) -> List[Dict]:
        params = {"instType": "FUTURES", "limit": str(min(limit, 100))}
        if instId:
            params["instId"] = instId
        data = self._private("GET", "/api/v5/trade/orders-history",
                              params=params, tag="order_history")
        if not data or data.get("code") != "0":
            return []
        return data.get("data", []) or []

    def get_position_row(self, instId) -> Optional[Dict]:
        """v174-fix: check of er op OKX nog een open positie is voor instId.
        v175-fix: bij een FALENDE fetch wordt nu een RuntimeError gegooid
        i.p.v. None, zodat een timeout nooit als 'positie is dicht' wordt
        geinterpreteerd (de aanroepende code behandelt exceptie als
        twijfelgeval en sluit dichterbij)."""
        try:
            rows = self.fetch_positions(instType="FUTURES")
        except Exception as e:
            log.error(f"get_position_row {instId}: fetch_positions fout: {e}")
            raise
        if rows is None:
            raise RuntimeError("fetch_positions faalde (timeout/netwerk)")
        for r in rows:
            if str(r.get("instId", "")) != str(instId):
                continue
            try:
                if abs(float(r.get("pos", 0) or 0)) > 1e-9:
                    return r
            except Exception:
                continue
        return None

    def find_recent_fill(self, instId, side=None, max_age_sec=None) -> Optional[Dict]:
        """v174-fix: optioneel leeftijdsfilter zodat oude fills (bv. de oude
        entry-fill) niet meer als exit-prijs worden hergebruikt."""
        cutoff_ms = (int(time.time() * 1000) - int(max_age_sec * 1000)) \
            if max_age_sec else 0
        orders = self.fetch_order_history_recent(instId=instId, limit=50)
        for o in orders:
            if str(o.get("instId", "")) != str(instId):
                continue
            state = str(o.get("state", ""))
            if state != "filled":
                continue
            if side and str(o.get("side", "")).lower() != side.lower():
                continue
            try:
                fill_px = float(o.get("avgPx") or o.get("fillPx") or 0)
            except Exception:
                continue
            if cutoff_ms > 0:
                try:
                    u_time = int(o.get("uTime") or 0)
                    if u_time > 0 and u_time < cutoff_ms:
                        continue  # te oude fill overslaan
                except Exception:
                    pass
            if fill_px > 0:
                return {
                    "fill_px": fill_px,
                    "side": o.get("side"),
                    "ordId": o.get("ordId"),
                    "fillSz": o.get("accFillSz") or o.get("fillSz"),
                    "uTime": o.get("uTime") or o.get("cTime"),
                }
        return None


def make_exchange():
    return OKXExchange(OKX_API_KEY, OKX_API_SECRET, OKX_API_PASSPHRASE)


def _fetch_df_one_symbol(ex, instId, tf, limit=300):
    try:
        o = ex.fetch_ohlcv(instId, tf, limit=limit)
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


def fetch_df_cached_multi(ex, coin, tf, limit=300):
    inst_id = ex.get_xperp_instid(coin)
    if not inst_id:
        return None, None
    def _fetch():
        return _fetch_df_one_symbol(ex, inst_id, tf, limit)
    df = OHLC_CACHE.get(inst_id, tf, _fetch)
    if df is not None and len(df) > 0:
        return df, inst_id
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

    def _get_lock(self, coin: str) -> threading.RLock:
        with self._meta_lock:
            lk = self._locks.get(coin)
            if lk is None:
                lk = threading.RLock()
                self._locks[coin] = lk
            return lk

    def invalidate(self, coin):
        with self._meta_lock:
            self._cache.pop(coin, None)

    def get_last_good(self, coin) -> Optional[str]:
        with self._meta_lock:
            return self._last_good.get(coin)

    def get_png_base64(self, coin, df_1h, analysis, position=None,
                       status_reason: str = "") -> str:
        lock = self._get_lock(coin)
        with lock:
            now = time.time()
            with self._meta_lock:
                hit = self._cache.get(coin)
                if hit and (now - hit[0]) < CONFIG.CHART_RENDER_TTL_SEC:
                    return hit[1]

            b64: Optional[str] = None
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

    def _render_minimal(self, coin: str) -> str:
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
                ax.set_title(f"{coin}-USD X-Perps - 1H  |  {sub}  |  {ams_str('%d-%m %H:%M')} AMS",
                             color="#ffaa44", fontsize=12, fontweight="bold", pad=10)

                fig.tight_layout()
                buf = io.BytesIO()
                fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
                return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
            finally:
                plt.close(fig)

    def _render(self, coin, df, analysis, position):
        # v173 renderer — ongewijzigd
        with _MPL_LOCK:
            n = CONFIG.CHART_LOOKBACK_CANDLES
            df_plot = df.tail(n).copy()
            rows = len(df_plot)
            dec = CONFIG.price_decimals(coin)

            wt1_series = analysis.get("wt1_series")
            wt2_series = analysis.get("wt2_series")
            wt1_plot = wt1_series.tail(rows).values if wt1_series is not None else None
            wt2_plot = wt2_series.tail(rows).values if wt2_series is not None else None

            direction = None
            if position is not None:
                direction = position.side
            elif analysis.get("ok"):
                if analysis.get("long_entry"):
                    direction = "LONG"
                elif analysis.get("short_entry"):
                    direction = "SHORT"
                elif analysis.get("wt_bull"):
                    direction = "LONG"
                else:
                    direction = "SHORT"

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
            sl_src = tp_src = ""
            if position is not None:
                sl = position.sl_price
                tp = position.tp_price
                sl_src = position.sl_source
                tp_src = position.tp_source
                entry = position.entry_price
            else:
                entry = float(df_plot["close"].iloc[-1])

            fig = plt.figure(figsize=(14, 8), dpi=90)
            try:
                fig.patch.set_facecolor("#0a0a1a")
                gs = fig.add_gridspec(2, 1, height_ratios=[3, 1], hspace=0.08)
                ax = fig.add_subplot(gs[0])
                ax_wt = fig.add_subplot(gs[1], sharex=ax)
                for a in (ax, ax_wt):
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
                        fill, edge, label, tcolor = "#e74c3c", "#ff2222", "SUPPLY", "#ff8888"
                    else:
                        fill, edge, label, tcolor = "#2ecc71", "#22ff66", "DEMAND", "#88ff88"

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
                    ax.text(rows * 0.02, entry_zone.top,
                            f"> {entry_zone.kind} ZONE",
                            color=edge, fontsize=9, fontweight="bold",
                            va="bottom", ha="left",
                            bbox=dict(boxstyle="round,pad=0.25",
                                      facecolor="#000", edgecolor=edge, alpha=0.85),
                            zorder=5)

                if opposite_zone is not None:
                    edge = "#ff2222" if opposite_zone.kind == "SUPPLY" else "#22ff66"
                    ax.add_patch(Rectangle(
                        (0, opposite_zone.bottom), rows - 1,
                        opposite_zone.top - opposite_zone.bottom,
                        facecolor=edge, edgecolor=edge, linewidth=2.4,
                        alpha=0.16, zorder=3, linestyle="--",
                    ))

                y_range_lo = float(df_plot["low"].min())
                y_range_hi = float(df_plot["high"].max())
                tri_off = (y_range_hi - y_range_lo) * 0.02
                if tri_off <= 0:
                    tri_off = max(y_range_hi, 1.0) * 0.004
                # v191 FIX B: driehoekjes alleen op ECHTE setup-bars
                # (long_entry/short_entry)
                le_bfe = analysis.get("long_entry_bar_from_end")
                se_bfe = analysis.get("short_entry_bar_from_end")
                for bfe, marker, tcol, lbl, above in (
                        (le_bfe, "^", "#ffd700", "L", False),
                        (se_bfe, "v", "#ff00ff", "S", True)):
                    try:
                        bfe = int(bfe) if bfe is not None else None
                    except Exception:
                        bfe = None
                    if bfe is None or bfe < 1:
                        continue
                    pi = rows - bfe          # positie in df_plot
                    if not (0 <= pi < rows):
                        continue
                    if above:
                        y = float(df_plot["high"].iloc[pi]) + tri_off
                        va = "bottom"
                        ty = y + tri_off * 1.6
                    else:
                        y = float(df_plot["low"].iloc[pi]) - tri_off
                        va = "top"
                        ty = y - tri_off * 1.6
                    ax.scatter([pi], [y], color=tcol, s=190,
                               marker=marker, zorder=12, edgecolor="black",
                               linewidth=1.2)
                    ax.text(pi, ty, lbl, ha="center", va=va,
                            color=tcol, fontsize=9, fontweight="bold", zorder=12)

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
                    ax.text(xlabel, sl, f"SL\n{sl:,.{dec}f}",
                            color="#ff8888", fontsize=10, fontweight="bold",
                            va="center", ha="left",
                            bbox=dict(boxstyle="round,pad=0.4",
                                      facecolor="#2a0000", edgecolor="#ff2222", lw=2.0),
                            zorder=11)

                if tp is not None:
                    ax.axhline(tp, color="#22cc66", lw=2.6, alpha=1.0, zorder=10)
                    ax.text(xlabel, tp, f"TP3 (RR)\n{tp:,.{dec}f}",
                            color="#88ff88", fontsize=10, fontweight="bold",
                            va="center", ha="left",
                            bbox=dict(boxstyle="round,pad=0.4",
                                      facecolor="#002a00", edgecolor="#22cc66", lw=2.0),
                            zorder=11)

                title = f"{coin}-USD X-Perps - 1H  |  SMC + WaveTrend v207  |  {ams_str('%d-%m %H:%M')} AMS"
                if direction:
                    title += f"  |  {direction}"
                if position is not None:
                    title += f"  |  uPnL ${position.unrealized_pnl:.2f}"
                    net_pnl = getattr(position, "net_unrealized_pnl", 0.0)
                    title += f"  |  net ${net_pnl:.2f}"
                    if position.leverage > 1:
                        title += f"  |  {position.leverage}x"
                    if getattr(position, "adopted_from_okx", False):
                        title += "  |  ADOPTED"
                    if getattr(position, "reduce_only", False):
                        title += "  |  REDUCE-ONLY-CLOSE"
                    ptags = []
                    if getattr(position, "tp1_done", False):
                        ptags.append("TP1-OK")
                    if getattr(position, "tp2_done", False):
                        ptags.append("TP2-OK")
                    if getattr(position, "tp3_done", False):
                        ptags.append("TP3-OK")
                    if getattr(position, "be_sl_applied", False):
                        ptags.append("BE-SL")
                    if getattr(position, "be_sl_waiting", False):
                        ptags.append("BE-WACHT")
                    if getattr(position, "trailing_active", False):
                        ptags.append("TRAIL")
                    if ptags:
                        title += f"  |  {' '.join(ptags)}"
                    if getattr(position, "tp_capped", False):
                        cap_r = getattr(position, "tp_cap_reason", "") or ""
                        title += f"  |  TP-CAP ({cap_r})"
                ax.set_title(title, color="#00ff88", fontsize=10, fontweight="bold", pad=10)

                ax.set_xlim(-2, rows + 14)
                price_candidates = [float(df_plot["high"].max()),
                                    float(df_plot["low"].min())]
                for v in (entry, sl, tp):
                    if v is not None and v > 0:
                        price_candidates.append(float(v))
                if entry_zone is not None:
                    price_candidates += [float(entry_zone.top), float(entry_zone.bottom)]
                if opposite_zone is not None:
                    price_candidates += [float(opposite_zone.top), float(opposite_zone.bottom)]

                pmin = min(price_candidates)
                pmax = max(price_candidates)
                pad = max((pmax - pmin) * 0.06, pmax * 0.002)
                ax.set_ylim(pmin - pad, pmax + pad)

                h, l = ax.get_legend_handles_labels()
                if h:
                    leg = ax.legend(h, l, loc="upper left", fontsize=7,
                                    facecolor="#111", edgecolor="#333",
                                    labelcolor="white", framealpha=0.9)
                    leg.get_frame().set_alpha(0.9)

                if (wt1_plot is not None and wt2_plot is not None
                        and not np.all(np.isnan(wt1_plot))):
                    ax_wt.plot(x, wt1_plot, color="#4db8ff", linewidth=1.6,
                               label="WT1 (signaal)")
                    ax_wt.plot(x, wt2_plot, color="#aa66ff", linewidth=1.2,
                               alpha=0.9, label="WT2")
                    ax_wt.axhline(CONFIG.WT_OB_LEVEL, color="#aa66ff",
                                  linewidth=0.8, linestyle="--")
                    ax_wt.axhline(CONFIG.WT_OS_LEVEL, color="#4db8ff",
                                  linewidth=0.8, linestyle="--")
                    ax_wt.set_ylabel("WaveTrend (10/21)", color="#aaa", fontsize=8)
                    ax_wt.set_title("WaveTrend Oscillator (blauw = bullish, paars = bearish)",
                                    color="#88ddff", fontsize=9, pad=2)
                else:
                    ax_wt.text(0.5, 0.5, "WaveTrend data niet beschikbaar", color="#888",
                               ha="center", va="center", transform=ax_wt.transAxes, fontsize=10)

                ax.tick_params(labelbottom=False)
                ax_wt.tick_params(labelbottom=False)

                fig.tight_layout()
                buf = io.BytesIO()
                fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
                return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
            finally:
                plt.close(fig)


CHART_RENDERER = ChartRenderer()


# =====================================================================
# INTERACTIEVE PLOTLY-CHART
# =====================================================================
def build_interactive_figure(coin, df, analysis, position=None, view=None):
    if not HAS_PLOTLY:
        return None

    n = CONFIG.CHART_LOOKBACK_CANDLES
    df_plot = df.tail(n).copy()
    rows = len(df_plot)
    if rows < 2:
        return go.Figure()

    dec = CONFIG.price_decimals(coin)
    analysis = analysis or {}

    wt1_series = analysis.get("wt1_series")
    wt2_series = analysis.get("wt2_series")

    wt1_plot = wt1_series.tail(rows) if wt1_series is not None else None
    wt2_plot = wt2_series.tail(rows) if wt2_series is not None else None

    direction = None
    if position is not None:
        direction = position.side
    elif analysis.get("ok"):
        if analysis.get("long_entry"):
            direction = "LONG"
        elif analysis.get("short_entry"):
            direction = "SHORT"
        elif analysis.get("wt_bull"):
            direction = "LONG"
        else:
            direction = "SHORT"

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

    x = list(df_plot.index)

    fig = make_subplots(rows=2, cols=1, shared_xaxes=True,
                        row_heights=[0.74, 0.26],
                        vertical_spacing=0.03,
                        subplot_titles=(f"{coin}-USD X-Perps - 1H", "WaveTrend (10/21)"))

    fig.add_trace(go.Candlestick(
        x=x, open=df_plot["open"], high=df_plot["high"],
        low=df_plot["low"], close=df_plot["close"],
        name="OHLC",
        increasing=dict(line=dict(color="#2ecc71", width=1.2)),
        decreasing=dict(line=dict(color="#e74c3c", width=1.2)),
    ), row=1, col=1)

    y_lo = float(df_plot["low"].min())
    y_hi = float(df_plot["high"].max())
    tri_off = (y_hi - y_lo) * 0.02
    if tri_off <= 0:
        tri_off = max(y_hi, 1.0) * 0.004
    # Entry-driehoekjes op de WaveTrend-signaalbar (v204)
    tri_long_x, tri_long_y = [], []
    tri_short_x, tri_short_y = [], []
    for key, xs, ys, above in (
            ("long_entry_bar_from_end", tri_long_x, tri_long_y, False),
            ("short_entry_bar_from_end", tri_short_x, tri_short_y, True)):
        bfe = analysis.get(key)
        try:
            bfe = int(bfe) if bfe is not None else None
        except Exception:
            bfe = None
        if bfe is None or bfe < 1:
            continue
        pi = rows - bfe
        if not (0 <= pi < rows):
            continue
        xs.append(x[pi])
        if above:
            ys.append(float(df_plot["high"].iloc[pi]) + tri_off)
        else:
            ys.append(float(df_plot["low"].iloc[pi]) - tri_off)
    if tri_long_x:
        fig.add_trace(go.Scatter(
            x=tri_long_x, y=tri_long_y, mode="markers+text",
            marker=dict(symbol="triangle-up", size=13, color="#ffd700",
                        line=dict(color="black", width=1)),
            text=["L"] * len(tri_long_x), textposition="bottom center",
            textfont=dict(color="#ffd700", size=10),
            name="LONG entry (L)", hovertemplate="LONG entry %{x}<extra></extra>"), row=1, col=1)
    if tri_short_x:
        fig.add_trace(go.Scatter(
            x=tri_short_x, y=tri_short_y, mode="markers+text",
            marker=dict(symbol="triangle-down", size=13, color="#ff00ff",
                        line=dict(color="black", width=1)),
            text=["S"] * len(tri_short_x), textposition="top center",
            textfont=dict(color="#ff00ff", size=10),
            name="SHORT entry (S)", hovertemplate="SHORT entry %{x}<extra></extra>"), row=1, col=1)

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
            fig.add_annotation(xref="x", yref="y",
                               x=x[max(0, (zi + rows - 1) // 2)] if rows > 1 else x[0],
                               y=(z.top + z.bottom) / 2,
                               text=z.kind, showarrow=False,
                               font=dict(color=color, size=9),
                               bgcolor="rgba(0,0,0,0.75)")
    if entry_zone is not None:
        color = "#22ff66" if entry_zone.kind == "DEMAND" else "#ff2222"
        fig.add_shape(_zone_shape(x[0], x[-1], entry_zone.bottom, entry_zone.top,
                                 color, dash="dash"))
        fig.add_annotation(xref="x", yref="y", x=x[0], y=entry_zone.top,
                           text=f"> {entry_zone.kind} ZONE",
                           showarrow=False, xanchor="left", yanchor="bottom",
                           font=dict(color=color, size=9),
                           bgcolor="rgba(0,0,0,0.8)")
    if opposite_zone is not None:
        color = "#ff2222" if opposite_zone.kind == "SUPPLY" else "#22ff66"
        fig.add_shape(_zone_shape(x[0], x[-1], opposite_zone.bottom, opposite_zone.top,
                                 color, dash="dash"))

    if entry is not None and entry > 0:
        fig.add_hline(y=entry, line=dict(color="white", width=2, dash="dash"), row=1, col=1)
        fig.add_annotation(xref="paper", yref="y", x=1.0, y=entry,
                           text=f"ENTRY {entry:,.{dec}f}", showarrow=False,
                           xanchor="left", font=dict(color="white", size=10))
    if sl is not None and sl > 0:
        fig.add_hline(y=sl, line=dict(color="#ff2222", width=2), row=1, col=1)
        fig.add_annotation(xref="paper", yref="y", x=1.0, y=sl,
                           text=f"SL {sl:,.{dec}f}", showarrow=False,
                           xanchor="left", font=dict(color="#ff8888", size=10))
    if tp is not None and tp > 0:
        fig.add_hline(y=tp, line=dict(color="#22cc66", width=2), row=1, col=1)
        fig.add_annotation(xref="paper", yref="y", x=1.0, y=tp,
                           text=f"TP3 (RR) {tp:,.{dec}f}", showarrow=False,
                           xanchor="left", font=dict(color="#88ff88", size=10))

    if (wt1_plot is not None and wt2_plot is not None
            and not np.all(np.isnan(wt1_plot.values))):
        fig.add_trace(go.Scatter(x=list(wt1_plot.index), y=wt1_plot.values,
                                 mode="lines", line=dict(color="#4db8ff", width=1.6),
                                 name="WT1 (signaal)", showlegend=False), row=2, col=1)
        fig.add_trace(go.Scatter(x=list(wt2_plot.index), y=wt2_plot.values,
                                 mode="lines", line=dict(color="#aa66ff", width=1.2),
                                 name="WT2", showlegend=False), row=2, col=1)
        fig.add_hline(y=CONFIG.WT_OB_LEVEL, line=dict(color="#aa66ff", width=1, dash="dot"), row=2, col=1)
        fig.add_hline(y=CONFIG.WT_OS_LEVEL, line=dict(color="#4db8ff", width=1, dash="dot"), row=2, col=1)


    title = f"{coin}-USD X-Perps - 1H  |  SMC + WaveTrend v207  |  {ams_str('%d-%m %H:%M')} AMS"
    if direction:
        title += f"  |  {direction}"
    if position is not None:
        title += f"  |  uPnL ${position.unrealized_pnl:.2f}"
        net_pnl = getattr(position, "net_unrealized_pnl", 0.0)
        title += f"  |  net ${net_pnl:.2f}"
        if position.leverage > 1:
            title += f"  |  {position.leverage}x"
        if getattr(position, "adopted_from_okx", False):
            title += "  |  ADOPTED"
        if getattr(position, "reduce_only", False):
            title += "  |  REDUCE-ONLY-CLOSE"
        ptags = []
        if getattr(position, "tp1_done", False):
            ptags.append("TP1-OK")
        if getattr(position, "tp2_done", False):
            ptags.append("TP2-OK")
        if getattr(position, "tp3_done", False):
            ptags.append("TP3-OK")
        if getattr(position, "be_sl_applied", False):
            ptags.append("BE-SL")
        if getattr(position, "be_sl_waiting", False):
            ptags.append("BE-WACHT")
        if getattr(position, "trailing_active", False):
            ptags.append("TRAIL")
        if ptags:
            title += f"  |  {' '.join(ptags)}"
        if getattr(position, "tp_capped", False):
            cap_r = getattr(position, "tp_cap_reason", "") or ""
        title += "  |  EXIT=GF-TOUCH"

    fig.update_layout(
        title=dict(text=title, font=dict(color="#00ff88", size=13)),
        template="plotly_dark",
        paper_bgcolor="#0a0a1a",
        plot_bgcolor="#0a0a1a",
        height=640,
        margin=dict(l=40, r=110, t=60, b=30),
        legend=dict(orientation="h", bgcolor="rgba(17,17,17,0.9)",
                    bordercolor="#333", borderwidth=1,
                    font=dict(size=9)),
        xaxis=dict(rangeslider=dict(visible=False),
                   showgrid=True, gridcolor="#222",
                   showspikes=True, spikemode="across", spikethickness=1,
                   spikedash="dot", spikecolor="#555"),
        xaxis2=dict(showgrid=True, gridcolor="#222"),
        xaxis3=dict(showgrid=True, gridcolor="#222"),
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
            if view.get("y2"):
                fig.layout.yaxis2.range = list(view["y2"])
                fig.layout.yaxis2.autorange = False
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

    for prefix, key in (("xaxis", "x"), ("yaxis", "y"),
                       ("yaxis2", "y2")):
        r = _rng(prefix)
        if r is not None:
            view[key] = r
    return view if view else None


# =====================================================================
# BOT (v172-pure entry rewrite)
# =====================================================================
class TradingBot:
    def __init__(self, config):
        self.cfg = config
        self.ex = make_exchange()
        self.running = False
        # v189 FIX 4: default PAPER; LIVE alleen bij expliciete dubbele
        # env-goedkeuring (TRADING_MODE=LIVE én ALLOW_LIVE=true).
        if live_mode_permitted():
            self.mode = "LIVE"
            log.warning("TRADING_MODE=LIVE + ALLOW_LIVE=true: LIVE-mode "
                        "TOEGESTAAN bij opstart (paper-periode overgeslagen)")
        else:
            self.mode = "PAPER"
            if TRADING_MODE_REQUESTED == "LIVE" and not ALLOW_LIVE_ENV:
                log.warning("TRADING_MODE=LIVE gevraagd maar ALLOW_LIVE ontbreekt "
                            "-> PAPER. Zet ALLOW_LIVE=true om live te gaan.")
            elif TRADING_MODE_REQUESTED == "LIVE" and not API_KEYS_VALID:
                log.warning("TRADING_MODE=LIVE gevraagd maar API-keys ongeldig "
                            "-> PAPER.")
        self.auto_trade = config.AUTO_TRADE_DEFAULT

        self.lock = threading.RLock()
        self.positions: List[Position] = []
        self.closed_trades: List[ClosedTrade] = []

        self.thread: Optional[threading.Thread] = None

        self.last_tick_status: Dict[str, Dict] = {}
        self.log_lines: List[str] = []
        self.last_order_error: str = ""
        self.reconcile_report: Dict[str, Any] = {}

        # v178.1: reconcile/MAX_POSITIONS state
        self._last_reconcile_ts = 0.0
        self.RECONCILE_INTERVAL_SEC = 60
        self._okx_pos_cache: Tuple[float, List[Dict[str, Any]]] = (0.0, [])
        self.OKX_POS_CACHE_TTL = 15.0

        self._last_close_ts: Dict[str, float] = {}
        self._leverage_synced: Dict[str, int] = {}
        # v45a: throttle voor herhalende skip-logs (bv. AVAX sizing)
        self._last_sizing_skip_log: Dict[str, float] = {}

        self.paper_balance = float(config.PAPER_START_USDC)
        self.live_balance = 0.0
        self.live_balance_details: Dict[str, float] = {
            "total": 0.0, "avail": 0.0, "frozen": 0.0
        }
        self.live_balance_last_error: str = ""
        self._balance_last_refresh = 0.0
        self._balance_logged = False

        self.day_start_equity = self.paper_balance
        self.day_start_date = ams_now().date()
        self.realized_today = 0.0
        self.halted_for_day = False

        self.skip_counters: Dict[str, Dict[str, int]] = {}

        self._df_cache: Dict[str, pd.DataFrame] = {}
        self._df_symbol_used: Dict[str, str] = {}
        self._df_cache_lock = threading.RLock()
        self._analysis_cache: Dict[str, Dict] = {}
        # v186 (fix 3.8): entry-signature per coin (richting + signaal-bar-timestamp).
        # Blokkeert her-entry op DEZELFDE signaal-bar, ook als de eerdere trade binnen
        # een eerdere trade al door een SL is gesloten (v204 heeft geen
        # tijd-cooldown; alleen de signature per signaal-bar beschermt).
        self._last_entry_signature: Dict[str, str] = {}
        # v198: timestamp van de signature voor de TTL-verval
        self._last_entry_signature_ts: Dict[str, float] = {}

        self.ex.discover_xperp_instruments()

        ws_symbols = []
        for c in config.BASE_COINS:
            inst_id = self.ex.get_xperp_instid(c)
            if inst_id:
                ws_symbols.append(inst_id)
            else:
                ws_symbols.append(config.ws_symbol(c))

        self._ws_symbols = ws_symbols
        self.ticker = OKXTicker(ws_symbols)
        if USE_WEBSOCKET:
            self.ticker.start()

        self._load_state_file()
        self._refresh_balance(force=True)

        if self.cfg.RECONCILE_ON_STARTUP and API_KEYS_VALID:
            # v178.1: debug dump vóór de echte reconcile
            try:
                self._debug_okx_positions()
            except Exception as e:
                log.error(f"[reconcile-debug] fout: {e}")
            try:
                self._reconcile_with_okx()
            except Exception as e:
                log.error(f"Reconciliation fout: {e}")
                self.reconcile_report = {"error": str(e)}

        self._reset_daily_stop()

        self.log(f"Bot gestart (v207 WT-kruising + zone-entry + RR-TP-ladder) - OKX X-PERPS - 1H - "
                 f"mode={self.mode} - paper=${self.paper_balance:.2f} - "
                 f"live=${self.live_balance:.2f} - fee={config.FEE_RATE*100:.2f}% - "
                 f"SL=zone +/-4 ticks + BE-SL + trailing - "
                 f"EXIT=OKX OCO TP3+SL + partiële TP1/TP2 + WT-zone-exit bij netto PnL > 0 - "
                 f"BE-SL={'AAN' if config.BE_SL_AFTER_TP1_ENABLED else 'UIT'} - "
                 f"TRAIL={'AAN' if config.TRAILING_STOP_ENABLED else 'UIT'} "
                 f"(act={config.TRAILING_ACTIVATION_R:.1f}R, "
                 f"dist={config.TRAILING_ATR_MULT:.1f}xATR, "
                 f"stap={config.TRAILING_STOP_MIN_STEP_PCT*100:.2f}%) - "
                 f"RISK={config.RISK_PER_TRADE_PCT*100:.2f}%/trade - "
                 f"COOLDOWN=UIT - "
                 f"CHARTS={'plotly interactief' if HAS_PLOTLY else 'matplotlib PNG'} - "
                 f"MAX_POS={config.MAX_POSITIONS} - COINS={config.BASE_COINS}")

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
            old_day_eq = self.day_start_equity

            self.day_start_date = ams_now().date()
            if self.mode == "PAPER":
                self.day_start_equity = self.paper_balance
            else:
                if self.live_balance > 0:
                    self.day_start_equity = self.live_balance
                else:
                    self.day_start_equity = self.paper_balance

            self.realized_today = 0.0
            self.halted_for_day = False

            new_day_eq = self.day_start_equity

        self.log(f"DAGSTOP GERESET: "
                 f"realized ${old_realized:.4f} -> $0.00 | "
                 f"halted {old_halted} -> nee | "
                 f"dagstart equity ${old_day_eq:.2f} -> ${new_day_eq:.2f} | "
                 f"dagstart_datum {self.day_start_date.isoformat()}")

        save_state(self)

    def _reconcile_with_okx(self):
        # v183 QUIET-MODE: de reconcile draait nu stil.
        # De banner, de positie-lijsten en het eindrapport worden ALLEEN
        # gelogd als er daadwerkelijk iets is veranderd (close, adoptie,
        # sync, dangling-cancel) of als RECONCILE_VERBOSE=1 gezet is.
        # Zonder veranderingen: helemaal geen output (behalve een debug-
        # regel die standaard onzichtbaar is in de terminal).
        _verbose = str(_os_mod.environ.get("RECONCILE_VERBOSE", "0")).strip().lower() in ("1", "true", "yes", "on")
        _banner_state = {"shown": False}

        def _show_banner(local_coins_, okx_coins_):
            if _banner_state["shown"]:
                return
            _banner_state["shown"] = True
            log.info("=" * 60)
            log.info("RECONCILIATION met OKX (crash-proof)")
            log.info("=" * 60)
            log.info(f"  Lokale posities : {sorted(local_coins_) if local_coins_ else 'geen'}")
            log.info(f"  OKX posities    : {sorted(okx_coins_) if okx_coins_ else 'geen'}")

        def _rlog(fn, msg):
            # Banner alleen tonen op het moment dat er echt iets te melden valt
            _show_banner(getattr(self, "_rc_local_coins", set()), getattr(self, "_rc_okx_coins", set()))
            fn(msg)

        # v175-fix: een FALENDE fetch is NOOIT gelijk aan 'geen posities'.
        # Bij een timeout/netwerkfout wordt de hele reconcile-cyclus overgeslagen:
        # geen closes, geen adopties, geen algo-annuleringen.
        try:
            okx_positions = self.ex.fetch_positions(instType="FUTURES")
        except Exception as e:
            log.error(f"  RECONCILE OVERGESLAGEN: fetch_positions exceptie: {e}")
            self._reconcile_skipped_count = getattr(self, "_reconcile_skipped_count", 0) + 1
            return
        if okx_positions is None:
            log.error("  RECONCILE OVERGESLAGEN: OKX positions-fetch faalde "
                      "(timeout/netwerk) - geen closes of annuleringen deze cyclus")
            self._reconcile_skipped_count = getattr(self, "_reconcile_skipped_count", 0) + 1
            return
        self._reconcile_skipped_count = 0
        okx_by_coin: Dict[str, Dict] = {}
        for p in okx_positions:
            inst = p.get("instId", "")
            if not inst:
                continue
            coin = inst.split("-")[0].upper()
            if coin not in CONFIG.BASE_COINS:
                continue
            try:
                pos_sz = float(p.get("pos", 0) or 0)
            except Exception:
                pos_sz = 0.0
            if abs(pos_sz) < 1e-9:
                continue
            okx_by_coin[coin] = p

        local_coins = {p.coin for p in self.positions}
        okx_coins = set(okx_by_coin.keys())
        # v183: context voor de banner (wordt pas geprint bij echte actie)
        self._rc_local_coins = local_coins
        self._rc_okx_coins = okx_coins
        if _verbose:
            _show_banner(local_coins, okx_coins)

        adopted: List[str] = []
        synced: List[str] = []
        closed_external: List[str] = []
        orphans_closed: List[str] = []
        dangling_algo_cancelled: List[str] = []

        for p in list(self.positions):
            if p.coin not in okx_coins:
                # v175-fix: dubbele bevestiging vereist. Pas na MEERDERE
                # opeenvolgende GESLAAGDE fetches zonder deze coin wordt de
                # positie als extern gesloten. Eén lege fetch is niet genoeg.
                self._okx_empty_streak = getattr(self, "_okx_empty_streak", {})
                streak = int(self._okx_empty_streak.get(p.coin, 0)) + 1
                self._okx_empty_streak[p.coin] = streak
                if streak < CONFIG.RECONCILE_EMPTY_CONFIRM:
                    # v183: tussenstappen alleen op debug-niveau (niet in de terminal)
                    log.debug(f"  {p.coin}: lokaal aanwezig maar NIET op OKX "
                              f"(bevestiging {streak}/{CONFIG.RECONCILE_EMPTY_CONFIRM}) - nog geen actie")
                    continue
                _rlog(log.warning, f"  {p.coin}: lokaal aanwezig maar NIET op OKX "
                                   f"({streak}x bevestigd) - markeer als RECONCILE_EXTERNAL")
                self._okx_empty_streak.pop(p.coin, None)
                exit_px = None
                try:
                    inst = self.ex.get_xperp_instid(p.coin)
                    if inst:
                        close_side = "sell" if p.side == "LONG" else "buy"
                        # v175-fix: alleen Verse fills (max 10 min) als
                        # exit-prijs - de oude entry-fill mag niet hergebruikt
                        # worden (vandaar de foute $0.068/PnL in het log).
                        fill = self.ex.find_recent_fill(inst, side=close_side,
                                                        max_age_sec=600)
                        if fill:
                            exit_px = fill.get("fill_px")
                            p.okx_last_fill_px = exit_px
                            _rlog(log.info, f"  {p.coin}: fill-prijs uit OKX history: {exit_px}")
                        if not exit_px:
                            exit_px = self.ex.fetch_ticker_price(inst)
                except Exception as e:
                    log.error(f"  {p.coin}: fill-prijs ophalen fout: {e}")
                if not exit_px or exit_px <= 0:
                    exit_px = p.current_price or p.entry_price
                self._close_position_locked(p, exit_px, "RECONCILE_EXTERNAL")
                closed_external.append(p.coin)

        for coin in okx_coins:
            if coin not in local_coins:
                okx_p = okx_by_coin[coin]
                inst_id = self.ex.get_xperp_instid(coin)

                if self.cfg.ADOPT_ORPHANS:
                    # v174-fix vangnet: niet binnen 120s na een door de bot
                    # afgesloten coin opnieuw adopteren (voorkomt herhalende
                    # ADOPTED->TP-CLOSE cycles als een close onverhoopt mislukt)
                    _lc_ts = float(self._last_close_ts.get(coin, 0) or 0)
                    if _lc_ts > 0 and (time.time() - _lc_ts) < 120:
                        _rlog(log.warning, f"  {coin}: OKX-positie binnen 120s na lokale "
                                           f"close - NIET opnieuw adopteren (LB-fix)")
                        continue
                    _rlog(log.warning, f"  {coin}: OKX positie zonder lokale state - ADOPTEREN")
                    try:
                        adopted_ok = self._adopt_orphan_position(coin, okx_p, inst_id)
                        if adopted_ok:
                            adopted.append(coin)
                        else:
                            _rlog(log.error, f"  {coin}: adoptie mislukt - sluit op OKX")
                            if inst_id:
                                res = self.ex.close_position_market(
                                    inst_id, posSide="net", mgnMode=CONFIG.MARGIN_MODE
                                )
                                if res.get("ok"):
                                    orphans_closed.append(coin)
                    except Exception as e:
                        _rlog(log.error, f"  {coin}: adoptie fout: {e}")
                else:
                    _rlog(log.warning, f"  {coin}: OKX positie zonder lokale state - sluit op OKX (ADOPT_ORPHANS=UIT)")
                    try:
                        if inst_id:
                            res = self.ex.close_position_market(
                                inst_id, posSide="net", mgnMode=CONFIG.MARGIN_MODE
                            )
                            if res.get("ok"):
                                orphans_closed.append(coin)
                    except Exception as e:
                        _rlog(log.error, f"  {coin}: orphan sluiten fout: {e}")

        for coin in (local_coins & okx_coins):
            # v175: coin weer gezien op OKX -> lege-fetch teller resetten
            getattr(self, "_okx_empty_streak", {}).pop(coin, None)
            okx_p = okx_by_coin[coin]
            local_p = self.get_position(coin)
            if local_p is None:
                continue
            try:
                okx_sz = abs(float(okx_p.get("pos", 0) or 0))
                okx_avg = float(okx_p.get("avgPx", 0) or 0)
                okx_lev = int(float(okx_p.get("lever", local_p.leverage) or local_p.leverage))
            except Exception:
                continue

            changed = False
            if abs(okx_sz - local_p.size) > 1e-9:
                _rlog(log.warning, f"  {coin}: size mismatch lokaal={local_p.size} OKX={okx_sz} - sync")
                local_p.size = okx_sz
                changed = True
            if okx_avg > 0 and abs(okx_avg - local_p.entry_price) / local_p.entry_price > 0.001:
                _rlog(log.warning, f"  {coin}: entry mismatch lokaal={local_p.entry_price} OKX={okx_avg} - sync")
                local_p.entry_price = okx_avg
                changed = True
            if okx_lev != local_p.leverage:
                _rlog(log.warning, f"  {coin}: leverage mismatch lokaal={local_p.leverage} OKX={okx_lev} - sync")
                local_p.leverage = okx_lev
                self._leverage_synced[coin] = okx_lev
                changed = True

            try:
                inst_id = self.ex.get_xperp_instid(coin)
                if inst_id:
                    algo = self.ex.find_algo_for_inst(inst_id)
                    if algo:
                        tp_okx = safe_float(algo.get("tpTriggerPx"))
                        sl_okx = safe_float(algo.get("slTriggerPx"))
                        algo_id = algo.get("algoId", "")
                        if algo_id and algo_id != local_p.okx_algo_id:
                            local_p.okx_algo_id = algo_id
                            changed = True
                        if tp_okx > 0 and abs(tp_okx - local_p.tp_price) / max(local_p.tp_price, 1e-9) > 0.0005:
                            _rlog(log.warning, f"  {coin}: TP mismatch lokaal={local_p.tp_price} OKX={tp_okx} - sync")
                            local_p.tp_price = tp_okx
                            local_p.tp3_price = tp_okx
                            changed = True
                        if sl_okx > 0 and abs(sl_okx - local_p.sl_price) / max(local_p.sl_price, 1e-9) > 0.0005:
                            _rlog(log.warning, f"  {coin}: SL mismatch lokaal={local_p.sl_price} OKX={sl_okx} - sync")
                            local_p.sl_price = sl_okx
                            changed = True
            except Exception as e:
                _rlog(log.error, f"  {coin}: TP/SL sync fout: {e}")

            if changed:
                synced.append(coin)

        if self.cfg.CLEANUP_DANGLING_ALGO:
            try:
                all_pending = self.ex.fetch_algo_orders_pending()
                active_insts = set()
                for p in self.positions:
                    inst_id = self.ex.get_xperp_instid(p.coin)
                    if inst_id:
                        active_insts.add(inst_id)
                for algo in all_pending:
                    inst = str(algo.get("instId", ""))
                    algo_id = str(algo.get("algoId", ""))
                    if not inst or not algo_id:
                        continue
                    coin = inst.split("-")[0].upper()
                    if coin not in CONFIG.BASE_COINS:
                        continue
                    if inst not in active_insts:
                        _rlog(log.warning, f"  DANGLING algo order voor {inst} - annuleren")
                        try:
                            self.ex.cancel_algo(inst, algoId=algo_id)
                            dangling_algo_cancelled.append(inst)
                        except Exception as e:
                            _rlog(log.error, f"  Dangling cancel fout: {e}")
            except Exception as e:
                _rlog(log.error, f"  Dangling algo cleanup fout: {e}")

        self.reconcile_report = {
            "local_before": sorted(local_coins),
            "okx": sorted(okx_coins),
            "removed_external": sorted(closed_external),
            "orphans_closed": sorted(orphans_closed),
            "adopted": sorted(adopted),
            "synced": sorted(synced),
            "dangling_algo_cancelled": sorted(dangling_algo_cancelled),
            "ts": ams_now().isoformat(),
        }
        # v183 QUIET-MODE: alleen loggen als er echt iets is gebeurd
        _changed = sorted(
            set(closed_external) | set(orphans_closed) | set(adopted)
            | set(synced) | set(dangling_algo_cancelled)
        )
        if _changed:
            _show_banner(local_coins, okx_coins)
            log.info(f"Reconciliation klaar: {self.reconcile_report}")
            log.info("=" * 60)
        else:
            log.debug(f"Reconcile: geen wijzigingen ({self.reconcile_report['ts']})")
        save_state(self)

    def _adopt_orphan_position(self, coin, okx_p, inst_id) -> bool:
        try:
            pos_sz = float(okx_p.get("pos", 0) or 0)
            if abs(pos_sz) < 1e-9:
                return False
            side = "LONG" if pos_sz > 0 else "SHORT"
            size = abs(pos_sz)
            entry = float(okx_p.get("avgPx", 0) or 0)
            if entry <= 0:
                entry = self.ex.fetch_ticker_price(inst_id) if inst_id else 0
            if entry <= 0:
                return False
            lev = int(float(okx_p.get("lever", CONFIG.get_contract_size(coin)) or 2))
            mgn_mode = str(okx_p.get("mgnMode", CONFIG.MARGIN_MODE)).lower()
            if mgn_mode not in ("isolated", "cross"):
                mgn_mode = CONFIG.MARGIN_MODE

            tp = 0.0
            sl = 0.0
            algo_id = ""
            algo_clord = ""
            if inst_id:
                algo = self.ex.find_algo_for_inst(inst_id)
                if algo:
                    tp = safe_float(algo.get("tpTriggerPx"))
                    sl = safe_float(algo.get("slTriggerPx"))
                    algo_id = str(algo.get("algoId", ""))
                    algo_clord = str(algo.get("algoClOrdId", ""))
                    log.info(f"  {coin}: TP/SL uit OKX algo: TP={tp} SL={sl}")

            if sl <= 0:
                sl = entry * (0.98 if side == "LONG" else 1.02)
                log.warning(f"  {coin}: geen SL op OKX - fallback SL={sl}")
            if tp <= 0:
                tp = entry * (1.02 if side == "LONG" else 0.98)
                log.warning(f"  {coin}: geen TP op OKX - fallback TP={tp}")

            sl_dist_pct = abs(entry - sl) / entry if entry > 0 else 0
            contract_size = CONFIG.get_contract_size(coin)
            notional = entry * size * contract_size
            margin_used = notional / max(lev, 1)
            gross_loss = abs(entry - sl) * size * contract_size
            equity = self.paper_balance if self.mode == "PAPER" else self.live_balance
            risk_pct = gross_loss / equity if equity > 0 else 0
            rr = abs(tp - entry) / max(abs(entry - sl), 1e-9)
            tp1 = 0.0
            tp2 = 0.0
            tp3 = tp
            if tp > 0:
                derived = tp_levels_from_reward(coin, side, entry, abs(tp - entry))
                if derived:
                    tp1, tp2, tp3 = derived
                    tp = tp3

            liq = compute_liq_price(entry, sl, side, lev)
            liq_val = float(liq) if liq else 0.0

            pos = Position(
                coin=coin,
                symbol=inst_id or self.cfg.rest_symbol(coin),
                side=side,
                entry_price=entry,
                size=size,
                sl_price=sl,
                tp_price=tp,
                tp1_price=tp1,
                tp2_price=tp2,
                tp3_price=tp3,
                initial_sl_price=sl,
                sl_source="RECONCILE_ADOPTED",
                rr=rr,
                entry_time=ams_now(),
                current_price=entry,
                tp_source="RECONCILE_ADOPTED",
                reserved_usdc=margin_used,
                leverage=lev,
                margin_mode=mgn_mode,
                liq_price=liq_val,
                margin_used_usdc=margin_used,
                okx_algo_id=algo_id,
                okx_algo_clord_id=algo_clord,
                risk_usdc_at_entry=gross_loss,
                risk_pct_at_entry=risk_pct,
                sl_distance_pct_at_entry=sl_dist_pct,
                slippage_assumption_pct=get_slippage(coin),
                roundtrip_cost_pct=get_roundtrip_cost_pct(coin),
                risk_usdc_after_fees=gross_loss,
                entry_reason="ADOPTED_FROM_OKX",
                adopted_from_okx=True,
                initial_size=size,
                fictive_sl_at_entry=0.0,
            )
            self.positions.append(pos)
            log.info(f"  {coin}: GEADOPTEERD {side} size={size} entry={entry} "
                     f"SL={sl} TP={tp} lev={lev}x")
            return True

        except Exception as e:
            log.error(f"  _adopt_orphan_position {coin} fout: {e}")
            return False

    def _load_state_file(self):
        st = load_state()
        if not st:
            return
        try:
            self.paper_balance = float(st.get("paper_balance", self.paper_balance))
            self.live_balance = float(st.get("live_balance", self.live_balance))
            # v189 FIX 4: LIVE herstellen uit de state-file mag alleen als
            # de live-gate opnieuw kiest voor LIVE (anders: gedwongen PAPER).
            if st.get("mode") in ("PAPER", "LIVE"):
                self.mode = st["mode"] if live_mode_permitted() else "PAPER"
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

            lpc = st.get("leverage_per_coin", {}) or {}
            for c, lev in lpc.items():
                try:
                    CONFIG.LEVERAGE_PER_COIN[c.upper()] = max(1, min(
                        CONFIG.MARGIN_LEVERAGE_MAX, int(lev)))
                except Exception:
                    pass
            for p in st.get("positions", []):
                p["entry_time"] = datetime.fromisoformat(p["entry_time"]) if p.get("entry_time") else ams_now()
                allowed = {f for f in Position.__dataclass_fields__}
                p = {k: v for k, v in p.items() if k in allowed}
                if not p.get("initial_size"):
                    p["initial_size"] = float(p.get("size", 0) or 0)
                if not p.get("tp3_price"):
                    p["tp3_price"] = float(p.get("tp_price", 0.0) or 0.0)
                if not p.get("initial_sl_price"):
                    p["initial_sl_price"] = float(p.get("sl_price", 0.0) or 0.0)
                position = Position(**p)
                ensure_position_tp_levels(position)
                self.positions.append(position)
            for t in st.get("closed_trades", []):
                t["entry_time"] = datetime.fromisoformat(t["entry_time"]) if t.get("entry_time") else ams_now()
                t["exit_time"] = datetime.fromisoformat(t["exit_time"]) if t.get("exit_time") else ams_now()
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
        try:
            details = self.ex.fetch_usd_balance_details()
        except Exception as e:
            details = None
            self.ex._last_balance_error = str(e)
        if details is None:
            # v198: mislukte fetch -> live_balance NOOIT op 0.0 zetten.
            # Laatste-goede equity blijft staan als fallback, zodat de
            # MIN_EQUITY-guard, sizing en het dashboard niet ten onrechte
            # 'Equity $0.00' tonen tijdens een netwerkhik.
            self.live_balance_last_error = (
                self.ex._last_balance_error or "balance fetch mislukt")
            NET_DEDUP.error(
                "balance:fetch",
                f"balance ophalen mislukt - laatste-goede equity "
                f"${self.live_balance:.2f} behouden: {self.live_balance_last_error}")
        else:
            self.live_balance_details = details
            total = float(details.get("total", 0.0))
            self.live_balance = total
            if total > 0:
                self.live_balance_last_error = ""
                if not self._balance_logged:
                    ccy = details.get("ccy", "USD")
                    log.info(f"OKX {ccy} saldo: ${total:.2f} "
                             f"(avail ${details.get('avail', 0):.2f}, "
                             f"frozen ${details.get('frozen', 0):.2f})")
                    self._balance_logged = True
            else:
                self.live_balance_last_error = self.ex._last_balance_error or ""
        self._balance_last_refresh = now
        return self.live_balance

    def get_equity(self):
        with self.lock:
            upl = sum(p.unrealized_pnl for p in self.positions)
        if self.mode == "PAPER":
            return self.paper_balance + upl
        self._refresh_balance()
        # v178.1: equity gecorrigeerd voor OKX-orphan-uPnL, zodat de
        # dagstop-check, sizing en dashboard de volledige account-equiteit
        # zien (bot-posities zitten al in upl, orphans niet).
        orphan_upl = self._okx_orphan_unrealized()
        return self.live_balance + upl + orphan_upl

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

    # -----------------------------------------------------------------
    # v178.1: OKX-posities ophalen (gecached) + normaliseren
    # -----------------------------------------------------------------
    def _fetch_okx_positions(self, force: bool = False) -> Optional[List[Dict[str, Any]]]:
        """Haal ruwe OKX SWAP-posities op, met korte cache.
        v175: None = fetch onbekend/mislukt zonder geldige cache."""
        now = time.time()
        ts, cached = self._okx_pos_cache
        if not force and (now - ts) < self.OKX_POS_CACHE_TTL:
            return cached
        try:
            res = self.ex._private("GET", "/api/v5/account/positions",
                                   params={"instType": "FUTURES"},
                                   tag="reconcile-pos")
            if not isinstance(res, dict) or res.get("code") != "0":
                log.error(f"[okx-pos] call faalde: {res}")
                # v175-fix: zonder eerder geslaagde fetch (ts==0) NOOIT een
                # lege lijst faken - None = onbekend.
                if ts <= 0:
                    return None
                return cached  # val terug op laatste bekende
            data = res.get("data", []) or []
            self._okx_pos_cache = (now, data)
            return data
        except Exception as e:
            log.error(f"[okx-pos] exceptie: {e}")
            if ts <= 0:
                return None
            return cached

    def _open_okx_positions(self) -> Optional[List[Dict[str, Any]]]:
        """Alleen posities met pos != 0. v175: None = fetch onbekend/mislukt."""
        raw = self._fetch_okx_positions()
        if raw is None:
            return None
        return [p for p in raw
                if safe_float(p.get("pos")) != 0.0]

    def _count_open_positions_okx(self) -> int:
        """Aantal werkelijke open posities op OKX (bot + orphans).
        v175: bij onbekende OKX-state conservatief het lokale aantal tellen
        (het maximum van beide telt in _can_open_new_position)."""
        try:
            open_pos = self._open_okx_positions()
            if open_pos is None:
                log.warning("[maxpos] OKX posities onbekend (fetch faalde) - "
                            "conservatief lokaal aantal gebruiken")
                return len(self.positions)
            return len(open_pos)
        except Exception as e:
            log.error(f"[maxpos] tellen faalde: {e}")
            return len(self.positions)

    def _okx_total_unrealized(self) -> float:
        """uPnL van ALLE OKX-posities (bot + orphans)."""
        try:
            open_pos = self._open_okx_positions()
            if open_pos is None:
                return 0.0
            return sum(safe_float(p.get("upl")) for p in open_pos)
        except Exception:
            return 0.0

    def _okx_orphan_unrealized(self) -> float:
        """uPnL van uitsluitend OKX-posities waar de bot GEEN lokale
        state voor heeft (dubbel-tellen van bot-posities voorkomen)."""
        try:
            with self.lock:
                local_coins = {p.coin for p in self.positions}
            open_pos = self._open_okx_positions()
            if open_pos is None:
                return 0.0
            total = 0.0
            for p in open_pos:
                coin = coin_from_inst_id(p.get("instId", ""))
                if coin and coin not in local_coins:
                    total += safe_float(p.get("upl"))
            return total
        except Exception:
            return 0.0

    def _can_open_new_position(self) -> Tuple[bool, str]:
        """Strengste van lokaal vs. OKX telt voor MAX_POSITIONS."""
        local_n = len(self.positions)
        okx_n = self._count_open_positions_okx()
        effective_n = max(local_n, okx_n)
        if effective_n >= self.cfg.MAX_POSITIONS:
            return False, (f"MAX_POSITIES bereikt: lokaal={local_n} "
                           f"OKX={okx_n} max={self.cfg.MAX_POSITIONS}")
        return True, ""

    # -----------------------------------------------------------------
    # v178.1: reconcile-debug + matching op genormaliseerde instId
    # -----------------------------------------------------------------
    def _debug_okx_positions(self):
        """Log ruwe OKX-posities vs. wat de bot verwacht (startup).

        v183 QUIET-MODE: de volledige dump alleen tonen als er een
        mismatch is EN RECONCILE_DEBUG=1 gezet is. Bij een mismatch
        zonder debug-vlag volstaat één korte warning; geen mismatch
        betekent helemaal geen output.
        """
        data = self._fetch_okx_positions(force=True)
        if data is None:
            log.warning("[reconcile-debug] OKX posities onbekend (fetch faalde)")
            data = []
        # mismatch-detectie
        okx_n = len([p for p in data if safe_float(p.get("pos")) != 0])
        if okx_n == len(self.positions):
            # v183: geen mismatch -> niets loggen
            return
        _dbg = str(_os_mod.environ.get("RECONCILE_DEBUG", "0")).strip().lower() in ("1", "true", "yes", "on")
        if not _dbg:
            log.warning(f"[reconcile-debug] MISMATCH: lokaal={len(self.positions)} "
                        f"OKX={okx_n} (zet RECONCILE_DEBUG=1 voor de volledige dump)")
            return
        log.info(f"[reconcile-debug] OKX geeft {len(data)} ruwe posities terug")
        for p in data:
            log.info(f"[reconcile-debug]   instId={p.get('instId', '?')} "
                     f"pos={p.get('pos', '?')} side={p.get('posSide', '?')} "
                     f"upl={p.get('upl', '?')}")
        for c in self.cfg.BASE_COINS:
            log.info(f"[reconcile-debug] bot verwacht {c} -> "
                     f"{self.cfg.rest_symbol(c)} "
                     f"(norm={normalize_inst_id(self.cfg.rest_symbol(c))})")
        log.warning(f"[reconcile-debug] MISMATCH: lokaal={len(self.positions)} "
                    f"OKX={okx_n}")

    def _find_okx_position_for_coin(self, coin: str) -> Optional[Dict[str, Any]]:
        """Zoek OKX-positie voor coin via genormaliseerde instId."""
        want = normalize_inst_id(self.cfg.rest_symbol(coin))
        # v175: None = onbekend -> geen match (aankoper: caller behandelt dat
        # als twijfel, niet als 'positie bestaat niet')
        open_pos = self._open_okx_positions()
        if open_pos is None:
            return None
        for p in open_pos:
            if normalize_inst_id(p.get("instId", "")) == want:
                return p
        return None

    def _check_daily_reset(self):
        today = ams_now().date()
        if today != self.day_start_date:
            with self.lock:
                self.day_start_date = today
                self.day_start_equity = (self.paper_balance
                                          if self.mode == "PAPER"
                                          else self.live_balance)
                self.realized_today = 0.0
                self.halted_for_day = False
            self.log(f"Nieuwe handelsdag (AMS) - start equity ${self.day_start_equity:.2f}")

    def _check_risk_limits(self, direction: Optional[str] = None):
        with self.lock:
            # v178.1: equity_effective (balance + bot-uPnL + orphan-uPnL)
            # i.p.v. kale balance voor de MIN_EQUITY-guard.
            eq = self.get_equity()
            if eq < self.cfg.MIN_EQUITY_USDC:
                return False, f"Equity ${eq:.2f} < MIN ${self.cfg.MIN_EQUITY_USDC:.2f}"
            if self.day_start_equity > 0:
                loss_pct = self.realized_today / self.day_start_equity
                if loss_pct <= -self.cfg.MAX_DAILY_LOSS_PCT:
                    if not self.halted_for_day:
                        self.halted_for_day = True
                        self.log(f"DAGSTOP: verlies {loss_pct*100:.2f}% "
                                 f"(limiet {self.cfg.MAX_DAILY_LOSS_PCT*100:.2f}%)")
                    return False, f"Dagverlies {loss_pct*100:.2f}%"
            if self.halted_for_day:
                return False, "Dagstop actief"
            # v178.1: strengste van lokaal vs. OKX telt (incl. orphans)
            if len(self.positions) >= self.cfg.MAX_POSITIONS:
                return False, f"Max posities ({self.cfg.MAX_POSITIONS})"
            try:
                ok, reason = self._can_open_new_position()
                if not ok:
                    return False, f"Entry geblokkeerd: {reason}"
            except Exception as e:
                log.error(f"[maxpos] OKX-telling faalde: {e}")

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
                "error": f"geen 1H data ({sym1h})",
                "price": 0.0,
            }
            return

        with self._df_cache_lock:
            self._df_cache[coin] = df_1h
            if sym1h:
                self._df_symbol_used[coin] = sym1h

        try:
            entry = analyse_entry_1h(df_1h, coin=coin)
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
                # v178.1: periodieke reconcile (max 1x per 60s)
                now_ts = time.time()
                if (now_ts - self._last_reconcile_ts) >= self.RECONCILE_INTERVAL_SEC:
                    self._last_reconcile_ts = now_ts
                    try:
                        if hasattr(self, "_reconcile_with_okx"):
                            self._reconcile_with_okx()
                        # mismatch-warning (v183: alleen bij wijziging van de toestand)
                        local_n = len(self.positions)
                        okx_n = self._count_open_positions_okx()
                        if local_n != okx_n:
                            orphans = max(0, okx_n - local_n)
                            _prev = getattr(self, "_last_mismatch_state", None)
                            if _prev != (local_n, okx_n):
                                self._last_mismatch_state = (local_n, okx_n)
                                log.warning(
                                    f"[reconcile] MISMATCH: lokaal={local_n} OKX={okx_n} "
                                    f"-> orphans={orphans}. "
                                    f"({'MAX_POSITIONS telt het maximum van beide;' if orphans else 'Let op: OKX telt lager dan lokaal; '} "
                                    f"_can_open_new_position gebruikt het strengste van beide.)")
                        else:
                            self._last_mismatch_state = None
                    except Exception as e:
                        log.error(f"[periodic-reconcile] fout: {e}")
                self.tick()
            except Exception as e:
                log.error(f"Tick fout: {e}")
                traceback.print_exc()
            time.sleep(self.cfg.LOOP_SLEEP)

    def _current_price(self, coin, df_1h):
        inst_id = self.ex.get_xperp_instid(coin)
        ws_sym = inst_id if inst_id else self.cfg.ws_symbol(coin)
        p = self.ticker.get_price(ws_sym)
        if p is not None and p > 0:
            return p
        if inst_id:
            try:
                p2 = self.ex.fetch_ticker_price(inst_id)
                if p2 is not None and p2 > 0:
                    return p2
            except Exception:
                pass
        if df_1h is not None and len(df_1h) > 0:
            return float(df_1h["close"].iloc[-1])
        return None

    def tick(self):
        self._check_daily_reset()
        self._refresh_balance()
        for coin in self.cfg.BASE_COINS:
            try:
                self._tick_coin(coin)
            except Exception as e:
                log.error(f"tick {coin}: {e}")
        if int(time.time()) % 60 < self.cfg.LOOP_SLEEP:
            save_state(self)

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
        try:
            entry = analyse_entry_1h(df_1h, coin=coin)
        except Exception as e:
            log.error(f"analyse {coin}: {e}")

        with self._df_cache_lock:
            self._analysis_cache[coin] = entry

        pos = self.get_position(coin)
        if pos is not None:
            pos.update_pnl(price)

        zones = entry.get("zones_all", []) if entry.get("ok") else []
        zone_buffer = (max(0.0, self.cfg.SMC_ZONE_PROXIMITY_ATR)
                       * max(0.0, safe_float(entry.get("atr", 0.0))))
        near_supply = nearest_smc_zone(zones, "bear", price, zone_buffer)
        near_demand = nearest_smc_zone(zones, "bull", price, zone_buffer)
        exit_zone = find_wt_exit_zone(
            pos, entry, price, zones, entry.get("atr", 0.0),
            self.cfg.SMC_ZONE_PROXIMITY_ATR)
        wt_exit = exit_zone is not None
        projected_net = None

        if wt_exit:
            try:
                projected_net = projected_net_after_fees(
                    pos, price, fee_rate=self.cfg.FEE_RATE)
            except Exception as exc:
                self.log(f"{coin}: netto PnL bij WT-zone-exit niet berekenbaar: {exc} -> houden")
            if projected_net is not None and projected_net > 0:
                self.log(f"WT-ZONE-OMKERING {coin} {pos.side} bij {exit_zone.kind}: "
                         f"netto PnL=${projected_net:.4f} -> sluiten @ "
                         f"${format_price(coin, price)}")
                self._close_position_locked(pos, price, "WT_REVERSAL_TP")
                pos = self.get_position(coin)
            else:
                self.log(f"{coin}: WT-omkering bij {exit_zone.kind}-zone maar geen "
                         f"positieve netto PnL ({projected_net}) -> houden")
                self._manage_position(pos, price, df_1h=df_1h, e=entry)
                pos = self.get_position(coin)
        elif pos is not None:
            self._manage_position(pos, price, df_1h=df_1h, e=entry)
            pos = self.get_position(coin)

        # Een nieuwe entry vereist een verse WT-kruising nabij de zone.
        long_entry = bool(entry.get("long_entry")) if entry.get("ok") else False
        short_entry = bool(entry.get("short_entry")) if entry.get("ok") else False
        if pos is not None:
            long_entry = False
            short_entry = False

        if self.mode == "LIVE" and not self.cfg.ALLOW_LIVE_SHORT:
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
            if entry.get("ok") and not long_entry and not short_entry and pos is None:
                skip_reasons.append("geen WT-kruising nabij de vereiste SMC-zone")

        with self.lock:
            if coin not in self.skip_counters:
                self.skip_counters[coin] = {}
            for r in skip_reasons:
                key = r.split("(")[0].strip()[:60]
                self.skip_counters[coin][key] = self.skip_counters[coin].get(key, 0) + 1

        entry_reason = ""
        if long_entry:
            entry_reason = "WT_PAARS_NAAR_BLAUW_DEMAND"
        elif short_entry:
            entry_reason = "WT_BLAUW_NAAR_PAARS_SUPPLY"

        self.last_tick_status[coin] = {
            "ts": time.time(),
            "price": price,
            "entry": entry,
            "has_position": pos is not None,
            "min_tp_pct": 0.0,
            "slippage": slip_now,
            "slippage_source": "dyn" if self.cfg.DYN_SLIPPAGE_ENABLED else "static",
            "roundtrip_cost_pct": roundtrip_now,
            "wt1_now": entry.get("wt1_now", 0) if entry.get("ok") else 0,
            "wt2_now": entry.get("wt2_now", 0) if entry.get("ok") else 0,
            "wt_bull": bool(entry.get("wt_bull")) if entry.get("ok") else False,
            "wt_bear": bool(entry.get("wt_bear")) if entry.get("ok") else False,
            "wt_bull_reversal_now": bool(entry.get("wt_bull_reversal_now")) if entry.get("ok") else False,
            "wt_bear_reversal_now": bool(entry.get("wt_bear_reversal_now")) if entry.get("ok") else False,
            "atr": entry.get("atr") if entry.get("ok") else None,
            "long_atr_sl": entry.get("long_atr_sl") if entry.get("ok") else None,
            "short_atr_sl": entry.get("short_atr_sl") if entry.get("ok") else None,
            "sl_source_30m": ("ZONE-SL supply+4ticks/demand-4ticks | RR 1:1.5 TP-ladder | "
                              "BE-SL + trailing | OKX OCO TP3+SL"),
            "wt_zone_exit": wt_exit,
            "wt_exit_zone": exit_zone.kind if exit_zone is not None else None,
            "wt_projected_net_pnl": projected_net,
            "near_supply_zone": near_supply is not None,
            "near_demand_zone": near_demand is not None,
            "sl_zone_30m_long": None,
            "sl_zone_30m_short": None,
            "long_entry": long_entry,
            "short_entry": short_entry,
            "entry_reason": entry_reason,
            "skip_reasons": list(skip_reasons),
            "skip_counters": dict(self.skip_counters.get(coin, {})),
            "symbol_used": sym1h or "",
            "leverage": CONFIG.get_leverage(coin),
            "risk_per_trade_pct": self.cfg.RISK_PER_TRADE_PCT,
            "risk_pct_coin": self.cfg.get_risk_pct(coin),
            "partial_tp_enabled": self.cfg.PARTIAL_TP_ENABLED,
            "max_positions": self.cfg.MAX_POSITIONS,
            "daily_stop_loss_pct": self.cfg.MAX_DAILY_LOSS_PCT,
            "cooldown_sec": 0,
            "cooldown_remaining_sec": 0,
            "last_order_error": self.last_order_error,
            "ws_price": self.ticker.get_price(
                self.ex.get_xperp_instid(coin) or self.cfg.ws_symbol(coin)
            ) or 0.0,
        }

        if not self.auto_trade:
            return
        if not long_entry and not short_entry:
            return

        direction = "LONG" if long_entry else "SHORT"
        if self._has_position(coin):
            return
        ok, _ = self._check_risk_limits(direction=direction)
        if not ok:
            return
        if not entry.get("ok"):
            return

        # entry-signature per signaal-bar voorkomt dubbele entries op de
        # zelfde bar (geen tijd-cooldown).
        sig_key = "wt_sig_ts_long" if long_entry else "wt_sig_ts_short"
        _sig = f"{direction}:{entry.get(sig_key)}"
        _sig_age = time.time() - self._last_entry_signature_ts.get(coin, 0.0)
        if (self._last_entry_signature.get(coin) == _sig
                and _sig_age < self.cfg.ENTRY_SIGNATURE_TTL_SEC):
            return

        self._open_position(coin, price, direction,
                            atr_value=entry.get("atr", 0.0),
                            entry_reason=entry_reason,
                            zones=entry.get("zones_all", []))
        if self._has_position(coin):
            self._last_entry_signature[coin] = _sig
            self._last_entry_signature_ts[coin] = time.time()
        else:
            self.log(f"skip {coin}: {direction} order niet uitgevoerd - "
                     f"signature NIET vastgezet (retry op volgende tick mogelijk)")

    def _record_skip(self, coin, msg):
        with self.lock:
            if coin not in self.last_tick_status:
                self.last_tick_status[coin] = {}
            if not isinstance(self.last_tick_status[coin], dict):
                self.last_tick_status[coin] = {}
            self.last_tick_status[coin].setdefault("skip_reasons", [])
            if msg not in self.last_tick_status[coin]["skip_reasons"]:
                self.last_tick_status[coin]["skip_reasons"].append(msg)

    def _open_position(self, coin, price, direction, atr_value=0.0,
                       leverage_override=None, force=False, entry_reason="",
                       zones=None):
        with self.lock:
            if self._has_position(coin):
                self.log(f"skip {coin}: heeft al een positie")
                self._record_skip(coin, "heeft al een positie")
                return

            if (self.mode == "LIVE" and direction == "SHORT"
                    and not self.cfg.ALLOW_LIVE_SHORT):
                self.log(f"skip {coin}: LIVE short uitgeschakeld")
                self._record_skip(coin, "LIVE short uitgeschakeld")
                return

            ok_corr, reason_corr = self._check_risk_limits(direction=direction)
            if not ok_corr and not force:
                self.log(f"skip {coin}: {reason_corr}")
                self._record_skip(coin, f"risk: {reason_corr}")
                return

            # v206: ZONE-SL als primaire SL, ATR-SL als fallback.
            # SHORT: SL boven dichtstbijzijnde supplyzone + buffer ticks
            # LONG : SL onder dichtstbijzijnde demandzone  - buffer ticks
            atr = safe_float(atr_value)
            if atr <= 0:
                df_1h, _ = fetch_df_cached_multi(
                    self.ex, coin, self.cfg.TF, self.cfg.FETCH_LIMIT)
                if df_1h is not None and len(df_1h) > 0:
                    atr = safe_float(atr_wilder(
                        df_1h["high"], df_1h["low"], df_1h["close"],
                        self.cfg.ATR_LEN).iloc[-1])
            if atr <= 0:
                msg = "ATR ontbreekt: geen SL mogelijk - entry geblokkeerd"
                self.log(f"skip {coin}: {msg}")
                self._record_skip(coin, msg)
                return

            tick = self.cfg.get_tick_size(coin)
            real_sl = None
            sl_src = ""
            entry_zone = None

            if zones and self.cfg.ZONE_SL_ENABLED:
                zone_side = "bull" if direction == "LONG" else "bear"
                zone_buffer = self.cfg.SMC_ZONE_PROXIMITY_ATR * atr
                entry_zone = nearest_smc_zone(zones, zone_side, price, zone_buffer)
                if direction == "LONG" and entry_zone is not None and entry_zone.bottom > price:
                    entry_zone = None
                if direction == "SHORT" and entry_zone is not None and entry_zone.top < price:
                    entry_zone = None
                if entry_zone is not None:
                    real_sl, entry_zone, sl_src = compute_zone_sl(
                        coin, direction, price, zones, tick_size=tick,
                        zone=entry_zone)

            # Fallback: ATR-SL als geen zone beschikbaar
            if real_sl is None:
                sl_dist = self.cfg.ATR_SL_MULT * atr
                if direction == "LONG":
                    real_sl = price - sl_dist
                else:
                    real_sl = price + sl_dist
                real_sl = quantize_price(coin, real_sl)
                if direction == "LONG" and not real_sl < price:
                    real_sl = price - tick
                if direction == "SHORT" and not real_sl > price:
                    real_sl = price + tick
                sl_src = f"ATR_{self.cfg.ATR_SL_MULT:g}x{self.cfg.ATR_LEN}"

            if real_sl <= 0:
                msg = f"SL ongeldig ({real_sl})"
                self.log(f"skip {coin}: {msg}")
                self._record_skip(coin, msg)
                return
            sl_dist_pct = abs(price - real_sl) / price if price > 0 else 0.0

            tp_levels = compute_rr_tp_levels(coin, direction, price, real_sl)
            if tp_levels is None:
                msg = "RR/TP-niveaus ongeldig: entry overgeslagen"
                self.log(f"skip {coin}: {msg}")
                self._record_skip(coin, msg)
                return
            tp1, tp2, tp = tp_levels
            tp_src = f"RR_1:{self.cfg.RR_TARGET:g}"

            # --- Sizing (risk-based, minimaal 1 contract) ---
            equity = self.get_equity()
            risk_pct = self.cfg.get_risk_pct(coin)
            lev = int(leverage_override if leverage_override is not None
                      else CONFIG.get_leverage(coin))
            lev = max(1, min(CONFIG.MARGIN_LEVERAGE_MAX, lev))
            size, notional, margin, risk_usdc, risk_after_fees, roundtrip_pct = \
                compute_size_for_risk(equity, price, real_sl, risk_pct, lev, coin)

            if size is None or size <= 0 or risk_after_fees <= 0:
                msg = "sizing mislukt (risk_after_fees <= 0 of geen geldige size)"
                key = f"{coin}:{msg}"
                last_log = self._last_sizing_skip_log.get(key, 0.0)
                if (time.time() - last_log) >= 300:
                    self._last_sizing_skip_log[key] = time.time()
                    self.log(f"skip {coin}: {msg}")
                self._record_skip(coin, msg)
                return

            if margin > equity:
                msg = (f"margin past niet: ${margin:.2f} > equity "
                       f"${equity:.2f} (lev={lev}x)")
                self.log(f"skip {coin}: {msg}")
                self._record_skip(coin, msg)
                return

            gross_loss = abs(price - real_sl) * size * CONFIG.get_contract_size(coin)
            liq = compute_liq_price(price, real_sl, direction, lev)
            liq_val = float(liq) if liq else 0.0

            inst_id = None
            order_id = ""
            algo_id = ""
            algo_clord = ""
            fill_price = price

            if self.mode == "LIVE":
                if not self.ex.apiKey:
                    msg = "LIVE mode zonder API keys"
                    self.log(f"skip {coin}: {msg}")
                    self._record_skip(coin, msg)
                    return
                inst_id = self.ex.get_xperp_instid(coin)
                if not inst_id:
                    msg = "geen X-PERP instrument gevonden"
                    self.log(f"skip {coin}: {msg}")
                    self._record_skip(coin, msg)
                    return

                lev_res = self.ex.set_leverage(
                    inst_id, lev, mgnMode=CONFIG.MARGIN_MODE, posSide="net")
                if not lev_res.get("ok"):
                    self.log(f"waarschuwing {coin}: set_leverage mislukt: {lev_res.get('error')}")

                side_okx = "buy" if direction == "LONG" else "sell"
                ores = self.ex.create_market_order(
                    inst_id, side_okx, size,
                    tdMode=CONFIG.MARGIN_MODE, posSide=None, lever=lev)
                if not ores.get("ok"):
                    msg = f"OKX market order geweigerd: {ores.get('error')}"
                    self.log(f"skip {coin}: {msg}")
                    self._record_skip(coin, msg)
                    return

                try:
                    odata = (ores.get("result") or {}).get("data") or []
                    if odata:
                        order_id = str(odata[0].get("ordId", "") or "")
                except Exception:
                    pass

                try:
                    time.sleep(0.4)
                    fill = self.ex.find_recent_fill(inst_id, side=side_okx)
                    if fill and float(fill.get("fill_px", 0) or 0) > 0:
                        fill_price = float(fill["fill_px"])
                        self.log(f"OKX entry-fill {coin}: {fill_price}")
                except Exception as e:
                    log.debug(f"entry fill ophalen {coin}: {e}")

                entry_eff = fill_price if fill_price > 0 else price
                tp_levels = compute_rr_tp_levels(coin, direction, entry_eff, real_sl)
                if tp_levels is None:
                    self.ex.close_position_market(
                        inst_id, posSide="net", mgnMode=CONFIG.MARGIN_MODE)
                    msg = "RR/TP-niveaus ongeldig na entry-fill; positie gesloten"
                    self.log(f"skip {coin}: {msg}")
                    self._record_skip(coin, msg)
                    return
                tp1, tp2, tp = tp_levels
                close_side = "sell" if direction == "LONG" else "buy"
                ares = self.ex.place_algo_oco(
                    inst_id, close_side, size, tp, real_sl,
                    tdMode=CONFIG.MARGIN_MODE, posSide="net",
                    fill_price=entry_eff)
                if ares.get("ok"):
                    try:
                        adata = (ares.get("result") or {}).get("data") or []
                        if adata:
                            algo_id = str(adata[0].get("algoId", "") or "")
                            algo_clord = str(adata[0].get("algoClOrdId", "") or "")
                    except Exception:
                        pass
                    real_sl = float(ares.get("sl_used") or real_sl)
                    tp = float(ares.get("tp_used") or tp)
                    self.log(f"OKX OCO {coin}: TP3={tp} SL={real_sl}")
                else:
                    self.log(f"waarschuwing {coin}: OKX OCO mislukt: "
                             f"{ares.get('error')} - TP/SL via bot-loop")
            else:
                entry_eff = fill_price if fill_price > 0 else price
                tp_levels = compute_rr_tp_levels(coin, direction, entry_eff, real_sl)
                if tp_levels is None:
                    msg = "RR/TP-niveaus ongeldig: entry overgeslagen"
                    self.log(f"skip {coin}: {msg}")
                    self._record_skip(coin, msg)
                    return
                tp1, tp2, tp = tp_levels

            if margin * (entry_eff / price if price > 0 else 1.0) > equity \
                    and self.mode == "LIVE" and not force:
                msg = "margin past niet (na entry-fill)"
                self.log(f"skip {coin}: {msg}")
                self._record_skip(coin, msg)
                return

            risk_pct_at_entry = gross_loss / equity if equity > 0 else 0.0
            p = Position(
                coin=coin,
                symbol=inst_id or self.cfg.rest_symbol(coin),
                side=direction,
                entry_price=entry_eff,
                size=size,
                sl_price=real_sl,
                tp_price=tp,
                tp1_price=tp1,
                tp2_price=tp2,
                tp3_price=tp,
                initial_sl_price=real_sl,
                sl_source=sl_src,
                rr=self.cfg.RR_TARGET,
                entry_time=ams_now(),
                current_price=entry_eff,
                tp_source=tp_src,
                reserved_usdc=margin,
                leverage=lev,
                margin_mode=CONFIG.MARGIN_MODE,
                liq_price=liq_val,
                margin_used_usdc=margin,
                okx_order_id=order_id,
                okx_algo_id=algo_id,
                okx_algo_clord_id=algo_clord,
                okx_last_fill_px=entry_eff,
                risk_usdc_at_entry=gross_loss,
                risk_pct_at_entry=risk_pct_at_entry,
                sl_distance_pct_at_entry=sl_dist_pct,
                slippage_assumption_pct=get_slippage(coin),
                roundtrip_cost_pct=roundtrip_pct,
                risk_usdc_after_fees=risk_after_fees,
                entry_reason=entry_reason,
                initial_size=size,
                tp_dist_pct_at_entry=(abs(tp - entry_eff) / entry_eff if entry_eff > 0 else 0.0),
                atr_at_entry=atr,
                entry_zone_kind=entry_zone.kind if entry_zone else "",
                entry_zone_top=entry_zone.top if entry_zone else 0.0,
                entry_zone_bottom=entry_zone.bottom if entry_zone else 0.0,
            )
            self.positions.append(p)
            save_state(self)

            zone_info = ""
            if entry_zone:
                zone_info = f" | ZONE={entry_zone.kind} ({entry_zone.bottom:.4f}-{entry_zone.top:.4f})"
            self.log(f"OPEN {direction} {coin} size={int(size)} "
                     f"@ ${format_price(coin, entry_eff)} | "
                     f"SL=${format_price(coin, real_sl)} ({sl_src}){zone_info} | "
                     f"TP1=${format_price(coin, tp1)} TP2=${format_price(coin, tp2)} "
                     f"TP3=${format_price(coin, tp)} | OCO=TP3+SL | "
                     f"lev={lev}x margin=${margin:.2f} risk=${gross_loss:.2f}")

    def _partial_tp_size(self, p, level):
        current = max(1, int(p.size))
        if level >= 3 or current <= 1:
            return current
        initial = max(current, int(getattr(p, "initial_size", 0) or current))
        if initial < 2:
            return 0
        if level == 1:
            if initial == 2:
                target, max_target = 1, current - 1
            elif initial == 3:
                target, max_target = 1, current - 2
            else:
                target = int(round(initial * self.cfg.PARTIAL_TP_FRACTION_1))
                max_target = current - 2
        else:
            if initial == 2:
                return current
            target = int(round(initial * self.cfg.PARTIAL_TP_FRACTION_2))
            max_target = current - 1
        if max_target < 1:
            return 0
        return max(1, min(target, max_target))

    def _place_oco_for_position_locked(self, p, inst_id, price):
        if not inst_id or p.size <= 0 or p.tp_price <= 0 or p.sl_price <= 0:
            return {"ok": False, "error": "OCO_levels_onbekend"}
        close_side = "sell" if p.side == "LONG" else "buy"
        res = self.ex.place_algo_oco(
            inst_id, close_side, int(p.size), p.tp_price, p.sl_price,
            tdMode=p.margin_mode, posSide="net", fill_price=price)
        if res.get("ok"):
            try:
                data = (res.get("result") or {}).get("data") or []
                if data:
                    p.okx_algo_id = str(data[0].get("algoId", "") or "")
                    p.okx_algo_clord_id = str(data[0].get("algoClOrdId", "") or "")
            except Exception:
                pass
        else:
            self.log(f"waarschuwing {p.coin}: OCO voor restant mislukt: "
                     f"{res.get('error')} - TP/SL via bot-loop")
        return res

    def _take_partial_tp_locked(self, p, price, level):
        ensure_position_tp_levels(p)
        tp_levels = {1: p.tp1_price, 2: p.tp2_price, 3: p.tp3_price}
        if tp_levels.get(level, 0.0) <= 0:
            return True
        if level >= 3 or int(p.size) <= 1:
            setattr(p, f"tp{level}_done", True)
            self._close_position_locked(p, price, f"TP{level}")
            return True

        close_size = self._partial_tp_size(p, level)
        if close_size <= 0:
            setattr(p, f"tp{level}_done", True)
            return True
        if close_size >= int(p.size):
            setattr(p, f"tp{level}_done", True)
            self._close_position_locked(p, price, f"TP{level}")
            return True

        inst_id = None
        if self.mode == "LIVE" and self.ex.apiKey:
            inst_id = self.ex.get_xperp_instid(p.coin)
            if not inst_id:
                self.log(f"waarschuwing {p.coin}: TP{level} overgeslagen, geen OKX-instrument")
                return False
            if p.okx_algo_id or p.okx_algo_clord_id:
                if p.okx_algo_id:
                    cres = self.ex.cancel_algo(inst_id, algoId=p.okx_algo_id)
                else:
                    cres = self.ex.cancel_algo(
                        inst_id, algoClOrdId=p.okx_algo_clord_id)
                already_done = False
                try:
                    data = (cres.get("error") or {}).get("data") or []
                    already_done = any(str(d.get("sCode")) == "51400" for d in data)
                except Exception:
                    pass
                if not cres.get("ok") and not already_done:
                    self.log(f"waarschuwing {p.coin}: TP{level} overgeslagen, "
                             f"OKX OCO annuleren mislukt: {cres.get('error')}")
                    return False
                p.okx_algo_id = ""
                p.okx_algo_clord_id = ""

            close_side = "sell" if p.side == "LONG" else "buy"
            ores = self.ex.create_market_order(
                inst_id, close_side, close_size, tdMode=p.margin_mode,
                posSide="net", lever=p.leverage, reduce_only=True)
            if not ores.get("ok"):
                self.log(f"waarschuwing {p.coin}: TP{level} partiële order mislukt: "
                         f"{ores.get('error')}")
                self._place_oco_for_position_locked(p, inst_id, price)
                return False
            try:
                time.sleep(0.4)
                fill = self.ex.find_recent_fill(
                    inst_id, side=close_side, max_age_sec=120)
                if fill and float(fill.get("fill_px", 0) or 0) > 0:
                    price = float(fill["fill_px"])
            except Exception as exc:
                log.debug(f"TP{level} fill ophalen {p.coin}: {exc}")

        contract_size = CONFIG.get_contract_size(p.coin)
        net, fees = roundtrip_net_and_fees(
            p.coin, p.side, p.entry_price, price, close_size,
            self.cfg.FEE_RATE, get_slippage(p.coin))
        gross = compute_gross_pnl(p.coin, p.side, p.entry_price, price, close_size)
        try:
            net_unrealized = gross - estimate_close_costs(p.coin, price, close_size)
        except Exception:
            net_unrealized = gross

        if self.mode == "PAPER":
            self.paper_balance += net
        else:
            self.live_balance += net
        self.realized_today += net

        initial_size = max(1, int(getattr(p, "initial_size", 0) or p.size))
        risk_share = close_size / initial_size
        closed = ClosedTrade(
            coin=p.coin, side=p.side, entry_price=p.entry_price,
            exit_price=price, size=close_size, entry_time=p.entry_time,
            exit_time=ams_now(), realized_pnl=net, fees=fees,
            exit_reason=f"TP{level}_PARTIAL", sl_source=p.sl_source, rr=p.rr,
            leverage=p.leverage, margin_mode=p.margin_mode,
            risk_usdc_at_entry=p.risk_usdc_at_entry * risk_share,
            risk_pct_at_entry=p.risk_pct_at_entry * risk_share,
            sl_distance_pct_at_entry=p.sl_distance_pct_at_entry,
            slippage_assumption_pct=p.slippage_assumption_pct,
            entry_slippage_actual_pct=p.slippage_assumption_pct,
            exit_slippage_actual_pct=get_slippage(p.coin),
            total_slippage_actual_pct=p.slippage_assumption_pct + get_slippage(p.coin),
            slippage_ratio=1.0, fees_estimated_usdc=fees,
            entry_reason=p.entry_reason, flip_age_at_entry=p.flip_age_at_entry,
            net_unrealized_at_exit=net_unrealized,
            reduce_only_close=(self.mode == "LIVE"), partial_take=True,
            fictive_sl_at_entry=p.fictive_sl_at_entry,
            entry_ref_at_setup=p.entry_ref_at_setup,
            signal_bar_offset=p.signal_bar_offset,
            tp_capped=p.tp_capped)
        self.closed_trades.append(closed)

        p.size = max(0.0, p.size - close_size)
        p.update_pnl(price)
        p.partial_count = int(getattr(p, "partial_count", 0)) + 1
        p.partial_pnl_usdc = float(getattr(p, "partial_pnl_usdc", 0.0)) + net
        setattr(p, f"tp{level}_done", True)

        if self.mode == "LIVE" and inst_id and p.size > 0:
            self._place_oco_for_position_locked(p, inst_id, price)
        self.log(f"TP{level} PARTIAL {p.coin}: sluit {close_size} contracts @ "
                 f"${format_price(p.coin, price)} | restant={int(p.size)} | "
                 f"PnL=${net:.4f}")
        save_state(self)
        return True

    def _process_tp_ladder_locked(self, p, price):
        ensure_position_tp_levels(p)
        if not self.cfg.PARTIAL_TP_ENABLED:
            levels = [(3, p.tp3_price)]
        else:
            levels = [(1, p.tp1_price), (2, p.tp2_price), (3, p.tp3_price)]
        for level, tp in levels:
            if tp <= 0 or getattr(p, f"tp{level}_done", False):
                continue
            reached = price >= tp if p.side == "LONG" else price <= tp
            if not reached:
                continue
            if not self._take_partial_tp_locked(p, price, level):
                return False
            if p not in self.positions:
                return True
        return True

    def _manage_position(self, p, price, df_1h=None, e=None):
        # v206: ZONE-SL als primaire SL-mechanisme.
        # Zone-SL wordt dwingend aangepast bij nieuwe zones.
        # BE-SL en trailing kunnen SL alleen strakker maken.
        with self.lock:
            ensure_position_tp_levels(p)
            # Zone-SL update (eerst, zodat BE/trailing darauf kunnen bouwen)
            if e and e.get("ok"):
                zones = e.get("zones_all", [])
                if zones:
                    try:
                        self._update_zone_sl_locked(p, price, zones)
                    except Exception as _zone_err:
                        log.warning(f"ZONE-SL check fout {p.coin}: {_zone_err}\n"
                                    f"{traceback.format_exc()}")

            try:
                self._ensure_breakeven_sl_locked(p, price)
            except Exception as _be_err:
                log.warning(f"BE-SL check fout {p.coin}: {_be_err}\n"
                            f"{traceback.format_exc()}")

            try:
                self._update_trailing_stop_locked(p, price)
            except Exception as _trail_err:
                log.warning(f"TRAIL check fout {p.coin}: {_trail_err}\n"
                            f"{traceback.format_exc()}")

            if p.liq_price > 0:
                if p.side == "LONG" and price <= p.liq_price:
                    self.log(f"LIQUIDATIE {p.coin} @ ${format_price(p.coin, price)}")
                    self._close_position_locked(p, price, "LIQUIDATED")
                    return
                if p.side == "SHORT" and price >= p.liq_price:
                    self.log(f"LIQUIDATIE {p.coin} @ ${format_price(p.coin, price)}")
                    self._close_position_locked(p, price, "LIQUIDATED")
                    return

            if p.side == "LONG":
                if price <= p.sl_price:
                    self._close_position_locked(p, price, "SL")
                    return
            else:
                if price >= p.sl_price:
                    self._close_position_locked(p, price, "SL")
                    return
            self._process_tp_ladder_locked(p, price)

    def _ensure_breakeven_sl_locked(self, p, price):
        """Zet de BE-SL op de winstzijde van de entry.

        LONG: SL boven entry. SHORT: SL onder entry. De buffer bevat fees,
        slippage, minimale winst en extra fill-buffer.
        """
        if not CONFIG.BE_SL_AFTER_TP1_ENABLED:
            return
        if getattr(p, "be_sl_applied", False) or getattr(p, "reduce_only", False):
            return
        # v196: trigger LOS van TP1 - zodra de prijs voldoende in onze
        # richting staat, wordt de BE-SL gezet. De BE-prijs komt uit
        # compute_breakeven_sl (fees + slippage + min-winst + extra-buffer).
        # De trigger vereist dat de prijs VOORBIJ de
        # BE-prijs staat met een buffer van
        if p.entry_price <= 0 or p.sl_price <= 0:
            return
        be_target, _improved = compute_breakeven_sl(
            p.entry_price, p.sl_price, p.side, p.coin)
        if (be_target is None or not np.isfinite(be_target)
                or be_target <= 0):
            return
        triggered = be_sl_triggered(price, be_target, p.side, p.coin)
        if not triggered:
            return
        if p.entry_price <= 0 or p.sl_price <= 0:
            return
        if getattr(p, "be_sl_pending", False):
            # vorige amend faalde; check poging-limiet
            if getattr(p, "be_sl_attempts", 0) >= CONFIG.BE_SL_MAX_ATTEMPTS:
                self.log(f"waarschuwing {p.coin}: BE-SL amend gaf op na "
                         f"{CONFIG.BE_SL_MAX_ATTEMPTS} pogingen; lokale "
                         f"sl_price blijft ${format_price(p.coin, p.sl_price)} "
                         f"(let op: de OKX-SL kan inmiddels wel trailing zijn; "
                         f"de trailing-loop maakt dat recht)")
                p.be_sl_applied = True   # lokale fallback al toegepast
                p.be_sl_pending = False
                return

        new_sl, improved = compute_breakeven_sl(
            p.entry_price, p.sl_price, p.side, p.coin)
        if not improved or new_sl <= 0:
            # oude SL was al beter of gelijk aan break-even: niks doen
            p.be_sl_applied = True
            p.be_sl_price = p.sl_price
            p.be_sl_waiting = False
            p.be_sl_wait_reason = ""
            save_state(self)
            return

        if p.side == "LONG" and new_sl <= p.entry_price:
            return
        if p.side == "SHORT" and new_sl >= p.entry_price:
            return

        # v180 GUARD 1: de SL mag NOOIT voorbij de TP komen. Als de
        # BE-vloer aan de verkeerde kant van de TP uitkomt (TP dichterbij
        # dan de vloer), vuurt de TP sowieso eerst: markeer de BE
        # definitief als overgeslagen i.p.v. eeuwig te retry-en.
        if p.tp_price > 0 and p.side == "LONG" and new_sl >= p.tp_price:
            p.be_sl_applied = True
            p.be_sl_waiting = False
            p.be_sl_wait_reason = "vloer voorbij TP - TP vuurt eerst, BE overgeslagen"
            self.log(f"info {p.coin} LONG: BE-SL overgeslagen "
                     f"(vloer ${format_price(p.coin, new_sl)} >= TP "
                     f"${format_price(p.coin, p.tp_price)}; TP vuurt eerst)")
            save_state(self)
            return
        if p.tp_price > 0 and p.side == "SHORT" and new_sl <= p.tp_price:
            p.be_sl_applied = True
            p.be_sl_waiting = False
            p.be_sl_wait_reason = "vloer voorbij TP - TP vuurt eerst, BE overgeslagen"
            self.log(f"info {p.coin} SHORT: BE-SL overgeslagen "
                     f"(vloer ${format_price(p.coin, new_sl)} <= TP "
                     f"${format_price(p.coin, p.tp_price)}; TP vuurt eerst)")
            save_state(self)
            return

        # v180 GUARD 2 ("wacht als de vloer aan de verkeerde kant van de
        # prijs ligt"): de SL moet aan de BESCHERMENDE kant van de
        # actuele prijs blijven, anders vuurt hij direct bij de volgende
        # check en verliest de positie zijn gegarandeerde min-winst.
        #   LONG : new_sl moet ONDER de prijs liggen
        #   SHORT: new_sl moet BOVEN de prijs liggen
        _eps = max(0.0002, float(CONFIG.get_tick_size(p.coin) or 0.0) / max(float(price), 1e-9))
        if p.side == "LONG" and not (new_sl < price * (1.0 - _eps)):
            p.be_sl_waiting = True
            p.be_sl_wait_reason = (
                f"wacht: vloer ${format_price(p.coin, new_sl)} ligt boven/te dicht "
                f"bij prijs ${format_price(p.coin, price)} (TP1 te dichtbij); "
                f"BE zodra prijs boven de vloer komt")
            return  # wachten; volgende cycle opnieuw proberen
        if p.side == "SHORT" and not (new_sl > price * (1.0 + _eps)):
            p.be_sl_waiting = True
            p.be_sl_wait_reason = (
                f"wacht: vloer ${format_price(p.coin, new_sl)} ligt onder/te dicht "
                f"bij prijs ${format_price(p.coin, price)} (SHORT-crash-gevaar); "
                f"BE zodra prijs onder de vloer komt")
            return  # wachten; volgende cycle opnieuw proberen
        p.be_sl_waiting = False
        p.be_sl_wait_reason = ""

        if self.mode == "LIVE" and self.ex.apiKey:
            inst_id = self.ex.get_xperp_instid(p.coin)
            if inst_id and p.okx_algo_id:
                close_side = "sell" if p.side == "LONG" else "buy"
                res = self.ex.amend_algo(inst_id, p.okx_algo_id,
                                         new_sl=new_sl, close_side=close_side)
                if res.get("ok"):
                    p.be_sl_applied = True
                    p.be_sl_pending = False
                    p.be_sl_price = new_sl
                    p.sl_price = new_sl
                    p.be_sl_attempts = 0
                    self.log(f"BE-SL {p.coin} {p.side}: SL -> ${format_price(p.coin, new_sl)} "
                             f"(fees + slippage + min-winst + extra-buffer; okx amend OK)")
                    save_state(self)
                else:
                    p.be_sl_pending = True
                    p.be_sl_attempts = getattr(p, "be_sl_attempts", 0) + 1
                    self.log(f"waarschuwing {p.coin}: BE-SL amend mislukt "
                             f"(poging {p.be_sl_attempts}/{CONFIG.BE_SL_MAX_ATTEMPTS}): "
                             f"{res.get('error')} - retry volgende cycle")
                return
            elif inst_id and not p.okx_algo_id:
                # geen algo-id bekend: probeer te vinden en dan te amend-en
                algo = self.ex.find_algo_for_inst(inst_id)
                if algo and algo.get("algoId"):
                    p.okx_algo_id = algo.get("algoId")
                    return  # amend in de volgende cyclus
                p.be_sl_pending = True
                p.be_sl_attempts = getattr(p, "be_sl_attempts", 0) + 1
                return

        # PAPER (of LIVE zonder exchange): direct lokaal bijwerken
        p.be_sl_applied = True
        p.be_sl_pending = False
        p.be_sl_price = new_sl
        p.sl_price = new_sl
        self.log(f"BE-SL {p.coin} {p.side}: SL -> ${format_price(p.coin, new_sl)} "
                 f"(fees + slippage + min-winst + extra-buffer)")
        save_state(self)

    def _update_trailing_stop_locked(self, p, price):
        """v179: trailing stop met gegarandeerde minimale-winst-vloer.

        WERKING:
        - v189: activatie na TRAILING_ACTIVATION_R * entry-risico (1R+),
          wordt de piek (beste prijs) bijgehouden.
        - De SL volgt de piek met TRAILING_ATR_MULT x 1H-ATR afstand
          en wordt NOOIT slechter (alleen strakker aangaan).
        - De SL komt nooit onder/boven het gegarandeerde min-profit
          break-even niveau -> elke trailing-exit is nettowinst.
        - STAPSGEWIJS: alleen verplaatsen als de nieuwe SL tenminste
          TRAILING_STOP_MIN_STEP_PCT van entry verbetert (geen amend-spam).
        - LIVE: amend op de OKX algo-order; lokaal pas bijwerken als het
          amend lukt (met retry volgende cyclus). Zonder algo-id wordt
          de SL lokaal gevolgd door de bot-loop.
        - PAPER: lokaal sl_price wordt direct bijgewerkt.
        """
        if not self.cfg.TRAILING_STOP_ENABLED:
            return
        if getattr(p, "reduce_only", False):
            return
        if p.entry_price <= 0 or p.sl_price <= 0:
            return
        if p.size <= 0 or price is None or price <= 0:
            return

        # v189 FIX 2: 1H-schaal. Activatie in R-multiples (winst >=
        # TRAILING_ACTIVATION_R * entry-risico), afstand in 1H-ATR.
        act_r = self.cfg.TRAILING_ACTIVATION_R
        min_step = self.cfg.TRAILING_STOP_MIN_STEP_PCT

        profit_pct = (((price - p.entry_price) / p.entry_price)
                      if p.side == "LONG"
                      else ((p.entry_price - price) / p.entry_price))

        # risico bij entry (per unit, als fractie van de entry-prijs)
        risk_frac = safe_float(getattr(p, "sl_distance_pct_at_entry", 0.0))
        if risk_frac <= 0:
            risk_frac = abs(p.entry_price - p.sl_price) / p.entry_price \
                if (p.entry_price > 0 and p.sl_price > 0) else 0.0
        if risk_frac <= 0:
            return

        profit_r = profit_pct / risk_frac
        if profit_r < act_r:
            return

        # trailing-afstand: TRAILING_ATR_MULT x 1H-ATR bij entry,
        # fallback = de originele SL-afstand (≈1R op de 1H)
        atr_entry = safe_float(getattr(p, "atr_at_entry", 0.0))
        if atr_entry > 0:
            dist_abs = self.cfg.TRAILING_ATR_MULT * atr_entry
        else:
            dist_abs = risk_frac * p.entry_price
        if dist_abs <= 0:
            return

        # piek bijhouden (beste prijs sinds activatie)
        peak = getattr(p, "trailing_peak_price", 0.0) or 0.0
        if p.side == "LONG":
            peak = max(peak, price)
        else:
            peak = min(peak, price) if peak > 0 else price
        p.trailing_peak_price = peak

        # gegarandeerde vloer: break-even + minimale nettowinst
        floor_sl = compute_guaranteed_floor_sl(p.entry_price, p.side, p.coin)
        if floor_sl is None or floor_sl <= 0:
            return

        # kandidaat trailing-SL vanuit de piek (v189: vaste afstand in prijs-
        # eenheden = TRAILING_ATR_MULT x 1H-ATR, niet meer een % van de piek)
        if p.side == "LONG":
            candidate = peak - dist_abs
            tick = self.cfg.get_tick_size(p.coin)
            if tick > 0:
                # rond naar BOVEN: de vloer mag nooit door afronding wegvallen
                candidate = tick * np.ceil(candidate / tick)
            if p.tp_price > 0 and candidate >= p.tp_price:
                return  # TP vuurt eerst; nooit in/voorbij de TP slepen
            new_sl = max(floor_sl, candidate)
            if new_sl <= p.sl_price:
                return
            if (new_sl - p.sl_price) < p.entry_price * min_step:
                return  # stapgrootte nog niet bereikt (geen amend-spam)
        else:
            candidate = peak + dist_abs
            tick = self.cfg.get_tick_size(p.coin)
            if tick > 0:
                # rond naar BENEDEN
                candidate = tick * np.floor(candidate / tick)
            if p.tp_price > 0 and candidate <= p.tp_price:
                return
            new_sl = min(floor_sl, candidate)
            if new_sl >= p.sl_price:
                return
            if (p.sl_price - new_sl) < p.entry_price * min_step:
                return

        # v180 GUARD: de SL moet aan de BESCHERMENDE kant van de actuele
        # prijs blijven (LONG: onder de prijs; SHORT: boven de prijs).
        # Zoniet ("vloer aan de verkeerde kant van de prijs"): WACHTEN.
        # Dit voorkomt de SHORT-crash waarbij de SL direct onder/ op de
        # actuele prijs kwam te liggen en de positie instant sloot.
        _eps = max(0.0002, float(CONFIG.get_tick_size(p.coin) or 0.0) / max(float(price), 1e-9))
        if p.side == "LONG" and new_sl >= price * (1.0 - _eps):
            return  # wachten: vloer/candidate ligt boven of te dicht bij de prijs
        if p.side == "SHORT" and new_sl <= price * (1.0 + _eps):
            return  # wachten: vloer/candidate ligt onder of te dicht bij de prijs

        # SL mag nooit voorbij een (handmatige) TP komen
        if p.tp_price > 0 and p.side == "LONG" and new_sl >= p.tp_price:
            return
        if p.tp_price > 0 and p.side == "SHORT" and new_sl <= p.tp_price:
            return

        if self.mode == "LIVE" and self.ex.apiKey:
            inst_id = self.ex.get_xperp_instid(p.coin)
            if inst_id and p.okx_algo_id:
                close_side = "sell" if p.side == "LONG" else "buy"
                res = self.ex.amend_algo(inst_id, p.okx_algo_id,
                                         new_sl=new_sl, close_side=close_side)
                if res.get("ok"):
                    p.sl_price = new_sl
                    p.trailing_sl_price = new_sl
                    p.trailing_active = True
                    self.log(f"TRAIL {p.coin} {p.side}: SL -> "
                             f"${format_price(p.coin, new_sl)} "
                             f"(peak=${format_price(p.coin, peak)}, "
                             f"vloer=${format_price(p.coin, floor_sl)}; "
                             f"okx amend OK)")
                    CHART_RENDERER.invalidate(p.coin)
                    save_state(self)
                else:
                    # geen desync: lokale SL pas bijwerken als amend lukt;
                    # volgende cyclus probeert het opnieuw
                    log.debug(f"TRAIL amend mislukt {p.coin}: {res.get('error')}")
                return
            elif inst_id and not p.okx_algo_id:
                algo = self.ex.find_algo_for_inst(inst_id)
                if algo and algo.get("algoId"):
                    p.okx_algo_id = algo.get("algoId")
                    return  # amend in de volgende cyclus

        # PAPER (of LIVE zonder exchange/algo-id): lokaal bijwerken
        p.sl_price = new_sl
        p.trailing_sl_price = new_sl
        p.trailing_active = True
        self.log(f"TRAIL {p.coin} {p.side}: SL -> ${format_price(p.coin, new_sl)} "
                 f"(peak=${format_price(p.coin, peak)}, "
                 f"vloer=${format_price(p.coin, floor_sl)} = fees + slippage + min-winst + extra-buffer)")
        save_state(self)

    def _update_zone_sl_locked(self, p, price, zones):
        """v206: Zone-gebaseerde SL dynamic adjustment.

        SHORT: SL moet boven de dichtstbijzijnde supplyzone + buffer ticks liggen.
        LONG : SL moet onder de dichtstbijzijnde demandzone  - buffer ticks liggen.

        Bij een NIEUWE zone (of als de nearest zone verandert) wordt de SL
        DWINGEND aangepast, ook als dit de SL wijder maakt.
        BE-SL en trailing kunnen de SL alleen strakker maken, niet wijder
        dan het zone-niveau.
        """
        if not self.cfg.ZONE_SL_ENABLED:
            return
        if p.entry_price <= 0 or price is None or price <= 0:
            return
        if not zones:
            return

        tick = self.cfg.get_tick_size(p.coin)
        new_sl, zone, src = compute_zone_sl(
            p.coin, p.side, price, zones, tick_size=tick)
        if new_sl is None:
            return  # geen zone beschikbaar, behoud huidige SL

        # Guard: SL moet aan de beschermende kant van de prijs blijven
        if p.side == "LONG" and new_sl >= price:
            return
        if p.side == "SHORT" and new_sl <= price:
            return

        # Check of de zone is veranderd t.o.v. de laatste bekende zone
        zone_changed = (
            abs(getattr(p, "zone_sl_last_top", 0.0) - zone.top) > tick
            or abs(getattr(p, "zone_sl_last_bottom", 0.0) - zone.bottom) > tick
            or getattr(p, "zone_sl_last_kind", "") != zone.kind
        )

        # SL moet dwingend worden aangepast als:
        # 1. De zone is veranderd, OF
        # 2. De huidige SL niet overeenkomt met zone +/- buffer
        expected_sl = new_sl
        sl_matches_zone = abs(p.sl_price - expected_sl) <= tick

        if not zone_changed and sl_matches_zone:
            return  # geen wijziging nodig

        # BE-SL en trailing mogen SL alleen strakker maken.
        # Zone-SL is de basis; als BE/trailing een strakker niveau hebben,
        # behouden we dat. Anders gaan we naar het zone-niveau.
        if p.side == "LONG":
            # Voor LONG: SL mag niet lager dan zone-niveau (wijder)
            # als BE/trailing al strakker staat, behouden we die.
            if p.sl_price > expected_sl and getattr(p, "be_sl_applied", False):
                return  # BE-SL is strakker, behouden
            if p.sl_price > expected_sl and getattr(p, "trailing_active", False):
                return  # trailing is strakker, behouden
        else:  # SHORT
            if p.sl_price < expected_sl and getattr(p, "be_sl_applied", False):
                return
            if p.sl_price < expected_sl and getattr(p, "trailing_active", False):
                return

        # Dwingen: SL aanpassen naar zone-niveau
        old_sl = p.sl_price
        p.sl_price = new_sl
        p.zone_sl_last_top = zone.top
        p.zone_sl_last_bottom = zone.bottom
        p.zone_sl_last_kind = zone.kind
        p.sl_source = src

        # OKX amend als LIVE
        if self.mode == "LIVE" and self.ex.apiKey:
            inst_id = self.ex.get_xperp_instid(p.coin)
            if inst_id and p.okx_algo_id:
                close_side = "sell" if p.side == "LONG" else "buy"
                res = self.ex.amend_algo(inst_id, p.okx_algo_id,
                                         new_sl=new_sl, close_side=close_side)
                if res.get("ok"):
                    self.log(f"ZONE-SL {p.coin} {p.side}: SL -> "
                             f"${format_price(p.coin, new_sl)} "
                             f"({zone.kind} {zone.bottom:.4f}-{zone.top:.4f}, "
                             f"buffer={self.cfg.ZONE_SL_BUFFER_TICKS}t; "
                             f"okx amend OK)")
                    CHART_RENDERER.invalidate(p.coin)
                    save_state(self)
                else:
                    # local revert bij mislukte amend
                    p.sl_price = old_sl
                    log.warning(f"ZONE-SL amend mislukt {p.coin}: {res.get('error')}")
                return
            elif inst_id and not p.okx_algo_id:
                algo = self.ex.find_algo_for_inst(inst_id)
                if algo and algo.get("algoId"):
                    p.okx_algo_id = algo.get("algoId")
                    return  # amend in volgende cyclus

        # PAPER of LIVE zonder algo: lokaal bijwerken
        self.log(f"ZONE-SL {p.coin} {p.side}: SL -> ${format_price(p.coin, new_sl)} "
                 f"({zone.kind} {zone.bottom:.4f}-{zone.top:.4f}, "
                 f"buffer={self.cfg.ZONE_SL_BUFFER_TICKS}t)")
        CHART_RENDERER.invalidate(p.coin)
        save_state(self)

    def _close_position_locked(self, p, price, reason):
        # identiek aan v173; voeg tp_capped toe aan ClosedTrade
        if p not in self.positions:
            return


        contract_size = CONFIG.get_contract_size(p.coin)
        net_at_exit = getattr(p, "net_unrealized_pnl", 0.0)
        is_reduce_only = bool(getattr(p, "reduce_only", False))

        if self.mode == "LIVE" and self.ex.apiKey and reason != "RECONCILE_EXTERNAL":
            inst_id = self.ex.get_xperp_instid(p.coin)
            if inst_id:
                # v174-FIX: reden "TP"/"SL" betekent niet automatisch dat het
                # OKX-algo-orders de afsluiting uitvoerde (bot-side TP/SL en
                # TP-cap triggeren eerder). Eerst algo annuleren, daarna
                # controleren of de OKX-positie nog echt open is en zo nodig
                # sluiten. Anders blijft de positie op OKX staan, her-adopteert
                # de reconcile die elke cycle opnieuw (de TP-close-loop/dubbele
                # ADOPTED trades uit de v174-logs).
                if p.okx_algo_id:
                    cres = self.ex.cancel_algo(inst_id, algoId=p.okx_algo_id)
                    if not cres.get("ok"):
                        err = cres.get("error")
                        # v45a: 51400 = order al filled/canceled/bestaat niet:
                        # onschuldig, als info loggen in plaats van warning
                        already_done = False
                        try:
                            data = (err or {}).get("data") or []
                            already_done = any(
                                str(d.get("sCode")) == "51400" for d in data)
                        except Exception:
                            already_done = False
                        if already_done:
                            log.info(f"[cancel-algo] {p.coin}: algo was al "
                                     f"filled/canceled (OKX 51400), geen actie nodig")
                        else:
                            self.log(f"waarschuwing {p.coin}: cancel algo mislukt: {cres}")
                elif p.okx_algo_clord_id:
                    self.ex.cancel_algo(inst_id, algoClOrdId=p.okx_algo_clord_id)

                # Is er op OKX nog echt een open positie?
                okx_still_open = False
                try:
                    okx_still_open = self.ex.get_position_row(inst_id) is not None
                except Exception as e:
                    log.error(f"{p.coin}: check open OKX-positie fout: {e}")
                    # twijfelgeval: dichterbij sluiten is veiliger dan latere
                    # positie laten staan
                    okx_still_open = True

                if okx_still_open:
                    close_res = self.ex.close_position_market(
                        inst_id, posSide="net", mgnMode=p.margin_mode
                    )
                    if not close_res.get("ok"):
                        self.log(f"waarschuwing {p.coin}: close-position mislukt: "
                                 f"{close_res} - fallback reduce-only market order")
                        if p.side == "LONG":
                            self.ex.create_market_order(
                                inst_id, "sell", p.size,
                                tdMode=p.margin_mode, posSide="net",
                                lever=p.leverage, reduce_only=True)
                        else:
                            self.ex.create_market_order(
                                inst_id, "buy", p.size,
                                tdMode=p.margin_mode, posSide="net",
                                lever=p.leverage, reduce_only=True)

                close_side = "sell" if p.side == "LONG" else "buy"
                try:
                    time.sleep(0.4)
                    # v174-fix: alleen fills van na het sluitingsmoment (max
                    # 2 min oud) accepteren - geen stale fills meer als
                    # fictieve exittyprijs.
                    fill = self.ex.find_recent_fill(inst_id, side=close_side,
                                                    max_age_sec=120)
                    if fill and fill.get("fill_px", 0) > 0:
                        price = float(fill["fill_px"])
                        self.log(f"OKX exit-fill {p.coin}: {price}")
                    else:
                        self.log(f"info {p.coin}: geen verse OKX exit-fill -> "
                                 f"marktprijs ${format_price(p.coin, price)} gebruiken")
                except Exception as e:
                    log.debug(f"exit fill ophalen {p.coin}: {e}")

        exit_slip_actual = 0.0
        entry_slip_actual = 0.0
        try:
            exit_slip_actual = get_slippage(p.coin)
            entry_slip_actual = p.slippage_assumption_pct
        except Exception:
            pass

        total_slip_actual = entry_slip_actual + exit_slip_actual
        slip_assumption_roundtrip = 2 * p.slippage_assumption_pct
        slip_ratio = (total_slip_actual / slip_assumption_roundtrip) \
            if slip_assumption_roundtrip > 0 else 1.0

        slip = get_slippage(p.coin)
        notional = p.entry_price * p.size * contract_size
        net, fees = roundtrip_net_and_fees(
            p.coin, p.side, p.entry_price, price, p.size,
            self.cfg.FEE_RATE, slip)

        if self.mode == "PAPER":
            self.paper_balance += net
        else:
            self.live_balance += net
        self.realized_today += net

        fees_estimated = (notional * (self.cfg.FEE_RATE + p.slippage_assumption_pct)
                          + price * p.size * contract_size * (self.cfg.FEE_RATE + p.slippage_assumption_pct))

        closed = ClosedTrade(
            coin=p.coin, side=p.side, entry_price=p.entry_price,
            exit_price=price, size=p.size, entry_time=p.entry_time,
            exit_time=ams_now(), realized_pnl=net,
            fees=fees, exit_reason=reason, sl_source=p.sl_source, rr=p.rr,
            leverage=p.leverage, margin_mode=p.margin_mode,
            risk_usdc_at_entry=p.risk_usdc_at_entry,
            risk_pct_at_entry=p.risk_pct_at_entry,
            sl_distance_pct_at_entry=p.sl_distance_pct_at_entry,
            slippage_assumption_pct=p.slippage_assumption_pct,
            entry_slippage_actual_pct=entry_slip_actual,
            exit_slippage_actual_pct=exit_slip_actual,
            total_slippage_actual_pct=total_slip_actual,
            slippage_ratio=slip_ratio,
            fees_estimated_usdc=fees_estimated,
            entry_reason=p.entry_reason,
            flip_age_at_entry=p.flip_age_at_entry,
            net_unrealized_at_exit=net_at_exit,
            reduce_only_close=is_reduce_only,
            fictive_sl_at_entry=getattr(p, "fictive_sl_at_entry", 0.0),
            entry_ref_at_setup=getattr(p, "entry_ref_at_setup", 0.0),
            signal_bar_offset=getattr(p, "signal_bar_offset", 0),
            tp_capped=getattr(p, "tp_capped", False),           # v174
        )
        self.closed_trades.append(closed)
        self.positions.remove(p)
        self._last_close_ts[p.coin] = time.time()

        risk_txt = ""
        if p.risk_pct_at_entry > 0:
            risk_txt = f" | netto-risk {p.risk_pct_at_entry*100:.2f}%"

        slip_diag = ""
        if slip_assumption_roundtrip > 0:
            slip_diag = f" | slip: aanname {slip_assumption_roundtrip*100:.3f}% " \
                        f"werkelijk {total_slip_actual*100:.3f}% " \
                        f"(ratio {slip_ratio:.2f}x)"

        adopted_txt = " | ADOPTED" if getattr(p, "adopted_from_okx", False) else ""
        ro_txt = " | REDUCE-ONLY" if is_reduce_only else ""
        cap_txt = f" | TP-CAPPED ({getattr(p, 'tp_cap_reason', '')})" if getattr(p, "tp_capped", False) else ""

        self.log(f"{reason} CLOSE {p.coin} @ ${format_price(p.coin, price)} | "
                 f"PnL=${net:.4f}{risk_txt}{slip_diag}{adopted_txt}{ro_txt}{cap_txt}")

        if slip_assumption_roundtrip > 0 and slip_ratio > 1.3:
            self.log(f"waarschuwing {p.coin}: werkelijke slippage {slip_ratio:.2f}x hoger "
                     f"dan aanname")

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
            return self.mode
        if mode == self.mode:
            return self.mode

        with self.lock:
            if self.positions:
                n = len(self.positions)
                self.log(f"Mode switch naar {mode}: {n} open positie(s) worden gesloten")
                for p in list(self.positions):
                    try:
                        price = p.current_price or p.entry_price
                        self._close_position_locked(p, price, f"MODE_SWITCH_{mode}")
                    except Exception as e:
                        self.log(f"Fout bij sluiten {p.coin}: {e}")

            old = self.mode
            self.mode = mode

            if mode == "LIVE":
                self._refresh_balance(force=True)
                self.log(f"Mode: {old} -> LIVE | OKX USD saldo: ${self.live_balance:.2f}")
            else:
                self.log(f"Mode: {old} -> PAPER | paper balans: ${self.paper_balance:.2f}")

            self._reset_daily_stop()

            save_state(self)
            return self.mode

    def toggle_auto(self):
        with self.lock:
            self.auto_trade = not self.auto_trade
        save_state(self)
        return self.auto_trade

    def set_leverage(self, coin, lev):
        lev = CONFIG.set_leverage(coin, lev)
        self.log(f"leverage {coin} -> {lev}x")
        if self.mode == "LIVE" and self.ex.apiKey and lev > 1:
            inst_id = self.ex.get_xperp_instid(coin)
            if inst_id:
                res = self.ex.set_leverage(inst_id, lev, CONFIG.MARGIN_MODE, posSide="net")
                if not res.get("ok"):
                    self.log(f"OKX set-leverage mislukt voor {coin}: {res}")
                else:
                    self.log(f"OKX set-leverage OK voor {coin} ({lev}x {CONFIG.MARGIN_MODE})")
                    with self.lock:
                        self._leverage_synced[coin] = lev
        save_state(self)
        return lev

    def update_position_sl_tp(self, coin, sl, tp):
        with self.lock:
            p = self.get_position(coin)
            if p is None:
                return False
            changed = False
            if sl is not None and sl > 0:
                p.sl_price = quantize_price(coin, float(sl)); changed = True
            if tp is not None and tp > 0:
                p.tp_price = quantize_price(coin, float(tp))
                p.tp3_price = p.tp_price
                derived = tp_levels_from_reward(
                    coin, p.side, p.entry_price, abs(p.tp_price - p.entry_price))
                if derived:
                    p.tp1_price, p.tp2_price, p.tp3_price = derived
                    p.tp_price = p.tp3_price
                changed = True
            if changed:
                self.log(f"SL/TP {coin} -> SL ${format_price(coin, p.sl_price)} "
                         f"TP ${format_price(coin, p.tp_price)}")
                if p.leverage > 1:
                    liq = compute_liq_price(p.entry_price, p.sl_price, p.side, p.leverage)
                    p.liq_price = float(liq) if liq else 0.0

                if (self.mode == "LIVE" and self.ex.apiKey and p.okx_algo_id):
                    inst_id = self.ex.get_xperp_instid(coin)
                    if inst_id:
                        close_side = "sell" if p.side == "LONG" else "buy"
                        res = self.ex.amend_algo(
                            inst_id, p.okx_algo_id,
                            new_tp=p.tp_price if tp is not None else None,
                            new_sl=p.sl_price if sl is not None else None,
                            close_side=close_side,
                        )
                        if not res.get("ok") and res.get("error") == "amend_skipped_wrong_side":
                            self.log(f"SL/TP {coin} NIET gezet: prijs aan verkeerde "
                                     f"kant van de actuele last price ({res.get('last')})")
                        elif not res.get("ok"):
                            self.log(f"OKX amend_algo (SL/TP) niet toegepast: {res}")
                CHART_RENDERER.invalidate(coin)
                save_state(self)
            return changed

    def update_position_price(self, coin, entry):
        with self.lock:
            p = self.get_position(coin)
            if p is None or entry is None or entry <= 0:
                return False
            p.entry_price = float(entry)
            if p.leverage > 1:
                liq = compute_liq_price(p.entry_price, p.sl_price, p.side, p.leverage)
                p.liq_price = float(liq) if liq else 0.0
            CHART_RENDERER.invalidate(coin)
            save_state(self)
            return True

    def manual_open(self, coin, direction, leverage_override=None):
        with self.lock:
            if self._has_position(coin):
                return
            if (self.mode == "LIVE" and direction == "SHORT"
                    and not self.cfg.ALLOW_LIVE_SHORT):
                self.log(f"LIVE short uitgeschakeld voor {coin}")
                return

        df_1h, _ = fetch_df_cached_multi(self.ex, coin, self.cfg.TF, self.cfg.FETCH_LIMIT)
        if df_1h is None or len(df_1h) < CONFIG.CHART_MIN_RENDER_ROWS:
            return
        price = self._current_price(coin, df_1h)
        if price is None:
            return

        # v206: handmatige entry gebruikt zone-SL met ATR fallback
        atr_val = safe_float(atr_wilder(
            df_1h["high"], df_1h["low"], df_1h["close"],
            self.cfg.ATR_LEN).iloc[-1])
        zones = smc_lite_zones_compute(
            df_1h, swing_len=self.cfg.SMC_SWING_LEN,
            hist_keep=self.cfg.SMC_HIST_KEEP,
            box_width=self.cfg.SMC_BOX_WIDTH,
            atr_len=self.cfg.SMC_ATR_LEN,
            overlap_mult=self.cfg.SMC_OVERLAP_ATR_MULT, coin=coin)

        self._open_position(coin, price, direction, atr_value=atr_val,
                            leverage_override=leverage_override,
                            force=True, entry_reason="MANUAL",
                            zones=zones)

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
                            analysis = analyse_entry_1h(df, coin=coin)
                            with self._df_cache_lock:
                                self._analysis_cache[coin] = analysis
                        except Exception:
                            pass
            except Exception as e:
                log.error(f"chart fetch {coin}: {e}")

        if force_refresh:
            CHART_RENDERER.invalidate(coin)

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

            slip_ratios = [t.slippage_ratio for t in self.closed_trades
                           if t.slippage_ratio > 0]
            avg_slip_ratio = (sum(slip_ratios) / len(slip_ratios)) if slip_ratios else 0.0

            partial_takes = sum(1 for t in self.closed_trades
                                if getattr(t, "partial_take", False))
            reduce_only_closes = sum(1 for t in self.closed_trades
                                     if getattr(t, "reduce_only_close", False))
            tp_capped_closes = sum(1 for t in self.closed_trades
                                   if getattr(t, "tp_capped", False))

            positions_snapshot = [asdict(p) for p in self.positions]
            closed_snapshot = [asdict(t) for t in self.closed_trades]
            logs_snapshot = list(self.log_lines[-80:])
            lev_snapshot = dict(CONFIG.LEVERAGE_PER_COIN)
            reconcile = dict(self.reconcile_report)

        return {
            "running": self.running,
            "mode": self.mode,
            "paper_mode": self.mode == "PAPER",
            "auto_trade": self.auto_trade,
            "balance": self.balance,
            "paper_balance": self.paper_balance,
            "live_balance": self.live_balance,
            "live_balance_details": dict(self.live_balance_details),
            "live_balance_last_error": self.live_balance_last_error,
            "balance_last_refresh": self._balance_last_refresh,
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
                "avg_slippage_ratio": avg_slip_ratio,
                "partial_takes": partial_takes,
                "reduce_only_closes": reduce_only_closes,
                "tp_capped_closes": tp_capped_closes,          # v174
            },
            "last_tick": self.last_tick_status,
            "logs": logs_snapshot,
            "leverage_per_coin": lev_snapshot,
            "margin_max": CONFIG.MARGIN_LEVERAGE_MAX,
            "dyn_slippage_snapshot": DYN_SLIPPAGE.snapshot(),
            "last_order_error": self.last_order_error,
            "xperp_instruments": self.ex._xperp_instruments,
            "contract_sizes": dict(self.ex._contract_sizes),
            "ws_symbols": self._ws_symbols,
            "api_keys_valid": API_KEYS_VALID,
            "active_rest_base": self.ex._get_base(),
            "reconcile_report": reconcile,
            "entry_config": {
                "exchange": f"OKX X-Perps - regio {OKX_REGION}",
                "timezone": "Europe/Amsterdam",
                "quote": self.cfg.QUOTE,
                "mode": "X-PERPS (FUTURES) - 1H WaveTrend entry/exit - max 10x",
                "timeframe": self.cfg.TF,
                "paper_start_usdc": self.cfg.PAPER_START_USDC,
                "allow_live_short": self.cfg.ALLOW_LIVE_SHORT,
                "allow_live_margin": self.cfg.ALLOW_LIVE_MARGIN,
                "margin_mode": self.cfg.MARGIN_MODE,
                "wt_channel_len": self.cfg.WT_CHANNEL_LEN,
                "wt_avg_len": self.cfg.WT_AVG_LEN,
                "atr_sl_mult": self.cfg.ATR_SL_MULT,
                "atr_len": self.cfg.ATR_LEN,
                "risk_reward": self.cfg.RR_TARGET,
                "tp1_target_pct": self.cfg.TP_TARGET_PCT[0],
                "tp2_target_pct": self.cfg.TP_TARGET_PCT[1],
                "tp3_target_pct": self.cfg.TP_TARGET_PCT[2],
                "partial_tp_enabled": self.cfg.PARTIAL_TP_ENABLED,
                "fee_rate": self.cfg.FEE_RATE,
                "min_net_profit_pct": self.cfg.MIN_NET_PROFIT_PCT,
                "profit_margin_pct": self.cfg.PROFIT_MARGIN_PCT,
                "risk_per_trade_pct": self.cfg.RISK_PER_TRADE_PCT,
                "risk_per_trade_pct_per_coin": dict(self.cfg.RISK_PER_TRADE_PCT_PER_COIN),
                "max_positions": self.cfg.MAX_POSITIONS,
                "daily_stop_loss_pct": self.cfg.MAX_DAILY_LOSS_PCT,
                "reset_daily_stop_on_start": self.cfg.RESET_DAILY_STOP_ON_START,
                "only_one_direction": self.cfg.ONLY_ONE_DIRECTION_AT_A_TIME,
                "correlation_max_same_direction": self.cfg.CORRELATION_MAX_SAME_DIRECTION,
                "sl_mode": ("ZONE-SL supply+4ticks/demand-4ticks | RR 1:1.5 TP-ladder | "
                            "BE+MIN-WINST-SL | TRAILING STOP | WT-zone-exit bij netto PnL > 0"),
                "be_sl_after_tp1_enabled": self.cfg.BE_SL_AFTER_TP1_ENABLED,
                "be_sl_extra_buffer_pct": self.cfg.BE_SL_EXTRA_BUFFER_PCT,
                "be_trigger_before_tp1": self.cfg.BE_TRIGGER_BEFORE_TP1,
                "be_sl_min_profit_guaranteed_pct": (self.cfg.MIN_NET_PROFIT_PCT
                                                     + self.cfg.PROFIT_MARGIN_PCT
                                                     + (self.cfg.MIN_NET_PROFIT_PCT if self.cfg.BE_SL_INCLUDE_PROFIT_MARGIN else 0.0)),
                "trailing_stop_enabled": self.cfg.TRAILING_STOP_ENABLED,
                "trailing_activation_r": self.cfg.TRAILING_ACTIVATION_R,
                "trailing_atr_mult": self.cfg.TRAILING_ATR_MULT,
                "trailing_min_step_pct": self.cfg.TRAILING_STOP_MIN_STEP_PCT,
                "trading_mode_requested": TRADING_MODE_REQUESTED,
                "allow_live_env": ALLOW_LIVE_ENV,
                "live_mode_permitted": live_mode_permitted(),
                "entry_timing": ("LONG bij WT PAARS->BLAUW nabij demand | SHORT bij WT BLAUW->PAARS "
                                 "nabij supply, op de laatste GESLOTEN 1H-bar"),
                "entry_mode": ("Alleen WT-kruisingen nabij de bijbehorende SMC-zone; RR 1:1.5; "
                               "TP1/2/3 op 50%/75%/100% van de TP3-afstand"),
                "exit_mode": ("OCO op OKX met TP3+zone-SL | partiële TP1/TP2 | "
                              "WT-zone-exit bij positieve netto PnL | BE-SL | trailing stop"),
                "cooldown_sec": 0,
                "dashboard_port": self.cfg.DASHBOARD_PORT,
                "api_key_present": bool(self.ex.apiKey),
                "api_keys_valid": API_KEYS_VALID,
                "signature_version": "v207-rr-oco",
            },
        }


# =====================================================================
# DASHBOARD (met TP-cap kolom)
# =====================================================================
def create_dashboard(bot):
    app = dash.Dash(
        __name__,
        suppress_callback_exceptions=True,
        external_stylesheets=["https://codepen.io/chriddyp/pen/bWLwgP.css"],
    )
    app.logger.setLevel(logging.ERROR)
    app.server.logger.setLevel(logging.ERROR)

    def btn(label, color, id_):
        return html.Button(label, id=id_, n_clicks=0,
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
                html.Div(
                    [
                        html.Label(f"{coin} leverage:", style={"color": "#ffaa44",
                                                                "fontSize": "11px",
                                                                "fontWeight": "bold",
                                                                "marginRight": "6px"}),
                        dcc.Slider(
                            id=f"lev_{coin}",
                            min=1, max=CONFIG.MARGIN_LEVERAGE_MAX, step=1,
                            value=CONFIG.get_leverage(coin),
                            marks={i: str(i) for i in range(1, CONFIG.MARGIN_LEVERAGE_MAX + 1)},
                            tooltip={"placement": "bottom", "always_visible": True},
                            updatemode="drag",
                        ),
                    ],
                    style={"padding": "4px 2px", "marginBottom": "4px",
                           "backgroundColor": "#0a0a0a", "borderRadius": "3px"},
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
                        html.Button("Short", id=f"btn_{coin}_short", n_clicks=0,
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
                "SMC + WaveTrend Bot (v207) - OKX X-PERPS - WT-kruising + zone-entry + RR-TP-ladder + OCO",
                style={"color": "#00ff88", "textAlign": "center",
                       "fontSize": "14px", "marginBottom": "8px"},
            ),
            html.Div(id="api_status_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="reconcile_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="usdc_balance_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="order_error_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="xperp_info_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="ws_status_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="fee_status_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="dyn_slip_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="signal_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="partial_tp_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="margin_status_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="risk_status_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="sl_status_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="sl_zone30m_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(id="mode_bar", style={"textAlign": "center", "marginBottom": "8px"}),
            html.Div(
                [
                    btn("PAPER MODE", "#9b59b6", "btn_paper"),
                    btn("LIVE MODE", "#e67e22", "btn_live"),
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
            html.H3("Open Positions",
                    style={"color": "white", "textAlign": "center", "fontSize": "14px"}),
            dash_table.DataTable(
                id="tbl_pos",
                columns=[
                    {"name": "Coin", "id": "coin"},
                    {"name": "Side", "id": "side"},
                    {"name": "Lev", "id": "lev"},
                    {"name": "Entry", "id": "entry"},
                    {"name": "Entry-tijd", "id": "entry_time"},
                    {"name": "Current", "id": "current"},
                    {"name": "Size", "id": "size"},
                    {"name": "SL", "id": "sl"},
                    {"name": "SL-bron", "id": "gftrail"},
                    {"name": "FICTIVE", "id": "fictive"},
                    {"name": "TP1 (50% TP3)", "id": "tp1_price"},
                    {"name": "TP2 (75% TP3)", "id": "tp2_price"},
                    {"name": "TP3 (100% TP3)", "id": "tp"},
                    {"name": "TP-cap", "id": "tp_cap"},               # v174
                    {"name": "TP-afst@entry", "id": "tpdist"},
                    {"name": "Driehoek", "id": "tri"},
                    {"name": "RR", "id": "rr"},
                    {"name": "uPnL", "id": "upnl"},
                    {"name": "Netto-PnL", "id": "netpnl"},
                    {"name": "Partials", "id": "partials"},
                    {"name": "Partial-PnL", "id": "partialpnl"},
                    {"name": "ReduceOnly", "id": "reduceonly"},
                    {"name": "Reason", "id": "reason"},
                ],
                style_cell={"backgroundColor": "#111", "color": "white", "fontSize": "11px",
                            "textAlign": "center", "padding": "4px"},
                style_header={"backgroundColor": "#333", "color": "white",
                              "fontWeight": "bold", "fontSize": "11px"},
                style_table={"overflowX": "auto"},
                page_size=10,
            ),
            html.H3("Closed Trades",
                    style={"color": "white", "textAlign": "center",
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
                    {"name": "TP-cap", "id": "tp_cap"},               # v174
                    {"name": "ReduceOnly", "id": "reduceonly"},
                    {"name": "Entry-reason", "id": "entryreason"},
                    {"name": "Driehoek", "id": "tri"},
                    {"name": "RR", "id": "rr"},
                    {"name": "Slip-ratio", "id": "slipratio"},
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
        valid = ec.get("api_keys_valid", False)
        active_base = st.get("active_rest_base", "")
        fb_base = CONFIG.OKX_REST_FALLBACK

        if valid:
            color = "#00ff88"; bg = "#0a2a1a"; border = "#22ff66"; icon = "OK"
        else:
            color = "#ff4444"; bg = "#2a0000"; border = "#ff4444"; icon = "MIST"

        return html.Div(
            [
                html.Span("API KEYS: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span(icon, style={"color": color, "fontWeight": "bold", "fontSize": "14px", "marginRight": "14px"}),
                html.Span(f"primary: {active_base}  ", style={"color": "#88ff88", "fontSize": "11px", "fontFamily": "monospace"}),
                html.Span(f"fallback: {fb_base}", style={"color": "#ffaa44", "fontSize": "11px", "fontFamily": "monospace"}),
                html.Span(f"  | regio {OKX_REGION} | simulated={OKX_SIMULATED}", style={"color": "#aaa", "fontSize": "11px"}),
                html.Span(f"  | TF={ec.get('timeframe', '1H')}", style={"color": "#00ffff", "fontSize": "11px", "fontWeight": "bold"}),
                html.Span("  | ENTRY=WT-kruising nabij demand/supply", style={"color": "#ff66ff", "fontSize": "11px", "fontWeight": "bold"}),
                html.Span(f"  | RR=1:{ec.get('risk_reward', 1.5)} | TP=50%/75%/100%", style={"color": "#ffdd00", "fontSize": "11px", "fontWeight": "bold"}),
                html.Span(f"  | SL=zone +/-4 ticks + BE-MIN-WINST + TRAILING | OKX=OCO TP3", style={"color": "#00ff88", "fontSize": "11px", "fontWeight": "bold"}),
                html.Span(f"  | MPL-LOCK=AAN", style={"color": "#ff66ff", "fontSize": "11px", "fontWeight": "bold"}),
                html.Span(f"  | ENTRY-BAR: {ec.get('entry_bar_min')}..{ec.get('entry_bar_max')}",
                          style={"color": "#00ffff", "fontSize": "11px", "fontWeight": "bold"}),
            ],
            style={"backgroundColor": bg, "padding": "6px", "borderRadius": "6px", "border": f"1px solid {border}", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
        )

    @app.callback(Output("reconcile_bar", "children"), Input("tick", "n_intervals"))
    def update_reconcile(_):
        st = bot.get_status()
        rep = st.get("reconcile_report", {}) or {}
        if not rep:
            return html.Div(
                html.Span("Reconciliation: niet uitgevoerd", style={"color": "#888", "fontSize": "12px"}),
                style={"backgroundColor": "#1a1a1a", "padding": "6px", "borderRadius": "6px", "border": "1px solid #444", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
            )
        local = rep.get("local_before", []); okx = rep.get("okx", [])
        removed = rep.get("removed_external", []); orphans = rep.get("orphans_closed", [])
        adopted = rep.get("adopted", []); synced = rep.get("synced", [])
        dangling = rep.get("dangling_algo_cancelled", []); err = rep.get("error", "")
        color = "#00ff88" if not removed and not orphans and not err else "#ffaa44"
        if adopted: color = "#00ffff"
        if err: color = "#ff4444"
        return html.Div(
            [
                html.Span("RECONCILE: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span(f"lokaal={local or 'geen'} | OKX={okx or 'geen'} | ", style={"color": "#88ff88", "fontSize": "11px", "fontFamily": "monospace"}),
                html.Span(f"extern-gesloten={removed or 'geen'} | ", style={"color": "#ffaa44", "fontSize": "11px", "fontFamily": "monospace"}),
                html.Span(f"orphans-gesloten={orphans or 'geen'} | ", style={"color": "#ff6666", "fontSize": "11px", "fontFamily": "monospace"}),
                html.Span(f"GEADOPTEERD={adopted or 'geen'} | ", style={"color": "#00ffff", "fontSize": "11px", "fontFamily": "monospace", "fontWeight": "bold"}),
                html.Span(f"gesynct={synced or 'geen'} | ", style={"color": "#88ff88", "fontSize": "11px", "fontFamily": "monospace"}),
                html.Span(f"dangling-algo={dangling or 'geen'}", style={"color": "#ffaa44", "fontSize": "11px", "fontFamily": "monospace"}),
            ],
            style={"backgroundColor": "#0a1a2a", "padding": "6px", "borderRadius": "6px", "border": f"1px solid {color}", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center", "wordBreak": "break-all"},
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

    @app.callback(Output("xperp_info_bar", "children"), Input("tick", "n_intervals"))
    def update_xperp_info(_):
        st = bot.get_status()
        insts = st.get("xperp_instruments", {}) or {}
        contract_sizes = st.get("contract_sizes", {}) or {}
        if not insts:
            return html.Div(
                html.Span("X-Perps instrumenten: nog niet gevonden", style={"color": "#ffaa44", "fontSize": "12px"}),
                style={"backgroundColor": "#2a1a00", "padding": "6px", "borderRadius": "6px", "border": "1px solid #ffaa44", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
            )
        parts = [html.Span("X-Perps instrumenten: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "12px"})]
        for c, inst in insts.items():
            cs = contract_sizes.get(c, "?")
            parts.append(html.Span(f"{c}={inst} (ct={cs})  ", style={"color": "#88ff88", "fontSize": "11px", "fontFamily": "monospace", "marginRight": "10px"}))
        return html.Div(parts, style={"backgroundColor": "#0a2a1a", "padding": "6px", "borderRadius": "6px", "border": "1px solid #00ff88", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center", "wordBreak": "break-all"})

    @app.callback(Output("usdc_balance_bar", "children"), Input("tick", "n_intervals"))
    def update_usdc_balance(_):
        st = bot.get_status()
        det = st.get("live_balance_details", {}) or {}
        total = float(det.get("total", 0.0)); avail = float(det.get("avail", 0.0))
        frozen = float(det.get("frozen", 0.0)); ccy = det.get("ccy", "USD")
        err = st.get("live_balance_last_error", "") or ""
        age = st.get("balance_age_sec", -1)
        mode = st.get("mode", "PAPER")
        if mode == "PAPER":
            color_total = color_avail = color_frozen = "#aaa"
            label = f"OKX {ccy} (PAPER)"
        else:
            color_total = "#00ff88"; color_avail = "#88ff88"; color_frozen = "#ffaa44"
            label = f"OKX {ccy} LIVE"
        if err:
            status_txt = f"FOUT {err[:100]}"; status_color = "#ff4444"
        elif age >= 0:
            status_txt = f"ververst {age:.0f}s geleden"; status_color = "#88ff88"
        else:
            status_txt = "..."; status_color = "#888"
        return html.Div(
            [
                html.Span(f"{label}: ", style={"color": "#ff66ff", "fontWeight": "bold", "fontSize": "14px"}),
                html.Span(f"Trading ${total:,.2f}", style={"color": color_total, "fontWeight": "bold", "fontSize": "15px", "marginRight": "14px"}),
                html.Span(f"Beschikbaar ${avail:,.2f}", style={"color": color_avail, "fontSize": "13px", "marginRight": "14px"}),
                html.Span(f"Gereserveerd ${frozen:,.2f}", style={"color": color_frozen, "fontSize": "13px", "marginRight": "14px"}),
                html.Span(f"| {status_txt}", style={"color": status_color, "fontSize": "12px"}),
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
                html.Span("OKX Fee: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span(f"Taker {fee_pct:.2f}% / order", style={"color": "#ffaa44", "fontWeight": "bold", "fontSize": "13px", "marginRight": "10px"}),
                html.Span(f"(round-trip {rt_pct:.2f}%)", style={"color": "#aaa", "fontSize": "12px", "marginRight": "14px"}),
                html.Span(f"MIN_NET: {min_net:.2f}%", style={"color": "#ff66ff", "fontWeight": "bold", "fontSize": "13px", "marginRight": "14px"}),
                html.Span("SL: zone +/-4 ticks + BE + trailing", style={"color": "#ffdd00", "fontWeight": "bold", "fontSize": "13px", "marginRight": "14px"}),
                html.Span("EXIT: OKX OCO TP3+SL | TP1/TP2 partieel | WT-zone-exit bij netto winst > 0", style={"color": "#00ff88", "fontWeight": "bold", "fontSize": "13px"}),
            ],
            style={"backgroundColor": "#2a1a00", "padding": "8px", "borderRadius": "6px", "border": "1px solid #ffaa44", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
        )

    @app.callback(Output("dyn_slip_bar", "children"), Input("tick", "n_intervals"))
    def update_dyn_slip(_):
        st = bot.get_status()
        ec = st.get("entry_config", {})
        snap = st.get("dyn_slippage_snapshot", {}) or {}
        enabled = ec.get("dyn_slippage_enabled", False)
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

    @app.callback(Output("signal_bar", "children"), Input("tick", "n_intervals"))
    def update_signal_bar(_):
        st = bot.get_status()
        lt_all = st.get("last_tick", {}) or {}
        ec = st.get("entry_config", {})
        parts = [
            html.Span("SMC + WaveTrend (v207) (1H) - entry alleen bij WT-kruising nabij zone: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
            html.Span(f"WT({ec.get('wt_channel_len', 10)}/{ec.get('wt_avg_len', 21)}) | RR 1:{ec.get('risk_reward', 1.5)} | TP 50%/75%/100% | OCO=TP3+SL", style={"color": "#ffdd00", "fontWeight": "bold", "fontSize": "11px", "marginRight": "10px"}),
        ]
        for c in CONFIG.BASE_COINS:
            lt = lt_all.get(c, {}) if isinstance(lt_all, dict) else {}
            if not isinstance(lt, dict): lt = {}
            le = lt.get("long_entry", False)
            se = lt.get("short_entry", False)
            wt_bull = lt.get("wt_bull", False)
            wt_bear = lt.get("wt_bear", False)
            color_txt = "BLAUW>LONG" if wt_bull else ("PAARS>SHORT" if wt_bear else "NEUTRAAL")
            rev = ""
            if lt.get("wt_bull_reversal_now"):
                rev = " [WT->LONG]"
            if lt.get("wt_bear_reversal_now"):
                rev = " [WT->SHORT]"
            lc = "#00ff88" if le else ("#ff6666" if se else "#666")
            parts.append(html.Span(f"{c}: {color_txt}{rev} L({'OK' if le else 'no'}) S({'OK' if se else 'no'})  ", style={"color": lc, "fontWeight": "bold", "fontSize": "11px", "marginRight": "8px"}))
        return html.Div(parts, style={"backgroundColor": "#1a0a2a", "padding": "8px", "borderRadius": "6px", "border": "1px solid #aa44ff", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"})

    @app.callback(Output("partial_tp_bar", "children"), Input("tick", "n_intervals"))
    def update_partial_tp(_):
        return html.Div(
            [
                html.Span("EXIT: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span("WT-zone-omkering (blauw <-> paars) - alleen sluiten bij positieve netto PnL",
                          style={"color": "#00ff88", "fontWeight": "bold", "fontSize": "12px", "marginRight": "14px"}),
                html.Span("Partial-TP-ladder ACTIEF: TP1 50% | TP2 25% | TP3 restant | OKX OCO",
                          style={"color": "#ffaa44", "fontWeight": "bold", "fontSize": "12px"}),
            ],
            style={"backgroundColor": "#0a2a0a", "padding": "8px", "borderRadius": "6px",
                   "border": "1px solid #00ff88", "maxWidth": "1800px", "margin": "0 auto",
                   "textAlign": "center"},
        )

    @app.callback(Output("margin_status_bar", "children"), Input("tick", "n_intervals"))
    def update_margin_status(_):
        st = bot.get_status()
        ec = st.get("entry_config", {})
        return html.Div(
            [
                html.Span("X-Perps Margin: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span(f"{ec.get('margin_mode', 'isolated')} - max {ec.get('margin_max', 10)}x", style={"color": "#ffaa44", "fontWeight": "bold", "fontSize": "12px"}),
                html.Span(" | RR 1:1.5 | TP1/TP2/TP3 = 50%/75%/100% | OKX OCO TP3+SL", style={"color": "#00ffff", "fontWeight": "bold", "fontSize": "12px"}),
            ],
            style={"backgroundColor": "#0a2a1a", "padding": "8px", "borderRadius": "6px", "border": "1px solid #00ff88", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
        )

    @app.callback(Output("risk_status_bar", "children"), Input("tick", "n_intervals"))
    def update_risk_status(_):
        st = bot.get_status()
        ec = st.get("entry_config", {})
        risk_pct = ec.get("risk_per_trade_pct", 0.01) * 100
        per_coin = ec.get("risk_per_trade_pct_per_coin", {}) or {}
        per_coin_txt = ", ".join(f"{c}={p*100:.2f}%" for c, p in per_coin.items()) or "-"
        max_pos = ec.get("max_positions", 3)
        day_stop = ec.get("daily_stop_loss_pct", 0.03) * 100
        reset_start = ec.get("reset_daily_stop_on_start", True)
        reset_color = "#00ff88" if reset_start else "#ff6666"
        reset_lbl = "JA (reset bij startup)" if reset_start else "NEE"
        return html.Div(
            [
                html.Span("RISICO: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span(f"Risk/trade: {risk_pct:.2f}%", style={"color": "#ffdd00", "fontWeight": "bold", "fontSize": "12px", "marginRight": "12px"}),
                html.Span(f"Per-coin: {per_coin_txt}", style={"color": "#00ffff", "fontWeight": "bold", "fontSize": "12px", "marginRight": "12px"}),
                html.Span(f"Max pos: {max_pos}", style={"color": "#ffdd00", "fontWeight": "bold", "fontSize": "12px", "marginRight": "12px"}),
                html.Span(f"Dagstop: -{day_stop:.1f}%", style={"color": "#ff6666", "fontWeight": "bold", "fontSize": "12px", "marginRight": "12px"}),
                html.Span(f"Reset-bij-startup: {reset_lbl}", style={"color": reset_color, "fontWeight": "bold", "fontSize": "12px", "marginRight": "12px"}),
                html.Span("ZONE-SL: supply +4 ticks / demand -4 ticks", style={"color": "#00ff88", "fontWeight": "bold", "fontSize": "12px", "marginRight": "12px"}),
                html.Span("COOLDOWN: UIT", style={"color": "#ffaa44", "fontWeight": "bold", "fontSize": "12px"}),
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
            capped = " [CAPPED]" if p.get("tp_capped") else ""
            be_tag = " [BE+MINW]" if p.get("be_sl_applied") else ""
            tr_tag = ""
            if p.get("trailing_active"):
                tr_pk = p.get("trailing_peak_price", 0.0)
                tr_tag = (f" [TRAIL pk=${tr_pk:,.6f}]" if tr_pk > 0 else " [TRAIL]")
            rows.append(html.Span(
                f"{coin} {side}: SL ${sl:,.6f} ({p.get('sl_source', '?')}) | FICTIVE ${fictive:,.6f} | TP ${tp:,.6f}{capped}{be_tag}{tr_tag} | ",
                style={"color": "#00ff88", "fontWeight": "bold", "fontSize": "12px", "marginRight": "10px"}))
        if not rows:
            rows = [html.Span("geen open posities", style={"color": "#888", "fontSize": "12px"})]
        return html.Div(
            [
                html.Span("SL-CONTRACT: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span("REAL=ZONE-SL +/-4 ticks | BE+MIN-WINST-SL | TRAILING | OKX OCO TP3+SL ", style={"color": "#00ff88", "fontWeight": "bold", "fontSize": "12px", "marginRight": "14px"}),
                *rows,
            ],
            style={"backgroundColor": "#0a2a2a", "padding": "8px", "borderRadius": "6px", "border": "1px solid #00ff88", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
        )

    @app.callback(Output("sl_zone30m_bar", "children"), Input("tick", "n_intervals"))
    def update_sl_zone30m_status(_):
        st = bot.get_status()
        ec = st.get("entry_config", {})
        enabled = ec.get("smc_30m_enabled", True)
        color = "#00ff88" if enabled else "#ff6666"
        rows = []
        for coin, ts in bot.last_tick_status.items():
            if not isinstance(ts, dict):
                continue
            zl = ts.get("long_atr_sl")
            zs = ts.get("short_atr_sl")
            if zl or zs:
                txt = f"{coin}: "
                if zl:
                    txt += f"LONG-SL ${zl:.6f} "
                if zs:
                    txt += f"SHORT-SL ${zs:.6f} "
                rows.append(html.Span(txt + "| ",
                                       style={"color": "#ffdd00", "fontWeight": "bold", "fontSize": "12px", "marginRight": "10px"}))
        if not rows:
            rows = [html.Span("SL = supply +4 ticks / demand -4 ticks; BE-SL + trailing", style={"color": "#888", "fontSize": "12px"})]
        return html.Div(
            [
                html.Span("STOP-LOSS: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span("ZONE-SL ACTIEF", style={"color": "#00ff88", "fontWeight": "bold", "fontSize": "13px", "marginRight": "14px"}),
                html.Span("LONG: SL = demand -4 ticks | SHORT: SL = supply +4 ticks | BE-SL + trailing stop", style={"color": "#22ff66", "fontWeight": "bold", "fontSize": "12px", "marginRight": "12px"}),
                html.Span("EXIT = OKX OCO TP3+SL | TP1/TP2 partieel | WT-zone-exit bij netto PnL > 0", style={"color": "#ffaa44", "fontWeight": "bold", "fontSize": "12px", "marginRight": "12px"}),
                *rows,
            ],
            style={"backgroundColor": "#0a1a2a", "padding": "8px", "borderRadius": "6px", "border": f"1px solid {color}", "maxWidth": "1800px", "margin": "0 auto", "textAlign": "center"},
        )

    @app.callback(Output("ws_status_bar", "children"), Input("tick", "n_intervals"))
    def update_ws_status(_):
        st = bot.get_status()
        ws = st.get("ws_info", {}) or {}
        connected = bool(ws.get("connected")); url = ws.get("url", "") or ""
        age = ws.get("last_msg_age_sec", -1)
        symbols_seen = ws.get("symbols_seen", 0)
        if connected and age >= 0 and age < 30:
            color = "#00ff88"; txt = f"WS LIVE - {symbols_seen}/{len(CONFIG.BASE_COINS)} tickers, {age:.0f}s geleden"
            border = "#22ff66"; bg = "#0a2a1a"
        elif connected:
            color = "#ffaa44"; txt = f"WS verbonden maar stil ({age:.0f}s)"
            border = "#ffaa44"; bg = "#2a1a00"
        else:
            color = "#ffaa44"; txt = f"WS geen verbinding - REST-fallback"
            border = "#ffaa44"; bg = "#2a1000"
        return html.Div(
            [
                html.Span("WebSocket: ", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "13px"}),
                html.Span(txt, style={"color": color, "fontWeight": "bold", "fontSize": "12px"}),
                html.Span(f"  | URL: {url}", style={"color": "#aaa", "fontSize": "11px"}),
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
        return html.Div([
            html.Span(f"{mode}", style={"color": color, "fontWeight": "bold", "fontSize": "16px", "marginRight": "14px"}),
            html.Span(f"{run}", style={"color": rcolor, "fontWeight": "bold", "fontSize": "16px", "marginRight": "14px"}),
            html.Span(f"Auto: {auto}", style={"color": acolor, "fontWeight": "bold", "fontSize": "16px", "marginRight": "14px"}),
            html.Span(f"Dagstop: {'JA' if halt else 'nee'}", style={"color": hcolor, "fontWeight": "bold", "fontSize": "16px", "marginRight": "14px"}),
            html.Span(f"{ams_str('%d-%m %H:%M:%S')} AMS", style={"color": "#88ddff", "fontWeight": "bold", "fontSize": "16px"}),
        ])

    @app.callback(Output("stats_bar", "children"), Input("tick", "n_intervals"))
    def update_stats(_):
        st = bot.get_status(); s = st["stats"]
        day_eq = st.get("day_start_equity", 0) or 1
        day_pnl = st.get("realized_today", 0)
        day_pct = (day_pnl / day_eq) * 100 if day_eq else 0
        day_color = "#ff4444" if day_pct <= -st.get("max_daily_loss_pct", 0.03) * 100 else ("#2ecc71" if day_pct >= 0 else "#ffaa44")
        tp_caps = s.get("tp_capped_closes", 0)
        return html.Div([
            html.Span(f"Mode: {st['mode']}  ", style={"color": "#9b59b6" if st['mode']=="PAPER" else "#e67e22", "fontSize": "13px", "fontWeight": "bold"}),
            html.Span(f"Balance: ${st['balance']:.2f}  ", style={"color": "#00ff88", "fontSize": "13px"}),
            html.Span(f"Equity: ${st['equity']:.2f}  ", style={"color": "#88ddff", "fontSize": "13px"}),
            html.Span(f"Open: {s['open_positions']}/{CONFIG.MAX_POSITIONS}  ", style={"color": "#ffaa44", "fontSize": "13px"}),
            html.Span(f"Trades: {s['total_trades']}  ", style={"color": "#ffffff", "fontSize": "13px"}),
            html.Span(f"WinRate: {s['win_rate']:.1f}%  ", style={"color": "#2ecc71" if s["win_rate"] > 50 else "#ff4444", "fontSize": "13px", "fontWeight": "bold"}),
            html.Span(f"PnL: ${s['net_pnl']:.4f}  ", style={"color": "#2ecc71" if s["net_pnl"] >= 0 else "#ff4444", "fontSize": "13px", "fontWeight": "bold"}),
            html.Span(f"Dag: ${day_pnl:.2f} ({day_pct:+.2f}%)  ", style={"color": day_color, "fontSize": "13px", "fontWeight": "bold"}),
            html.Span(f"Fees: ${s['total_fees']:.4f}", style={"color": "#ffaa44", "fontSize": "12px"}),
            html.Span(f"  TP-caps: {tp_caps}", style={"color": "#00ffff", "fontSize": "12px", "fontWeight": "bold"}),
        ])

    def _make_lev_cb(coin):
        @app.callback(
            Output(f"msg_{coin}", "children", allow_duplicate=True),
            Input(f"lev_{coin}", "value"),
            prevent_initial_call=True,
        )
        def _cb(val, coin=coin):
            if val is None: return ""
            bot.set_leverage(coin, val)
            return f"{coin} leverage -> {val}x"
    for c in CONFIG.BASE_COINS:
        _make_lev_cb(c)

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

    def _coin_card_update(coin, _, relayout=None, pin=None, zoom_saved=None):
        st = bot.get_status()
        lt_all = st.get("last_tick", {}) or {}
        lt = lt_all.get(coin, {}) if isinstance(lt_all, dict) else {}
        if not isinstance(lt, dict): lt = {}
        pos = None
        for p in st["positions"]:
            if p["coin"] == coin: pos = p; break
        price = lt.get("price", 0)
        wt1_now = lt.get("wt1_now", 0) or 0
        wt2_now = lt.get("wt2_now", 0) or 0
        atr_now = lt.get("atr") or 0
        long_atr_sl = lt.get("long_atr_sl")
        short_atr_sl = lt.get("short_atr_sl")

        if pos:
            side_txt = pos["side"]
            side_color = "#2ecc71" if pos["side"] == "LONG" else "#e74c3c"
            side_style = {"fontSize": "11px", "fontWeight": "bold", "marginRight": "8px", "color": side_color}
        else:
            side_txt = "-"
            side_style = {"fontSize": "11px", "marginRight": "8px", "color": "#666"}

        price_txt = f"${format_price(coin, price)}" if price else "-"

        sl_trail_txt = ""
        if pos:
            sl_trail_txt = f"SL=${format_price(coin, pos['sl_price'])} ({pos.get('sl_source', '?')})"
            if pos.get("be_sl_applied"):
                sl_trail_txt += " | BE+MINW"
            if pos.get("trailing_active"):
                tr_pk = pos.get("trailing_peak_price", 0.0)
                if tr_pk > 0:
                    sl_trail_txt += f" | TRAIL pk=${format_price(coin, tr_pk)}"
                else:
                    sl_trail_txt += " | TRAIL"
            if pos.get("tp_capped"):
                sl_trail_txt += f" | TP-CAP ({pos.get('tp_cap_reason', '?')})"


        if atr_now and long_atr_sl and short_atr_sl:
            _atr_txt = (f"ATR({CONFIG.ATR_LEN})={atr_now:.6f} | ATR-SL {CONFIG.ATR_SL_MULT:g}x: "
                        f"LONG ${long_atr_sl:.6f} / SHORT ${short_atr_sl:.6f}")
        else:
            _atr_txt = "ATR-SL: geen data"
        _atr_color = "#88ddff"
        wt_color_txt = ("BLAUW" if lt.get("wt_bull")
                        else ("PAARS" if lt.get("wt_bear") else "NEUTRAAL"))
        body_parts = [
            html.Div(f"WaveTrend (10/21): wt1={wt1_now:.2f} wt2={wt2_now:.2f} -> {wt_color_txt}",
                     style={"color": "#00ffff", "fontWeight": "bold"}),
            html.Div(_atr_txt, style={"color": _atr_color, "fontWeight": "bold", "fontSize": "10px"}),
            html.Div(f"LONG: {'OK' if lt.get('long_entry') else 'no'} | "
                     f"SHORT: {'OK' if lt.get('short_entry') else 'no'} | "
                     f"entry = WT-kruising nabij zone | TP1/2/3 = 50%/75%/100% | OCO=TP3+SL",
                     style={"color": "#ff66ff", "fontWeight": "bold"}),
        ]
        if sl_trail_txt:
            body_parts.append(html.Div(sl_trail_txt.strip(" |"),
                                        style={"color": "#00ff88", "fontWeight": "bold", "fontSize": "10px"}))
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
        @app.callback(Output(f"btn_{coin}_long", "n_clicks"), Input(f"btn_{coin}_long", "n_clicks"), State(f"lev_{coin}", "value"), prevent_initial_call=True)
        def _cb(n, lev, coin=coin):
            if n and n > 0: bot.manual_open(coin, "LONG", leverage_override=lev)
            return 0

    def _make_short_cb(coin):
        @app.callback(Output(f"btn_{coin}_short", "n_clicks"), Input(f"btn_{coin}_short", "n_clicks"), State(f"lev_{coin}", "value"), prevent_initial_call=True)
        def _cb(n, lev, coin=coin):
            if n and n > 0: bot.manual_open(coin, "SHORT", leverage_override=lev)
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
            if p.get("adopted_from_okx"): reason = "ADOPTED"
            net_pnl = p.get("net_unrealized_pnl", 0.0)
            fictive = p.get("fictive_sl_at_entry", 0.0)
            gft = p.get("sl_source", "") or "-"
            tpd = p.get("tp_dist_pct_at_entry", 0.0)
            tri = p.get("signal_bar_offset", 0)
            init_sz = p.get("initial_size", 0) or p.get("size", 0)

            et = p.get("entry_time")
            entry_time_str = "-"
            try:
                if isinstance(et, datetime):
                    if et.tzinfo is not None:
                        entry_time_str = et.astimezone(AMS_TZ).strftime("%d-%m %H:%M")
                    else:
                        entry_time_str = et.strftime("%d-%m %H:%M")
                elif isinstance(et, str) and et:
                    dt = datetime.fromisoformat(et)
                    if dt.tzinfo is not None:
                        dt = dt.astimezone(AMS_TZ)
                    entry_time_str = dt.strftime("%d-%m %H:%M")
            except Exception:
                entry_time_str = "-"

            tp1_value = float(p.get("tp1_price", 0.0) or 0.0)
            tp2_value = float(p.get("tp2_price", 0.0) or 0.0)
            tp1_str = f"${format_price(coin, tp1_value)}" if tp1_value > 0 else "-"
            tp2_str = f"${format_price(coin, tp2_value)}" if tp2_value > 0 else "-"

            tp_cap_str = "-"
            if p.get("tp_capped"):
                cap_r = p.get("tp_cap_reason", "") or ""
                if cap_r == "TP_CAPPED_BELOW_SUPPLY30M":
                    tp_cap_str = "CAPPED↘SUPPLY"
                elif cap_r == "TP_CAPPED_ABOVE_DEMAND30M":
                    tp_cap_str = "CAPPED↗DEMAND"
                else:
                    tp_cap_str = cap_r or "CAPPED"

            ptags = []
            if p.get("tp1_done"): ptags.append("TP1")
            if p.get("tp2_done"): ptags.append("TP2")
            if p.get("tp3_done"): ptags.append("TP3")
            if p.get("be_sl_applied"): ptags.append("BE")
            if p.get("trailing_active"): ptags.append("TRAIL")
            partials = f"{'+'.join(ptags)} ({p.get('partial_count', 0)})" if ptags else "-"
            rows.append({
                "coin": coin, "side": p["side"], "lev": f"{p.get('leverage', 1)}x",
                "entry": f"${format_price(coin, p['entry_price'])}",
                "entry_time": entry_time_str,
                "current": f"${format_price(coin, p['current_price'])}",
                "size": f"{p['size']}/{init_sz}",
                "sl": f"${format_price(coin, p['sl_price'])}",
                "gftrail": str(gft),
                "fictive": f"${format_price(coin, fictive)}" if fictive > 0 else "-",
                "tp1_price": tp1_str,
                "tp2_price": tp2_str,
                "tp": f"${format_price(coin, p['tp_price'])}",
                "tp_cap": tp_cap_str,
                "tpdist": f"{tpd*100:.3f}%" if tpd > 0 else "-",
                "tri": f"{tri}b" if tri > 0 else "-",
                "rr": f"1:{p['rr']:.1f}",
                "upnl": f"${p['unrealized_pnl']:.4f}",
                "netpnl": f"${net_pnl:.4f}",
                "partials": partials,
                "partialpnl": f"${p.get('partial_pnl_usdc', 0.0):.4f}",
                "reduceonly": "JA" if p.get("reduce_only") else "nee",
                "reason": reason,
            })
        return rows

    @app.callback(Output("tbl_closed", "data"), Input("tick", "n_intervals"))
    def update_closed(_):
        st = bot.get_status()
        rows = []
        # v45a: dubbele closed-trades (bv. herhaalde ADOPTED-closes) filteren
        seen_closed = set()
        for t in st["closed_trades"][-200:]:
            dedup_key = (t["coin"], t["side"], round(t["entry_price"], 10),
                         round(t["exit_price"], 10), round(t["realized_pnl"], 10),
                         t.get("exit_time", ""))
            if dedup_key in seen_closed:
                continue
            seen_closed.add(dedup_key)
            coin = t["coin"]
            tri = t.get("signal_bar_offset", 0)
            tp_cap_str = "-"
            if t.get("tp_capped"):
                tp_cap_str = "CAPPED"
            rows.append({
                "coin": coin, "side": t["side"],
                "entry": f"${format_price(coin, t['entry_price'])}",
                "exit": f"${format_price(coin, t['exit_price'])}",
                "pnl": f"${t['realized_pnl']:.4f}",
                "fees": f"${t['fees']:.4f}",
                "reason": t["exit_reason"], "tp_cap": tp_cap_str,
                "reduceonly": "JA" if t.get("reduce_only_close", False) else "nee",
                "entryreason": t.get("entry_reason", "-") or "-",
                "tri": f"{tri}b" if tri > 0 else "-",
                "rr": f"1:{t['rr']:.1f}",
                "slipratio": f"{t.get('slippage_ratio', 0):.2f}x" if t.get("slippage_ratio", 0) > 0 else "-",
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
    print("  SMC + WaveTrend Bot v207 - OKX X-PERPS")
    print("  Entry   : LONG bij WT PAARS->BLAUW nabij demand | SHORT bij WT BLAUW->PAARS nabij supply")
    print("  RR/TP   : RR 1:1.5 | TP1=50% | TP2=75% | TP3=100% van de TP3-afstand")
    print("  Exit    : OKX OCO met TP3 + zone-SL | partiële TP1/TP2 | WT-zone-exit bij netto winst")
    print("  SL      : supply +4 ticks bij SHORT | demand -4 ticks bij LONG + BE-SL + trailing")
    print(f"  Persistentie : {STATE_FILE}")
    print(f"  Paper start  : ${CONFIG.PAPER_START_USDC:.2f}")
    print(f"  Dagstop      : -{CONFIG.MAX_DAILY_LOSS_PCT*100:.1f}% (RESET bij startup={CONFIG.RESET_DAILY_STOP_ON_START})")
    print(f"  Timeframe    : {CONFIG.TF} (evaluatie op de laatste GESLOTEN bar)")
    print(f"  WaveTrend    : Channel={WT_CHANNEL_LEN}, Average={WT_AVG_LEN}, OB/OS={WT_OB_LEVEL:g}/{WT_OS_LEVEL:g} (ENV: WT_CHANNEL_LEN/WT_AVG_LEN)")
    print(f"  ZONE-SL      : supply +{CONFIG.ZONE_SL_BUFFER_TICKS} ticks / demand -{CONFIG.ZONE_SL_BUFFER_TICKS} ticks (ATR-fallback={CONFIG.ATR_SL_MULT:g}x ATR({CONFIG.ATR_LEN}))")
    print(f"  SMC Lite     : swing={CONFIG.SMC_SWING_LEN}, history={CONFIG.SMC_HIST_KEEP}, box={CONFIG.SMC_BOX_WIDTH:g}, "
          f"ATR={CONFIG.SMC_ATR_LEN}, overlap={CONFIG.SMC_OVERLAP_ATR_MULT:g}x, "
          f"zone-afstand={CONFIG.SMC_ZONE_PROXIMITY_ATR:g}x ATR({CONFIG.ATR_LEN})")
    print(f"  BREAK-EVEN   : {'AAN' if CONFIG.BE_SL_AFTER_TP1_ENABLED else 'UIT'} - gegarandeerde min-winst na BE-SL")
    print(f"  TRAILING     : {'AAN' if CONFIG.TRAILING_STOP_ENABLED else 'UIT'} (activatie {CONFIG.TRAILING_ACTIVATION_R:.1f}R, afstand {CONFIG.TRAILING_ATR_MULT:.1f}x ATR, stap {CONFIG.TRAILING_STOP_MIN_STEP_PCT*100:.2f}%)")
    print(f"  MODE-GATE    : TRADING_MODE={TRADING_MODE_REQUESTED}, ALLOW_LIVE={ALLOW_LIVE_ENV} -> start in {'LIVE' if live_mode_permitted() else 'PAPER'} (paper-periode eerst)")
    print(f"  RISK/trade   : {CONFIG.RISK_PER_TRADE_PCT*100:.2f}%")
    per_coin = CONFIG.RISK_PER_TRADE_PCT_PER_COIN
    print(f"  RISK-OVERRIDE: " +
          (", ".join(f"{c}={p*100:.2f}%" for c, p in per_coin.items()) if per_coin else "geen"))
    print(f"  Max posities : {CONFIG.MAX_POSITIONS}")
    print("=" * 70)

    bot = TradingBot(CONFIG)
    bot.start()
    app = create_dashboard(bot)

    print()
    print("=" * 70)
    print(f"  Dashboard draait op: http://{CONFIG.DASHBOARD_HOST}:{CONFIG.DASHBOARD_PORT}")
    print("  v207: WT-kruising + zone-filter + RR-TP-ladder + OKX OCO")
    print("=" * 70)
    print()

    try:
        app.run(host=CONFIG.DASHBOARD_HOST, port=CONFIG.DASHBOARD_PORT,
                debug=False, use_reloader=False)
    except KeyboardInterrupt:
        bot.stop()
        print("Shutdown.")


if __name__ == "__main__":
    main()