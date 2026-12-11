"""Minimal `ib_async` building blocks shared by broker/web tests."""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Any

from src.broker.flex import FlexWebServiceClient
from tests.support.aio import noop_sleep


class FakeEvent:
    """Minimal `eventkit.Event` stand-in supporting `+=` subscription and `emit`."""

    def __init__(self) -> None:
        self._handlers: list[Any] = []

    def __iadd__(self, handler: Any) -> FakeEvent:
        self._handlers.append(handler)
        return self

    def emit(self, *args: Any) -> None:
        for handler in list(self._handlers):
            handler(*args)


class FakeChainIB:
    """Controllable mock for `ib_async.IB`."""

    def __init__(self, *, connect_ok: bool = True, connect_exc: Exception | None = None) -> None:
        self._connected = False
        self._connect_ok = connect_ok
        self._connect_exc = connect_exc
        self.errorEvent = FakeEvent()
        self.wrapper = SimpleNamespace(clientId=0)
        self.market_data_types: list[int] = []
        self.subscribed: list[tuple[Any, str, bool, bool]] = []
        self.cancelled: list[Any] = []
        self.qualify_handler: Any = None
        self.contract_details_handler: Any = None
        self.chains_result: list[Any] = []
        self.ticker_factory: Any = None

        async def _connect_async(host: str, port: int, client_id: int, timeout_sec: float) -> None:
            if self._connect_exc is not None:
                raise self._connect_exc
            self._connected = self._connect_ok

        self.client = SimpleNamespace(connectAsync=_connect_async)

    def isConnected(self) -> bool:  # noqa: N802
        return self._connected

    def disconnect(self) -> None:
        self._connected = False

    def reqMarketDataType(self, data_type: int) -> None:  # noqa: N802
        self.market_data_types.append(data_type)

    async def qualifyContractsAsync(self, *contracts: Any) -> list[Any]:  # noqa: N802
        if self.qualify_handler is not None:
            res: list[Any] = self.qualify_handler(*contracts)
            return res
        out: list[Any] = []
        for idx, c in enumerate(contracts, start=1):
            c.conId = getattr(c, "conId", 0) or (10_000 + idx)
            out.append(c)
        return out

    async def reqSecDefOptParamsAsync(  # noqa: N802
        self, symbol: str, fut_fop_exchange: str, sec_type: str, con_id: int
    ) -> list[Any]:
        return self.chains_result

    async def reqContractDetailsAsync(self, contract: Any) -> list[Any]:  # noqa: N802
        if self.contract_details_handler is None:
            return []
        res = self.contract_details_handler(contract)
        if inspect.isawaitable(res):
            out: list[Any] = await res
            return out
        return list(res)

    def reqMktData(  # noqa: N802
        self,
        contract: Any,
        genericTickList: str = "",  # noqa: N803
        snapshot: bool = False,
        regulatorySnapshot: bool = False,  # noqa: N803
    ) -> Any:
        self.subscribed.append((contract, genericTickList, snapshot, regulatorySnapshot))
        if self.ticker_factory is not None:
            return self.ticker_factory(contract, genericTickList)
        return SimpleNamespace(
            contract=contract,
            bid=4.8,
            ask=5.2,
            last=5.0,
            close=4.9,
            volume=150,
            callOpenInterest=500,
            putOpenInterest=400,
            modelGreeks=None,
        )

    def cancelMktData(self, contract: Any) -> None:  # noqa: N802
        self.cancelled.append(contract)


class FakeLedgerIB:
    """Controllable async IB mock covering Gateway ledger fills, positions, and live MTM marks."""

    def __init__(self, *, offline: bool = False) -> None:
        self._connected = False
        self.offline = offline
        self.errorEvent = FakeEvent()
        self.wrapper = SimpleNamespace(clientId=0)
        self.market_data_types: list[int] = []
        self.exec_filters: list[Any] = []
        self.positions_calls = 0
        self.account_summary_calls = 0
        self.fills_opt: list[Any] = []
        self.fills_stk: list[Any] = []
        self.fills_other: list[Any] = []
        self.positions_result: list[Any] = []
        self.account_summary_result: list[Any] = []
        self.quote_by_conid: dict[int, tuple[float, float, float, float]] = {}
        self.subscribed: list[tuple[Any, str, bool, bool]] = []
        self.cancelled: list[Any] = []
        self.ticker_factory: Any = None

        async def _connect_async(host: str, port: int, client_id: int, timeout_sec: float) -> None:
            if self.offline:
                raise ConnectionRefusedError("Gateway port 4001 offline")
            self._connected = True

        self.client = SimpleNamespace(connectAsync=_connect_async)

    def isConnected(self) -> bool:  # noqa: N802
        return self._connected

    def disconnect(self) -> None:
        self._connected = False

    def reqMarketDataType(self, data_type: int) -> None:  # noqa: N802
        self.market_data_types.append(data_type)

    async def reqExecutionsAsync(self, execFilter: Any = None) -> list[Any]:  # noqa: N802, N803
        self.exec_filters.append(execFilter)
        sec_type = getattr(execFilter, "secType", "") if execFilter is not None else ""
        if sec_type == "OPT":
            return [*self.fills_opt, *self.fills_other]
        if sec_type == "STK":
            return list(self.fills_stk)
        return [*self.fills_opt, *self.fills_stk, *self.fills_other]

    async def reqPositionsAsync(self) -> list[Any]:  # noqa: N802
        self.positions_calls += 1
        return list(self.positions_result)

    async def accountSummaryAsync(self, account: str = "") -> list[Any]:  # noqa: N802
        self.account_summary_calls += 1
        return list(self.account_summary_result)

    def reqMktData(  # noqa: N802
        self,
        contract: Any,
        genericTickList: str = "",  # noqa: N803
        snapshot: bool = False,
        regulatorySnapshot: bool = False,  # noqa: N803
    ) -> Any:
        self.subscribed.append((contract, genericTickList, snapshot, regulatorySnapshot))
        if self.ticker_factory is not None:
            return self.ticker_factory(contract, self.market_data_types)
        conid = int(getattr(contract, "conId", 0) or 0)
        bid, ask, last, close = self.quote_by_conid.get(conid, (4.8, 5.0, 4.9, 4.85))
        return SimpleNamespace(
            contract=contract,
            bid=bid,
            ask=ask,
            last=last,
            close=close,
            marketDataType=self.market_data_types[-1] if self.market_data_types else 3,
        )

    def cancelMktData(self, contract: Any) -> None:  # noqa: N802
        self.cancelled.append(contract)


def make_flex_client(
    payload_by_query: dict[str, bytes] | None = None,
    *,
    fail_with: Exception | None = None,
    token: str = "secret-flex-tok-999",
) -> tuple[FlexWebServiceClient, list[str]]:
    """Build an offline Flex Web Service client backed by in-memory query payloads."""
    requested_queries: list[str] = []
    ref_to_query: dict[str, str] = {}
    payloads = payload_by_query or {}

    async def fake_http_fetch(url: str) -> bytes:
        if fail_with is not None:
            raise fail_with
        if "SendRequest" in url:
            qid = ""
            for part in url.split("?", 1)[-1].split("&"):
                if part.startswith("q="):
                    qid = part.split("=", 1)[1]
            requested_queries.append(qid)
            ref = f"REF-{qid}"
            ref_to_query[ref] = qid
            return (
                b"<FlexStatementResponse timestamp='20261112'>"
                b"<Status>Success</Status>"
                + f"<ReferenceCode>{ref}</ReferenceCode>".encode("ascii")
                + b"<Url>https://ndcdyn.interactivebrokers.com/GetStatement</Url>"
                b"</FlexStatementResponse>"
            )
        for ref, qid in ref_to_query.items():
            if f"q={ref}" in url:
                return payloads[qid]
        return b""

    client = FlexWebServiceClient(token=token, http_fetch=fake_http_fetch, sleep=noop_sleep)
    return client, requested_queries
