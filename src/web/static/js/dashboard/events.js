/* IBKR Options Analyzer dashboard — Top-level DOM event binder orchestrating domain event modules. */

import { state } from "./state.js";
import { stopCorridorStream } from "./corridor.js";
import { wireSnapshotPicker } from "./snapshots.js";
import { bindBacktestEvents } from "./backtest.js";
import { wireWatchlist } from "./watchlist.js";
import { wireWorkspaceControls } from "./workspace.js";
import { bindControlEvents } from "./events_controls.js";
import { bindStrategyCorridorEvents } from "./events_strategy_corridor.js";
import { bindLedgerEvents } from "./events_ledger.js";

export { handleKpiRibbonAction } from "./events_controls.js";

export function bindEvents() {
  bindControlEvents();
  wireSnapshotPicker();
  bindBacktestEvents();
  wireWatchlist();
  wireWorkspaceControls();
  bindStrategyCorridorEvents();
  bindLedgerEvents();

  window.addEventListener("pagehide", function () {
    if (state.corridorStreaming || state.corridorStreamSource) {
      if (navigator.sendBeacon) {
        navigator.sendBeacon("/api/corridor/stop");
      }
      stopCorridorStream({ silent: true, skipRemoteStop: true });
    }
  });
}
