/* API client: bearer token from the desk's own login, one error type, SSE reader. */

const TOKEN_KEY = "entagon.desk.token";
const ENV_KEY = "entagon.desk.environment";
export const API_BASE = "/api/v1";

export function getToken() {
  return localStorage.getItem(TOKEN_KEY) || "";
}

export function setToken(token) {
  localStorage.setItem(TOKEN_KEY, token);
}

export function clearToken() {
  localStorage.removeItem(TOKEN_KEY);
}

/* The server says whether it needs a token; when it does not, calls go out bare. */
let authRequired = true;

export function isAuthRequired() {
  return authRequired;
}

export async function loadAuthMode() {
  try {
    const response = await fetch("/auth-mode", { headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error(`auth-mode ${response.status}`);
    const body = await response.json();
    authRequired = body.token_required !== false;
  } catch {
    authRequired = true;
  }
  return authRequired;
}

export function readEnvironment() {
  return localStorage.getItem(ENV_KEY) || "all";
}

export function saveEnvironment(value) {
  localStorage.setItem(ENV_KEY, value);
}

const MARKET_KEY = "entagon.market";

export function readMarket() {
  const value = localStorage.getItem(MARKET_KEY);
  return value === "crypto" || value === "forex" ? value : "all";
}

export function saveMarket(value) {
  localStorage.setItem(MARKET_KEY, value);
}

export class ApiError extends Error {
  constructor(status, payload, { authChallenge = false } = {}) {
    const body = (payload && payload.error) || {};
    super(body.message || `Request failed with status ${status}.`);
    this.name = "ApiError";
    this.status = status;
    this.code = body.code || "http_error";
    this.details = body.details || null;
    this.authChallenge = authChallenge;
  }
}

function isAuthChallenge(response) {
  // The API answers an unusable token with an authentication challenge, per HTTP:
  // this is the general signal, whatever status the server pairs it with.
  return Boolean(response && response.headers && response.headers.get("WWW-Authenticate"));
}

function buildUrl(path, query) {
  const url = new URL(API_BASE + path, window.location.origin);
  for (const [key, value] of Object.entries(query || {})) {
    if (value === undefined || value === null || value === "") continue;
    url.searchParams.set(key, String(value));
  }
  return url;
}

export async function api(
  path,
  { method = "GET", body, query, signal, headers = {}, announceAuth = true } = {},
) {
  const url = buildUrl(path, query);
  const token = getToken();
  const requestHeaders = { Accept: "application/json", ...headers };
  if (token) requestHeaders.Authorization = `Bearer ${token}`;
  if (body !== undefined) requestHeaders["Content-Type"] = "application/json";

  let response;
  try {
    response = await fetch(url, {
      method,
      headers: requestHeaders,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError(0, { error: { message: "The API is unreachable." } });
  }

  const text = await response.text();
  let payload = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = null;
    }
  }

  if (!response.ok) {
    const authChallenge = isAuthChallenge(response);
    if (authChallenge && announceAuth) {
      window.dispatchEvent(new CustomEvent("entagon:unauthorized"));
    }
    throw new ApiError(response.status, payload, { authChallenge });
  }
  return payload;
}

/* ------------------------------------------------------------------ reads */
export const getHealth = () => api("/healthz");
export const getOverview = (environment, signal) => api("/overview", { query: { environment }, signal });
export const getBalances = (environment, signal) => api("/balances", { query: { environment }, signal });
export const getPlatforms = (options = {}) => api("/platforms", options);
export const getBots = () => api("/bots");
export const getCredentials = () => api("/credentials");
export const getSettings = () => api("/settings");
export const getDailySummary = ({ date, environment } = {}) =>
  api("/summaries/daily", { query: { date, environment } });
export const getMonthlySummary = ({ month, environment } = {}) =>
  api("/summaries/monthly", { query: { month, environment } });
export const getTrades = ({ platform_id, environment, cursor, limit = 20 } = {}) =>
  api("/trades", { query: { platform_id, environment, cursor, limit } });
export const getPositions = ({ platform_id, environment, status = "open", limit = 50 } = {}) =>
  api("/positions", { query: { platform_id, environment, status, limit } });
export const getNews = ({ platform_id, source, cursor, limit = 20 } = {}) =>
  api("/news", { query: { platform_id, source, cursor, limit } });
export const getNewsSources = () => api("/news/sources");
export const getWorkerStatus = () => api("/worker/status");
export const getWorkerRuns = (limit = 30) => api("/worker/runs", { query: { limit } });
export const getFeatures = (signal) => api("/features", { signal });
export const runWorkerOnce = () => api("/worker/run", { method: "POST" });
export const marketTest = ({ kind, platform_id, symbol } = {}) =>
  api("/platforms/market-test", { method: "POST", query: { kind, platform_id, symbol } });

/* ------------------------------------------------------------------ writes */
export const patchBot = (platformId, patch) =>
  api(`/bots/${encodeURIComponent(platformId)}`, { method: "PATCH", body: patch });
export const syncNews = () => api("/news/sync", { method: "POST" });
export const updateSettings = (body) => api("/settings", { method: "PUT", body });
export const detectAIModels = (body) => api("/settings/ai/models", { method: "POST", body });
export const createCredential = (body) => api("/credentials", { method: "POST", body });
export const deleteCredential = (id) =>
  api(`/credentials/${encodeURIComponent(id)}`, { method: "DELETE" });

/* ------------------------------------------------------------------ stream */
export async function streamOverview({ environment, onSnapshot, onStatus, signal }) {
  const url = buildUrl("/stream/overview", { environment });
  onStatus && onStatus("connecting");
  const token = getToken();
  const headers = { Accept: "text/event-stream" };
  if (token) headers.Authorization = `Bearer ${token}`;
  let response;
  try {
    response = await fetch(url, { headers, signal });
  } catch (error) {
    if (error.name !== "AbortError") onStatus && onStatus("down");
    throw error;
  }
  if (!response.ok || !response.body) {
    const authChallenge = isAuthChallenge(response);
    if (authChallenge) window.dispatchEvent(new CustomEvent("entagon:unauthorized"));
    onStatus && onStatus(authChallenge ? "offline" : "down");
    throw new ApiError(response.status, null, { authChallenge });
  }

  onStatus && onStatus("live");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let split;
      while ((split = buffer.indexOf("\n\n")) >= 0) {
        const chunk = buffer.slice(0, split);
        buffer = buffer.slice(split + 2);
        const line = chunk.split("\n").find((entry) => entry.startsWith("data:"));
        if (!line) continue;
        try {
          onSnapshot && onSnapshot(JSON.parse(line.slice(5).trim()));
        } catch {
          /* a malformed tick is skipped; the next one arrives in a few seconds */
        }
      }
    }
  } finally {
    onStatus && onStatus("down");
  }
}
