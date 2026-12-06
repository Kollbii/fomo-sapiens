# UI/UX Design Contract (`UI_UX_GUIDELINES.md`)

> **Contract, not inventory.** This file holds the rules every frontend change must respect.
> Element-by-element implementation details (helper names, selectors, animations, exact
> controls) live in `docs/reference/IMPLEMENTATION_NOTES.md` §5.1. Token values are defined
> only in `src/web/static/css/tokens.css`.

## 1. Design Philosophy & Golden UI/UX Standards
1. **NYT editorial hierarchy:** high-contrast serif mastheads and section titles, double editorial rules, clear separation between analytical blocks, journalistic framing of key levels.
2. **Financial-terminal density:** monospaced tabular numerals, compact table padding, pill/keyboard navigation, consistent semantic colors for Calls, Puts, and anomalies.
3. **Golden UX heuristics (Nielsen & Shneiderman):**
   - **Visibility of system status:** every network pull, background batch, SSE stream, or local calculation surfaces its source, progress, and freshness without ambiguity; interactive controls expose immediate hover, pressed, dirty, and `:focus-visible` states.
   - **Match between system and real world:** never surface internal enum names or raw error codes without plain-English explanation; reserve technical diagnostic details for collapsible `<details>` sections or hover tooltips.
   - **Consistency & standards (Canonical Component Registry):** reuse shared panel headers, button tiers, badges, segmented controls, and KPI cards rather than introducing ad-hoc CSS variants or dead class names.
   - **Overview first, filter/zoom, then details-on-demand:** keep high-level metrics and top-ranked opportunities scannable; tuck optional diagnostics, secondary inputs, and leg breakdowns behind expandable drawers or inline detail rows (`Progressive Disclosure`).
   - **Error prevention & Network-vs-Cache clarity:** visually distinguish IBKR/Flex network actions (gateway-dependent) from zero-network local cache operations (instant), disable unsupported options explicitly, and surface non-blocking inline banners on failures.
   - **Accessibility & legibility (WCAG 2.1 AA):** normal-text semantic foregrounds and primary CTA text clear `>= 4.5:1` contrast against all three surfaces (`--bg-canvas`, `--bg-surface`, `--bg-elevated`) in both themes; readable prose stays `>= 12px` and UI badges/pills never fall below `10px`; every interactive control shows a clear `2px solid` `--accent-focus` outline on keyboard `:focus-visible`. Enforced mechanically by `tests/unit/test_ui_integrity.py`.

### Canonical Component Registry

| Primitive | Canonical Classes | Avoid / Notes |
| :--- | :--- | :--- |
| Panel Card & Header | `.panel-card` > `header.panel-header` > `.panel-title-stack` + `.panel-controls` | Never use dead `.panel-head`, `.panel-head-left`, or `.panel-actions`. |
| Buttons & Scope Cues | `.btn` (default `11px`), `.btn-primary`, `.btn-sm` (`11px`, `28px`), `.btn-xs` (`11px`, `26px`), `.btn--network` (`data-action-scope="network"`) | `.wl-btn-small` applies strictly inside `.wl-picker__footer` / `.wl-progress`; `.btn--network` marks IBKR/Flex requests visually. |
| Status & Scope Badges | `.badge`, `.badge--online`, `.badge--offline`, `.badge--info`, `.badge--live`, `.badge--amber`, `.badge--warn`, `.badge--delayed`, `.badge--muted`, `.scope-tag--network`, `.scope-tag--local` | Reserve `--accent-warn` strictly for warnings, delayed state, and open flags—never primary CTAs. |
| Panel & Workspace Toggles | `.panel-toggle-pill` (with `.active` + `aria-pressed`); `.workspace-tab` (with `.is-active` + `aria-selected`) | Exclusive panel & workspace switcher styles; no ad-hoc tab variants. |
| Segmented Controls | `.ledger-seg-group` / `.ledger-seg-btn`, `.backtest-seg-group` / `.backtest-seg-btn`, `.dte-bucket-tabs` / `.dte-tab-btn` | Keep `11px` `--font-mono` labels and `--accent-focus` `:focus-visible` outlines. |

---

## 2. Dual Themes & Design Tokens
- `<html data-theme="print">` (default, **NYT Print Edition**) or `data-theme="terminal"` (**Obsidian Terminal**). The choice persists in `localStorage("ibkr_options_theme")` and is applied before first paint (inline script in `base.html`).
- Toggling the theme must re-skin every Plotly chart in place (no refetch, no reload).
- All colors, fonts, borders, and shadows come from CSS custom properties in `tokens.css`; row stylesheets and JS never hard-code theme colors (JS fallbacks in `themeVars()` mirror the token values). Every `var(--x)` must reference a token defined for **both** themes (enforced by `tests/unit/test_docs_consistency.py`).

| Token | `print` | `terminal` | Purpose |
| :--- | :--- | :--- | :--- |
| `--bg-canvas` | `#FBF9F5` | `#0A0D12` | Page background |
| `--bg-surface` | `#F3EFE6` | `#11161F` | Cards, control bars, table headers |
| `--bg-elevated` | `#FFFFFF` | `#171D29` | Inputs, active tabs |
| `--bg-table-stripe` / `--bg-hover` | `#F7F4EC` / `#ECE7DA` | `#0F141C` / `#1E2636` | Table striping, hover |
| `--text-primary` | `#111111` | `#EAECEF` | Headlines, primary numbers |
| `--text-secondary` | `#4A4A4A` | `#A0AAB8` | Subtitles, column headers |
| `--text-muted` | `#5C5C5C` | `#8B97AA` | Timestamps, metadata, chart captions (WCAG AA `>= 4.5:1`) |
| `--border-subtle` / `--border-strong` | `#DFDCD2` / `#111111` | `#252E3E` / `#3B475C` | Hairlines / emphasis borders |
| `--accent-primary` | `#1A1A1A` | `#38BDF8` | Primary actions & active tabs (Terminal Cyan `9.08:1` on canvas) |
| `--accent-call` | `#0F6E4F` | `#10B981` | Calls, Call Walls |
| `--accent-put` | `#A82020` | `#F25555` | Puts, Put Walls (WCAG AA `>= 4.5:1` on all surfaces) |
| `--accent-warn` | `#9A4306` | `#F59E0B` | Delayed/frozen feed badges, warnings (never mixed with Terminal primary CTA) |
| `--accent-anomaly` | `#B83B0A` | `#FB923C` | `Volume > OI` / Z-score anomalies |
| `--accent-focus` / `--accent-focus-bg` | `#1D4ED8` / `rgba(29, 78, 216, 0.10)` | `#38BDF8` / `rgba(56, 189, 248, 0.14)` | Sorted column, active tabs/filters, `:focus-visible` outlines |
| `--badge-delayed-ink` | `#1E3A8A` | `#38BDF8` | High-contrast delayed badge text |
| `--accent-atm-bg` | `rgba(17, 17, 17, 0.06)` | `rgba(56, 189, 248, 0.10)` | ATM strike row highlight & expanded screener row |
| `--plotly-bg` / `--plotly-grid` / `--plotly-ink` | `#FFFFFF` / `#E8E4DA` / `#111111` | `#11161F` / `#1E2636` / `#EAECEF` | Plotly paper, grid, text |
| `--bt-fan-outer-fill` | `rgba(29, 78, 216, 0.10)` | `rgba(56, 189, 248, 0.12)` | Monte Carlo P5–P95 outer percentile fan fill |
| `--bt-fan-inner-fill` | `rgba(29, 78, 216, 0.20)` | `rgba(56, 189, 248, 0.22)` | Monte Carlo P25–P75 inner percentile fan fill |
| `--bt-heat-low` | `#A82020` | `#EF4444` | 2D Sensitivity heatmap low/loss colorstop |
| `--bt-heat-mid` | `#F3EFE6` | `#1E2636` | 2D Sensitivity heatmap neutral midpoint colorstop |
| `--bt-heat-high` | `#0F6E4F` | `#10B981` | 2D Sensitivity heatmap high/profit colorstop |
| `--bt-heat-zero-line` | `rgba(74, 74, 74, 0.35)` | `rgba(160, 170, 184, 0.35)` | Zero-reference hairline on backtest robustness charts |
| `--bt-transparent` | `rgba(0, 0, 0, 0)` | `rgba(0, 0, 0, 0)` | Transparent Plotly legend and canvas backing on backtest/robustness charts |
| `--corridor-itm-call-bg` | `rgba(15, 110, 79, 0.045)` | `rgba(16, 185, 129, 0.065)` | Call-side ITM tint in T-Chain corridor cells |
| `--corridor-itm-put-bg` | `rgba(168, 32, 32, 0.045)` | `rgba(239, 68, 68, 0.065)` | Put-side ITM tint in T-Chain corridor cells |
| `--corridor-leg-buy` | `#B45309` | `#F59E0B` | Long (`BUY`) Strategy Lab leg accent in Wall Corridor borders, badges & chart markers |
| `--corridor-leg-sell` | `#EA580C` | `#FB923C` | Short (`SELL`) Strategy Lab leg accent in Wall Corridor borders, badges & chart markers |
| `--corridor-leg-buy-bg` | `rgba(180, 83, 9, 0.14)` | `rgba(245, 158, 11, 0.18)` | Long (`BUY`) Strategy Lab leg tint in Wall Corridor cells & badges |
| `--corridor-leg-sell-bg` | `rgba(234, 88, 12, 0.15)` | `rgba(251, 146, 60, 0.20)` | Short (`SELL`) Strategy Lab leg tint in Wall Corridor cells & badges |
| `--wl-marquee-bg` / `--wl-marquee-border` | `rgba(29, 78, 216, 0.14)` / `var(--accent-focus)` | `rgba(56, 189, 248, 0.16)` / `var(--accent-focus)` | Watchlist marquee selection overlay & row highlight |
| `--wl-logo-bg` / `--wl-logo-fallback-ink` | `#FFFFFF` / `#FFFFFF` | `#EEF2F7` / `#FFFFFF` | Watchlist company logo tile background (light backing for dark monochrome SVGs) & 2-letter monogram fallback text |
| `--wl-active-bg` / `--wl-active-border` | `rgba(26, 26, 26, 0.06)` / `var(--accent-primary)` | `rgba(56, 189, 248, 0.12)` / `var(--accent-primary)` | Active watchlist row background tint & `3px` left indicator border |
| `--shadow-card` / `--shadow-popover` / `--backdrop-scrim` | `none` / `0 8px 24px rgba(0, 0, 0, 0.25)` / `rgba(17, 17, 17, 0.35)` | `0 1px 3px rgba(0, 0, 0, 0.45)` / `0 8px 24px rgba(0, 0, 0, 0.45)` / `rgba(10, 13, 18, 0.68)` | Card elevation, popover depth & Settings drawer backdrop scrim |
| `--alert-pulse-ring` / `--alert-pulse-ring-end` | `rgba(217, 119, 6, 0.35)` / `rgba(217, 119, 6, 0)` | `rgba(245, 158, 11, 0.35)` / `rgba(245, 158, 11, 0)` | Fresh alert banner pulse keyframe rings |
| `--hover-tint-subtle` | `rgba(128, 128, 128, 0.14)` | `rgba(148, 163, 184, 0.16)` | Subtle neutral hover/close button wash |

Translucent `--accent-*-bg` variants back highlighted rows and badges. `--shadow-popover`, `--alert-pulse-ring`, `--alert-pulse-ring-end`, `--hover-tint-subtle`, and all theme colors must stay inside `tokens.css` (enforced by `tests/unit/test_ui_integrity.py`).

---

## 3. Typography (Pure Two-Voice Editorial Terminal)
Google Fonts `Newsreader` + `JetBrains Mono` (plus `Inter` reserved strictly for 2-letter monogram avatars) with system fallbacks:
- **`--font-editorial`** (`Newsreader`, Georgia): masthead, editorial banner copy, section and panel titles, wall callouts.
- **`--font-mono`** (`JetBrains Mono`): **unified single voice** across all interactive chrome (`.btn`, toolbar labels, drawer toggles, segmented tabs, checkboxes), notices/rationales/warnings/assumptions/empty states (`12px`), AND every price, strike, DTE, percentage, Greek, volume, OI, timestamp, ticker symbol, data table, numeric/ticker input, and status badge, with `font-variant-numeric: tabular-nums` (`.mono`, `td.num`, `th.num`). Keep UI badges `>= 10px`.
- **`--font-sans`** (`Inter`): reserved strictly for compact circular/square `.wl-logo__fallback` avatar monograms (enforced by `tests/unit/test_ui_integrity.py`). Never introduce `--font-sans` into toolbars, buttons, or panels alongside `--font-mono`.

---

## 4. Page Layout Contract (`src/web/templates/index.html` + `partials/*.html`)
12-column CSS Grid shell (`max-width: 1680px`, centered). Templates are composed from 14 modular Jinja2 partials in `src/web/templates/partials/` (including `backtest_card.html` and `backtest_robustness.html`) and shared macros in `src/web/templates/macros.html`, paired with 14 modular stylesheets in `src/web/static/css/` (including `backtest_robustness.css`) and 53 native ES modules under `src/web/static/js/dashboard/` (including `screener_{state,render,live,presets}.js`, `watchlist_{batch,marquee}.js`, and `events_{controls,ledger,strategy_corridor}.js`). Rows appear in this order:

1. **Masthead & telemetry:** serif title; Gateway badge `#gateway-badge` (`host:port` target & diagnostic notice in tooltip; online vs. amber timeout socket reset vs. link lost vs. offline cache-only); market-data badge `#md-type-badge` showing the *observed* type (`TYPE 1: LIVE OPRA`, `TYPE 2: FROZEN`, `TYPE 3: 15M DELAYED`, `TYPE 4: DELAYED-FROZEN`); Greeks source badge; theme switch (`#theme-toggle`) paired with the Top-Right **Settings Gearbox button** (`#settings-gear-btn` opening `#settings-drawer` slide-over dialog). Paired with `#sticky-context-bar` (`inert` when hidden; revealed once `.control-bar` scrolls above the viewport) showing active logo, clickable `#sticky-ticker` jump-to-watchlist button, spot, Primary Call/Put Walls, snapshot metadata, compact workspace tabs, `[REFRESH]`, and `[TOP]`.
2. **Settings Gearbox Slide-Over Drawer (`#settings-drawer`, `css/settings.css`, `dashboard/settings_drawer.js`):** Backed by the unified local preference store `localStorage("ibkr_ui_settings_v1")` (`dashboard/settings_store.js`, with FOUC-free head application in `base.html` and legacy `ibkr_*` migration). Exposes 5 organized setting groups:
   - *1. Visibility & Layout:* `Show KPI Summary Strip` (`#setting-show-kpi-strip`, **OFF** by default via `html[data-show-kpi-strip="false"]`), `Show "All Panels" Workspace Tab` (`#setting-show-all-tab`, **OFF** by default), 6 Desk panel visibility checkboxes (`data-setting-panel` for `walls`, `iv_smile`, `anomalies`, `greeks`, `corridor`, `strategy`), `Reset Panel Sizes & Splitters` (`#setting-reset-layout`), and `Reset All Defaults` (`#setting-reset-all`).
   - *2. Appearance:* `NYT Print` / `Terminal Dark` segmented switch synced bidirectionally with `#theme-toggle`.
   - *3. IBKR Pull & View Defaults:* `Range %`, `Strike Step`, `Default DTE Window`, and `Pull 0–29d Pass 2 (Backtest)` synced bidirectionally with `.control-bar`.
   - *4. Panel Behavior & Defaults:* `Strategy Auto-Build on Load`, `Corridor Auto Re-Price`, `Corridor Window`, `Walls Default View`, `Show Anomaly Callouts on Walls`, `Ledger Sync Mode`, `Ledger: Include Stock Gain`, plus Backtest defaults (`Initial Capital`, `Commission`, `Entry Price Basis`, `Close Fill Model`).
   - *5. AI Prompt & System Info:* `AI Analysis Prompt Language` (`#setting-ai-prompt-lang`: `English` default `"en"` / `Polski` `"pl"`, wired into `ai_prompt.js` `buildWallsAiPrompt`) plus read-only server configuration telemetry (`host:port`, feed summary, BSM risk-free rate from `#app-bootstrap`, watchlist capacity).
3. **Context-Aware Control Strip (`partials/control_bar.html`):** Top **Workspace Mode Tabs** (`#workspace-tabs` defaulting to `Screener` on fresh launch via `data-workspace-mode="screener"`: `Screener` [`screener`, `#best-option-card` rendered first in DOM order], `Ticker Desk` [`desk`], `Portfolio` [`portfolio`], `Backtest` [`backtest`], plus opt-in `All Panels` [`all`, hidden unless enabled in `#settings-drawer`]) + Network-vs-Local legend; collapsible watchlist panel `#watchlist-picker` (local symbol filter `#watchlist-filter-input`, `Shift+Click` / drag-marquee hint, fresh-session **0 checkboxes checked** default, `All`/`None`/`Stale only`, Elbstream attribution, single footer `LOAD SELECTED` button) + `#watchlist-add-form` (blue `.btn--network` `ADD`), ET-day `#snapshot-picker`, local `EXPORT CSV`, `#pull-scope-picker`, `[REFRESH FROM IBKR]` (`.btn--network`), and dismissible `#alert-banner`.
4. **Row 4 KPI strip (opt-in collapsible ribbon, OFF by default via `html[data-show-kpi-strip="false"]`):** When enabled in Settings on `Ticker Desk` or `All Panels`, renders `#kpi-spot`, `#kpi-walls-ribbon`, and `#kpi-anomalies` with guided scroll/action shortcuts.
5. **Panel grid (snap-to-grid, resizable):** `#best-option-card` (rendered first in DOM for `Screener` & `All Panels`; opt-in `Live` `.screener-check--network` checkbox disabled with tooltip when Gateway offline; row action / `Open in Strategy Lab` transitions seamlessly into `Ticker Desk` and syncs DTE), `#chart-walls` (Put/Call Walls), IV smile, unusual activity, Greeks structure, `#wall-corridor-card` (Wall Strike Corridor with `Refresh Corridor Quotes` and `.corridor-stream-switch--network` disabled cleanly when Gateway offline), `#strategy-lab-card` (Strategy Lab), `#trade-ledger-card` (split top action bar + filter sub-bar, 6-card `#ledger-kpi-strip`, chart/table toolbars, and `40% / 60%` resizable full-viewport split `#ledger-split-splitter` in `Portfolio`), `#backtest-card` (`#backtest-ticker-badge`, collapsible `#backtest-config-toggle`, single `RUN FULL AUDIT` CTA in `#backtest-run-btn`, merged 4-card `#bt-rob-tabs` `role="tablist"` pairing verdicts directly with tab switching).
6. **Option chain table `#chain-table` (`desk` & `all` workspaces):** 18 monospaced columns, sortable headers, per-column filters, DTE bucket tabs `#dte-bucket-tabs`, `+Leg` buttons feeding Strategy Lab.

**Defaults:** fresh launch opens `Screener` (`data-workspace-mode="screener"`), `Show KPI Strip` **OFF** (`data-show-kpi-strip="false"`), `Show "All Panels" Tab` **OFF**, watchlist checkboxes **UNCHECKED**, `AI Prompt Language` **English**; Desk defaults: `walls`, `anomalies`, `corridor`, `strategy` visible and `iv_smile`, `greeks` hidden.

---

## 5. Behavioral Rules (Must Hold)
1. **Network discipline:** the only calls that reach IBKR (or Flex Web Service) are explicit user actions — `[REFRESH FROM IBKR]`, `[Refresh Corridor Quotes]`, the opt-in `Enable Live Constant Streaming` switch, `[Sync Flex / Gateway]`, `[Refresh Open MTM]`, and the opt-in `Live` checkbox of `#best-option-card` (streams screener legs over IBKR and can auto-resume after a refresh/batch/ledger lock is released while the card is visible); the screener table itself is computed from cached snapshots with zero IBKR calls. Active Paper Trade legs (`#backtest-card`) are quoted strictly as part of manual `[REFRESH FROM IBKR]` (zero background collector daemon). Changing `#dte-max-select` reloads the cached snapshot locally via `GET /api/chain/{ticker}` (with `dte_min`/`dte_max`) without hitting IBKR; `[REFRESH FROM IBKR]` optionally archives `0–29d` sequentially (`#include-short-dte-toggle`) while keeping the returned dashboard view isolated to the selected DTE window (`display_dte_min`/`display_dte_max`). Strategy Lab auto-build, Backtest simulation / Robustness Suite audits (`POST /api/backtest/robustness`) / Paper Trade registration, stop & Trade Ledger reconciliation (`POST /api/backtest/paper-trades/sync-ledger`, plus `Replay` triggers from `#trade-ledger-card`), Trade Ledger filtering/window/view/grouping switches (`GET /api/ledger`), local file imports (`POST /api/ledger/import`), and every snapshot/table/chart interaction are cache/local-only.
2. **Streaming teardown & workspace switching:** hiding the corridor panel, switching to a workspace tab without `corridor` (`Portfolio` / `Backtest`), toggling streaming off, or leaving the page (`pagehide`) stops the SSE stream and calls `POST /api/corridor/stop` (dispatching `ibkr:lock-released` once stopped, and corridor stream starts/restarts await any in-flight `POST /api/corridor/stop` before opening a replacement `EventSource`); the same applies to the screener live stream (hiding `#best-option-card`, switching to `Portfolio`/`Backtest` workspace, or `pagehide` closes the `EventSource` and POSTs `/api/screener/stop` with `keepalive`, without unticking `Live`, and auto-resumes when returning to `Discover & Desk` or `All Panels`). Cross-panel actions (`Open in Strategy Lab`, Trade Ledger `Replay`) automatically switch workspace tabs via `ensurePanelVisible()`. Async ticker/snapshot loaders (`network.js`, `corridor.js`, `strategy_lab.js`, `ledger.js`, `backtest.js`) guard against stale responses when the user switches tickers or snapshots mid-flight.
3. **Immutable archives:** live corridor quotes and open-position MTM refreshes (`POST /api/ledger/mtm`) update in-memory overlays only; refreshing appends immutable CSVs (`data/snapshots/` and `data/tracked/`); the UI never implies historical chain or ledger CSVs changed.
4. **Settings & workspace toggles** use `#settings-drawer` checkboxes (`[data-setting-panel]`), `.settings-seg-btn` (with `.is-active`), and `.workspace-tab` (with `.is-active`) exclusively; no one-off toggle styles.
5. **Persistence:** user preferences consolidate into the unified `localStorage("ibkr_ui_settings_v1")` payload (migrating legacy `ibkr_*_v1`, `ibkr_options_theme`, and `ibkr_walls_*` keys transparently on first read); changing a stored shape requires incrementing `version`.
6. **Errors:** API failures show a human-readable message (`detail`, then `message`) in `#alert-banner` (and failed Backtest, Robustness, or Paper Trade requests consistently set `#backtest-status-badge` to `ERROR` `.badge--warn` alongside an error `#backtest-warnings` notice); tracebacks are never rendered. HTTP/Gateway failures (Stage 1) are reported separately from client render failures (Stage 2 `UI_RENDER`), so a render bug is never blamed on the Gateway.
7. **Plotly lifecycle:** update charts with `Plotly.react`; clear a container's `innerHTML` only when it has no `el.data`; call `Plotly.purge(el)` before replacing a chart with a placeholder; call `Plotly.Plots.resize` after a panel is revealed or resized.
8. **JS strings** never contain HTML entities (`&bull;`, `&mdash;`); use `\u2022` / `\u2014`.
9. **Cache-busting:** after any CSS/JS change, bump the `?v=` values in `base.html` (14-stylesheet loop, currently `?v=20261206a`) and `index.html` (`dashboard/main.js?v=20261206a`).
10. **Accessibility & focus:** sortable headers expose `aria-sort`; focus stays on table filter inputs while live corridor updates re-render rows; contextual `.bt-info-btn` `(i)` buttons sit as siblings of `<label for="...">` inside `.backtest-field-head` / `.bt-rob-chart-head` / `.backtest-kpi__head` (zero `<button>` nested inside `<label>`).
11. **Inner-panel scroll clearance:** scrollable table wrappers and dropdown lists (`.ledger-table-wrap`, `.backtest-table-wrap`, `.backtest-paper-table-wrap`, `.corridor-table-wrap`, `.strategy-table-wrap`, `.screener-scroll`, `.table-scroll`, `.wl-picker__panel`, `.snap-picker__panel`, and inner workspaces) reserve `scrollbar-gutter: stable` plus last-column / item right padding (and workspace right padding) so vertical/horizontal scrollbars never overlap rightmost data values or action controls.
12. **Trade Ledger view, fee, stock-gain & local-filtering separation (`#trade-ledger-card`):** `Realized & Credits` (`realized`) and `Open & Unrealized MTM` (`open_mtm`) are strictly separate views — switching to `Open & Unrealized MTM` disables grouping pills (`Roll Campaigns | By Strategy | By Ticker | Executions`) and switches both the 6-card `#ledger-kpi-strip` and `#ledger-chart-toolbar` (`Equity | Daily P&L | Drawdown` with `Net Premium`/`After-Fee` overlays vs. `Unrealized MTM | By Ticker / DTE`) so open MTM is never commingled with realized cashflows. Headline realized/unrealized P&L is always displayed **ex-fees**, with commissions and fee drag surfaced in the sidecar `Total Fees & Drag` (or `Open Fees Paid`) KPI card, `Fees` column, `After Fees:` subtext, and optional `After-Fee` chart overlay. `1W | 1M | 3M | YTD | 1Y | ALL` filters the realized timeframe, `Include Stock Gain (Covered Calls)` toggles stock-lot realizations and open `STK` MTM, and local-only `#ledger-search-input`, `#ledger-status-filter`, `aria-sort` column headers, `#ledger-expand-all-btn`, `#ledger-export-csv-btn`, chart-click cross-filtering, and `.ledger-desk-btn` (`Desk` -> `Ticker Desk`) operate strictly over cached/loaded data with zero IBKR calls.

---

## 6. Plotly Chart Styling (`src/web/static/js/dashboard/charts.js`)
- Never use Plotly's default theme. Every layout reads colors and fonts from `themeVars()` (`--plotly-bg`, `--plotly-grid`, `--plotly-ink`, `--text-muted`, `--accent-call|put|anomaly|warn`, `--font-mono`) and is re-applied on theme toggle.
- Axis ticks and hover labels use `--font-mono`; the walls strike axis labels only strikes present in the chain.
- Always draw framed reference markers for `SPOT` (`underlying_price`), **Primary Call Wall**, and **Primary Put Wall** (horizontal on the walls ladder view, vertical on the other charts), annotated with DTE attribution on `#chart-walls`.
- Calls use `--accent-call`, Puts `--accent-put`, anomalies `--accent-anomaly`; multi-DTE series use the theme's DTE palette consistently across charts.
