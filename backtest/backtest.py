"""3-maanden backtest van FluidStochrangeslip2b.py (v202) - OKX 1H bot.

De entry-logica (SMC Lite zones, UT Bot, WaveTrend, 4H stochastic, SL/TP-keuzes)
wordt 1:1 geextraheerd uit bot.py via ast, zodat de backtest exact de eigen
functies van de bot gebruikt. Positie-beheer (partial TP's, BE-SL, trailing)
wordt per 1H-bar gesimuleerd.

Aannames / simplificaties (gedocumenteerd):
- Signalen worden ge-evalueerd op elke GESLOTEN 1H-bar (eval_bar=1, geen
  vormende bar); entry op de close van die bar, plus statische slippage.
- Intrabar-ambiguiteit: bij SL en TP in dezelfde bar wint de SL (conservatief).
- Trailing/BE-SL worden per bar bijgewerkt op basis van de bar high/low.
- Dynamische orderbook-slippage wordt vervangen door de statische defaults.
- OKX USDT-SWAP specificaties (ctVal/tickSz) i.p.v. de bot-fallbacks.
- Cooldown 300s: her-entry in dezelfde coin in dezelfde bar wordt geblokkeerd.
"""
import ast
import json
import math
import os
import sys
import time
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BOT_PATH = os.environ.get("BOT_PATH", os.path.join(SCRIPT_DIR, "FluidStochrangeslip2b.py"))
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(SCRIPT_DIR, "data"))
COINS = ["ETH", "AAVE", "APE", "SOL", "ADA", "AVAX", "XRP", "LINK"]

OKX_SPECS = {  # USDT-SWAP: ctVal (contract size), tickSz, lotSz
    "ETH":  {"ct": 0.1,   "tick": 0.01,    "lot": 0.01},
    "AAVE": {"ct": 0.1,   "tick": 0.01,    "lot": 0.1},
    "APE":  {"ct": 0.1,   "tick": 0.00001, "lot": 1},
    "SOL":  {"ct": 1.0,   "tick": 0.01,    "lot": 0.01},
    "ADA":  {"ct": 100.0, "tick": 0.0001,  "lot": 0.1},
    "AVAX": {"ct": 1.0,   "tick": 0.001,   "lot": 0.1},
    "XRP":  {"ct": 100.0, "tick": 0.0001,  "lot": 0.01},
    "LINK": {"ct": 1.0,   "tick": 0.001,   "lot": 0.1},
}

START_EQUITY = 1000.0
BT_START = datetime(2026, 9, 30, tzinfo=timezone.utc)   # 3 maanden t/m nu
AMS_TZ = ZoneInfo("Europe/Amsterdam")
WINDOW = 300  # FETCH_LIMIT van de bot

# =====================================================================
# 1) Bot-functies + Config + defaults extracten uit bot.py
# =====================================================================
FUNC_NAMES = {
    "ema", "atr_wilder", "htf_stochastic_direction", "detect_range_regime",
    "utbot_compute", "smc_lite_zones_compute", "wavetrend_compute",
    "swing_sl_level", "_bar_ts_str", "_cached_core_indicators",
    "analyse_entry_1h",
    "safe_float", "round_to_tick", "quantize_price",
    "select_zone_for_sl", "compute_zone_sl_candidate",
    "get_static_slippage", "get_cost_pct", "get_min_tp_distance_pct",
    "get_roundtrip_cost_pct",
    "get_be_sl_min_profit_pct", "get_be_sl_cost_buffer_pct", "_outward_tick",
    "be_sl_trigger_buffer", "be_sl_triggered", "compute_breakeven_sl",
    "compute_guaranteed_floor_sl", "get_guaranteed_min_profit_pct",
    "compute_size_for_risk", "compute_gross_pnl", "compute_partial_tp_prices",
    "_env_clean", "_env_strip_quotes", "_parse_per_coin_risk_overrides",
}
CLASS_NAMES = {"Config", "SMCLiteZone"}
CACHE_VARS = {"_SMC_DIAG", "_ANALYSIS_IND_CACHE", "_ANALYSIS_IND_CACHE_MAX"}


class LogStub:
    def __init__(self):
        self.count = {}
        self.errors = []

    def _add(self, level, msg):
        self.count[level] = self.count.get(level, 0) + 1
        if level == "error" and len(self.errors) < 5:
            self.errors.append(str(msg))

    def info(self, msg):
        self._add("info", msg)

    def warning(self, msg):
        self._add("warning", msg)

    def error(self, msg):
        self._add("error", msg)

    def debug(self, msg):
        self._add("debug", msg)


def extract_bot_env():
    src = open(BOT_PATH).read()
    tree = ast.parse(src)
    lines = src.splitlines(keepends=True)

    def seg(node):
        return "".join(lines[node.lineno - 1:node.end_lineno])

    pieces = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in FUNC_NAMES:
            pieces.append(seg(node))
        elif isinstance(node, ast.ClassDef) and node.name in CLASS_NAMES:
            pieces.append(seg(node))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            if 417 <= node.lineno <= 641:
                pieces.append(seg(node))
            else:
                targets = []
                if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    targets = [node.target.id]
                elif isinstance(node, ast.Assign):
                    targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
                if any(t in CACHE_VARS for t in targets):
                    pieces.append(seg(node))

    env = {
        "os": os, "sys": sys, "math": math, "np": np, "pd": pd, "time": time,
        "json": json, "re": __import__("re"),
        "Optional": Optional, "List": List, "Dict": Dict, "Tuple": Tuple, "Any": Any,
        "log": LogStub(),
    }
    exec("\n\n".join(pieces), env)
    config = env["Config"]()
    # Backtest: evalueren op de laatste GESLOTEN bar zonder vormende bar.
    config.ENTRY_SIGNAL_CLOSED_BAR = False
    for c, spec in OKX_SPECS.items():
        config.set_dynamic_contract_size(c, spec["ct"])
        config.set_dynamic_tick_size(c, spec["tick"])
    env["CONFIG"] = config
    # Statische slippage i.p.v. dynamische orderbook-slippage.
    env["get_slippage"] = lambda coin: env["get_static_slippage"](coin)
    return env


# =====================================================================
# 2) Data
# =====================================================================
def load_coin(coin):
    df1 = pd.read_csv(f"{DATA_DIR}/{coin}_1H.csv")
    df4 = pd.read_csv(f"{DATA_DIR}/{coin}_4H.csv")
    for df in (df1, df4):
        df["ts"] = df["ts"].astype(np.int64)
        for col in ("open", "high", "low", "close", "volume"):
            df[col] = df[col].astype(float)
    df1["dt"] = pd.to_datetime(df1["ts"], unit="ms", utc=True)
    df4["dt"] = pd.to_datetime(df4["ts"], unit="ms", utc=True)
    df1 = df1.set_index("dt")
    df4 = df4.set_index("dt")
    return df1, df4


def stoch_4h(df4, k_len, k_smooth, d_smooth):
    low = df4["low"]
    high = df4["high"]
    close = df4["close"]
    lowest = low.rolling(k_len, min_periods=k_len).min()
    highest = high.rolling(k_len, min_periods=k_len).max()
    denom = (highest - lowest).replace(0, np.nan)
    raw_k = (close - lowest) / denom * 100.0
    k = raw_k.rolling(k_smooth, min_periods=k_smooth).mean()
    d = k.rolling(d_smooth, min_periods=d_smooth).mean()
    return k, d


# =====================================================================
# 3) Positie-beheer
# =====================================================================
class Pos:
    def __init__(self, coin, side, entry, sl, tp, size, ctx_entry):
        self.coin = coin
        self.side = side
        self.entry = entry
        self.sl = sl
        self.sl_initial = sl
        self.sl_source = "initial"
        self.tp = tp
        self.size0 = size
        self.size_left = size
        self.ct = OKX_SPECS[coin]["ct"]
        self.fee = ctx_entry["fee"]
        self.slip = ctx_entry["slip"]
        self.level1 = ctx_entry["level1"]
        self.level2 = ctx_entry["level2"]
        self.f1 = ctx_entry["f1"]
        self.f2 = ctx_entry["f2"]
        self.tp1_done = False
        self.tp2_done = False
        self.risk_frac = abs(entry - sl) / entry if entry > 0 else 0.0
        self.atr_entry = ctx_entry["atr"]
        self.risk_usdc = ctx_entry["risk_usdc"]
        self.entry_costs = ctx_entry["entry_costs"]
        self.be_target = ctx_entry["be_target"]
        self.be_active = False
        self.trail_peak = 0.0
        self.zone_sl_last_top = 0.0
        self.zone_sl_last_bottom = 0.0
        self.realized = 0.0  # netto gerealiseerde PnL (excl. entry-kosten)
        self.open_dt = ctx_entry["dt"]
        tp1, tp2, tp3 = ctx_entry["tp_prices"]
        self.tp1_price, self.tp2_price, self.tp3_price = tp1, tp2, tp3
        self.q1 = int(math.floor(size * self.f1))
        self.q2 = int(math.floor(size * self.f2))
        if self.q1 + self.q2 >= size:
            self.q1 = max(0, size - self.q2 - 1)
        self.reason = None
        self.close_dt = None

    def close_portion(self, q, px, reason, dt, env):
        if q <= 0 or self.size_left <= 0:
            return 0.0
        q = min(q, self.size_left)
        if self.side == "LONG":
            gross = (px - self.entry) * q * self.ct
        else:
            gross = (self.entry - px) * q * self.ct
        exit_costs = px * q * self.ct * (self.fee + self.slip)
        net = gross - exit_costs
        self.realized += net
        self.size_left -= q
        if self.size_left <= 1e-9:
            self.size_left = 0.0
            self.reason = reason
            self.close_dt = dt
        return net


def update_zone_sl(p, zones, price, env):
    """1:1 port van de bot's _update_zone_sl_locked (bot.py:6364).

    Tijdens een open trade selects de bot de dichtstbijzijnde LEVENDE zone
    van het juiste type. Verandert die zone, dan wordt de SL VERRUIMD
    (nooit aangescherpt) naar de zone-grens +/- buffer, mits de kandidaat
    aan de beschermende kant van de prijs blijft en voor de TP ligt.
    Evaluatie once per bar op de bar-close (zones wijzigen alleen per bar).
    """
    CONFIG = env["CONFIG"]
    if p.entry <= 0 or p.sl <= 0 or price is None or price <= 0:
        return
    prev_top = p.zone_sl_last_top
    prev_bottom = p.zone_sl_last_bottom
    reference = ((prev_top + prev_bottom) / 2.0
                 if prev_top > 0 and prev_bottom > 0 else p.entry)
    zone = env["select_zone_for_sl"](zones, p.side, reference)
    if zone is None:
        return
    top = env["safe_float"](getattr(zone, "top", 0.0))
    bottom = env["safe_float"](getattr(zone, "bottom", 0.0))
    if top <= 0 or bottom <= 0:
        return
    tick = max(0.0, float(CONFIG.get_tick_size(p.coin) or 0.0))
    epsilon = max(tick * 0.01, 1e-8)
    if prev_top <= 0 or prev_bottom <= 0:
        p.zone_sl_last_top = top
        p.zone_sl_last_bottom = bottom
        return
    if abs(top - prev_top) <= epsilon and abs(bottom - prev_bottom) <= epsilon:
        return
    candidate = env["compute_zone_sl_candidate"](p.coin, zone, p.side)
    if candidate <= 0:
        p.zone_sl_last_top = top
        p.zone_sl_last_bottom = bottom
        return
    if p.side == "LONG":
        wider = candidate < p.sl
        valid = candidate < price and (p.tp <= 0 or candidate < p.tp)
    else:
        wider = candidate > p.sl
        valid = candidate > price and (p.tp <= 0 or candidate > p.tp)
    if not wider or not valid:
        p.zone_sl_last_top = top
        p.zone_sl_last_bottom = bottom
        return
    p.sl = candidate
    p.sl_source = "ZONE"
    p.zone_sl_last_top = top
    p.zone_sl_last_bottom = bottom


def manage_position(p, bar, dt, env, mode="polyline", zones=None):
    """Simuleer één 1H-bar voor een open positie.

    mode='polyline': intrabar-pad als polyline open->low->high->close bij een
      bullish candle (close>=open), anders open->high->low->close. Events
      (SL, BE-trigger, trailing, TP's) worden in reisvolgorde verwerkt.
    mode='sl_first': conservatief - bij SL en TP in dezelfde bar wint de SL.
    Geeft netto gerealiseerde PnL van deze bar.
    """
    CONFIG = env["CONFIG"]
    long = p.side == "LONG"
    tick = OKX_SPECS[p.coin]["tick"]
    realized = 0.0

    def sl_reason():
        return {"initial": "SL", "BE": "BE-SL", "TRAIL": "TRAILING-SL",
                "ZONE": "ZONE-SL"}[p.sl_source]

    def trail_update(price):
        if not CONFIG.TRAILING_STOP_ENABLED or p.risk_frac <= 0 or p.atr_entry <= 0:
            return
        if long:
            profit_pct = (price - p.entry) / p.entry
        else:
            profit_pct = (p.entry - price) / p.entry
        profit_r = profit_pct / p.risk_frac
        if profit_r < CONFIG.TRAILING_ACTIVATION_R:
            return
        dist_abs = CONFIG.TRAILING_ATR_MULT * p.atr_entry
        if long:
            p.trail_peak = max(p.trail_peak, price)
            candidate = p.trail_peak - dist_abs
            if tick > 0:
                candidate = tick * math.ceil(candidate / tick)
            if candidate >= p.tp:
                return
            floor_sl = p.be_target
            new_sl = max(floor_sl, candidate) if floor_sl else candidate
            if new_sl <= p.sl:
                return
            if (new_sl - p.sl) < p.entry * CONFIG.TRAILING_STOP_MIN_STEP_PCT:
                return
            eps = max(0.0002, tick / max(price, 1e-9))
            if new_sl >= price * (1.0 - eps):
                return
            p.sl = new_sl
            p.sl_source = "TRAIL"
        else:
            p.trail_peak = min(p.trail_peak, price) if p.trail_peak > 0 else price
            candidate = p.trail_peak + dist_abs
            if tick > 0:
                candidate = tick * math.floor(candidate / tick)
            if candidate <= p.tp:
                return
            floor_sl = p.be_target
            new_sl = min(floor_sl, candidate) if floor_sl else candidate
            if new_sl >= p.sl:
                return
            if (p.sl - new_sl) < p.entry * CONFIG.TRAILING_STOP_MIN_STEP_PCT:
                return
            eps = max(0.0002, tick / max(price, 1e-9))
            if new_sl <= price * (1.0 + eps):
                return
            p.sl = new_sl
            p.sl_source = "TRAIL"

    def be_check(price):
        if p.be_target and not p.be_active \
                and env["be_sl_triggered"](price, p.be_target, p.side, p.coin):
            new_sl, changed = env["compute_breakeven_sl"](p.entry, p.sl, p.side, p.coin)
            if changed:
                p.sl = new_sl
                p.sl_source = "BE"
                p.be_active = True

    def tp_events(prev_price, price):
        """TP's die tussen prev_price en price (gunstige richting) gepasseerd worden."""
        nonlocal realized
        if long:
            if not (prev_price < price):
                return
            if not p.tp1_done and prev_price < p.tp1_price <= price:
                realized += p.close_portion(p.q1, p.tp1_price, "TP1", dt, env)
                p.tp1_done = True
            if p.size_left <= 0:
                return
            if not p.tp2_done and prev_price < p.tp2_price <= price:
                realized += p.close_portion(p.q2, p.tp2_price, "TP2", dt, env)
                p.tp2_done = True
            if p.size_left <= 0:
                return
            if prev_price < p.tp3_price <= price:
                realized += p.close_portion(p.size_left, p.tp3_price, "TP3", dt, env)
        else:
            if not (prev_price > price):
                return
            if not p.tp1_done and prev_price > p.tp1_price >= price:
                realized += p.close_portion(p.q1, p.tp1_price, "TP1", dt, env)
                p.tp1_done = True
            if p.size_left <= 0:
                return
            if not p.tp2_done and prev_price > p.tp2_price >= price:
                realized += p.close_portion(p.q2, p.tp2_price, "TP2", dt, env)
                p.tp2_done = True
            if p.size_left <= 0:
                return
            if prev_price > p.tp3_price >= price:
                realized += p.close_portion(p.size_left, p.tp3_price, "TP3", dt, env)

    def sl_hit_check(prev_price, price):
        """SL-passage op ongunstige beweging. Geeft netto PnL of 0."""
        nonlocal realized
        if long:
            if prev_price > p.sl >= price:
                realized += p.close_portion(p.size_left, p.sl, sl_reason(), dt, env)
        else:
            if prev_price < p.sl <= price:
                realized += p.close_portion(p.size_left, p.sl, sl_reason(), dt, env)
        return realized

    o = float(bar["open"])
    h = float(bar["high"])
    l = float(bar["low"])
    c = float(bar["close"])

    if mode == "sl_first":
        # conservatief: erst SL-controle op de hele bar, dan updates, dan TP's
        if long:
            if l <= p.sl:
                return p.close_portion(p.size_left, p.sl, sl_reason(), dt, env)
            trail_update(h)
            be_check(h)
            if l <= p.sl:
                return p.close_portion(p.size_left, p.sl, sl_reason(), dt, env)
            tp_events(min(o, l), h)
        else:
            if h >= p.sl:
                return p.close_portion(p.size_left, p.sl, sl_reason(), dt, env)
            trail_update(l)
            be_check(l)
            if h >= p.sl:
                return p.close_portion(p.size_left, p.sl, sl_reason(), dt, env)
            tp_events(max(o, h), l)
        # zone-SL-update once per bar op de close (ook in sl_first-modus)
        if zones is not None and p.size_left > 0:
            update_zone_sl(p, zones, c, env)
        return realized

    # polyline-modus
    wps = [o, l, h, c] if c >= o else [o, h, l, c]
    for i in range(len(wps) - 1):
        if p.size_left <= 0:
            break
        p0, p1 = wps[i], wps[i + 1]
        if p1 == p0:
            continue
        up = p1 > p0
        if long:
            if up:
                trail_update(p1)
                be_check(p1)
                tp_events(p0, p1)
            else:
                sl_hit_check(p0, p1)
        else:
            if up:
                sl_hit_check(p0, p1)
            else:
                trail_update(p1)
                be_check(p1)
                tp_events(p0, p1)
    # zone-SL-update once per bar op de close (bot: na BE + trailing)
    if zones is not None and p.size_left > 0:
        update_zone_sl(p, zones, c, env)
    return realized


# =====================================================================
# 4) Backtest-engine
# =====================================================================
def run_backtest(env, bt_start=BT_START, bt_end=None, verbose=False, mode="polyline"):
    CONFIG = env["CONFIG"]
    analyse = env["analyse_entry_1h"]
    utbot_compute = env["utbot_compute"]
    wavetrend_compute = env["wavetrend_compute"]

    data = {}
    for coin in COINS:
        df1, df4 = load_coin(coin)
        k, d = stoch_4h(df4, CONFIG.HTF_STO_K_LEN, CONFIG.HTF_STO_K_SMOOTH,
                        CONFIG.HTF_STO_D_SMOOTH)
        data[coin] = {"df1": df1, "df4": df4, "sto_k": k, "sto_d": d}

    ref_ts = data["ETH"]["df1"]["ts"].values
    for coin in COINS:
        assert (data[coin]["df1"]["ts"].values == ref_ts).all(), f"ts mismatch {coin}"
    n_bars = len(ref_ts)
    bar_close = ref_ts + 3600_000  # sluitingstijd van elke 1H-bar (ms)

    if bt_end is None:
        bt_end = datetime.fromtimestamp(bar_close[-1] / 1000, timezone.utc)
    t_start = None
    t_end = n_bars - 1
    for t in range(n_bars):
        dt_close = datetime.fromtimestamp(bar_close[t] / 1000, timezone.utc)
        if dt_close >= bt_start:
            t_start = t
            break
    if t_start is None:
        raise RuntimeError("bt_start beyond data")
    for t in range(n_bars - 1, -1, -1):
        dt_close = datetime.fromtimestamp(bar_close[t] / 1000, timezone.utc)
        if dt_close <= bt_end:
            t_end = t
            break

    # 4H-index: voor elke 1H-bar t de laatste GESLOTEN 4H-bar
    df4 = data["ETH"]["df4"]
    ts4 = df4["ts"].values
    j4_of_t = np.zeros(n_bars, dtype=int)
    j = -1
    for t in range(n_bars):
        close_t = ref_ts[t] + 3600_000
        while j + 1 < len(ts4) and ts4[j + 1] + 4 * 3600_000 <= close_t:
            j += 1
        j4_of_t[t] = j

    positions: List[Pos] = []
    trades: List[Dict] = []
    signatures: Dict[Tuple, datetime] = {}
    cooldown_block: Dict[str, int] = {}
    equity = START_EQUITY
    cash_pnl = 0.0  # gerealiseerd netto (exits) min entry-kosten
    daily_pnl: Dict[str, float] = {}
    daily_stop_day: Optional[str] = None
    equity_curve = []  # (dt, equity)
    skip_counts: Dict[str, int] = {}
    n_analysis = 0
    n_quick = 0

    def skip(reason):
        skip_counts[reason] = skip_counts.get(reason, 0) + 1

    for t in range(t_start, t_end + 1):
        dt_close = datetime.fromtimestamp(bar_close[t] / 1000, timezone.utc)
        ams_day = dt_close.astimezone(AMS_TZ).date().isoformat()

        # --- 1) open posities beheren met bar t ---
        still_open = []
        for p in positions:
            df1 = data[p.coin]["df1"]
            bar = df1.iloc[t]
            lo = max(0, t - WINDOW + 1)
            win_p = df1.iloc[lo:t + 1]
            zones = env["smc_lite_zones_compute"](win_p, coin=p.coin)
            realized = manage_position(p, bar, dt_close, env, mode, zones=zones)
            cash_pnl += realized
            daily_pnl[ams_day] = daily_pnl.get(ams_day, 0.0) + realized
            if p.size_left <= 0:
                trades.append({
                    "coin": p.coin, "side": p.side,
                    "open_dt": p.open_dt.isoformat(), "close_dt": dt_close.isoformat(),
                    "entry": p.entry, "sl_initial": p.sl_initial, "sl_final": p.sl, "tp": p.tp,
                    "size": p.size0, "reason": p.reason,
                    "net_pnl": p.realized - p.entry_costs,
                    "risk_usdc": p.risk_usdc,
                    "risk_actual": abs(p.entry - p.sl_initial) * p.size0 * p.ct,
                })
                cooldown_block[p.coin] = t
                equity += 0.0  # cash_pnl bevat het al
            else:
                still_open.append(p)
        positions = still_open

        # dagstop (-3% gerealiseerd op AMS-dag, incl. entry-kosten)
        cur_eq = START_EQUITY + cash_pnl
        day_pnl = daily_pnl.get(ams_day, 0.0)
        daily_stopped = day_pnl <= -CONFIG.MAX_DAILY_LOSS_PCT * cur_eq

        # --- 2) entries evalueren op close van bar t ---
        for coin in COINS:
            if daily_stopped:
                continue
            if cooldown_block.get(coin) == t:
                skip("cooldown")
                continue
            if len(positions) >= CONFIG.MAX_POSITIONS:
                continue
            d = data[coin]
            df1 = d["df1"]
            lo = max(0, t - WINDOW + 1)
            win = df1.iloc[lo:t + 1]
            if len(win) < 100:
                continue
            j4 = j4_of_t[t]
            if j4 < 20:
                continue
            df4win = d["df4"].iloc[max(0, j4 - WINDOW + 1):j4 + 1]

            # snelle filters (exact dezelfde voorwaarden als analyse_entry_1h)
            ut_stop, ut_buy, ut_sell, ut_pos = utbot_compute(win)
            wt1, wt2, _, _ = wavetrend_compute(win)
            buy_recent = bool(ut_buy.iloc[-14:].any())
            sell_recent = bool(ut_sell.iloc[-14:].any())
            w1 = wt1.iloc[-1]
            w2 = wt2.iloc[-1]
            wt_bull = bool(np.isfinite(w1) and np.isfinite(w2) and w1 > w2)
            wt_bear = bool(np.isfinite(w1) and np.isfinite(w2) and w1 < w2)
            k4 = d["sto_k"].iloc[j4]
            d4 = d["sto_d"].iloc[j4]
            if not (np.isfinite(k4) and np.isfinite(d4)):
                continue
            htf_dir = 1 if k4 > d4 else (-1 if k4 < d4 else 0)
            quick_long = buy_recent and wt_bull and htf_dir == 1
            quick_short = sell_recent and wt_bear and htf_dir == -1
            if not (quick_long or quick_short):
                continue
            n_quick += 1

            res = analyse(win, coin=coin, df_4h=df4win)
            n_analysis += 1
            if not res.get("ok"):
                skip("analyse_not_ok")
                continue
            close_px = float(win["close"].iloc[-1])
            atr_now = res.get("atr") or 0.0

            for side in ("LONG", "SHORT"):
                if side == "LONG" and not res.get("long_entry"):
                    continue
                if side == "SHORT" and not res.get("short_entry"):
                    continue
                if any(p.coin == coin for p in positions):
                    skip("heeft_positie")
                    continue
                sig_ts = res.get("utbot_sig_ts_long" if side == "LONG" else "utbot_sig_ts_short")
                sig_key = (coin, side, str(sig_ts))
                last_sig = signatures.get(sig_key)
                if last_sig is not None and (dt_close - last_sig).total_seconds() < CONFIG.ENTRY_SIGNATURE_TTL_SEC:
                    skip("signature")
                    continue
                slip = env["get_slippage"](coin)
                fee = CONFIG.FEE_RATE
                price = close_px * (1.0 + slip) if side == "LONG" else close_px * (1.0 - slip)
                tp_ref = res.get("long_tp_ref" if side == "LONG" else "short_tp_ref")
                sl_ref = res.get("long_fictive_sl_ref" if side == "LONG" else "short_fictive_sl_ref")
                if tp_ref is None or sl_ref is None:
                    skip("geen_tp_sl_ref")
                    continue
                tp = env["quantize_price"](coin, tp_ref)
                sl = env["quantize_price"](coin, sl_ref)
                if side == "LONG":
                    if not sl < price:
                        skip("sl_ongeldig")
                        continue
                    if tp <= price:
                        skip("setup_te_oud")
                        continue
                else:
                    if not sl > price:
                        skip("sl_ongeldig")
                        continue
                    if tp >= price:
                        skip("setup_te_oud")
                        continue
                if abs(price - sl) / price > CONFIG.SL_ABS_MAX_DISTANCE_PCT:
                    skip("sl_te_ver")
                    continue
                min_tp = env["get_min_tp_distance_pct"](coin)
                if abs(tp - price) / price < min_tp:
                    skip("tp_te_dichtbij")
                    continue
                rt = env["get_roundtrip_cost_pct"](coin)
                if abs(tp - price) / price * CONFIG.PARTIAL_TP_LEVEL_1 < CONFIG.TP1_MIN_ROUNDTRIP_MULT * rt:
                    skip("tp1_te_klein")
                    continue
                lev = CONFIG.get_leverage(coin)
                cur_eq = START_EQUITY + cash_pnl
                size, notional, margin, risk_usdc, risk_after_fees, roundtrip = \
                    env["compute_size_for_risk"](cur_eq, price, sl,
                                                 CONFIG.get_risk_pct(coin), lev, coin)
                if size is None or size <= 0 or risk_after_fees <= 0:
                    skip("sizing_mislukt")
                    continue
                if margin > cur_eq:
                    skip("margin_te_groot")
                    continue
                # partial TP prices
                level2 = res.get("effective_tp_level_2") or CONFIG.PARTIAL_TP_LEVEL_2
                tp_prices = env["compute_partial_tp_prices"](price, tp, side,
                                                             CONFIG.PARTIAL_TP_LEVEL_1, level2)
                if tp_prices[0] is None:
                    skip("tp_prices_ongeldig")
                    continue
                entry_costs = notional * (fee + slip)
                be_target = env["compute_guaranteed_floor_sl"](price, side, coin)
                ctx_entry = {
                    "fee": fee, "slip": slip,
                    "level1": CONFIG.PARTIAL_TP_LEVEL_1, "level2": level2,
                    "f1": CONFIG.PARTIAL_TP_FRACTION_1, "f2": CONFIG.PARTIAL_TP_FRACTION_2,
                    "atr": atr_now, "risk_usdc": risk_usdc,
                    "entry_costs": entry_costs, "be_target": be_target,
                    "dt": dt_close, "tp_prices": tp_prices,
                }
                p = Pos(coin, side, price, sl, tp, size, ctx_entry)
                positions.append(p)
                cash_pnl -= entry_costs
                daily_pnl[ams_day] = daily_pnl.get(ams_day, 0.0) - entry_costs
                signatures[sig_key] = dt_close
                if verbose:
                    print(f"[{dt_close}] OPEN {side} {coin} @ {price:.5f} sl={sl:.5f} tp={tp:.5f} size={size}")

        # equity curve (realized cash + open posities op close gemarkt)
        eq = START_EQUITY + cash_pnl
        for p in positions:
            close_px = float(data[p.coin]["df1"]["close"].iloc[t])
            if p.side == "LONG":
                gross = (close_px - p.entry) * p.size_left * p.ct
            else:
                gross = (p.entry - close_px) * p.size_left * p.ct
            exit_costs = close_px * p.size_left * p.ct * (p.fee + p.slip)
            eq += gross - exit_costs
        equity_curve.append((dt_close, eq))

    # open posities aan het einde forceren sluiten (mark-to-market)
    for p in positions:
        df1 = data[p.coin]["df1"]
        last_close = float(df1["close"].iloc[t_end])
        last_dt = datetime.fromtimestamp(bar_close[t_end] / 1000, timezone.utc)
        if p.side == "LONG":
            gross = (last_close - p.entry) * p.size_left * p.ct
        else:
            gross = (p.entry - last_close) * p.size_left * p.ct
        exit_costs = last_close * p.size_left * p.ct * (p.fee + p.slip)
        p.realized += gross - exit_costs
        p.reason = "EOD"
        p.close_dt = last_dt
        trades.append({
            "coin": p.coin, "side": p.side,
            "open_dt": p.open_dt.isoformat(), "close_dt": last_dt.isoformat(),
            "entry": p.entry, "sl_initial": p.sl_initial, "sl_final": p.sl, "tp": p.tp,
            "size": p.size0, "reason": "EOD",
            "net_pnl": p.realized - p.entry_costs,
            "risk_usdc": p.risk_usdc,
            "risk_actual": abs(p.entry - p.sl_initial) * p.size0 * p.ct,
        })

    stats = {
        "period_start": datetime.fromtimestamp(bar_close[t_start] / 1000, timezone.utc).isoformat(),
        "period_end": datetime.fromtimestamp(bar_close[t_end] / 1000, timezone.utc).isoformat(),
        "n_bars": t_end - t_start + 1,
        "n_quick_filters": n_quick,
        "n_analyses": n_analysis,
        "start_equity": START_EQUITY,
        "skip_counts": skip_counts,
        "log_counts": env["log"].count,
    }
    return trades, equity_curve, stats, START_EQUITY + cash_pnl


def summarize(trades, equity_curve, stats, final_equity):
    eqs = [e for _, e in equity_curve]
    total_pnl = final_equity - stats["start_equity"]
    ret_pct = total_pnl / stats["start_equity"] * 100.0
    peak = -1e18
    max_dd = 0.0
    for e in eqs:
        peak = max(peak, e)
        if peak > 0:
            max_dd = max(max_dd, (peak - e) / peak * 100.0)
    n = len(trades)
    wins = [t for t in trades if t["net_pnl"] > 0]
    losses = [t for t in trades if t["net_pnl"] <= 0]
    win_rate = len(wins) / n * 100.0 if n else 0.0
    gross_win = sum(t["net_pnl"] for t in wins)
    gross_loss = abs(sum(t["net_pnl"] for t in losses))
    profit_factor = gross_win / gross_loss if gross_loss > 0 else float("inf")
    reasons = {}
    per_coin = {}
    for t in trades:
        reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
        c = per_coin.setdefault(t["coin"], {"n": 0, "pnl": 0.0})
        c["n"] += 1
        c["pnl"] += t["net_pnl"]
    print("=" * 70)
    print("BACKTEST RESULTAAT - FluidStochrangeslip2b (v202), 1H, 8 coins")
    print("=" * 70)
    print(f"Periode          : {stats['period_start']}  ->  {stats['period_end']}")
    print(f"Bars             : {stats['n_bars']} (1H) | analyses: {stats['n_analyses']}")
    print(f"Start equity     : ${stats['start_equity']:,.2f}")
    print(f"Final equity     : ${final_equity:,.2f}")
    print(f"Netto PnL        : ${total_pnl:,.2f}  ({ret_pct:+.2f}%)")
    print(f"Max drawdown     : {max_dd:.2f}%")
    print(f"Trades           : {n}  (winst: {len(wins)}, verlies: {len(losses)}, winrate: {win_rate:.1f}%)")
    print(f"Profit factor    : {profit_factor:.2f}")
    if n:
        print(f"Gem. trade       : ${total_pnl / n:,.2f}")
    print("-" * 70)
    print("Exits per reden  :", dict(sorted(reasons.items(), key=lambda kv: -kv[1])))
    print("Per coin         :")
    for c, v in sorted(per_coin.items(), key=lambda kv: kv[1]["pnl"]):
        print(f"  {c:5s}: {v['n']:3d} trades  PnL ${v['pnl']:+9.2f}")
    print("-" * 70)
    print("Skip-redenen     :", dict(sorted(stats["skip_counts"].items(), key=lambda kv: -kv[1])))
    print("=" * 70)
    return {
        "total_pnl": total_pnl, "ret_pct": ret_pct, "max_dd": max_dd,
        "n_trades": n, "win_rate": win_rate, "profit_factor": profit_factor,
        "reasons": reasons, "per_coin": per_coin,
    }


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--smoke", action="store_true", help="korte testperiode")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--mode", default="polyline", choices=["polyline", "sl_first"],
                    help="intrabar-simulatie: polyline (centraal) of sl_first (pessimistisch)")
    args = ap.parse_args()

    t0 = time.time()
    env = extract_bot_env()
    print(f"Bot-code geextraheerd ({time.time() - t0:.1f}s) | mode={args.mode}")

    bt_start = BT_START
    bt_end = None
    if args.smoke:
        bt_start = datetime(2026, 12, 16, tzinfo=timezone.utc)
    trades, curve, stats, final_eq = run_backtest(env, bt_start, bt_end, args.verbose,
                                                  mode=args.mode)
    print(f"Backtest gedraaid ({time.time() - t0:.1f}s)")
    summarize(trades, curve, stats, final_eq)
    out = os.path.join(SCRIPT_DIR, "smoke" if args.smoke else "results")
    os.makedirs(out, exist_ok=True)
    suffix = "" if args.mode == "polyline" else f"_{args.mode}"
    pd.DataFrame(trades).to_csv(f"{out}/trades{suffix}.csv", index=False)
    with open(f"{out}/summary{suffix}.json", "w") as f:
        json.dump({"stats": stats, "final_equity": final_eq, "mode": args.mode}, f, indent=2, default=str)
    print(f"Trades weggeschreven naar {out}/trades{suffix}.csv")


if __name__ == "__main__":
    main()
