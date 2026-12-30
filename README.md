# tradingbot

## 3-maanden backtest

`backtest_fluidtrades.py` backtest de strategie uit `FluidStochrangeslip2c` v203. Standaard loopt de backtest over de laatste 3 maanden en gebruikt de coins ETH, AAVE, APE, SOL, ADA, AVAX, XRP en LINK.

### Installatie

```bash
python -m pip install -r requirements.txt
```

### Starten

```bash
python backtest_fluidtrades.py
```

Een expliciete periode voor alleen ETH:

```bash
python backtest_fluidtrades.py \
  --coins ETH \
  --start 2026-09-30T00:00:00Z \
  --end 2026-12-30T23:59:59Z \
  --output-dir backtest_results
```

Een datum zonder tijd bij `--end` is inclusief die hele dag. Een datum zonder tijd bij `--start` start om 00:00 UTC.

### Resultaten

De backtest schrijft drie bestanden naar `--output-dir`:

- `summary.json`: rendement, trades, winrate, profit factor, drawdown, Sharpe en entry-skips.
- `trades.csv`: alle gesloten posities met PnL en exit-reden.
- `equity_curve.csv`: equity per 1H-bar.

### Gemodelleerde instellingen

- Start-equity: 150 USDC, instelbaar met `--equity`.
- Risico per trade: 0,5%; leverage: 2x; max. 3 posities.
- Dagstop: -3%; entry op gesloten 1H-candle en uitvoering op de volgende 1H-open.
- SMC Lite-zones, UT Bot, WaveTrend-omkering en 4H-Stochastic 7/3/3.
- RR 1:1,5, partial TP's, BE-SL, trailing stop, fees en slippage.
- Bij zowel SL als TP in dezelfde OHLC-candle wordt conservatief de SL eerst aangenomen.
- Open posities aan het einde van de periode worden tegen de laatste close gesloten.

De candle-data komt van OKX `history-candles`. Standaard gebruikt de backtest de contractgrootte en tick-size uit de bot. Met `--okx-instrument-specs` worden de actuele OKX-specificaties gebruikt; dat kan de position sizing ingrijpend wijzigen.

### Tests

```bash
python -m unittest -v test_backtest_fluidtrades.py
```

Deze backtest is een onderzoekshulpmiddel en geen garantie voor live-resultaten.
