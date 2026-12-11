from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import anyio.to_thread
import httpx
import pytest

from src.broker.client import IBKRBrokerClient
from src.broker.fetcher import PagedOptionChainFetcher
from src.core.config import IBKRSettings, Settings, StorageSettings
from src.core.exceptions import GatewayConnectionError
from src.main import create_app
from src.storage.csv_repository import CSVRepository, make_snapshot_id
from src.web import api as web_api
from tests.support.aio import VirtualEventLoop, noop_sleep, run_virtual_loop
from tests.support.ib_fakes import FakeEvent


class _MockIB:
    def __init__(self, *, offline: bool = False) -> None:
        self.offline = offline
        self._connected = False
        self.errorEvent = FakeEvent()
        self.wrapper = SimpleNamespace(clientId=0)
        self.market_data_types: list[int] = []
        self.cancelled: list[Any] = []
        self.disconnected_called = False

        async def _connect_async(host: str, port: int, client_id: int, timeout_sec: float) -> None:
            if self.offline:
                raise ConnectionRefusedError(f"port {port} closed")
            self._connected = True

        self.client = SimpleNamespace(connectAsync=_connect_async)

    def isConnected(self) -> bool:  # noqa: N802
        return self._connected

    def disconnect(self) -> None:
        self._connected = False
        self.disconnected_called = True

    def reqMarketDataType(self, data_type: int) -> None:  # noqa: N802
        self.market_data_types.append(data_type)

    async def qualifyContractsAsync(self, *contracts: Any) -> list[Any]:  # noqa: N802
        for idx, c in enumerate(contracts, start=1):
            c.conId = getattr(c, "conId", 0) or (20_000 + idx)
        return list(contracts)

    async def reqSecDefOptParamsAsync(  # noqa: N802
        self, symbol: str, _fut_exch: str, _sec_type: str, _con_id: int
    ) -> list[Any]:
        base = date(2026, 11, 11)
        # 30 is included, 60 is excluded ([30, 60)); 35 yields to Friday 37 -> 5 weekly expiries
        exps = [(base + timedelta(days=d)).strftime("%Y%m%d") for d in (30, 35, 37, 43, 50, 58, 60)]
        return [
            SimpleNamespace(
                exchange="SMART",
                tradingClass=symbol,
                multiplier="100",
                expirations=exps,
                strikes=[135.0, 140.0, 145.0],
            )
        ]

    def reqMktData(  # noqa: N802
        self,
        contract: Any,
        genericTickList: str = "",  # noqa: N803
        snapshot: bool = False,
        regulatorySnapshot: bool = False,  # noqa: N803
    ) -> Any:
        if getattr(contract, "secType", "") == "STK":
            return SimpleNamespace(contract=contract, bid=139.8, ask=140.2, last=140.0, close=139.5)
        return SimpleNamespace(
            contract=contract,
            bid=6.2,
            ask=6.6,
            last=6.4,
            close=6.3,
            volume=200,
            callOpenInterest=-1,
            putOpenInterest=-1,
            modelGreeks=None,
        )

    def cancelMktData(self, contract: Any) -> None:  # noqa: N802
        self.cancelled.append(contract)


def _seed_nvda_rows(ts: datetime) -> list[dict[str, Any]]:
    sid = make_snapshot_id("NVDA", ts)
    spot = 140.0
    rows: list[dict[str, Any]] = []
    conid = 3000
    for dte in (37, 43, 50, 58):
        expiry = (ts.date() + timedelta(days=dte)).isoformat()
        for strike in (135.0, 140.0, 145.0):
            for right in ("C", "P"):
                conid += 1
                rows.append(
                    {
                        "snapshot_id": sid,
                        "snapshot_ts_utc": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "market_date": "2026-11-11",
                        "market_data_type": 3,
                        "underlying": "NVDA",
                        "underlying_conid": 4815,
                        "underlying_price": spot,
                        "option_conid": conid,
                        "expiry": expiry,
                        "dte": dte,
                        "strike": strike,
                        "moneyness_pct": ((strike - spot) / spot) * 100.0,
                        "right": right,
                        "bid": 7.0,
                        "ask": 7.4,
                        "last": 7.2,
                        "close": 7.1,
                        "volume": 500 if (strike == 140.0 and right == "C") else 50,
                        "open_interest": None,
                        "iv": None,
                        "delta": None,
                        "gamma": None,
                        "theta": None,
                        "vega": None,
                        "greeks_source": "NONE",
                    }
                )
    return rows


def _build_test_app(tmp_path: Path, *, offline: bool = False) -> tuple[Any, CSVRepository, _MockIB]:
    settings = Settings(storage=StorageSettings())
    repo = CSVRepository(settings.storage, root=tmp_path)
    ts = datetime(2026, 11, 11, 15, 0, 0, tzinfo=UTC)
    repo.save_snapshot(
        "NVDA",
        _seed_nvda_rows(ts),
        range_pct=0.20,
        strike_step=5.0,
        requested_strike_step=5.0,
    )

    mock_ib = _MockIB(offline=offline)
    client = IBKRBrokerClient(settings, ib_factory=lambda: mock_ib)
    refresh_ts = datetime(2026, 11, 11, 16, 0, 0, tzinfo=UTC)
    fetcher = PagedOptionChainFetcher(
        client,
        settings,
        clock=lambda: refresh_ts,
        sleep=noop_sleep,
    )
    app = create_app(settings=settings, repo=repo, broker_client=client, fetcher=fetcher)
    return app, repo, mock_ib


def test_index_and_status_and_snapshots_endpoints(tmp_path: Path) -> None:
    app, _repo, mock_ib = _build_test_app(tmp_path, offline=True)

    async def _exercise() -> None:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                r_index = await client.get("/")
                assert r_index.status_code == 200
                assert 'data-workspace-mode="screener"' in r_index.text
                assert 'id="settings-gear-btn"' in r_index.text
                for seed_sym in Settings().watchlist.hardcoded_tickers:
                    assert f'"{seed_sym}"' in r_index.text

                r_status = await client.get("/api/status")
                assert r_status.status_code == 200
                st = r_status.json()
                assert st["connected"] is False
                assert st["connection_state"] == "offline"
                assert st["connection_notice"] is None
                assert st["port"] == 4001
                assert st["market_data_mode"] == "DELAYED"
                assert st["default_market_data_type"] == 3
                assert st["active_market_data_type"] == 3
                assert st["watchlist"] == list(Settings().watchlist.hardcoded_tickers)
                assert st["dte_min"] == 30
                assert st["dte_max"] == 120
                assert st["include_short_dte_for_backtest"] is True
                assert st["default_strike_step"] is None
                assert st["available_strike_steps"] == st["allowed_strike_steps"]
                assert st["available_range_pcts"] == st["allowed_range_pcts"]
                assert st["active_capabilities_ticker"] is None
                assert st["corridor_default_window_strikes"] == 10
                assert st["corridor_default_max_contracts"] == 88
                assert st["corridor_hard_max_contracts"] == 90

                mock_ib.client.marketDataType = 1
                r_status_live = await client.get("/api/status")
                assert r_status_live.status_code == 200
                assert r_status_live.json()["active_market_data_type"] == 1
                delattr(mock_ib.client, "marketDataType")

                r_snaps = await client.get("/api/snapshots/NVDA")
                assert r_snaps.status_code == 200
                snaps = r_snaps.json()
                assert snaps["ticker"] == "NVDA"
                assert snaps["latest_snapshot_id"] == "NVDA_20261111_150000"
                assert len(snaps["snapshots"]) == 1

    run_virtual_loop(_exercise())
    assert mock_ib.disconnected_called is True


def test_chain_endpoint_enriches_bsm_and_handles_422_and_404(tmp_path: Path) -> None:
    app, _repo, _mock_ib = _build_test_app(tmp_path)

    async def _exercise() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_chain = await client.get("/api/chain/nvda")
            assert r_chain.status_code == 200
            data = r_chain.json()
            assert data["meta"]["underlying"] == "NVDA"
            assert data["meta"]["source"] == "CACHE"
            assert data["meta"]["range_pct"] == pytest.approx(0.20)
            assert data["meta"]["strike_step"] == pytest.approx(5.0)
            assert data["meta"]["requested_strike_step"] == pytest.approx(5.0)
            assert isinstance(data["meta"]["available_strike_steps"], list)
            assert isinstance(data["meta"]["available_range_pcts"], list)
            assert data["meta"]["dtes"] == [37, 43, 50, 58]
            # Seeded rows had greeks_source="NONE", so BSM fallback enriched them
            assert data["meta"]["greeks_source_counts"].get("BSM_FALLBACK", 0) > 0
            assert data["walls"]["primary_basis"] == "VOLUME"
            assert data["walls"]["aggregate_primary_call_wall"]["strike"] == 140.0
            assert len(data["profiles"]["expiries"]) == 4
            assert len(data["contracts"]) == 24

            # Explicit snapshot_id query param
            r_snap = await client.get(
                "/api/chain/NVDA", params={"snapshot_id": "NVDA_20261111_150000"}
            )
            assert r_snap.status_code == 200

            # Invalid ticker -> 422
            r_bad = await client.get("/api/chain/BAD$TICKER")
            assert r_bad.status_code == 422
            assert r_bad.json()["error_code"] == "INVALID_TICKER"

            # Uncached valid ticker -> 404
            r_missing = await client.get("/api/chain/PLTR")
            assert r_missing.status_code == 404
            assert r_missing.json()["error_code"] == "SNAPSHOT_NOT_FOUND"

    run_virtual_loop(_exercise())


def test_post_refresh_success_and_offline_503(tmp_path: Path) -> None:
    # 1. Offline Gateway -> HTTP 503 GATEWAY_OFFLINE
    app_offline, _repo_off, _ = _build_test_app(tmp_path / "offline", offline=True)

    async def _exercise_offline() -> None:
        transport = httpx.ASGITransport(app=app_offline)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_503 = await client.post(
                "/api/refresh",
                json={"ticker": "NVDA", "range_pct": 0.20, "strike_step": 5.0},
            )
            assert r_503.status_code == 503
            body = r_503.json()
            assert body["error_code"] == "GATEWAY_OFFLINE"
            assert "4001" in body["message"]

    run_virtual_loop(_exercise_offline())

    # 2. Online Gateway -> HTTP 200 LIVE_REFRESH + persisted to CSVRepository
    app_online, repo_on, _ = _build_test_app(tmp_path / "online", offline=False)

    async def _exercise_online() -> None:
        transport = httpx.ASGITransport(app=app_online)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_ok = await client.post(
                "/api/refresh",
                json={"ticker": "NVDA", "range_pct": 0.20, "strike_step": 5.0},
            )
            assert r_ok.status_code == 200
            payload = r_ok.json()
            assert payload["meta"]["snapshot_id"] == "NVDA_20261111_160000"
            assert payload["meta"]["source"] == "LIVE_REFRESH"
            assert payload["meta"]["range_pct"] == pytest.approx(0.20)
            assert payload["meta"]["strike_step"] == pytest.approx(5.0)
            assert payload["meta"]["exchange_native_verified"] is True
            assert payload["meta"]["exchange_validated_strike_count"] >= 3
            assert 5.0 in payload["meta"]["available_strike_steps"]
            assert len(payload["meta"]["available_range_pcts"]) >= 1
            assert payload["meta"]["dtes"] == [30, 37, 43, 50, 58]
            assert payload["meta"]["greeks_source_counts"].get("BSM_FALLBACK", 0) > 0
            assert len(repo_on.list_snapshots("NVDA")) == 2

            r_status_nvda = await client.get("/api/status", params={"ticker": "NVDA"})
            assert r_status_nvda.status_code == 200
            st_nvda = r_status_nvda.json()
            assert st_nvda["active_capabilities_ticker"] == "NVDA"
            assert st_nvda["available_strike_steps"] == payload["meta"]["available_strike_steps"]
            assert st_nvda["available_range_pcts"] == payload["meta"]["available_range_pcts"]

            r_status_avgo = await client.get("/api/status", params={"ticker": "AVGO"})
            assert r_status_avgo.status_code == 200
            assert r_status_avgo.json()["active_capabilities_ticker"] is None

            r_chain_nvda = await client.get("/api/chain/NVDA")
            assert r_chain_nvda.status_code == 200
            assert r_chain_nvda.json()["meta"]["exchange_native_verified"] is True
            assert (
                r_chain_nvda.json()["meta"]["exchange_validated_strike_count"]
                == payload["meta"]["exchange_validated_strike_count"]
            )

            # Invalid ticker in POST /api/refresh -> 422
            r_bad = await client.post(
                "/api/refresh",
                json={"ticker": "../etc", "range_pct": 0.20, "strike_step": 5.0},
            )
            assert r_bad.status_code == 422
            assert r_bad.json()["error_code"] == "INVALID_TICKER"

    run_virtual_loop(_exercise_online())
    with pytest.raises(GatewayConnectionError):
        # Verify exception class import used for clarity
        raise GatewayConnectionError("check")


def test_dashboard_html_static_assets_and_csv_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _run_sync_inline(func: Callable[..., Any], *args: Any, **_kwargs: Any) -> Any:
        return func(*args)

    monkeypatch.setattr(anyio.to_thread, "run_sync", _run_sync_inline)
    monkeypatch.setattr(
        anyio.CancelScope,
        "__new__",
        lambda _cls, **_kw: contextlib.nullcontext(),
    )
    app, _repo, _mock_ib = _build_test_app(tmp_path)

    async def _asgi_24(scope: Any, receive: Any, send: Any) -> None:
        patched_scope = {**scope, "asgi": {"version": "3.0", "spec_version": "2.4"}}
        await app(patched_scope, receive, send)

    async def _exercise() -> None:
        transport = httpx.ASGITransport(app=_asgi_24)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_html = await client.get("/")
            assert r_html.status_code == 200
            html = r_html.text
            for required_id in (
                'id="gateway-badge"',
                'id="md-type-badge"',
                'id="greeks-source-badge"',
                'id="theme-toggle"',
                'id="settings-gear-btn"',
                'id="settings-drawer"',
                'id="watchlist-toggle"',
                'id="quick-ticker-select"',
                'id="watchlist-panel"',
                'id="watchlist-filter-input"',
                'id="watchlist-rows"',
                'id="watchlist-add-input"',
                'id="watchlist-load-selected"',
                'id="watchlist-progress"',
                '"watchlistMaxSize"',
                '"watchlistAllowCustom"',
                'id="range-pct-select"',
                'id="strike-step-select"',
                'id="snapshot-select"',
                'id="refresh-btn"',
                'id="workspace-tabs"',
                'id="sticky-context-bar"',
                'id="pull-scope-picker"',
                'id="pull-scope-toggle"',
                'id="pull-scope-panel"',
                "btn--network",
                'id="alert-banner"',
                'id="kpi-spot"',
                'id="kpi-walls-ribbon"',
                'id="kpi-corridor-pin"',
                'id="kpi-call-wall"',
                'id="kpi-put-wall"',
                'id="kpi-anomalies"',
                'id="kpi-anomaly-top"',
                'id="walls-basis-label"',
                'id="walls-view-select"',
                'id="walls-metric-select"',
                'id="walls-dte-select"',
                'id="walls-split-dte"',
                'id="walls-show-anomalies"',
                'id="walls-copy-ai-btn"',
                'data-setting-panel="walls"',
                'data-setting-panel="iv_smile"',
                'data-setting-panel="anomalies"',
                'data-setting-panel="greeks"',
                'class="panel-card panel-card--walls" data-panel-id="walls"',
                'class="panel-card is-hidden" data-panel-id="iv_smile"',
                'class="panel-card" data-panel-id="anomalies"',
                'class="panel-card is-hidden" data-panel-id="greeks"',
                'id="chart-walls"',
                'id="chart-iv-smile"',
                'id="chart-anomalies"',
                'id="chart-greeks"',
                'id="chain-table"',
                'id="strategy-auto-populate"',
                'class="chain-leg-col">Leg</th>',
            ):
                assert required_id in html, f"Missing {required_id} in index HTML"
            assert 'colspan="18"' in html
            assert 'id="alert-banner"' in html and 'aria-live="polite"' in html

            for col_key, col_label in (
                ("expiry", "Expiry"),
                ("dte", "DTE"),
                ("right", "Right"),
                ("strike", "Strike"),
                ("moneyness_pct", "Moneyness %"),
                ("bid", "Bid"),
                ("ask", "Ask"),
                ("mark_price", "Mark"),
                ("volume", "Volume"),
                ("open_interest", "Open Int"),
                ("vol_oi", "Vol/OI"),
                ("iv", "IV %"),
                ("delta", "Delta"),
                ("gamma", "Gamma"),
                ("theta", "Theta"),
                ("vega", "Vega"),
                ("greeks_source", "Source"),
            ):
                assert f'data-sort-col="{col_key}">{col_label}<span class="th-sort-ind"' in html, (
                    f"Missing sortable table header {col_label}"
                )
                assert f'data-filter-col="{col_key}"' in html, f"Missing header filter {col_key}"
            assert 'id="table-reset-filters-btn"' in html
            assert 'class="table-filter-row"' in html
            assert 'id="th-filter-expiry"' in html
            assert 'id="th-filter-right"' in html
            assert 'id="th-filter-source"' in html

            # Stylesheets: every <link> from base.html, in cascade order (tokens first).
            sheets = re.findall(r'href="(/static/css/[a-z_]+\.css)\?v=20261211d"', html)
            assert sheets[0] == "/static/css/tokens.css"
            assert sheets[-1] == "/static/css/responsive.css"
            css_texts: list[str] = []
            for sheet in sheets:
                r_sheet = await client.get(sheet)
                assert r_sheet.status_code == 200, sheet
                css_texts.append(r_sheet.text)
            r_css = SimpleNamespace(text="\n".join(css_texts))
            assert "--bg-canvas:" in r_css.text
            assert 'html[data-theme="terminal"]' in r_css.text
            assert "panel-card--span-6" in r_css.text
            assert "panel-resize-handle" in r_css.text
            assert "nwse-resize" in r_css.text
            assert ".panel-card.is-hidden" in r_css.text
            assert ".settings-drawer" in r_css.text
            assert ".badge--live" in r_css.text
            assert ".badge--amber" in r_css.text
            assert ".badge--amber .badge-dot" in r_css.text
            assert ".badge--delayed" in r_css.text
            assert ".badge--muted" in r_css.text
            assert ".btn-sm" in r_css.text
            assert ".th-sort-btn" in r_css.text
            assert ".table-filter-row" in r_css.text
            assert ".th-filter-input.is-filtered" in r_css.text
            assert ".alert-banner.is-fresh" in r_css.text
            assert ".alert-banner-close" in r_css.text
            assert ".chain-add-leg-btn" in r_css.text
            assert ".snap-picker__panel" in r_css.text
            assert ".wl-marquee" in r_css.text
            assert ".wl-row.is-marquee" in r_css.text
            assert ".panel-card--backtest" in r_css.text
            assert len(sheets) == 15
            assert "/static/css/portfolio_advisor.css" in sheets
            assert "/static/css/backtest_robustness.css" in sheets
            assert "/static/css/settings.css" in sheets
            assert "/static/css/screener.css" in sheets
            assert ".screener-scroll" in r_css.text

            # Dashboard ES modules: crawl the import graph from the served entry point.
            r_main = await client.get("/static/js/dashboard/main.js")
            assert r_main.status_code == 200
            assert r_main.headers["cache-control"] == "no-cache"
            module_texts: dict[str, str] = {"main.js": r_main.text}
            pending = ["main.js"]
            while pending:
                for spec in re.findall(r'from "\./([a-z_]+\.js)"', module_texts[pending.pop()]):
                    if spec not in module_texts:
                        r_mod = await client.get(f"/static/js/dashboard/{spec}")
                        assert r_mod.status_code == 200, spec
                        module_texts[spec] = r_mod.text
                        pending.append(spec)
            assert len(module_texts) >= 10
            r_js = SimpleNamespace(text="\n".join(module_texts.values()))
            assert "Plotly.react" in r_js.text
            assert "Plotly.purge" in r_js.text
            assert "DEFAULT_PANEL_VISIBILITY" in r_js.text
            assert "ibkr_panel_visibility_v1" in r_js.text
            assert "applyPanelVisibility" in r_js.text
            assert "TYPE 1: LIVE OPRA" in r_js.text
            assert "TYPE 2: FROZEN" in r_js.text
            assert "TYPE 3: 15M DELAYED" in r_js.text
            assert "TYPE 4: DELAYED-FROZEN" in r_js.text
            assert "applyMdTypeBadge" in r_js.text
            assert "30&ndash;120 DTE WEEKLY EXPIRATIONS" in html
            assert '<option value="auto" selected>Auto</option>' in html
            assert 'id="dte-max-select"' in html
            assert 'value="0:29">0&ndash;29d (Short)</option>' in html
            assert 'value="0:120">0&ndash;120d (All)</option>' in html
            assert 'id="include-short-dte-toggle"' in html
            assert 'id="backtest-dte-max"' in html
            assert 'min="0" max="120"' in html
            assert 'data-dte-bucket="BUCKET:0-29"' in html
            assert 'id="dte-bucket-tabs"' in html
            assert 'data-dte-bucket="BUCKET:61-90"' in html
            assert 'data-dte-bucket="BUCKET:91-120"' in html
            assert "30&ndash;59 DTE" not in html
            assert "&gt;30D" not in html
            assert "CHECKING FEED..." in html
            assert "&bull;" not in r_js.text
            assert "&mdash;" not in r_js.text
            assert "var minStep = 5;" not in r_js.text
            assert "delBtn.disabled = state.strategyLegs.length <= 1" not in r_js.text
            assert "if (state.strategyLegs.length <= 1) return" not in r_js.text
            assert '<script type="module" src="/static/js/dashboard/main.js?v=20261211d">' in html
            assert 'source === "CACHED_PREVIEW"' not in r_js.text
            assert 'source !== "CACHED_PREVIEW"' not in r_js.text
            assert "GATEWAY TIMEOUT \\u2022 SOCKET RESET" in r_js.text
            assert "GATEWAY LINK LOST" in r_js.text
            assert "timeout_reset" in r_js.text
            assert "connection_lost" in r_js.text
            assert html.count('<option value="">Auto (Follow Walls)</option>') == 2
            assert 'id="collector-control"' not in html
            assert "Delayed Type 3/4 Feed" not in r_js.text
            assert "Port 4001" not in r_js.text
            for js_hook in (
                "populateWallsDteFilter",
                "makeWallReferenceMarker",
                "buildSymmetricPositiveTicks",
                "computeStrikeAxisGeometry",
                "localStepByKey",
                "stepBadgeText",
                "resolveWallCandidate",
                "buildWallsAiPrompt",
                "copyWallsAiPrompt",
                "Top 3 strategie opcyjne",
                "BEZ ŚCIANY TEKSTU",
                "snapCardToGrid",
                "panel-resize-handle",
                "initChartResizeHandling",
                "ibkr_walls_view",
                "ibkr_walls_show_anomalies",
                "walls-dte-select",
                "dte-max-select",
                "include-short-dte-toggle",
                "parseDashboardDteWindow",
                "buildRefreshDtePayload",
                "include_short_dte",
                "display_dte_min",
                "display_dte_max",
                "BUCKET:0-29",
                "dte-bucket-tabs",
                "matchesDteFilterValue",
                "syncDteBucketTabs",
                "BUCKET:91-120",
                "syncControlCapabilities",
                "resetControlCapabilities",
                "exchange_validated_strike_count",
                "exchange_native_verified",
                "renderStrategyPayoffChart",
                "autoBuildStrategy",
                "evaluateStrategyRequest",
                "syncStrategySelectors",
                "extractApiErrorMessage",
                "resolveLocalContractMid",
                "findExactEvaluatedLeg",
                "snapLegToValidContract",
                "clearAlertBanner",
                "textSnippet",
                "timeoutMs",
                "elapsedMs",
                "addSpecificStrategyLeg",
                "maybeAutoPopulateStrategy",
                "snapDteValueToExpiries",
                "applyTickerPullPrefsToControls",
                "ibkr_strategy_auto_populate_v1",
                "ibkr_pull_prefs_v1",
                "UI_RENDER",
                "REFRESH_HTTP",
                "chain-add-leg-btn",
                "alert-banner-close",
                "markStrategyEvaluationDirty",
                "wireWorkspaceControls",
                "ibkr_workspace_mode_v1",
                "syncStrategyActionButtons",
                "strategyPendingEvaluate",
                "configuredDefaultMdType",
                "gatewayAddressLabel",
                "configuredFeedBannerSummary",
                "strategy: true",
                "corridor: true",
                "startCorridorStream",
                "stopCorridorStream",
                "refreshCorridorQuotesOneShot",
                "refreshStrategyLegsQuotesOnly",
                "renderCorridorChart",
                "renderCorridorLadderChart",
                "renderCorridorTable",
                "updateCorridorSubsBadge",
                "getDefaultWindowStrikes",
                "getDefaultMaxContracts",
                "getHardMaxContracts",
                "TABLE_COLUMNS",
                "matchesNumericFilterExpr",
                "applyTableSort",
                "populateTableHeaderFilters",
                "resetAllTableFilters",
                "ibkr_chain_table_sort_v1",
                "sortedChainExpiries",
                "resolveGoverningExpiryInfo",
                "resolveGoverningExpiry",
                "resolveCorridorTargetExpiry",
                "computeResolvedCorridorExpiry",
                "resolveCorridorExpiryInfo",
                "resolveStrategyTargetExpiry",
                "formatAutoFollowLabel",
                "formatCorridorAutoFollowLabel",
                "syncAutoFollowOptionLabels",
                "buildCorridorLegLookup",
                "corridorLegSubscriptionSignature",
                "reconcileCorridorFrameWithStrategy",
                "syncCorridorWithStrategy",
                "buildCorridorCellTooltip",
            ):
                assert js_hook in r_js.text, f"Missing {js_hook} in dashboard modules"

            assert 'data-setting-panel="strategy"' in html
            assert 'data-setting-panel="corridor"' in html
            assert 'data-workspace-tab="screener"' in html
            assert 'data-workspace-tab="desk"' in html
            assert 'data-workspace-tab="portfolio"' in html
            assert 'data-workspace-tab="backtest"' in html
            assert 'data-panel-id="best_option"' in html
            assert 'id="best-option-card"' in html
            assert 'id="screener-body"' in html
            assert 'data-strategy-preset="BEAR_CALL_SPREAD"' in html
            assert 'data-strategy-preset="BEAR_PUT_SPREAD"' in html
            assert "ibkr_screener_prefs_v1" in r_js.text
            assert "panel-toggle-btn" not in html
            assert "panel-toggle-pill" not in html
            assert html.count("data-setting-panel=") == 6
            assert 'data-panel-id="corridor"' in html
            assert 'data-panel-id="trade_ledger"' in html
            assert 'data-panel-id="backtest"' in html
            assert 'id="backtest-card"' in html
            assert 'id="snapshot-picker"' in html
            assert 'id="wall-corridor-card"' in html
            assert '<h2 class="panel-title">Wall Strike Corridor</h2>' in html
            assert "0 / 90 SUBS" in html
            assert '<option value="10" selected>&plusmn;10 Strikes</option>' in html
            assert 'id="corridor-table"' in html
            assert 'id="corridor-tbody"' in html
            assert (
                '<th colspan="5" class="corridor-group-th corridor-group-calls">CALLS</th>' in html
            )
            assert (
                '<th colspan="1" class="corridor-group-th corridor-group-strike">STRIKE</th>'
                in html
            )
            assert '<th colspan="5" class="corridor-group-th corridor-group-puts">PUTS</th>' in html
            assert '<td colspan="11" class="empty-row">No corridor quotes loaded.</td>' in html
            assert 'id="corridor-refresh-btn"' in html
            assert 'id="corridor-stream-toggle"' in html
            assert 'id="corridor-reprice-btn"' not in html
            assert 'id="corridor-auto-reprice"' in html
            assert 'data-panel-id="strategy"' in html
            assert 'id="strategy-autobuild-btn"' in html
            assert 'id="strategy-evaluate-btn"' in html
            assert "Evaluate / Re-Price" in html
            assert 'id="strategy-legs-tbody"' in html
            assert ".panel-card--corridor" in r_css.text
            assert ".corridor-stream-switch" in r_css.text
            assert ".chart-canvas--corridor" in r_css.text
            assert ".corridor-thead-groups" in r_css.text
            assert ".corridor-strike-cell" in r_css.text
            assert ".wall-badge-atm" in r_css.text
            assert ".wall-badge-leg-buy" in r_css.text
            assert ".wall-badge-leg-sell" in r_css.text
            assert ".corridor-cell-leg-buy" in r_css.text
            assert ".corridor-cell-leg-sell" in r_css.text
            assert ".corridor-side-itm" in r_css.text
            assert ".panel-card--strategy" in r_css.text
            assert ".chart-canvas--strategy" in r_css.text
            assert ".chart-canvas--strategy.is-idle" in r_css.text

            r_csv = await client.get("/api/csv/NVDA")
            assert r_csv.status_code == 200
            assert r_csv.headers["content-type"].startswith("text/csv")
            assert "snapshot_id" in r_csv.text
            assert "NVDA_20261111_150000" in r_csv.text

            r_csv_hist = await client.get(
                "/api/csv/NVDA", params={"snapshot_id": "NVDA_20261111_150000"}
            )
            assert r_csv_hist.status_code == 200

            r_csv_404 = await client.get(
                "/api/csv/NVDA", params={"snapshot_id": "NVDA_19990101_000000"}
            )
            assert r_csv_404.status_code == 404
            assert r_csv_404.json()["error_code"] == "SNAPSHOT_NOT_FOUND"

            r_csv_422 = await client.get("/api/csv/BAD$TICKER")
            assert r_csv_422.status_code == 422
            assert r_csv_422.json()["error_code"] == "INVALID_TICKER"

            # Verify Auto strike step (null) works cleanly on POST /api/refresh
            r_auto = await client.post(
                "/api/refresh",
                json={"ticker": "NVDA", "range_pct": 0.20, "strike_step": None},
            )
            assert r_auto.status_code == 200

    run_virtual_loop(_exercise())


def test_expanded_120_dte_refresh_and_query_filtering(tmp_path: Path) -> None:
    app, _repo, mock_ib = _build_test_app(tmp_path, offline=False)

    async def _expirations_up_to_125(
        symbol: str, _fut_exch: str, _sec_type: str, _con_id: int
    ) -> list[Any]:
        base = date(2026, 11, 11)
        exps = [(base + timedelta(days=d)).strftime("%Y%m%d") for d in (30, 58, 93, 120, 125)]
        return [
            SimpleNamespace(
                exchange="SMART",
                tradingClass=symbol,
                multiplier="100",
                expirations=exps,
                strikes=[135.0, 140.0, 145.0],
            )
        ]

    mock_ib.reqSecDefOptParamsAsync = _expirations_up_to_125  # type: ignore[method-assign]

    async def _exercise() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_ref = await client.post(
                "/api/refresh",
                json={
                    "ticker": "NVDA",
                    "range_pct": 0.20,
                    "strike_step": 5.0,
                    "dte_min": 30,
                    "dte_max": 120,
                },
            )
            assert r_ref.status_code == 200
            assert r_ref.json()["meta"]["dtes"] == [30, 58, 93, 120]

            r_bucket = await client.get("/api/chain/NVDA", params={"dte_min": 61, "dte_max": 120})
            assert r_bucket.status_code == 200
            assert r_bucket.json()["meta"]["dtes"] == [93, 120]

            r_bad_dte = await client.get("/api/chain/NVDA", params={"dte_max": 121})
            assert r_bad_dte.status_code == 422

    run_virtual_loop(_exercise())


def test_strategy_suggest_and_evaluate_endpoints(tmp_path: Path) -> None:
    app, repo, _mock_ib = _build_test_app(tmp_path, offline=True)
    # Seed a multi-strike ticker (AAPL) so Iron Condor + 4 presets all construct cleanly
    ts = datetime(2026, 11, 11, 15, 30, 0, tzinfo=UTC)
    rich_rows: list[dict[str, Any]] = []
    conid = 9000
    for dte in (37, 65):
        expiry = (ts.date() + timedelta(days=dte)).isoformat()
        for strike in (125.0, 130.0, 135.0, 140.0, 145.0, 150.0, 155.0):
            for right in ("C", "P"):
                conid += 1
                rich_rows.append(
                    {
                        "snapshot_id": make_snapshot_id("AAPL", ts),
                        "snapshot_ts_utc": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "market_date": "2026-11-11",
                        "market_data_type": 3,
                        "underlying": "AAPL",
                        "underlying_conid": 265598,
                        "underlying_price": 140.0,
                        "option_conid": conid,
                        "expiry": expiry,
                        "dte": dte,
                        "strike": strike,
                        "moneyness_pct": ((strike - 140.0) / 140.0) * 100.0,
                        "right": right,
                        "bid": 4.0,
                        "ask": 4.4,
                        "last": 4.2,
                        "close": 4.2,
                        "volume": 2000 if strike in (130.0, 150.0) else 250,
                        "open_interest": None,
                        "iv": None,
                        "delta": None,
                        "gamma": None,
                        "theta": None,
                        "vega": None,
                        "greeks_source": "NONE",
                    }
                )
    repo.save_snapshot("AAPL", rich_rows)

    async def _exercise() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_all = await client.post("/api/strategy/suggest", json={"ticker": "AAPL"})
            assert r_all.status_code == 200
            payload = r_all.json()
            assert payload["ticker"] == "AAPL"
            kinds = [ev["strategy_kind"] for ev in payload["evaluations"]]
            assert kinds == [
                "BULL_PUT_SPREAD",
                "BULL_CALL_SPREAD",
                "DIAGONAL_SPREAD",
                "IRON_CONDOR",
                "BEAR_CALL_SPREAD",
                "BEAR_PUT_SPREAD",
                "SHORT_PUT",
                "COVERED_CALL",
            ]
            condor = payload["evaluations"][3]
            assert len(condor["legs"]) == 4
            assert condor["risk"]["expected_move_1sigma_low"] is not None

            exp_front = (ts.date() + timedelta(days=37)).isoformat()
            r_eval = await client.post(
                "/api/strategy/evaluate",
                json={
                    "ticker": "NVDA",
                    "strategy_kind": "CUSTOM",
                    "legs": [
                        {
                            "side": "SELL",
                            "right": "P",
                            "expiry": exp_front,
                            "strike": 140.0,
                            "qty": 1,
                        },
                        {
                            "side": "BUY",
                            "right": "P",
                            "expiry": exp_front,
                            "strike": 135.0,
                            "qty": 1,
                        },
                    ],
                    "days_forward": 10,
                    "iv_shift": -0.05,
                    "qty_multiplier": 2,
                },
            )
            assert r_eval.status_code == 200
            ev = r_eval.json()
            assert ev["strategy_kind"] == "CUSTOM"
            assert ev["qty_multiplier"] == 2
            assert any(c["label"].startswith("Simulated (T+10d") for c in ev["curves"])

            r_bad_leg = await client.post(
                "/api/strategy/evaluate",
                json={
                    "ticker": "NVDA",
                    "strategy_kind": "CUSTOM",
                    "legs": [
                        {
                            "side": "BUY",
                            "right": "C",
                            "expiry": exp_front,
                            "strike": 999.0,
                            "qty": 1,
                        }
                    ],
                },
            )
            assert r_bad_leg.status_code == 422

            r_404 = await client.post(
                "/api/strategy/suggest",
                json={"ticker": "PLTR", "strategy_kind": "BULL_PUT_SPREAD"},
            )
            assert r_404.status_code == 404

            r_shares = await client.post(
                "/api/strategy/suggest",
                json={
                    "ticker": "AAPL",
                    "strategy_kind": "BULL_PUT_SPREAD",
                    "stock_shares": 200,
                },
            )
            assert r_shares.status_code == 200
            ev_shares = r_shares.json()["evaluations"][0]
            assert ev_shares["stock_shares"] == 200
            assert ev_shares["net_greeks"]["delta_shares"] > 100.0

            r_cc_default = await client.post(
                "/api/strategy/suggest",
                json={"ticker": "AAPL", "strategy_kind": "COVERED_CALL"},
            )
            assert r_cc_default.status_code == 200
            assert r_cc_default.json()["evaluations"][0]["stock_shares"] == 100

    run_virtual_loop(_exercise())


def test_dynamic_live_config_and_custom_gateway_host_port_across_ui_and_api(
    tmp_path: Path,
) -> None:
    custom_settings = Settings(
        ibkr=IBKRSettings(
            host="10.0.0.5",
            port=7496,
            market_data_mode="LIVE",
            default_market_data_type=1,
            fallback_market_data_type=2,
        ),
        storage=StorageSettings(),
    )
    repo = CSVRepository(custom_settings.storage, root=tmp_path)
    mock_ib = _MockIB(offline=True)
    client = IBKRBrokerClient(custom_settings, ib_factory=lambda: mock_ib)
    fetcher = PagedOptionChainFetcher(client, custom_settings, sleep=noop_sleep)
    app = create_app(settings=custom_settings, repo=repo, broker_client=client, fetcher=fetcher)

    async def _exercise() -> None:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as http_client:
                r_index = await http_client.get("/")
                assert r_index.status_code == 200
                html = r_index.text
                assert "10.0.0.5:7496" in html
                assert "Live Type 1/2 Feed" in html
                assert "Delayed Type 3/4 Feed" not in html
                assert '"defaultMarketDataType": 1' in html
                assert '"marketDataMode": "LIVE"' in html
                assert '"ibkrPort": 7496' in html

                r_status = await http_client.get("/api/status")
                assert r_status.status_code == 200
                st = r_status.json()
                assert st["host"] == "10.0.0.5"
                assert st["port"] == 7496
                assert st["market_data_mode"] == "LIVE"
                assert st["default_market_data_type"] == 1
                assert st["fallback_market_data_type"] == 2
                assert st["active_market_data_type"] == 1

                r_503 = await http_client.post(
                    "/api/refresh",
                    json={"ticker": "NVDA", "range_pct": 0.20, "strike_step": 5.0},
                )
                assert r_503.status_code == 503
                err_msg = r_503.json()["message"]
                assert "10.0.0.5:7496" in err_msg
                assert "4001" not in err_msg

    run_virtual_loop(_exercise())


def test_lifespan_creates_storage_layout_on_empty_root(tmp_path: Path) -> None:
    settings = Settings(storage=StorageSettings())
    repo = CSVRepository(settings.storage, root=tmp_path)
    client = IBKRBrokerClient(settings, ib_factory=lambda: _MockIB(offline=True))
    app = create_app(settings=settings, repo=repo, broker_client=client)

    async def _exercise() -> None:
        async with app.router.lifespan_context(app):
            assert repo.snapshots_dir.is_dir()
            assert repo.latest_dir.is_dir()
            assert repo.index_path.parent.is_dir()

    run_virtual_loop(_exercise())


def test_service_level_validation_errors_map_to_structured_422(tmp_path: Path) -> None:
    app, _repo, _mock_ib = _build_test_app(tmp_path, offline=True)

    async def _exercise() -> None:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                resp = await http.get("/api/chain/NVDA?dte_min=60&dte_max=40")
                assert resp.status_code == 422
                body = resp.json()
                assert body["error_code"] == "INVALID_REQUEST"
                assert body["message"] == body["detail"] == "dte_min must be <= dte_max"

    run_virtual_loop(_exercise())


def test_short_dte_refresh_display_isolation_and_zero_dte_chain_and_strategy(
    tmp_path: Path,
) -> None:
    app, repo, mock_ib = _build_test_app(tmp_path, offline=False)

    async def _expirations_with_short_and_zero_dte(
        symbol: str, _fut_exch: str, _sec_type: str, _con_id: int
    ) -> list[Any]:
        base = date(2026, 11, 11)
        exps = [(base + timedelta(days=d)).strftime("%Y%m%d") for d in (0, 9, 16, 37, 65)]
        return [
            SimpleNamespace(
                exchange="SMART",
                tradingClass=symbol,
                multiplier="100",
                expirations=exps,
                strikes=[135.0, 140.0, 145.0],
            )
        ]

    mock_ib.reqSecDefOptParamsAsync = _expirations_with_short_and_zero_dte  # type: ignore[method-assign]

    async def _exercise() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_ref = await client.post(
                "/api/refresh",
                json={
                    "ticker": "NVDA",
                    "range_pct": 0.20,
                    "strike_step": 5.0,
                    "dte_min": 30,
                    "dte_max": 120,
                    "include_short_dte": True,
                    "display_dte_min": 30,
                    "display_dte_max": 120,
                },
            )
            assert r_ref.status_code == 200
            ref_body = r_ref.json()
            assert ref_body["meta"]["dtes"] == [37, 65]

            # Full merged archive includes 0-DTE and short-DTE rows on disk
            archived = repo.load_latest("NVDA")
            archived_dtes = sorted({int(x) for x in archived["dte"].to_list()})
            assert 0 in archived_dtes
            assert any(0 < d < 30 for d in archived_dtes)
            assert 37 in archived_dtes

            # Omitted query bounds isolate >= 30 DTE by default
            r_default = await client.get("/api/chain/NVDA")
            assert r_default.status_code == 200
            assert r_default.json()["meta"]["dtes"] == [37, 65]

            # Explicit 0..29 query surfaces short-DTE slice from cache
            r_short = await client.get("/api/chain/NVDA", params={"dte_min": 0, "dte_max": 29})
            assert r_short.status_code == 200
            short_dtes = r_short.json()["meta"]["dtes"]
            assert all(0 <= d <= 29 for d in short_dtes)
            assert 0 in short_dtes

            # Explicit 0..0 DTE query is valid (dte_max ge=0)
            r_zero = await client.get("/api/chain/NVDA", params={"dte_min": 0, "dte_max": 0})
            assert r_zero.status_code == 200
            assert r_zero.json()["meta"]["dtes"] == [0]

            # Strategy suggest supports 0..29 DTE window
            r_strat = await client.post(
                "/api/strategy/suggest",
                json={
                    "ticker": "NVDA",
                    "strategy_kind": "BULL_PUT_SPREAD",
                    "dte_min": 0,
                    "dte_max": 29,
                },
            )
            assert r_strat.status_code == 200
            evals = r_strat.json()["evaluations"]
            assert len(evals) == 1
            assert all(0 <= leg["dte"] <= 29 for leg in evals[0]["legs"])

    run_virtual_loop(_exercise())


def test_status_exposes_connection_state_across_timeout_reconnect_and_disconnect(
    tmp_path: Path,
) -> None:
    settings = Settings(
        ibkr=IBKRSettings(request_timeout_sec=0.05),
        storage=StorageSettings(),
    )
    repo = CSVRepository(settings.storage, root=tmp_path)
    ts = datetime(2026, 11, 11, 15, 0, 0, tzinfo=UTC)
    repo.save_snapshot(
        "NVDA",
        _seed_nvda_rows(ts),
        range_pct=0.20,
        strike_step=5.0,
        requested_strike_step=5.0,
    )
    mock_ib = _MockIB(offline=False)
    orig_qualify = mock_ib.qualifyContractsAsync
    mode = {"next": "timeout"}

    async def _controlled_qualify(*contracts: Any) -> list[Any]:
        if mode["next"] == "timeout":
            mode["next"] = "ok"
            await asyncio.sleep(5.0)
        if mode["next"] == "drop":
            mode["next"] = "ok"
            mock_ib._connected = False
            mock_ib.errorEvent.emit(0, 1100, "Connectivity between IBKR and TWS lost", "")
            raise ConnectionError("socket closed by peer")
        return await orig_qualify(*contracts)

    mock_ib.qualifyContractsAsync = _controlled_qualify  # type: ignore[method-assign]
    client = IBKRBrokerClient(settings, ib_factory=lambda: mock_ib)
    fetcher = PagedOptionChainFetcher(
        client,
        settings,
        clock=lambda: datetime(2026, 11, 11, 16, 0, 0, tzinfo=UTC),
        sleep=noop_sleep,
    )
    app = create_app(settings=settings, repo=repo, broker_client=client, fetcher=fetcher)

    async def _exercise() -> None:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as http_client:
                # 1. Initial offline state before any broker pull
                st0 = (await http_client.get("/api/status")).json()
                assert st0["connected"] is False
                assert st0["connection_state"] == "offline"
                assert st0["connection_notice"] is None

                # 2. Timeout during refresh -> 503 GATEWAY_TIMEOUT & status becomes timeout_reset
                r_timeout = await http_client.post(
                    "/api/refresh",
                    json={"ticker": "NVDA", "range_pct": 0.20, "strike_step": 5.0},
                )
                assert r_timeout.status_code == 503
                assert r_timeout.json()["error_code"] == "GATEWAY_TIMEOUT"
                st1 = (await http_client.get("/api/status")).json()
                assert st1["connected"] is False
                assert st1["connection_state"] == "timeout_reset"
                assert isinstance(st1["connection_notice"], str)
                assert "recycled" in st1["connection_notice"].lower()
                assert "Traceback" not in st1["connection_notice"]

                # 3. Subsequent successful refresh -> auto-reconnects & clears notice
                r_ok = await http_client.post(
                    "/api/refresh",
                    json={"ticker": "NVDA", "range_pct": 0.20, "strike_step": 5.0},
                )
                assert r_ok.status_code == 200
                st2 = (await http_client.get("/api/status")).json()
                assert st2["connected"] is True
                assert st2["connection_state"] == "connected"
                assert st2["connection_notice"] is None

                # 4. Mid-pull link loss -> 503 GATEWAY_OFFLINE & status becomes connection_lost
                mode["next"] = "drop"
                r_lost = await http_client.post(
                    "/api/refresh",
                    json={"ticker": "NVDA", "range_pct": 0.20, "strike_step": 5.0},
                )
                assert r_lost.status_code == 503
                assert r_lost.json()["error_code"] == "GATEWAY_OFFLINE"
                st3 = (await http_client.get("/api/status")).json()
                assert st3["connected"] is False
                assert st3["connection_state"] == "connection_lost"
                assert isinstance(st3["connection_notice"], str)
                assert "1100" in st3["connection_notice"]

                # 5. Explicit disconnect clears diagnostics back to offline
                app.state.service.broker_client.disconnect()
                st4 = (await http_client.get("/api/status")).json()
                assert st4["connected"] is False
                assert st4["connection_state"] == "offline"
                assert st4["connection_notice"] is None

    run_virtual_loop(_exercise())


def test_lifespan_configures_isolated_logging_and_closes_handlers_on_shutdown(
    tmp_path: Path,
) -> None:
    root1 = tmp_path / "run_one"
    root2 = tmp_path / "run_two"
    settings = Settings(storage=StorageSettings())
    repo1 = CSVRepository(settings.storage, root=root1)
    client1 = IBKRBrokerClient(settings, ib_factory=lambda: _MockIB(offline=True))
    app1 = create_app(settings=settings, repo=repo1, broker_client=client1)

    def _analyzer_handlers() -> list[logging.Handler]:
        return [h for h in logging.getLogger().handlers if h.get_name() == "analyzer"]

    async def _exercise() -> None:
        async with app1.router.lifespan_context(app1):
            log_path1 = root1 / "data" / "logs" / "analyzer.log"
            assert log_path1.is_file()
            handlers = _analyzer_handlers()
            assert len(handlers) == 2
            for handler in handlers:
                handler.flush()
            assert "offline-first cache ready" in log_path1.read_text(encoding="utf-8")

        # Shutdown flushed, removed, and closed all "analyzer" handlers (no Windows file lock)
        assert _analyzer_handlers() == []
        (root1 / "data" / "logs" / "analyzer.log").unlink()

        # Subsequent create_app() writes cleanly to its own isolated tmp root
        repo2 = CSVRepository(settings.storage, root=root2)
        client2 = IBKRBrokerClient(settings, ib_factory=lambda: _MockIB(offline=True))
        app2 = create_app(settings=settings, repo=repo2, broker_client=client2)
        async with app2.router.lifespan_context(app2):
            log_path2 = root2 / "data" / "logs" / "analyzer.log"
            assert log_path2.is_file()
            assert not (root1 / "data" / "logs" / "analyzer.log").exists()
            assert len(_analyzer_handlers()) == 2

        assert _analyzer_handlers() == []

    run_virtual_loop(_exercise())


def test_sync_api_routes_offload_via_in_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _repo, _mock_ib = _build_test_app(tmp_path, offline=True)
    dispatched: list[str] = []
    executor_calls = 0
    real_in_thread = web_api._in_thread
    real_run_in_executor = VirtualEventLoop.run_in_executor

    async def _run_sync_inline(func: Callable[..., Any], *args: Any, **_kwargs: Any) -> Any:
        return func(*args)

    async def _spy_in_thread(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        dispatched.append(getattr(fn, "__name__", str(fn)))
        return await real_in_thread(fn, *args, **kwargs)

    def _spy_executor(
        self_loop: VirtualEventLoop,
        executor: Any,
        func: Callable[..., Any],
        *args: Any,
    ) -> Any:
        nonlocal executor_calls
        executor_calls += 1
        return real_run_in_executor(self_loop, executor, func, *args)

    monkeypatch.setattr(anyio.to_thread, "run_sync", _run_sync_inline)
    monkeypatch.setattr(
        anyio.CancelScope,
        "__new__",
        lambda _cls, **_kw: contextlib.nullcontext(),
    )
    monkeypatch.setattr(web_api, "_in_thread", _spy_in_thread)
    monkeypatch.setattr(VirtualEventLoop, "run_in_executor", _spy_executor)

    async def _exercise() -> None:
        async def _asgi_24(scope: Any, receive: Any, send: Any) -> None:
            patched_scope = {**scope, "asgi": {"version": "3.0", "spec_version": "2.4"}}
            await app(patched_scope, receive, send)

        transport = httpx.ASGITransport(app=_asgi_24)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            assert (await client.get("/api/status")).status_code == 200
            assert (await client.get("/api/snapshots/NVDA")).status_code == 200
            assert (await client.get("/api/chain/NVDA")).status_code == 200
            r_csv = await client.get("/api/csv/NVDA")
            assert r_csv.status_code == 200
            assert (
                await client.post("/api/strategy/suggest", json={"ticker": "NVDA"})
            ).status_code == 200
            assert (
                await client.post(
                    "/api/strategy/evaluate",
                    json={"ticker": "NVDA", "strategy_kind": "BULL_PUT_SPREAD"},
                )
            ).status_code == 200
            assert (await client.get("/api/ledger")).status_code == 200
            r_imp = await client.post(
                "/api/ledger/import",
                files={"file": ("sample.csv", b"Symbol,AssetCategory\n", "text/csv")},
            )
            assert r_imp.status_code == 200

    run_virtual_loop(_exercise())

    expected_fns = [
        "get_status",
        "list_snapshots",
        "load_chain_analytics",
        "resolve_csv_path",
        "suggest_strategies",
        "evaluate_strategy",
        "get_ledger_dashboard",
        "import_ledger_file",
    ]
    assert dispatched == expected_fns
    assert executor_calls == len(expected_fns)
