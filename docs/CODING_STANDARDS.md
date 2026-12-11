# Coding Standards, Typing & Testing Protocol (`CODING_STANDARDS.md`)

## 1. Modular Separation of Concerns
Coding agents must enforce strict boundaries between the 6 layers in `src/` (enforced by `tests/unit/test_layering.py`):

    core <- storage <- broker          analytics -> {core, storage}
    services -> {core, storage, broker, analytics}
    web -> {core, services}            main.py (composition root) -> anything

1. **`src/core/`:** Pure configuration (`config.py`), domain exceptions (`exceptions.py`), secret redaction & client-safe notice sanitization (`redaction.py`), security guards (`security.py`), NYSE trading calendar (`calendar.py`), and shared UTC/ET timestamp parsing (`parse_utc_iso`, `try_parse_utc_iso`, `ensure_utc`, `utc_now_iso`, `today_et`), ISO expiry normalization, and scalar coercion helpers (`time_utils.py`). Imports only `src.core`.
2. **`src/storage/`:** Schema definitions (`schema.py`, incl. shared domain literals `GreeksSource`, `OptionRight`, `WallBasis`, `SpotSource`; plus `ledger_schema.py` execution/position/`AccountSummarySnapshot` models), snapshot usability (`quality.py`), daily-bar selector (`backtest_store.py`), and CSV/JSON/logo persistence (`_atomic.py`, `csv_repository.py`, `paper_trade_store.py`, `ledger_repository.py`, `watchlist_store.py`, `logo_store.py`). Must never import `ib_async` or `fastapi`.
3. **`src/broker/`:** `ib-async` socket management, contract qualification, paged/exact-leg fetching, raw tick parsing, corridor subscriptions and the screener live leg stream (`live_legs.py`), shared paced ticker cancellation (`_stream_utils.py`), Flex Web Service v3 (`flex.py`, incl. NAV/Cash summary extractors), and opt-in scoped ledger/account sync (`ledger_sync.py`). Never imports `analytics`, `services`, or `fastapi`: wall anchors (`WallAnchors`) are passed in and Greeks fallback is injected (`GreeksFallback` protocol).
4. **`src/analytics/`:** Pure, deterministic quantitative functions operating on `polars.DataFrame` inputs and returning typed Pydantic/dict payloads or `polars.DataFrame` outputs (`bsm_fallback.py`, `walls.py`, `anomalies.py`, `term_greeks.py`, `strategies/`, `ledger/`, `portfolio/`, `backtest/`). Zero network or disk I/O; may import `src.storage.{schema,ledger_schema,quality,backtest_store}` types/pure helpers only.
5. **`src/services/`:** Application orchestration (`_concurrency.py` `BlockingRunner` / `default_blocking_runner` offloading sync disk/Polars/BSM work in `AnalyzerService`, `RefreshCoordinator`, `LedgerService`, `PortfolioService`, `PortfolioLiveService`, `PaperTradeService`, `WatchlistService`, `LogoService`, `ScreenerService`, and `ScreenerLiveService`; `analyzer.py` `AnalyzerService`, `refresh_coordinator.py` `RefreshCoordinator`, `chain_analytics.py` `ChainAnalyticsService`, `corridor.py` glue, `ledger.py` `LedgerService`, `portfolio.py` `PortfolioService`, `portfolio_live.py` `PortfolioLiveService`, `logos.py` `LogoService`, `watchlist.py` `WatchlistService`, `batch_refresh.py` `BatchRefreshService`, `error_messages.py` `describe_error`, `paper_trades.py` `PaperTradeService`, `backtest.py`, `screener.py` `ScreenerService`, `screener_live.py` `ScreenerLiveService`, `schemas/` domain-split request/response contracts re-exported via `schemas/__init__.py`). The only layer composing broker + storage + analytics. Framework-agnostic: raises domain exceptions, never `HTTPException`.
6. **`src/web/`:** FastAPI routes (`api.py`, `backtest_api.py`), SSE stream helpers (`_stream_helpers.py`), exception-to-JSON mapping (`errors.py`), Jinja2 templates (`base.html`, `index.html`, `macros.html`, `partials/`), and static assets. Imports only `src.core` and `src.services`.

---

## 2. Strict Typing, Linting & Validation Rules
- **Python 3.11+ Type Hints:** Every function, method, and coroutine across `src/` and `tests/` MUST have explicit parameter and return type annotations.
- **Mypy Strict Mode (`[tool.mypy]` in `pyproject.toml`):** `mypy src tests scripts` runs with `strict = true`, `plugins = ["pydantic.mypy"]`, `warn_unreachable = true`, and `enable_error_code = ["ignore-without-code", "redundant-expr", "truthy-bool"]` and must pass with 0 errors. Avoid `Any`; use `TypedDict`, `Protocol`, or `pydantic.BaseModel` for structured payloads.
- **Ruff Linting & Complexity (`[tool.ruff.lint]` in `pyproject.toml`):** Enforces `select = ["E", "F", "I", "B", "UP", "N", "SIM", "ASYNC", "RUF", "DTZ", "PT", "S", "T20", "C90"]`, `[tool.ruff.lint.mccabe] max-complexity = 25`, and `[tool.ruff.lint.flake8-bugbear] extend-immutable-calls = ["fastapi.Depends", "fastapi.Query", "fastapi.Body", "fastapi.File"]` (with scoped `per-file-ignores` for `tests/`, `scripts/`, and the 4 remaining high-complexity modules `strategies/{search,repick}.py`, `backtest/sensitivity.py`, and `services/backtest.py`; the temporary `C901` ignores on `ledger/engine.py`, `ledger_repository.py`, and `flex.py` have been removed).
- **Dataframes:** Use `polars.DataFrame` and `polars.LazyFrame` exclusively. Do not convert to `pandas`.

---

## 3. Logging & Observability Standards
- Use Python's structured `logging` module (configured in `src/core/config.py`) writing to both `stdout` and `data/logs/analyzer.log` (rotating file handler).
- Every manual refresh must log a structured summary line containing:
  - `ticker`, `market_data_type`, `spot_price`, `dtes_matched`, `range_pct`, `strike_step`, `total_contracts`, `pages_fetched`, `elapsed_ms`, `greeks_source_counts`, and `snapshot_id`.
- Never log stack traces raw to the browser UI; translate all domain exceptions in `src/web/errors.py` into structured JSON/HTML alert banners using `src/core/exceptions.py`.

---

## 4. Testing Protocol (`tests/`)

### 4.0 Test Layout & Shared Helpers
- **`tests/support/`** — import-only helpers (never duplicate them in test files):
  - `aio.py`: `run_coro` (socket-free `send(None)` coroutine driver), `run_virtual_loop` / `VirtualEventLoop` (deterministic virtual-clock loop when code needs `asyncio.get_running_loop()`), `noop_sleep` (inject instead of `asyncio.sleep`).
  - `ib_fakes.py`: `FakeEvent` (`eventkit.Event` stand-in with `+=` / `emit`), `FakeChainIB`, `FakeLedgerIB`, and `make_flex_client` (unified across unit and integration suites).
  - `factories.py`: shared snapshot DataFrame/CSV test factories (`write_synthetic_snapshot`, etc.).
- **`tests/unit/_js_dom_harness.py` & `tests/unit/_js_dom_harness.mjs`** — shared Node ES-module DOM/EventSource/Plotly stub harness (`_js_dom_harness.py` executes `_js_dom_harness.mjs` via `HARNESS_MJS_PATH`) imported by `tests/unit/test_*_js.py`.
- **`tests/conftest.py`** — lifecycle fixtures only: `fixtures_dir`, `fixture_repo` (tmp `CSVRepository` seeded with a *copy* of the golden snapshots and a rebuilt index).
- **`tests/fixtures/snapshots/{TICKER}/{SNAPSHOT_ID}.csv`** — committed golden Mode 1 archives. Never edit them to make a test pass: if a schema change can no longer read them, existing user archives break too (add a migration or a new fixture instead).
- Tests never open sockets or real sleeps; inject `noop_sleep`, fixed clocks, and fake `IB` factories. Pytest enforces `addopts = "--strict-markers --strict-config"` (`[tool.pytest.ini_options]`).
- Commands & CI (`.github/workflows/ci.yml`): `make test` (unit + integration, excluding `tests/e2e/`), `make e2e` (`tests/e2e/`), `make coverage` (`pytest-cov`, branch coverage over `src/` enforcing `[tool.coverage.report] fail_under = 80`), `make js-check` (`scripts/js_check.py`: ES-module graph + unimported sibling call check + `node --check`; syntax parse skipped when Node.js is absent unless `--strict`), `make check` (`lint`, `typecheck`, `security-guard`, `js-check`, `agents-check`, `test`, and `e2e`). `.github/workflows/ci.yml` runs `make check`, `uv run --no-sync python scripts/js_check.py --strict`, and `make coverage` on every push and pull request.

### 4.0.1 Module Size & Frontend Module Rules
- Keep source files focused (guideline: `< ~800` lines). When a module grows past that, split it along responsibility seams into a package (e.g. `src/broker/corridor/`, `src/analytics/strategies/`, `src/services/schemas/`) whose `__init__.py` re-exports the public API with `__all__`; cross-module helpers drop the leading underscore.
- Dashboard JS uses flat `[a-z_]+\.js` modules under `src/web/static/js/dashboard/` (57 native ES modules, no bundler) with explicit named `export`/`import` bindings and no `export *` wildcard barrels: `main.js` is the only entry (`<script type="module">` in `index.html`). Module top-level code may only declare bindings or read bindings from modules evaluated earlier; `init()` runs from `main.js` after the whole graph is evaluated. Never reassign an imported binding (mutate `state` / `dom` instead). `make js-check` (`scripts/js_check.py`, tested in `tests/unit/test_js_check.py`) strips JS comments (`_strip_js_comments`), verifies all relative ES import/re-export forms resolve to exported identifiers (`check_module_graph`), flags bare calls to unimported sibling `dashboard/*.js` exports (`check_unimported_sibling_calls`), and enforces zero circular module dependencies (`test_no_js_circular_imports` in `test_ui_integrity.py`).
- CSS is split per dashboard row (15 stylesheets, `tokens.css` first, `settings.css` before `responsive.css` last) in `base.html`. Static files are served with `Cache-Control: no-cache` (`RevalidatingStaticFiles`) so imported modules are always revalidated; still bump the `?v=` busters on `main.js` and the stylesheet loop after frontend edits.

### 4.1 Required Test Modules
Every feature phase requires automated tests in `pytest`:
1. **`tests/unit/test_security.py`:**
   - Tests `TickerValidator.validate()` against valid symbols (`NVDA`, `AVGO`, `CRDO`, `PLTR`, `SPY`) and malicious inputs (`../etc`, `NVDA;rm`, `BRK.A`, `12345`, `""`, `"ABCDEFG"`).
   - Tests `ReadOnlyIBGuard.lock()` ensuring `placeOrder`, `cancelOrder`, `reqGlobalCancel`, `exerciseOptions`, and `whatIfOrder` raise `SecurityViolationError`.
2. **`tests/unit/test_broker_client.py`, `test_contracts.py`, `test_parser.py`, `test_fetcher.py`** (shared fake `FakeChainIB` in `tests/support/ib_fakes.py`):
   - Verify read-only client locking and error-code handling, strict `[30, 120]` weekly DTE matching, `+-X%` moneyness filtering, grid-aligned `$ strike_step` striding (and Auto step selection), and `<= 80` contracts/page splitting.
3. **`tests/unit/test_bsm_and_analytics.py`:**
   - Verifies vectorized BSM implied volatility and Greeks against known analytical option values.
   - Verifies Put/Call Wall detection (both OI mode and Volume fallback mode) and `Volume > OI` anomaly detection.
4. **`tests/integration/test_csv_pipeline.py`:**
   - Verifies Mode 1 archival writes, `latest` updates, `snapshot_index.json` rebuilds, and full offline pipeline execution from CSV -> Analytics -> FastAPI response.
5. **`tests/unit/test_strategies.py`:**
   - Verifies Wall-anchored auto-construction (`Bull Put Spread`, `Bull Call Spread`, `Diagonal Spread`, `Iron Condor`, `Bear Call Spread`, `Bear Put Spread`) and the pure `repick_strategy_legs` helper, user-picked `CUSTOM` legs, `Mid`/`Natural`/Slippage/Limit Ladder fills, `POP %` / `±1σ` expected move, unbounded risk guards, and `T+n` / `ΔIV` BSM curves.
5a. **`tests/unit/test_screener_service.py`, `tests/unit/test_live_legs.py`, `tests/unit/test_screener_live.py`:** screener modes/filters/status rows/cache, `LiveLegsSpec` budget (<= 88 options, <= 90 lines) and cancels-first diffing, live allocation/re-pick and feed mutual exclusion, all with fake brokers (no IBKR).
5b. **`tests/integration/test_screener_api.py` & `tests/unit/test_screener_ui_js.py`:** `POST /api/screener/run`, the `GET /api/screener/stream` SSE contract (`open` / `frame` / `stopped` / `error`, strict `q` validation, `409 REFRESH_BUSY`), `reallocate` (`404 LIVE_STREAM_NOT_FOUND`), `stop`, and Node.js ES-module tests for `#best-option-card` presets, filters, SSE wrapper handling, and Strategy Lab handoff.
6. **`tests/unit/test_corridor.py`, `tests/unit/test_corridor_strategy_sync_js.py` & `tests/integration/test_corridor_api.py`:**
   - Verifies `select_wall_corridor` Tier `0..3` prioritization and hard `<= 90` subscription cap (`PacingViolationError` above 90), pre-qualified `conId` reuse (`qualifyContractsAsync` skipped), Type `3 -> 4` and `LIVE` `1 -> 2` fallback + BSM Greeks enrichment, and 100% `cancelMktData` cleanup across one-shot pulls, normal stream termination, `stop_all_streams()`, `gen.aclose()`, and mid-stream Gateway disconnects.
   - Verifies ES-module Wall Corridor <-> Strategy Lab synchronization via Node.js (`resolveCorridorExpiryInfo`/`formatCorridorAutoFollowLabel`, `corridorLegSubscriptionSignature`, `reconcileCorridorFrameWithStrategy` zero-eval `ONE_SHOT` preservation, `400ms` debounced stream sync & `corridorStreamEpoch` stop->start race guard, side-specific `BUY`/`SELL` badges/cells/Plotly chart markers, and Strategy Lab / `events.js` mutation hooks).
   - Verifies REST/SSE Corridor endpoints (`/api/corridor/quotes`, `/api/corridor/stop`, `/api/corridor/stream/{ticker}`), `503 GATEWAY_OFFLINE` handling, Strategy Lab live quote overlay without mutating Mode 1 CSVs, and pure `_run()` coroutine stepping without Windows loopback sockets.
   - Keep JavaScript strings inside `src/web/static/js/dashboard/*.js` free of HTML entities `&bull;` / `&mdash;` (use `\u2022` / `\u2014`).
7. **Dynamic Config & UI/API Verification (`tests/unit/test_config.py`, `tests/integration/test_web_api.py`):**
   - Verifies `.env` `MARKET_DATA_MODE` / `DEFAULT_MARKET_DATA_TYPE` / `FALLBACK_MARKET_DATA_TYPE` and `LedgerSettings` (`IBKR_FLEX_*`, `ENABLE_GATEWAY_LEDGER_SYNC`, `LEDGER_*`) overrides, `LIVE` (`1 -> 2` & mid-page `10089` fallback), server-reported `Ticker.marketDataType` observation, and non-default `IBKR_HOST:IBKR_PORT`, `LIVE`, and Flex/Gateway ledger status flags across HTML, `/api/status`, and offline `503` responses.

8. **`tests/unit/test_security_guard.py`:**
   - Verifies `scripts/security_guard.py` passes on `src/`, enforces `SCOPED_ALLOWLIST` (`.reqExecutionsAsync(`, `.reqPositionsAsync(`, and `.accountSummaryAsync(` allowed only inside `src/broker/ledger_sync.py`), and flags order/mutation APIs (`placeOrder`, `whatIfOrderAsync`, …), sync/disallowed account/position queries (`reqPositions`, `reqExecutions`, `reqAccountSummary`, `accountSummary`, `accountValues`, …), `time.sleep`, and `pandas` imports.
9. **`tests/unit/test_agent_specs.py`:**
   - Verifies `.claude/agents/` and `.gemini/agents/` are in sync with `.agent/agents/` + `.agent/models.yaml`, read-only agents (`safety-reviewer`, `ux-ui-reviewer`, `refactoring-specialist`, `performance-optimizer`, `qa-git-runner`) have no `edit`/`write` tools, every tracked source/test file in `src/` and `tests/` belongs cleanly to explicit `.agent/agents/*.md` ownership globs, generated `.gemini/settings.json` `agents.overrides` thinking configs match `.agent/models.yaml` (`gemini-4-argon` at `thinkingLevel: HIGH`, `gemini-4-hydrogen` at `MEDIUM`/`LOW`, legacy `gemini-3.8-flash` at `HIGH`; `gemini_models` aliases include `gemini-4-neon`, `gemini-4-argon`, `gemini-4-hydrogen`, `gemini-3.8-flash`) while preserving unrelated settings, and invalid specs are rejected.
10. **`tests/integration/test_offline_fixture_smoke.py`:**
    - Loads the golden `NVDA_20261111_155004` snapshot with the current schema and renders `GET /` + `GET /api/chain/NVDA` offline (Gateway refused) end to end.
11. **`tests/unit/test_docs_consistency.py` & `tests/unit/test_ui_integrity.py`:**
    - `test_docs_consistency.py` fails when `AGENTS.md`, `docs/*.md`, or `.agent/agents/*.md` reference a `` `#<id>` `` missing from `src/web/` templates/JS/CSS, or a `GET|POST /api/...` route the app does not serve (checked against the OpenAPI schema).
    - `test_ui_integrity.py` enforces zero hardcoded colors outside `src/web/static/css/tokens.css`, canonical `.panel-header` usage without dead header classes, defined CSS rules for every `btn*` / `badge--*` token in HTML/JS, WCAG 2.1 AA (`>= 4.5:1`) contrast in both `print` and `terminal` themes, distinct Terminal Cyan primary vs. Amber warning accents, Pure Two-Voice typography (`var(--font-sans)` reserved strictly for `.wl-logo__fallback` monograms), `>= 10px` CSS text floor outside `.wl-logo__fallback`, and zero circular ES-module imports across `src/web/static/js/dashboard/*.js`.
12. **`tests/unit/test_layering.py`:**
   - AST-scans every module in `src/{core,storage,broker,analytics,services,web}` (including resolved relative cross-layer imports with `node.level > 0`) and fails on imports that violate the §1 dependency rules (including banned third-party imports such as `fastapi` outside `web`).
12a. **`tests/unit/test_web_errors_and_messages.py` & `tests/unit/test_js_check.py`:**
   - Verifies 1-to-1 parity between all concrete `AnalyzerError` subclasses, `_DOMAIN_CODES`, and `register_exception_handlers()` (`{"error_code", "message", "detail"}`), plus `scripts/js_check.py` comment stripping, import/re-export resolution, and unimported sibling call detection.
13. **`tests/unit/test_flex_and_ledger_storage.py`:**
   - Verifies Flex XML & Activity CSV parsing (`parse_flex_xml`, `parse_activity_csv`), `redact_flex_secrets()`, `select_flex_query_ids()` (`auto`/`monthly`/`full` + `FLEX_TRADE_CONF`), `LedgerExecutionRow`/`LedgerPositionRow` normalization (positive commission cost, UTC ISO-8601 timestamps, deterministic `synthesize_exec_id`), and `LedgerRepository` atomic upserts + `GATEWAY_LIVE` -> `FLEX_*` upgrades.
14. **`tests/unit/test_ledger_sync.py`:**
   - Verifies `ENABLE_GATEWAY_LEDGER_SYNC` gating (`ConfigurationError` when disabled), account-attribute stripping in `fetch_gateway_ledger()`, bounded `<= 60` `refresh_open_option_marks()` polling, `DELAYED 3->4` / `LIVE 1->2` / `10089` mark fallback, and 100% `cancelMktData` cleanup.
15. **`tests/unit/test_ledger_{analytics,classifier_and_rolls,assignments_and_stock,open_positions}.py` (with shared `tests/unit/_ledger_test_helpers.py`):**
   - Verifies order/time clustering (`<= 2.0s`), 17-strategy classification (including uncovered-stock checks distinguishing `COVERED_CALL` vs `NAKED_CALL`), FIFO matching across trades/expirations/assignments/exercises, pre-window orphan-close safety, `roll_max_gap_hours` roll stitching, strict `realized` vs `open_mtm` separation, ex-fee P&L with sidecar `fees`, `include_stock_gain`, and live MTM mark precedence.
16. **`tests/unit/test_ledger_service.py`:**
   - Verifies `LedgerService` status reporting, Flex/Gateway sync coordination, XML/CSV upload bounds/validation, and in-memory live MTM mark caching without disk CSV mutation.
17. **`tests/integration/test_ledger_api.py`:**
   - Verifies `GET /api/ledger`, `POST /api/ledger/sync`, `POST /api/ledger/import`, `POST /api/ledger/mtm`, structured `422` (`CONFIGURATION_ERROR` / `INVALID_REQUEST`), `502` (`FLEX_SERVICE_ERROR`), `503` (`GATEWAY_OFFLINE`), and rendered `#trade-ledger-card` HTML smoke checks.
17a. **`tests/unit/test_portfolio_{standing,storage_and_sync,service,live,api,advisor_ui_js}.py`:**
   - Verifies `build_portfolio_standing` spot/Greeks/moneyness enrichment & health/risk radar metrics (`test_portfolio_standing.py`), `AccountSummarySnapshot` / `account_summary.json` atomic storage, Flex/Activity NAV parsing, `fetch_gateway_account_summary` account-ID stripping & multi-account aggregation, and `GATEWAY_LIVE` precedence (`test_portfolio_storage_and_sync.py`), `PortfolioService` offline standing assembly, lock serialization, and live mark refresh (`test_portfolio_service.py`), `PortfolioLiveService` spot-first `<= 90` / `<= 88` option allocation, 3-way mutual exclusion, `interval_sec` bounds, and live `accountSummaryAsync` polling (`test_portfolio_live.py`), `GET /api/portfolio`, `POST /api/portfolio/sync`, `GET /api/portfolio/stream`, and `POST /api/portfolio/stop` (`test_portfolio_api.py`), and Node.js ES-module tests for `#portfolio-advisor-card` KPI/table/radar rendering, `#portfolio-stream-toggle` live stream lifecycle, dirty prompt protection, and EN/PL AI prompt composition (`test_portfolio_advisor_ui_js.py`).
18. **`tests/unit/test_calendar.py`:**
   - Verifies the 2026–2027 NYSE trading calendar (`is_trading_day`, `NYSE_HOLIDAYS`, `NYSE_EARLY_CLOSES`, `session_for`, `et_date`, `trading_days_between`, `next_trading_day`, `fmt_et`) and 15-minute `DATA_DELAY` session cutoffs.
19. **`tests/unit/test_snapshot_quality.py`, `test_paper_trade_store.py`, `test_backtest_store.py`:**
   - Verifies `SpotSource` / quote-coverage usability scoring (`quality.py`), atomic `paper_trades.json`, append-only `paper_quotes.jsonl`, immutable `data/tracked/{TICKER}/` writes, and `O(window)` canonical daily-bar + tracked-quote merging (`backtest_store.py`).
20. **`tests/unit/test_backtest_pricing.py` & `test_backtest_engine.py`:**
   - Verifies contract-filtered BSM enrichment, chain + tracked fallback leg pricing (`PriceBasis`, `ClosePriceMode`), `TpSlBasis` rules, expiry settlement cutoffs (`$0` closing fees on expired legs), `SYSTEMATIC` cadences, `SINGLE_TRADE` replay, and portfolio metrics.
21. **`tests/unit/test_analyzer_concurrency.py`, `test_paper_trades_service.py`, `test_backtest_service.py`:**
   - Verifies `AnalyzerService.refresh_lock` (`RefreshBusyError` on overlapping refreshes/corridor/MTM/SSE), pre-refresh `stop_all_streams()`, `fetch_exact_contracts` / `PaperTradeService` follow-up quoting, and `services/backtest.py` entry listing + `SYSTEMATIC`/`SINGLE_TRADE` orchestration.
22. **`tests/unit/test_watchlist_service.py` & `test_batch_refresh_service.py`:**
   - Verify `WatchlistService` (non-blocking `runner`, freshness via one `CSVRepository.latest_snapshots` read, domain errors propagate) and `BatchRefreshService` (sequential single batch, `refresh_lock` held for the whole batch with `batch_owner` labels, sanitized per-ticker errors, immediate cancel with partial save, `aclose()` shutdown, `BatchNotFoundError`).
23. **`tests/unit/test_watchlist_store.py`:**
   - Verifies `WatchlistStore` lazy seed, add/remove, dedupe/order, `watchlist.max_size` cap (`WatchlistCapError`), `allow_custom_ticker` guard, corrupt-file notice + `watchlist.corrupt.json` backup, empty-list persistence, and atomic writes.
24. **`tests/integration/test_watchlist_api.py`:**
   - Verifies `GET /api/watchlist`, `POST /api/watchlist/tickers`, `DELETE /api/watchlist/tickers/{ticker}`, `POST /api/refresh/batch`, `GET /api/refresh/batch/current`, `GET /api/refresh/batch/{batch_id}`, `POST /api/refresh/batch/{batch_id}/cancel`, and the `WATCHLIST_FULL` / `STORAGE_UNAVAILABLE` / `BATCH_NOT_FOUND` / `REFRESH_BUSY` / `INVALID_TICKER` error mapping.
24a. **`tests/unit/test_watchlist_marquee_js.py`:**
   - Verifies pure marquee/range helpers and Node.js ES-module `watchlist.js` behavior: `>= 5px` drag threshold, `[data-wl-remove]` and non-primary click exclusion, live `.wl-marquee` / `.is-marquee` preview (including mid-drag `updateRows()`/`renderRows()` batch-poll preservation), `Ctrl`/`Cmd` additive check, `Shift+Click` forward/backward range selection, `24px` `requestAnimationFrame` edge auto-scroll, `Escape`/toggle cancel cleanup, and post-drag click/change suppression.
25. **`tests/integration/test_backtest_api.py` & `tests/unit/test_backtest_ui_js.py`:**
   - Verifies `GET /api/backtest/entries/{ticker}`, `POST /api/backtest/run`, `GET /api/backtest/paper-trades`, `POST /api/backtest/paper-trades`, `POST /api/backtest/paper-trades/{trade_id}/stop`, `POST /api/backtest/paper-trades/sync-ledger`, fill-anchored Ledger replay (with chain snapshots and synthetic `LEDGER_MTM` fallback), structured `409`/`422` error codes, and rendered `#backtest-card` + `#snapshot-picker` HTML smoke checks, alongside Node.js ES-module unit checks for the Backtest splitter and inline Paper Trades drawer (`test_backtest_ui_js.py`).
26. **`tests/unit/test_workspace_ui_js.py`, `test_settings_drawer_js.py`, & `tests/e2e/test_user_journeys.py`:**
   - Verifies Workspace Mode Tabs (`screener` default, `desk`, `portfolio`, `backtest`, optional `all`, `ibkr_ui_settings_v1` / `ibkr_workspace_mode_v1` persistence, cross-workspace `ensurePanelVisible`, `ibkr:panel-visibility` event firing), Row 3 Pull-Scope popover toggle/Escape/outside-click + summary formatting, and Sticky Mini Context Bar telemetry/scroll visibility via Node.js ES-module execution.
   - `test_settings_drawer_js.py` verifies `#settings-drawer` open/close, focus trap & restoration, unified `ibkr_ui_settings_v1` persistence (`showKpiStrip`, `showAllTab`, `aiPromptLanguage`, panel visibility, paper/status toggles), and Reset Layout / Reset All actions.
   - `tests/e2e/test_user_journeys.py` (`qa-usability-eng`) runs offline ASGI end-to-end user journeys (`Screener -> Desk -> Watchlist -> Portfolio Ledger -> Backtest/Robustness` plus `< 1280px` UI landmark checks) and an optional headless Chromium smoke test (`test_e2e_optional_playwright_browser_render` against an isolated offline-fixture `uvicorn` server) when `playwright` is installed.

---

## 5. Mandatory Documentation-Sync Checklist (Definition of Done)
Before completing any task, coding agents must verify:
- [ ] `make check` (`ruff check`, `ruff format --check`, `mypy` over `src tests scripts`, `scripts/security_guard.py`, `scripts/js_check.py`, `scripts/sync_agents.py --check`, `pytest`, and `make e2e`) passes with 0 errors.
- [ ] `AGENTS.md` reflects any new commands, phases, or structural rules.
- [ ] `docs/ARCHITECTURE.md`, `docs/DATA_SCHEMA.md`, `docs/SECURITY_AND_SAFETY.md`, `docs/UI_UX_GUIDELINES.md`, `docs/FUTURE_IMPROVEMENTS.md`, and `docs/reference/IMPLEMENTATION_NOTES.md` are updated to match the exact state of the codebase.
- [ ] User-visible changes are listed under `## [Unreleased]` in `CHANGELOG.md`.