/* DOM builder, formatters and shared UI states. */
import { icon } from "./icons.js";

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  applyAttrs(node, attrs);
  append(node, children);
  return node;
}

export function svgEl(tag, attrs = {}, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  applyAttrs(node, attrs);
  append(node, children);
  return node;
}

function applyAttrs(node, attrs) {
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key === "style" && typeof value === "object") Object.assign(node.style, value);
    else if (key === "aria") {
      for (const [k, v] of Object.entries(value)) node.setAttribute(`aria-${k}`, String(v));
    } else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (value === true) node.setAttribute(key, "");
    else node.setAttribute(key, String(value));
  }
}

export function append(node, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

/* ------------------------------------------------------------------ numbers */
const money2 = new Intl.NumberFormat("en-US", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const money0 = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });

export function fmtMoney(value, currency) {
  const n = Number(value || 0);
  const text = Math.abs(n) >= 1_000_000 ? money0.format(n) : money2.format(n);
  return currency ? `${text} ${currency}` : text;
}

export function fmtSigned(value, currency) {
  const n = Number(value || 0);
  const sign = n > 0 ? "+" : n < 0 ? "\u2212" : "";
  return `${sign}${fmtMoney(Math.abs(n), currency)}`;
}

export function fmtPrice(value) {
  const n = Number(value || 0);
  const abs = Math.abs(n);
  const digits = abs >= 1000 ? 2 : abs >= 10 ? 3 : abs >= 1 ? 4 : 6;
  return new Intl.NumberFormat("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(n);
}

export function fmtQty(value) {
  const n = Number(value || 0);
  const digits = Number.isInteger(n) ? 0 : Math.min(6, String(n).split(".")[1]?.length ?? 2);
  return new Intl.NumberFormat("en-US", { maximumFractionDigits: digits }).format(n);
}

export function fmtPct(value, digits = 2) {
  const n = Number(value || 0);
  const sign = n > 0 ? "+" : n < 0 ? "\u2212" : "";
  return `${sign}${Math.abs(n).toFixed(digits)}%`;
}

export function tone(value) {
  const n = Number(value || 0);
  return n > 0 ? "pos" : n < 0 ? "neg" : "muted";
}

/* ------------------------------------------------------------------ time */
const dateFmt = new Intl.DateTimeFormat(undefined, { month: "short", day: "2-digit" });
const timeFmt = new Intl.DateTimeFormat(undefined, {
  month: "short",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
});

export function fmtDate(iso) {
  if (!iso) return "—";
  return dateFmt.format(new Date(iso));
}

export function fmtDateTime(iso) {
  if (!iso) return "—";
  return timeFmt.format(new Date(iso));
}

export function fmtAgo(iso) {
  if (!iso) return "—";
  const diff = Date.now() - new Date(iso).getTime();
  if (Number.isNaN(diff)) return "—";
  const min = Math.round(diff / 60000);
  if (min < 1) return "just now";
  if (min < 60) return `${min}m ago`;
  const hours = Math.round(min / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  if (days < 30) return `${days}d ago`;
  return fmtDate(iso);
}

export function fmtClock(iso) {
  if (!iso) return "—";
  return new Date(iso).toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function titleCase(value) {
  return String(value || "")
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

/* ------------------------------------------------------------------ atoms */
export function eyebrow(text) {
  return el("span", { class: "eyebrow", text });
}

export function chip(text, variant = "") {
  return el("span", { class: `chip ${variant ? `chip--${variant}` : ""}`.trim(), text });
}

export function tag(text) {
  return el("span", { class: "tag", text });
}

export function sectionHead({ eyebrowText, title, sub, actions }) {
  return el(
    "div",
    { class: "section-head" },
    el(
      "div",
      { class: "section-head__text" },
      eyebrowText ? eyebrow(eyebrowText) : null,
      el("h2", { class: "section-title", text: title }),
      sub ? el("p", { class: "section-sub", text: sub }) : null,
    ),
    actions ? el("div", { class: "row" }, actions) : null,
  );
}

export function stat({ label, value, meta, accent = false, id }) {
  return el(
    "div",
    { class: `stat${accent ? " stat--accent" : ""}`, id },
    el("span", { class: "stat__label", text: label }),
    el("span", { class: "stat__value", text: value }),
    meta ? el("span", { class: "stat__meta" }, meta) : null,
  );
}

export function btn(label, { onClick, variant = "", size = "", iconName, type = "button", disabled, ariaLabel } = {}) {
  const node = el(
    "button",
    {
      class: `btn ${variant ? `btn--${variant}` : ""} ${size ? `btn--${size}` : ""}`.trim(),
      type,
      disabled: disabled || undefined,
      "aria-label": ariaLabel,
      onClick,
    },
    iconName ? icon(iconName) : null,
    label ? el("span", { text: label }) : null,
  );
  return node;
}

/* ------------------------------------------------------------------ states */
export function skeletonStats(count = 4) {
  return el(
    "div",
    { class: "skeleton-stats", "aria-hidden": "true" },
    Array.from({ length: count }, () => el("span", { class: "skel skel--stat" })),
  );
}

export function skeletonRows(count = 5) {
  return el(
    "div",
    { class: "skeleton-grid", "aria-hidden": "true", style: { padding: "16px" } },
    el("span", { class: "skel skel--title" }),
    Array.from({ length: count }, () => el("span", { class: "skel skel--row" })),
  );
}

export function loadingPanel(message = "Loading") {
  return el(
    "div",
    { class: "panel", role: "status", "aria-live": "polite" },
    el(
      "div",
      { class: "panel__body" },
      el("span", { class: "eyebrow", text: message }),
      el("div", { style: { marginTop: "16px" } }, skeletonRows(4)),
    ),
  );
}

export function emptyState({ title, body, action }) {
  return el(
    "div",
    { class: "state" },
    el("h3", { class: "state__title", text: title }),
    body ? el("p", { class: "state__body", text: body }) : null,
    action || null,
  );
}

export function errorState(error, retry) {
  return el(
    "div",
    { class: "state state--error", role: "alert" },
    el("h3", { class: "state__title", text: "The desk could not read that" }),
    el("p", { class: "state__body", text: describeError(error) }),
    retry ? btn("Retry", { onClick: retry, variant: "primary" }) : null,
  );
}

export function describeError(error) {
  if (!error) return "Unknown error.";
  if (error.authChallenge) return "Your API token is no longer valid. Sign in again.";
  if (error.status === 429) return "Rate limited by the API. Wait a few seconds and retry.";
  if (error.status === 0 || error.name === "TypeError") {
    return "The API is unreachable. Check that `entagon serve` is running.";
  }
  return error.message || "Request failed.";
}

export function banner({ title, body, variant = "", actions }) {
  return el(
    "div",
    { class: `banner${variant ? ` banner--${variant}` : ""}`, role: variant === "error" ? "alert" : "status" },
    el("div", { class: "stack stack--tight" }, title ? el("strong", { class: "banner__title", text: title }) : null, body ? el("span", { text: body }) : null),
    actions ? el("div", { class: "banner__actions" }, actions) : null,
  );
}

/* ------------------------------------------------------------------ toast */
export function toast(message, variant = "") {
  const host = document.getElementById("toasts");
  if (!host) return;
  const node = el("div", { class: `toast${variant ? ` toast--${variant}` : ""}`, text: message });
  host.appendChild(node);
  setTimeout(() => {
    node.style.opacity = "0";
    node.style.transition = "opacity 200ms ease-in";
    setTimeout(() => node.remove(), 220);
  }, 4800);
}

/* ------------------------------------------------------------------ chart */
export function barChart(rows, { formatValue = (v) => fmtSigned(v), emptyLabel = "Nothing to chart yet" } = {}) {
  if (!rows.length) {
    return el("p", { class: "mono-note", style: { padding: "24px" }, text: emptyLabel });
  }
  const max = Math.max(...rows.map((r) => Math.abs(Number(r.value) || 0)), 1);
  return el(
    "div",
    { class: "chart", role: "img", "aria-label": "Realized profit and loss by platform" },
    rows.map((row, index) => {
      const value = Number(row.value) || 0;
      const width = Math.max(1.5, (Math.abs(value) / max) * 50);
      const bar = el("span", {
        class: `chart__bar chart__bar--${value < 0 ? "neg" : "pos"}`,
        style: value < 0 ? { right: "50%", width: `${width}%` } : { left: "50%", width: `${width}%` },
      });
      return el(
        "div",
        { class: "chart__row", style: { "--i": index } },
        el("span", { class: "chart__name", text: row.label, title: row.label }),
        el("span", { class: "chart__track" }, bar),
        el("span", { class: `chart__value ${tone(value)}`, text: formatValue(value) }),
      );
    }),
  );
}

/* ------------------------------------------------------------------ misc */
export function envChip(environment) {
  const label = String(environment || "").toUpperCase();
  const variant = environment === "live" ? "live" : environment === "testnet" ? "testnet" : "paper";
  return chip(label, variant);
}

export function segmented(options, current, onChange, label) {
  return el(
    "div",
    { class: "segmented", role: "group", "aria-label": label || "Filter" },
    options.map((option) =>
      el("button", {
        type: "button",
        class: "segmented__btn",
        "aria-pressed": option.value === current ? "true" : "false",
        text: option.label,
        onClick: () => onChange(option.value),
      }),
    ),
  );
}

export function field({ label, id, control, hint, error, required }) {
  return el(
    "label",
    { class: "field", for: id },
    el("span", { class: "field__label", text: required ? `${label} *` : label }),
    control,
    hint ? el("span", { class: "field__hint", text: hint }) : null,
    error ? el("span", { class: "field__error", text: error }) : null,
  );
}

export function switchControl({ label, checked, onChange, disabled, id }) {
  const input = el("input", {
    type: "checkbox",
    role: "switch",
    id,
    checked: checked || undefined,
    disabled: disabled || undefined,
    onChange: (event) => onChange(event.currentTarget.checked),
  });
  return el(
    "label",
    { class: "switch", for: id },
    input,
    el("span", { class: "switch__track" }),
    el("span", { class: "switch__text", text: label }),
  );
}
