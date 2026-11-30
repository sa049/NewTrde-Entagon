# Entagon

Self-hosted AI trading bot (EA) for crypto and forex: one API and one terminal menu for
every exchange and broker account — Binance, Bybit, Kraken, OANDA, Exness — with balances,
open trades, daily/monthly P&L, platform news and per-platform bot switches.

Phase 2 (this repository state) adds the browser desk: a no-build web console served by
the same API at `/app/`. Order execution and the AI strategy loop come in Phase 3 (see
`PLAN.md`).

## Requirements

- Python 3.11+ (works on Termux: `pkg install python postgresql`)
- PostgreSQL 14+
- `git`, `pip`

## Install

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e .
cp .env.example .env
```

`.env`:

```dotenv
ENTAGON_DATABASE_URL=postgresql+psycopg://ubuntu:ubuntu@localhost:5432/entagon
ENTAGON_API_URL=http://127.0.0.1:8000
```

That is the whole setup. There is no key to generate and no token to copy: the server
creates its encryption key on first use (`.entagon/encryption.key`, mode 0600) and serves
the desk and the API open, acting as one local operator. To put a token back in front of
the API set `ENTAGON_AUTH_DISABLED=false` and run `entagon users create --email you@example.com`.

## First run

```bash
entagon init                                  # alembic upgrade head + platform catalog
entagon db seed --demo --email you@example.com  # optional: paper demo data, clearly labelled
entagon serve --port 8000                     # API on http://127.0.0.1:8000
```

In a second terminal, `entagon` with no arguments opens the menu:

```
1) Home   2) Select Platform   3) Summary   4) News   5) Settings   0) Quit
```

| Menu | What it shows |
|---|---|
| Home | every platform balance (paper/testnet/live), open trades with strategy and P&L |
| Select Platform | per-platform daily/monthly result, trade history, bot on/off, AI EA on/off, environment, strategy; "a" starts or stops all |
| Summary | daily and monthly capital, take profit, stop loss, win rate per platform |
| News | latest platform news, `--sync` pulls the configured RSS feeds |
| Settings | AI provider/key (model auto-detected), platform API keys with testnet and live kept separate |

Scriptable equivalents (all accept `--json` where useful): `entagon home`, `entagon
platforms`, `entagon summary`, `entagon news --sync`, `entagon settings`, `entagon
strategies`, `entagon kill`, `entagon worker --once`.

## Preview

The managed preview only boots Node or static front ends, so this Python service runs through
its own helper instead:

```bash
bash scripts/preview.sh          # starts Postgres if present, migrates, serves on :3000
```

That script is also what a supervisor runs (`PORT` overrides the port). Open `/app/` and the
desk loads straight into Home — no login, no token.

## Worker and execution

`entagon worker` runs the Phase 3 loop: for every enabled bot it refreshes the last price
(ccxt or MT5, with retries and exponential backoff), marks open positions, closes paper
positions that came back through their stop or target, then asks the bot for a trade.
Rule strategies come from the registry in `entagon/services/strategies.py`; `ai_enabled`
bots and the `ai_discretionary` strategy go through the hybrid brain. Every order passes the
risk gate and the hardcoded guardrails, and each AI decision is logged with its model,
prompt hash and outcome.

- `entagon worker --interval 60` (default) loops; `--once` runs a single pass. The loop also
  wakes just after each new candle opens for the enabled bots' timeframes, and an AI bot spends
  exactly one ML + LLM decision per candle (`worker._DECIDED_BAR`); later passes in the same
  candle answer HOLD without calling the model.
- `entagon kill` (or `POST /api/v1/bots/kill`) stops every bot and the AI EA in one call;
  the worker then skips them until you re-enable one.
- Paper positions are closed by the worker at their stop/target; testnet and live positions
  are left to the broker's own attached SL/TP.
- `GET /api/v1/strategies` lists the registry with symbols, timeframe and ATR stops.

## Web desk

`entagon serve` also serves the browser console at `http://127.0.0.1:8000/app/`
(`/` redirects there). Paste the token that `entagon users create` printed; it stays in
that browser and is sent as a bearer header, so nothing about the session is stored on
the server. Set `ENTAGON_AUTH_DISABLED=true` to drop the token entirely: the desk opens
straight onto Home and every request acts as one local operator account, so only do that
on a port nothing else can reach.

- **Home** — ledger equity per currency, unrealized P&L, automation count, balances per
  platform and mode, and the live tape (open trades with symbol filter) fed by SSE.
- **Select Platform** — bot and AI EA switches, environment, strategy and today's numbers
  per platform; credentials gate testnet/live arming with a readable error.
- **Summary** — daily or monthly ledger: capital, take profit, stop loss, realized P&L,
  fees, trades, win rate, plus a realized bar chart per platform.
- **News** — per-platform filters, paging and a sync report per source.
- **Settings** — AI provider/key with the model auto-detected from the provider account, then
  per-platform, per-environment keys; secrets are write-only and only the 4-character hint
  comes back.

The desk is plain ES modules (`entagon/web/`) with no build step, so it runs from the
Python package on Termux; edit a file and reload the page. To reach it from another
device on the same network, start the API with `entagon serve --host 0.0.0.0` and open
`http://<host>:8000/app/`.

## API

OpenAPI contract: `http://127.0.0.1:8000/openapi.json`, interactive docs at `/docs`.
No header is needed: the API answers open as one local operator. Every error is
`{"error": {"code", "message", "details"}}`; lists use `limit` + `cursor`.

```bash
# Add a Binance testnet key (live and testnet are separate credentials)
curl -X POST localhost:8000/api/v1/credentials \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: binance-testnet-1" \
  -d '{"platform_id":"binance","environment":"testnet",
       "api_key":"testnet-key","api_secret":"testnet-secret-value"}'

# Everything the Home screen needs
curl localhost:8000/api/v1/overview

# Daily summary (capital, take profit, stop loss per platform)
curl "localhost:8000/api/v1/summaries/daily?date=2026-11-29"

# Turn the Binance bot on; enabling AI EA needs an AI key in settings first
curl -X PATCH localhost:8000/api/v1/bots/binance \
  -H "Content-Type: application/json" \
  -d '{"enabled": true}'

# Live view as Server-Sent Events (one event per 5 s)
curl -N "localhost:8000/api/v1/stream/overview"
```

With `ENTAGON_AUTH_DISABLED=false` every call needs `Authorization: Bearer <token>`;
`entagon users create --email you@example.com` prints one once and saves it for the CLI.

Endpoints: `/platforms`, `/credentials`, `/balances` (GET/PUT for adapter sync),
`/positions` (GET/POST/PATCH mark), `/trades` (GET/POST), `/summaries/daily`,
`/summaries/monthly`, `/news` (+ `/news/sync`, `/news/sources`), `/bots`,
`/settings` (+ `/settings/ai/models` to list what the saved key can run), `/overview`,
`/stream/overview`, `/brain/analyze`, `/brain/train`, `/brain/runs`,
`/brain/guardrails`, plus `/healthz` and `/readyz`.

## Reporting: Telegram and trade_history.csv

Every filled order is appended to `ENTAGON_TRADE_HISTORY_PATH` (default
`.entagon/trade_history.csv`, one row plus a header, newlines folded) and, when
`ENTAGON_TELEGRAM_BOT_TOKEN` and `ENTAGON_TELEGRAM_CHAT_ID` are set, sent to Telegram as a
plain-text report: side, symbol, quantity, fill price, SL/TP with the reward/risk ratio, risk
percent of equity, whether the stop/target were attached exchange-side, the model used and the
LLM's reason. `order.trade_history` and `order.notification` in the analyze response say what
happened. Reporting is best effort: a missing token skips, a Telegram failure returns
`{"status": "failed"}` and a ledger error is reported as `failed: <Error>` - neither cancels a
filled order.

## Hybrid brain (ML + LLM)

Layer 1 (`entagon/ml/ml_engine.py`) is XGBoost: it labels every bar with "is the close h
bars ahead higher?" and reports a probability for the latest bar. Between the layers sits a
quota gate: when `max(P(up), P(down))` is below `ENTAGON_ML_MIN_CONFIDENCE` (0.60 by default)
an autonomous bot stores a `gated` run and answers WAIT without calling the provider at all.
Layer 2 (`entagon/ml/llm_brain.py`) is the LLM risk manager, which receives that probability,
the ATR, the main indicators, the nearest swing support/resistance (`structure`), the account
state and recent news, and must answer in strict JSON:
`{"action","symbol","sl_price","tp_price","reason"}`. A deterministic gate
(`entagon/ml/risk.py`) re-checks every level, the reward/risk ratio and the risk budget before
any executor sees the order, then sizes the position from the stop.

### Hardcoded guardrails

`entagon/ml/risk_manager.py` holds three fixed rules that settings, the database and the LLM
cannot widen — changing them takes a code change and a reviewable diff:

1. **Max risk per trade: 1% of capital.** `RiskLimits.from_settings` clamps the configured
   value and `position_size` clamps again, so a 25% setting still sizes at 1%.
2. **Daily drawdown: 3% of equity realized in a UTC day.** The trip writes a `risk_pauses`
   row and execution fails with `409 daily_drawdown_pause` (with `paused_until`) until the
   next UTC midnight; the bot sleeps, analysis still works.
3. **Mandatory stop loss.** A decision with a missing, non-numeric, zero, negative,
   wrong-side or entry-equal stop never passes the gate, and both executors refuse such an
   order as a second line of defence (`stop_loss_required`).

```bash
entagon brain guardrails        # limits + any paused account, --json for machines
```

```bash
# Scrape public candles (no API key needed: Binance dumps for BTC/USDT, MT5 for XAUUSD),
# fit on the oldest 80%, score the newest 20% out of sample, and keep the model only when it
# beats the naive baselines. Passing models land in .entagon/models/<SYMBOL>-<tf>-h<n>/ as
# model_ai.pkl plus metrics.json; a model that loses to the baseline returns 409 and ships nothing.
# 1h over 4 years (~35,000 candles) takes a few minutes on 4 CPUs.
entagon brain train --symbol BTC/USDT --platform binance --timeframe 1h --years 4

# One decision, analysis only (default). Add --execute to place it when the gate passes.
entagon brain analyze --symbol BTC/USDT --platform binance --timeframe 1h
entagon brain analyze --symbol XAUUSD --platform exness --timeframe 1h --execute

# Decision traces: action, risk verdict, tokens, cost, latency
entagon brain runs
```

Providers: `openai`, `gemini`, `anthropic`, `openrouter`, and any OpenAI-compatible endpoint
(`ENTAGON_LLM_BASE_URL`). Save the key per user in Settings (Settings > AI bot API key) or set
`ENTAGON_LLM_API_KEY` / the provider's own variable. Every call has a timeout, retries on
429/5xx, a token cap and a cost estimate stored with the trace.

Forex needs MetaTrader 5. On Windows install the `MetaTrader5` package and log in once in the
terminal. On Linux/Termux (or a VPS) run MT5 under Wine/Windows and expose
`POST <url> {"method": "<MT5 function>", "params": {...}} -> {"result": ...}`, then set
`ENTAGON_MT5_BRIDGE_URL` (+ `ENTAGON_MT5_BRIDGE_TOKEN`), `ENTAGON_MT5_LOGIN`,
`ENTAGON_MT5_PASSWORD`, `ENTAGON_MT5_SERVER`. The bot calls `initialize`,
`symbol_select`, `copy_rates_from_pos`, `symbol_info`, `symbol_info_tick` and `order_send`
through it, so `mt5linux` works with a one-function wrapper.

Evaluation:

```bash
# Real history: out-of-sample AUC/accuracy/Brier, baselines and walk-forward folds, per timeframe
python -m entagon.ml.eval --suite ml --symbol BTC/USDT --timeframe 4h --years 3

# Golden set of 14 market reports graded on schema, risk rules and expected action
python -m entagon.ml.eval --suite llm --provider gemini --model gemini-2.5-flash --out eval-llm.json
```

## Security

- The API is open by default; anyone who can reach the port reaches the desk. Keep it on
  localhost, or set `ENTAGON_AUTH_DISABLED=false` to require a token again — tokens are
  stored as SHA-256 hashes.
- Platform API keys and the AI key are encrypted at rest with Fernet. The key is
  `ENTAGON_ENCRYPTION_KEY` when set, otherwise the one the server creates at
  `.entagon/encryption.key` (mode 0600). Back that file up: without it, stored secrets cannot
  be decrypted.
- Live and testnet credentials are separate rows, so a test key can never execute live.
- Requests are rate limited per token (default 240/min, `ENTAGON_RATE_LIMIT_PER_MINUTE`).

## Tests

Needs a local Postgres; the suite creates and drops `entagon_test` itself.

```bash
python -m pytest -q
```

## Troubleshooting

- `503 encryption_key_invalid`: the key in `ENTAGON_ENCRYPTION_KEY` or `.entagon/encryption.key`
  is not a Fernet key. Clear that line only if nothing is stored yet — a new key cannot read
  secrets encrypted with the old one.
- `503 not_ready` from `/readyz`: run `entagon init` (migrations) and check the database URL.
- News sync reports `ConnectError` per source when the machine cannot reach the feed host —
  the rest of the API is unaffected.
- `Cannot reach .../api/v1`: start the API (`entagon serve`) and check `ENTAGON_API_URL`.
- `409 model_missing`: train the instrument first (`entagon brain train --symbol ...`).
- `409 llm_key_missing`: save the provider key in Settings > AI bot API key.
- `409 daily_drawdown_pause`: today's realized loss hit the hardcoded 3% limit; trading
  resumes at the `paused_until` timestamp (next UTC midnight). `entagon brain guardrails`
  shows the pause and the loss that caused it.
- `422 stop_loss_required`: the decision had no usable stop loss; nothing was placed.
- `409 mt5_unavailable`: MT5 is not reachable — set `ENTAGON_MT5_BRIDGE_URL` (Linux) or run on
  Windows with the `MetaTrader5` package.
- `503 market_data_unavailable` with HTTP 451 from Binance: your region is blocked from the REST
  API; `entagon brain train` already uses the public dumps, `ccxt` live candles need a VPN or a
  testnet key elsewhere.
