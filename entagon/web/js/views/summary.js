import * as api from "../api.js";
import { statsBand, summaryTable } from "../components.js";
import { store } from "../store.js";
import {
  barChart,
  btn,
  el,
  emptyState,
  errorState,
  fmtMoney,
  fmtSigned,
  loadingPanel,
  sectionHead,
  segmented,
  tone,
} from "../ui.js";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function todayIso() {
  const now = new Date();
  const pad = (value) => String(value).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

function monthIso() {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
}

export function summaryView() {
  const queryEnv = store.environment === "all" ? undefined : store.environment;
  const root = el("div", { class: "stack" });

  let mode = "daily";
  let date = todayIso();
  let month = monthIso();

  const totalsHost = el("div");
  const chartHost = el("div");
  const tableHost = el("div");
  let lastPayload = null;

  const periodControl = el("div", { class: "row" });
  const head = sectionHead({
    eyebrowText: "DAILY / MONTHLY",
    title: "The ledger, by period.",
    sub: "Capital, take profit and stop loss for every platform — one row per venue and mode.",
    actions: periodControl,
  });

  const note = el(
    "p",
    { class: "mono-note" },
    "Take profit is the sum of winning closes and stop loss the sum of losing closes. Realized is the net result as recorded per trade; fees are listed separately.",
  );

  root.append(head, totalsHost, note, el("section", { class: "stack" }, sectionHead({ eyebrowText: "SHAPE", title: "Realized per platform" }), chartHost), el("section", { class: "stack" }, sectionHead({ eyebrowText: "LEDGER", title: "Rows" }), tableHost));

  function paintControls() {
    const picker =
      mode === "daily"
        ? el("input", {
            class: "input",
            type: "date",
            value: date,
            style: { width: "auto" },
            "aria-label": "Ledger date",
            max: todayIso(),
            onChange: (event) => {
              date = event.currentTarget.value || todayIso();
              load();
            },
          })
        : el("input", {
            class: "input",
            type: "month",
            value: month,
            style: { width: "auto" },
            "aria-label": "Ledger month",
            max: monthIso(),
            onChange: (event) => {
              month = event.currentTarget.value || monthIso();
              load();
            },
          });

    periodControl.replaceChildren(
      segmented(
        [
          { value: "daily", label: "Daily" },
          { value: "monthly", label: "Monthly" },
        ],
        mode,
        (value) => {
          mode = value;
          paintControls();
          load();
        },
        "Period",
      ),
      picker,
      btn("Refresh", { size: "sm", iconName: "refresh", onClick: () => load() }),
    );
  }

  function paint(payload) {
    const rows = payload.platforms || [];
    const totals = payload.totals || {};

    if (!rows.length) {
      totalsHost.replaceChildren();
      chartHost.replaceChildren();
      tableHost.replaceChildren(
        emptyState({
          title: mode === "daily" ? "Nothing booked today" : "Nothing booked this month",
          body: "No platform reported trades for this period. Pick another date, or load the demo set with `entagon db seed --demo`.",
          action: btn("Today", {
            onClick: () => {
              date = todayIso();
              month = monthIso();
              paintControls();
              load();
            },
          }),
        }),
      );
      return;
    }

    totalsHost.replaceChildren(
      statsBand([
        { label: "CAPITAL AT OPEN", value: fmtMoney(totals.capital), meta: `${rows.length} platform rows` },
        { label: "TAKE PROFIT", value: fmtMoney(totals.take_profit), valueClass: "pos", meta: "Gross wins" },
        { label: "STOP LOSS", value: fmtSigned(totals.stop_loss), valueClass: "neg", meta: "Gross losses" },
        {
          label: "REALIZED",
          value: fmtSigned(totals.realized_pnl),
          valueClass: tone(totals.realized_pnl),
          meta: `${totals.trades} trades · ${fmtMoney(totals.fees)} fees`,
          accent: true,
        },
      ]),
    );

    const chartRows = rows.map((row) => ({
      label: `${row.platform_name} · ${row.environment}`,
      value: row.realized_pnl,
    }));
    chartHost.replaceChildren(
      el(
        "div",
        { class: "panel" },
        barChart(chartRows),
        el(
          "div",
          { class: "chart__legend" },
          el("span", { text: "▲ profit" }),
          el("span", { text: "▼ loss" }),
          el("span", { text: `Period: ${new Date(payload.period_start).toLocaleDateString()} → ${new Date(payload.period_end).toLocaleDateString()}` }),
        ),
      ),
    );

    tableHost.replaceChildren(el("div", { class: "panel panel--flush" }, summaryTable(rows)));
  }

  async function load() {
    loading();
    try {
      const payload =
        mode === "daily"
          ? await api.getDailySummary({ date, environment: queryEnv })
          : await api.getMonthlySummary({ month, environment: queryEnv });
      lastPayload = payload;
      paint(payload);
    } catch (error) {
      totalsHost.replaceChildren(errorState(error, load));
      chartHost.replaceChildren();
      tableHost.replaceChildren();
    }
  }

  function loading() {
    totalsHost.replaceChildren(loadingPanel("Building the ledger"));
    chartHost.replaceChildren();
    tableHost.replaceChildren();
  }

  paintControls();
  load();
  return {
    node: root,
    destroy() {
      lastPayload = null;
    },
  };
}

export const MONTH_LABELS = MONTHS;
