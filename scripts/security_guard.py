"""Static read-only / anti-pattern guard for `src/` (run by `make security-guard`).

Enforces AGENTS.md §6 statically via Python AST inspection (Layer 3 of
docs/SECURITY_AND_SAFETY.md). `src/core/security.py` is exempt because it names
the blocked methods in order to trap them.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXEMPT: frozenset[str] = frozenset({"src/core/security.py"})

# Strict scoped allow-list: ONLY `src/broker/ledger_sync.py` may reference read-only async
# execution/position/account-summary/PnL queries; sync variants and all other APIs stay blocked.
SCOPED_ALLOWLIST: dict[str, frozenset[str]] = {
    "src/broker/ledger_sync.py": frozenset(
        {"reqExecutionsAsync", "reqPositionsAsync", "accountSummaryAsync", "reqPnL", "cancelPnL"}
    ),
}

BLOCKED_ORDER_ATTRS: frozenset[str] = frozenset(
    {
        "placeOrder",
        "cancelOrder",
        "reqGlobalCancel",
        "exerciseOptions",
        "whatIfOrder",
        "whatIfOrderAsync",
    }
)
ACCOUNT_POSITION_EXACT: frozenset[str] = frozenset(
    {"managedAccounts", "accountSummary", "accountSummaryAsync", "accountValues"}
)
ACCOUNT_POSITION_PREFIXES: tuple[str, ...] = (
    "reqAccountSummary",
    "reqAccountUpdates",
    "reqPositions",
    "reqPnL",
    "reqExecutions",
    "reqOpenOrders",
    "reqAllOpenOrders",
)


def _classify_attr(name: str, allowed: frozenset[str]) -> str | None:
    if name in allowed:
        return None
    if name in BLOCKED_ORDER_ATTRS:
        return "order/mutation API"
    if name in ACCOUNT_POSITION_EXACT or name.startswith(ACCOUNT_POSITION_PREFIXES):
        return "account/position query"
    return None


def _is_pandas_module(name: str | None) -> bool:
    return bool(name and (name == "pandas" or name.startswith("pandas.")))


class _SecurityASTVisitor(ast.NodeVisitor):
    """Collect read-only, blocking-sleep, and pandas violations from a parsed module."""

    def __init__(self, rel: str, source_lines: list[str], allowed: frozenset[str]) -> None:
        self._rel = rel
        self._lines = source_lines
        self._allowed = allowed
        self._time_aliases: set[str] = {"time"}
        self._sleep_aliases: set[str] = set()
        self._importlib_aliases: set[str] = {"importlib"}
        self._import_module_aliases: set[str] = set()
        self.hits: list[tuple[int, int, str]] = []

    def _record(self, node: ast.AST, label: str) -> None:
        lineno = getattr(node, "lineno", 1)
        col = getattr(node, "col_offset", 0)
        line_text = self._lines[lineno - 1].strip() if 1 <= lineno <= len(self._lines) else ""
        self.hits.append((lineno, col, f"{self._rel}:{lineno}: [{label}] {line_text}"))

    def visit_Import(self, node: ast.Import) -> None:
        pandas_flagged = False
        for alias in node.names:
            if alias.name == "time":
                self._time_aliases.add(alias.asname or alias.name)
            elif alias.name == "importlib":
                self._importlib_aliases.add(alias.asname or alias.name)
            elif _is_pandas_module(alias.name) and not pandas_flagged:
                self._record(node, "pandas import (use polars)")
                pandas_flagged = True
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level == 0:
            if _is_pandas_module(node.module):
                self._record(node, "pandas import (use polars)")
            elif node.module == "time":
                for alias in node.names:
                    if alias.name == "sleep":
                        self._sleep_aliases.add(alias.asname or alias.name)
            elif node.module == "importlib":
                for alias in node.names:
                    if alias.name == "import_module":
                        self._import_module_aliases.add(alias.asname or alias.name)
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        label = _classify_attr(node.attr, self._allowed)
        if label is not None:
            self._record(node, label)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        # time.sleep(...) / sleep(...)
        if (isinstance(func, ast.Name) and func.id in self._sleep_aliases) or (
            isinstance(func, ast.Attribute)
            and func.attr == "sleep"
            and isinstance(func.value, ast.Name)
            and func.value.id in self._time_aliases
        ):
            self._record(node, "blocking sleep (use asyncio.sleep)")

        # getattr(obj, "<blocked_name>")
        if isinstance(func, ast.Name) and func.id == "getattr" and len(node.args) >= 2:
            attr_arg = node.args[1]
            if isinstance(attr_arg, ast.Constant) and isinstance(attr_arg.value, str):
                label = _classify_attr(attr_arg.value, self._allowed)
                if label is not None:
                    self._record(node, label)

        # importlib.import_module("pandas" | "pandas.*")
        is_import_module = (
            isinstance(func, ast.Name) and func.id in self._import_module_aliases
        ) or (
            isinstance(func, ast.Attribute)
            and func.attr == "import_module"
            and isinstance(func.value, ast.Name)
            and func.value.id in self._importlib_aliases
        )
        if is_import_module:
            mod_arg: ast.expr | None = node.args[0] if node.args else None
            if mod_arg is None:
                for kw in node.keywords:
                    if kw.arg == "name":
                        mod_arg = kw.value
                        break
            if (
                isinstance(mod_arg, ast.Constant)
                and isinstance(mod_arg.value, str)
                and _is_pandas_module(mod_arg.value)
            ):
                self._record(node, "pandas import (use polars)")

        self.generic_visit(node)


def scan(src_dir: Path = ROOT / "src", *, root: Path = ROOT) -> list[str]:
    hits: list[str] = []
    for path in sorted(src_dir.rglob("*.py")):
        rel = path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)
        if rel in EXEMPT:
            continue
        source = path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(source, filename=rel)
        except SyntaxError as exc:
            lineno = exc.lineno or 1
            hits.append(f"{rel}:{lineno}: [syntax error] {exc.msg}")
            continue
        visitor = _SecurityASTVisitor(
            rel,
            source.splitlines(),
            SCOPED_ALLOWLIST.get(rel, frozenset()),
        )
        visitor.visit(tree)
        hits.extend(msg for _, _, msg in sorted(visitor.hits))
    return hits


def main() -> int:
    hits = scan()
    if hits:
        print("SECURITY VIOLATION:\n" + "\n".join(hits), file=sys.stderr)
        return 1
    print("Read-Only Security Guard: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
