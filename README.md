# tradingbot

## WaveTrend-only bot

`waveomkering.py` is een zelfstandige herschrijving van de OKX USDC-margined X-Perps-bot.

### Strategie

- Alleen de gesloten 1H-candles en WaveTrend `(10/21)` worden gebruikt.
- **Blauw** (`wt1 > wt2`) geeft een LONG-entry terwijl de bot flat is.
- **Paars** (`wt1 < wt2`) geeft een SHORT-entry terwijl de bot flat is.
- Een LONG wordt gesloten bij de omkering **blauw naar paars**; een SHORT bij **paars naar blauw**.
- SMC/FluidTrades-zones, de 4H-Stochastic en alle TP-/partial-TP-voorwaarden zijn verwijderd.
- De initiële SL is een ATR-gebaseerde stop (`1.5 × ATR(1H)` als standaard), ter vervanging van de verwijderde zone-SL.
- BE-SL met kostenbuffer en de ATR-trailing stop blijven actief.
- PAPER is de standaardmodus. LIVE vereist expliciet `TRADING_MODE=LIVE`, `ALLOW_LIVE=true` en geldige OKX-credentials.

### Starten

```bash
python3 -m pip install requests

# Eén controle-run zonder eindeloos lopen
python3 waveomkering.py --once

# Doorlopen
python3 waveomkering.py
```

Zet API-credentials alleen in de omgeving, niet in de repository of state-file:

```bash
export OKX_API_KEY="..."
export OKX_API_SECRET="..."
export OKX_API_PASSPHRASE="..."

# Pas na controle in PAPER:
export TRADING_MODE="LIVE"
export ALLOW_LIVE="true"
python3 waveomkering.py
```

Belangrijke instellingen:

| Variabele | Standaard | Betekenis |
| --- | --- | --- |
| `BASE_COINS` | `ETH,AAVE,APE,SOL,ADA,AVAX,XRP,LINK` | Te volgen coins |
| `WT_CHANNEL_LEN` / `WT_AVG_LEN` | `10` / `21` | WaveTrend-instelling |
| `INITIAL_SL_ATR_MULT` | `1.5` | Initiële ATR-stop |
| `RISK_PER_TRADE_PCT` | `0.005` | Risico per trade (0,5%) |
| `MAX_OPEN_POSITIONS` | `3` | Maximum open posities |
| `DAILY_STOP_LOSS` | `0.03` | Dagstop (3%) |
| `STATE_FILE` | `bot_state_wavetrend.json` | Afzonderlijke state van deze rewrite |

De state is versie- en modus-geïsoleerd, zodat een oude of LIVE-state niet per ongeluk in PAPER wordt geladen. Externe OKX-posities zonder lokale state blokkeren nieuwe entries voor die coin; externe closes worden pas na herhaalde bevestiging gereconcilieerd.

### Dashboard

Bij het doorlopen van de bot start het dashboard automatisch op:

```text
http://127.0.0.1:8071
```

Het dashboard toont de WaveTrend-signalen, balans, open posities, gesloten trades en logs. Je kunt Start/Stop, Auto, Close All, per coin Long/Short/Close en de leverage bedienen. De server is alleen via loopback bereikbaar. Gebruik `DASHBOARD_ENABLED=false` om het dashboard uit te schakelen of `DASHBOARD_PORT` om de poort te wijzigen. Het dashboard start niet bij `--once`.

### Tests

```bash
python3 -m py_compile waveomkering.py tests/test_waveomkering.py
python3 -m unittest discover -s tests -v
```

De tests gebruiken fake exchanges en stellen geen echte orders uit. Ook de loopback-dashboard-endpoints worden getest.

### Scope

Dit is een zelfstandige REST-polling-versie met een lichtgewicht HTML/JSON-dashboard. De oude Dash/plotly/matplotlib-charts en websocket-ticker zijn niet overgenomen. De bestaande backtest onder `backtest/` is ongewijzigd gebleven.
