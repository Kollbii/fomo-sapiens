"""End-to-end user journey tests across Screener, Ticker Desk, Portfolio, Backtest & Settings."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

from src.storage.ledger_schema import AccountSummarySnapshot, LedgerPositionRow
from tests.support.aio import run_virtual_loop
from tests.support.factories import inline_to_thread
from tests.support.factories import patch_inline_threads as _patch_inline_threads


def _seed_offline_portfolio_fixtures(app: Any) -> Path:
    """Seed isolated tmp_path `account_summary.json` + `open_positions.csv` for offline E2E."""
    svc = app.state.service
    svc.ledger.now_fn = svc.fetcher.clock
    svc.ledger.repo.save_account_summary(
        AccountSummarySnapshot(
            source="GATEWAY_LIVE",
            currency="USD",
            account_type="MARGIN",
            net_liquidation=150_000.0,
            total_cash_value=60_000.0,
            settled_cash=55_000.0,
            buying_power=220_000.0,
            available_funds=115_000.0,
            excess_liquidity=122_000.0,
            init_margin_req=35_000.0,
            maint_margin_req=28_000.0,
            leverage=1.12,
            cushion=0.8133,
            day_trades_remaining=3,
            updated_at="2026-11-20T18:55:00Z",
        )
    )
    svc.ledger.repo.replace_positions(
        [
            LedgerPositionRow(
                conid=4350,
                symbol="AVGO",
                underlying="AVGO",
                asset_class="STK",
                position=100.0,
                avg_cost=170.0,
                mark_price=180.0,
                source="GATEWAY_LIVE",
                updated_at="2026-11-20T18:55:00Z",
            ),
            LedgerPositionRow(
                conid=700002,
                symbol="AVGO  261218C00170000",
                underlying="AVGO",
                asset_class="OPT",
                expiry="20261218",
                strike=170.0,
                right="C",
                position=-1.0,
                avg_cost=11.0,
                mark_price=14.50,
                source="GATEWAY_LIVE",
                updated_at="2026-11-20T18:55:00Z",
            ),
            LedgerPositionRow(
                conid=700001,
                symbol="NVDA  261218C00150000",
                underlying="NVDA",
                asset_class="OPT",
                expiry="20261218",
                strike=150.0,
                right="C",
                position=-1.0,
                avg_cost=3.50,
                mark_price=2.20,
                source="GATEWAY_LIVE",
                updated_at="2026-11-20T18:55:00Z",
            ),
        ]
    )
    return Path(svc.ledger.repo.ledger_dir)


@contextlib.contextmanager
def _live_e2e_server(app: Any) -> Iterator[str]:
    """Start an ephemeral local Uvicorn server for headless Playwright E2E checks."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 5.0
    ready = False
    try:
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"{base_url}/api/status", timeout=0.5) as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except (urllib.error.URLError, OSError):
                time.sleep(0.05)
        assert ready, f"E2E uvicorn server did not become ready on {base_url}"
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


def test_e2e_fresh_launch_screener_default_and_settings_drawer(
    e2e_app: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fresh load defaults to Screener, hides KPI strip, exposes Settings Drawer & bootstrap."""
    monkeypatch.setattr(asyncio, "to_thread", inline_to_thread)
    asgi_app = _patch_inline_threads(monkeypatch, e2e_app)

    async def _exercise() -> None:
        transport = httpx.ASGITransport(app=asgi_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_html = await client.get("/")
            assert r_html.status_code == 200
            html = r_html.text

            assert 'data-workspace-mode="screener"' in html
            assert 'data-show-kpi-strip="false"' in html
            assert "?v=20261211d" in html

            # #best-option-card appears before Desk panels inside .chart-grid
            pos_screener = html.find('id="best-option-card"')
            pos_walls = html.find('data-panel-id="walls"')
            assert pos_screener != -1 and pos_walls != -1
            assert pos_screener < pos_walls

            # All 5 Settings Gearbox groups + controls present
            for sid in (
                "settings-gear-btn",
                "settings-drawer",
                "setting-show-kpi-strip",
                "setting-show-all-tab",
                "setting-theme-print",
                "setting-theme-terminal",
                "setting-range-pct",
                "setting-strike-step",
                "setting-default-dte",
                "setting-strategy-auto-populate",
                "setting-corridor-auto-reprice",
                "setting-bt-capital",
                "setting-ai-prompt-lang",
            ):
                assert f'id="{sid}"' in html

            # Retired clutter IDs stay absent
            for retired in (
                "editorial-banner-slot",
                "panel-visibility-controls",
                "watchlist-load-bar",
                "bt-rob-run-all-btn",
                "bt-rob-verdicts",
                "filter-dte",
                "filter-right",
            ):
                assert f'id="{retired}"' not in html

            # Bootstrap payload carries riskFreeRate & config
            m_boot = re.search(
                r'<script id="app-bootstrap" type="application/json">\s*(.*?)\s*</script>',
                html,
                re.S,
            )
            assert m_boot is not None
            boot = json.loads(m_boot.group(1))
            assert boot["defaultTicker"] == "NVDA"
            assert isinstance(boot["riskFreeRate"], float)

    run_virtual_loop(_exercise())


def test_e2e_screener_to_desk_watchlist_portfolio_and_backtest_journeys(
    e2e_app: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise offline API user journeys: Screener -> Desk -> Watchlist -> Ledger -> Backtest."""
    monkeypatch.setattr(asyncio, "to_thread", inline_to_thread)
    asgi_app = _patch_inline_threads(monkeypatch, e2e_app)

    async def _exercise() -> None:
        transport = httpx.ASGITransport(app=asgi_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Watchlist + Chain + Snapshots + CSV download
            r_wl = await client.get("/api/watchlist")
            assert r_wl.status_code == 200
            assert "NVDA" in r_wl.json()["tickers"]

            r_chain = await client.get("/api/chain/NVDA")
            assert r_chain.status_code == 200
            chain_body = r_chain.json()
            assert chain_body["meta"]["underlying"] == "NVDA"
            assert len(chain_body["contracts"]) >= 5

            r_snaps = await client.get("/api/snapshots/NVDA")
            assert r_snaps.status_code == 200
            assert len(r_snaps.json()["snapshots"]) >= 1

            r_csv = await client.get("/api/csv/NVDA")
            assert r_csv.status_code == 200
            assert "snapshot_id" in r_csv.text

            # 2. Screener run -> Strategy Lab suggest & evaluate handoff
            r_screen = await client.post(
                "/api/screener/run",
                json={"dte_min": 30, "dte_max": 120, "mode": "best"},
            )
            assert r_screen.status_code == 200
            screen_body = r_screen.json()
            assert len(screen_body["rows"]) >= 1

            r_suggest = await client.post(
                "/api/strategy/suggest",
                json={"ticker": "NVDA", "strategy_kind": "BULL_PUT_SPREAD"},
            )
            assert r_suggest.status_code == 200
            eval_legs = [
                {
                    "side": leg["side"],
                    "right": leg["right"],
                    "expiry": leg["expiry"],
                    "strike": leg["strike"],
                    "qty": leg["qty"],
                }
                for leg in r_suggest.json()["evaluations"][0]["legs"]
            ]
            assert len(eval_legs) == 2

            r_eval = await client.post(
                "/api/strategy/evaluate",
                json={"ticker": "NVDA", "legs": eval_legs},
            )
            assert r_eval.status_code == 200
            eval_json = r_eval.json()
            assert "pricing" in eval_json and "risk" in eval_json

            # 3. Portfolio Trade Ledger offline report
            r_ledger = await client.get("/api/ledger")
            assert r_ledger.status_code == 200
            assert "report" in r_ledger.json()

            # 4. Backtest entries, Systematic run, Robustness audit & Paper trades
            r_entries = await client.get("/api/backtest/entries/NVDA")
            assert r_entries.status_code == 200
            assert len(r_entries.json()["entries"]) >= 1

            r_bt = await client.post(
                "/api/backtest/run",
                json={
                    "mode": "SYSTEMATIC",
                    "ticker": "NVDA",
                    "config": {
                        "strategy_kind": "BULL_PUT_SPREAD",
                        "entry_cadence": "EVERY_N_DAYS",
                        "entry_every_n_days": 1,
                        "max_open_trades": 3,
                    },
                },
            )
            assert r_bt.status_code == 200
            assert "simulation" in r_bt.json()

            r_rob = await client.post(
                "/api/backtest/robustness",
                json={
                    "ticker": "NVDA",
                    "sections": ["COHORTS"],
                    "config": {"strategy_kind": "BULL_PUT_SPREAD"},
                },
            )
            assert r_rob.status_code == 200
            assert len(r_rob.json()["result"]["verdicts"]) >= 1

            r_paper = await client.get("/api/backtest/paper-trades")
            assert r_paper.status_code == 200
            assert "trades" in r_paper.json()

    run_virtual_loop(_exercise())


def test_e2e_portfolio_advisor_offline_standing_and_html(
    e2e_app: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Offline Portfolio workspace journey: HTML + unseeded & seeded `/api/portfolio`."""
    monkeypatch.setattr(asyncio, "to_thread", inline_to_thread)
    asgi_app = _patch_inline_threads(monkeypatch, e2e_app)

    async def _exercise() -> None:
        transport = httpx.ASGITransport(app=asgi_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. HTML renders Portfolio Advisor + Trade Ledger workspace cards & controls
            r_html = await client.get("/")
            assert r_html.status_code == 200
            html = r_html.text

            for required_id in (
                "portfolio-advisor-card",
                "portfolio-kpi-strip",
                "portfolio-holdings-table",
                "portfolio-prompt-question",
                "btn-portfolio-copy-prompt",
                "portfolio-stream-toggle",
                "portfolio-subs-badge",
                "portfolio-live-badge",
                "portfolio-prompt-stale-badge",
                "setting-live-interval",
                "trade-ledger-card",
            ):
                assert f'id="{required_id}"' in html

            assert html.find('id="portfolio-advisor-card"') < html.find('id="trade-ledger-card"')

            m_interval = re.search(
                r'<select id="setting-live-interval"[^>]*>(.*?)</select>',
                html,
                re.S,
            )
            assert m_interval is not None
            interval_block = m_interval.group(1)
            assert re.findall(r'<option value="(\d+)"', interval_block) == [
                "1",
                "3",
                "5",
                "10",
                "60",
            ]
            assert '<option value="3" selected>' in interval_block

            # 2. Empty offline `/api/portfolio` succeeds without touching IBKR
            r_empty = await client.get("/api/portfolio")
            assert r_empty.status_code == 200
            empty_body = r_empty.json()
            assert empty_body["gateway_sync_enabled"] is False
            assert empty_body["report"]["position_count"] == 0
            assert empty_body["report"]["health"]["cushion_tier"] == "UNKNOWN"

            # 3. Seed isolated tmp_path `account_summary.json` + `open_positions.csv`
            ledger_dir = _seed_offline_portfolio_fixtures(e2e_app)
            assert (ledger_dir / "account_summary.json").is_file()
            assert (ledger_dir / "open_positions.csv").is_file()

            r_seeded = await client.get("/api/portfolio")
            assert r_seeded.status_code == 200
            assert "account_id" not in r_seeded.text
            assert "U1234567" not in r_seeded.text

            body = r_seeded.json()
            report = body["report"]
            assert body["gateway_sync_enabled"] is False
            assert report["position_count"] == 3
            assert report["underlying_count"] == 2
            assert report["account"]["net_liquidation"] == pytest.approx(150_000.0)
            assert report["health"]["cushion_tier"] == "HEALTHY"
            assert report["health"]["cushion_pct"] > 30.0
            assert report["health"]["itm_short_count"] == 1

            groups = {g["underlying"]: g for g in report["groups"]}
            assert set(groups) == {"AVGO", "NVDA"}

            # AVGO: OPEN_STK spot + ITM short covered call enriched via BSM_LOCAL
            avgo = groups["AVGO"]
            assert avgo["spot_price"] == pytest.approx(180.0)
            assert avgo["spot_source"] == "OPEN_STK"
            assert avgo["has_itm_short_option"] is True
            avgo_opt = next(leg for leg in avgo["legs"] if leg["asset_class"] == "OPT")
            assert avgo_opt["moneyness"] == "ITM"
            assert avgo_opt["itm_otm_pct"] > 0.0
            assert avgo_opt["intrinsic_value"] == pytest.approx(10.0)
            assert avgo_opt["extrinsic_value"] == pytest.approx(4.5)
            assert avgo_opt["greeks_source"] == "BSM_LOCAL"
            assert avgo_opt["iv"] is not None and avgo_opt["iv"] > 0.0
            assert avgo_opt["delta"] is not None and avgo_opt["delta"] > 0.0
            assert avgo_opt["gamma"] is not None
            assert avgo_opt["theta"] is not None and avgo_opt["theta"] < 0.0
            assert avgo_opt["vega"] is not None

            # NVDA: CACHED_CHAIN spot + OTM short call enriched from cached snapshot
            nvda = groups["NVDA"]
            assert nvda["has_cached_chain"] is True
            assert nvda["spot_source"] == "CACHED_CHAIN"
            nvda_opt = nvda["legs"][0]
            assert nvda_opt["moneyness"] == "OTM"
            assert nvda_opt["itm_otm_pct"] < 0.0
            assert nvda_opt["intrinsic_value"] == pytest.approx(0.0)
            assert nvda_opt["extrinsic_value"] == pytest.approx(2.20)
            assert nvda_opt["greeks_source"] == "CACHED_CHAIN"

            # 4. Companion Trade Ledger workspace endpoint remains consistent
            r_ledger = await client.get(
                "/api/ledger?view=open_mtm&window=ALL&include_stock_gain=true"
            )
            assert r_ledger.status_code == 200
            assert len(r_ledger.json()["report"]["open_positions"]) == 3

            # 5. Live Portfolio Stream bounds validation & idle stop
            r_bad_stream = await client.get("/api/portfolio/stream?interval_sec=999")
            assert r_bad_stream.status_code == 422
            bad_body = r_bad_stream.json()
            assert any("interval_sec" in err.get("loc", ()) for err in bad_body["detail"])

            r_stop = await client.post("/api/portfolio/stop")
            assert r_stop.status_code == 200
            assert r_stop.json()["stopped_subscriptions"] == 0

    run_virtual_loop(_exercise())


def test_e2e_optional_playwright_browser_render(e2e_app: Any) -> None:
    """Optional live Chromium rendering verification when playwright is installed."""
    playwright_sync = pytest.importorskip("playwright.sync_api")

    with _live_e2e_server(e2e_app) as base_url:
        page_errors: list[str] = []
        console_errors: list[str] = []
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
                )

                page.goto(f"{base_url}/", wait_until="networkidle")
                page.locator("#best-option-card").wait_for(state="visible")

                for tab in ("desk", "portfolio", "backtest"):
                    page.locator(f'#workspace-tabs [data-workspace-tab="{tab}"]').click()
                    assert page.locator("html").get_attribute("data-workspace-mode") == tab

                page.locator("#settings-gear-btn").click()
                page.locator("#settings-drawer").wait_for(state="visible")
                page.locator("#settings-close-btn").click()
                page.locator("#settings-drawer").wait_for(state="hidden")
            finally:
                browser.close()

        assert page_errors == [], f"Uncaught page errors: {page_errors}"
        assert console_errors == [], f"Console errors: {console_errors}"


def test_e2e_optional_playwright_portfolio_advisor(e2e_app: Any) -> None:
    """Optional Playwright journey for Portfolio Advisor in print & terminal themes."""
    playwright_sync = pytest.importorskip("playwright.sync_api")
    _seed_offline_portfolio_fixtures(e2e_app)

    with _live_e2e_server(e2e_app) as base_url:
        page_errors: list[str] = []
        console_errors: list[str] = []
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
                )

                page.goto(f"{base_url}/", wait_until="networkidle")
                page.locator('#workspace-tabs [data-workspace-tab="portfolio"]').click()
                assert page.locator("html").get_attribute("data-workspace-mode") == "portfolio"

                page.locator("#portfolio-advisor-card").wait_for(state="visible")
                page.locator("#trade-ledger-card").wait_for(state="visible")
                page.locator('#portfolio-holdings-body [data-portfolio-group-row="AVGO"]').wait_for(
                    state="visible"
                )
                assert page.locator("#portfolio-stream-toggle").is_disabled()

                def _assert_no_overflow() -> None:
                    overflow = page.evaluate(
                        """() => {
                            const doc = document.documentElement;
                            const card = document.getElementById("portfolio-advisor-card");
                            return {
                                docOverflow: doc.scrollWidth > doc.clientWidth,
                                cardOverflow: card ? card.scrollWidth > card.clientWidth : true,
                            };
                        }"""
                    )
                    assert overflow == {"docOverflow": False, "cardOverflow": False}

                assert page.locator("html").get_attribute("data-theme") == "print"
                _assert_no_overflow()

                chip = page.locator('[data-portfolio-scenario="covered_call_close"]')
                chip.click()
                assert chip.get_attribute("aria-pressed") == "true"
                assert len(page.locator("#portfolio-prompt-question").input_value().strip()) > 0

                page.locator('[data-portfolio-ask-underlying="AVGO"]').first.click()
                assert page.locator("#portfolio-prompt-focus-pill").text_content() == "AVGO Focus"
                assert (
                    page.evaluate("() => document.activeElement && document.activeElement.id")
                    == "portfolio-prompt-question"
                )

                page.locator("#portfolio-prompt-preview-wrap summary").click()
                preview = page.locator("#portfolio-prompt-preview")
                preview.wait_for(state="visible")
                prompt_text = preview.input_value()
                assert "=== SECTION 1: ACCOUNT STANDING & MARGIN HEALTH ===" in prompt_text
                assert "=== SECTION 3: OPEN POSITIONS GROUPED BY UNDERLYING ===" in prompt_text
                assert "[FOCUSED] AVGO" in prompt_text
                assert "NVDA" in prompt_text

                page.locator("#settings-gear-btn").click()
                page.locator("#settings-drawer").wait_for(state="visible")
                page.locator("#setting-theme-terminal").click()
                page.locator("#settings-close-btn").click()
                page.locator("#settings-drawer").wait_for(state="hidden")

                assert page.locator("html").get_attribute("data-theme") == "terminal"
                _assert_no_overflow()
                assert "[FOCUSED] AVGO" in preview.input_value()

                page.locator("#settings-gear-btn").click()
                page.locator("#settings-drawer").wait_for(state="visible")
                page.locator("#setting-theme-print").click()
                page.locator("#setting-live-interval").select_option("10")
                stored_10 = json.loads(
                    page.evaluate("() => localStorage.getItem('ibkr_ui_settings_v1') || '{}'")
                )
                assert stored_10.get("liveStreamIntervalSec") == 10
                page.locator("#settings-close-btn").click()
                page.locator("#settings-drawer").wait_for(state="hidden")
                assert page.locator("html").get_attribute("data-theme") == "print"

                page.reload(wait_until="networkidle")
                page.locator("#settings-gear-btn").click()
                page.locator("#settings-drawer").wait_for(state="visible")
                assert page.locator("#setting-live-interval").input_value() == "10"
                stored_after_reload = json.loads(
                    page.evaluate("() => localStorage.getItem('ibkr_ui_settings_v1') || '{}'")
                )
                assert stored_after_reload.get("liveStreamIntervalSec") == 10
                page.locator("#setting-live-interval").select_option("3")
                stored_reset = json.loads(
                    page.evaluate("() => localStorage.getItem('ibkr_ui_settings_v1') || '{}'")
                )
                assert stored_reset.get("liveStreamIntervalSec") == 3
                page.locator("#settings-close-btn").click()
                page.locator("#settings-drawer").wait_for(state="hidden")
            finally:
                browser.close()

        assert page_errors == [], f"Uncaught page errors: {page_errors}"
        assert console_errors == [], f"Console errors: {console_errors}"
