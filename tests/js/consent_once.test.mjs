/**
 * Consent is asked once per recording (plan een-server 1.6) and the call prompt
 * sends the layer the user chose (plan 2.8). Real scripts, stubbed endpoints.
 */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";

import { REPO_ROOT, createEnvironment, el, settle } from "./dom_stub.mjs";

const STRINGS = {
  "autostart.confirm_button": "Yes, listen in",
  "autostart.prompt_prefix_notes": "detected. Record this call? Check that the others agree.",
  "autostart.layer_notes_button": "Only take notes",
  "autostart.coach_refused": "The Live coach was not started: {reason}",
  "autostart.confirmed": "Session started.",
};

function boot(storage = {}, answer = { ok: true, status: 200, body: { status: "ok", layer: "notes" } }) {
  const env = createEnvironment({ routes: { "/api/config": { consent_tier: "strict" } }, storage, language: "en" });
  const t = (key) => STRINGS[key] || key;
  env.context.t = t;
  env.context.OnCueI18n = { t, coachReason: (code) => `words for ${code}`, ready: Promise.resolve(), DEFAULT_LANGUAGE: "en" };
  const posts = [];
  const baseFetch = env.context.fetch;
  env.context.fetch = async (url, init) => {
    if (init && init.method === "POST") {
      posts.push({ url, body: JSON.parse(init.body) });
      return { ok: answer.ok, status: answer.status, json: async () => answer.body };
    }
    return baseFetch(url);
  };
  env.mount(el("section", { id: "consent-card", children: [el("input", { id: "consent-given" })] }));
  env.mount(
    el("div", {
      id: "autostart-consent-prompt",
      className: "hidden",
      children: [
        el("strong", { id: "autostart-process-name" }),
        el("span", { id: "autostart-outcome", className: "hidden" }),
        el("span", { id: "autostart-question", dataset: { i18n: "autostart.prompt_prefix" } }),
        el("button", { id: "autostart-confirm-btn", dataset: { i18n: "autostart.confirm_button" } }),
        el("button", { id: "autostart-decline-btn" }),
      ],
    }),
  );
  return { env, posts };
}

const system = (env) => env.sockets.find((s) => s.url.endsWith("/ws/system"));

test("a stored Yes is never restored, a stored No stays", async () => {
  const yes = boot({ "sales-copilot-consent": JSON.stringify({ given: true }) });
  yes.env.load("dashboard/js/consent.js");
  await settle(16);
  assert.equal(yes.env.document.getElementById("consent-given").checked, false);
  assert.equal(yes.env.context.getConsentPayload().given, false);
});

test("resetConsentState clears a Yes after the recording started", async () => {
  const { env } = boot();
  env.load("dashboard/js/consent.js");
  await settle(16);
  env.document.getElementById("consent-given").checked = true;
  assert.equal(env.context.getConsentPayload().given, true);
  env.context.resetConsentState();
  assert.equal(env.context.getConsentPayload().given, false);
  assert.equal(JSON.parse(env.storage["sales-copilot-consent"]).given, false);
});

async function answerPrompt(env, offered) {
  env.load("dashboard/js/autostart-consent.js");
  system(env).deliver({ type: "autostart_consent_required", prompt_id: "p1", process: "zoom", offered_layers: offered });
  const button = env.document.getElementById("autostart-confirm-btn");
  const label = button.textContent;
  button.click();
  await settle(16);
  return label;
}

const LAYER_CASES = [
  ["the plain confirm sends notes even when the assistant is offered", ["notes", "notes_plus_assist"], "Only take notes", "notes"],
  ["a prompt without the assistant sends notes", ["notes"], "Only take notes", "notes"],
  ["a prompt event without offered_layers is treated as notes only", undefined, "Only take notes", "notes"],
];
for (const [name, offered, label, layer] of LAYER_CASES) {
  test(name, async () => {
    const { env, posts } = boot();
    assert.equal(await answerPrompt(env, offered), label);
    assert.deepEqual(posts[0].body, { prompt_id: "p1", layer });
  });
}

const REFUSALS = [
  ["the refused reason of the answer is shown", { ok: true, status: 200, body: { status: "ok", layer: "notes", layer_refused: "privacy_ceiling" } }, "privacy_ceiling"],
  ["a refusal with HTTP 403 shows its reason too", { ok: false, status: 403, body: { detail: "entitlement_lapsed" } }, "entitlement_lapsed"],
];
for (const [name, answer, reason] of REFUSALS) {
  test(name, async () => {
    const { env } = boot({}, answer);
    await answerPrompt(env, ["notes", "notes_plus_assist"]);
    assert.equal(env.document.getElementById("autostart-outcome").textContent, `The Live coach was not started: words for ${reason}`);
  });
}

test("the box is unchecked at load, autocomplete is off and the script is re-versioned", async () => {
  const { env } = boot({ "sales-copilot-consent": "not json" });
  env.document.getElementById("consent-given").checked = true;
  env.load("dashboard/js/consent.js");
  await settle(16);
  assert.equal(env.document.getElementById("consent-given").checked, false);
  const html = readFileSync(join(REPO_ROOT, "dashboard/index.html"), "utf8");
  assert.match(html, /id="consent-given" autocomplete="off"[\s\S]*consent\.js\?v=2\.0\.1/);
});

test("a notes-only prompt sets question and button through their data-i18n keys", async () => {
  const { env } = boot();
  await answerPrompt(env, ["notes"]);
  const question = env.document.getElementById("autostart-question");
  assert.deepEqual([question.textContent, question.dataset.i18n], ["detected. Record this call? Check that the others agree.", "autostart.prompt_prefix_notes"]);
  assert.equal(env.document.getElementById("autostart-confirm-btn").dataset.i18n, "autostart.layer_notes_button");
});
