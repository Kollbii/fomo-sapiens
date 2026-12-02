"""Enforce the layer dependency rules of docs/CODING_STANDARDS.md §1 via AST import scanning.

core <- storage <- broker
core, storage(schema) <- analytics
services -> {core, storage, broker, analytics}
web -> {core, services}
main.py (composition root) -> anything
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src"

ALLOWED: dict[str, frozenset[str]] = {
    "core": frozenset({"core"}),
    "storage": frozenset({"core", "storage"}),
    "broker": frozenset({"core", "storage", "broker"}),
    "analytics": frozenset({"core", "storage", "analytics"}),
    "services": frozenset({"core", "storage", "broker", "analytics", "services"}),
    "web": frozenset({"core", "services", "web"}),
}
THIRD_PARTY_BANS: dict[str, frozenset[str]] = {
    "core": frozenset({"ib_async", "fastapi", "polars"}),
    "storage": frozenset({"ib_async", "fastapi"}),
    "broker": frozenset({"fastapi"}),
    "analytics": frozenset({"ib_async", "fastapi"}),
    "services": frozenset({"fastapi", "starlette"}),
}


def _imports(path: Path, *, src_root: Path = SRC) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    pkg_parts = path.relative_to(src_root.parent).parts[:-1]
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                names.add(node.module)
            elif node.level > 0:
                trim = node.level - 1
                if trim >= len(pkg_parts):
                    continue
                base = pkg_parts[: len(pkg_parts) - trim]
                if node.module:
                    names.add(".".join((*base, *node.module.split("."))))
                else:
                    names.add(".".join(base))
                    for alias in node.names:
                        names.add(".".join((*base, alias.name)))
    return names


def _layer_files() -> list[tuple[str, Path]]:
    return [(layer, p) for layer in ALLOWED for p in sorted((SRC / layer).rglob("*.py"))]


def _layer_violations(layer: str, path: Path, *, src_root: Path = SRC) -> list[str]:
    violations: list[str] = []
    for name in _imports(path, src_root=src_root):
        parts = name.split(".")
        if parts[0] == "src" and len(parts) > 1 and parts[1] not in ALLOWED[layer]:
            violations.append(name)
        if parts[0] in THIRD_PARTY_BANS.get(layer, frozenset()):
            violations.append(name)
    return violations


@pytest.mark.parametrize(
    ("layer", "path"), _layer_files(), ids=lambda v: v if isinstance(v, str) else v.name
)
def test_layer_imports_respect_dependency_rules(layer: str, path: Path) -> None:
    violations = _layer_violations(layer, path)
    assert violations == [], f"{path.relative_to(SRC)} ({layer}) imports {sorted(violations)}"


def test_relative_cross_layer_import_is_flagged(tmp_path: Path) -> None:
    src_root = tmp_path / "src"
    svc_sub = src_root / "services" / "sub"
    svc_sub.mkdir(parents=True)

    direct = src_root / "services" / "bad.py"
    direct.write_text("from ..web import errors\n", encoding="utf-8")
    assert _layer_violations("services", direct, src_root=src_root) == ["src.web"]

    bare_pkg = src_root / "services" / "bad_bare.py"
    bare_pkg.write_text("from .. import web\n", encoding="utf-8")
    assert "src.web" in _layer_violations("services", bare_pkg, src_root=src_root)

    nested = svc_sub / "bad_nested.py"
    nested.write_text("from ...web.api import router\n", encoding="utf-8")
    assert _layer_violations("services", nested, src_root=src_root) == ["src.web.api"]

    same_layer = svc_sub / "ok.py"
    same_layer.write_text("from .. import analyzer\nfrom . import helpers\n", encoding="utf-8")
    assert _layer_violations("services", same_layer, src_root=src_root) == []
