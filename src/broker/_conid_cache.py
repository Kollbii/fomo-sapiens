"""Session and disk-seeded `conId` cache for `PagedOptionChainFetcher`."""

from __future__ import annotations

import logging
from typing import Any

from ib_async import Option

from src.broker._fetcher_models import ConIdCacheKey, KnownConidsLoader

logger = logging.getLogger(__name__)


class OptionConidCache:
    """In-memory session `conId` cache with lazy disk seeding and Error 200 invalidation."""

    def __init__(self, known_conids_loader: KnownConidsLoader | None = None) -> None:
        self._known_conids_loader = known_conids_loader
        self._conid_cache: dict[ConIdCacheKey, int] = {}
        self._seeded_symbols: set[str] = set()
        self._stale_seed_symbols: set[str] = set()
        self.precached_contract_ids: set[int] = set()

    def _ensure_symbol_seeded(self, symbol: str) -> None:
        """Lazy-seed standard option conIds once per symbol from `known_conids_loader`."""
        sym = symbol.upper()
        if (
            self._known_conids_loader is None
            or sym in self._seeded_symbols
            or sym in self._stale_seed_symbols
        ):
            return
        self._seeded_symbols.add(sym)
        try:
            loaded = self._known_conids_loader(sym)
        except Exception:
            logger.warning("known_conids_loader failed for %s; ignoring seed", sym, exc_info=True)
            return
        seeded = 0
        for (raw_exp, raw_strike, raw_right), raw_conid in loaded.items():
            exp = str(raw_exp or "").strip().replace("-", "")[:8]
            right_u = str(raw_right or "").strip().upper()
            try:
                strike_k = round(float(raw_strike), 6)
                conid = int(raw_conid)
            except (TypeError, ValueError):
                continue
            if (
                len(exp) == 8
                and exp.isdigit()
                and strike_k > 0.0
                and right_u in ("C", "P")
                and conid > 0
            ):
                key: ConIdCacheKey = (sym, sym, "100", exp, strike_k, right_u)
                if key not in self._conid_cache:
                    self._conid_cache[key] = conid
                    seeded += 1
        if seeded > 0:
            logger.debug("seeded %d known option conId(s) for %s", seeded, sym)

    def lookup(
        self,
        symbol: str,
        trading_class: str,
        multiplier: str,
        ib_expiry: str,
        strike: float,
        right: str,
    ) -> int | None:
        """Look up a known `conId`, seeding from disk only for standard OPT chains."""
        sym = symbol.upper()
        mult = str(multiplier or "100")
        tc = str(trading_class or "")
        exp = str(ib_expiry or "").strip()[:8]
        strike_k = round(float(strike), 6)
        right_u = str(right or "").upper()
        is_standard = mult == "100" and (not tc or tc == sym)
        if is_standard:
            self._ensure_symbol_seeded(sym)
        conid = self._conid_cache.get((sym, tc, mult, exp, strike_k, right_u))
        if conid is None and is_standard:
            alt_tc = sym if not tc else ""
            conid = self._conid_cache.get((sym, alt_tc, "100", exp, strike_k, right_u))
        return conid if conid is not None and conid > 0 else None

    def store(self, contract: Any) -> None:
        """Record a qualified option contract's `conId` in the in-memory session cache."""
        conid = int(getattr(contract, "conId", 0) or 0)
        if conid <= 0:
            return
        if str(getattr(contract, "secType", "OPT") or "OPT").upper() != "OPT":
            return
        sym = str(getattr(contract, "symbol", "") or "").upper()
        tc = str(getattr(contract, "tradingClass", "") or "")
        mult = str(getattr(contract, "multiplier", "100") or "100")
        exp = str(getattr(contract, "lastTradeDateOrContractMonth", "") or "").strip()[:8]
        right_u = str(getattr(contract, "right", "") or "").upper()
        raw_strike = getattr(contract, "strike", 0.0) or 0.0
        try:
            strike_k = round(float(raw_strike), 6)
        except (TypeError, ValueError):
            return
        if (
            not sym
            or len(exp) != 8
            or not exp.isdigit()
            or strike_k <= 0.0
            or right_u not in ("C", "P")
        ):
            return
        self._conid_cache[(sym, tc, mult, exp, strike_k, right_u)] = conid

    def invalidate_symbol(self, symbol: str) -> None:
        """Drop all cached `conId`s for `symbol` and mark its disk seed stale for the session."""
        sym = symbol.upper()
        self._stale_seed_symbols.add(sym)
        self._seeded_symbols.add(sym)
        for key in [k for k in self._conid_cache if k[0] == sym]:
            del self._conid_cache[key]

    def build_option_candidate(
        self,
        *,
        symbol: str,
        trading_class: str,
        multiplier: str,
        exchange: str,
        ib_expiry: str,
        strike: float,
        right: str,
    ) -> Option:
        """Construct an `Option` contract populated with any cached `conId`."""
        cached_conid = self.lookup(symbol, trading_class, multiplier, ib_expiry, strike, right)
        opt = Option(
            conId=cached_conid or 0,
            symbol=symbol,
            lastTradeDateOrContractMonth=ib_expiry,
            strike=strike,
            right=right,
            exchange=exchange,
            multiplier=multiplier,
            currency="USD",
            tradingClass=trading_class,
        )
        if cached_conid is not None:
            self.precached_contract_ids.add(id(opt))
        return opt
