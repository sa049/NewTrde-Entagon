/* Worker history: what the loop did on every pass, and a button to run one now. */

import * as api from "../api.js";
import { statsBand } from "../components.js";
import { btn, el, emptyState, errorState, fmtAgo, fmtClock, fmtDateTime, loadingPanel, sectionHead, titleCase } from "../ui.js";

function fmtWait(seconds) {
  if (seconds === null || seconds === undefined) return "—";
  const total = Math.max(0, Math.round(seconds));
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  return minutes ? `${minutes}m ${rest}s` : `${rest}s`;
}

function summaryLine(row) {
  const events = (row.events || []).map((event) => event.symbol || event.status).filter(Boolean);
  const parts = [
    `${titleCase(row.strategy || "strategy")}${row.ai ? " · AI" : ""}`,
    row.orders ? `${row.orders} order${row.orders === 1 ? "" : "s"}` : "no orders",
    row.closed ? `${row.closed} closed` : null,
    events.length ? `moved: ${events.slice(0, 4).join(", ")}` : null,
    ...(row.skipped || []).slice(0, 2),
    ...(row.errors || []).map((error) => `${error.symbol || "pass"}: ${error.message}`),
  ];
  return parts.filter(Boolean).join(" · ");
}

function passDetails(pass) {
  const rows = pass.summaries || [];
  if (!rows.length) {
    return el("p", { class: "mono-note", text: "No armed bot was read on this pass." });
  }
  return el(
    "ul",
    { class: "pass-detail" },
    rows.map((row) =>
      el(
        "li",
        {},
        el("span", { class: "tag", text: `${row.platform_id} · ${row.environment}` }),
        el("span", { class: "mono-note", text: summaryLine(row) }),
      ),
    ),
  );
}

function runsTable(passes) {
  const head = el(
    "thead",
    {},
    el(
      "tr",
      {},
      ["Pass", "Trigger", "Bots", "Orders", "Closed", "Errors", "Took", "What it did"].map((label, index) =>
        el("th", { scope: "col", class: index >= 2 && index <= 6 ? "num" : "", text: label }),
      ),
    ),
  );
  const body = el(
    "tbody",
    {},
    passes.map((pass, index) =>
      el(
        "tr",
        { style: { "--i": index } },
        el("td", { "data-label": "Pass" }, el("span", { class: "mono-note", text: fmtDateTime(pass.started_at) })),
        el("td", { "data-label": "Trigger" }, el("span", { class: "tag", text: pass.trigger })),
        el("td", { "data-label": "Bots", class: "num", text: String(pass.bots) }),
        el("td", { "data-label": "Orders", class: "num", text: String(pass.orders) }),
        el("td", { "data-label": "Closed", class: "num", text: String(pass.closed) }),
        el("td", {
          "data-label": "Errors",
          class: `num ${(pass.errors || []).length ? "neg" : "muted"}`,
          text: String((pass.errors || []).length),
        }),
        el("td", { "data-label": "Took", class: "num muted", text: `${pass.duration_ms} ms` }),
        el("td", { "data-label": "What it did", "data-span": "2" }, passDetails(pass)),
      ),
    ),
  );
  return el("div", { class: "table-wrap" }, el("table", { class: "table table--stack" }, head, body));
}

export function workerView() {
  const root = el("div", { class: "stack" });
  const runButton = el("span");
  const head = sectionHead({
    eyebrowText: "WORKER",
    title: "Every pass, on the record.",
    sub: "The loop wakes just after each candle closes, analyses the armed bots and records what it did.",
    actions: el("div", { class: "row" }, runButton),
  });
  const statusHost = el("div");
  const hintHost = el("div");
  const runsHost = el("div");
  root.append(head, statusHost, hintHost, el("section", { class: "stack" }, sectionHead({ eyebrowText: "HISTORY", title: "Recent passes" }), runsHost));

  let busy = false;

  function paintRunButton() {
    runButton.replaceChildren(
      btn(busy ? "Running one pass…" : "Run one pass", {
        size: "sm",
        iconName: "play",
        disabled: busy,
        onClick: runNow,
      }),
      btn("Refresh", { size: "sm", variant: "ghost", iconName: "refresh", onClick: load }),
    );
  }

  async function runNow() {
    if (busy) return;
    busy = true;
    paintRunButton();
    try {
      const pass = await api.runWorkerOnce();
      window.dispatchEvent(
        new CustomEvent("entagon:toast", {
          detail: {
            message: `Pass done · ${pass.bots} bot${pass.bots === 1 ? "" : "s"} · ${pass.orders} order${pass.orders === 1 ? "" : "s"}${(pass.errors || []).length ? ` · ${pass.errors.length} error${pass.errors.length === 1 ? "" : "s"}` : ""}`,
            variant: (pass.errors || []).length ? "error" : "",
          },
        }),
      );
      await load();
    } catch (error) {
      window.dispatchEvent(
        new CustomEvent("entagon:toast", { detail: { message: error.message || "The pass failed.", variant: "error" } }),
      );
    } finally {
      busy = false;
      paintRunButton();
    }
  }

  async function load() {
    paintRunButton();
    runsHost.replaceChildren(loadingPanel("Reading worker history"));
    try {
      const [status, runs] = await Promise.all([api.getWorkerStatus(), api.getWorkerRuns(40)]);
      statusHost.replaceChildren(
        statsBand([
          {
            label: "State",
            value: status.recent ? "Running" : status.enabled_bots ? "Idle" : "No bot armed",
            valueClass: status.recent ? "pos" : status.enabled_bots ? "warn" : "muted",
            meta: status.last_pass
              ? `${fmtAgo(status.last_pass.started_at)} · ${fmtClock(status.last_pass.started_at)}`
              : "no pass yet",
          },
          { label: "Armed bots", value: String(status.enabled_bots), meta: `${status.ai_bots} on AI EA` },
          { label: "Next candle", value: fmtWait(status.next_candle_seconds), meta: `loop interval ${status.interval}s` },
          {
            label: "Last pass",
            value: status.last_pass ? `${status.last_pass.duration_ms} ms` : "—",
            meta: status.last_pass
              ? `${status.last_pass.orders} orders · ${status.last_pass.closed} closed · ${(status.last_pass.errors || []).length} errors`
              : "run one to start the record",
          },
        ]),
      );
      hintHost.replaceChildren(el("p", { class: "mono-note", text: status.hint }));
      if (!runs.length) {
        runsHost.replaceChildren(
          emptyState({
            title: "No pass recorded yet",
            body: "Start `entagon worker` to analyse every new candle, or press Run one pass to make one now.",
          }),
        );
        return;
      }
      runsHost.replaceChildren(runsTable(runs));
    } catch (error) {
      runsHost.replaceChildren(errorState(error, load));
    }
  }

  load();
  return { node: root };
}
