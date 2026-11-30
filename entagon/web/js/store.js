/* Shared desk state: one environment filter, one live snapshot, tiny pub/sub. */

export const store = {
  environment: "all",
  market: "all",
  live: "connecting",
  overview: null,
  platforms: [],
  bots: [],
  credentials: [],
  listeners: new Set(),

  subscribe(listener) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  },

  set(patch) {
    Object.assign(this, patch);
    for (const listener of [...this.listeners]) listener(patch, this);
  },

  reset() {
    this.overview = null;
    this.platforms = [];
    this.bots = [];
    this.credentials = [];
    this.live = "connecting";
  },
};

export const platformName = (id) => {
  const found = store.platforms.find((platform) => platform.id === id);
  return found ? found.name : id;
};

export const platformKind = (id) => {
  const found = store.platforms.find((platform) => platform.id === id);
  return found ? found.kind : "";
};
