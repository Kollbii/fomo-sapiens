# AGENTS.md — Master Operational Manual for AI Coding Agents

## 1. Project Identity & Core Mandate
- **System Name:** IBKR Options Analyzer & Dashboard
- **Architecture:** Local, strictly **READ-ONLY** quantitative options analytics platform connecting to **IBKR Gateway / TWS** (`IBKR_HOST:IBKR_PORT`, default `127.0.0.1:4001`), persisting immutable local CSV snapshots, and serving a dual-theme (**NYT Editorial + High-Density Financial Terminal**) web UI via FastAPI.
- **Primary Market Data Mode:** Configured dynamically via `MARKET_DATA_MODE`, `DEFAULT_MARKET_DATA_TYPE`, and `FALLBACK_MARKET_DATA_TYPE` in `.env` / `config/settings.yaml` — defaulting to `DELAYED` (**Type 3** 15-min Delayed with automatic fallback to **Type 4** Delayed-Frozen outside market hours) and supporting `LIVE` (**Type 1** Live OPRA with fallback to **Type 2** Frozen, plus automatic `10089`/`354` downgrade to Delayed when OPRA permissions are missing).
- **Default Watchlist:** 16 seed tickers (`NVDA`, `AVGO`, `CRDO`, `MRVL`, `META`, `MSFT`, `AMZN`, `TSLA`, `SPCX`, `LITE`, `AMD`, `ORCL`, `PLTR`, `ALAB`, `MU`, `GOOGL`), plus a strictly validated dynamic US Stock (`STK`) ticker input box. The list is user-editable in the collapsible watchlist panel (add/remove, multi-ticker batch load) and capped at 20 (configurable `watchlist.max_size`, `1..50`); it is server-persisted in `data/watchlist.json`.

---

## 2. Locked Technology Stack
Coding agents MUST use the following stack and MUST NOT introduce alternative frameworks without explicit user approval:
- **Runtime:** Python `3.11+` managed via `uv`; every environment (`make setup`, Docker image) is installed strictly from `uv.lock` (`uv sync --locked`).
- **Broker Integration:** `ib-async` (connecting to `127.0.0.1:4001` natively or `host.docker.internal:4001` inside Docker).
- **Data Processing & Schema Validation:** `polars` (for all dataframe analytics and CSV I/O) and `pydantic>=2.0` + `pydantic-settings` (for boundary validation and configuration). **Do NOT use `pandas` in core analytics or storage pipelines.**
- **Quantitative Fallback Math:** `numpy` vectorization plus `scipy.special.erf` for the normal CDF (hand-rolled vectorized Newton-Raphson + bisection IV solver; no `scipy.optimize`) for Black-Scholes-Merton implied volatility and Greeks calculation when Type 3/4 delayed feeds omit `modelGreeks`, using default `risk_free_rate: 0.0425`.
- **Backend & Web Server:** `fastapi`, `uvicorn[standard]`, `jinja2`, `python-multipart`.
- **Frontend UI:** Semantic server-rendered HTML5 (Jinja2 `base.html`, `index.html`, `macros.html`, `partials/`), hand-written CSS split by dashboard row (`src/web/static/css/*.css`, custom properties in `tokens.css`; no CSS framework), vanilla JavaScript as native ES modules (`src/web/static/js/dashboard/*.js`, entry `main.js`; `fetch` / `EventSource`; no framework, no bundler, no build step), and `Plotly.js` for multi-DTE interactive charts.
- **Quality & Testing:** `pytest`, `pytest-asyncio`, `mypy` (strict mode), `ruff` (linting and formatting).

---

## 3. MANDATORY DOCUMENTATION-SYNC POLICY (HARD GATE)
**Every coding agent task is incomplete until documentation is synchronized.**
Before concluding any task, PR, or implementation phase, the agent MUST perform a **Documentation Audit**:
1. Did you add, rename, or modify a module, CLI command, environment variable, or API route? -> Update `AGENTS.md` and `docs/ARCHITECTURE.md`.
2. Did you alter CSV columns, data types, or file naming logic? -> Update `docs/DATA_SCHEMA.md`.
3. Did you modify ticker validation, socket connection parameters, or read-only guards? -> Update `docs/SECURITY_AND_SAFETY.md`.
4. Did you change CSS tokens, font pairings, layout rows, UI behavioral rules, or Plotly styling? -> Update `docs/UI_UX_GUIDELINES.md` (element-level details go to `docs/reference/IMPLEMENTATION_NOTES.md` §5.1).
5. Did you change coding conventions, typing rules, or test commands? -> Update `docs/CODING_STANDARDS.md`.
6. Did you implement a feature listed in `docs/FUTURE_IMPROVEMENTS.md`? -> Move its specification from `docs/FUTURE_IMPROVEMENTS.md` into `docs/ARCHITECTURE.md` and mark its status as `[IMPLEMENTED]`.
7. Did you add or change classes, helpers, element inventories, or cache-buster versions? -> Update the matching layer section of `docs/reference/IMPLEMENTATION_NOTES.md` (contracts stay in the files above).
8. Is the change user-visible (feature, fix, command, config key)? -> Add a line under `## [Unreleased]` in `CHANGELOG.md`.

*Never leave documentation out of sync with code.*

---

## 4. Module Map, Status & Change Protocol
All five core phases are `[IMPLEMENTED]`; their delivery history lives in `CHANGELOG.md` and per-module details in `docs/reference/IMPLEMENTATION_NOTES.md`.

| Phase | Layer | Modules | Tests | Contract docs |
| :--- | :--- | :--- | :--- | :--- |
| 1 | Core: config, exceptions, redaction, read-only guard, ticker validation, NYSE trading calendar, UTC/ET time parsing & helpers | `src/core/{calendar,config,exceptions,redaction,security,time_utils}.py` | `test_calendar.py`, `test_config.py`, `test_security.py`, `test_security_guard.py` | `docs/SECURITY_AND_SAFETY.md` |
| 2 | Storage: 27-column chain schema, snapshot quality, paper-trade/tracked leg archive, daily-bar selector, 23/15-column Trade Ledger archive & `account_summary.json`, server-persisted watchlist (`data/watchlist.json`) & disk-cached ticker logos (`data/cache/logos/`) | `src/storage/{_atomic,schema,csv_repository,quality,paper_trade_store,backtest_store,ledger_schema,ledger_repository,watchlist_store,logo_store}.py` | `test_atomic_storage.py`, `test_csv_pipeline.py`, `test_snapshot_quality.py`, `test_paper_trade_store.py`, `test_backtest_store.py`, `test_offline_fixture_smoke.py`, `test_flex_and_ledger_storage.py`, `test_portfolio_storage_and_sync.py`, `test_watchlist_store.py`, `test_logo_store_and_service.py` | `docs/DATA_SCHEMA.md` |
| 3 | Broker: ib-async client, `DELAYED 3->4` / `LIVE 1->2` cascade, weekly `[dte_min, dte_max]` (`[30, 120]` + optional sequential `[0, 29]` backtest pass) DTE discovery, `<= 80`/page & exact-leg fetcher, `<= 90` Wall Corridor, Flex v3 & opt-in Gateway ledger/account sync | `src/broker/{_conid_cache,_fetcher_models,_flex_client,_flex_csv,_flex_xml,_page_collector,_stream_utils,client,contracts,parser,fetcher,flex,ledger_sync,live_legs}.py`, `src/broker/corridor/{models,quotes,selection,service,lines}.py` | `test_broker_client.py`, `test_contracts.py`, `test_parser.py`, `test_fetcher.py`, `test_corridor.py`, `test_ledger_sync.py`, `test_portfolio_storage_and_sync.py`, `test_live_legs.py` | `docs/ARCHITECTURE.md` §3 |
| 4 | Analytics: BSM IV/Greeks fallback, walls, anomalies, multi-DTE profiles, Strategy Lab, Pro Screener search/scoring, Trade Ledger & roll chains, Portfolio Standing & Greeks enrichment, daily-bar Backtest engine & Robustness Suite | `src/analytics/{bsm_fallback,walls,anomalies,term_greeks}.py`, `src/analytics/strategies/{models,chain,builders,engine,repick,search}.py`, `src/analytics/ledger/{models,classifier,roll_types,stock_fifo,option_fifo,rolls,extract,open_positions,reporting,engine}.py`, `src/analytics/portfolio/{models,standing}.py`, `src/analytics/backtest/{models,context,_quote_ops,fast_cache,pricing,anchor,short_selection,entry_builder,exits,rules,metrics,engine,robustness_models,cohorts,sensitivity,walk_forward,monte_carlo,robustness}.py` | `test_bsm_and_analytics.py`, `test_strategies.py`, `test_screener_search.py`, `test_ledger_{analytics,assignments_and_stock,classifier_and_rolls,open_positions}.py`, `test_portfolio_standing.py`, `test_backtest_{pricing,engine,fast_cache,robustness}.py` | `docs/ARCHITECTURE.md` §4 |
| — | Services: `AnalyzerService`, `RefreshCoordinator`, `ChainAnalyticsService`, `LedgerService`, `PortfolioService`, `PortfolioLiveService`, `PaperTradeService`, `WatchlistService`, `BatchRefreshService`, `LogoService` & Backtest orchestration, split Pydantic schemas | `src/services/{_concurrency,analyzer,refresh_coordinator,chain_analytics,corridor,ledger,portfolio,portfolio_live,paper_trades,backtest,watchlist,batch_refresh,logos,error_messages,screener,screener_live}.py`, `src/services/schemas/*.py` | `test_web_api.py`, `test_corridor_api.py`, `test_ledger_service.py`, `test_portfolio_service.py`, `test_portfolio_live.py`, `test_analyzer_concurrency.py`, `test_paper_trades_service.py`, `test_backtest_service.py`, `test_watchlist_service.py`, `test_batch_refresh_service.py`, `test_screener_service.py`, `test_screener_live.py`, `test_logo_store_and_service.py`, `test_layering.py` | `docs/CODING_STANDARDS.md` §1, `docs/ARCHITECTURE.md` §3.0 |
| 5 | Web: FastAPI routes + SSE (`/api/*`, `/api/backtest/*`), Screener-first 4-workspace UI + Settings Drawer, NYT Print / Obsidian Terminal themes, ET-day snapshot picker, Plotly panels, Corridor, Strategy Lab, Account Standing & AI Portfolio Advisor (`portfolio_advisor`), Trade Ledger, Backtest, chain table, E2E user journeys | `src/main.py`, `src/web/{_stream_helpers,api,backtest_api,errors}.py`, `src/web/templates/{base,index,macros}.html`, `src/web/templates/partials/*.html`, `src/web/static/{css,js/dashboard}/*` | `test_web_api.py`, `test_corridor_api.py`, `test_ledger_api.py`, `test_portfolio_api.py`, `test_portfolio_advisor_ui_js.py`, `test_backtest_api.py`, `test_backtest_robustness_api.py`, `test_ui_integrity.py`, `test_workspace_ui_js.py`, `test_settings_drawer_js.py`, `test_backtest_ui_js.py`, `test_screener_ui_js.py`, `test_web_errors_and_messages.py`, `test_js_check.py`, `test_watchlist_api.py`, `test_screener_api.py`, `tests/e2e/test_user_journeys.py` | `docs/UI_UX_GUIDELINES.md` |

**API surface:** `GET /api/status`, `POST /api/refresh`, `POST /api/refresh/batch`, `GET /api/refresh/batch/current`, `GET /api/refresh/batch/{batch_id}`, `POST /api/refresh/batch/{batch_id}/cancel`, `GET /api/watchlist`, `POST /api/watchlist/tickers`, `DELETE /api/watchlist/tickers/{ticker}`, `GET /api/logo/{ticker}`, `GET /api/chain/{ticker}`, `GET /api/snapshots/{ticker}`, `GET /api/csv/{ticker}`, `POST /api/strategy/suggest`, `POST /api/strategy/evaluate`, `POST /api/screener/run`, `GET /api/screener/stream`, `POST /api/screener/stream/reallocate`, `POST /api/screener/stop`, `POST /api/corridor/quotes`, `POST /api/corridor/stop`, `GET /api/corridor/stream/{ticker}`, `GET /api/ledger`, `POST /api/ledger/sync`, `POST /api/ledger/import`, `POST /api/ledger/mtm`, `GET /api/portfolio`, `POST /api/portfolio/sync`, `GET /api/portfolio/stream`, `POST /api/portfolio/stop`, `GET /api/backtest/entries/{ticker}`, `POST /api/backtest/run`, `POST /api/backtest/robustness`, `GET /api/backtest/paper-trades`, `POST /api/backtest/paper-trades`, `POST /api/backtest/paper-trades/{trade_id}/stop`, `POST /api/backtest/paper-trades/sync-ledger`.

**Change protocol for new work** (roadmap items in `docs/FUTURE_IMPROVEMENTS.md` or fixes):
1. Work one layer at a time in dependency order (`core -> storage -> broker -> analytics -> services -> web`), respecting the import rules in `docs/CODING_STANDARDS.md` §1; never write monolithic untested code.
2. Every change ships with tests, passes `make check`, and completes the §3 Documentation Audit before the next step.
3. Record user-visible changes under `## [Unreleased]` in `CHANGELOG.md`.

## 5. Standard Commands Reference
All workflows are standardized through `Makefile` and `docker compose`:

    # Bootstrap local Python environment (uv or venv)
    make setup

    # Run the application locally on host (http://127.0.0.1:8000 -> IBKR 127.0.0.1:4001)
    make run

    # Build and run inside Docker container (Windows / macOS cross-platform)
    make docker-up

    # Stop Docker container
    make docker-down

    # Run full verification suite (Ruff lint + format check + Mypy strict + Security guard + JS module/syntax check + Agent-spec sync + Pytest + E2E)
    make check

    # Regenerate Claude Code / Gemini CLI sub-agents from .agent/ (run after editing .agent/)
    make agents-sync

    # Run unit & integration tests only
    make test

    # Run end-user usability & E2E scenario suite (tests/e2e/)
    make e2e

    # Pytest with branch coverage report over src/ (enforces fail_under = 80 via pytest-cov)
    make coverage

---

## 6. Hard Architectural Anti-Patterns (NEVER DO THIS)
1. **NEVER** invoke or expose `ib.placeOrder()`, `ib.cancelOrder()`, `ib.reqGlobalCancel()`, `ib.exerciseOptions()`, or `ib.whatIfOrder()`.
2. **NEVER** request an unfiltered option chain (`reqTickers` or `reqMktData` on all strikes returned by `reqSecDefOptParams`). Always filter to weekly expirations inside the bounded `[dte_min, dte_max]` window (primary `[30, 120]`, plus optional sequential Pass 2 `[short_dte_min, short_dte_max]` `[0, 29]` after Pass 1 `cancelMktData` cleanup), moneyness percentage (`range_pct`), and strike stride (`strike_step`) before batching into pages of `<= 80` contracts.
3. **NEVER** pass raw user strings into file paths or IBKR contract constructors without passing through `TickerValidator.validate(symbol)`.
4. **NEVER** block the FastAPI `asyncio` event loop with synchronous `time.sleep()` or synchronous socket calls; always use `asyncio.sleep()` and async `ib-async` coroutines (`qualifyContractsAsync`, `reqSecDefOptParamsAsync`).
5. **NEVER** overwrite historical CSV snapshots in `data/snapshots/`. Every manual refresh must create a new timestamped CSV (Mode 1 Archive) and atomically update `data/latest/{TICKER}_latest.csv`.
6. **NEVER** finish a coding task without updating `AGENTS.md` and the affected files in `docs/`.

> **Scoped Gateway Ledger Exception:** Opt-in read-only Trade Ledger & Portfolio Standing sync (`ENABLE_GATEWAY_LEDGER_SYNC=true`) permits strictly `reqExecutionsAsync`, `reqPositionsAsync`, `accountSummaryAsync`, `reqPnL`, and `cancelPnL` inside `src/broker/ledger_sync.py` only (`SCOPED_ALLOWLIST` in `scripts/security_guard.py`), dropping/stripping account IDs completely and cancelling PnL subscriptions in `finally:`; all order/mutation methods and all other account/sync-position calls remain globally blocked (`docs/SECURITY_AND_SAFETY.md` §1, §4).

---

## 7. Specialized Sub-Agents, Model Routing & Multi-Platform Support (`.agent/`)
Delegate work to the specialized profiles to keep context windows small (full routing, model rationale, and workflow in `.agent/agents/README.md`):
- **Single source of truth:** canonical specs in `.agent/agents/*.md`, model/reasoning profiles and tool mapping in `.agent/models.yaml`, shared invariants + `[HANDOFF]` format in `.agent/agents/_shared/protocol.md`.
- **Generated adapters (never hand-edit):** `.claude/agents/*.md` (Claude Code) and `.gemini/agents/*.md` (Gemini CLI), rendered by `scripts/sync_agents.py` via `make agents-sync`; `make agents-check` (part of `make check`) fails when they drift. Entry files `CLAUDE.md` and `GEMINI.md` import this `AGENTS.md`; `.gemini/settings.json` carries generated per-agent Gemini `thinkingConfig` overrides.
- **Agents:**
  - **`broker-storage-eng`** (`deep-reasoning`: Claude `opus` / Gemini `gemini-4-argon` `thinkingLevel: HIGH`, alt `gemini-4-hydrogen` `XHIGH`): Phases 1–3 (`src/core/` except `security.py`, `src/storage/`, `src/broker/`) and the `src/services/` orchestration layer.
  - **`quant-analytics-eng`** (`deep-reasoning`: `opus` / `gemini-4-argon` `thinkingLevel: HIGH`): Phase 4 (`src/analytics/`), pure Polars/NumPy/SciPy math and Strategy Lab.
  - **`ui-frontend-eng`** (`balanced-coding`: `sonnet` / `gemini-4-hydrogen` `thinkingLevel: MEDIUM`): Phase 5 (`src/main.py`, `src/web/`), incl. the Best Option screener card (`screener.js`, `screener.css`, `/api/screener/*`).
  - **`doc-sync-auditor`** (`precise-writer`: `sonnet` / `gemini-4-hydrogen` `thinkingLevel: MEDIUM`): diff-driven sync of `AGENTS.md`, `docs/*.md`, `.agent/agents/*.md`.
  - **`safety-reviewer`** (`deep-reasoning`, read-only tools: `opus` / `gemini-4-argon` `thinkingLevel: HIGH`): APPROVE / REQUEST_CHANGES review gate for diffs touching `src/core/`, `src/broker/`, `src/storage/`, `src/services/`, `src/web/{api,backtest_api,errors}.py`, `scripts/security_guard.py`.
  - **`ux-ui-reviewer`** (`balanced-coding`, read-only tools: `sonnet` / `gemini-4-hydrogen` `thinkingLevel: MEDIUM`): APPROVE / REQUEST_CHANGES Golden UI/UX, token, WCAG AA contrast, focus, and Pure Two-Voice typography review gate for diffs touching `src/web/{templates,static/css,static/js}/`.
  - **`refactoring-specialist`** (`balanced-coding`, read-only tools: `sonnet` / `gemini-4-hydrogen` `thinkingLevel: MEDIUM`): code-usability auditor identifying duplicated logic, cross-component offload/reuse targets, oversized modules, and behaviour-preserving extraction steps.
  - **`performance-optimizer`** (`deep-reasoning`, read-only tools: `opus` / `gemini-4-argon` `thinkingLevel: HIGH`, alt `gemini-4-neon`): measurement-first performance auditor across FastAPI async routes, Polars/NumPy BSM math, IBKR pacing/cache, and Plotly/DOM rendering.
  - **`qa-usability-eng`** (`balanced-coding`: `sonnet` / `gemini-4-hydrogen` `thinkingLevel: MEDIUM`): end-user UI/UX quality engineer owning `tests/e2e/` (`conftest.py`, `test_user_journeys.py`), running offline ASGI + optional Playwright scenario journeys across Screener, Ticker Desk, Portfolio, Backtest, and Settings Drawer.
  - **`qa-git-runner`** (`fast-executor`: `haiku` / `gemini-4-hydrogen` `thinkingLevel: LOW`): `make check`, compact report, conventional commits; tags/pushes only on explicit request.
- **Workflow:** domain agent → `doc-sync-auditor` → `safety-reviewer` / `ux-ui-reviewer` (when required) → `qa-usability-eng` (for E2E flows) → `qa-git-runner` (plus `refactoring-specialist` / `performance-optimizer` read-only audits on demand before or after implementation), passing only the `[HANDOFF]` block between agents.
