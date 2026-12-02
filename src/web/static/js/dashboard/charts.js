/* IBKR Options Analyzer dashboard — Public barrel for Plotly multi-DTE charts & walls helpers. */

export {
  baseLayout,
  makeVerticalMarker,
  purgeCharts,
  renderAnomaliesChart,
  renderCorridorEmptyPlaceholder,
  renderGreeksChart,
  renderIvSmileChart,
  renderStrategyEmptyPlaceholder,
} from "./charts_secondary.js";
export {
  appendDteBucketOptions,
  populateWallsDteFilter,
  renderWallsChart,
  restoreWallsPreferences,
  syncWallsSplitCheckboxState,
} from "./charts_walls.js";
