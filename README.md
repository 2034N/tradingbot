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
- Risico per trade: 0,5%; leverage: 2x; max. 3 posities; minimaal 4 contracten via `--min-contracts` (default 4).
- Dagstop: -3%; entry op gesloten 1H-candle en uitvoering op de volgende 1H-open.
- Exits tijdens een candle krijgen de candle-close als exit-timestamp; de cooldown gebruikt het candles open-moment.
- De bestaande SL wordt gecontroleerd voordat de zone-SL wordt verruimd.
- SMC Lite-zones, UT Bot, WaveTrend-omkering en 4H-Stochastic 7/3/3.
- RR 1:1,5, partial TP's, BE-SL, trailing stop, fees en slippage.
- Bij zowel SL als TP in dezelfde OHLC-candle wordt conservatief de SL eerst aangenomen.
- Open posities aan het einde van de periode worden tegen de laatste close gesloten.

De candle-data komt van OKX `history-candles`. Standaard gebruikt de backtest de contractgrootte en tick-size uit de bot. Met `--okx-instrument-specs` worden de actuele OKX-specificaties gebruikt; dat kan de position sizing ingrijpend wijzigen.

### Onderzoeksopties

De standaardinstellingen blijven gelijk aan de bot. Voor onderzoek zijn deze flags beschikbaar:

- `--min-contracts N`: minimumaantal contracten; default 4.
- `--cap-zone-sl-widening`: de zone-SL mag niet verder van de entry komen dan het initiële risico.
- `--no-dynamic-zone-sl`: dynamische verruiming van de zone-SL uitschakelen.
- `--no-partial-tp`: partial-TP's uitschakelen.
- `--no-trailing`: trailing stop uitschakelen.
- `--no-be-sl`: break-even-SL uitschakelen.

Een lightweight prefilter versnelt de backtest zonder de entry-signalen te wijzigen.

### Bevindingen uit de trade-analyse

- De 16 SL-trades leverden samen **−5,135 USDC** op; de 12 TP3-trades samen **+0,607 USDC**.
- BE-SL, dynamische zone-SL en trailing beperkten in deze test de resultaten.
- De variant `--no-be-sl --no-dynamic-zone-sl --no-trailing` gaf over alle 8 coins **−1,612 USDC**, 28 trades, een winrate van **71,43%** en een profit factor van **0,632**. Deze variant was nog steeds verliesgevend.
- De standaardrun reproduceert de oorspronkelijke output exact: **29 trades en −4,737 USDC**.

Dit zijn experimenten op dezelfde periode en geen bewijs van toekomstige winst.

### Tests

```bash
python -m unittest -v test_backtest_fluidtrades.py
```

Deze backtest is een onderzoekshulpmiddel en geen garantie voor live-resultaten.
