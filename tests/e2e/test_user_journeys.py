"""End-to-end user journey tests across Screener, Ticker Desk, Portfolio, Backtest & Settings."""

from __future__ import annotations

import asyncio
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from typing import Any

import httpx
import pytest
import uvicorn

from tests.support.aio import run_virtual_loop
from tests.support.factories import inline_to_thread
from tests.support.factories import patch_inline_threads as _patch_inline_threads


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
            assert "?v=20261202d" in html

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


def test_e2e_optional_playwright_browser_render(e2e_app: Any) -> None:
    """Optional live Chromium rendering verification when playwright is installed."""
    playwright_sync = pytest.importorskip("playwright.sync_api")

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])

    config = uvicorn.Config(e2e_app, host="127.0.0.1", port=port, log_level="warning")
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
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
