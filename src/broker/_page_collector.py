"""Bounded page market-data collection, paced cancellation, fallback, and Error 200 healing."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from src.broker._conid_cache import OptionConidCache
from src.broker._fetcher_models import (
    DELAYED_GENERIC_TICKS,
    EMPTY_QUOTE_FALLBACK_THRESHOLD,
    LIVE_OPRA_GENERIC_TICKS,
    PACING_COOLDOWN_SEC,
    PAGE_PACING_CHUNK_SIZE,
    PAGE_PACING_PAUSE_SEC,
    empty_real_quote_ratio,
    has_real_quote,
)
from src.broker.client import IBKRBrokerClient, SleepFn, market_data_type_label, poll_until
from src.broker.parser import has_live_opra_data
from src.core.config import Settings
from src.core.exceptions import PacingViolationError

logger = logging.getLogger(__name__)


async def cancel_paced(
    ib: Any,
    subscribed: Sequence[Any],
    *,
    sleep: SleepFn = asyncio.sleep,
) -> None:
    """Cancel every subscription in paced bursts; never skips a cancel.

    If a pause is interrupted, the remaining cancels are sent without pauses. A
    `CancelledError` (or other `BaseException`) is re-raised after all cancels are sent.
    """
    pacing = True
    deferred: BaseException | None = None
    for idx, contract in enumerate(subscribed):
        if pacing and idx % PAGE_PACING_CHUNK_SIZE == 0:
            try:
                await sleep(PAGE_PACING_PAUSE_SEC)
            except Exception:
                pacing = False
            except BaseException as exc:  # e.g. asyncio.CancelledError
                pacing = False
                deferred = exc
        try:
            ib.cancelMktData(contract)
        except Exception:  # pragma: no cover - defensive
            logger.exception("cancelMktData failed for %s", contract)
    if deferred is not None:
        raise deferred


async def collect_page_once(
    client: IBKRBrokerClient,
    settings: Settings,
    page_contracts: Sequence[Any],
    *,
    generic_tick_list: str,
    ready_predicate: Callable[[Any], bool],
    sleep: SleepFn = asyncio.sleep,
) -> list[Any]:
    """Subscribe a single page, poll until `ready_predicate` or timeout, and always cancel."""
    max_per_page = settings.options_chain.max_contracts_per_page
    if len(page_contracts) > max_per_page:
        raise PacingViolationError(
            f"Page size {len(page_contracts)} exceeds max_contracts_per_page ({max_per_page})"
        )
    oc = settings.options_chain
    ib = client.ib
    stage = f"market-data collection ({len(page_contracts)} contracts)"
    since = client.link_checkpoint()
    subscribed: list[Any] = []
    tickers: list[Any] = []
    try:
        for idx, contract in enumerate(page_contracts):
            if idx % PAGE_PACING_CHUNK_SIZE == 0:
                await sleep(PAGE_PACING_PAUSE_SEC)
                # Upstream lost: open no further lines (the finally still cancels all).
                client.ensure_link_alive(stage=stage, since=since)
            ticker = ib.reqMktData(
                contract,
                genericTickList=generic_tick_list,
                snapshot=False,
                regulatorySnapshot=False,
            )
            subscribed.append(contract)
            tickers.append(ticker)

        # The poll window starts only after the last request of the page was sent. An
        # upstream-loss notice ends the (bounded) wait at once and fails the page below.
        await poll_until(
            lambda: client.link_lost_since(since) or all(ready_predicate(t) for t in tickers),
            oc.page_collect_timeout_sec,
            oc.page_poll_interval_sec,
            sleep,
        )
        client.ensure_still_connected(stage=stage)
        client.ensure_link_alive(stage=stage, since=since)
        return tickers
    except Exception as exc:
        client.handle_stage_error(exc, stage=stage)
        raise
    finally:
        await cancel_paced(ib, subscribed, sleep=sleep)


async def collect_page_with_fallback(
    client: IBKRBrokerClient,
    settings: Settings,
    page_contracts: Sequence[Any],
    *,
    generic_tick_list: str,
    initial_ready: Callable[[Any], bool],
    notices: list[str],
    active_cooldown_sec: float,
    on_cooldown_escalated: Callable[[float], None] | None = None,
    sleep: SleepFn = asyncio.sleep,
    allow_fallback: bool = True,
    check_live_downgrade: bool = False,
    stop_on_contract_not_found: bool = False,
) -> list[Any]:
    """Collect one page with pacing retry, live->delayed downgrade, and empty-quote fallback."""
    tickers = await collect_page_once(
        client,
        settings,
        page_contracts,
        generic_tick_list=generic_tick_list,
        ready_predicate=initial_ready,
        sleep=sleep,
    )

    if check_live_downgrade and client.live_subscription_missing:
        sub_notice = client.consume_subscription_fallback_notice()
        if sub_notice and sub_notice not in notices:
            notices.append(sub_notice)
        return await fetch_page_delayed(
            client,
            settings,
            page_contracts,
            notices=notices,
            active_cooldown_sec=active_cooldown_sec,
            on_cooldown_escalated=on_cooldown_escalated,
            sleep=sleep,
            allow_fallback=allow_fallback,
            stop_on_contract_not_found=stop_on_contract_not_found,
        )

    if stop_on_contract_not_found and client.contract_not_found_count > 0:
        return tickers

    if client.consume_pacing_warning():
        cooldown = max(active_cooldown_sec, PACING_COOLDOWN_SEC)
        if on_cooldown_escalated is not None:
            on_cooldown_escalated(cooldown)
        await sleep(cooldown)
        tickers = await collect_page_once(
            client,
            settings,
            page_contracts,
            generic_tick_list=generic_tick_list,
            ready_predicate=initial_ready,
            sleep=sleep,
        )
        if stop_on_contract_not_found and client.contract_not_found_count > 0:
            return tickers

    if (
        allow_fallback
        and client.can_fallback()
        and empty_real_quote_ratio(tickers) > EMPTY_QUOTE_FALLBACK_THRESHOLD
    ):
        prev_type = client.current_type
        new_type = client.switch_to_fallback_data_type()
        notice = (
            f"Over 80% of Type {prev_type} ({market_data_type_label(prev_type)}) contracts "
            f"had no bid/ask; switched to MarketDataType({new_type}) "
            f"{market_data_type_label(new_type)}"
        )
        notices.append(notice)
        logger.info(notice)
        tickers = await collect_page_once(
            client,
            settings,
            page_contracts,
            generic_tick_list=generic_tick_list,
            ready_predicate=has_real_quote,
            sleep=sleep,
        )

    client.observe_tickers_market_data_type(tickers)
    return tickers


async def fetch_page_delayed(
    client: IBKRBrokerClient,
    settings: Settings,
    page_contracts: Sequence[Any],
    *,
    notices: list[str],
    active_cooldown_sec: float,
    on_cooldown_escalated: Callable[[float], None] | None = None,
    sleep: SleepFn = asyncio.sleep,
    allow_fallback: bool = True,
    stop_on_contract_not_found: bool = False,
) -> list[Any]:
    """Collect one page (`<= 80` contracts) under Delayed market data cascade (`3 -> 4`)."""
    return await collect_page_with_fallback(
        client,
        settings,
        page_contracts,
        generic_tick_list=DELAYED_GENERIC_TICKS,
        initial_ready=has_real_quote,
        notices=notices,
        active_cooldown_sec=active_cooldown_sec,
        on_cooldown_escalated=on_cooldown_escalated,
        sleep=sleep,
        allow_fallback=allow_fallback,
        check_live_downgrade=False,
        stop_on_contract_not_found=stop_on_contract_not_found,
    )


async def fetch_page_live_opra(
    client: IBKRBrokerClient,
    settings: Settings,
    page_contracts: Sequence[Any],
    *,
    notices: list[str],
    active_cooldown_sec: float,
    on_cooldown_escalated: Callable[[float], None] | None = None,
    sleep: SleepFn = asyncio.sleep,
    allow_fallback: bool = True,
    stop_on_contract_not_found: bool = False,
) -> list[Any]:
    """Collect one page (`<= 80` contracts) in Live mode (`1 -> 2` or `10089/354 -> 3`)."""
    return await collect_page_with_fallback(
        client,
        settings,
        page_contracts,
        generic_tick_list=LIVE_OPRA_GENERIC_TICKS,
        initial_ready=has_live_opra_data,
        notices=notices,
        active_cooldown_sec=active_cooldown_sec,
        on_cooldown_escalated=on_cooldown_escalated,
        sleep=sleep,
        allow_fallback=allow_fallback,
        check_live_downgrade=True,
        stop_on_contract_not_found=stop_on_contract_not_found,
    )


async def heal_stale_precached_pages(
    tail_pages: Sequence[Sequence[Any]],
    *,
    conid_cache: OptionConidCache,
    notices: list[str],
    qualify_contracts: Callable[[Sequence[Any]], Awaitable[list[Any]]],
    partition_pages: Callable[[Sequence[Any]], list[list[Any]]],
) -> list[list[Any]]:
    """Clear stale cached `conId`s after Error 200 and re-qualify unverified contracts."""
    remaining = [c for page in tail_pages for c in page]
    symbols = sorted(
        {
            str(getattr(c, "symbol", "") or "").upper()
            for c in remaining
            if id(c) in conid_cache.precached_contract_ids and getattr(c, "symbol", None)
        }
    )
    for sym in symbols:
        conid_cache.invalidate_symbol(sym)
    for c in remaining:
        if id(c) in conid_cache.precached_contract_ids:
            c.conId = 0
            conid_cache.precached_contract_ids.discard(id(c))

    label = ", ".join(symbols) if symbols else "option chain"
    notice = (
        f"Cached option conId(s) for {label} returned IBKR Error 200; "
        "cleared cached conIds and re-qualifying contracts."
    )
    notices.append(notice)
    logger.warning(notice)

    clean_remaining = await qualify_contracts(remaining)
    for c in clean_remaining:
        conid_cache.store(c)
    return partition_pages(clean_remaining)
