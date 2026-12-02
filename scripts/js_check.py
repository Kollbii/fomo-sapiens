"""Frontend JavaScript gate (run by `make js-check`).

The project has no JS build or test toolchain, so three zero-dependency checks keep a broken edit
from silently blanking the UI:

1. ES-module graph (pure Python, always runs): every relative `import` / re-export must point at an
   existing file, and named imports / re-exports must match exported identifiers in the target.
2. Unimported sibling call check (pure Python, always runs): flags bare calls to exported
   `dashboard/*.js` identifiers that are neither declared locally nor imported in that file.
3. `node --check` syntax parse of every file (skipped when Node.js is absent unless `--strict`;
   ES-module syntax is auto-detected by Node >= 22).
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS_DIR = ROOT / "src" / "web" / "static" / "js"

_REGEX_PREFIX_KEYWORDS: frozenset[str] = frozenset(
    {
        "await",
        "case",
        "delete",
        "do",
        "else",
        "in",
        "instanceof",
        "new",
        "of",
        "return",
        "throw",
        "typeof",
        "void",
        "yield",
    }
)

_JS_KEYWORDS: frozenset[str] = frozenset(
    {
        "async",
        "await",
        "break",
        "case",
        "catch",
        "class",
        "const",
        "continue",
        "debugger",
        "default",
        "delete",
        "do",
        "else",
        "export",
        "extends",
        "false",
        "finally",
        "for",
        "function",
        "if",
        "import",
        "in",
        "instanceof",
        "let",
        "new",
        "null",
        "of",
        "return",
        "super",
        "switch",
        "this",
        "throw",
        "true",
        "try",
        "typeof",
        "var",
        "void",
        "while",
        "with",
        "yield",
    }
)


def js_files(js_dir: Path = JS_DIR) -> list[Path]:
    return sorted(p for p in js_dir.rglob("*.js") if "vendor" not in p.parts)


def _rel_path(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)


def _scan_js(source: str, *, mask_literals: bool = False) -> str:
    """Strip JS comments while preserving strings, templates, regex literals, and line numbers.

    When ``mask_literals`` is True, string/regex bodies and non-interpolation template text are
    also replaced with spaces so bare-identifier scans ignore literal contents.
    """
    out: list[str] = []
    n = len(source)
    i = 0
    state = "code"
    in_char_class = False
    can_start_regex = True
    tpl_brace_stack: list[int] = []

    def _emit_masked(ch: str) -> None:
        out.append("\n" if ch == "\n" else " ")

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        if state == "line_comment":
            if ch == "\n":
                out.append("\n")
                state = "code"
            else:
                out.append(" ")
            i += 1
            continue

        if state == "block_comment":
            if ch == "*" and nxt == "/":
                out.append("  ")
                i += 2
                state = "code"
            else:
                _emit_masked(ch)
                i += 1
            continue

        if state in ("sq", "dq"):
            quote = "'" if state == "sq" else '"'
            if ch == "\\" and i + 1 < n:
                if mask_literals:
                    _emit_masked(ch)
                    _emit_masked(nxt)
                else:
                    out.append(ch)
                    out.append(nxt)
                i += 2
                continue
            if ch == quote:
                out.append(" " if mask_literals else ch)
                state = "code"
                can_start_regex = False
                i += 1
                continue
            if mask_literals:
                _emit_masked(ch)
            else:
                out.append(ch)
            i += 1
            continue

        if state == "regex":
            if ch == "\\" and i + 1 < n:
                if mask_literals:
                    _emit_masked(ch)
                    _emit_masked(nxt)
                else:
                    out.append(ch)
                    out.append(nxt)
                i += 2
                continue
            if ch == "[" and not in_char_class:
                in_char_class = True
            elif ch == "]" and in_char_class:
                in_char_class = False
            elif ch == "/" and not in_char_class:
                out.append(" " if mask_literals else ch)
                state = "code"
                can_start_regex = False
                i += 1
                continue
            elif ch == "\n":
                out.append("\n")
                state = "code"
                in_char_class = False
                can_start_regex = True
                i += 1
                continue
            if mask_literals:
                _emit_masked(ch)
            else:
                out.append(ch)
            i += 1
            continue

        if state == "tpl":
            if ch == "\\" and i + 1 < n:
                if mask_literals:
                    _emit_masked(ch)
                    _emit_masked(nxt)
                else:
                    out.append(ch)
                    out.append(nxt)
                i += 2
                continue
            if ch == "`":
                out.append(" " if mask_literals else ch)
                state = "code"
                can_start_regex = False
                i += 1
                continue
            if ch == "$" and nxt == "{":
                out.append("  " if mask_literals else "${")
                tpl_brace_stack.append(1)
                state = "code"
                can_start_regex = True
                i += 2
                continue
            if mask_literals:
                _emit_masked(ch)
            else:
                out.append(ch)
            i += 1
            continue

        # state == "code"
        if ch == "/" and nxt == "/":
            out.append("  ")
            state = "line_comment"
            i += 2
            continue
        if ch == "/" and nxt == "*":
            out.append("  ")
            state = "block_comment"
            i += 2
            continue
        if ch == "/" and can_start_regex:
            out.append(" " if mask_literals else ch)
            state = "regex"
            in_char_class = False
            i += 1
            continue
        if ch == "'":
            out.append(" " if mask_literals else ch)
            state = "sq"
            i += 1
            continue
        if ch == '"':
            out.append(" " if mask_literals else ch)
            state = "dq"
            i += 1
            continue
        if ch == "`":
            out.append(" " if mask_literals else ch)
            state = "tpl"
            i += 1
            continue

        if ch in " \t\r\n":
            out.append(ch)
            i += 1
            continue

        if ch.isalpha() or ch in ("_", "$"):
            j = i + 1
            while j < n and (source[j].isalnum() or source[j] in ("_", "$")):
                j += 1
            word = source[i:j]
            out.append(word)
            can_start_regex = word in _REGEX_PREFIX_KEYWORDS
            i = j
            continue

        if ch.isdigit():
            j = i + 1
            while j < n and (source[j].isalnum() or source[j] in (".", "_")):
                j += 1
            out.append(source[i:j])
            can_start_regex = False
            i = j
            continue

        if ch == "{":
            if tpl_brace_stack:
                tpl_brace_stack[-1] += 1
            out.append(ch)
            can_start_regex = True
            i += 1
            continue

        if ch == "}":
            if tpl_brace_stack:
                tpl_brace_stack[-1] -= 1
                if tpl_brace_stack[-1] == 0:
                    tpl_brace_stack.pop()
                    out.append(" " if mask_literals else ch)
                    state = "tpl"
                    i += 1
                    continue
            out.append(ch)
            can_start_regex = False
            i += 1
            continue

        if (ch == "+" and nxt == "+") or (ch == "-" and nxt == "-"):
            out.append(ch + nxt)
            can_start_regex = False
            i += 2
            continue

        out.append(ch)
        if ch in (")", "]"):
            can_start_regex = False
        elif ch in "([,;:?=!&|^~+-*%<>/":
            can_start_regex = True
        i += 1

    return "".join(out)


def _strip_js_comments(source: str) -> str:
    """Return ``source`` with ``//`` and ``/* ... */`` comments replaced by spaces/newlines."""
    return _scan_js(source, mask_literals=False)


def _mask_js_non_code(source: str) -> str:
    """Return ``source`` with comments, strings, regexes, and template text replaced by spaces."""
    return _scan_js(source, mask_literals=True)


IMPORT_NAMED_RE = re.compile(
    r"\bimport\s+(?:([A-Za-z_$][\w$]*)\s*,\s*)?\{([^}]*)\}\s*from\s*[\"'](\.[^\"']+)[\"']"
)
IMPORT_SIDE_EFFECT_RE = re.compile(r"\bimport\s+[\"'](\.[^\"']+)[\"']")
IMPORT_NS_OR_DEFAULT_RE = re.compile(
    r"\bimport\s+(?:\*\s+as\s+[A-Za-z_$][\w$]*|[A-Za-z_$][\w$]*)\s+from\s*[\"'](\.[^\"']+)[\"']"
)
REEXPORT_NAMED_FROM_RE = re.compile(r"\bexport\s*\{([^}]*)\}\s*from\s*[\"'](\.[^\"']+)[\"']")
REEXPORT_STAR_FROM_RE = re.compile(
    r"\bexport\s*\*\s*(?:as\s+[A-Za-z_$][\w$]*\s+)?from\s*[\"'](\.[^\"']+)[\"']"
)

EXPORT_DECL_RE = re.compile(
    r"\bexport\s+(?:async\s+)?(?:function\*?|var|let|const|class)\s+([A-Za-z_$][\w$]*)"
)
EXPORT_BRACE_RE = re.compile(r"\bexport\s*\{([^}]*)\}(?:\s*from\s*[\"'][^\"']+[\"'])?")
EXPORT_DEFAULT_RE = re.compile(r"\bexport\s+default\b")


def _extract_exported_names(source: str) -> set[str]:
    stripped = _strip_js_comments(source)
    names = set(EXPORT_DECL_RE.findall(stripped))
    for blob in EXPORT_BRACE_RE.findall(stripped):
        for raw in blob.split(","):
            part = raw.strip()
            if not part:
                continue
            exported_name = part.split(" as ")[-1].strip()
            if exported_name:
                names.add(exported_name)
    if EXPORT_DEFAULT_RE.search(stripped):
        names.add("default")
    return names


def check_module_graph(files: list[Path], *, root: Path = ROOT) -> list[str]:
    """Return one error per unresolved relative import/re-export or missing named export."""
    errors: list[str] = []
    exported_cache: dict[Path, set[str]] = {}

    def _exports_of(target: Path) -> set[str]:
        if target not in exported_cache:
            exported_cache[target] = _extract_exported_names(target.read_text(encoding="utf-8"))
        return exported_cache[target]

    for path in files:
        stripped = _strip_js_comments(path.read_text(encoding="utf-8"))
        rel = _rel_path(path, root)

        # Named imports (with optional default import)
        for _default_name, names_blob, spec in IMPORT_NAMED_RE.findall(stripped):
            target = (path.parent / spec.split("?")[0]).resolve()
            if not target.is_file():
                errors.append(f"{rel}: import target not found: {spec}")
                continue
            exported = _exports_of(target)
            for raw in names_blob.split(","):
                part = raw.strip()
                if not part:
                    continue
                name = part.split(" as ")[0].strip()
                if name and name not in exported:
                    errors.append(f"{rel}: {spec} does not export {name!r}")

        # Namespace / default / side-effect imports
        for spec in IMPORT_NS_OR_DEFAULT_RE.findall(stripped):
            target = (path.parent / spec.split("?")[0]).resolve()
            if not target.is_file():
                errors.append(f"{rel}: import target not found: {spec}")
        for spec in IMPORT_SIDE_EFFECT_RE.findall(stripped):
            target = (path.parent / spec.split("?")[0]).resolve()
            if not target.is_file():
                errors.append(f"{rel}: import target not found: {spec}")

        # Re-exports: export { a, b as c } from "./x.js" and export * from "./x.js"
        for names_blob, spec in REEXPORT_NAMED_FROM_RE.findall(stripped):
            target = (path.parent / spec.split("?")[0]).resolve()
            if not target.is_file():
                errors.append(f"{rel}: re-export target not found: {spec}")
                continue
            exported = _exports_of(target)
            for raw in names_blob.split(","):
                part = raw.strip()
                if not part:
                    continue
                name = part.split(" as ")[0].strip()
                if name and name not in exported:
                    errors.append(f"{rel}: {spec} does not export {name!r}")
        for spec in REEXPORT_STAR_FROM_RE.findall(stripped):
            target = (path.parent / spec.split("?")[0]).resolve()
            if not target.is_file():
                errors.append(f"{rel}: re-export target not found: {spec}")

    return errors


_IMPORT_LOCAL_NS_RE = re.compile(
    r"\bimport\s+\*\s+as\s+([A-Za-z_$][\w$]*)\s+from\s*[\"'][^\"']+[\"']"
)
_IMPORT_LOCAL_DEF_RE = re.compile(r"\bimport\s+([A-Za-z_$][\w$]*)\s+from\s*[\"'][^\"']+[\"']")
_FUNC_DECL_RE = re.compile(r"\bfunction\s*\*?\s*([A-Za-z_$][\w$]*)?\s*\(")
_CLASS_DECL_RE = re.compile(r"\bclass\s+([A-Za-z_$][\w$]*)")
_CATCH_PARAM_RE = re.compile(r"\bcatch\s*\(\s*([A-Za-z_$][\w$]*)\s*\)")
_VAR_DECL_RE = re.compile(r"\b(?:var|let|const)\b")
_ARROW_SINGLE_RE = re.compile(r"\b([A-Za-z_$][\w$]*)\s*=>")
_CALL_SITE_RE = re.compile(r"\b([A-Za-z_$][\w$]*)\s*\(")
_IDENT_RE = re.compile(r"[A-Za-z_$][\w$]*")


def _find_matching_paren(text: str, open_idx: int) -> int:
    depth = 0
    for idx in range(open_idx, len(text)):
        ch = text[idx]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return idx
    return -1


def _extract_binding_names(pattern: str) -> set[str]:
    """Extract bound identifier names from a JS var/param LHS pattern (without defaults)."""
    names: set[str] = set()
    n = len(pattern)
    i = 0
    depth_paren = 0
    depth_brack = 0
    in_default = False
    brace_depth = 0
    expect_prop_value = False

    while i < n:
        ch = pattern[i]
        if in_default:
            if ch in "([{":
                depth_paren += 1
            elif ch in ")]}":
                depth_paren = max(0, depth_paren - 1)
            elif ch == "," and depth_paren == 0:
                in_default = False
                expect_prop_value = False
            i += 1
            continue

        if ch == "=":
            in_default = True
            i += 1
            continue
        if ch == "{":
            brace_depth += 1
            expect_prop_value = False
            i += 1
            continue
        if ch == "}":
            brace_depth = max(0, brace_depth - 1)
            expect_prop_value = False
            i += 1
            continue
        if ch == "[":
            depth_brack += 1
            i += 1
            continue
        if ch == "]":
            depth_brack = max(0, depth_brack - 1)
            i += 1
            continue
        if ch == ":":
            expect_prop_value = True
            i += 1
            continue
        if ch == ",":
            expect_prop_value = False
            i += 1
            continue

        if ch.isalpha() or ch in ("_", "$"):
            j = i + 1
            while j < n and (pattern[j].isalnum() or pattern[j] in ("_", "$")):
                j += 1
            word = pattern[i:j]
            # Inside `{ key: alias }`, only `alias` is bound; shorthand `{ key }` binds `key`.
            k = j
            while k < n and pattern[k] in " \t\r\n":
                k += 1
            if brace_depth > 0 and not expect_prop_value and k < n and pattern[k] == ":":
                i = j
                continue
            if word not in _JS_KEYWORDS:
                names.add(word)
            expect_prop_value = False
            i = j
            continue

        i += 1

    return names


def _collect_var_decl_names(masked: str) -> set[str]:
    """Collect variable names declared by `var` / `let` / `const` statements."""
    names: set[str] = set()
    n = len(masked)
    for m in _VAR_DECL_RE.finditer(masked):
        i = m.end()
        # Extract top-level LHS bindings separated by commas; skip `= <expr>` initializers.
        depth_p = depth_b = depth_c = 0
        lhs_start = i
        in_init = False
        while i < n:
            ch = masked[i]
            if ch == "(":
                depth_p += 1
            elif ch == ")":
                if depth_p == 0:
                    break
                depth_p -= 1
            elif ch == "[":
                depth_b += 1
            elif ch == "]":
                depth_b = max(0, depth_b - 1)
            elif ch == "{":
                depth_c += 1
            elif ch == "}":
                if depth_c == 0:
                    if not in_init:
                        names.update(_extract_binding_names(masked[lhs_start:i]))
                    break
                depth_c -= 1
            elif depth_p == 0 and depth_b == 0 and depth_c == 0:
                if ch == "=" and not in_init:
                    names.update(_extract_binding_names(masked[lhs_start:i]))
                    in_init = True
                elif ch == ",":
                    if not in_init:
                        names.update(_extract_binding_names(masked[lhs_start:i]))
                    in_init = False
                    lhs_start = i + 1
                elif ch == ";":
                    if not in_init:
                        names.update(_extract_binding_names(masked[lhs_start:i]))
                    break
                elif ch in ("\n", "\r") and not in_init:
                    # Handle `for (const x of items)` or ASI newline without semicolon
                    pass
                elif masked[i : i + 3] in ("of ", "of\t", "in ", "in\t") and not in_init:
                    prev_ok = i == lhs_start or not (
                        masked[i - 1].isalnum() or masked[i - 1] in ("_", "$")
                    )
                    if prev_ok:
                        names.update(_extract_binding_names(masked[lhs_start:i]))
                        break
            i += 1
    return names


def _collect_declared_and_imported(stripped: str, masked: str) -> set[str]:
    known: set[str] = set()

    # Imported local identifiers
    for default_name, names_blob, _spec in IMPORT_NAMED_RE.findall(stripped):
        if default_name:
            known.add(default_name)
        for raw in names_blob.split(","):
            part = raw.strip()
            if part:
                known.add(part.split(" as ")[-1].strip())
    known.update(_IMPORT_LOCAL_NS_RE.findall(stripped))
    known.update(_IMPORT_LOCAL_DEF_RE.findall(stripped))

    # Declarations in masked JS
    known.update(_CLASS_DECL_RE.findall(masked))
    known.update(_CATCH_PARAM_RE.findall(masked))
    known.update(_ARROW_SINGLE_RE.findall(masked))
    known.update(_collect_var_decl_names(masked))

    # Function declarations & params
    for m in _FUNC_DECL_RE.finditer(masked):
        if m.group(1):
            known.add(m.group(1))
        close_idx = _find_matching_paren(masked, m.end() - 1)
        if close_idx != -1:
            known.update(_extract_binding_names(masked[m.end() : close_idx]))

    # Arrow-function `(a, b) =>` and method-definition `foo(a, b) {` params
    for m in _CALL_SITE_RE.finditer(masked):
        open_idx = m.end() - 1
        close_idx = _find_matching_paren(masked, open_idx)
        if close_idx == -1:
            continue
        after = masked[close_idx + 1 :].lstrip()
        if after.startswith("{") or after.startswith("=>"):
            known.update(_extract_binding_names(masked[open_idx + 1 : close_idx]))

    idx = 0
    while True:
        idx = masked.find("(", idx)
        if idx == -1:
            break
        close_idx = _find_matching_paren(masked, idx)
        if close_idx != -1 and masked[close_idx + 1 :].lstrip().startswith("=>"):
            known.update(_extract_binding_names(masked[idx + 1 : close_idx]))
        idx += 1

    return known


def check_unimported_sibling_calls(files: list[Path], *, root: Path = ROOT) -> list[str]:
    """Flag bare calls to exported dashboard identifiers not declared or imported in that file."""
    dashboard_files = [p for p in files if "dashboard" in p.parts] or list(files)
    file_exports: dict[Path, set[str]] = {}
    for path in dashboard_files:
        file_exports[path] = _extract_exported_names(path.read_text(encoding="utf-8"))
    all_exports: set[str] = set().union(*file_exports.values()) if file_exports else set()
    if not all_exports:
        return []

    errors: list[str] = []
    for path in dashboard_files:
        raw = path.read_text(encoding="utf-8")
        stripped = _strip_js_comments(raw)
        masked = _mask_js_non_code(raw)
        known = _collect_declared_and_imported(stripped, masked)
        rel = _rel_path(path, root)

        for m in _CALL_SITE_RE.finditer(masked):
            name = m.group(1)
            if name in _JS_KEYWORDS or name in known or name not in all_exports:
                continue

            # Skip `.foo(` / `?.foo(` property calls
            before = masked[: m.start()].rstrip()
            if before.endswith("."):
                continue

            # Skip `function foo(` / `function* foo(`
            if before.endswith("*"):
                before = before[:-1].rstrip()
            if re.search(r"\bfunction$", before):
                continue

            # Skip object-literal / class method definitions `foo(...) {`
            close_idx = _find_matching_paren(masked, m.end() - 1)
            if close_idx != -1 and masked[close_idx + 1 :].lstrip().startswith("{"):
                continue

            lineno = masked.count("\n", 0, m.start()) + 1
            errors.append(f"{rel}:{lineno}: unimported call to sibling export {name!r}")

    return errors


def check(files: list[Path], node: str, *, root: Path = ROOT) -> list[str]:
    """Return one error string per file that fails to parse."""
    errors: list[str] = []
    for path in files:
        result = subprocess.run(
            [node, "--check", str(path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if result.returncode != 0:
            rel = _rel_path(path, root)
            errors.append(f"{rel}:\n{result.stderr.strip()}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="node --check every frontend JS file")
    parser.add_argument("--strict", action="store_true", help="fail when node is missing")
    args = parser.parse_args(argv)
    files = js_files()
    graph_errors = check_module_graph(files)
    if graph_errors:
        print("JS MODULE GRAPH ERROR:\n" + "\n".join(graph_errors), file=sys.stderr)
        return 1
    call_errors = check_unimported_sibling_calls(files)
    if call_errors:
        print("JS UNIMPORTED SIBLING CALL:\n" + "\n".join(call_errors), file=sys.stderr)
        return 1
    node = shutil.which("node")
    if node is None:
        print(f"JS Module Graph: PASS ({len(files)} files); syntax check SKIPPED (node not found)")
        return 1 if args.strict else 0
    errors = check(files, node)
    if errors:
        print("JS SYNTAX ERROR:\n" + "\n".join(errors), file=sys.stderr)
        return 1
    print(f"JS Syntax Check: PASS ({len(files)} files, module graph resolved)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
