import * as api from "../api.js";
import { btn, chip, describeError, el, emptyState, errorState, fmtMoney, fmtSigned, loadingPanel, sectionHead, segmented, switchControl, tone } from "../ui.js";
import { store } from "../store.js";

const STRATEGIES = [
  { value: "momentum", label: "Momentum" },
  { value: "mean_reversion", label: "Mean reversion" },
  { value: "breakout", label: "Breakout" },
  { value: "ai_discretionary", label: "AI discretionary" },
  { value: "manual", label: "Manual" },
];

const MARKET_OPTIONS = [
  { value: "all", label: "All markets" },
  { value: "crypto", label: "Crypto" },
  { value: "forex", label: "Forex" },
];

function todayIso() {
  const now = new Date();
  const pad = (value) => String(value).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

export function platformsView({ go }) {
  const root = el("div", { class: "stack" });
  const head = sectionHead({
    eyebrowText: "SELECT PLATFORM",
    title: "Route capital, per platform.",
    sub: "Arm the bot on one venue or all of them. AI EA needs an AI key saved in Settings.",
    actions: btn("Refresh", { size: "sm", iconName: "refresh", onClick: () => load() }),
  });
  const marketBar = el("div", { class: "row", style: { flexWrap: "wrap", gap: "10px", alignItems: "center" } });
  const testResult = el("span", { class: "mono-note", "aria-live": "polite" });
  const host = el("div");
  root.append(head, marketBar, host);

  let platforms = [];
  let bots = new Map();
  let overview = null;
  let summaryRows = [];
  let testing = false;
  const queryEnv = store.environment === "all" ? undefined : store.environment;

  function marketLabel(value) {
    if (value === "crypto") return "Crypto";
    if (value === "forex") return "Forex";
    return "both markets";
  }

  async function checkFeed() {
    if (testing) return;
    const kind = store.market === "forex" ? "forex" : "crypto";
    testing = true;
    testResult.removeAttribute("data-tone");
    testResult.textContent = `Checking the ${kind} feed…`;
    try {
      const result = await api.marketTest({ kind });
      testResult.setAttribute("data-tone", result.ok ? "good" : "bad");
      testResult.textContent = result.ok
        ? `${marketLabel(result.kind)} feed OK · ${result.symbol} ${result.price} · ${result.latency_ms} ms`
        : `${marketLabel(result.kind)} feed failed · ${result.symbol} · ${result.error}`;
    } catch (error) {
      testResult.setAttribute("data-tone", "bad");
      testResult.textContent = describeError(error);
    } finally {
      testing = false;
    }
  }

  function paintMarketBar() {
    marketBar.replaceChildren(
      el(
        "div",
        { class: "row", style: { gap: "10px", alignItems: "center" } },
        el("span", { class: "mono-note", text: "Market" }),
        segmented(MARKET_OPTIONS, store.market, (value) => {
          if (value === store.market) return;
          store.set({ market: value });
          api.saveMarket(value);
          testResult.textContent = "";
          paintMarketBar();
          paint();
        }, "Market kind"),
      ),
      btn(store.market === "forex" ? "Test forex feed" : "Test crypto feed", {
        size: "sm",
        variant: "ghost",
        iconName: "activity",
        onClick: checkFeed,
      }),
      testResult,
    );
  }

  function dailyFor(platformId) {
    const rows = summaryRows.filter((row) => row.platform_id === platformId);
    return rows.reduce(
      (acc, row) => ({
        realized: acc.realized + Number(row.realized_pnl),
        trades: acc.trades + Number(row.trades),
        capital: acc.capital + Number(row.capital),
      }),
      { realized: 0, trades: 0, capital: 0 },
    );
  }

  function paint() {
    if (!platforms.length) {
      host.replaceChildren(
        emptyState({
          title: "No platforms in the catalogue",
          body: "Seed the platform catalogue with `entagon init`, then reload the desk.",
          action: btn("Retry", { onClick: load }),
        }),
      );
      return;
    }

    const shown = store.market === "all" ? platforms : platforms.filter((platform) => platform.kind === store.market);
    if (!shown.length) {
      host.replaceChildren(
        emptyState({
          title: `No ${marketLabel(store.market)} platform enabled`,
          body: "This catalogue has no venue of that kind. Show both markets to pick another one.",
          action: btn("Show all markets", {
            onClick: () => {
              store.set({ market: "all" });
              api.saveMarket("all");
              paintMarketBar();
              paint();
            },
          }),
        }),
      );
      return;
    }

    host.replaceChildren(
      el("div", { class: "stack" }, [
        el("p", {
          class: "mono-note",
          text: `${shown.length} of ${platforms.length} platforms · ${marketLabel(store.market)}`,
        }),
        el(
          "div",
          { class: "platform-grid" },
          shown.map((platform) => card(platform)),
        ),
      ]),
    );
  }

  function card(platform) {
    const bot = bots.get(platform.id) || {
      enabled: false,
      ai_enabled: false,
      strategy: "momentum",
      environment: "paper",
    };
    const live = (overview?.platforms || []).find((row) => row.platform_id === platform.id);
    const today = dailyFor(platform.id);

    const errorHost = el("div");
    const feedNote = el("span", { class: "mono-note", "aria-live": "polite" });
    const switches = el(
      "div",
      { class: "stack stack--tight" },
      el(
        "div",
        { class: "control-row" },
        el(
          "div",
          { class: "control-row__label" },
          el("span", { class: "control-row__title", text: "Bot" }),
          el("span", { class: "control-row__hint", text: bot.enabled ? "Armed and watching" : "Off — no orders will be sent" }),
        ),
        switchControl({
          id: `bot-${platform.id}`,
          label: bot.enabled ? "On" : "Off",
          checked: bot.enabled,
          onChange: (checked) => patch(platform, { enabled: checked }),
        }),
      ),
      el(
        "div",
        { class: "control-row" },
        el(
          "div",
          { class: "control-row__label" },
          el("span", { class: "control-row__title", text: "AI EA" }),
          el("span", { class: "control-row__hint", text: "Hybrid brain decides BUY / SELL / WAIT" }),
        ),
        switchControl({
          id: `ai-${platform.id}`,
          label: bot.ai_enabled ? "On" : "Off",
          checked: bot.ai_enabled,
          onChange: (checked) => patch(platform, { ai_enabled: checked }),
        }),
      ),
      el(
        "div",
        { class: "control-row" },
        el(
          "div",
          { class: "control-row__label" },
          el("span", { class: "control-row__title", text: "Shadow" }),
          el("span", {
            class: "control-row__hint",
            text: "Decisions are logged and graded, but no orders reach the venue",
          }),
        ),
        switchControl({
          id: `shadow-${platform.id}`,
          label: bot.shadow ? "On" : "Off",
          checked: Boolean(bot.shadow),
          onChange: (checked) => patch(platform, { shadow: checked }),
        }),
      ),
      el(
        "div",
        { class: "control-row" },
        el("span", { class: "control-row__title", text: "Environment" }),
        el(
          "select",
          {
            class: "select",
            style: { width: "auto", minWidth: "132px" },
            "aria-label": `Environment for ${platform.name}`,
            disabled: bot.enabled || undefined,
            onChange: (event) => patch(platform, { environment: event.currentTarget.value }),
          },
          ["paper", "testnet", "live"]
            .filter((env) => env !== "testnet" || platform.supports_testnet)
            .map((env) =>
              el("option", {
                value: env,
                selected: bot.environment === env || undefined,
                text: env.charAt(0).toUpperCase() + env.slice(1),
              }),
            ),
        ),
      ),
      el(
        "div",
        { class: "control-row" },
        el("span", { class: "control-row__title", text: "Strategy" }),
        el(
          "select",
          {
            class: "select",
            style: { width: "auto", minWidth: "160px" },
            "aria-label": `Strategy for ${platform.name}`,
            onChange: (event) => patch(platform, { strategy: event.currentTarget.value }),
          },
          STRATEGIES.map((strategy) =>
            el("option", { value: strategy.value, selected: bot.strategy === strategy.value || undefined, text: strategy.label }),
          ),
        ),
      ),
      bot.enabled
        ? el("p", { class: "mono-note", text: "Turn the bot off before switching its environment." })
        : null,
      errorHost,
    );

    return el(
      "article",
      { class: `platform-card${bot.enabled ? " platform-card--on" : ""}`, "aria-labelledby": `name-${platform.id}` },
      el(
        "header",
        { class: "platform-card__head" },
        el(
          "div",
          { style: { minWidth: "0" } },
          el("h3", { class: "platform-card__name", id: `name-${platform.id}`, text: platform.name }),
          el(
            "div",
            { class: "platform-card__meta" },
            chip(platform.kind === "crypto" ? "Crypto" : "Forex"),
            bot.enabled ? chip("Armed", "live") : chip("Standby"),
            bot.environment === "live" ? chip("Live", "live") : chip(bot.environment, bot.environment === "testnet" ? "testnet" : "paper"),
          ),
        ),
        el(
          "div",
          { style: { marginLeft: "auto", textAlign: "right" } },
          el("div", { class: "stat__value", style: { fontSize: "var(--fs-4)" }, text: live ? fmtMoney(live.equity) : "—" }),
          el("div", { class: "mono-note", text: `${live ? live.open_positions : 0} open` }),
        ),
      ),
      el(
        "div",
        { class: "platform-card__today" },
        el("span", {}, "Today ", el("strong", { class: tone(today.realized), text: fmtSigned(today.realized) })),
        el("span", {}, el("strong", { text: String(today.trades) }), ` ${today.trades === 1 ? "trade" : "trades"}`),
        el("span", {}, "Capital ", el("strong", { text: fmtMoney(today.capital) })),
        el("span", {}, "Unrealized ", el("strong", { class: tone(live?.unrealized_pnl || 0), text: fmtSigned(live?.unrealized_pnl || 0) })),
      ),
      switches,
      el(
        "footer",
        { class: "row", style: { borderTop: "1px solid var(--border)", paddingTop: "12px" } },
        btn("Trade history", { size: "sm", onClick: () => go(`#/p/${platform.id}`) }),
        btn("Test feed", { size: "sm", variant: "ghost", iconName: "activity", onClick: () => testFeed(platform, feedNote) }),
        platform.docs_url
          ? el("a", { href: platform.docs_url, target: "_blank", rel: "noreferrer noopener", class: "mono-note", text: "API docs ↗" })
          : null,
        el(
          "span",
          { class: "mono-note", style: { marginLeft: "auto" } },
          `${(platform.credentials || []).length} key${(platform.credentials || []).length === 1 ? "" : "s"} stored`,
        ),
      ),
      feedNote,
    );
  }

  async function testFeed(platform, note) {
    if (note.dataset.busy === "1") return;
    note.dataset.busy = "1";
    note.removeAttribute("data-tone");
    note.textContent = `Probing the ${platform.kind} feed (${platform.name})…`;
    try {
      const result = await api.marketTest({ platform_id: platform.id });
      note.setAttribute("data-tone", result.ok ? "good" : "bad");
      note.textContent = result.ok
        ? `${platform.name} feed OK · ${result.symbol} ${result.price} · ${result.latency_ms} ms`
        : `${platform.name} feed failed · ${result.symbol} · ${result.error}`;
    } catch (error) {
      note.setAttribute("data-tone", "bad");
      note.textContent = describeError(error);
    } finally {
      note.dataset.busy = "0";
    }
  }

  async function patch(platform, payload) {
    const previous = { ...(bots.get(platform.id) || {}) };
    const focusId =
      payload.enabled !== undefined
        ? `bot-${platform.id}`
        : payload.ai_enabled !== undefined
          ? `ai-${platform.id}`
          : payload.shadow !== undefined
            ? `shadow-${platform.id}`
            : null;
    try {
      const updated = await api.patchBot(platform.id, payload);
      bots.set(platform.id, updated);
      paint();
      if (focusId) document.getElementById(focusId)?.focus();
      const label =
        payload.enabled !== undefined
          ? `Bot ${updated.enabled ? "armed" : "disarmed"} on ${platform.name}`
          : payload.ai_enabled !== undefined
            ? `AI EA ${updated.ai_enabled ? "on" : "off"} on ${platform.name}`
            : payload.shadow !== undefined
              ? `Shadow ${updated.shadow ? "on" : "off"} on ${platform.name}`
              : `Saved on ${platform.name}`;
      window.dispatchEvent(new CustomEvent("entagon:toast", { detail: { message: label } }));
      if (payload.enabled !== undefined) {
        store.set({ bots: [...bots.values()] });
      }
    } catch (error) {
      bots.set(platform.id, previous);
      paint();
      const message =
        error.code === "credential_required"
          ? `Add a ${previous.environment || "testnet"} API key for ${platform.name} in Settings before arming it.`
          : error.code === "ai_key_required"
            ? "Add an AI API key in Settings before enabling AI EA trading."
            : error.code === "bot_running"
              ? "Turn the bot off before switching its environment."
              : describeError(error);
      window.dispatchEvent(
        new CustomEvent("entagon:toast", { detail: { message, variant: error.code ? "warn" : "error" } }),
      );
    }
  }

  async function load() {
    host.replaceChildren(loadingPanel("Reading platform switches"));
    paintMarketBar();
    try {
      const [platformList, botList, overviewRow, summary] = await Promise.all([
        api.getPlatforms(),
        api.getBots(),
        api.getOverview(queryEnv),
        api.getDailySummary({ date: todayIso(), environment: queryEnv }),
      ]);
      platforms = platformList.items;
      bots = new Map(botList.map((bot) => [bot.platform_id, bot]));
      overview = overviewRow;
      summaryRows = summary.platforms || [];
      store.set({ platforms, bots: botList });
      paint();
    } catch (error) {
      host.replaceChildren(errorState(error, load));
    }
  }

  load();
  return { node: root };
}
