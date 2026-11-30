import * as api from "./js/api.js";
import { icon } from "./js/icons.js";
import { store } from "./js/store.js";
import { btn, el, segmented, toast } from "./js/ui.js";
import { featuresView } from "./js/views/features.js";
import { homeView } from "./js/views/home.js";
import { loginView } from "./js/views/login.js";
import { newsView } from "./js/views/news.js";
import { platformDetailView } from "./js/views/platform.js";
import { platformsView } from "./js/views/platforms.js";
import { settingsView } from "./js/views/settings.js";
import { summaryView } from "./js/views/summary.js";
import { workerView } from "./js/views/worker.js";

const NAV = [
  { key: "home", hash: "#/", label: "Home", title: "Home", icon: "home" },
  { key: "platforms", hash: "#/platforms", label: "Select Platform", short: "Platforms", title: "Select Platform", icon: "grid" },
  { key: "worker", hash: "#/worker", label: "Worker", title: "Worker History", icon: "refresh" },
  { key: "summary", hash: "#/summary", label: "Summary", title: "Daily / Monthly Summary", icon: "chart" },
  { key: "news", hash: "#/news", label: "News", title: "News", icon: "news" },
  { key: "features", hash: "#/features", label: "Features", title: "Features", icon: "check" },
  { key: "settings", hash: "#/settings", label: "Settings", title: "Settings", icon: "sliders" },
];

const ENV_OPTIONS = [
  { value: "all", label: "All modes" },
  { value: "paper", label: "Paper" },
  { value: "testnet", label: "Testnet" },
  { value: "live", label: "Live" },
];

const appRoot = document.getElementById("app");
let shell = null;
let current = null;
let liveController = null;
let liveTimer = null;
let liveAttempt = 0;

/* ------------------------------------------------------------------ routing */
function parseRoute() {
  const hash = window.location.hash.replace(/^#\/?/, "");
  const [head, param] = hash.split("/").filter(Boolean);
  return { head: head || "home", param: param ? decodeURIComponent(param) : null };
}

function routeKey(route) {
  if (route.head === "p") return "platforms";
  return NAV.some((item) => item.key === route.head) ? route.head : "home";
}

function renderRoute({ focus = false } = {}) {
  if (!shell) return;
  const route = parseRoute();
  const key = routeKey(route);
  const navItem = NAV.find((item) => item.key === key);

  if (current?.destroy) current.destroy();
  shell.main.replaceChildren();
  current = null;

  const go = (hash) => {
    if (window.location.hash === hash) renderRoute({ focus: true });
    else window.location.hash = hash;
  };

  try {
    if (route.head === "p" && route.param) {
      current = platformDetailView({ platformId: route.param, go });
    } else if (route.head === "platforms") {
      current = platformsView({ go });
    } else if (route.head === "worker") {
      current = workerView({ go });
    } else if (route.head === "summary") {
      current = summaryView({ go });
    } else if (route.head === "news") {
      current = newsView({ go });
    } else if (route.head === "features") {
      current = featuresView({ go });
    } else if (route.head === "settings") {
      current = settingsView({ go, onSignOut: api.isAuthRequired() ? signOut : null });
    } else {
      current = homeView({ go });
    }
  } catch (error) {
    current = {
      node: el(
        "div",
        { class: "state state--error", role: "alert" },
        el("h3", { class: "state__title", text: "This screen failed to render" }),
        el("p", { class: "state__body", text: error.message }),
      ),
    };
  }

  shell.main.replaceChildren(current.node);
  shell.setActive(key);
  document.title = `Entagon · ${navItem ? navItem.title : "Desk"}`;
  if (focus) shell.main.focus({ preventScroll: true });
}

/* ------------------------------------------------------------------ live feed */
function stopLive() {
  window.clearTimeout(liveTimer);
  liveTimer = null;
  if (liveController) liveController.abort();
  liveController = null;
}

function startLive() {
  stopLive();
  if (api.isAuthRequired() && !api.getToken()) return;
  const controller = new AbortController();
  liveController = controller;
  store.set({ live: "connecting" });
  api
    .streamOverview({
      environment: store.environment === "all" ? undefined : store.environment,
      signal: controller.signal,
      onSnapshot: (snapshot) => {
        liveAttempt = 0;
        store.set({ overview: snapshot });
      },
      onStatus: (status) => {
        store.set({ live: status });
        if (status === "offline") window.dispatchEvent(new CustomEvent("entagon:unauthorized"));
      },
    })
    .catch(() => {
      if (!controller.signal.aborted) store.set({ live: "down" });
    })
    .finally(() => {
      if (controller.signal.aborted) return;
      liveAttempt += 1;
      const wait = Math.min(30000, 4000 * liveAttempt);
      liveTimer = window.setTimeout(() => {
        if (!api.isAuthRequired() || api.getToken()) startLive();
      }, wait);
    });
}

/* ------------------------------------------------------------------ shell */
function buildShell() {
  const rail = el(
    "aside",
    { class: "rail" },
    el(
      "div",
      { class: "brand" },
      el("span", { class: "brand__mark", text: "◆" }),
      el("span", {}, el("span", { class: "brand__name", text: "Entagon" }), el("span", { class: "brand__sub", text: "Live operations" })),
    ),
    el(
      "nav",
      { class: "rail__nav", "aria-label": "Primary" },
      el("span", { class: "rail__label", text: "Command surface" }),
      NAV.map((item, index) =>
        el(
          "a",
          { class: "nav-item", href: item.hash, dataset: { route: item.key } },
          icon(item.icon, 16),
          el("span", { text: item.label }),
          el("span", { class: "nav-item__index", text: String(index + 1).padStart(2, "0") }),
        ),
      ),
    ),
    el(
      "div",
      { class: "rail__foot" },
      el(
        "div",
        { class: "feed-state" },
        el("span", { class: "dot", dataset: { feed: "" } }),
        el("span", { dataset: { feedText: "" }, text: "FEED" }),
      ),
      el("span", { class: "mono-note", text: "Self-hosted · Termux ready" }),
    ),
  );

  const titleHost = el("span", { class: "topbar__title", text: "Home" });
  const sessionHost = el(
    "span",
    { class: "topbar__session" },
    el("span", { class: "topbar__session-dot" }),
    el("span", { text: api.isAuthRequired() ? "Signed in" : "Local access" }),
  );
  const envHost = el("div", { class: "topbar__env" });
  const topFeed = el(
    "span",
    { class: "feed-state", "aria-live": "polite" },
    el("span", { class: "dot", dataset: { feed: "" } }),
    el("span", { dataset: { feedText: "" }, text: "FEED" }),
  );

  const topbar = el(
    "header",
    { class: "topbar" },
    el(
      "div",
      { class: "topbar__crumb" },
      el("span", { class: "topbar__eyebrow", text: "ENTAGON / LIVE OPERATIONS" }),
      el("span", { class: "topbar__line" }, titleHost, sessionHost),
    ),
    envHost,
    topFeed,
    api.isAuthRequired()
      ? btn("", { variant: "ghost", size: "sm", iconName: "logout", ariaLabel: "Sign out", onClick: () => signOut() })
      : null,
  );

  const main = el("main", { class: "main", id: "main", tabindex: "-1" });

  const tabbar = el(
    "nav",
    { class: "tabbar", "aria-label": "Primary" },
    NAV.map((item) => el("a", { class: "tab", href: item.hash, dataset: { route: item.key } }, icon(item.icon, 18), el("span", { text: item.short || item.label }))),
  );

  const node = el("div", { class: "app" }, rail, el("div", { class: "workspace" }, topbar, main), tabbar);

  // Below 1181px the rail is hidden and the tabbar takes over: drop the rail so the same
  // links do not exist twice in the page (hidden duplicates confuse readers and tests).
  const railQuery = window.matchMedia("(min-width: 1181px)");
  function syncRail() {
    if (railQuery.matches) {
      if (rail.parentNode !== node) node.insertBefore(rail, node.firstChild);
    } else if (rail.parentNode) {
      rail.remove();
    }
  }
  railQuery.addEventListener("change", syncRail);
  syncRail();

  function paintEnv() {
    envHost.replaceChildren(
      segmented(
        ENV_OPTIONS,
        store.environment,
        (value) => {
          if (value === store.environment) return;
          store.set({ environment: value });
          api.saveEnvironment(value);
          paintEnv();
          startLive();
          renderRoute({ focus: true });
        },
        "Trading mode",
      ),
    );
  }

  function paintFeed(status) {
    const label =
      status === "live"
        ? "LIVE"
        : status === "connecting"
          ? "CONNECTING"
          : status === "offline"
            ? "SIGNED OUT"
            : "DOWN";
    for (const dot of node.querySelectorAll("[data-feed]")) {
      dot.className = `dot ${status === "live" ? "dot--live" : status === "connecting" ? "dot--connecting" : "dot--down"}`;
    }
    for (const text of node.querySelectorAll("[data-feed-text]")) text.textContent = label;
  }

  function setActive(key) {
    for (const link of node.querySelectorAll("[data-route]")) {
      if (link.dataset.route === key) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    const navItem = NAV.find((item) => item.key === key);
    titleHost.textContent = navItem ? navItem.title : "Desk";
  }

  paintEnv();
  paintFeed(store.live);
  store.subscribe((patch) => {
    if (patch.live !== undefined) paintFeed(patch.live);
  });

  return { node, main, setActive, paintEnv };
}

/* ------------------------------------------------------------------ auth */
function showLogin(notice) {
  stopLive();
  api.clearToken();
  store.reset();
  current = null;
  shell = null;
  const view = loginView({
    notice,
    onUnlock: () => mountDesk(),
  });
  appRoot.replaceChildren(view);
  document.title = "Entagon · Operator access";
}

function mountDesk() {
  shell = buildShell();
  store.environment = api.readEnvironment();
  shell.paintEnv();
  appRoot.replaceChildren(shell.node);
  loadCatalogue();
  startLive();
  renderRoute();
  shell.main.focus({ preventScroll: true });
}

async function loadCatalogue() {
  try {
    const list = await api.getPlatforms();
    store.set({ platforms: list.items });
  } catch {
    // api() raises the sign-in event centrally whenever the server challenges the token.
  }
}

function signOut() {
  showLogin("You signed out. Paste your token to come back in.");
}

/* ------------------------------------------------------------------ boot */
window.addEventListener("hashchange", () => {
  if (shell) {
    window.scrollTo({ top: 0 });
    renderRoute({ focus: true });
  }
});

window.addEventListener("entagon:unauthorized", () => {
  if (!api.isAuthRequired()) return;
  showLogin("The API rejected this token. Sign in again with a fresh one.");
});

window.addEventListener("entagon:toast", (event) => {
  toast(event.detail?.message || "", event.detail?.variant || "");
});

store.environment = api.readEnvironment();
store.market = api.readMarket();
appRoot.replaceChildren();
await api.loadAuthMode();

if (!api.isAuthRequired() || api.getToken()) {
  mountDesk();
} else {
  showLogin(null);
}
