import * as api from "../api.js";
import { platformName } from "../store.js";
import {
  banner,
  btn,
  el,
  emptyState,
  errorState,
  eyebrow,
  fmtAgo,
  fmtDateTime,
  loadingPanel,
  sectionHead,
  titleCase,
} from "../ui.js";

export function newsView() {
  const root = el("div", { class: "stack" });
  const syncButton = btn("Sync feeds", { size: "sm", iconName: "refresh", onClick: () => sync() });
  const filtersHost = el("div");
  const resultHost = el("div");
  const listHost = el("div");
  const footHost = el("div");

  const head = sectionHead({
    eyebrowText: "NEWS / FEEDS",
    title: "Headlines that move the book.",
    sub: "Per-platform feeds plus the general market wire. Sync pulls the allowlisted sources now.",
    actions: syncButton,
  });

  root.append(
    head,
    resultHost,
    el("section", { class: "stack" }, el("div", { class: "filters", role: "group", "aria-label": "Filter news by platform" }, filtersHost), listHost, footHost),
  );

  let filter = "all";
  let items = [];
  let cursor = null;
  let sources = [];

  function filterOptions() {
    const options = [{ value: "all", label: "All" }, { value: "general", label: "General" }];
    const platformIds = [...new Set(sources.map((source) => source.platform_id).filter(Boolean))];
    for (const id of platformIds) {
      options.push({ value: id, label: platformName(id) });
    }
    return options;
  }

  function paintFilters() {
    filtersHost.replaceChildren(
      ...filterOptions().map((option) =>
        el("button", {
          type: "button",
          class: "chip-filter",
          "aria-pressed": filter === option.value ? "true" : "false",
          text: option.label,
          onClick: () => {
            filter = option.value;
            paintFilters();
            reload();
          },
        }),
      ),
    );
  }

  function newsItem(item, index) {
    return el(
      "article",
      { class: "news-item", style: { "--i": index } },
      el(
        "div",
        { class: "news-item__meta" },
        el("span", { class: "news-item__source", text: item.source }),
        el("span", { text: item.platform_id ? platformName(item.platform_id) : "General" }),
        el("time", { datetime: item.published_at, title: fmtDateTime(item.published_at), text: fmtAgo(item.published_at) }),
      ),
      el(
        "div",
        {},
        el(
          "a",
          { class: "news-item__title", href: item.url, target: "_blank", rel: "noreferrer noopener" },
          item.title,
          el("span", { class: "faint", text: " ↗" }),
        ),
        item.summary ? el("p", { class: "news-item__summary", text: item.summary }) : null,
      ),
      el("span", { class: "mono-note", text: titleCase(item.platform_id || "wire") }),
    );
  }

  function paintList() {
    if (!items.length) {
      listHost.replaceChildren(
        emptyState({
          title: "No headlines for this filter",
          body: "Sync the allowlisted feeds to pull the latest items, or pick another platform filter.",
          action: btn("Sync feeds", { onClick: () => sync() }),
        }),
      );
      footHost.replaceChildren();
      return;
    }
    listHost.replaceChildren(
      el("div", { class: "panel panel--flush news-list" }, items.map((item, index) => newsItem(item, index))),
    );
    footHost.replaceChildren(
      cursor
        ? el(
            "div",
            { class: "row" },
            btn("Load more", {
              size: "sm",
              onClick: async (event) => {
                const button = event.currentTarget;
                button.disabled = true;
                try {
                  const page = await api.getNews({
                    platform_id: filter === "all" ? undefined : filter,
                    cursor,
                    limit: 20,
                  });
                  items = items.concat(page.items || []);
                  cursor = page.next_cursor;
                  paintList();
                } catch (error) {
                  button.disabled = false;
                  footHost.appendChild(errorState(error, () => {}));
                }
              },
            }),
          )
        : el("p", { class: "mono-note", text: `${items.length} headline${items.length === 1 ? "" : "s"} loaded` }),
    );
  }

  async function reload() {
    listHost.replaceChildren(loadingPanel("Reading feeds"));
    footHost.replaceChildren();
    try {
      const page = await api.getNews({ platform_id: filter === "all" ? undefined : filter, limit: 20 });
      items = page.items || [];
      cursor = page.next_cursor;
      paintList();
    } catch (error) {
      if (error.name === "AbortError") return;
      listHost.replaceChildren(errorState(error, reload));
    }
  }

  async function sync() {
    const span = syncButton.querySelector("span");
    syncButton.disabled = true;
    span.textContent = "Syncing…";
    try {
      const result = await api.syncNews();
      const failed = (result.sources || []).filter((source) => source.error);
      resultHost.replaceChildren(
        banner({
          title: `${result.inserted} new headline${result.inserted === 1 ? "" : "s"}`,
          body: failed.length
            ? `${failed.length} of ${result.sources.length} sources failed: ${failed.map((source) => `${source.name} (${source.error})`).join(", ")}`
            : `${result.sources.length} sources answered cleanly.`,
          variant: failed.length ? "warn" : "ok",
        }),
      );
      await reload();
      window.dispatchEvent(
        new CustomEvent("entagon:toast", { detail: { message: `Feed sync finished · ${result.inserted} new` } }),
      );
    } catch (error) {
      resultHost.replaceChildren(
        banner({ title: "Sync failed", body: error.message, variant: "error" }),
      );
    } finally {
      syncButton.disabled = false;
      span.textContent = "Sync feeds";
    }
  }

  async function load() {
    filtersHost.replaceChildren(el("span", { class: "skel", style: { width: "160px", height: "34px" } }));
    try {
      const [sourceList] = await Promise.all([api.getNewsSources(), reload()]);
      sources = sourceList || [];
      paintFilters();
    } catch (error) {
      if (error.name === "AbortError") return;
      listHost.replaceChildren(errorState(error, load));
    }
  }

  load();
  return { node: root };
}
