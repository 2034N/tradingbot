# tradingbot

5m scalping bot voor OKX X-Perps met Ripster EMA 100/200, RSI Cyclic Smoothed 34, ATR Stop Loss Finder en een FluidTrades SMC Lite 30m-filter.

## Installatie

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

Zet de OKX-inloggegevens als omgevingvariabelen `OKX_API_KEY`, `OKX_API_SECRET` en `OKX_API_PASSPHRASE`. De bot start standaard in PAPER-mode. LIVE-mode vereist bovendien `TRADING_MODE=LIVE`, `ALLOW_LIVE=true` en geldige API-sleutels.

## Entry-instellingen

- `RSI_ADAPTIVE_BANDS_ENABLED=true` gebruikt de adaptieve RSI-cyclic bands naast de vaste 30/70-extremen.
- `ENTRY_SIGNATURE_TTL_SEC=3600` laat een entry-signature na één uur verlopen; een nieuwe signaalbar geeft altijd een nieuwe signature.
- `TP_MIN_DISTANCE_ENABLED=true` blokkeert entries waarvan de TP niet boven fees, slippage en winstmarge uitkomt.
- Gesloten 5m-candles, EMA-richting, ATR-SL, RR 1:1.5, cooldown, dagstop en positielimieten blijven actief.

## SMC 30m-filter

- `SMC_FILTER_ENABLED=true` activeert de Supply/Demand-filter op gesloten 30m-candles.
- `SMC_REQUIRE_CONFIRMATION=true` vereist een bearish supplybevestiging voor SHORT en een bullish demandbevestiging voor LONG.
- SHORT wordt geblokkeerd in of direct boven een demandzone; LONG wordt geblokkeerd in of direct onder een supplyzone.
- `SMC_FETCH_LIMIT=1000` en `SMC_CACHE_TTL_SEC=900` bepalen de hoeveelheid 30m-geschiedenis en cacheduur.
- `SMC_SWING_LENGTH=10`, `SMC_HISTORY_TO_KEEP=20`, `SMC_BOX_WIDTH=2.5` en `SMC_ZONE_BUFFER_ATR=1.0` komen overeen met de SMC Lite-instellingen en de zonebuffer.
- Ontbrekende of ongeldige 30m-data blokkeert een entry fail-closed.

## Derde-partijcode

`fluidtrades_smc.py` is een Python-port van **FluidTrades - SMC Lite**, © Pmgjiv, onder de Mozilla Public License 2.0: https://mozilla.org/MPL/2.0/.

## Single-file versie

`Scalp7d.py` bevat de volledige bot en de SMC-functies in één bestand; er is geen lokale import van `fluidtrades_smc` nodig.

Download alleen `Scalp7d.py` en installeer de externe packages eenmaal:

```powershell
py -m pip install numpy pandas matplotlib dash plotly requests websocket-client python-dotenv
py Scalp7d.py
```

Of gebruik `requirements.txt` met `py -m pip install -r requirements.txt`. De bot start standaard in PAPER-mode; voor LIVE-mode zijn de OKX-API-omgevingvariabelen nodig.

## Tests

```bash
python -m unittest discover -s tests -v
```

De tests gebruiken synthetische data en plaatsen geen orders.
