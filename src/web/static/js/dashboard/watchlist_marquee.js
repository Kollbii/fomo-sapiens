/* IBKR Options Analyzer dashboard — Watchlist marquee drag, range selection & auto-scroll helpers. */

var MARQUEE_DRAG_THRESHOLD_PX = 5;
var MARQUEE_EDGE_ZONE_PX = 24;
var MARQUEE_MAX_SCROLL_STEP_PX = 12;

// ------------------------------------------------------------------ Pure Marquee & Range Helpers
export function clampPointToRect(x, y, width, height) {
  var maxW = Math.max(0, Number(width) || 0);
  var maxH = Math.max(0, Number(height) || 0);
  var cx = Number(x);
  var cy = Number(y);
  return {
    x: Math.max(0, Math.min(maxW, Number.isFinite(cx) ? cx : 0)),
    y: Math.max(0, Math.min(maxH, Number.isFinite(cy) ? cy : 0)),
  };
}

export function computeMarqueeRect(anchor, current, bounds) {
  var w = bounds ? bounds.width : 0;
  var h = bounds ? bounds.height : 0;
  var a = clampPointToRect(anchor ? anchor.x : 0, anchor ? anchor.y : 0, w, h);
  var c = clampPointToRect(current ? current.x : 0, current ? current.y : 0, w, h);
  var left = Math.min(a.x, c.x);
  var top = Math.min(a.y, c.y);
  var right = Math.max(a.x, c.x);
  var bottom = Math.max(a.y, c.y);
  return {
    left: left,
    top: top,
    right: right,
    bottom: bottom,
    width: right - left,
    height: bottom - top,
  };
}

export function rectsIntersect(a, b) {
  return Boolean(
    a &&
      b &&
      a.left < b.right &&
      a.right > b.left &&
      a.top < b.bottom &&
      a.bottom > b.top
  );
}

function clientToRowsPoint(clientX, clientY, rowsRect, scrollLeft, scrollTop) {
  var left = rowsRect ? Number(rowsRect.left) || 0 : 0;
  var top = rowsRect ? Number(rowsRect.top) || 0 : 0;
  return {
    x: (Number(clientX) || 0) - left + (Number(scrollLeft) || 0),
    y: (Number(clientY) || 0) - top + (Number(scrollTop) || 0),
  };
}

function marqueeLocalToClientRect(marqueeRect, rowsRect, scrollLeft, scrollTop) {
  var originX = (rowsRect ? Number(rowsRect.left) || 0 : 0) - (Number(scrollLeft) || 0);
  var originY = (rowsRect ? Number(rowsRect.top) || 0 : 0) - (Number(scrollTop) || 0);
  return {
    left: originX + marqueeRect.left,
    top: originY + marqueeRect.top,
    right: originX + marqueeRect.right,
    bottom: originY + marqueeRect.bottom,
  };
}

export function computeMarqueePreview(watchlist, preDragChecked, highlightedMap, additive) {
  var out = {};
  var list = Array.isArray(watchlist) ? watchlist : [];
  var pre = preDragChecked || {};
  var hi = highlightedMap || {};
  for (var i = 0; i < list.length; i++) {
    var sym = list[i];
    var base = Object.prototype.hasOwnProperty.call(pre, sym) ? Boolean(pre[sym]) : true;
    out[sym] = hi[sym] ? (additive ? true : !base) : base;
  }
  return out;
}

export function computeRangeSelection(watchlist, anchorSym, targetSym, checked, currentCheckedMap) {
  var list = Array.isArray(watchlist) ? watchlist : [];
  var cur = currentCheckedMap || {};
  var out = {};
  for (var i = 0; i < list.length; i++) {
    var sym = list[i];
    out[sym] = Object.prototype.hasOwnProperty.call(cur, sym) ? Boolean(cur[sym]) : true;
  }
  var i0 = anchorSym ? list.indexOf(anchorSym) : -1;
  var i1 = targetSym ? list.indexOf(targetSym) : -1;
  if (i1 === -1) return out;
  var val = Boolean(checked);
  if (i0 === -1) {
    out[targetSym] = val;
    return out;
  }
  var lo = Math.min(i0, i1);
  var hi = Math.max(i0, i1);
  for (var k = lo; k <= hi; k++) {
    out[list[k]] = val;
  }
  return out;
}

export function computeAutoScrollStep(clientY, panelRect, scrollTop, scrollHeight, clientHeight) {
  if (!panelRect) return 0;
  var sh = Number(scrollHeight) || 0;
  var ch = Number(clientHeight) || 0;
  if (sh <= ch) return 0;
  var st = Number(scrollTop) || 0;
  var y = Number(clientY);
  if (!Number.isFinite(y)) return 0;
  var maxScroll = Math.max(0, sh - ch);
  if (y < panelRect.top + MARQUEE_EDGE_ZONE_PX && st > 0) {
    var ratioUp = Math.min(1, (panelRect.top + MARQUEE_EDGE_ZONE_PX - y) / MARQUEE_EDGE_ZONE_PX);
    return -Math.max(1, Math.round(ratioUp * MARQUEE_MAX_SCROLL_STEP_PX));
  }
  if (y > panelRect.bottom - MARQUEE_EDGE_ZONE_PX && st < maxScroll) {
    var ratioDown = Math.min(
      1,
      (y - (panelRect.bottom - MARQUEE_EDGE_ZONE_PX)) / MARQUEE_EDGE_ZONE_PX
    );
    return Math.max(1, Math.round(ratioDown * MARQUEE_MAX_SCROLL_STEP_PX));
  }
  return 0;
}

// ------------------------------------------------------------------ Marquee Controller
export function createMarqueeController(cb) {
  var dragState = null;
  var activeDragCleanup = null;
  var lastCheckedAnchorSym = null;
  var suppressPostDragClick = false;
  var suppressPostDragCheckChange = false;
  var suppressPostDragTimer = null;
  var shiftHandledSym = null;
  var shiftHandledTimer = null;

  function clearPostDragSuppression() {
    if (suppressPostDragTimer) {
      window.clearTimeout(suppressPostDragTimer);
      suppressPostDragTimer = null;
    }
    suppressPostDragClick = false;
    suppressPostDragCheckChange = false;
  }

  function armPostDragSuppression() {
    clearPostDragSuppression();
    suppressPostDragClick = true;
    suppressPostDragTimer = window.setTimeout(function () {
      suppressPostDragTimer = null;
      suppressPostDragClick = false;
      suppressPostDragCheckChange = false;
    }, 0);
  }

  function consumePostDragClick(isCheckbox) {
    if (!suppressPostDragClick) return false;
    suppressPostDragClick = false;
    if (isCheckbox) {
      suppressPostDragCheckChange = true;
    }
    return true;
  }

  function clearShiftHandled() {
    if (shiftHandledTimer) {
      window.clearTimeout(shiftHandledTimer);
      shiftHandledTimer = null;
    }
    shiftHandledSym = null;
  }

  function snapshotPreDragChecked() {
    var list = cb.getWatchlist();
    var snap = {};
    for (var i = 0; i < list.length; i++) {
      var sym = list[i];
      snap[sym] = cb.isChecked(sym);
    }
    return snap;
  }

  function getRowsDimensions(rowsEl) {
    var rect = rowsEl && typeof rowsEl.getBoundingClientRect === "function"
      ? rowsEl.getBoundingClientRect()
      : { left: 0, top: 0, width: 0, height: 0, right: 0, bottom: 0 };
    var w = rowsEl && Number(rowsEl.clientWidth) > 0
      ? Number(rowsEl.clientWidth)
      : Number(rect.width) || 0;
    var h = rowsEl && Number(rowsEl.clientHeight) > 0
      ? Number(rowsEl.clientHeight)
      : Number(rect.height) || 0;
    return { rect: rect, width: w, height: h };
  }

  function stopAutoScrollLoop(ds) {
    if (!ds || !ds.rafId) return;
    var cancelRaf =
      (typeof window !== "undefined" && window.cancelAnimationFrame) ||
      globalThis.cancelAnimationFrame;
    if (typeof cancelRaf === "function") {
      cancelRaf(ds.rafId);
    }
    ds.rafId = null;
  }

  function detachDragListeners() {
    if (typeof activeDragCleanup === "function") {
      activeDragCleanup();
      activeDragCleanup = null;
    }
  }

  function teardownDragVisuals(ds) {
    stopAutoScrollLoop(ds);
    if (ds && ds.overlayEl) {
      if (typeof ds.overlayEl.remove === "function") {
        ds.overlayEl.remove();
      } else if (
        ds.overlayEl.parentNode &&
        typeof ds.overlayEl.parentNode.removeChild === "function"
      ) {
        ds.overlayEl.parentNode.removeChild(ds.overlayEl);
      }
    }
    var panel = cb.getPanel();
    if (panel) {
      panel.classList.remove("is-marquee-active", "is-marquee-dragging");
    }
    if (typeof document !== "undefined" && document.body && document.body.classList) {
      document.body.classList.remove("is-marquee-dragging");
    }
    var rowsEl = cb.getRowsEl();
    if (rowsEl) {
      var rowEls = rowsEl.querySelectorAll("[data-wl-row]");
      for (var i = 0; i < rowEls.length; i++) {
        rowEls[i].classList.remove("is-marquee");
      }
    }
  }

  function applyMarqueePreview(ds) {
    if (!ds || !ds.active) return;
    ds.previewChecked = computeMarqueePreview(
      cb.getWatchlist(),
      ds.preDragChecked,
      ds.highlighted,
      ds.additive
    );
    var rowsEl = cb.getRowsEl();
    if (rowsEl) {
      var rowEls = rowsEl.querySelectorAll("[data-wl-row]");
      for (var i = 0; i < rowEls.length; i++) {
        var li = rowEls[i];
        var sym = li.getAttribute("data-wl-row");
        var check = li.querySelector("[data-wl-check]");
        if (check && sym) {
          check.checked = Object.prototype.hasOwnProperty.call(ds.previewChecked, sym)
            ? Boolean(ds.previewChecked[sym])
            : cb.isChecked(sym);
        }
      }
    }
    cb.syncControls();
  }

  function updateMarqueeFrame() {
    var ds = dragState;
    var rowsEl = cb.getRowsEl();
    if (!ds || !ds.active || !rowsEl) return;

    var dims = getRowsDimensions(rowsEl);
    var curPoint = clientToRowsPoint(
      ds.lastClientX,
      ds.lastClientY,
      dims.rect,
      rowsEl.scrollLeft,
      rowsEl.scrollTop
    );
    var marqueeRect = computeMarqueeRect(
      ds.anchorPoint,
      curPoint,
      { width: dims.width, height: dims.height }
    );

    if (ds.overlayEl) {
      ds.overlayEl.style.left = marqueeRect.left + "px";
      ds.overlayEl.style.top = marqueeRect.top + "px";
      ds.overlayEl.style.width = marqueeRect.width + "px";
      ds.overlayEl.style.height = marqueeRect.height + "px";
    }

    var marqueeClientRect = marqueeLocalToClientRect(
      marqueeRect,
      dims.rect,
      rowsEl.scrollLeft,
      rowsEl.scrollTop
    );

    var highlighted = {};
    var rowEls = rowsEl.querySelectorAll("[data-wl-row]");
    for (var i = 0; i < rowEls.length; i++) {
      var li = rowEls[i];
      var sym = li.getAttribute("data-wl-row");
      if (!sym || typeof li.getBoundingClientRect !== "function") continue;
      var hit = rectsIntersect(marqueeClientRect, li.getBoundingClientRect());
      if (hit) highlighted[sym] = true;
      li.classList.toggle("is-marquee", hit);
    }

    ds.highlighted = highlighted;
    applyMarqueePreview(ds);
  }

  function scheduleAutoScrollLoop() {
    var ds = dragState;
    var panel = cb.getPanel();
    if (!ds || !ds.active || !panel || panel.hidden) {
      stopAutoScrollLoop(ds);
      return;
    }
    var stepDelta = computeAutoScrollStep(
      ds.lastClientY,
      typeof panel.getBoundingClientRect === "function" ? panel.getBoundingClientRect() : null,
      panel.scrollTop,
      panel.scrollHeight,
      panel.clientHeight
    );
    if (stepDelta === 0) {
      stopAutoScrollLoop(ds);
      return;
    }
    if (ds.rafId) return;
    var raf =
      (typeof window !== "undefined" && window.requestAnimationFrame) ||
      globalThis.requestAnimationFrame;
    if (typeof raf !== "function") return;

    function tick() {
      var cur = dragState;
      var p = cb.getPanel();
      if (!cur || !cur.active || !p || p.hidden) {
        if (cur) cur.rafId = null;
        return;
      }
      cur.rafId = null;
      var pRect = typeof p.getBoundingClientRect === "function" ? p.getBoundingClientRect() : null;
      var delta = computeAutoScrollStep(
        cur.lastClientY,
        pRect,
        p.scrollTop,
        p.scrollHeight,
        p.clientHeight
      );
      if (delta === 0) return;
      var maxScroll = Math.max(0, (Number(p.scrollHeight) || 0) - (Number(p.clientHeight) || 0));
      var prevTop = Number(p.scrollTop) || 0;
      var nextTop = Math.max(0, Math.min(maxScroll, prevTop + delta));
      if (nextTop !== prevTop) {
        p.scrollTop = nextTop;
        updateMarqueeFrame();
      }
      if (nextTop > 0 && nextTop < maxScroll) {
        cur.rafId = raf(tick);
      }
    }

    ds.rafId = raf(tick);
  }

  function cancelActiveDrag(opts) {
    var ds = dragState;
    if (!ds) return false;
    var wasActive = Boolean(ds.active);
    teardownDragVisuals(ds);
    if (wasActive && opts && opts.keepUntilMouseUp) {
      ds.active = false;
      ds.cancelled = true;
      ds.overlayEl = null;
      ds.highlighted = {};
      ds.previewChecked = {};
    } else {
      detachDragListeners();
      dragState = null;
    }
    if (wasActive) {
      cb.updateRows();
      cb.syncControls();
    }
    return wasActive;
  }

  function activateMarquee(ds) {
    ds.active = true;
    ds.preDragChecked = snapshotPreDragChecked();
    if (typeof window !== "undefined" && typeof window.getSelection === "function") {
      var sel = window.getSelection();
      if (sel && typeof sel.removeAllRanges === "function") sel.removeAllRanges();
    }
    var panel = cb.getPanel();
    if (panel) {
      panel.classList.add("is-marquee-active", "is-marquee-dragging");
    }
    if (typeof document !== "undefined" && document.body && document.body.classList) {
      document.body.classList.add("is-marquee-dragging");
    }
    var rowsEl = cb.getRowsEl();
    if (rowsEl) {
      var overlay = document.createElement("div");
      overlay.className = "wl-marquee";
      overlay.setAttribute("aria-hidden", "true");
      rowsEl.appendChild(overlay);
      ds.overlayEl = overlay;
    }
  }

  function attachDragListeners() {
    detachDragListeners();
    var panel = cb.getPanel();

    function onDragMove(ev) {
      var ds = dragState;
      if (!ds || ds.cancelled) return;
      if (!panel || panel.hidden) {
        cancelActiveDrag({ keepUntilMouseUp: false });
        return;
      }
      var cx = Number(ev.clientX);
      var cy = Number(ev.clientY);
      if (!Number.isFinite(cx)) cx = ds.lastClientX;
      if (!Number.isFinite(cy)) cy = ds.lastClientY;
      ds.lastClientX = cx;
      ds.lastClientY = cy;
      if (typeof ev.ctrlKey === "boolean" || typeof ev.metaKey === "boolean") {
        ds.additive = Boolean(ev.ctrlKey || ev.metaKey);
      }

      if (!ds.active) {
        if (Math.hypot(cx - ds.startClientX, cy - ds.startClientY) < MARQUEE_DRAG_THRESHOLD_PX) {
          return;
        }
        activateMarquee(ds);
      }
      if (typeof ev.preventDefault === "function") ev.preventDefault();
      updateMarqueeFrame();
      scheduleAutoScrollLoop();
    }

    function onDragUp(ev) {
      if (typeof ev.button === "number" && ev.button !== 0) return;
      var ds = dragState;
      if (!ds) {
        detachDragListeners();
        return;
      }
      if (ds.cancelled) {
        detachDragListeners();
        dragState = null;
        armPostDragSuppression();
        return;
      }
      if (!ds.active) {
        detachDragListeners();
        dragState = null;
        return;
      }

      if (typeof ev.ctrlKey === "boolean" || typeof ev.metaKey === "boolean") {
        ds.additive = Boolean(ev.ctrlKey || ev.metaKey);
      }
      var cx = Number(ev.clientX);
      var cy = Number(ev.clientY);
      if (Number.isFinite(cx) && Number.isFinite(cy)) {
        ds.lastClientX = cx;
        ds.lastClientY = cy;
      }
      updateMarqueeFrame();

      var finalChecked = computeMarqueePreview(
        cb.getWatchlist(),
        ds.preDragChecked,
        ds.highlighted,
        ds.additive
      );
      teardownDragVisuals(ds);
      detachDragListeners();
      dragState = null;
      cb.applyCheckedMap(finalChecked);
      armPostDragSuppression();
    }

    function onDragKeyDown(ev) {
      var ds = dragState;
      if (!ds || !ds.active) return;
      if (ev.key === "Escape") {
        if (typeof ev.preventDefault === "function") ev.preventDefault();
        cancelActiveDrag({ keepUntilMouseUp: true });
        return;
      }
      if (ev.key === "Control" || ev.key === "Meta") {
        ds.additive = true;
        applyMarqueePreview(ds);
      }
    }

    function onDragKeyUp(ev) {
      var ds = dragState;
      if (!ds || !ds.active) return;
      if (ev.key === "Control" || ev.key === "Meta") {
        ds.additive = Boolean(ev.ctrlKey || ev.metaKey);
        applyMarqueePreview(ds);
      }
    }

    function onDragBlur() {
      cancelActiveDrag({ keepUntilMouseUp: false });
    }

    function onPanelScroll() {
      if (dragState && dragState.active) {
        updateMarqueeFrame();
      }
    }

    document.addEventListener("mousemove", onDragMove);
    document.addEventListener("mouseup", onDragUp);
    document.addEventListener("keydown", onDragKeyDown);
    document.addEventListener("keyup", onDragKeyUp);
    if (typeof window.addEventListener === "function") {
      window.addEventListener("blur", onDragBlur);
    }
    if (panel) panel.addEventListener("scroll", onPanelScroll);

    activeDragCleanup = function () {
      if (typeof document.removeEventListener === "function") {
        document.removeEventListener("mousemove", onDragMove);
        document.removeEventListener("mouseup", onDragUp);
        document.removeEventListener("keydown", onDragKeyDown);
        document.removeEventListener("keyup", onDragKeyUp);
      }
      if (typeof window.removeEventListener === "function") {
        window.removeEventListener("blur", onDragBlur);
      }
      if (panel && typeof panel.removeEventListener === "function") {
        panel.removeEventListener("scroll", onPanelScroll);
      }
    };
  }

  return {
    isDragging: function () {
      return Boolean(dragState && dragState.active);
    },
    getOverlayEl: function () {
      return dragState && dragState.active ? dragState.overlayEl : null;
    },
    isHighlighted: function (sym) {
      return Boolean(dragState && dragState.active && dragState.highlighted && dragState.highlighted[sym]);
    },
    effectiveIsChecked: function (sym) {
      if (
        dragState &&
        dragState.active &&
        dragState.previewChecked &&
        Object.prototype.hasOwnProperty.call(dragState.previewChecked, sym)
      ) {
        return Boolean(dragState.previewChecked[sym]);
      }
      return cb.isChecked(sym);
    },
    effectiveSelectedCount: function (fallbackCount) {
      if (dragState && dragState.active) {
        var list = cb.getWatchlist();
        var count = 0;
        for (var i = 0; i < list.length; i++) {
          var sym = list[i];
          var chk = Object.prototype.hasOwnProperty.call(dragState.previewChecked || {}, sym)
            ? Boolean(dragState.previewChecked[sym])
            : cb.isChecked(sym);
          if (chk) count += 1;
        }
        return count;
      }
      return fallbackCount;
    },
    syncPreDragCheckedForSymbol: function (sym) {
      if (
        dragState &&
        dragState.active &&
        dragState.preDragChecked &&
        !Object.prototype.hasOwnProperty.call(dragState.preDragChecked, sym)
      ) {
        dragState.preDragChecked[sym] = cb.isChecked(sym);
      }
    },
    updateMarqueeFrame: updateMarqueeFrame,
    reset: function () {
      cancelActiveDrag({ keepUntilMouseUp: false });
      clearPostDragSuppression();
      clearShiftHandled();
      lastCheckedAnchorSym = null;
    },
    consumePostDragClick: consumePostDragClick,
    cancelActiveDrag: cancelActiveDrag,
    onRowsMouseDown: function (ev) {
      var panel = cb.getPanel();
      var rowsEl = cb.getRowsEl();
      var list = cb.getWatchlist();
      if (!panel || panel.hidden || !rowsEl) return;
      if (ev.button !== 0) return;
      if (!list.length) return;
      var t = ev.target instanceof Element ? ev.target : null;
      if (t && t.closest("[data-wl-remove]")) return;

      if (dragState && dragState.cancelled) {
        detachDragListeners();
        dragState = null;
      }
      clearPostDragSuppression();

      var dims = getRowsDimensions(rowsEl);
      var anchorPoint = clientToRowsPoint(
        ev.clientX,
        ev.clientY,
        dims.rect,
        rowsEl.scrollLeft,
        rowsEl.scrollTop
      );
      dragState = {
        active: false,
        cancelled: false,
        startClientX: Number(ev.clientX) || 0,
        startClientY: Number(ev.clientY) || 0,
        lastClientX: Number(ev.clientX) || 0,
        lastClientY: Number(ev.clientY) || 0,
        anchorPoint: clampPointToRect(anchorPoint.x, anchorPoint.y, dims.width, dims.height),
        preDragChecked: snapshotPreDragChecked(),
        highlighted: {},
        previewChecked: {},
        additive: Boolean(ev.ctrlKey || ev.metaKey),
        overlayEl: null,
        rafId: null,
      };
      attachDragListeners();
    },
    onRowsChange: function (ev) {
      var panel = cb.getPanel();
      var list = cb.getWatchlist();
      var t = ev.target instanceof Element ? ev.target : null;
      var sym = t ? t.getAttribute("data-wl-check") : null;
      if (!sym) return;
      if (dragState && dragState.active) {
        t.checked = Object.prototype.hasOwnProperty.call(dragState.previewChecked || {}, sym)
          ? Boolean(dragState.previewChecked[sym])
          : cb.isChecked(sym);
        return;
      }
      if (suppressPostDragCheckChange) {
        suppressPostDragCheckChange = false;
        t.checked = cb.isChecked(sym);
        return;
      }
      if (shiftHandledSym === sym) {
        clearShiftHandled();
        t.checked = cb.isChecked(sym);
        return;
      }
      if (
        panel &&
        !panel.hidden &&
        ev.shiftKey &&
        lastCheckedAnchorSym &&
        list.indexOf(lastCheckedAnchorSym) !== -1
      ) {
        var curMap = {};
        for (var i = 0; i < list.length; i++) {
          var s = list[i];
          curMap[s] = cb.isChecked(s);
        }
        cb.applyCheckedMap(
          computeRangeSelection(
            list,
            lastCheckedAnchorSym,
            sym,
            Boolean(t.checked),
            curMap
          )
        );
        return;
      }
      if (panel && !panel.hidden) {
        lastCheckedAnchorSym = sym;
      }
      cb.onSingleCheckToggle(sym, Boolean(t.checked));
    },
    handleRowsCheckClick: function (ev, checkInput) {
      var panel = cb.getPanel();
      var list = cb.getWatchlist();
      if (panel && !panel.hidden && ev.shiftKey) {
        var sym = checkInput.getAttribute("data-wl-check");
        if (sym) {
          var curChecked = cb.isChecked(sym);
          var targetChecked = checkInput.checked !== curChecked
            ? Boolean(checkInput.checked)
            : !curChecked;
          checkInput.checked = targetChecked;
          if (lastCheckedAnchorSym && list.indexOf(lastCheckedAnchorSym) !== -1) {
            var currentMap = {};
            for (var j = 0; j < list.length; j++) {
              var s2 = list[j];
              currentMap[s2] = cb.isChecked(s2);
            }
            cb.applyCheckedMap(
              computeRangeSelection(
                list,
                lastCheckedAnchorSym,
                sym,
                targetChecked,
                currentMap
              )
            );
            clearShiftHandled();
            shiftHandledSym = sym;
            shiftHandledTimer = window.setTimeout(clearShiftHandled, 0);
          }
        }
      }
    },
  };
}
