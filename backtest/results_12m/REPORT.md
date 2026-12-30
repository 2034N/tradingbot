# Backtest rapport — FluidStochrangeslip2b (v202), 12 maanden

- **Periode:** 30 dec 2025 20:00 UTC → 30 dec 2026 20:00 UTC
- **Bars:** 8.761 1H-bars per coin
- **Coins:** ETH, AAVE, APE, SOL, ADA, AVAX, XRP en LINK
- **Data:** OKX USDT-SWAP (proxy voor de x-perp-markt; de x-perp-historie was niet voor het volledige jaar beschikbaar)
- **Start equity:** $1.000, met de bot-defaults: 0,5% risico per trade, max. 3 posities en 2x hefboom

## Resultaat

| | Centraal (polyline) | Pessimistisch (SL-first) |
|---|---:|---:|
| Netto PnL | **-$280,19 (-28,02%)** | **-$373,35 (-37,33%)** |
| Final equity | $719,81 | $626,65 |
| Trades | 1.533 | 1.536 |
| Winrate | 80,0% | 80,6% |
| Profit factor | 0,64 | 0,47 |
| Max drawdown | 28,70% | 37,92% |

**Conclusie:** de bot verloor in beide intrabar-modellen geld over 12 maanden. De hoge winrate van circa 80% is niet voldoende om de verliezen op SL-exits te compenseren.

## Per coin (polyline)

| Coin | Trades | Netto PnL | Winrate |
|---|---:|---:|---:|
| SOL | 30 | -$50,18 | 50,0% |
| AVAX | 317 | -$45,60 | 80,8% |
| APE | 345 | -$45,53 | 79,4% |
| LINK | 289 | -$40,64 | 83,0% |
| AAVE | 311 | -$36,12 | 80,4% |
| XRP | 13 | -$28,98 | 46,2% |
| ADA | 224 | -$21,72 | 82,1% |
| ETH | 4 | -$11,42 | 25,0% |

ETH heeft zeer weinig trades omdat de risk-based sizing bij $1.000 equity vaak faalt. Er waren 4.902 `sizing_mislukt`-skips in de polyline-run.

## Maandresultaat (polyline, op sluitdatum)

| Maand | Trades | Netto PnL |
|---|---:|---:|
| dec 2025 | 4 | +$4,48 |
| jan 2026 | 138 | -$51,43 |
| feb 2026 | 120 | -$21,41 |
| mrt 2026 | 130 | -$11,11 |
| apr 2026 | 118 | -$16,31 |
| mei 2026 | 127 | -$30,83 |
| jun 2026 | 137 | -$24,98 |
| jul 2026 | 150 | -$4,88 |
| aug 2026 | 116 | -$83,27 |
| sep 2026 | 105 | +$8,32 |
| okt 2026 | 109 | -$15,31 |
| nov 2026 | 123 | -$24,18 |
| dec 2026 | 156 | -$9,28 |

## Exit-analyse (polyline)

| Exit-reden | Aantal | Netto PnL |
|---|---:|---:|
| BE-SL | 932 | +$283,85 |
| SL | 305 | -$781,29 |
| TP3 | 257 | +$158,20 |
| Trailing-SL | 37 | +$59,92 |
| EOD | 2 | -$0,87 |

De BE-SL realiseert veel kleine winsten, maar de 305 gewone SL-exits kosten samen $781,29. Die asymmetrie is de belangrijkste verklaring voor de negatieve expectancy ondanks de hoge winrate.

De mediane TP/aanvankelijke-SL-afstandsverhouding is ongeveer **0,90R**; 100% van de trades ligt onder het strategie-doel van 1,5R en 54,6% onder 1,0R. Dit is consistent met de bestaande bevinding dat de TP3 zone-cap de effectief beschikbare reward verkleint.

## Reproduceerbaarheid

```bash
cd backtest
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

## Kanttekeningen

- USDT-SWAP is een proxy; funding rates zijn niet meegenomen.
- Statische slippage vervangt dynamische orderbook-slippage.
- Intrabar-volgorde is onzeker bij 1H-OHLC; daarom worden polyline en SL-first naast elkaar gerapporteerd.
- De EOD-mark-to-market is verwerkt in `final_equity`; `start equity + som(trade-PnL)` komt exact overeen met de gerapporteerde eind-equity.
- Dit is een indicatieve backtest, geen garantie voor liveresultaten.
