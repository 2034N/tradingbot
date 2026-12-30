# Backtest — FluidStochrangeslip2b (v202)

Backtests van de OKX 1H trading bot over 3 en 12 maanden. De entry-logica wordt **1:1
extraheerd uit de bot zelf via `ast`** (`FluidStochrangeslip2b.py`), zodat de
backtest exact de eigen functies van de bot gebruikt (SMC Lite zones, UT Bot,
WaveTrend, 4H stochastic, SL/TP-keuzes). Positie-beheer (partial TP's, BE-SL,
trailing) wordt per 1H-bar gesimuleerd.

## 12-maandsrun

De extra 12-maandsrun gebruikt dezelfde engine en botversie, maar bewaart haar
resultaten apart in `results_12m/` zodat de bestaande 3-maandsrun intact blijft.

```bash
python3 fetch_data.py --start 2025-12-01T00:00:00Z
DATA_DIR="$PWD/data" python3 backtest.py \
  --start 2025-12-30T20:00:00Z \
  --end 2026-12-30T20:00:00Z \
  --start-equity 1000 \
  --output-dir results_12m \
  --mode polyline
DATA_DIR="$PWD/data" python3 backtest.py \
  --start 2025-12-30T20:00:00Z \
  --end 2026-12-30T20:00:00Z \
  --start-equity 1000 \
  --output-dir results_12m \
  --mode sl_first
```

Resultaat: polyline **-$280,19 (-28,02%)**, SL-first **-$373,35 (-37,33%)**.
Zie [results_12m/REPORT.md](results_12m/REPORT.md) voor de volledige analyse.
De EOD-boeking is gecorrigeerd voor nieuwe runs; de historische `results/`-bestanden
zijn niet opnieuw gegenereerd.
`--start`, `--end`, `--start-equity` en `--output-dir` maken de engine ook voor
andere periodes en accountgroottes herbruikbaar.

## Bestanden

- `backtest.py` — backtest-engine
- `fetch_data.py` — downloadt 1H/4H candles van OKX (publieke API, USDT-SWAP)
- `FluidStochrangeslip2b.py` — de geteste bot-versie (bron van de strategie-functies)
- `results/` — resultaten van de run 30 sep → 30 dec 2026
  - `REPORT.md` — bevindingen en conclusie
  - `trades.csv` / `trades_sl_first.csv` — alle trades (polyline resp. SL-first)
  - `summary*.json` — statistieken
- `results_12m/` — resultaten van de run 30 dec 2025 → 30 dec 2026
  - `REPORT.md` — bevindingen en conclusie
  - `trades.csv` / `trades_sl_first.csv` — alle trades (polyline resp. SL-first)
  - `summary*.json` — statistieken

## Usage

```bash
pip install pandas numpy requests

# 1) data downloaden (1H + 4H, 8 coins, vanaf 2026-08-15)
python3 fetch_data.py

# 2) backtest draaien (3 maanden, polyline-intrabar-simulatie)
python3 backtest.py

# pessimistische grens (SL wint bij ambiguïteit in dezelfde bar)
python3 backtest.py --mode sl_first

# korte testperiode
python3 backtest.py --smoke
```

Optionele env-variabelen: `BOT_PATH`, `DATA_DIR`.

## Aannames

- Signalen op elke **gesloten** 1H-bar; entry op de close plus statische slippage.
- Intrabar-ambiguïteit: `polyline` (open→low→high→close naar candlerichting,
  centraal) of `sl_first` (SL wint altijd, pessimistische grens).
- Dynamische orderbook-slippage wordt vervangen door statische defaults.
- OKX USDT-SWAP specificaties (ctVal/tickSz) i.p.v. bot-fallbacks.
- Cooldown 300s: her-entry in dezelfde coin in dezelfde bar wordt geblokkeerd.
- Start equity $1.000; sizing is equity-afhankelijk (bij kleinere equity falen
  meer entries op `sizing_mislukt`, o.a. ETH).
