/* IBKR Options Analyzer dashboard — DOM event bindings for Strategy Lab and Wall Corridor. */

import {
  STRATEGY_AUTO_POPULATE_KEY,
  dom,
  state,
} from "./state.js";
import {
  syncAutoFollowOptionLabels,
  writePref,
} from "./helpers.js";
import { updateUiSettings } from "./settings_store.js";
import {
  addCustomStrategyLegRow,
  autoBuildStrategy,
  buildSeedLegsFromChain,
  evaluateStrategyRequest,
  maybeAutoPopulateStrategy,
  renderStrategyLegsTable,
  renderStrategySlidersMax,
  resetStrategyEvaluationUI,
  setActiveStrategyPresetUI,
} from "./strategy_lab.js";
import {
  refreshCorridorQuotesOneShot,
  startCorridorStream,
  stopCorridorStream,
  syncCorridorWithStrategy,
} from "./corridor.js";

export function bindStrategyCorridorEvents() {
  if (dom.strategyPresetPills) {
    dom.strategyPresetPills.addEventListener("click", function (ev) {
      var btn =
        ev.target && ev.target.closest ? ev.target.closest("[data-strategy-preset]") : null;
      if (!btn) return;
      var preset = btn.getAttribute("data-strategy-preset") || "BULL_PUT_SPREAD";
      setActiveStrategyPresetUI(preset);
      if (preset === "CUSTOM") {
        if (!state.strategyLegs.length && state.chainData) {
          state.strategyLegs = buildSeedLegsFromChain(state.chainData);
          renderStrategyLegsTable();
        }
        if (dom.strategyRationale) {
          dom.strategyRationale.textContent =
            "Custom leg builder active. Edit strikes/rights below and click Evaluate / Re-Price.";
        }
        syncCorridorWithStrategy();
        return;
      }
      autoBuildStrategy(preset);
    });
  }

  if (dom.strategyAutoBuildBtn) {
    dom.strategyAutoBuildBtn.addEventListener("click", function () {
      autoBuildStrategy(state.strategyKind);
    });
  }

  if (dom.strategyEvaluateBtn) {
    dom.strategyEvaluateBtn.addEventListener("click", function () {
      evaluateStrategyRequest();
    });
  }

  if (dom.strategyAddLegBtn) {
    dom.strategyAddLegBtn.addEventListener("click", function () {
      addCustomStrategyLegRow();
    });
  }

  if (dom.strategyExpirySelect) {
    dom.strategyExpirySelect.addEventListener("change", function () {
      if (!state.chainData) return;
      syncAutoFollowOptionLabels(state.chainData);
      if (state.strategyKind !== "CUSTOM" || !state.strategyLegs.length) {
        autoBuildStrategy(state.strategyKind, { silent: true });
      }
      syncCorridorWithStrategy();
    });
  }

  if (dom.strategyAutoPopulate) {
    dom.strategyAutoPopulate.addEventListener("change", function () {
      var enabled = Boolean(dom.strategyAutoPopulate.checked);
      writePref(STRATEGY_AUTO_POPULATE_KEY, enabled ? "true" : "false");
      updateUiSettings({ strategyAutoPopulate: enabled });
      if (
        dom.strategyAutoPopulate.checked &&
        state.chainData &&
        !state.strategyEvaluation &&
        !state.strategyBusy
      ) {
        maybeAutoPopulateStrategy(state.chainData);
      }
    });
  }

  if (dom.strategyResetBtn) {
    dom.strategyResetBtn.addEventListener("click", function () {
      resetStrategyEvaluationUI(true);
    });
  }

  if (dom.strategyDaysSlider) {
    dom.strategyDaysSlider.addEventListener("input", function () {
      renderStrategySlidersMax(dom.strategyDaysSlider.max);
    });
    dom.strategyDaysSlider.addEventListener("change", function () {
      renderStrategySlidersMax(dom.strategyDaysSlider.max);
      if (state.chainData && state.strategyLegs.length) {
        evaluateStrategyRequest();
      }
    });
  }

  if (dom.strategyIvSlider) {
    dom.strategyIvSlider.addEventListener("input", function () {
      renderStrategySlidersMax(dom.strategyDaysSlider ? dom.strategyDaysSlider.max : 120);
    });
    dom.strategyIvSlider.addEventListener("change", function () {
      renderStrategySlidersMax(dom.strategyDaysSlider ? dom.strategyDaysSlider.max : 120);
      if (state.chainData && state.strategyLegs.length) {
        evaluateStrategyRequest();
      }
    });
  }

  function onCorridorControlChange() {
    if (state.corridorStreaming || state.corridorStreamSource) {
      stopCorridorStream({ silent: true });
    }
    if (state.chainData) {
      syncAutoFollowOptionLabels(state.chainData);
      syncCorridorWithStrategy({ forcePreview: true });
    }
  }

  if (dom.corridorExpirySelect) {
    dom.corridorExpirySelect.addEventListener("change", onCorridorControlChange);
  }
  if (dom.corridorWindowSelect) {
    dom.corridorWindowSelect.addEventListener("change", function () {
      state.corridorWindowUserSet = true;
      var parsedWin = parseInt(dom.corridorWindowSelect.value, 10);
      if (!Number.isNaN(parsedWin) && parsedWin >= 1) {
        updateUiSettings({ corridorWindow: parsedWin });
      }
      onCorridorControlChange();
    });
  }
  if (dom.corridorRefreshBtn) {
    dom.corridorRefreshBtn.addEventListener("click", refreshCorridorQuotesOneShot);
  }
  if (dom.corridorStreamToggle) {
    dom.corridorStreamToggle.addEventListener("change", function () {
      if (dom.corridorStreamToggle.checked) {
        startCorridorStream();
      } else {
        stopCorridorStream();
      }
    });
  }
  if (dom.corridorAutoReprice) {
    dom.corridorAutoReprice.addEventListener("change", function () {
      updateUiSettings({ corridorAutoReprice: Boolean(dom.corridorAutoReprice.checked) });
      if (
        dom.corridorAutoReprice.checked &&
        state.chainData &&
        state.strategyLegs.length &&
        state.corridorFrame &&
        (state.corridorStreaming || state.corridorFrame.mode !== "PREVIEW")
      ) {
        evaluateStrategyRequest({ silent: true });
      }
    });
  }
}
