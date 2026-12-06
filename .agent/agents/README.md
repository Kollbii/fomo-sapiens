# Sub-Agent Registry, Model Routing & Multi-Platform Protocol (`.agent/`)

## 1. Layout (single source of truth → generated adapters)

    .agent/
    ├── models.yaml                 # model/reasoning profiles + abstract tool map (Claude + Gemini)
    └── agents/
        ├── README.md               # this file (routing matrix)
        ├── _shared/protocol.md     # hard invariants + HANDOFF format, appended to every agent
        └── <agent>.md              # canonical, platform-neutral spec
    .claude/agents/<agent>.md       # GENERATED for Claude Code   (do not edit)
    .gemini/agents/<agent>.md       # GENERATED for Gemini CLI    (do not edit)
    .gemini/settings.json           # GENERATED agents.overrides (thinkingConfig); other keys preserved
    CLAUDE.md / GEMINI.md           # platform entry files, both import AGENTS.md

Edit `.agent/` only, then `make agents-sync`. `make check` runs `make agents-check` and fails if adapters are stale. Agents without native sub-agent support (pi, Codex, Cursor, etc.) can read `.agent/agents/<agent>.md` directly as a role prompt.

Canonical frontmatter keys: `name` (= filename), `description` (routing trigger, starts with "Use …"), `profile` (key in `models.yaml`), `tools` (`read|edit|write|bash|grep|glob`), `owns`, `reads`, `forbidden`, optional `color`.

---

## 2. Model & Reasoning Profiles (`models.yaml`)

| Profile | Claude Code | Gemini CLI | Reasoning | Why |
| :--- | :--- | :--- | :--- | :--- |
| `deep-reasoning` | `opus` | `gemini-4-argon` (`thinkingLevel: HIGH`, T=1.0; alt: `gemini-4-hydrogen` `XHIGH`) | high | Silent-failure domains: async socket lifecycle & pacing, read-only guard, numerical finance, adversarial review. A wrong answer costs more than the extra tokens. |
| `balanced-coding` | `sonnet` | `gemini-4-hydrogen` (`thinkingLevel: MEDIUM`, T=1.0) | medium | Large surface, moderate depth (FastAPI + `js/dashboard/*.js` ES modules + per-row CSS). Hydrogen at `MEDIUM` gives strong multi-module code-gen without burning Argon quota. |
| `precise-writer` | `sonnet` | `gemini-4-hydrogen` (`thinkingLevel: MEDIUM`, T=1.0) | low (Claude) / medium (Gemini) | Diff → docs. Invented identifiers poison every later agent's context; Hydrogen at `MEDIUM` enforces tight citation fidelity. |
| `fast-executor` | `haiku` | `gemini-4-hydrogen` (`thinkingLevel: LOW`, T=1.0) | minimal (Claude) / low (Gemini) | Deterministic command runner; escalates instead of reasoning. Hydrogen on `LOW` minimizes latency and token cost. |

Gemini model ids live once at the top of `models.yaml` (`gemini_models.neon`, `gemini_models.argon`, `gemini_models.hydrogen`, legacy `gemini_models.flash`); upgrading = change one line + `make agents-sync`.

Gemini reasoning effort is applied through `.gemini/settings.json` → `agents.overrides.<agent>.modelConfig.generateContentConfig.thinkingConfig` (generated and merged; other user settings are preserved), because Gemini agent frontmatter is schema-strict. Gemini 4 accepts `thinkingLevel: LOW | MEDIUM | HIGH` (plus `XHIGH` on `gemini-4-hydrogen`; if an older Gemini CLI schema rejects `MEDIUM`, fall back to `HIGH` on `balanced-coding`/`precise-writer`). All Gemini profiles use temperature `1.0`, as Google recommends for Gemini 3.x+/4. Claude's reasoning effort is set by its model tier plus the prompt guidance.

---

## 3. Routing Matrix

| Agent | Profile | Tools | Use when the change touches… |
| :--- | :--- | :--- | :--- |
| `broker-storage-eng` | deep-reasoning | rw + bash | `src/core/` (except `security.py`), `src/storage/`, `src/broker/`, `src/services/`, `config/settings.yaml`, `.env.example`, root build/container infra, `tests/support/`, `tests/conftest.py`, and core/storage/broker/service tests |
| `quant-analytics-eng` | deep-reasoning | rw + bash | `src/analytics/` (BSM, walls, anomalies, term structure, Strategy Lab, Ledger, Backtest & Robustness) and analytics unit tests |
| `ui-frontend-eng` | balanced-coding | rw + bash | `src/main.py`, `src/web/` (thin routes, `errors.py`, SSE, templates/partials, `css/*.css`, `js/dashboard/*.js`), `scripts/js_check.py`, web/UI tests |
| `qa-usability-eng` | balanced-coding | rw + bash | `tests/e2e/` (end-user usability & scenario QA against isolated offline-fixture FastAPI + headless Chromium/DOM) |
| `doc-sync-auditor` | precise-writer | rw + bash | after any code change: `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `docs/*.md`, `CHANGELOG.md`, `README.md`, `.agent/**`, `scripts/sync_agents.py`, `tests/unit/test_{docs_consistency,agent_specs}.py` |
| `safety-reviewer` | deep-reasoning | **read-only** + bash | review gate for diffs in `src/core/`, `src/services/`, `src/broker/`, `src/storage/`, `src/main.py`, `src/web/{api,backtest_api,errors}.py`, `scripts/security_guard.py` |
| `ux-ui-reviewer` | balanced-coding | **read-only** + bash | static review gate for diffs in `src/web/templates/`, `src/web/static/css/`, `src/web/static/js/` (canonical components, tokens, WCAG AA contrast & focus, Pure Two-Voice typography, design hygiene) |
| `refactoring-specialist` | balanced-coding | **read-only** + bash | code-usability audit across `src/`, `src/web/static/`, `tests/` (DRY extraction, cross-component reuse, oversized module seams, dead code) |
| `performance-optimizer` | deep-reasoning | **read-only** + bash | measurement-first performance audit across FastAPI routes, Polars/NumPy BSM math, IBKR pacing/cache, and Plotly/DOM rendering |
| `qa-git-runner` | fast-executor | read + bash | `make check`, commit, tag, push (on request) |

Cross-layer features (e.g. GEX: analytics + service + API + chart) are split by layer: `quant-analytics-eng` first (defines the Pydantic report), `broker-storage-eng` wires it into `src/services/`, then `ui-frontend-eng` (route + chart), each with its own HANDOFF.

`src/core/security.py` and `scripts/security_guard.py` (plus `tests/unit/test_security*.py` and golden `tests/fixtures/**`) are gated/immutable: changes require an explicit user request, `broker-storage-eng` to implement, and `safety-reviewer` APPROVE.

---

## 4. Standard Workflow

    1. Build       -> domain agent (one per layer, in dependency order: core/storage/broker -> analytics -> web)
    2. Docs        -> doc-sync-auditor        (uses HANDOFF.docs_impact + git diff)
    3. Static Gate -> safety-reviewer         (mandatory if core/broker/storage/services/main/web/{api,backtest_api,errors}.py changed)
                   -> ux-ui-reviewer          (mandatory if src/web/{templates,static/css,static/js}/ changed)
    4. Runtime QA  -> qa-usability-eng        (isolated offline-fixture E2E user scenarios & rendered viewport checks)
    5. Deep Audit  -> refactoring-specialist / performance-optimizer (read-only code-usability & performance audits on demand)
    6. CI & Git    -> qa-git-runner           (make check, commit; push only on explicit request)

Every agent ends with the `[HANDOFF …]` block from `_shared/protocol.md`; the orchestrator passes only that block (not the full transcript) to the next agent.

Escalation: `fast-executor` / `precise-writer` agents STOP and hand off rather than reason through logic failures; a `REQUEST_CHANGES` from `safety-reviewer` or `ux-ui-reviewer` routes back to the domain agent named in its findings.
