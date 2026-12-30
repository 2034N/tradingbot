# Backtest rapport — FluidStochrangeslip2b (v202), 3 maanden

**Periode:** 30 sep 2026 → 30 dec 2026 (2.203 1H-bars)
**Coins:** ETH, AAVE, APE, SOL, ADA, AVAX, XRP, LINK (OKX USDT-SWAP)
**Start equity:** $1.000 · bot-defaults (0,5% risk/trade, max 3 posities, 2x leverage)

## Resultaat

| | Centraal (polyline) | Pessimistisch (SL-first) |
|---|---|---|
| Netto PnL | **-$59,83 (-5,98%)** | -$110,67 (-11,07%) |
| Final equity | $940,17 | $889,33 |
| Trades / winrate | 406 / 81,3% | 414 / 81,9% |
| Profit factor | 0,72 | 0,46 |
| Max drawdown | 6,32% | 11,18% |

**Conclusie: de bot verloor in deze 3 maanden geld**, ondanks een winrate van ~81%.

## Exit-analyse (polyline)

| Exit-reden | Aantal | Gem. R (netto / werkelijk risico) |
|---|---|---|
| BE-SL | 253 | +0,12R |
| TP3 | 63 | +0,28R |
| Trailing-SL | 14 | +0,68R |
| SL | 75 | -1,06R |
| EOD | 1 | -0,48R |

De BE-SL pakt 62% van de trades af voor een minieme winst, terwijl de 75
SL-exits ~1R verliezen. Dit asymmetrie bepaalt de negatieve expectancy.

## Belangrijkste bevinding: TP3 zone-cap verlaagt de R:R

De v202 **TP3 zone-cap** (default AAN) caps de TP onder de tegenoverliggende
zone. In een steekproef van entry-signalen was **60% van de TP's gecapt**, met
een mediane TP/risico-verhouding van ~1,19 (minimum 0,48) i.p.v. het
strategie-doel van 1,5R. In de volledige trade-set is de mediane TP/SL-afstandsverhouding
slechts ~0,37. De strategie draait dus vaak met een effectie R:R onder 1:1,
terwijl de BE-SL toch ~+0,5% vastzet en SL's ~1R kosten.

## Per periode en per coin (polyline)

Per maand: sep +$1,19 · okt -$17,66 · nov -$29,31 · dec -$14,81.

| Coin | Trades | PnL |
|---|---|---|
| APE | 88 | -$13,62 |
| XRP | 9 | -$13,11 |
| AAVE | 74 | -$12,29 |
| SOL | 10 | -$11,13 |
| ADA | 69 | -$5,02 |
| AVAX | 80 | -$3,03 |
| LINK | 76 | -$2,38 |
| ETH | 0 | niet getraded (sizing bij $1.000 equity) |

## Kanttekeningen

- Intrabar-ambiguïteit (SL én TP in dezelfde 1H-bar) is de grootste
  onzekerheid: het resultaat ligt tussen **-6% en -11%**.
- Statische slippage i.p.v. dynamische orderbook-slippage; signalen op
  gesloten bars (geen vormende bar); USDT≈USD.
- Sizing is equity-afhankelijk: 1.141 entries werden geblokkeerd door sizing
  bij $1.000 equity. Bij een grotere accountwaarde draaien meer coins mee
  (o.a. ETH).
