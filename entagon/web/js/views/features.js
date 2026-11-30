/* Feature board: every capability the desk ships, whether it is on, and where to switch it. */
import * as api from "../api.js";
import { statsBand } from "../components.js";
import { btn, chip, el, emptyState, errorState, loadingPanel, sectionHead } from "../ui.js";

const GROUP_ORDER = ["Trading", "AI brain", "Signals", "Risk guardrails"];

function groupOrder(name) {
  const index = GROUP_ORDER.indexOf(name);
  return index === -1 ? GROUP_ORDER.length : index;
}

export function featuresView({ go }) {
  const root = el("div", { class: "stack" });
  const host = el("div", { class: "stack" });
  let cancelled = false;
  let inflight = null;

  const head = sectionHead({
    eyebrowText: "FEATURES",
    title: "What the desk is running.",
    sub: "Every switch the bot reads on its next pass: on means it is live now, off means it is available but not switched on.",
    actions: btn("Refresh", { size: "sm", iconName: "refresh", onClick: () => load() }),
  });
  root.append(head, host);

  function row(item) {
    const status = item.on
      ? chip("On", "on")
      : chip("Off", "off");
    return el(
      "li",
      { class: "feature-row", dataset: { feature: item.key, state: item.on ? "on" : "off" } },
      el(
        "div",
        { class: "feature-row__text" },
        el("span", { class: "feature-row__label", text: item.label }),
        el("span", { class: "feature-row__detail", text: item.detail }),
        el("span", { class: "feature-row__hint", text: item.hint }),
      ),
      el(
        "div",
        { class: "feature-row__status" },
        status,
        item.where && item.link
          ? btn(item.where, { size: "sm", variant: "ghost", onClick: () => go(item.link) })
          : null,
      ),
    );
  }

  function group(name, items) {
    const onCount = items.filter((item) => item.on).length;
    return el(
      "section",
      { class: "panel panel--flush", "aria-label": name },
      el(
        "div",
        { class: "feature-group" },
        el(
          "div",
          { class: "feature-group__head" },
          el("h3", { class: "feature-group__title", text: name }),
          el("span", {
            class: "mono-note",
            text: `${onCount} of ${items.length} on`,
            "data-tone": onCount ? "good" : "",
          }),
        ),
        el("ul", { class: "feature-list" }, items.map(row)),
      ),
    );
  }

  function paint(data) {
    if (!data.items.length) {
      host.replaceChildren(
        emptyState({
          title: "No features reported",
          body: "The API returned an empty board. Reload the desk.",
          action: btn("Retry", { onClick: load }),
        }),
      );
      return;
    }
    const groups = new Map();
    for (const item of data.items) {
      if (!groups.has(item.group)) groups.set(item.group, []);
      groups.get(item.group).push(item);
    }
    const names = [...groups.keys()].sort((a, b) => groupOrder(a) - groupOrder(b));
    host.replaceChildren(
      statsBand([
        { label: "Switched on", value: String(data.on_count), accent: true },
        { label: "Still off", value: String(data.off_count) },
        { label: "Total", value: String(data.items.length) },
      ]),
      ...names.map((name) => group(name, groups.get(name))),
    );
  }

  async function load() {
    if (inflight) inflight.abort();
    inflight = new AbortController();
    host.replaceChildren(loadingPanel("Reading feature switches"));
    try {
      const data = await api.getFeatures(inflight.signal);
      if (cancelled) return;
      paint(data);
    } catch (error) {
      if (cancelled || error.name === "AbortError") return;
      host.replaceChildren(errorState(error, load));
    }
  }

  load();
  return {
    node: root,
    destroy() {
      cancelled = true;
      if (inflight) inflight.abort();
    },
  };
}
