"""Unit tests for `scripts/js_check.py` (ES-module graph, comments, and sibling call checks)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from scripts import js_check


def test_js_check_passes_on_live_repo() -> None:
    files = js_check.js_files()
    assert files, "expected dashboard JS files"
    assert js_check.check_module_graph(files) == []
    assert js_check.check_unimported_sibling_calls(files) == []


def test_strip_js_comments_preserves_strings_templates_regex_and_lines() -> None:
    source = (
        'const a = "// not a comment"; // line comment\n'
        "const b = '/* also not */'; /* block\n"
        "comment */\n"
        "const c = `tpl // ${/* inline */ x} /* keep */`;\n"
        "const rx = /foo\\/\\*bar\\*\\//gi;\n"
        "return /a/*b/;\n"
    )
    stripped = js_check._strip_js_comments(source)
    assert stripped.count("\n") == source.count("\n")
    assert '"// not a comment"' in stripped
    assert "'/* also not */'" in stripped
    assert "line comment" not in stripped
    assert "block" not in stripped
    assert "inline" not in stripped
    assert "/* keep */" in stripped
    assert "/foo\\/\\*bar\\*\\//gi" in stripped
    assert "/a/*b/" in stripped


def test_module_graph_validates_all_import_and_reexport_forms(tmp_path: Path) -> None:
    dash = tmp_path / "dashboard"
    dash.mkdir()
    helpers = dash / "helpers.js"
    helpers.write_text(
        "export function alpha() {}\nexport const beta = 1;\nexport default function main() {}\n",
        encoding="utf-8",
    )
    side_effect = dash / "side.js"
    side_effect.write_text("console.log('init');\n", encoding="utf-8")

    barrel = dash / "barrel.js"
    barrel.write_text(
        'export { alpha, beta as betaAlias } from "./helpers.js";\n',
        encoding="utf-8",
    )
    consumer = dash / "consumer.js"
    consumer.write_text(
        "// import { ghost } from './missing.js';\n"
        "/* export { nope } from './missing.js'; */\n"
        'import defFn from "./helpers.js";\n'
        'import * as ns from "./helpers.js";\n'
        'import "./side.js";\n'
        'import { alpha, betaAlias } from "./barrel.js";\n',
        encoding="utf-8",
    )
    files = [barrel, consumer, helpers, side_effect]
    assert js_check.check_module_graph(files, root=tmp_path) == []

    # Missing re-export symbol in target
    bad_barrel = dash / "bad_barrel.js"
    bad_barrel.write_text(
        'export { alpha, missingExport } from "./helpers.js";\n', encoding="utf-8"
    )
    errors = js_check.check_module_graph([bad_barrel, helpers], root=tmp_path)
    assert len(errors) == 1
    assert "missingExport" in errors[0]

    # Missing target for namespace, default, side-effect, and re-export
    bad_imports = dash / "bad_imports.js"
    bad_imports.write_text(
        'import * as m1 from "./nope1.js";\n'
        'import m2 from "./nope2.js";\n'
        'import "./nope3.js";\n'
        'export { x } from "./nope4.js";\n',
        encoding="utf-8",
    )
    err_missing = js_check.check_module_graph([bad_imports], root=tmp_path)
    assert len(err_missing) == 4


def test_unimported_sibling_calls_catches_missing_import_like_network_bug(tmp_path: Path) -> None:
    dash = tmp_path / "dashboard"
    dash.mkdir()
    helpers = dash / "helpers.js"
    helpers.write_text(
        "export function resetControlCapabilities() {}\n"
        "export function fmtMoney(v) { return v; }\n",
        encoding="utf-8",
    )
    network = dash / "network.js"
    network.write_text(
        'import { fmtMoney } from "./helpers.js";\n'
        "export function loadChain() {\n"
        "  fmtMoney(10);\n"
        "  resetControlCapabilities();\n"
        "}\n",
        encoding="utf-8",
    )

    errors = js_check.check_unimported_sibling_calls([helpers, network], root=tmp_path)
    assert len(errors) == 1
    assert "network.js:4:" in errors[0]
    assert "resetControlCapabilities" in errors[0]

    # Once imported, or masked by local decl / property access / method def / string, it passes
    network.write_text(
        'import { fmtMoney, resetControlCapabilities } from "./helpers.js";\n'
        "export function loadChain(obj) {\n"
        "  fmtMoney(10);\n"
        "  resetControlCapabilities();\n"
        "  obj.resetControlCapabilities();\n"
        "  const msg = 'resetControlCapabilities()';\n"
        "  // resetControlCapabilities()\n"
        "  const bag = { resetControlCapabilities() {} };\n"
        "  return msg + bag;\n"
        "}\n",
        encoding="utf-8",
    )
    assert js_check.check_unimported_sibling_calls([helpers, network], root=tmp_path) == []


def test_main_gracefully_skips_when_node_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dash = tmp_path / "dashboard"
    dash.mkdir()
    mod = dash / "mod.js"
    mod.write_text("export function ok() { return 1; }\n", encoding="utf-8")

    monkeypatch.setattr(js_check, "js_files", lambda: [mod])
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)

    assert js_check.main([]) == 0
    assert js_check.main(["--strict"]) == 1
