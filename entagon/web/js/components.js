/* Shared desk components: stat band, balances, positions, trades, summary. */
import { platformName } from "./store.js";
import {
  chip,
  el,
  envChip,
  fmtDateTime,
  fmtMoney,
  fmtPct,
  fmtPrice,
  fmtQty,
  fmtSigned,
  titleCase,
  tone,
} from "./ui.js";

export function totalsByCurrency(balances) {
  const totals = new Map();
  for (const row of balances?.items || []) {
    const currency = row.currency || "USD";
    totals.set(currency, (totals.get(currency) || 0) + Number(row.equity || 0));
  }
  return [...totals.entries()].sort((a, b) => b[1] - a[1]);
}

export function statsBand(items) {
  return el(
    "div",
    { class: "statband" },
    items.map((item) =>
      el(
        "div",
        { class: `stat${item.accent ? " stat--accent" : ""}` },
        el("span", { class: "stat__label", text: item.label }),
        el("span", { class: `stat__value ${item.valueClass || ""}`.trim(), text: item.value }),
        item.meta ? el("span", { class: "stat__meta" }, item.meta) : null,
      ),
    ),
  );
}

export function botBadge(platform) {
  if (!platform) return chip("No bot");
  if (platform.ai_enabled) return chip("AI EA", "live");
  if (platform.bot_enabled) return chip("Bot on", "live");
  return chip("Bot off");
}

function platformLink(id, goPlatform, className = "") {
  return el(
    "a",
    {
      href: `#/p/${encodeURIComponent(id)}`,
      class: className,
      onClick: (event) => {
        event.preventDefault();
        goPlatform(id);
      },
    },
    platformName(id),
  );
}

export function balancesTable(platforms, { goPlatform }) {
  const head = el(
    "thead",
    {},
    el(
      "tr",
      {},
      ["Platform", "Kind", "Modes", "Equity", "Open", "Bot", ""].map((label, index) =>
        el("th", { text: label, scope: "col", class: index === 3 || index === 4 ? "num" : "" }),
      ),
    ),
  );

  const body = el(
    "tbody",
    {},
    platforms.map((platform, index) =>
      el(
        "tr",
        { style: { "--i": index } },
        el("td", { "data-label": "Platform" }, platformLink(platform.platform_id, goPlatform, "sym")),
        el("td", { "data-label": "Kind", class: "muted", text: titleCase(platform.kind) }),
        el(
          "td",
          { "data-label": "Modes" },
          el("span", { class: "row", style: { gap: "4px" } }, (platform.environments || []).map((env) => envChip(env))),
        ),
        el("td", { "data-label": "Equity", class: "num", text: fmtMoney(platform.equity) }),
        el("td", { "data-label": "Open", class: "num", text: String(platform.open_positions) }),
        el("td", { "data-label": "Bot" }, botBadge(platform)),
        el("td", { "aria-hidden": "true", class: "num faint", text: "\u2192" }),
      ),
    ),
  );

  return el("div", { class: "table-wrap" }, el("table", { class: "table table--stack" }, head, body));
}

export function positionsTable(positions, { goPlatform, emptyLabel = "No open positions" } = {}) {
  if (!positions.length) {
    return el(
      "div",
      { class: "panel__body" },
      el("p", { class: "mono-note", text: `${emptyLabel}. The tape refreshes every few seconds.` }),
    );
  }

  const head = el(
    "thead",
    {},
    el(
      "tr",
      {},
      ["Symbol", "Side", "Platform", "Strategy", "Qty", "Entry", "Mark", "P&L"].map((label, index) =>
        el("th", { text: label, scope: "col", class: index >= 4 ? "num" : "" }),
      ),
    ),
  );

  const body = el(
    "tbody",
    {},
    positions.map((position, index) =>
      el(
        "tr",
        { style: { "--i": index } },
        el("td", { "data-label": "Symbol" }, el("span", { class: "sym", text: position.symbol })),
        el(
          "td",
          { "data-label": "Side" },
          el("span", { class: `side side--${position.side}`, text: position.side === "short" ? "Short" : "Long" }),
        ),
        el("td", { "data-label": "Platform" }, platformLink(position.platform_id, goPlatform)),
        el("td", { "data-label": "Strategy" }, el("span", { class: "tag", text: titleCase(position.strategy) })),
        el("td", { "data-label": "Qty", class: "num", text: fmtQty(position.quantity) }),
        el("td", { "data-label": "Entry", class: "num", text: fmtPrice(position.entry_price) }),
        el("td", { "data-label": "Mark", class: "num", text: fmtPrice(position.mark_price) }),
        el(
          "td",
          { "data-label": "P&L", class: "num" },
          el("span", { class: tone(position.unrealized_pnl), text: fmtSigned(position.unrealized_pnl) }),
          el("span", { class: `muted ${tone(position.pnl_pct)}`, text: ` ${fmtPct(position.pnl_pct)}` }),
        ),
      ),
    ),
  );

  return el("div", { class: "table-wrap" }, el("table", { class: "table table--stack" }, head, body));
}

export function tradesTable(trades) {
  const head = el(
    "thead",
    {},
    el(
      "tr",
      {},
      ["Closed", "Symbol", "Side", "Strategy", "Qty", "Entry", "Exit", "Fees", "Realized"].map((label, index) =>
        el("th", { text: label, scope: "col", class: index >= 4 ? "num" : "" }),
      ),
    ),
  );

  const body = el(
    "tbody",
    {},
    trades.map((trade, index) =>
      el(
        "tr",
        { style: { "--i": index } },
        el("td", { "data-label": "Closed", class: "muted", text: fmtDateTime(trade.closed_at) }),
        el("td", { "data-label": "Symbol" }, el("span", { class: "sym", text: trade.symbol })),
        el("td", { "data-label": "Side" }, el("span", { class: `side side--${trade.side}`, text: trade.side })),
        el("td", { "data-label": "Strategy" }, el("span", { class: "tag", text: titleCase(trade.strategy) })),
        el("td", { "data-label": "Qty", class: "num", text: fmtQty(trade.quantity) }),
        el("td", { "data-label": "Entry", class: "num", text: fmtPrice(trade.entry_price) }),
        el("td", { "data-label": "Exit", class: "num", text: fmtPrice(trade.exit_price) }),
        el("td", { "data-label": "Fees", class: "num muted", text: fmtMoney(trade.fees) }),
        el("td", {
          "data-label": "Realized",
          class: `num ${tone(trade.realized_pnl)}`,
          text: fmtSigned(trade.realized_pnl),
        }),
      ),
    ),
  );

  return el("div", { class: "table-wrap" }, el("table", { class: "table table--stack" }, head, body));
}

export function summaryTable(rows) {
  const head = el(
    "thead",
    {},
    el(
      "tr",
      {},
      ["Platform", "Mode", "Capital", "Take profit", "Stop loss", "Realized", "Fees", "Trades", "Win rate"].map(
        (label, index) => el("th", { text: label, scope: "col", class: index >= 2 ? "num" : "" }),
      ),
    ),
  );

  const body = el(
    "tbody",
    {},
    rows.map((row, index) =>
      el(
        "tr",
        { style: { "--i": index } },
        el("td", { "data-label": "Platform" }, el("span", { class: "sym", text: row.platform_name })),
        el("td", { "data-label": "Mode" }, envChip(row.environment)),
        el("td", { "data-label": "Capital", class: "num", text: fmtMoney(row.capital) }),
        el("td", { "data-label": "Take profit", class: "num pos", text: fmtMoney(row.take_profit) }),
        el("td", { "data-label": "Stop loss", class: "num neg", text: fmtSigned(row.stop_loss) }),
        el("td", { "data-label": "Realized", class: `num ${tone(row.realized_pnl)}`, text: fmtSigned(row.realized_pnl) }),
        el("td", { "data-label": "Fees", class: "num muted", text: fmtMoney(row.fees) }),
        el("td", { "data-label": "Trades", class: "num", text: String(row.trades) }),
        el("td", { "data-label": "Win rate", class: "num", text: `${(Number(row.win_rate) * 100).toFixed(0)}%` }),
      ),
    ),
  );

  return el("div", { class: "table-wrap" }, el("table", { class: "table table--stack" }, head, body));
}
