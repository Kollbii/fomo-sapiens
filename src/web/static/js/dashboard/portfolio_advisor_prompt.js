/* IBKR Options Analyzer dashboard — Pure, DOM-free AI Portfolio Advisor prompt builder (EN / PL). */

import { state } from "./state.js";

export var PORTFOLIO_SCENARIO_PRESETS = {
  health: {
    key: "health",
    en: {
      label: "Portfolio Health",
      question:
        "Audit my current account standing, margin cushion, cash buffer, net portfolio Greeks, ITM short exposure, and near-DTE concentrations. Highlight the top 3 vulnerabilities and concrete risk-reduction steps.",
    },
    pl: {
      label: "Zdrowie portfela",
      question:
        "Oce\u0144 obecn\u0105 kondycj\u0119 konta, bufor depozytowy (margin cushion), rezerw\u0119 got\u00f3wki, sumaryczne Greki portfela, kr\u00f3tkie opcje ITM oraz bliskie wyga\u015bni\u0119cia. Wska\u017c 3 g\u0142\u00f3wne zagro\u017cenia i konkretne kroki redukcji ryzyka.",
    },
  },
  covered_call_close: {
    key: "covered_call_close",
    en: {
      label: "Close ITM Covered Call + Stock",
      question:
        "Should I sell the underlying shares and buy back the ITM short covered call (or roll it up/out instead)? Compare standalone trade economics (remaining extrinsic value, assignment risk, capital efficiency) against whole-portfolio margin cushion, concentration, and Greek impact.",
    },
    pl: {
      label: "Zamkn\u0105\u0107 ITM Covered Call + Akcje",
      question:
        "Czy powinienem sprzeda\u0107 akcje bazowe i odkupi\u0107 kr\u00f3tki ITM covered call (czy lepiej go zrolowa\u0107 wy\u017cej/dalej)? Por\u00f3wnaj op\u0142acalno\u015b\u0107 samej pozycji (pozosta\u0142a warto\u015b\u0107 czasowa extrinsic, ryzyko przypisania) z wp\u0142ywem na bufor margin, koncentracj\u0119 i Greki ca\u0142ego portfela.",
    },
  },
  roll_vs_assign: {
    key: "roll_vs_assign",
    en: {
      label: "Roll vs Assignment",
      question:
        "For my near-DTE or ITM short options, should I roll for a net credit, close early, or accept assignment/exercise? Evaluate extrinsic value left, roll credit efficiency, buying-power impact, and portfolio concentration.",
    },
    pl: {
      label: "Rolowanie vs Przypisanie",
      question:
        "Dla moich kr\u00f3tkich opcji z bliskim wyga\u015bni\u0119ciem lub ITM: czy lepiej rolowa\u0107 za kredyt netto, zamkn\u0105\u0107 wcze\u015bniej, czy przyj\u0105\u0107 przypisanie (assignment)? Oce\u0144 pozosta\u0142y extrinsic, wp\u0142yw na buying power i koncentracj\u0119 portfela.",
    },
  },
  margin_stress: {
    key: "margin_stress",
    en: {
      label: "Margin Stress Test",
      question:
        "Stress-test this portfolio under a -10% equity drawdown and +25% IV spike. Which positions consume the most maintenance margin, how far could excess liquidity fall, and which hedges or trims improve resilience most?",
    },
    pl: {
      label: "Stress-Test Depozytu",
      question:
        "Przeprowad\u017a stress-test portfela przy spadku rynku o -10% i skoku IV o +25%. Kt\u00f3re pozycje poch\u0142aniaj\u0105 najwi\u0119cej maintenance margin, jak bardzo spadnie excess liquidity i kt\u00f3re ci\u0119cia lub zabezpieczenia poprawi\u0105 odporno\u015b\u0107?",
    },
  },
};

function pIsFinite(val) {
  return val !== null && val !== undefined && val !== "" && Number.isFinite(Number(val));
}

function pMoney(val, signed) {
  if (!pIsFinite(val)) return "n/a";
  var n = Number(val);
  var absStr = Math.abs(n).toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  if (signed) {
    return (n >= 0 ? "+$" : "-$") + absStr;
  }
  return n < 0 ? "-$" + absStr : "$" + absStr;
}

function pNum(val, digits, signed) {
  if (!pIsFinite(val)) return "n/a";
  var n = Number(val);
  var d = digits === undefined ? 2 : digits;
  var prefix = signed && n > 0 ? "+" : "";
  return prefix + n.toFixed(d);
}

function pPct(val, digits, signed) {
  if (!pIsFinite(val)) return "n/a";
  var n = Number(val);
  var d = digits === undefined ? 1 : digits;
  var prefix = signed && n > 0 ? "+" : "";
  return prefix + n.toFixed(d) + "%";
}

function pQty(val) {
  if (!pIsFinite(val)) return "n/a";
  var n = Number(val);
  var txt = Math.abs(n - Math.round(n)) < 1e-6 ? String(Math.round(n)) : n.toFixed(2);
  return n > 0 ? "+" + txt : txt;
}

function pExpiryIso(raw) {
  var s = String(raw || "").trim();
  if (/^\d{8}$/.test(s)) {
    return s.slice(0, 4) + "-" + s.slice(4, 6) + "-" + s.slice(6, 8);
  }
  return s || "n/a";
}

export function estimatePromptTokens(text) {
  var clean = String(text || "").trim();
  if (!clean) return 0;
  var words = clean.split(/\s+/).length;
  return Math.max(words, Math.ceil(clean.length / 4));
}

export function countPromptWords(text) {
  var clean = String(text || "").trim();
  if (!clean) return 0;
  return clean.split(/\s+/).length;
}

function resolveQuestionText(question, scenarioKey, focusUnderlying, lang) {
  var trimmed = String(question || "").trim();
  if (trimmed) return trimmed;
  if (scenarioKey && PORTFOLIO_SCENARIO_PRESETS[scenarioKey]) {
    var preset = PORTFOLIO_SCENARIO_PRESETS[scenarioKey];
    var text = (preset[lang] || preset.en).question;
    if (focusUnderlying) {
      return "[" + focusUnderlying + "] " + text;
    }
    return text;
  }
  if (lang === "pl") {
    return [
      "[TWOJE PYTANIE TUTAJ]",
      "Przyk\u0142ad: Czy powinienem sprzeda\u0107 100 akcji sp\u00f3\u0142ki XYZ i odkupi\u0107 ITM covered call (czy lepiej go zrolowa\u0107)? Przeanalizuj op\u0142acalno\u015b\u0107 samej transakcji (pozosta\u0142y extrinsic, ryzyko przypisania) vs wp\u0142yw na ca\u0142y portfel (uwolniony buying power, zmiana margin cushion, delta/theta oraz koncentracja).",
    ].join("\n");
  }
  return [
    "[YOUR QUESTION HERE]",
    "Example: Should I sell 100 shares of XYZ and buy back the ITM covered call (or roll it instead)? Analyze the standalone trade math (remaining extrinsic value, assignment risk, capital efficiency) vs the whole-portfolio impact (buying power freed, margin cushion change, net delta/theta shift, and concentration risk).",
  ].join("\n");
}

function formatLegLine(leg, focusLegKey) {
  var isTarget = focusLegKey && leg.position_key === focusLegKey;
  var prefix = isTarget ? "  * [TARGET LEG] " : "  - ";
  if (leg.asset_class === "STK") {
    return (
      prefix +
      leg.symbol +
      " (STK) | Qty: " +
      pQty(leg.quantity) +
      " | Avg Cost: " +
      pMoney(leg.avg_cost_price, false) +
      " | Mark: " +
      pMoney(leg.mark_price, false) +
      " [" +
      (leg.mark_source || "NONE") +
      "] | MV: " +
      pMoney(leg.market_value, false) +
      " (" +
      pPct(leg.net_liq_pct, 1, false) +
      " NAV) | Unrl P&L: " +
      pMoney(leg.unrealized_pnl_ex_fee, true) +
      " (" +
      pPct(leg.unrealized_pnl_pct, 1, true) +
      ")"
    );
  }
  var rightLabel = leg.right || "?";
  var strikeLabel = pIsFinite(leg.strike) ? "$" + pNum(leg.strike, 2, false) : "n/a";
  var dteLabel = leg.dte !== null && leg.dte !== undefined ? leg.dte + "d" : "n/a";
  var monLabel = leg.moneyness
    ? leg.moneyness + (pIsFinite(leg.itm_otm_pct) ? " (" + pPct(leg.itm_otm_pct, 1, true) + ")" : "")
    : "n/a";
  var intrLabel = pMoney(leg.intrinsic_value, false);
  var extrLabel = pMoney(leg.extrinsic_value, false);
  var extrTotLabel = pMoney(leg.extrinsic_total, false);
  var ivLabel = pIsFinite(leg.iv) ? pPct(Number(leg.iv) * 100, 1, false) : "n/a";
  return (
    prefix +
    leg.symbol +
    " (" +
    (leg.strategy_type || "OPT") +
    ") | " +
    pExpiryIso(leg.expiry) +
    " (" +
    dteLabel +
    ") " +
    strikeLabel +
    rightLabel +
    " | Qty: " +
    pQty(leg.quantity) +
    " | Avg: " +
    pMoney(leg.avg_cost_price, false) +
    " | Mark: " +
    pMoney(leg.mark_price, false) +
    " [" +
    (leg.mark_source || "NONE") +
    "] | MV: " +
    pMoney(leg.market_value, false) +
    " | Unrl: " +
    pMoney(leg.unrealized_pnl_ex_fee, true) +
    " (" +
    pPct(leg.unrealized_pnl_pct, 1, true) +
    ") | " +
    monLabel +
    " | Intr: " +
    intrLabel +
    ", Extr: " +
    extrLabel +
    "/sh (" +
    extrTotLabel +
    " tot) | IV " +
    ivLabel +
    ", \u0394 " +
    pNum(leg.delta, 2, false) +
    ", \u0393 " +
    pNum(leg.gamma, 4, false) +
    ", \u0398 " +
    pNum(leg.theta, 3, false) +
    " | Pos \u0394sh: " +
    pNum(leg.position_delta_shares, 1, true) +
    ", Pos \u0398/d: " +
    pMoney(leg.position_theta_daily, true) +
    " [" +
    (leg.greeks_source || "NONE") +
    "]"
  );
}

function orderGroupsByFocus(groups, focusUnderlying) {
  var list = Array.isArray(groups) ? groups.slice() : [];
  if (!focusUnderlying) return list;
  list.sort(function (a, b) {
    var aMatch = String(a.underlying || "").toUpperCase() === focusUnderlying ? 0 : 1;
    var bMatch = String(b.underlying || "").toUpperCase() === focusUnderlying ? 0 : 1;
    return aMatch - bMatch;
  });
  return list;
}

export function buildPortfolioAiPrompt(rawReport, options) {
  var opts = options || {};
  var report =
    rawReport && rawReport.report && rawReport.health === undefined ? rawReport.report : rawReport;
  var langRaw = String(opts.lang || state.aiPromptLanguage || "en").toLowerCase();
  var lang = langRaw === "pl" ? "pl" : "en";
  var isPl = lang === "pl";

  var includePositions = opts.includePositions !== false;
  var includeCampaigns = opts.includeCampaigns !== false;
  var includeCachedChain = opts.includeCachedChain !== false;
  var focusUnderlying = opts.focusUnderlying
    ? String(opts.focusUnderlying).trim().toUpperCase()
    : "";
  var focusLegKey = opts.focusLegKey ? String(opts.focusLegKey).trim() : "";
  var scenarioKey = opts.scenarioKey ? String(opts.scenarioKey).trim() : "";

  var ledgerWrapper = opts.ledgerReport || null;
  var ledgerRep =
    ledgerWrapper && ledgerWrapper.report && ledgerWrapper.campaigns === undefined
      ? ledgerWrapper.report
      : ledgerWrapper;

  var account = report && report.account ? report.account : null;
  var health = report && report.health ? report.health : {};
  var groups = orderGroupsByFocus(report && report.groups ? report.groups : [], focusUnderlying);
  var warnings = report && Array.isArray(report.warnings) ? report.warnings : [];
  var asOf = (report && report.as_of_utc) || "n/a";

  var roleLines = isPl
    ? [
        "ROLA: Jeste\u015b praktycznym doradc\u0105 ryzyka portfela opcyjnego i akcyjnego (Account Standing & Portfolio Advisor).",
        "ZASADA KLUCZOWA: Ka\u017cd\u0105 decyzj\u0119 oceniaj DWUTOROWO (Dual-Lens): (A) ekonomika samej transakcji/pozycji (standalone) ORAZ (B) wp\u0142yw na ca\u0142y portfel (margin cushion, buying power, delta/theta netto, koncentracja).",
        "J\u0118ZYK I FORMAT: Prosty, konkretny j\u0119zyk polski. Kr\u00f3tkie punkty z konkretnymi liczbami z danych poni\u017cej. Nie zgaduj brakuj\u0105cych danych \u2014 wska\u017c braki jawnie.",
      ]
    : [
        "ROLE: You are a practical options & equity portfolio risk advisor evaluating account standing, open positions, and trade trade-offs.",
        "CORE MANDATE: Apply a STRICT DUAL-LENS evaluation to every decision: (A) Standalone trade economics vs (B) Whole-portfolio margin, buying power, Greek exposure, and concentration impact.",
        "OUTPUT RULES: Clear, concrete English. Concise bullets anchored to exact numbers below. Never invent missing marks or Greeks; flag gaps explicitly.",
      ];

  // Section 1: Account Standing & Margin Health
  var s1Lines = [
    "=== SECTION 1: ACCOUNT STANDING & MARGIN HEALTH ===",
    "- Snapshot UTC: " + asOf + (focusUnderlying ? " | Focused Ticker: " + focusUnderlying : " | Scope: Whole Portfolio"),
  ];
  if (account) {
    s1Lines.push(
      "- Account Profile: " +
        (account.account_type || "n/a") +
        " | Currency: " +
        (account.currency || "USD") +
        " | Source: " +
        (account.source || "n/a") +
        " | Updated UTC: " +
        (account.updated_at || "n/a")
    );
    s1Lines.push(
      "- Net Liquidation (NAV): " +
        pMoney(account.net_liquidation, false) +
        " | Total Cash: " +
        pMoney(account.total_cash_value, false) +
        " (" +
        pPct(health.cash_pct_of_nav, 1, false) +
        " NAV) | Settled Cash: " +
        pMoney(account.settled_cash, false)
    );
    s1Lines.push(
      "- Buying Power: " +
        pMoney(account.buying_power, false) +
        " | Available Funds: " +
        pMoney(account.available_funds, false) +
        " | Excess Liquidity: " +
        pMoney(account.excess_liquidity, false)
    );
    s1Lines.push(
      "- Margin Requirements: Maint " +
        pMoney(account.maint_margin_req, false) +
        " (" +
        pPct(health.margin_utilization_pct, 1, false) +
        " NAV) | Init " +
        pMoney(account.init_margin_req, false) +
        " (" +
        pPct(health.init_margin_pct, 1, false) +
        " NAV) | Cushion: " +
        pPct(health.cushion_pct, 1, false) +
        " [" +
        (health.cushion_tier || "UNKNOWN") +
        "]"
    );
    s1Lines.push(
      "- Leverage: " +
        pNum(account.leverage, 2, false) +
        "x | Gross Position Value: " +
        pMoney(account.gross_position_value, false) +
        " | Day Trades Remaining: " +
        (account.day_trades_remaining !== null && account.day_trades_remaining !== undefined
          ? String(account.day_trades_remaining)
          : "n/a")
    );
  } else {
    s1Lines.push(
      isPl
        ? "- Brak zsynchronizowanego podsumowania konta IBKR (tylko dane pozycyjne z lokalnego cache)."
        : "- No IBKR account summary synced yet (evaluating open positions from local cache only)."
    );
  }

  // Section 2: Portfolio Risk Radar & Aggregates
  var s2Lines = [
    "=== SECTION 2: PORTFOLIO RISK RADAR & AGGREGATES ===",
    "- Open Positions: " +
      Number((report && report.position_count) || 0) +
      " legs across " +
      Number((report && report.underlying_count) || groups.length || 0) +
      " underlying(s)",
    "- Gross Market Value: Stock " +
      pMoney(health.total_stock_mv || 0, false) +
      " | Options " +
      pMoney(health.total_option_mv || 0, false) +
      " | Total Unrealized P&L (Ex-Fee): " +
      pMoney(health.total_unrealized_pnl, true),
    "- Portfolio Greeks: Net Delta$: " +
      pMoney(health.portfolio_net_delta_dollars, true) +
      " | Net Theta/Day: " +
      pMoney(health.portfolio_net_theta_daily, true),
    "- Risk Flags: ITM Short Options = " +
      Number(health.itm_short_count || 0) +
      " | Near-DTE (<=14d) = " +
      Number(health.near_dte_count || 0) +
      " | Top Concentration: " +
      (health.top_concentration_ticker
        ? health.top_concentration_ticker + " (" + pPct(health.top_concentration_pct, 1, false) + " NAV)"
        : "n/a"),
  ];
  if (warnings.length) {
    s2Lines.push("- Active Warnings:");
    for (var wi = 0; wi < warnings.length; wi++) {
      s2Lines.push("  ! " + warnings[wi]);
    }
  } else {
    s2Lines.push("- Active Warnings: None");
  }

  // Section 3: Open Positions Grouped by Underlying
  var s3Lines = ["=== SECTION 3: OPEN POSITIONS GROUPED BY UNDERLYING ==="];
  if (!includePositions) {
    s3Lines.push("- [Omitted by user checkbox]");
  } else if (!groups.length) {
    s3Lines.push("- No open positions currently stored in local cache.");
  } else {
    for (var gi = 0; gi < groups.length; gi++) {
      var g = groups[gi];
      var isFocusedGroup = focusUnderlying && String(g.underlying || "").toUpperCase() === focusUnderlying;
      var flags = [];
      if (g.has_itm_short_option) flags.push("ITM_SHORT");
      if (g.has_near_dte_option) flags.push("NEAR_DTE");
      if (g.has_cached_chain) flags.push("CACHED_CHAIN");
      s3Lines.push(
        (isFocusedGroup ? "[FOCUSED] " : "") +
          g.underlying +
          " | Spot " +
          pMoney(g.spot_price, false) +
          " [" +
          (g.spot_source || "NONE") +
          "] | Shares: " +
          pQty(g.stock_shares) +
          " (Avg " +
          pMoney(g.stock_avg_cost, false) +
          ") | Opt Net: " +
          pQty(g.option_contracts_net) +
          " (SC:" +
          pNum(g.short_calls, 0, false) +
          ", SP:" +
          pNum(g.short_puts, 0, false) +
          ", LC:" +
          pNum(g.long_calls, 0, false) +
          ", LP:" +
          pNum(g.long_puts, 0, false) +
          ") | Total MV: " +
          pMoney(g.total_market_value, false) +
          " (" +
          pPct(g.net_liq_pct, 1, false) +
          " NAV) | Unrl P&L: " +
          pMoney(g.total_unrealized_pnl, true) +
          " | Net \u0394sh: " +
          pNum(g.net_delta_shares, 1, true) +
          " | Net \u0398/d: " +
          pMoney(g.net_theta_daily, true) +
          " | Nearest DTE: " +
          (g.nearest_dte !== null && g.nearest_dte !== undefined ? g.nearest_dte + "d" : "n/a") +
          (flags.length ? " | Flags: " + flags.join(", ") : "")
      );
      var legs = Array.isArray(g.legs) ? g.legs : [];
      for (var li = 0; li < legs.length; li++) {
        s3Lines.push(formatLegLine(legs[li], focusLegKey));
      }
    }
  }

  // Section 4: Open Roll Campaigns & Focused Ticker Context
  var s4Lines = ["=== SECTION 4: OPEN ROLL CAMPAIGNS & FOCUSED TICKER CONTEXT ==="];
  if (includeCampaigns) {
    var campaigns = ledgerRep && Array.isArray(ledgerRep.campaigns) ? ledgerRep.campaigns : [];
    var openCamps = campaigns.filter(function (c) {
      return String(c.status || "").toUpperCase() === "OPEN";
    });
    if (focusUnderlying) {
      openCamps.sort(function (a, b) {
        var am = String(a.underlying || "").toUpperCase() === focusUnderlying ? 0 : 1;
        var bm = String(b.underlying || "").toUpperCase() === focusUnderlying ? 0 : 1;
        return am - bm;
      });
    }
    if (openCamps.length) {
      s4Lines.push("- Open Roll Campaigns (" + openCamps.length + "):");
      openCamps.slice(0, 12).forEach(function (c) {
        s4Lines.push(
          "  - " +
            c.underlying +
            " | " +
            c.strategy_type +
            " | Rolls: " +
            Number(c.roll_count || 0) +
            " | Initial: " +
            (c.initial_summary || "n/a") +
            " -> Current: " +
            (c.current_summary || "n/a") +
            " | Net Premium: " +
            pMoney(c.net_premium_ex_fee, true) +
            " | Realized: " +
            pMoney(c.realized_pnl_ex_fee, true) +
            " | Unrl MTM: " +
            pMoney(c.unrealized_mtm_ex_fee, true)
        );
      });
    } else {
      s4Lines.push("- Open Roll Campaigns: None loaded in current ledger view.");
    }
  } else {
    s4Lines.push("- Open Roll Campaigns: [Omitted by user checkbox]");
  }

  if (includeCachedChain) {
    var chainGroups = groups.filter(function (g) {
      if (!g.cached_chain_summary) return false;
      if (focusUnderlying) {
        return String(g.underlying || "").toUpperCase() === focusUnderlying;
      }
      return true;
    });
    if (focusUnderlying && !chainGroups.length) {
      s4Lines.push("- Cached Chain Context (" + focusUnderlying + "): No cached option chain snapshot found.");
    } else if (chainGroups.length) {
      s4Lines.push("- Cached Option Chain Context (Walls & ATM IV):");
      chainGroups.forEach(function (g) {
        var cs = g.cached_chain_summary;
        s4Lines.push(
          "  - " +
            cs.underlying +
            " | Spot: " +
            pMoney(cs.spot_price, false) +
            " | ATM IV: " +
            (pIsFinite(cs.atm_iv) ? pPct(Number(cs.atm_iv) * 100, 1, false) : "n/a") +
            " | Call Wall: " +
            (pIsFinite(cs.primary_call_wall_strike)
              ? "$" + pNum(cs.primary_call_wall_strike, 2, false) + " (OI " + (cs.primary_call_wall_oi || 0) + ")"
              : "n/a") +
            " | Put Wall: " +
            (pIsFinite(cs.primary_put_wall_strike)
              ? "$" + pNum(cs.primary_put_wall_strike, 2, false) + " (OI " + (cs.primary_put_wall_oi || 0) + ")"
              : "n/a") +
            " | Expiries: " +
            Number(cs.expiry_count || 0) +
            " | Market Date: " +
            (cs.market_date || "n/a")
        );
      });
    } else {
      s4Lines.push("- Cached Option Chain Context: None cached for current holdings.");
    }
  } else {
    s4Lines.push("- Cached Option Chain Context: [Omitted by user checkbox]");
  }

  // Section 5: User Question
  var questionText = resolveQuestionText(opts.question, scenarioKey, focusUnderlying, lang);
  var s5Lines = ["=== SECTION 5: USER QUESTION ===", questionText];

  // Required Dual-Lens Analysis Structure
  var reqLines = isPl
    ? [
        "=== REQUIRED DUAL-LENS ANALYSIS STRUCTURE (ODPOWIEDZ WG TYCH 5 PUNKT\u00d3W) ===",
        "### 1. Account Health & Margin Standing Verdict",
        "- Ocena bufora margin cushion, wykorzystania maintenance/init margin, got\u00f3wki i bezpiecznego marginesu b\u0142\u0119du.",
        "### 2. Portfolio Risk Radar",
        "- Najsilniejsze ryzyka: kr\u00f3tkie ITM, wyga\u015bni\u0119cia <=14 DTE, koncentracja pojedynczego tickera oraz bilans Delta/Theta.",
        "### 3. Standalone Trade Economics",
        "- Matematyka samej rozwa\u017canej pozycji (pozosta\u0142a warto\u015b\u0107 extrinsic, koszt odkupu/rolowania, relacja do \u015bcian Call/Put Wall i IV).",
        "### 4. Whole-Portfolio Impact",
        "- Jak ta decyzja zmienia buying power, margin cushion, net Delta$, dzienn\u0105 Theta i ekspozycj\u0119 na ca\u0142ym koncie.",
        "### 5. Concrete Recommendation & Alternatives",
        "- Jasna rekomendacja dzia\u0142ania + 1-2 konkretne alternatywy (np. rolowanie vs zamkni\u0119cie vs cz\u0119\u015bciowy trim) z poziomami cenowymi.",
      ]
    : [
        "=== REQUIRED DUAL-LENS ANALYSIS STRUCTURE ===",
        "### 1. Account Health & Margin Standing Verdict",
        "- Verdict on margin cushion, maintenance/init margin utilization, cash liquidity, and safety buffer.",
        "### 2. Portfolio Risk Radar",
        "- Top risk concentrations: ITM shorts, <=14 DTE expirations, single-ticker concentration, and net Delta/Theta skew.",
        "### 3. Standalone Trade Economics",
        "- Position-level math: remaining extrinsic value, buyback/roll credit vs debit, assignment risk, and cached Call/Put Wall + IV context.",
        "### 4. Whole-Portfolio Impact",
        "- Net effect on buying power, excess liquidity, margin cushion, portfolio net Delta$, daily Theta, and concentration.",
        "### 5. Concrete Recommendation & Alternatives",
        "- Clear primary recommendation plus 1-2 actionable alternatives (e.g. roll up/out vs close vs partial trim) with exact strike/price triggers.",
      ];

  return []
    .concat(roleLines, [""], s1Lines, [""], s2Lines, [""], s3Lines, [""], s4Lines, [""], s5Lines, [""], reqLines)
    .join("\n");
}
