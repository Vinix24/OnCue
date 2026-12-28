/** The first recording is explained, the settings window stays filled, providers have plain labels. */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { createEnvironment, el, settle } from "./dom_stub.mjs";

// The shipped English texts. The catalogue lines these pages use are `  key: "value"`.
const CATALOG = {};
let section = "";
for (const line of readFileSync("config/i18n/en.yaml", "utf8").split("\n")) {
  const head = /^(\w+):\s*$/.exec(line);
  if (head) section = head[1];
  const entry = /^  (\w+): (".*")$/.exec(line);
  if (entry) CATALOG[`${section}.${entry[1]}`] = JSON.parse(entry[2]);
}
const translate = (key, params = {}) => (CATALOG[key] ?? key)
  .replace(/\{(\w+)\}/g, (match, name) => (name in params ? String(params[name]) : match));
const text = (key) => CATALOG[`library.${key}`];

async function library({ shell = true, model = "ready" } = {}) {
  const routes = { "/model": { state: model }, "/status": { phase: "idle" },
    "/api/sessions": { sessions: [] }, "/api/config": { coach: { on: false } } };
  const env = createEnvironment({ language: "en", routes });
  env.context.t = translate;
  env.context.location = { protocol: "http:", host: "127.0.0.1:9876", hash: "" };
  if (shell) env.context.oncueShell = {};
  const html = readFileSync("dashboard/library.html", "utf8");
  for (const [, tag, attrs] of html.matchAll(/<(\w+)\b([^>]*\bid="[^"]+"[^>]*)>/g)) {
    if (tag === "template") continue;
    const node = el(tag);
    for (const [, key, value] of attrs.matchAll(/([\w-]+)="([^"]*)"/g)) node.setAttribute(key, value);
    env.mount(node);
  }
  env.context.Option = function Option(label, value) { return el("option", { textContent: label, value }); };
  env.load("dashboard/notetaker/app-menu.js");
  env.load("dashboard/js/coach-toggle.js");
  env.load("dashboard/notetaker/ai-choice.js");
  const get = (id) => env.document.getElementById(id);
  get("model-box").replaceChildren = function replaceChildren(...nodes) { this.textContent = nodes.join(""); };
  vm.runInContext([...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)[1], env.context);
  await settle();
  const reason = () => (get("rec-reason").hidden ? null : get("rec-reason").textContent);
  const setup = (complete) => env.context.dispatchEvent({ type: "oncue-first-start-state", detail: { complete } });
  return { ...env, get, reason, setup, socket: env.sockets[0] };
}

test("in the app the empty library names the button and the hotkey, with a spoken form", async () => {
  const env = await library();
  const empty = env.get("empty");
  assert.equal(empty.hidden, false);
  assert.equal(empty.textContent, text("empty_shell").replace("{hotkey}", "⌃⌥R"));
  const keys = empty.querySelector(".hotkey");
  assert.equal(keys.getAttribute("role"), "img");
  assert.equal(keys.getAttribute("aria-label"), "Control Option R");
});

test("outside the app shell the empty library does not mention the hotkey", async () => {
  const env = await library({ shell: false });
  assert.equal(env.get("empty").textContent, text("empty"));
  assert.doesNotMatch(env.get("empty").textContent, /⌃/);
});

test("each disabled state of Record shows its own reason, and an enabled button none", async () => {
  const env = await library();
  assert.equal(env.reason(), text("rec_reason_wait"));
  env.setup(false);
  assert.equal(env.reason(), text("rec_reason_setup"));
  env.setup(true);
  assert.equal(env.reason(), text("rec_reason_wait"), "no recorder state received yet");
  env.socket.send = () => {};
  env.socket.deliver({ type: "state", phase: "idle" });
  assert.equal(env.reason(), null);
  env.get("rec").fire("click");
  assert.equal(env.reason(), text("rec_reason_starting"));
  env.socket.deliver({ type: "state", phase: "recording" });
  assert.equal(env.reason(), text("rec_reason_recording"));
  assert.equal(env.get("rec").getAttribute("aria-disabled"), "true");
  env.socket.deliver({ type: "state", phase: "transcribing" });
  assert.equal(env.reason(), null, "the next call can be recorded while the last one is transcribed");
  assert.equal(env.get("rec").getAttribute("aria-disabled"), "false");
});

test("a lost connection and the model download keep their own explanation only", async () => {
  const env = await library();
  env.setup(true);
  env.socket.deliver({ type: "state", phase: "unknown" });
  assert.equal(env.reason(), null);
  assert.equal(env.get("list-error").hidden, false);
  env.socket.deliver({ type: "state", phase: "idle" });
  env.socket.close(); env.socket.onclose();
  assert.equal(env.reason(), null);
  assert.equal(env.get("list-error").hidden, false);
  const downloading = await library({ model: "downloading" });
  downloading.setup(false);
  assert.equal(downloading.reason(), null);
  assert.equal(downloading.get("model-box").hidden, false);
});

async function openSettings(standalone) {
  const env = createEnvironment({ language: "en", routes: {} });
  env.context.t = translate;
  const keydown = [];
  env.document.addEventListener = (type, handler) => { if (type === "keydown") keydown.push(handler); };
  if (standalone) env.body.dataset.settingsWindow = "true";
  env.context.OnCueI18n.languagePicker = undefined;
  env.load("dashboard/notetaker/settings.js");
  env.context.OnCueSettings.open();
  await settle();
  const escape = () => keydown.forEach((handler) => handler({ key: "Escape", preventDefault() {} }));
  return { ...env, escape, dialog: () => env.document.querySelector(".st-overlay") };
}

test("the settings window hides × and ignores Escape, so it cannot be emptied", async () => {
  assert.match(readFileSync("dashboard/settings.html", "utf8"), /<body data-settings-window="true">/);
  const env = await openSettings(true);
  assert.equal(env.document.querySelector(".st-close").hidden, true);
  env.escape();
  assert.ok(env.dialog());
});

test("the same dialog in the library still closes with × and Escape", async () => {
  assert.doesNotMatch(readFileSync("dashboard/library.html", "utf8"), /data-settings-window/);
  const env = await openSettings(false);
  assert.equal(env.document.querySelector(".st-close").hidden, false);
  env.escape();
  assert.equal(env.dialog(), null);
  env.context.OnCueSettings.open();
  env.document.querySelector(".st-close").click();
  assert.equal(env.dialog(), null);
});

test("the tag of an AI service follows the server's tier; ids are saved unchanged", async () => {
  // Tiers that a table keyed on the name would get wrong, plus a missing and an unknown one.
  const options = [
    { id: "ollama", tier: "public" },
    { id: "azure", tier: "public" },
    { id: "vertex", tier: "tenant" },
    { id: "openrouter", tier: "local" },
    { id: "gemini" },
    { id: "constructor", tier: "toString" },
  ];
  const env = createEnvironment({ language: "en", routes: { "/api/first-start/provider-options": {
    provider: "vertex", options,
  } } });
  env.context.t = translate;
  env.load("dashboard/notetaker/provider-form.js");
  const form = env.context.OnCueProviderForm.build();
  env.mount(form.nodes[0]);
  await form.show();
  const select = env.document.querySelector("select");
  assert.deepEqual(select.children.map((option) => [option.value, option.textContent]), [
    ["", "None"],
    ["ollama", "Ollama (public cloud)"],
    ["azure", "Azure OpenAI (public cloud)"],
    ["vertex", "Google Vertex AI (your own cloud)"],
    ["openrouter", "OpenRouter (on this computer)"],
    ["gemini", "Gemini"], // no tier: no claim about where the text goes
    ["constructor", "Constructor"],
  ]);
  assert.equal(select.value, "vertex");
});

async function providerForm(provider) {
  const env = createEnvironment({ language: "en", routes: { "/api/first-start/provider-options": {
    provider, options: [{ id: "openai", needs_key: true, tier: "public" }],
  }, "/api/first-start/provider": { ok: true, message: "Saved." } } });
  env.context.t = translate;
  env.load("dashboard/notetaker/provider-form.js");
  const form = env.context.OnCueProviderForm.build(undefined, "btn primary");
  env.mount(form.nodes[0]);
  await form.show();
  return { env, select: env.document.querySelector("select"), save: env.document.querySelector(".btn.primary") };
}

test("the AI service list starts with None, selected when no service is set, and saving it stores nothing", async () => {
  const { env, select, save } = await providerForm(null);
  assert.deepEqual(select.children.map((option) => [option.value, option.textContent]), [["", "None"], ["openai", "Openai (public cloud)"]]);
  assert.equal(select.value, "");
  assert.equal(save.disabled, false);
  save.click();
  await settle();
  assert.equal(env.fetchCalls.filter((url) => String(url).endsWith("/api/first-start/provider")).length, 0);
});

test("a provider of none selects None and leaves Save enabled", async () => {
  const { env, select, save } = await providerForm("none");
  assert.equal(select.value, "");
  assert.equal(save.disabled, false);
  save.click();
  await settle();
  assert.equal(env.fetchCalls.filter((url) => String(url).endsWith("/api/first-start/provider")).length, 0);
});

test("a configured provider that is not offered gets its own selected option", async () => {
  const { select, save } = await providerForm("groq");
  assert.deepEqual(select.children.map((option) => [option.value, option.textContent]), [
    ["", "None"], ["openai", "Openai (public cloud)"], ["groq", "groq"],
  ]);
  assert.equal(select.value, "groq");
  assert.equal(save.disabled, false);
});

test("a configured service is selected, and None cannot be saved over it", async () => {
  const { select, save } = await providerForm("openai");
  assert.equal(select.value, "openai");
  select.value = "";
  select.fire("change");
  assert.equal(save.disabled, true);
});
