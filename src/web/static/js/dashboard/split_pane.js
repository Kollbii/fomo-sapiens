/* IBKR Options Analyzer dashboard — Shared accessible split-pane resizer helper. */

import { readJsonPref, removePref, writeJsonPref } from "./settings_store.js";

export function clampSplitPct(pct, minPct, maxPct, defaultPct) {
  var num = Number(pct);
  if (!Number.isFinite(num)) return defaultPct;
  var clamped = Math.max(minPct, Math.min(maxPct, num));
  return Math.round(clamped * 10) / 10;
}

export function computeSplitPct(clientX, gridRect, minPct, maxPct, defaultPct) {
  if (!gridRect || !(gridRect.width > 0) || !Number.isFinite(Number(clientX))) {
    return defaultPct;
  }
  var raw = ((Number(clientX) - Number(gridRect.left || 0)) / Number(gridRect.width)) * 100;
  return clampSplitPct(raw, minPct, maxPct, defaultPct);
}

export function createSplitPaneController(cfg) {
  var defPct = cfg.defaultPct;
  var minPct = cfg.minPct;
  var maxPct = cfg.maxPct;

  function clamp(pct) {
    return clampSplitPct(pct, minPct, maxPct, defPct);
  }

  function compute(clientX, rect) {
    return computeSplitPct(clientX, rect, minPct, maxPct, defPct);
  }

  function readPref() {
    var parsed = readJsonPref(cfg.storageKey, null);
    if (parsed && typeof parsed === "object" && parsed.leftPct !== undefined) {
      return clamp(parsed.leftPct);
    }
    return defPct;
  }

  function writePref(pct) {
    var clamped = clamp(pct);
    writeJsonPref(cfg.storageKey, { leftPct: clamped });
    return clamped;
  }

  function clearPref() {
    removePref(cfg.storageKey);
  }

  function apply(pct) {
    var clamped = clamp(pct);
    cfg.setStatePct(clamped);
    var grid = cfg.getGrid();
    if (grid && grid.style) {
      if (typeof grid.style.setProperty === "function") {
        grid.style.setProperty(cfg.cssVar, clamped + "%");
      } else {
        grid.style[cfg.cssVar] = clamped + "%";
      }
    }
    var splitter = cfg.getSplitter();
    if (splitter) {
      splitter.setAttribute("aria-valuenow", String(Math.round(clamped)));
    }
    if (typeof cfg.onResize === "function") cfg.onResize();
    return clamped;
  }

  function init() {
    apply(readPref());

    var splitter = cfg.getSplitter();
    var grid = cfg.getGrid();
    if (!splitter || !grid) return;
    if (splitter.dataset && splitter.dataset[cfg.wiredFlag] === "1") return;
    if (splitter.dataset) splitter.dataset[cfg.wiredFlag] = "1";

    var dragState = null;

    splitter.addEventListener("pointerdown", function (ev) {
      if (ev.button !== undefined && ev.button !== 0) return;
      if (ev.preventDefault) ev.preventDefault();
      dragState = {
        pointerId: ev.pointerId,
        rect: grid.getBoundingClientRect ? grid.getBoundingClientRect() : null,
      };
      splitter.classList.add("is-dragging");
      grid.classList.add("is-dragging");
      if (splitter.setPointerCapture && ev.pointerId !== undefined) {
        try {
          splitter.setPointerCapture(ev.pointerId);
        } catch (_err) {
          /* ignore synthetic events */
        }
      }
    });

    splitter.addEventListener("pointermove", function (ev) {
      if (!dragState) return;
      if (
        ev.pointerId !== undefined &&
        dragState.pointerId !== undefined &&
        ev.pointerId !== dragState.pointerId
      ) {
        return;
      }
      var rect = grid.getBoundingClientRect ? grid.getBoundingClientRect() : dragState.rect;
      apply(compute(ev.clientX, rect));
    });

    function finishDrag(ev) {
      if (!dragState) return;
      if (
        ev &&
        ev.pointerId !== undefined &&
        dragState.pointerId !== undefined &&
        ev.pointerId !== dragState.pointerId
      ) {
        return;
      }
      var pid = dragState.pointerId;
      dragState = null;
      splitter.classList.remove("is-dragging");
      grid.classList.remove("is-dragging");
      if (splitter.releasePointerCapture && pid !== undefined) {
        try {
          if (!splitter.hasPointerCapture || splitter.hasPointerCapture(pid)) {
            splitter.releasePointerCapture(pid);
          }
        } catch (_err) {
          /* ignore */
        }
      }
      writePref(cfg.getStatePct());
      if (typeof cfg.onResize === "function") cfg.onResize();
    }

    splitter.addEventListener("pointerup", finishDrag);
    splitter.addEventListener("pointercancel", finishDrag);

    splitter.addEventListener("dblclick", function () {
      apply(defPct);
      clearPref();
    });

    splitter.addEventListener("keydown", function (ev) {
      var key = ev.key;
      var cur = cfg.getStatePct() || defPct;
      if (key === "ArrowLeft") {
        if (ev.preventDefault) ev.preventDefault();
        writePref(apply(cur - 2));
      } else if (key === "ArrowRight") {
        if (ev.preventDefault) ev.preventDefault();
        writePref(apply(cur + 2));
      } else if (key === "Home") {
        if (ev.preventDefault) ev.preventDefault();
        writePref(apply(minPct));
      } else if (key === "End") {
        if (ev.preventDefault) ev.preventDefault();
        writePref(apply(maxPct));
      } else if (key === "Enter" || key === " ") {
        if (ev.preventDefault) ev.preventDefault();
        apply(defPct);
        clearPref();
      }
    });
  }

  return {
    clamp: clamp,
    compute: compute,
    readPref: readPref,
    writePref: writePref,
    clearPref: clearPref,
    apply: apply,
    init: init,
  };
}
