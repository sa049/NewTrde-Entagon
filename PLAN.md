# Entagon — AI trading bot (crypto + forex)

## Goal and users

Entagon is a self-hosted AI trading bot (EA) for one operator: a trader who runs it on a
phone (Termux), a laptop or a small VPS, and wants one place to see every exchange/broker
account, the open trades, the daily/monthly P&L and platform news, and to switch trading
on or off per platform.

"Working" for Phase 1: the operator can start the service, create a user, add Binance /
Exness style platform credentials (testnet/live kept separate), see balances, open
positions and closed trades, get daily and monthly summaries, read synced platform news,
toggle the bot and AI EA per platform, and do all of it from the `entagon` CLI menus —
with every value persisted in Postgres and no secret ever returned by the API.

## Scope

In scope (Phase 1): REST API + CLI over Postgres, auth, secret storage, the five menu
areas as endpoints and CLI screens.

Out of scope for now: order execution and strategy engine, exchange websocket feeds,
the web UI (Phase 2), news beyond RSS ingestion, multi-user/team features.

## Architecture

- **FastAPI + Uvicorn** — async HTTP, automatic OpenAPI at `/openapi.json`, small enough
  to run on Termux.
- **SQLAlchemy 2.0 + Alembic + PostgreSQL** — real database with migrations; SQLite is
  not used because the summaries rely on date_trunc/window-friendly SQL.
- **Pydantic v2** — request/response schemas are the contract; validation errors are
  normalised into one error shape.
- **Fernet (cryptography)** — platform API keys and the AI key are encrypted at rest with
  `ENTAGON_ENCRYPTION_KEY`; the API only returns a 4-character hint.
- **Typer CLI (`entagon`)** — the menu tree from the request; prints tables, talks to the
  API over httpx using `ENTAGON_API_URL` / `ENTAGON_API_TOKEN`.
- **httpx + feedparser-free RSS reader** — `POST /news/sync` pulls platform RSS feeds with
  a 5 s timeout and an allowlisted host list; slow or broken feeds are reported per source.
- **SSE** — `GET /stream/overview` pushes balance/position snapshots for the live view.

Components: CLI → REST API (bearer token, rate limited) → Postgres. Broker adapters
(`entagon/services/brokers.py`) are read-only in Phase 1: `paper` (fills from stored
market prices) and exchange public endpoints for marks; execution adapters land in
Phase 3 behind the same interface.

Data model (all rows scoped by `user_id`):

| table | purpose |
|---|---|
| `users` | operator, hashed API token |
| `platforms` | catalog: binance, bybit, oanda, exness … kind crypto/forex |
| `credentials` | per platform **per environment** (`paper`/`testnet`/`live`), encrypted key+secret |
| `user_settings` | AI provider/model/encrypted AI key |
| `bots` | per platform: `enabled`, `ai_enabled`, `strategy` |
| `balances` | per platform+environment: free, locked, equity |
| `positions` | open trades: symbol, side, qty, entry, mark, stop, target, strategy; `sl_price`/`tp_price` drive the worker's paper exits |
| `trades` | closed trades: entry/exit, realized pnl, fees, strategy |
| `market_prices` | last known price per symbol (mark source) |
| `news_items` | platform news, deduplicated on url |
| `idempotency_keys` | request key → stored response for safe POST retries |
| `risk_pauses` | one row per account+UTC day on which the 3% drawdown limit tripped (`paused_until`) |

API contract (prefix `/api/v1`, auth `Authorization: Bearer <token>`):

- `GET /platforms` — catalog + per-user credential presence.
- `GET/POST /credentials`, `PATCH/DELETE /credentials/{id}` — secrets write-only;
  unique per (platform, environment).
- `GET /balances?environment=` — balances with total equity per platform.
- `GET /positions?status&platform&cursor`, `POST /positions` — paginated, idempotent.
- `GET /trades?platform&from&to&cursor` — closed trades, newest first.
- `GET /summaries/daily?date=` , `GET /summaries/monthly?month=` — per platform capital,
  take profit, stop loss, realized pnl, trade count.
- `GET /news?platform&cursor`, `POST /news/sync`, `GET /news/sources`.
- `GET/PUT /settings` — AI provider/model/key (write-only secret).
- `GET /bots`, `PATCH /bots/{platform}` — `{enabled, ai_enabled, strategy}`.
- `GET /stream/overview` — SSE snapshots (5 s tick).
- `GET /healthz`, `GET /readyz`.

Error shape everywhere: `{"error": {"code", "message", "details"}}` with 400/401/403/404/
409/422/429. Lists use keyset cursors, limit capped at 100.

Decisions: bearer tokens (single-user, local-first); Fernet at rest with a key the
operator generates; writes that create trading records accept `Idempotency-Key`; news
sync and price refresh run inline with strict timeouts in Phase 1, a job queue comes
with execution in Phase 3.

## Risks and assumptions

- Exchange/broker REST hosts are not reachable from this sandbox's allowlist; Phase 1
  ships the adapter interface and tests it against mocked transports, so live marks
  need the operator's network.
- Exness (MT5) has no public REST API; it will go through a MetaTrader bridge in Phase 3.
- Assumed single operator per server; permissions are per-user rows, tokens are hashed.
- Assumed Postgres 14+ (date_trunc on timestamptz).

## Phase 1: Core service, data model, CLI menus

Goal: a running API + CLI over Postgres that covers the five menus with real persistence.

- [x] Project scaffold, settings, DB session, Alembic migration 0001 with all tables
- [x] Platform catalog seed + user/token management (`entagon users create`)
- [x] Credentials CRUD with Fernet encryption, per-environment separation, masked reads
- [x] Balances, positions, trades, daily/monthly summaries endpoints
- [x] News sync from RSS with timeouts, news list, sources
- [x] Bot/AI toggles per platform, AI settings, SSE overview stream, health checks
- [x] `entagon` CLI menus: Home, Select Platform, Summary, News, Settings
- [x] pytest API tests against real Postgres (auth, authz, validation, pagination, idempotency)

Acceptance: `entagon home` shows balances per platform and open trades; adding a
Binance testnet key and a Binance live key creates two independent credentials; a
summary command prints today's capital/TP/SL per platform; and `pytest` passes on a real
Postgres database.

## Phase 2: Web interface — delivered

Goal: the same menu tree in a browser (mobile-first), served by the API.

The desk is a no-build ES-module SPA in `entagon/web/`, mounted at `/app/` by the same
FastAPI app (`/` redirects there). No node toolchain and no bundle step, so it stays
light enough for Termux; the operator pastes an API token once and the browser sends it
as a bearer header, so there is no cookie session and no CSRF surface. Design direction
is "Terminal Ledger": near-black ledger, mono type, hairlines, one mint accent, with all
colour/type/spacing tokens in `entagon/web/app.css`.

- [x] Session login with token check, sign-out, automatic 401 handling
- [x] Home: hero, stat band, balances by platform and mode, live tape with symbol filter fed by SSE
- [x] Select Platform: bot and AI EA switches, environment, strategy, today's realized/capital per card
- [x] Platform profile: open positions plus paginated trade history
- [x] Daily/monthly summary: totals band, realized bar chart, ledger table, date and month pickers
- [x] News: platform filters, load more, feed sync with a per-source result report
- [x] Settings: AI provider/model/key and per-platform, per-environment keys (write-only, masked)
- [x] Loading skeletons, empty states with a next step, error states with retry on every data view
- [x] `tests/test_web.py` covers desk HTML, assets, root redirect and that `/api/v1` stays protected

Acceptance: opening `/app/` on a phone shows the dashboard and the live tape; a restart
keeps data.


## Phase 3: Execution and AI EA

Goal: real trading per platform with the AI strategy loop.
Deliverables: Binance spot/futures signing, paper broker fills against market prices,
risk limits (max position, daily loss cutoff), strategy registry, AI decision log,
worker with retries/backoff, exchange websockets for the live view.
Acceptance: a paper bot opens and closes trades from live prices; every AI decision is
logged with its model, prompt hash and outcome; kill switch stops all bots in one call.

### Phase 3 safety measures (hardcoded, shipped)

`entagon/ml/risk_manager.py` is a frozen guardrail block — not settings, not per-user, not
writable through the API or the LLM. Its numbers and rules:

| rule | value | behaviour |
|---|---|---|
| Max risk per trade | 1% of total capital | settings may lower it; `RiskLimits.from_settings` clamps anything higher, and `position_size` clamps again |
| Daily drawdown limit | 3% of equity, realized in one UTC day | trips `risk_pauses` for that user+platform+environment and blocks execution with `409 daily_drawdown_pause` until the next UTC midnight |
| Mandatory stop loss | on | a decision with a missing, non-numeric, non-finite, zero, negative, wrong-side or entry-equal stop is rejected by the gate (`stop_loss_required` at the executors) |

`risk_pauses` (migration `e7b3c1a95d42`) is the audit ledger of every trip: day, equity,
realized pnl, loss %, reason and `paused_until`. `GET /api/v1/brain/guardrails` and
`entagon brain guardrails` report the limits and any pause in force.

### Phase 3 delivery status

- [x] Paper broker fills against market prices (`paper_fill`) and signed ccxt orders through the executor
- [x] Risk limits and hardcoded guardrails (previous section)
- [x] Strategy registry: momentum, mean_reversion, breakout (rule signals), ai_discretionary
      (LLM), manual (`entagon/services/strategies.py`, `GET /api/v1/strategies`)
- [x] AI decision log with model, prompt version and `prompt_hash` (migration `f4a71c2d9e58`)
- [x] Worker with retries/backoff: `entagon worker [--once] [--interval N]`
      (`entagon/services/worker.py`)
- [x] Kill switch: `POST /api/v1/bots/kill` and `entagon kill`
- [x] Positions carry `sl_price`/`tp_price`; the worker marks them and closes paper
      positions at stop/target
- [ ] Exchange websockets for the live view: the desk still streams database snapshots over
      SSE fed by the worker's REST price refresh (ccxt hosts are not on the sandbox
      allowlist, so a websocket feed cannot be exercised here)
