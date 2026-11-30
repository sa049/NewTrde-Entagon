import * as api from "../api.js";
import { positionsTable, statsBand, tradesTable } from "../components.js";
import { platformName } from "../store.js";
import { store } from "../store.js";
import {
  btn,
  chip,
  el,
  emptyState,
  envChip,
  errorState,
  eyebrow,
  fmtMoney,
  fmtSigned,
  loadingPanel,
  sectionHead,
  tone,
} from "../ui.js";

function todayIso() {
  const now = new Date();
  const pad = (value) => String(value).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

export function platformDetailView({ platformId, go }) {
  const queryEnv = store.environment === "all" ? undefined : store.environment;
  const root = el("div", { class: "stack" });
  const headHost = el("div");
  const statHost = el("div");
  const positionsHost = el("div");
  const tradesHost = el("div");
  const tradesFoot = el("div");

  root.append(
    headHost,
    statHost,
    el("section", { class: "stack" }, sectionHead({ eyebrowText: "PLATFORM / OPEN", title: "Open positions", sub: "Live marks from the feed." }), positionsHost),
    el(
      "section",
      { class: "stack" },
      sectionHead({
        eyebrowText: "PLATFORM / HISTORY",
        title: "Trade history",
        sub: "Closed trades, newest first — the strategy, entry, exit and realized result.",
        actions: el("span", { class: "mono-note", id: "trade-count" }),
      }),
      tradesHost,
      tradesFoot,
    ),
  );

  let trades = [];
  let nextCursor = null;
  let loaded = false;

  function paintHead(platform, live) {
    const label = platform ? platform.name : platformName(platformId);
    headHost.replaceChildren(
      el(
        "header",
        { class: "stack" },
        el("nav", { class: "crumbs", "aria-label": "Breadcrumb" }, el("a", { href: "#/", text: "Home" }), el("span", { text: "/" }), el("span", { text: label })),
        el(
          "div",
          { class: "row row--between" },
          el(
            "div",
            { class: "stack stack--tight" },
            eyebrow("PLATFORM PROFILE"),
            el("h1", { class: "hero__title", style: { fontSize: "var(--fs-6)" }, text: label }),
            el(
              "div",
              { class: "row", style: { gap: "4px" } },
              platform ? chip(platform.kind === "crypto" ? "Crypto exchange" : "Forex broker") : null,
              live ? chip(live.bot_enabled ? "Armed" : "Standby", live.bot_enabled ? "live" : "") : null,
              live && live.ai_enabled ? chip("AI EA", "live") : null,
              (live?.environments || []).map((env) => envChip(env)),
            ),
          ),
          el(
            "div",
            { class: "row" },
            btn("Select platform", { size: "sm", onClick: () => go("#/platforms") }),
            btn("Home", { size: "sm", variant: "ghost", onClick: () => go("#/") }),
          ),
        ),
      ),
    );
  }

  function paintStats(overviewRow, summaryRow) {
    const live = (overviewRow?.platforms || []).find((row) => row.platform_id === platformId);
    statHost.replaceChildren(
      statsBand([
        { label: "EQUITY", value: live ? fmtMoney(live.equity) : "—", meta: live ? `${live.open_positions} open` : "No balance rows" },
        {
          label: "UNREALIZED",
          value: live ? fmtSigned(live.unrealized_pnl) : "—",
          valueClass: live ? tone(live.unrealized_pnl) : "muted",
          meta: "Open trades only",
        },
        {
          label: "TODAY REALIZED",
          value: summaryRow ? fmtSigned(summaryRow.realized_pnl) : "0.00",
          valueClass: summaryRow ? tone(summaryRow.realized_pnl) : "muted",
          meta: summaryRow ? `${summaryRow.trades} closed · ${(Number(summaryRow.win_rate) * 100).toFixed(0)}% win` : "No closes today",
        },
        {
          label: "TAKE PROFIT / STOP LOSS",
          value: summaryRow ? `${fmtMoney(summaryRow.take_profit)} / ${fmtMoney(Math.abs(summaryRow.stop_loss))}` : "—",
          meta: "Gross wins / gross losses today",
        },
      ]),
    );
  }

  function paintTrades() {
    const count = document.getElementById("trade-count");
    if (count) count.textContent = `${trades.length} loaded${nextCursor ? " · more available" : ""}`;
    if (!trades.length) {
      tradesHost.replaceChildren(
        emptyState({
          title: "No closed trades on this platform",
          body:
            "History appears once a position closes. Arm the bot in Select Platform, or record a trade through the API.",
          action: btn("Select platform", { onClick: () => go("#/platforms") }),
        }),
      );
      tradesFoot.replaceChildren();
      return;
    }
    tradesHost.replaceChildren(el("div", { class: "panel panel--flush" }, tradesTable(trades)));
    if (nextCursor) {
      tradesFoot.replaceChildren(
        el(
          "div",
          { class: "row" },
          btn("Load more", {
            size: "sm",
            onClick: async (event) => {
              const button = event.currentTarget;
              button.disabled = true;
              button.querySelector("span").textContent = "Loading…";
              try {
                const page = await api.getTrades({ platform_id: platformId, environment: queryEnv, cursor: nextCursor, limit: 20 });
                trades = trades.concat(page.items || []);
                nextCursor = page.next_cursor;
                paintTrades();
              } catch (error) {
                button.disabled = false;
                button.querySelector("span").textContent = "Load more";
                tradesFoot.appendChild(errorState(error, () => {}));
              }
            },
          }),
        ),
      );
    } else {
      tradesFoot.replaceChildren();
    }
  }

  function paintLoading() {
    headHost.replaceChildren(
      el(
        "header",
        { class: "stack" },
        el("nav", { class: "crumbs", "aria-label": "Breadcrumb" }, el("a", { href: "#/", text: "Home" }), el("span", { text: "/" }), el("span", { text: platformName(platformId) })),
        el("span", { class: "skel skel--title", style: { height: "34px", width: "min(320px, 60%)" } }),
      ),
    );
    statHost.replaceChildren(loadingPanel("Reading platform"));
    positionsHost.replaceChildren(loadingPanel("Reading positions"));
    tradesHost.replaceChildren(loadingPanel("Reading trade history"));
  }

  async function load() {
    paintLoading();
    try {
      if (!store.platforms.length) {
        const list = await api.getPlatforms();
        store.set({ platforms: list.items });
      }
      const platform = store.platforms.find((row) => row.id === platformId) || null;
      const [overviewRow, positionPage, tradePage, summary] = await Promise.all([
        api.getOverview(queryEnv),
        api.getPositions({ platform_id: platformId, environment: queryEnv, status: "open" }),
        api.getTrades({ platform_id: platformId, environment: queryEnv, limit: 20 }),
        api.getDailySummary({ date: todayIso(), environment: queryEnv }),
      ]);
      const summaryRow = (summary.platforms || []).find((row) => row.platform_id === platformId);
      paintHead(platform, (overviewRow.platforms || []).find((row) => row.platform_id === platformId));
      paintStats(overviewRow, summaryRow);
      const positions = positionPage.items || [];
      positionsHost.replaceChildren(
        el("div", { class: "panel panel--flush" }, positionsTable(positions, { emptyLabel: "No open positions on this platform" })),
      );
      trades = tradePage.items || [];
      nextCursor = tradePage.next_cursor;
      loaded = true;
      paintTrades();
    } catch (error) {
      if (error.name === "AbortError") return;
      statHost.replaceChildren(errorState(error, load));
      positionsHost.replaceChildren();
      tradesHost.replaceChildren();
    }
  }

  load();
  return {
    node: root,
    destroy() {
      if (!loaded) return;
    },
  };
}
