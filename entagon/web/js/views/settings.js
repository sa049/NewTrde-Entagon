import * as api from "../api.js";
import { store } from "../store.js";
import {
  banner,
  btn,
  chip,
  el,
  envChip,
  errorState,
  field,
  fmtDateTime,
  loadingPanel,
  sectionHead,
  segmented,
  toast,
} from "../ui.js";

const PROVIDERS = [
  { value: "openai", label: "OpenAI", model: "gpt-4o-mini" },
  { value: "anthropic", label: "Anthropic", model: "claude-sonnet-4" },
  { value: "gemini", label: "Google Gemini", model: "gemini-2.5-flash" },
  { value: "openrouter", label: "OpenRouter", model: "google/gemini-2.5-flash" },
  { value: "mlai", label: "ML.ai", model: "mlai-forge" },
  { value: "custom", label: "Custom endpoint", model: "your-model-id" },
];

export function settingsView({ go, onSignOut }) {
  const root = el("div", { class: "stack" });
  const head = sectionHead({
    eyebrowText: "SETTINGS / KEYS",
    title: "Keys are write-only.",
    sub: "Saved keys never come back through the API — only the last four characters. Testnet and live stay in separate rows.",
  });

  const aiHost = el("div");
  const platformsHost = el("div");
  const sessionHost = el("div");

  root.append(
    head,
    el("section", { class: "stack" }, sectionHead({ eyebrowText: "AI BOT", title: "AI decision engine", sub: "The LLM that turns a technical report into BUY / SELL / WAIT." }), aiHost),
    el("section", { class: "stack" }, sectionHead({ eyebrowText: "PLATFORMS", title: "Exchange and broker keys", sub: "Separate credentials per environment: paper needs none, testnet and live each need their own." }), platformsHost),
    el("section", { class: "stack" }, sectionHead({ eyebrowText: "SESSION", title: "This desk" }), sessionHost),
  );

  let settings = null;
  let catalog = null;
  let detectError = null;
  let detecting = false;
  const draft = { apiKey: "", modelId: "", modelTouched: false };

  function providerLabel(value) {
    return PROVIDERS.find((provider) => provider.value === value)?.label || value;
  }

  function providerDefault(value) {
    return PROVIDERS.find((provider) => provider.value === value)?.model || "";
  }

  function paintAI() {
    aiHost.replaceChildren(settings ? aiPanel() : loadingPanel("Reading AI settings"));
  }

  async function detectModels({ provider, apiKey, silent }) {
    detecting = true;
    detectError = null;
    paintAI();
    try {
      catalog = await api.detectAIModels({ ai_provider: provider, ...(apiKey ? { ai_api_key: apiKey } : {}) });
    } catch (error) {
      catalog = null;
      detectError = error;
      if (!silent) toast(error.message, "error");
    } finally {
      detecting = false;
      paintAI();
    }
  }

  function modelField() {
    const currentModel = settings?.ai_model || "";
    const manual = settings?.ai_model_source === "manual";
    if (catalog && catalog.models.length) {
      const ids = catalog.models.map((model) => model.id);
      const chosen = draft.modelTouched ? draft.modelId : manual && ids.includes(currentModel) ? currentModel : "";
      const options = [
        el("option", { value: "", selected: chosen ? undefined : true, text: `Auto-detect · ${catalog.recommended}` }),
        ...catalog.models.map((model) =>
          el("option", { value: model.id, selected: chosen === model.id || undefined, text: model.label === model.id ? model.id : `${model.id} — ${model.label}` }),
        ),
      ];
      if (chosen && !ids.includes(chosen)) {
        options.push(el("option", { value: chosen, selected: true, text: `${chosen} — not listed by the provider` }));
      }
      const control = el("select", {
        class: "select",
        id: "ai-model",
        onChange: (event) => {
          draft.modelId = event.currentTarget.value;
          draft.modelTouched = true;
        },
      }, options);
      return field({
        label: "Model",
        id: "ai-model",
        control,
        hint: `Auto-detected ${catalog.models.length} models from ${providerLabel(catalog.provider)}.`,
      });
    }
    const providerValue = settings?.ai_provider || "openai";
    const fallback = providerDefault(providerValue);
    const shownModel = draft.modelTouched ? draft.modelId : manual ? currentModel : fallback || currentModel;
    const control = el("input", {
      class: "input",
      id: "ai-model",
      value: shownModel,
      onChange: (event) => {
        draft.modelId = event.currentTarget.value;
        draft.modelTouched = true;
      },
      placeholder: fallback,
    });
    return field({
      label: "Model",
      id: "ai-model",
      control,
      hint: detecting
        ? "Asking the provider which models this key can run…"
        : detectError
          ? `Auto-detect unavailable: ${detectError.message}`
          : `${fallback ? `Provider default · ${fallback}. ` : ""}Add a key and the desk detects the model automatically.`,
    });
  }

  function aiPanel() {
    const currentProvider = settings?.ai_provider || "openai";
    const chooseProvider = (provider) => {
      if (provider === (settings?.ai_provider || "openai")) return;
      settings = {
        ...settings,
        ai_provider: provider,
        ai_model: providerDefault(provider) || settings.ai_model,
        ai_model_source: "default",
      };
      catalog = null;
      detectError = null;
      draft.modelTouched = false;
      draft.modelId = providerDefault(provider);
      if (draft.apiKey.trim().length >= 8 || settings.ai_key_set) {
        detectModels({ provider, apiKey: draft.apiKey.trim() || undefined, silent: true });
      } else {
        paintAI();
      }
    };
    /* Chips instead of a native select: the popup a select opens swallows the
       keystroke that picks a provider, so the first interaction now commits. */
    const providerSelect = segmented(
      PROVIDERS.map((provider) => ({ value: provider.value, label: provider.label })),
      currentProvider,
      chooseProvider,
      "Provider",
    );
    providerSelect.id = "ai-provider";
    providerSelect.tabIndex = -1;
    providerSelect.addEventListener("keydown", (event) => {
      if (event.key.length !== 1 || event.metaKey || event.ctrlKey || event.altKey) return;
      const match = PROVIDERS.find((provider) => provider.label.toLowerCase().startsWith(event.key.toLowerCase()));
      if (!match) return;
      event.preventDefault();
      chooseProvider(match.value);
    });
    let detectButton = null;
    const keyInput = el("input", {
      class: "input",
      id: "ai-key",
      type: "password",
      autocomplete: "off",
      value: draft.apiKey,
      onInput: (event) => {
        draft.apiKey = event.currentTarget.value;
        if (detectButton) {
          detectButton.disabled = !settings?.ai_key_set && draft.apiKey.trim().length < 8;
        }
      },
      onChange: (event) => {
        const value = event.currentTarget.value.trim();
        if (value.length >= 8) detectModels({ provider: settings?.ai_provider || "openai", apiKey: value, silent: true });
      },
      placeholder: settings?.ai_key_set ? `Saved · ${settings.ai_key_hint}` : "sk-…",
    });
    const feedback = el("div");
    const sourceChip = !settings?.ai_key_set
      ? null
      : settings.ai_model_source === "detected"
        ? chip(`Auto-detected · ${settings.ai_model}`)
        : settings.ai_model_source === "manual"
          ? chip(`Manual · ${settings.ai_model}`)
          : chip(`Provider default · ${settings.ai_model}`);

    const form = el(
      "form",
      {
        class: "panel__body stack",
        onSubmit: async (event) => {
          event.preventDefault();
          feedback.replaceChildren();
          const payload = { ai_provider: settings?.ai_provider || "openai" };
          const modelSelect = form.querySelector("#ai-model");
          const chosenModel = modelSelect?.value?.trim() || "";
          if (chosenModel && (draft.modelTouched || settings?.ai_model_source === "manual")) {
            payload.ai_model = chosenModel;
          } else if (catalog) {
            payload.ai_auto_model = true;
          }
          if (keyInput.value.trim()) payload.ai_api_key = keyInput.value.trim();
          if (keyInput.value.trim() && keyInput.value.trim().length < 8) {
            feedback.replaceChildren(banner({ title: "Key too short", body: "AI keys are at least 8 characters.", variant: "error" }));
            keyInput.setAttribute("aria-invalid", "true");
            return;
          }
          const submit = event.currentTarget.querySelector("button[type=submit]");
          submit.disabled = true;
          try {
            settings = await api.updateSettings(payload);
            draft.apiKey = "";
            draft.modelTouched = false;
            if (settings.ai_model_source === "detected") {
              toast(`Saved · model auto-detected: ${settings.ai_model}`);
            } else {
              toast("AI engine settings saved");
            }
            paintAI();
            if (settings.ai_key_set && !catalog) {
              detectModels({ provider: settings.ai_provider, silent: true });
            }
          } catch (error) {
            feedback.replaceChildren(banner({ title: "Could not save", body: error.message, variant: "error" }));
            submit.disabled = false;
          }
        },
      },
      el(
        "div",
        { class: "row row--between" },
        el(
          "div",
          { class: "row" },
          el("span", { class: "chip", text: settings?.ai_key_set ? `Key set · ${settings.ai_key_hint}` : "No AI key yet" }),
          ...(sourceChip ? [sourceChip] : []),
        ),
        el("span", { class: "mono-note", text: settings?.updated_at ? `Updated ${fmtDateTime(settings.updated_at)}` : "Not configured" }),
      ),
      el(
        "div",
        { class: "form-grid" },
        field({ label: "Provider", id: "ai-provider", control: providerSelect }),
        modelField(),
        field({ label: "API key", id: "ai-key", control: keyInput, hint: "Write-only. Leave blank to keep the current key." }),
      ),
      feedback,
      el(
        "div",
        { class: "form-actions" },
        btn("Save AI settings", { type: "submit", variant: "primary" }),
        (detectButton = btn("Detect models", {
          type: "button",
          size: "sm",
          variant: "ghost",
          disabled: !settings?.ai_key_set && draft.apiKey.trim().length < 8,
          onClick: () => detectModels({ provider: settings?.ai_provider || "openai", apiKey: draft.apiKey.trim() || undefined, silent: false }),
        })),
      ),
    );

    return el("div", { class: "panel" }, form);
  }

  function credentialRow(platform, credential) {
    const remove = btn("Remove", {
      size: "sm",
      variant: "danger",
      onClick: async (event) => {
        const button = event.currentTarget;
        if (!button.dataset.armed) {
          button.dataset.armed = "1";
          button.querySelector("span").textContent = "Confirm";
          setTimeout(() => {
            if (!button.isConnected) return;
            delete button.dataset.armed;
            button.querySelector("span").textContent = "Remove";
          }, 4000);
          return;
        }
        button.disabled = true;
        try {
          await api.deleteCredential(credential.id);
          await refreshPlatforms();
          toast(`Removed ${credential.environment} key on ${platform.name}`);
        } catch (error) {
          button.disabled = false;
          toast(error.message, "error");
        }
      },
    });
    return el(
      "div",
      { class: "cred" },
      envChip(credential.environment),
      el("span", { text: credential.label }),
      el("span", { class: "cred__hint", text: credential.key_hint }),
      el("span", { class: "cred__spacer" }),
      remove,
    );
  }

  function platformCard(platform) {
    const environments = ["paper", "testnet", "live"].filter(
      (env) => env !== "testnet" || platform.supports_testnet,
    );
    const envSelect = el(
      "select",
      { class: "select", id: `env-${platform.id}` },
      environments.map((env) => el("option", { value: env, text: env.charAt(0).toUpperCase() + env.slice(1) })),
    );
    const labelInput = el("input", { class: "input", id: `label-${platform.id}`, value: "Main", placeholder: "Main" });
    const keyInput = el("input", { class: "input", id: `key-${platform.id}`, type: "password", autocomplete: "off", placeholder: "API key" });
    const secretInput = el("input", { class: "input", id: `secret-${platform.id}`, type: "password", autocomplete: "off", placeholder: "API secret / password" });
    const feedback = el("div");

    const form = el(
      "form",
      {
        class: "stack stack--tight",
        onSubmit: async (event) => {
          event.preventDefault();
          feedback.replaceChildren();
          const environment = envSelect.value;
          const label = labelInput.value.trim() || "Main";
          const apiKey = keyInput.value.trim();
          const apiSecret = secretInput.value.trim();
          if (environment !== "paper" && (!apiKey || !apiSecret)) {
            feedback.replaceChildren(
              banner({ title: "Both fields are required", body: `A ${environment} key needs the API key and secret.`, variant: "error" }),
            );
            if (!apiKey) keyInput.setAttribute("aria-invalid", "true");
            if (!apiSecret) secretInput.setAttribute("aria-invalid", "true");
            return;
          }
          const submit = event.currentTarget.querySelector("button[type=submit]");
          submit.disabled = true;
          try {
            await api.createCredential({
              platform_id: platform.id,
              environment,
              label,
              api_key: apiKey || null,
              api_secret: apiSecret || null,
            });
            await refreshPlatforms();
            toast(`${environment} key saved for ${platform.name}`);
          } catch (error) {
            feedback.replaceChildren(banner({ title: "Could not save the key", body: error.message, variant: "error" }));
            submit.disabled = false;
          }
        },
      },
      el("div", { class: "field__label", text: "Add or replace a key" }),
      el(
        "div",
        { class: "form-grid" },
        field({ label: "Environment", id: `env-${platform.id}`, control: envSelect }),
        field({ label: "Label", id: `label-${platform.id}`, control: labelInput, hint: "Shown in the credential list." }),
        field({ label: "API key", id: `key-${platform.id}`, control: keyInput }),
        field({ label: "API secret", id: `secret-${platform.id}`, control: secretInput }),
      ),
      feedback,
      el(
        "div",
        { class: "form-actions" },
        btn("Save key", { type: "submit", variant: "primary", size: "sm" }),
        btn("Trade history", { size: "sm", variant: "ghost", onClick: () => go(`#/p/${platform.id}`) }),
      ),
    );

    return el(
      "article",
      { class: "platform-card", "aria-labelledby": `settings-${platform.id}` },
      el(
        "header",
        { class: "platform-card__head" },
        el(
          "div",
          {},
          el("h3", { class: "platform-card__name", id: `settings-${platform.id}`, text: platform.name }),
          el(
            "div",
            { class: "platform-card__meta" },
            chip(platform.kind === "crypto" ? "Crypto" : "Forex"),
            platform.supports_testnet ? chip("Testnet", "testnet") : chip("Live + paper"),
          ),
        ),
      ),
      (platform.credentials || []).length
        ? el("div", { class: "cred-list" }, platform.credentials.map((credential) => credentialRow(platform, credential)))
        : el("p", { class: "mono-note", text: "No keys stored — paper mode works without them." }),
      form,
    );
  }

  function paintPlatforms() {
    platformsHost.replaceChildren(
      store.platforms.length
        ? el("div", { class: "platform-grid" }, store.platforms.map((platform) => platformCard(platform)))
        : loadingPanel("Reading platform catalogue"),
    );
  }

  async function refreshPlatforms() {
    const list = await api.getPlatforms();
    store.set({ platforms: list.items });
    paintPlatforms();
  }

  function paintSession() {
    sessionHost.replaceChildren(
      el(
        "div",
        { class: "panel panel__body stack" },
        el(
          "div",
          { class: "row row--between" },
          el(
            "div",
            { class: "stack stack--tight" },
            el("span", { class: "field__label", text: api.isAuthRequired() ? "Signed in" : "Open access" }),
            el("span", {
              class: "mono-note",
              text: api.isAuthRequired()
                ? "Self-hosted single operator · this device stays signed in"
                : "Token login is off on this server · anyone who can reach this port has access",
            }),
          ),
          api.isAuthRequired() ? el("div", { class: "row" }, btn("Sign out", { variant: "danger", onClick: () => onSignOut() })) : null,
        ),
      ),
    );
  }

  async function load() {
    aiHost.replaceChildren(loadingPanel("Reading AI settings"));
    try {
      settings = await api.getSettings();
      aiHost.replaceChildren(aiPanel());
      if (settings.ai_key_set) detectModels({ provider: settings.ai_provider, silent: true });
      if (!store.platforms.length) await refreshPlatforms();
      else paintPlatforms();
      paintSession();
    } catch (error) {
      if (error.name === "AbortError") return;
      aiHost.replaceChildren(errorState(error, load));
      platformsHost.replaceChildren();
      sessionHost.replaceChildren();
    }
  }

  load();
  return { node: root };
}
