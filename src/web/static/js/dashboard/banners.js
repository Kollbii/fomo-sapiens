/* IBKR Options Analyzer dashboard — Status / alert banner rendering and deduplication. */

import { dom, state } from "./state.js";
import { escapeHtml } from "./format.js";

function formatBannerClock(dateObj) {
  var d = dateObj || new Date();
  var hh = String(d.getHours()).padStart(2, "0");
  var mm = String(d.getMinutes()).padStart(2, "0");
  var ss = String(d.getSeconds()).padStart(2, "0");
  return hh + ":" + mm + ":" + ss;
}

export function clearAlertBanner() {
  if (state.bannerFreshTimer) {
    window.clearTimeout(state.bannerFreshTimer);
    state.bannerFreshTimer = null;
  }
  state.activeBannerKey = "";
  state.activeBannerCount = 0;
  if (!dom.alertBanner) return;
  dom.alertBanner.hidden = true;
  dom.alertBanner.className = "alert-banner";
  dom.alertBanner.innerHTML = "";
}

export function showBanner(kind, message, meta) {
  if (!dom.alertBanner) return;
  if (!message) {
    clearAlertBanner();
    return;
  }
  var tone = kind || "info";
  var m = meta && typeof meta === "object" ? meta : {};
  state.bannerSeq += 1;
  var clockStr = formatBannerClock(new Date());
  var dedupKey = [
    tone,
    String(message),
    m.phase || "",
    m.status !== undefined && m.status !== null ? String(m.status) : "",
    m.ticker || "",
  ].join("|");

  var wasVisible = !dom.alertBanner.hidden;
  if (wasVisible && state.activeBannerKey === dedupKey) {
    state.activeBannerCount += 1;
  } else {
    state.activeBannerKey = dedupKey;
    state.activeBannerCount = 1;
  }

  var chips = [];
  var tickerLabel = m.ticker || (tone === "error" || tone === "warn" ? state.ticker : "");
  if (tickerLabel) chips.push(String(tickerLabel));
  if (m.pullScope) chips.push(String(m.pullScope));
  if (m.phase) chips.push(String(m.phase));
  if (m.status !== undefined && m.status !== null && m.status !== "") {
    chips.push("HTTP " + String(m.status));
  }
  if (m.errorCode) chips.push(String(m.errorCode));
  if (m.elapsedMs !== undefined && m.elapsedMs !== null && !Number.isNaN(Number(m.elapsedMs))) {
    chips.push(Math.round(Number(m.elapsedMs)) + " ms");
  }

  var chipsHtml = "";
  for (var i = 0; i < chips.length; i++) {
    chipsHtml += '<span class="alert-banner-chip">' + escapeHtml(chips[i]) + "</span>";
  }
  var repeatHtml =
    state.activeBannerCount > 1
      ? '<span class="alert-banner-badge">\u00D7' +
        state.activeBannerCount +
        " \u2022 last " +
        clockStr +
        "</span>"
      : "";

  var techParts = [];
  if (m.detail) techParts.push(String(m.detail));
  if (m.rawBody && String(m.rawBody) !== String(m.detail || "")) {
    techParts.push("Response snippet: " + String(m.rawBody));
  }
  var techText = techParts.join("\n").trim();

  dom.alertBanner.setAttribute("role", tone === "error" || tone === "warn" ? "alert" : "status");
  dom.alertBanner.className = "alert-banner alert-banner--" + tone;
  dom.alertBanner.innerHTML =
    '<div class="alert-banner-main">' +
    '<div class="alert-banner-head">' +
    '<span class="alert-banner-badge">#' +
    state.bannerSeq +
    " \u2022 " +
    clockStr +
    "</span>" +
    repeatHtml +
    chipsHtml +
    "</div>" +
    '<div class="alert-banner-msg">' +
    escapeHtml(message) +
    "</div>" +
    (m.hint ? '<div class="alert-banner-hint">' + escapeHtml(m.hint) + "</div>" : "") +
    (techText
      ? '<details class="alert-banner-details"><summary>Technical details</summary><pre class="alert-banner-tech">' +
        escapeHtml(techText) +
        "</pre></details>"
      : "") +
    "</div>" +
    '<div class="alert-banner-actions">' +
    '<button type="button" id="alert-banner-close" class="alert-banner-close" aria-label="Dismiss alert" title="Dismiss alert">\u00D7</button>' +
    "</div>";

  dom.alertBanner.hidden = false;
  dom.alertBanner.classList.remove("is-fresh");
  try {
    void dom.alertBanner.offsetWidth;
  } catch (_err) {
    /* ignore layout read errors in non-DOM test envs */
  }
  dom.alertBanner.classList.add("is-fresh");
  if (state.bannerFreshTimer) {
    window.clearTimeout(state.bannerFreshTimer);
  }
  state.bannerFreshTimer = window.setTimeout(function () {
    state.bannerFreshTimer = null;
    if (dom.alertBanner) {
      dom.alertBanner.classList.remove("is-fresh");
    }
  }, 750);
}
