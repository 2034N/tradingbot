# Backtest rapport — FluidStochrangeslip2b (v202), 3 maanden

**Versie met zone-SL-update** (1:1 port van `_update_zone_sl_locked`, bot.py:6364).

**Periode:** 30 sep 2026 → 30 dec 2026 (2.203 1H-bars)
**Coins:** ETH, AAVE, APE, SOL, ADA, AVAX, XRP, LINK (OKX USDT-SWAP)
**Start equity:** $1.000 · bot-defaults (0,5% risk/trade, max 3 posities, 2x leverage)

## Resultaat

| | Centraal (polyline) | Pessimistisch (SL-first) |
|---|---|---|
| Netto PnL | **-$63,45 (-6,35%)** | -$113,02 (-11,30%) |
| Final equity | $936,55 | $886,98 |
| Trades / winrate | 305 / 73,8% | 411 / 81,8% |
| Profit factor | 0,68 | 0,46 |
| Max drawdown | 6,61% | 11,42% |

**Conclusie: de bot verloor in deze 3 maanden geld**, ondanks een hoge winrate.

## Wat is toegevoegd t.o.v. de vorige versie

De bot verruimt de SL tijdens een open trade wanneer de relevante supply/demand-zone
verplaatst of vervangen wordt (`_update_zone_sl_locked`). Deze zone-SL-update was in de
eerste backtest-versie nog niet gesimuleerd. Nu is hij 1:1 toegevoegd:
- Selectie van de dichtstbijzijnde levende zone van het juiste type.
- SL wordt alleen **verruimd** (nooit aangescherpt), mits de kandidaat aan de
  beschermende kant van de prijs blijft en vóór de TP ligt.
- Evaluatie once per bar op de close (zones wijzigen alleen per bar).

Effect: 33 ZONE-SL-exits (polyline). BE-SL-exits dalen van 253 naar 140 omdat de
verruimde SL de BE-vloer kan passeren (de bot controleert daar niet op — aandachtspunt).

## Exit-analyse (polyline, met zone-SL)

| Exit-reden | Aantal | Gem. R (netto / werkelijk risico bij entry) |
|---|---|---|
| BE-SL | 140 | +0,10R |
| TP3 | 67 | +0,39R |
| TRAILING-SL | 16 | +0,74R |
| ZONE-SL | 33 | -0,76R |
| SL | 48 | -1,03R |
| EOD | 1 | -0,38R |

## Belangrijkste bevinding: TP3 zone-cap verlaagt de R:R

De v202 **TP3 zone-cap** (default AAN) caps de TP onder de tegenoverliggende zone.
In een steekproef van entry-signalen was **60% van de TP's gecapt**, met een mediane
TP/risico-verhouding van ~1,19 (minimum 0,48) i.p.v. het strategie-doel van 1,5R.
De strategie draait dus vaak met een effectieve R:R onder 1:1.

## Per periode en per coin (polyline)

Per maand: sep +$0,93 · okt -$20,65 · nov -$26,61 · dec -$17,68.

| Coin | Trades | PnL |
|---|---|---|
| ADA | 54 | -$17,62 |
| XRP | 5 | -$12,50 |
| APE | 60 | -$11,38 |
| SOL | 4 | -$6,37 |
| AVAX | 61 | -$6,21 |
| AAVE | 66 | -$5,44 |
| LINK | 55 | -$4,48 |
| ETH | 0 | niet getraded (sizing bij $1.000 equity) |

## Kanttekeningen

- Intrabar-ambiguïteit (SL én TP in dezelfde 1H-bar) is de grootste onzekerheid:
  het resultaat ligt tussen **-6,35% en -11,30%**.
- Zone-SL-update wordt once per bar geëvalueerd op de close (live gebeurt dit continu
  op elke tick) — approximatie.
- Statische slippage i.p.v. dynamische orderbook-slippage; signalen op gesloten bars
  (geen vormende bar); USDT≈USD.
- Sizing is equity-afhankelijk: bij $1.000 equity falen veel entries op sizing
  (o.a. ETH draait niet mee).
