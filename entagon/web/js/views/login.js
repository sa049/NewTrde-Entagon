import * as api from "../api.js";
import { btn, describeError, el, field } from "../ui.js";

export function loginView({ onUnlock, notice }) {
  const feedbackHost = el("div");
  const input = el("input", {
    class: "input",
    id: "token",
    name: "token",
    type: "password",
    autocomplete: "current-password",
    placeholder: "ent_…",
    required: true,
    spellcheck: "false",
  });
  const submit = btn("Unlock desk", { variant: "primary", type: "submit" });

  const form = el(
    "form",
    {
      class: "login__form",
      novalidate: true,
      onSubmit: async (event) => {
        event.preventDefault();
        const token = input.value.trim();
        if (!token) {
          showError("Paste the token printed by `entagon users create`.");
          input.focus();
          return;
        }
        submit.disabled = true;
        submit.querySelector("span").textContent = "Verifying…";
        api.setToken(token);
        try {
          await api.getPlatforms({ announceAuth: false });
          onUnlock();
        } catch (error) {
          api.clearToken();
          showError(
            error.authChallenge
              ? "That token was rejected. Tokens are printed once — create a new one with `entagon users create --email you@example.com`."
              : describeError(error),
          );
          submit.disabled = false;
          submit.querySelector("span").textContent = "Unlock desk";
        }
      },
    },
    el("span", { class: "eyebrow", text: "OPERATOR ACCESS" }),
    el("h2", { class: "login__form-title", text: "Unlock the desk" }),
    el(
      "p",
      { class: "login__note" },
      "Your API token stays in this browser and is sent as a bearer header on every call. ",
      "Nothing is stored on the server beyond the token hash.",
    ),
    field({
      label: "API token",
      id: "token",
      control: input,
      hint: "Starts with ent_. Printed once by `entagon users create`.",
      required: true,
    }),
    notice ? el("div", { class: "banner banner--warn", role: "status" }, el("span", { text: notice })) : null,
    feedbackHost,
    el("div", { class: "form-actions" }, submit),
    el(
      "p",
      { class: "login__note" },
      "Running on Termux or a VPS? Start the API with `entagon serve --host 0.0.0.0` and open this page from the same network.",
    ),
  );

  function showError(message) {
    feedbackHost.replaceChildren(
      el(
        "div",
        { class: "banner banner--error", role: "alert" },
        el("div", { class: "stack stack--tight" }, el("strong", { class: "banner__title", text: "Sign-in failed" }), el("span", { text: message })),
      ),
    );
  }

  return el(
    "div",
    { class: "login" },
    el(
      "section",
      { class: "login__aside" },
      el(
        "div",
        { class: "stack" },
        el(
          "div",
          { class: "brand", style: { padding: "0" } },
          el("span", { class: "brand__mark", text: "◆" }),
          el("span", {}, el("span", { class: "brand__name", text: "Entagon" }), el("span", { class: "brand__sub", text: "AI trading desk" })),
        ),
        el("div", { class: "stack", style: { marginTop: "24px" } },
          el("span", { class: "eyebrow", text: "ENTAGON / LIVE OPERATIONS" }),
          el("h1", { class: "login__title", text: "Every position, every platform, one command surface." }),
          el("p", { class: "login__lede", text: "Monitor balances, AI strategies and open trades across Binance, Exness and testnets without losing the thread." }),
        ),
      ),
      el(
        "ul",
        { class: "login__list" },
        el("li", {}, el("span", { text: "01" }), el("span", { text: "Unified balances by platform and mode — paper, testnet and live never mix." })),
        el("li", {}, el("span", { text: "02" }), el("span", { text: "Live trade feed with the strategy tag that opened each position." })),
        el("li", {}, el("span", { text: "03" }), el("span", { text: "Daily and monthly P&L ledger with capital, take profit and stop loss." })),
      ),
    ),
    form,
  );
}
