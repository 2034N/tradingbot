# tradingbot

5m scalping bot voor OKX X-Perps met Ripster EMA 100/200, RSI Cyclic Smoothed 34 en ATR Stop Loss Finder.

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

## Tests

```bash
python -m unittest discover -s tests -v
```

De tests gebruiken synthetische data en plaatsen geen orders.
