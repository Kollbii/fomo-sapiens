"""Mechanical UI/UX integrity, design-token, and WCAG 2.1 AA contrast guardrails."""

from __future__ import annotations

import re
from pathlib import Path

import jinja2

ROOT = Path(__file__).resolve().parents[2]
CSS_DIR = ROOT / "src" / "web" / "static" / "css"
TEMPLATES_DIR = ROOT / "src" / "web" / "templates"
JS_DIR = ROOT / "src" / "web" / "static" / "js" / "dashboard"

CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
HARDCODED_COLOR_RE = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(|\bhsla?\s*\(")
THEME_BLOCK_RE = re.compile(r'html\[data-theme="(\w+)"\]\s*\{([^}]*)\}')
HEX_TOKEN_RE = re.compile(r"(--[a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{6})\b")
CLASS_ATTR_RE = re.compile(r'class="([^"]+)"')
ARTICLE_BLOCK_RE = re.compile(r"<article\b[^>]*>.*?</article>", re.S)
BTN_OR_BADGE_CLASS_RE = re.compile(r"^(?:btn(?:-[a-z0-9-]+)?|badge--[a-z0-9-]+)$")
FONT_SIZE_PX_RE = re.compile(r"font-size\s*:\s*(\d+(?:\.\d+)?)px")


def _strip_css_comments(text: str) -> str:
    return CSS_COMMENT_RE.sub("", text)


def _relative_luminance(hex_color: str) -> float:
    rgb = [int(hex_color[i : i + 2], 16) / 255.0 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = _relative_luminance(fg_hex)
    l2 = _relative_luminance(bg_hex)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _parse_theme_hex_tokens() -> dict[str, dict[str, str]]:
    tokens_text = _strip_css_comments((CSS_DIR / "tokens.css").read_text(encoding="utf-8"))
    themes: dict[str, dict[str, str]] = {}
    for theme_name, body in THEME_BLOCK_RE.findall(tokens_text):
        themes[theme_name] = dict(HEX_TOKEN_RE.findall(body))
    return themes


def _all_css_class_selectors() -> set[str]:
    css = "\n".join(p.read_text(encoding="utf-8") for p in sorted(CSS_DIR.glob("*.css")))
    return set(re.findall(r"\.([A-Za-z_][A-Za-z0-9_-]*)", css))


def test_no_hardcoded_colors_outside_tokens_css() -> None:
    """All theme colors, shadows, and overlays must live exclusively in tokens.css."""
    violations: list[str] = []
    for path in sorted(CSS_DIR.glob("*.css")):
        if path.name == "tokens.css":
            continue
        cleaned = _strip_css_comments(path.read_text(encoding="utf-8"))
        for idx, line in enumerate(cleaned.splitlines(), 1):
            if HARDCODED_COLOR_RE.search(line):
                violations.append(f"{path.name}:{idx}: {line.strip()}")
    assert violations == [], f"Hardcoded CSS colors outside tokens.css: {violations}"


def _render_index_html() -> str:
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=True,
    )
    return env.get_template("index.html").render(
        app_name="IBKR Options Analyzer",
        default_theme="print",
        default_ticker="NVDA",
        watchlist=["NVDA", "AVGO"],
        watchlist_max_size=20,
        watchlist_allow_custom=True,
        default_range_pct=0.20,
        allowed_range_pcts=[0.10, 0.15, 0.20, 0.30],
        default_strike_step=None,
        allowed_strike_steps=[1.0, 2.5, 5.0],
        ibkr_host="127.0.0.1",
        ibkr_port=4001,
        market_data_mode="DELAYED",
        default_market_data_type=3,
        fallback_market_data_type=4,
        feed_summary="Delayed Feed",
        dte_min=30,
        dte_max=120,
        include_short_dte_for_backtest=True,
    )


def test_no_dead_panel_header_classes_in_templates() -> None:
    """Every panel card uses canonical .panel-header rather than dead .panel-head classes."""
    dead_tokens = {"panel-head", "panel-head-left", "panel-actions"}
    found_dead: list[str] = []
    for tpl_path in sorted(TEMPLATES_DIR.rglob("*.html")):
        raw_html = tpl_path.read_text(encoding="utf-8")
        for match in CLASS_ATTR_RE.findall(raw_html):
            for tok in match.split():
                if tok in dead_tokens:
                    found_dead.append(f"{tpl_path.name}:{tok}")
    assert found_dead == [], f"Dead panel header classes in templates: {found_dead}"

    rendered = _render_index_html()
    missing_header: list[str] = []
    for match in ARTICLE_BLOCK_RE.finditer(rendered):
        block = match.group(0)
        first_line = block.splitlines()[0]
        if "panel-card" in first_line and "panel-header" not in block:
            missing_header.append(first_line)
    assert missing_header == [], f"panel-card articles missing .panel-header: {missing_header}"


def test_button_and_badge_modifier_classes_are_defined_in_css() -> None:
    """Every btn* and badge--* class token in templates or JS must exist in stylesheets."""
    css_classes = _all_css_class_selectors()
    used_tokens: set[str] = set()

    for path in sorted(TEMPLATES_DIR.rglob("*.html")):
        html = path.read_text(encoding="utf-8")
        for attr in CLASS_ATTR_RE.findall(html):
            for tok in attr.split():
                if not tok.startswith("{") and BTN_OR_BADGE_CLASS_RE.match(tok):
                    used_tokens.add(tok)

    for path in sorted(JS_DIR.glob("*.js")):
        js = path.read_text(encoding="utf-8")
        for match in re.finditer(r'(?:class=|className\s*=)\s*["\']([^"\']+)["\']', js):
            for tok in match.group(1).split():
                if BTN_OR_BADGE_CLASS_RE.match(tok):
                    used_tokens.add(tok)
        for match in re.finditer(r'classList\.(?:add|remove|toggle)\(\s*["\']([^"\']+)["\']', js):
            tok = match.group(1)
            if BTN_OR_BADGE_CLASS_RE.match(tok):
                used_tokens.add(tok)

    missing = sorted(used_tokens - css_classes)
    assert missing == [], f"Undefined btn/badge CSS classes referenced in HTML/JS: {missing}"


def test_wcag_aa_contrast_for_theme_tokens() -> None:
    """Normal-text semantic foregrounds and primary CTA text must pass WCAG 2.1 AA (>= 4.5:1)."""
    themes = _parse_theme_hex_tokens()
    assert set(themes) == {"print", "terminal"}

    fg_tokens = (
        "--text-primary",
        "--text-secondary",
        "--text-muted",
        "--accent-primary",
        "--accent-call",
        "--accent-put",
        "--accent-warn",
        "--accent-anomaly",
        "--accent-focus",
        "--badge-delayed-ink",
    )
    bg_tokens = ("--bg-canvas", "--bg-surface", "--bg-elevated")

    failures: list[str] = []
    for theme_name, mapping in themes.items():
        for fg in fg_tokens:
            for bg in bg_tokens:
                ratio = _contrast_ratio(mapping[fg], mapping[bg])
                if ratio < 4.5:
                    failures.append(
                        f"{theme_name}: {fg} ({mapping[fg]}) on {bg} ({mapping[bg]}) = {ratio:.2f}"
                    )
        cta_ratio = _contrast_ratio(mapping["--bg-canvas"], mapping["--accent-primary"])
        if cta_ratio < 4.5:
            failures.append(
                f"{theme_name}: CTA --bg-canvas ({mapping['--bg-canvas']}) "
                f"on --accent-primary ({mapping['--accent-primary']}) = {cta_ratio:.2f}"
            )
    assert failures == [], f"WCAG 2.1 AA contrast failures (< 4.5:1): {failures}"


def test_terminal_primary_and_warning_accents_are_distinct() -> None:
    """Obsidian Terminal reserves amber for warnings while primary actions use Cyan/Sky."""
    themes = _parse_theme_hex_tokens()
    terminal = themes["terminal"]
    assert terminal["--accent-primary"].lower() != terminal["--accent-warn"].lower()


def test_minimum_readable_font_size_floor_in_css() -> None:
    """Prevent sub-10px unreadable CSS labels outside compact avatar monogram fallbacks."""
    violations: list[str] = []
    for path in sorted(CSS_DIR.glob("*.css")):
        cleaned = _strip_css_comments(path.read_text(encoding="utf-8"))
        for idx, line in enumerate(cleaned.splitlines(), 1):
            match = FONT_SIZE_PX_RE.search(line)
            if match is None:
                continue
            size_px = float(match.group(1))
            if size_px < 10.0:
                context = "\n".join(cleaned.splitlines()[max(0, idx - 12) : idx])
                if ".wl-logo" in context:
                    continue
                violations.append(f"{path.name}:{idx}: {line.strip()}")
    assert violations == [], f"Sub-10px CSS font-size outside monogram badges: {violations}"


def test_two_voice_typography_reserves_font_sans_for_logo_monograms() -> None:
    """Two-Voice typography: chrome/data use --font-mono; --font-sans only on logo monograms."""
    violations: list[str] = []
    for path in sorted(CSS_DIR.glob("*.css")):
        cleaned = _strip_css_comments(path.read_text(encoding="utf-8"))
        lines = cleaned.splitlines()
        for idx, line in enumerate(lines, 1):
            if "var(--font-sans)" not in line:
                continue
            context = "\n".join(lines[max(0, idx - 14) : idx])
            if ".wl-logo__fallback" in context or ".wl-logo" in context:
                continue
            violations.append(f"{path.name}:{idx}: {line.strip()}")
    assert violations == [], (
        f"Unexpected var(--font-sans) usage violating Two-Voice typography: {violations}"
    )


def test_robustness_and_cadence_accessibility_markup() -> None:
    """Verdict cards are buttons, tabs omit aria-pressed, and info buttons sit outside <label>."""
    html = _render_index_html()

    # 1. Cadence hint sits outside <label> and label uses explicit for="backtest-cadence-select"
    assert 'aria-describedby="backtest-cadence-legacy-hint"' in html
    assert 'id="backtest-cadence-legacy-hint"' in html
    assert 'for="backtest-cadence-select"' in html
    for label_match in re.finditer(r"<label\b[^>]*>.*?</label>", html, re.S):
        label_html = label_match.group(0)
        if 'for="backtest-cadence-select"' in label_html:
            assert 'id="backtest-cadence-legacy-hint"' not in label_html

    # 1b. Zero <button> nested in <label> in #backtest-card, and .bt-info-btn has valid attrs
    bt_card_match = re.search(
        r'<article id="backtest-card".*?</article>',
        html,
        re.S,
    )
    assert bt_card_match is not None
    bt_card_html = bt_card_match.group(0)
    for label_match in re.finditer(r"<label\b[^>]*>.*?</label>", bt_card_html, re.S):
        assert "<button" not in label_match.group(0).lower(), (
            f"Nested <button> inside <label> in #backtest-card: {label_match.group(0)}"
        )

    info_btns = re.findall(r'<button\b[^>]*class="[^"]*\bbt-info-btn\b[^"]*"[^>]*>', bt_card_html)
    assert len(info_btns) >= 20
    for btn_tag in info_btns:
        assert 'type="button"' in btn_tag, f".bt-info-btn missing type='button': {btn_tag}"
        tip_m = re.search(r'data-tip="([^"]+)"', btn_tag)
        aria_m = re.search(r'aria-label="([^"]+)"', btn_tag)
        assert tip_m is not None and tip_m.group(1).strip(), (
            f".bt-info-btn missing data-tip: {btn_tag}"
        )
        assert aria_m is not None and aria_m.group(1).strip(), (
            f".bt-info-btn missing aria-label: {btn_tag}"
        )

    # 1c. All 5 Robustness charts have HTML .bt-rob-chart-head bars with title spans
    assert bt_card_html.count('class="bt-rob-chart-head"') == 5
    for title_id in (
        "bt-rob-cohorts-chart-title",
        "bt-rob-sens-chart-title",
        "bt-rob-wfo-chart-title",
        "bt-rob-mc-fan-chart-title",
        "bt-rob-mc-dd-chart-title",
    ):
        assert f'id="{title_id}"' in bt_card_html

    # 2. Robustness verdict-tabs merged into ONE role="tablist" of 4 native role="tab" cards
    assert 'id="bt-rob-verdicts"' not in html
    assert 'id="bt-rob-run-all-btn"' not in html
    tabs_match = re.search(
        r'<div id="bt-rob-tabs" class="bt-rob-verdicts bt-rob-tabs" '
        r'role="tablist"[^>]*>.*?</div>\s*<div id="bt-rob-pane-cohorts"',
        html,
        re.S,
    )
    assert tabs_match is not None
    tabs_block = tabs_match.group(0)
    assert "aria-pressed" not in tabs_block
    assert 'role="button"' not in tabs_block
    assert tabs_block.count('class="bt-rob-verdict-card') == 4
    assert tabs_block.count('role="tab"') == 4
    assert tabs_block.count("aria-controls=") == 4

    # 3. Phase 4 retired IDs stay absent & new Settings Gearbox / Screener defaults exist
    for retired_id in (
        "editorial-banner-slot",
        "panel-visibility-controls",
        "watchlist-load-bar",
        "bt-rob-run-all-btn",
        "bt-rob-verdicts",
        "filter-dte",
        "filter-right",
    ):
        assert f'id="{retired_id}"' not in html, f"Retired element id still in HTML: {retired_id}"
    assert 'id="settings-gear-btn"' in html
    assert 'id="settings-drawer"' in html
    assert 'data-workspace-mode="screener"' in html
    assert 'data-show-kpi-strip="false"' in html
    assert "?v=20261202d" in html

    # 4. Robustness tabpanels link back via aria-labelledby
    for pane_id, tab_id in (
        ("bt-rob-pane-cohorts", "bt-rob-tab-cohorts"),
        ("bt-rob-pane-sensitivity", "bt-rob-tab-sensitivity"),
        ("bt-rob-pane-walkforward", "bt-rob-tab-walkforward"),
        ("bt-rob-pane-montecarlo", "bt-rob-tab-montecarlo"),
    ):
        assert (
            f'id="{pane_id}" class="bt-rob-pane" role="tabpanel" aria-labelledby="{tab_id}"' in html
        )


def test_no_js_circular_imports() -> None:
    """Dashboard ES modules must form a strict DAG with zero circular imports."""
    import_re = re.compile(r'from\s+["\']\./([^"\']+\.js)["\']')
    graph: dict[str, set[str]] = {
        p.name: set(import_re.findall(p.read_text(encoding="utf-8")))
        for p in sorted(JS_DIR.glob("*.js"))
    }
    visiting: set[str] = set()
    visited: set[str] = set()
    cycles: list[list[str]] = []

    def _dfs(node: str, stack: list[str]) -> None:
        visiting.add(node)
        stack.append(node)
        for dep in sorted(graph.get(node, ())):
            if dep in visiting:
                idx = stack.index(dep)
                cycles.append([*stack[idx:], dep])
            elif dep not in visited and dep in graph:
                _dfs(dep, stack)
        stack.pop()
        visiting.remove(node)
        visited.add(node)

    for module in sorted(graph):
        if module not in visited:
            _dfs(module, [])

    assert cycles == [], f"Circular ES-module imports detected: {cycles}"
