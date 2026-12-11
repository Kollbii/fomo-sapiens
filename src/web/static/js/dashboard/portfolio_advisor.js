/* IBKR Options Analyzer dashboard — Account Standing & AI Portfolio Advisor orchestration. */

import { PORTFOLIO_SPLIT_KEY, dom, state } from "./state.js";
import { extractApiErrorMessage, showBanner } from "./helpers.js";
import { ensurePanelVisible, registerPanelLifecycle } from "./panels.js";
import { apiJson, fetchStatus } from "./api_client.js";
import { loadChain } from "./network.js";
import { loadLedger } from "./ledger.js";
import { createSplitPaneController } from "./split_pane.js";
import { copyTextToClipboard } from "./ai_prompt.js";
import {
  PORTFOLIO_SCENARIO_PRESETS,
  buildPortfolioAiPrompt,
  countPromptWords,
  estimatePromptTokens,
} from "./portfolio_advisor_prompt.js";
import {
  renderPortfolioHoldingsTable,
  renderPortfolioKpis,
  renderPortfolioRiskRadar,
  renderPortfolioStatusBadge,
} from "./portfolio_advisor_render.js";
import {
  clearPortfolioPromptStaleBadge,
  initPortfolioLiveStream,
  pausePortfolioLiveStream,
  resumePortfolioLiveStreamIfWanted,
} from "./portfolio_advisor_live.js";

var portfolioLoadSeq = 0;

var portfolioSplitCtrl = createSplitPaneController({
  defaultPct: 58,
  minPct: 35,
  maxPct: 72,
  storageKey: PORTFOLIO_SPLIT_KEY,
  cssVar: "--portfolio-left-col",
  wiredFlag: "portfolioSplitterWired",
  getGrid: function () {
    return dom.portfolioSplit;
  },
  getSplitter: function () {
    return dom.portfolioSplitter;
  },
  getStatePct: function () {
    return state.portfolioSplitPct;
  },
  setStatePct: function (val) {
    state.portfolioSplitPct = val;
  },
});

function setPortfolioBusy(busy, action) {
  state.portfolioBusy = Boolean(busy);
  if (dom.portfolioSyncBtn) {
    dom.portfolioSyncBtn.disabled = state.portfolioBusy;
    dom.portfolioSyncBtn.textContent =
      busy && action === "sync" ? "SYNCING..." : "Sync Account & Positions";
  }
  if (dom.portfolioRefreshMarksBtn) {
    dom.portfolioRefreshMarksBtn.disabled = state.portfolioBusy;
    dom.portfolioRefreshMarksBtn.textContent =
      busy && action === "marks" ? "REFRESHING..." : "Refresh Marks";
  }
}

function activePromptLang() {
  return String(state.aiPromptLanguage || "en").toLowerCase() === "pl" ? "pl" : "en";
}

function syncFocusBarUI() {
  var sym = state.portfolioFocusUnderlying;
  var legKey = state.portfolioFocusLegKey;
  if (dom.portfolioPromptFocusPill) {
    if (!sym) {
      dom.portfolioPromptFocusPill.textContent = "All Portfolio";
      dom.portfolioPromptFocusPill.classList.remove("ledger-pill--open");
    } else if (legKey) {
      dom.portfolioPromptFocusPill.textContent = sym + " (Leg Focus)";
      dom.portfolioPromptFocusPill.classList.add("ledger-pill--open");
    } else {
      dom.portfolioPromptFocusPill.textContent = sym + " Focus";
      dom.portfolioPromptFocusPill.classList.add("ledger-pill--open");
    }
  }
  if (dom.portfolioPromptFocusClear) {
    dom.portfolioPromptFocusClear.hidden = !sym;
  }
}

function syncScenarioChipsUI() {
  if (!dom.portfolioScenarioChips) return;
  var lang = activePromptLang();
  var chips = dom.portfolioScenarioChips.querySelectorAll("[data-portfolio-scenario]");
  for (var i = 0; i < chips.length; i++) {
    var chip = chips[i];
    var key = chip.getAttribute("data-portfolio-scenario");
    var active = Boolean(key && key === state.portfolioScenarioKey);
    chip.classList.toggle("is-active", active);
    chip.setAttribute("aria-pressed", active ? "true" : "false");
    if (key && PORTFOLIO_SCENARIO_PRESETS[key]) {
      var loc = PORTFOLIO_SCENARIO_PRESETS[key][lang] || PORTFOLIO_SCENARIO_PRESETS[key].en;
      chip.textContent = loc.label;
    }
  }
}

function syncFilterButtonsUI() {
  if (dom.portfolioFilterGroup) {
    var btns = dom.portfolioFilterGroup.querySelectorAll("[data-portfolio-filter]");
    for (var i = 0; i < btns.length; i++) {
      var btn = btns[i];
      var match = btn.getAttribute("data-portfolio-filter") === state.portfolioFilter;
      btn.classList.toggle("active", match);
      btn.setAttribute("aria-pressed", match ? "true" : "false");
    }
  }
}

function syncExpandAllButtonUI() {
  if (!dom.portfolioExpandAllBtn) return;
  var groups =
    state.portfolioData && state.portfolioData.report && state.portfolioData.report.groups
      ? state.portfolioData.report.groups
      : [];
  var allExpanded =
    groups.length > 0 &&
    groups.every(function (g) {
      return Boolean(state.portfolioExpandedGroups[g.underlying]);
    });
  dom.portfolioExpandAllBtn.textContent = allExpanded ? "Collapse All" : "Expand All";
}

function updatePromptStats(text) {
  if (!dom.portfolioPromptStats) return;
  var words = countPromptWords(text);
  var tokens = estimatePromptTokens(text);
  var langBadge = activePromptLang().toUpperCase();
  dom.portfolioPromptStats.textContent =
    "~" + words + " words \u2022 ~" + tokens + " tokens \u2022 " + langBadge;
}

function syncManualEditIndicators() {
  var isDirty = Boolean(state.portfolioPromptDirty || state.portfolioPromptEdited);
  state.portfolioPromptDirty = isDirty;
  state.portfolioPromptEdited = isDirty;
  if (dom.portfolioPromptEditHint) {
    dom.portfolioPromptEditHint.hidden = !isDirty;
  }
  if (dom.portfolioPromptResetEditBtn) {
    dom.portfolioPromptResetEditBtn.hidden = !isDirty;
  }
  if (!isDirty) {
    clearPortfolioPromptStaleBadge();
  }
}

function refreshPromptPreview(forceSync) {
  var report = state.portfolioReport || (state.portfolioData ? state.portfolioData.report : null);
  var generated = buildPortfolioAiPrompt(report, {
    question: state.portfolioQuestion,
    scenarioKey: state.portfolioScenarioKey,
    focusUnderlying: state.portfolioFocusUnderlying,
    focusLegKey: state.portfolioFocusLegKey,
    includePositions: state.portfolioCtxPositions,
    includeCampaigns: state.portfolioCtxCampaigns,
    includeCachedChain: state.portfolioCtxChain,
    ledgerReport: state.ledgerData ? state.ledgerData.report : null,
    lang: activePromptLang(),
  });
  state.portfolioPromptLastGenerated = generated;

  if (forceSync) {
    state.portfolioPromptEdited = false;
    state.portfolioPromptDirty = false;
  }
  var isDirty = Boolean(state.portfolioPromptDirty || state.portfolioPromptEdited);
  if (!isDirty && dom.portfolioPromptPreview) {
    dom.portfolioPromptPreview.value = generated;
  }
  syncManualEditIndicators();
  var activeText =
    dom.portfolioPromptPreview && isDirty
      ? dom.portfolioPromptPreview.value
      : generated;
  updatePromptStats(activeText);
}

function renderPortfolioAll(payload) {
  if (!payload || !payload.report) return;
  state.portfolioData = payload;
  var report = payload.report;
  state.portfolioReport = report;
  renderPortfolioStatusBadge(payload);
  renderPortfolioKpis(report, state.portfolioTickDirections);
  renderPortfolioRiskRadar(report);
  renderPortfolioHoldingsTable(report, Boolean(payload.gateway_sync_enabled), {
    tickDirections: state.portfolioTickDirections,
    overflowKeys: state.portfolioOverflowKeys,
  });
  syncExpandAllButtonUI();
  syncFilterButtonsUI();
  syncFocusBarUI();
  syncScenarioChipsUI();
  refreshPromptPreview(false);
}

export async function loadPortfolioStanding() {
  var seq = ++portfolioLoadSeq;
  try {
    var res = await apiJson("/api/portfolio");
    if (seq !== portfolioLoadSeq) return null;
    if (res.ok && res.body) {
      renderPortfolioAll(res.body);
      return res.body;
    }
    var msg = extractApiErrorMessage(
      res.body,
      res.textSnippet || "Unable to load account standing."
    );
    showBanner("warn", msg, {
      phase: "PORTFOLIO_LOAD",
      status: res.status,
      errorCode: res.body && res.body.error_code,
      elapsedMs: res.elapsedMs,
    });
  } catch (err) {
    if (seq !== portfolioLoadSeq) return null;
    showBanner("warn", "Unable to fetch portfolio standing.", {
      phase: "PORTFOLIO_LOAD",
      detail: err && err.message ? err.message : String(err || ""),
    });
  }
  return null;
}

export async function syncPortfolioStanding() {
  if (state.portfolioBusy) return;
  setPortfolioBusy(true, "sync");
  try {
    var res = await apiJson("/api/portfolio/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      timeoutMs: 60000,
      body: JSON.stringify({ refresh_marks: true }),
    });
    if (res.ok && res.body) {
      var b = res.body;
      var payload = {
        report: b.report,
        gateway_sync_enabled: true,
        last_account_sync_at: b.account_synced ? b.synced_at : null,
        last_positions_sync_at: b.synced_at,
      };
      renderPortfolioAll(payload);
      var msg =
        "Synced account standing: " +
        b.positions_count +
        " position(s), " +
        b.marks_refreshed +
        " mark(s) refreshed.";
      if (b.notices && b.notices.length) {
        msg += " " + b.notices.join(" ");
      }
      showBanner("info", msg, {
        phase: "PORTFOLIO_SYNC",
        elapsedMs: res.elapsedMs,
      });
      await loadLedger();
      await fetchStatus();
      return;
    }
    var tone = res.status === 503 || res.status === 422 || res.status === 409 ? "warn" : "error";
    if (res.status === 503) {
      await fetchStatus();
    }
    var errMsg = extractApiErrorMessage(res.body, res.textSnippet || "Account standing sync failed.");
    showBanner(tone, errMsg, {
      phase: "PORTFOLIO_SYNC",
      status: res.status,
      errorCode: res.body && res.body.error_code,
      elapsedMs: res.elapsedMs,
      rawBody: res.textSnippet,
    });
  } catch (err) {
    await fetchStatus();
    showBanner(
      "error",
      "Account standing sync failed: " + (err && err.message ? err.message : String(err || "")),
      { phase: "PORTFOLIO_SYNC" }
    );
  } finally {
    setPortfolioBusy(false, "");
    document.dispatchEvent(new Event("ibkr:lock-released"));
  }
}

async function refreshPortfolioMarks() {
  if (state.portfolioBusy) return;
  setPortfolioBusy(true, "marks");
  try {
    var res = await apiJson("/api/ledger/mtm", {
      method: "POST",
      timeoutMs: 45000,
    });
    if (res.ok && res.body) {
      var b = res.body;
      var msg =
        "Refreshed live marks for " +
        b.refreshed_count +
        " open position(s)" +
        (b.skipped_count ? " (" + b.skipped_count + " skipped)" : "") +
        ".";
      if (b.notices && b.notices.length) {
        msg += " " + b.notices.join(" ");
      }
      showBanner("info", msg, {
        phase: "PORTFOLIO_MARKS",
        elapsedMs: res.elapsedMs,
      });
      await loadPortfolioStanding();
      await loadLedger();
      await fetchStatus();
      return;
    }
    var tone = res.status === 503 || res.status === 409 ? "warn" : "error";
    if (res.status === 503) {
      await fetchStatus();
    }
    var errMsg = extractApiErrorMessage(res.body, res.textSnippet || "Live mark refresh failed.");
    showBanner(tone, errMsg, {
      phase: "PORTFOLIO_MARKS",
      status: res.status,
      errorCode: res.body && res.body.error_code,
      elapsedMs: res.elapsedMs,
    });
  } catch (err) {
    await fetchStatus();
    showBanner(
      "warn",
      "Live mark refresh error: " + (err && err.message ? err.message : String(err || "")),
      { phase: "PORTFOLIO_MARKS" }
    );
  } finally {
    setPortfolioBusy(false, "");
    document.dispatchEvent(new Event("ibkr:lock-released"));
  }
}

function setFocusTarget(underlying, legKey) {
  state.portfolioFocusUnderlying = underlying ? String(underlying).trim().toUpperCase() : "";
  state.portfolioFocusLegKey = legKey ? String(legKey).trim() : "";
  if (state.portfolioFocusUnderlying) {
    state.portfolioExpandedGroups[state.portfolioFocusUnderlying] = true;
  }
  syncFocusBarUI();
  if (state.portfolioData && state.portfolioData.report) {
    renderPortfolioHoldingsTable(
      state.portfolioData.report,
      Boolean(state.portfolioData.gateway_sync_enabled)
    );
  }
  refreshPromptPreview(false);
}

function resetPromptStudio() {
  state.portfolioFocusUnderlying = "";
  state.portfolioFocusLegKey = "";
  state.portfolioScenarioKey = "";
  state.portfolioQuestion = "";
  state.portfolioCtxPositions = true;
  state.portfolioCtxCampaigns = true;
  state.portfolioCtxChain = true;
  state.portfolioPromptEdited = false;
  state.portfolioPromptDirty = false;

  if (dom.portfolioPromptQuestion) dom.portfolioPromptQuestion.value = "";
  if (dom.portfolioCtxPositions) dom.portfolioCtxPositions.checked = true;
  if (dom.portfolioCtxCampaigns) dom.portfolioCtxCampaigns.checked = true;
  if (dom.portfolioCtxChain) dom.portfolioCtxChain.checked = true;

  syncFocusBarUI();
  syncScenarioChipsUI();
  if (state.portfolioData && state.portfolioData.report) {
    renderPortfolioHoldingsTable(
      state.portfolioData.report,
      Boolean(state.portfolioData.gateway_sync_enabled)
    );
  }
  refreshPromptPreview(true);
}

function bindPortfolioEvents() {
  if (dom.portfolioSyncBtn) {
    dom.portfolioSyncBtn.addEventListener("click", syncPortfolioStanding);
  }
  if (dom.portfolioRefreshMarksBtn) {
    dom.portfolioRefreshMarksBtn.addEventListener("click", refreshPortfolioMarks);
  }
  if (dom.portfolioCollapseBtn && dom.portfolioCard) {
    dom.portfolioCollapseBtn.addEventListener("click", function () {
      state.portfolioCollapsed = !state.portfolioCollapsed;
      dom.portfolioCard.classList.toggle("is-collapsed", state.portfolioCollapsed);
      if (dom.portfolioBody) dom.portfolioBody.hidden = state.portfolioCollapsed;
      dom.portfolioCollapseBtn.setAttribute(
        "aria-expanded",
        state.portfolioCollapsed ? "false" : "true"
      );
      dom.portfolioCollapseBtn.textContent = state.portfolioCollapsed ? "Expand" : "Collapse";
      if (state.portfolioCollapsed) {
        pausePortfolioLiveStream();
      } else {
        resumePortfolioLiveStreamIfWanted();
      }
    });
  }

  if (dom.portfolioSearchInput) {
    dom.portfolioSearchInput.addEventListener("input", function () {
      state.portfolioSearchQuery = String(dom.portfolioSearchInput.value || "");
      if (state.portfolioData && state.portfolioData.report) {
        renderPortfolioHoldingsTable(
          state.portfolioData.report,
          Boolean(state.portfolioData.gateway_sync_enabled)
        );
      }
    });
  }

  if (dom.portfolioFilterGroup) {
    dom.portfolioFilterGroup.addEventListener("click", function (ev) {
      var btn =
        ev.target && ev.target.closest ? ev.target.closest("[data-portfolio-filter]") : null;
      if (!btn) return;
      var nextFilter = btn.getAttribute("data-portfolio-filter") || "ALL";
      if (nextFilter === state.portfolioFilter) return;
      state.portfolioFilter = nextFilter;
      syncFilterButtonsUI();
      if (state.portfolioData && state.portfolioData.report) {
        renderPortfolioHoldingsTable(
          state.portfolioData.report,
          Boolean(state.portfolioData.gateway_sync_enabled)
        );
      }
    });
  }

  if (dom.portfolioExpandAllBtn) {
    dom.portfolioExpandAllBtn.addEventListener("click", function () {
      var groups =
        state.portfolioData && state.portfolioData.report && state.portfolioData.report.groups
          ? state.portfolioData.report.groups
          : [];
      if (!groups.length) return;
      var allOpen = groups.every(function (g) {
        return Boolean(state.portfolioExpandedGroups[g.underlying]);
      });
      var nextMap = {};
      if (!allOpen) {
        for (var i = 0; i < groups.length; i++) {
          nextMap[groups[i].underlying] = true;
        }
      }
      state.portfolioExpandedGroups = nextMap;
      syncExpandAllButtonUI();
      renderPortfolioHoldingsTable(
        state.portfolioData.report,
        Boolean(state.portfolioData.gateway_sync_enabled)
      );
    });
  }

  if (dom.portfolioHoldingsBody) {
    dom.portfolioHoldingsBody.addEventListener("click", function (ev) {
      var deskBtn =
        ev.target && ev.target.closest ? ev.target.closest("[data-portfolio-desk-ticker]") : null;
      if (deskBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        var deskTicker = deskBtn.getAttribute("data-portfolio-desk-ticker");
        if (deskTicker) {
          ensurePanelVisible("walls");
          loadChain(deskTicker, "");
        }
        return;
      }

      var askBtn =
        ev.target && ev.target.closest
          ? ev.target.closest("[data-portfolio-ask-underlying]")
          : null;
      if (askBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        setFocusTarget(
          askBtn.getAttribute("data-portfolio-ask-underlying") || "",
          askBtn.getAttribute("data-portfolio-ask-leg") || ""
        );
        if (dom.portfolioPromptQuestion && typeof dom.portfolioPromptQuestion.focus === "function") {
          dom.portfolioPromptQuestion.focus();
        }
        return;
      }

      var toggleBtn =
        ev.target && ev.target.closest
          ? ev.target.closest("[data-portfolio-group-toggle]")
          : null;
      var row =
        ev.target && ev.target.closest ? ev.target.closest("[data-portfolio-group-row]") : null;
      var sym = toggleBtn
        ? toggleBtn.getAttribute("data-portfolio-group-toggle")
        : row
          ? row.getAttribute("data-portfolio-group-row")
          : "";
      if (sym) {
        if (state.portfolioExpandedGroups[sym]) {
          delete state.portfolioExpandedGroups[sym];
        } else {
          state.portfolioExpandedGroups[sym] = true;
        }
        syncExpandAllButtonUI();
        if (state.portfolioData && state.portfolioData.report) {
          renderPortfolioHoldingsTable(
            state.portfolioData.report,
            Boolean(state.portfolioData.gateway_sync_enabled)
          );
        }
      }
    });
  }

  if (dom.portfolioPromptFocusClear) {
    dom.portfolioPromptFocusClear.addEventListener("click", function () {
      setFocusTarget("", "");
    });
  }

  if (dom.portfolioScenarioChips) {
    dom.portfolioScenarioChips.addEventListener("click", function (ev) {
      var chip =
        ev.target && ev.target.closest ? ev.target.closest("[data-portfolio-scenario]") : null;
      if (!chip) return;
      var key = chip.getAttribute("data-portfolio-scenario");
      if (!key || !PORTFOLIO_SCENARIO_PRESETS[key]) return;
      state.portfolioScenarioKey = key;
      var lang = activePromptLang();
      var qText = (PORTFOLIO_SCENARIO_PRESETS[key][lang] || PORTFOLIO_SCENARIO_PRESETS[key].en)
        .question;
      state.portfolioQuestion = qText;
      if (dom.portfolioPromptQuestion) {
        dom.portfolioPromptQuestion.value = qText;
      }
      syncScenarioChipsUI();
      refreshPromptPreview(false);
    });
  }

  if (dom.portfolioPromptQuestion) {
    dom.portfolioPromptQuestion.addEventListener("input", function () {
      state.portfolioQuestion = String(dom.portfolioPromptQuestion.value || "");
      refreshPromptPreview(false);
    });
  }

  function wireCtxCheckbox(el, stateKey) {
    if (!el) return;
    el.addEventListener("change", function () {
      state[stateKey] = Boolean(el.checked);
      refreshPromptPreview(false);
    });
  }
  wireCtxCheckbox(dom.portfolioCtxPositions, "portfolioCtxPositions");
  wireCtxCheckbox(dom.portfolioCtxCampaigns, "portfolioCtxCampaigns");
  wireCtxCheckbox(dom.portfolioCtxChain, "portfolioCtxChain");

  if (dom.portfolioPromptPreview) {
    dom.portfolioPromptPreview.addEventListener("input", function () {
      var current = String(dom.portfolioPromptPreview.value || "");
      var dirty = current !== state.portfolioPromptLastGenerated;
      state.portfolioPromptEdited = dirty;
      state.portfolioPromptDirty = dirty;
      syncManualEditIndicators();
      updatePromptStats(current);
    });
  }

  if (dom.portfolioPromptResetEditBtn) {
    dom.portfolioPromptResetEditBtn.addEventListener("click", function () {
      refreshPromptPreview(true);
    });
  }

  if (dom.portfolioPromptResetBtn) {
    dom.portfolioPromptResetBtn.addEventListener("click", resetPromptStudio);
  }

  if (dom.portfolioCopyPromptBtn) {
    dom.portfolioCopyPromptBtn.addEventListener("click", function () {
      var promptText =
        dom.portfolioPromptPreview && dom.portfolioPromptPreview.value
          ? dom.portfolioPromptPreview.value
          : state.portfolioPromptLastGenerated || "";
      if (!promptText) {
        refreshPromptPreview(true);
        promptText = state.portfolioPromptLastGenerated || "";
      }
      copyTextToClipboard(promptText)
        .then(function () {
          if (dom.portfolioCopyPromptBtn) {
            dom.portfolioCopyPromptBtn.classList.add("is-copied");
            window.setTimeout(function () {
              if (dom.portfolioCopyPromptBtn) {
                dom.portfolioCopyPromptBtn.classList.remove("is-copied");
              }
            }, 1800);
          }
          var langLabel = activePromptLang() === "pl" ? "Polish" : "English";
          showBanner(
            "success",
            "Copied " + langLabel + " AI Portfolio Advisor prompt to clipboard."
          );
        })
        .catch(function (err) {
          showBanner(
            "error",
            "Could not copy prompt to clipboard: " + (err && err.message ? err.message : err)
          );
        });
    });
  }

  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("ibkr:ledger-updated", function () {
      loadPortfolioStanding();
    });
    window.addEventListener("ibkr:ai-lang-changed", function () {
      if (state.portfolioScenarioKey && PORTFOLIO_SCENARIO_PRESETS[state.portfolioScenarioKey]) {
        var lang = activePromptLang();
        var preset = PORTFOLIO_SCENARIO_PRESETS[state.portfolioScenarioKey];
        var nextQ = (preset[lang] || preset.en).question;
        var prevEn = preset.en.question;
        var prevPl = preset.pl.question;
        if (
          !state.portfolioQuestion ||
          state.portfolioQuestion === prevEn ||
          state.portfolioQuestion === prevPl
        ) {
          state.portfolioQuestion = nextQ;
          if (dom.portfolioPromptQuestion) {
            dom.portfolioPromptQuestion.value = nextQ;
          }
        }
      }
      syncScenarioChipsUI();
      refreshPromptPreview(false);
    });
  }
}

registerPanelLifecycle("portfolio_advisor", {
  onShow: function () {
    if (!state.portfolioData) {
      loadPortfolioStanding();
    } else {
      refreshPromptPreview(false);
    }
    resumePortfolioLiveStreamIfWanted();
  },
  onHide: function () {
    pausePortfolioLiveStream();
  },
});

export function initPortfolioAdvisor() {
  portfolioSplitCtrl.init();
  syncFilterButtonsUI();
  syncFocusBarUI();
  syncScenarioChipsUI();
  bindPortfolioEvents();
  initPortfolioLiveStream();
  refreshPromptPreview(true);
  loadPortfolioStanding();
}
