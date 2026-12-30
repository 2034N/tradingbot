"""Fetch 1H/4H OHLCV candles from OKX public API for the bot's 8 coins.

Uses USDT-margined perpetual swaps (USDT-SWAP); USDT ~ USD for backtest purposes.
Storage: ${DATA_DIR:-<script_dir>/data}/<COIN>_<TF>.csv with columns:
ts (ms, bar open), open, high, low, close, volume
Rows sorted ascending by ts. Only CLOSED bars are kept (confirm == 1
or ts + interval <= now). Use --start to choose the first download date.
"""
import json
import os
import time
from datetime import datetime, timezone

import requests

COINS = ["ETH", "AAVE", "APE", "SOL", "ADA", "AVAX", "XRP", "LINK"]
BASE = "https://www.okx.com"
OUT = os.environ.get("DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
START_TS = int(datetime(2026, 8, 15, tzinfo=timezone.utc).timestamp() * 1000)
INTERVAL_MS = {"1H": 3600_000, "4H": 4 * 3600_000}

os.makedirs(OUT, exist_ok=True)
s = requests.Session()


def fetch_candles(inst_id: str, bar: str, limit: int = 300):
    r = s.get(f"{BASE}/api/v5/market/candles",
              params={"instId": inst_id, "bar": bar, "limit": limit}, timeout=20)
    r.raise_for_status()
    j = r.json()
    if j.get("code") != "0":
        raise RuntimeError(f"{inst_id} {bar}: {j}")
    return j["data"]


def fetch_history(coin: str, tf: str):
    inst_id = f"{coin}-USDT-SWAP"
    iv = INTERVAL_MS[tf]
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    rows = []
    after = None
    prev_oldest = None
    while True:
        params = {"instId": inst_id, "bar": tf, "limit": 300}
        if after is not None:
            params["after"] = str(after)
        r = s.get(f"{BASE}/api/v5/market/history-candles", params=params, timeout=20)
        r.raise_for_status()
        j = r.json()
        if j.get("code") != "0":
            raise RuntimeError(f"{inst_id} {tf}: {j}")
        data = j["data"]
        if not data:
            break
        rows.extend(data)
        oldest = int(data[-1][0])
        if oldest <= START_TS:
            break
        if prev_oldest is not None and oldest >= prev_oldest:
            break  # geen voortgang -> stop om oneindige lus te vermijden
        prev_oldest = oldest
        after = oldest
        time.sleep(0.15)
    # dedupe + filter
    seen = {}
    for d in rows:
        ts = int(d[0])
        seen[ts] = d
    out = []
    for ts in sorted(seen):
        if ts < START_TS:
            continue
        if ts + iv > now_ms:  # nog vormende bar -> overslaan
            continue
        d = seen[ts]
        out.append([ts, float(d[1]), float(d[2]), float(d[3]), float(d[4]), float(d[5])])
    return out


def main():
    import argparse

    global OUT, START_TS
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2026-08-15T00:00:00Z")
    ap.add_argument("--output-dir", default=OUT)
    args = ap.parse_args()
    start = datetime.fromisoformat(args.start.replace("Z", "+00:00"))
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    START_TS = int(start.astimezone(timezone.utc).timestamp() * 1000)
    OUT = os.path.abspath(args.output_dir)
    os.makedirs(OUT, exist_ok=True)
    for coin in COINS:
        for tf in ("1H", "4H"):
            path = f"{OUT}/{coin}_{tf}.csv"
            rows = fetch_history(coin, tf)
            with open(path, "w") as f:
                f.write("ts,open,high,low,close,volume\n")
                for r in rows:
                    f.write(",".join(str(x) for x in r) + "\n")
            first = datetime.fromtimestamp(rows[0][0] / 1000, timezone.utc) if rows else "?"
            last = datetime.fromtimestamp(rows[-1][0] / 1000, timezone.utc) if rows else "?"
            print(f"{coin} {tf}: {len(rows)} bars | {first} -> {last}")
            time.sleep(0.2)


if __name__ == "__main__":
    main()
