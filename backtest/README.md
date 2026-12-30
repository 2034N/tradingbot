# Backtest — FluidStochrangeslip2b (v202)

3-maanden backtest van de OKX 1H trading bot. De entry-logica wordt **1:1
extraheerd uit de bot zelf via `ast`** (`FluidStochrangeslip2b.py`), zodat de
backtest exact de eigen functies van de bot gebruikt (SMC Lite zones, UT Bot,
WaveTrend, 4H stochastic, SL/TP-keuzes). Positie-beheer (partial TP's, BE-SL,
trailing) wordt per 1H-bar gesimuleerd.

## Bestanden

- `backtest.py` — backtest-engine
- `fetch_data.py` — downloadt 1H/4H candles van OKX (publieke API, USDT-SWAP)
- `FluidStochrangeslip2b.py` — de geteste bot-versie (bron van de strategie-functies)
- `results/` — resultaten van de run 30 sep → 30 dec 2026
  - `REPORT.md` — bevindingen en conclusie
  - `trades.csv` / `trades_sl_first.csv` — alle trades (polyline resp. SL-first)
  - `summary*.json` — statistieken

## Usage

```bash
pip install -r requirements.txt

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

## Bot v203 improvements

De volledige bot in `FluidStochrangeslip2b.py` bevat nu configureerbare
verbeteringen voor expectancy en drawdown:

- `RISK_PER_TRADE_PCT=0.003`, `MAX_OPEN_POSITIONS=2`, `DAILY_STOP_LOSS=0.02`
  en `CORRELATION_MAX_SAME_DIRECTION=2` als defaults.
- `RANGE_DETECTION_ENABLED=True` en `TP3_ZONE_CAP_ENABLED=False` als defaults.
- `RISK_REWARD=2.0` en `MIN_TP_R_MULT=1.2` voor een minimale-effective-R-filter.
- `BE_SL_MIN_PROGRESS_R=0.5`: BE-SL wordt pas actief na 0,5R winst.
- Zone-SL wordt niet meer verruimd nadat BE-SL of trailing actief is.
- Risk-based sizing gebruikt de orderwaarde voor fees en marge en laat een
  kleinere geldige positie toe als de minimale partial-split te riskant is.

Deze instellingen zijn env-overschrijfbaar. PAPER blijft de default; LIVE
vereist nog steeds expliciete API-keys en `ALLOW_LIVE=true`.

## Tests

```bash
python -m unittest discover -s backtest -p 'test_*.py' -v
python -m py_compile backtest/FluidStochrangeslip2b.py backtest/backtest.py
```

De unit-tests controleren risk-based sizing, vertraagde BE-SL en de nieuwe
defaults. Volledige backtests blijven indicatief vanwege USDT-proxydata,
statische slippage en 1H-intrabar-ambiguïteit.
