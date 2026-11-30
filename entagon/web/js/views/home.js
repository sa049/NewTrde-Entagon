import * as api from "../api.js";
import { balancesTable, positionsTable, statsBand, totalsByCurrency } from "../components.js";
import { store } from "../store.js";
import {
  banner,
  btn,
  el,
  emptyState,
  errorState,
  eyebrow,
  fmtClock,
  fmtMoney,
  fmtSigned,
  loadingPanel,
  sectionHead,
  skeletonStats,
  tone,
} from "../ui.js";

const ENV_LABEL = { all: "all modes", paper: "paper", testnet: "testnet", live: "live" };

export function homeView({ go }) {
  const queryEnv = store.environment === "all" ? undefined : store.environment;
  const root = el("div", { class: "stack" });

  const hero = el(
    "header",
    { class: "hero" },
    eyebrow("ENTAGON / LIVE OPERATIONS"),
    el("h1", { class: "hero__title", text: "Every position, every platform, one command surface." }),
    el("p", {
      class: "hero__lede",
      text: "Balances, AI strategies and open trades across Binance, Exness and every testnet — one ledger, no tab-hopping.",
    }),
    el(
      "div",
      { class: "row" },
      btn("Open trading desk", { variant: "primary", onClick: () => go("#/platforms") }),
      btn("Read the ledger", { variant: "ghost", onClick: () => go("#/summary") }),
    ),
  );

  const noteHost = el("div");
  const statHost = el("div");
  const balancesHost = el("div");
  const liveHost = el("div");
  const balancesHead = sectionHead({
    eyebrowText: "HOME / BALANCES",
    title: "Balances by platform",
    sub: `Showing ${ENV_LABEL[store.environment]}. Click a platform to open its trade history.`,
  });
  const liveHead = sectionHead({
    eyebrowText: "HOME / LIVE TAPE",
    title: "Open trades, tagged by strategy",
    sub: "Filter the tape by symbol. Ticks arrive on the live feed.",
  });
  const balancesSection = el("section", { class: "stack" }, balancesHead, balancesHost);
  const liveSection = el("section", { class: "stack" }, liveHead, liveHost);

  root.append(hero, noteHost, statHost, balancesSection, liveSection);

  let overview = null;
  let balances = null;
  let symbol = "all";
  let symbolSignature = "";

  function paintStats() {
    if (!overview) return;
    const totals = totalsByCurrency(balances);
    const [primary, ...rest] = totals;
    const platforms = overview.platforms || [];
    const armed = platforms.filter((platform) => platform.bot_enabled).length;
    const aiOn = platforms.filter((platform) => platform.ai_enabled).length;
    const totalPlatforms = store.platforms.length || platforms.length;

    statHost.replaceChildren(
      statsBand([
        {
          label: "LEDGER EQUITY",
          value: primary ? fmtMoney(primary[1], primary[0]) : "—",
          meta: rest.length
            ? rest.map(([currency, value]) => fmtMoney(value, currency)).join(" · ")
            : `Across ${platforms.length} ${platforms.length === 1 ? "platform" : "platforms"}`,
        },
        {
          label: "UNREALIZED",
          value: overview.open_positions ? fmtSigned(overview.unrealized_pnl) : "0.00",
          valueClass: overview.open_positions ? tone(overview.unrealized_pnl) : "muted",
          meta: `${overview.open_positions} open ${overview.open_positions === 1 ? "position" : "positions"}`,
        },
        {
          label: "AUTOMATION",
          value: `${armed}/${totalPlatforms || 0} armed`,
          meta: aiOn ? `${aiOn} running AI EA` : "No platform on AI EA",
        },
        {
          label: "LAST TICK",
          value: fmtClock(overview.generated_at),
          meta: store.live === "live" ? "Streaming" : "Snapshot — reconnecting",
          accent: store.live === "live",
        },
      ]),
    );
  }

  function paintNote() {
    if (store.live === "live") {
      noteHost.replaceChildren();
      return;
    }
    noteHost.replaceChildren(
      banner({
        title: store.live === "offline" ? "Live feed signed out" : "Live feed reconnecting",
        body:
          store.live === "offline"
            ? "The stream refused this token. Sign in again to resume ticks."
            : "Showing the last snapshot; balances and the tape refresh automatically when the stream returns.",
        variant: "warn",
      }),
    );
  }

  function paintBalances() {
    if (!overview) return;
    const platforms = overview.platforms || [];
    if (!platforms.length) {
      balancesHost.replaceChildren(
        emptyState({
          title: "No balances on the books yet",
          body:
            "This desk has no balance rows for the selected mode. Load the labelled demo set with `entagon db seed --demo`, or record a balance through the API.",
          action: btn("Select a platform", { onClick: () => go("#/platforms") }),
        }),
      );
      return;
    }
    balancesHost.replaceChildren(balancesTable(platforms, { goPlatform: (id) => go(`#/p/${id}`) }));
  }

  function paintLive() {
    if (!overview) return;
    const all = overview.positions || [];
    const symbols = [...new Set(all.map((position) => position.symbol))].sort();
    if (symbols.join("|") !== symbolSignature) {
      symbolSignature = symbols.join("|");
      if (symbol !== "all" && !symbols.includes(symbol)) symbol = "all";
    }
    const visible = symbol === "all" ? all : all.filter((position) => position.symbol === symbol);

    const chips = el(
      "div",
      { class: "filters", role: "group", "aria-label": "Filter open trades by symbol" },
      el("button", {
        type: "button",
        class: "chip-filter",
        "aria-pressed": symbol === "all" ? "true" : "false",
        text: `All symbols${all.length ? ` (${all.length})` : ""}`,
        onClick: () => {
          symbol = "all";
          paintLive();
        },
      }),
      symbols.map((name) =>
        el("button", {
          type: "button",
          class: "chip-filter",
          "aria-pressed": symbol === name ? "true" : "false",
          text: name,
          onClick: () => {
            symbol = name;
            paintLive();
          },
        }),
      ),
    );

    liveHead.replaceChildren(
      el(
        "div",
        { class: "section-head__text" },
        eyebrow("HOME / LIVE TAPE"),
        el("h2", { class: "section-title", text: "Open trades, tagged by strategy" }),
        el("p", { class: "section-sub", text: "Filter the tape by symbol. Ticks arrive on the live feed." }),
      ),
      el("div", { class: "row" }, chips),
    );

    liveHost.replaceChildren(
      el("div", { class: "panel panel--flush" }, positionsTable(visible, { goPlatform: (id) => go(`#/p/${id}`) })),
    );
  }

  function paintLoading() {
    noteHost.replaceChildren();
    statHost.replaceChildren(skeletonStats(4));
    balancesHost.replaceChildren(loadingPanel("Reading balances"));
    liveHost.replaceChildren(loadingPanel("Reading the tape"));
  }

  function paintError(error) {
    noteHost.replaceChildren();
    statHost.replaceChildren();
    balancesHost.replaceChildren();
    liveHost.replaceChildren(errorState(error, load));
  }

  const controller = new AbortController();

  async function load() {
    paintLoading();
    try {
      const [nextOverview, nextBalances] = await Promise.all([
        api.getOverview(queryEnv, controller.signal),
        api.getBalances(queryEnv, controller.signal),
      ]);
      overview = nextOverview;
      balances = nextBalances;
      store.set({ overview: nextOverview });
      paintStats();
      paintNote();
      paintBalances();
      paintLive();
    } catch (error) {
      if (error.name === "AbortError") return;
      paintError(error);
    }
  }

  const unsubscribe = store.subscribe((patch) => {
    if (patch.overview !== undefined) {
      overview = patch.overview;
      paintStats();
      paintLive();
    }
    if (patch.live !== undefined) {
      paintNote();
      paintStats();
    }
  });

  load();

  return {
    node: root,
    destroy() {
      unsubscribe();
      controller.abort();
    },
  };
}
