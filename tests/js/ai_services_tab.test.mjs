import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { createEnvironment, settle } from "./dom_stub.mjs";

// Synthetic data only; the key below is a made-up string.
const SECRET = "sk-synthetic-0000";
const yaml = readFileSync("config/i18n/en.yaml", "utf8").split("\nsettings:\n")[1].split("\n\n")[0];
const texts = Object.fromEntries([...yaml.matchAll(/^ {2}(\w+): "(.*)"$/gm)].map(m => [m[1], m[2].replace(/\\"/g, '"')]));
const KINDS = [{ kind: "openrouter", fields: ["model"], key: "required" }, { kind: "ollama", fields: ["model", "base_url"], key: "optional" },
  { kind: "vertex", fields: ["model", "project", "location"], key: "none" }, { kind: "custom", fields: ["model", "base_url"], key: "optional" }];
const SERVICES = [
  { id: "a1", label: "Team router", kind: "openrouter", model: "model-a", tier: "public", key_present: true },
  { id: "b2", label: "Local box", kind: "ollama", model: "model-b", tier: "local", key_present: false },
];

async function boot({ listing = { default: "a1", services: SERVICES, kinds: KINDS }, answer = { ok: true } } = {}) {
  const env = createEnvironment({ language: "en" });
  const missing = [], writes = [];
  env.context.t = (key, params = {}) => {
    const name = key.replace(/^settings\./, "");
    if (!(name in texts)) { missing.push(key); return key; }
    return texts[name].replace(/\{(\w+)\}/g, (_m, n) => params[n]);
  };
  const state = { listing, answer, status: 200 };
  env.context.fetch = async (url, options = {}) => {
    const method = options.method || "GET";
    if (method === "GET") return { ok: true, json: async () => state.listing };
    writes.push({ method, url, body: options.body === undefined ? undefined : JSON.parse(options.body) });
    return { ok: state.status < 400, json: async () => state.answer };
  };
  env.load("dashboard/notetaker/ai-services.js");
  env.load("dashboard/notetaker/settings.js");
  env.context.OnCueSettings.open();
  await settle();
  const tab = env.document.querySelectorAll(".st-tab")[2];
  tab.fire("click"); await settle();
  return { ...env, state, writes, missing, panel: () => env.document.querySelector(".st-body") };
}
const text = (env) => env.panel().textContent;
const find = (env, tag, label) => env.panel().querySelectorAll(tag).find(n => n.textContent === label || n.attributes["aria-label"] === label);

test("list shows label, kind, model, tier and key status, never a key", async () => {
  const env = await boot();
  const shown = text(env);
  for (const part of ["Team router", "openrouter", "model-a", texts.ai_tier_public, texts.ai_key_stored, "Local box", texts.ai_tier_local, texts.ai_key_missing, texts.ai_none]) assert.ok(shown.includes(part), part);
  assert.ok(!shown.includes(SECRET));
  assert.deepEqual(env.missing, []);
  const radios = env.panel().querySelectorAll("input").filter(n => n.type === "radio");
  assert.deepEqual(radios.map(r => r.checked), [false, true, false]);
});

test("choosing a service and None posts the right body and reloads", async () => {
  const env = await boot();
  const radios = () => env.panel().querySelectorAll("input").filter(n => n.type === "radio");
  radios()[2].fire("change"); await settle();
  radios()[0].fire("change"); await settle();
  assert.deepEqual(env.writes.map(w => [w.method, w.url, w.body]), [["POST", "/api/settings/ai-services/default", { id: "b2" }], ["POST", "/api/settings/ai-services/default", { id: null }]]);
});

test("remove asks first, posts nothing on cancel and names the default case", async () => {
  const env = await boot();
  find(env, "button", texts.ai_remove).fire("click");
  assert.ok(text(env).includes(texts.ai_remove_ask_default.replace("{label}", "Team router")));
  find(env, "button", texts.ai_cancel).fire("click"); await settle();
  assert.deepEqual(env.writes, []);
  env.panel().querySelectorAll("button").filter(n => n.textContent === texts.ai_remove)[1].fire("click");
  assert.ok(text(env).includes(texts.ai_remove_ask.replace("{label}", "Local box")));
  env.panel().querySelectorAll("button").filter(n => n.textContent === texts.ai_remove)[2].fire("click"); await settle();
  assert.deepEqual(env.writes, [{ method: "DELETE", url: "/api/settings/ai-services/b2", body: undefined }]);
});

test("add form follows the kind and posts the right body", async () => {
  const env = await boot();
  const select = env.panel().querySelector("select");
  const inputs = () => env.panel().querySelector(".st-ai-add").querySelectorAll("input");
  select.value = "vertex"; select.fire("change");
  assert.deepEqual(inputs().map(n => n.type), ["text", "text", "text", "text"]);
  select.value = "custom"; select.fire("change");
  assert.deepEqual(inputs().map(n => n.type), ["text", "text", "text", "password"]);
  assert.ok(text(env).includes(texts.ai_custom_note));
  const [label, model, url, key] = inputs();
  label.value = " My box "; model.value = "m1"; url.value = "http://127.0.0.1:1234/v1"; key.value = SECRET;
  find(env, "button", texts.ai_add_submit).fire("click"); await settle();
  assert.deepEqual(env.writes, [{ method: "POST", url: "/api/settings/ai-services", body: { kind: "custom", label: "My box", fields: { model: "m1", base_url: "http://127.0.0.1:1234/v1" }, key: SECRET } }]);
  assert.ok(!text(env).includes(SECRET));
});

test("setting and clearing a key", async () => {
  const env = await boot();
  const pw = env.panel().querySelectorAll("input").filter(n => n.type === "password");
  pw[1].value = SECRET;
  env.panel().querySelectorAll("button").filter(n => n.textContent === texts.ai_key_set)[1].fire("click"); await settle();
  assert.deepEqual(env.writes.map(w => w.body), [{ key: SECRET }]);
  assert.equal(env.panel().querySelectorAll("button").filter(n => n.textContent === texts.ai_key_clear).length, 0);
});

test("an error shows the message, not the submitted values; unavailable disables controls", async () => {
  const env = await boot();
  env.state.status = 409; env.state.answer = { ok: false, reason: "register_unavailable", message: "The register is unavailable." };
  const pw = env.panel().querySelectorAll("input").filter(n => n.type === "password")[0];
  pw.value = SECRET;
  env.panel().querySelectorAll("button").filter(n => n.textContent === texts.ai_key_set)[0].fire("click"); await settle();
  assert.ok(text(env).includes("The register is unavailable."));
  assert.ok(!text(env).includes(SECRET));
  assert.ok(env.panel().querySelectorAll("button").every(b => b.disabled));
  assert.ok(env.panel().querySelectorAll("input").every(b => b.disabled));
});

test("a second action while one is in flight is ignored; controls return after the response", async () => {
  const env = await boot();
  const plain = env.context.fetch;
  const hold = () => {
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    env.context.fetch = async (url, options = {}) => { if (options.method === "POST") await gate; return plain(url, options); };
    return release;
  };
  let release = hold();
  const add = find(env, "button", texts.ai_add_submit);
  add.fire("click"); add.fire("click"); await settle();
  assert.ok(add.disabled);
  release(); await settle();
  assert.deepEqual(env.writes.map(w => w.url), ["/api/settings/ai-services"]);
  assert.ok(env.panel().querySelectorAll("button").every(b => !b.disabled));

  release = hold();
  const radio = env.panel().querySelectorAll("input").filter(n => n.type === "radio")[2];
  radio.fire("change"); radio.fire("change"); await settle();
  release(); await settle();
  assert.deepEqual(env.writes.map(w => w.url), ["/api/settings/ai-services", "/api/settings/ai-services/default"]);
  assert.ok(env.panel().querySelectorAll("input").every(b => !b.disabled));
});

test("a failed default change shows the stored default checked again and keeps the error", async () => {
  const env = await boot();
  env.state.status = 500; env.state.answer = { ok: false, reason: "save_failed", message: "Saving failed." };
  const radios = () => env.panel().querySelectorAll("input").filter(n => n.type === "radio");
  radios()[0].fire("change"); await settle();
  assert.deepEqual(radios().map(r => r.checked), [false, true, false]);
  assert.ok(text(env).includes("Saving failed."));
});

test("open(from, 'ai') opens the settings on the AI tab; an unknown tab falls back to the first", async () => {
  for (const [tab, selected] of [["ai", "AI service"], ["nope", "Appearance"], [undefined, "Appearance"]]) {
    const env = createEnvironment({ language: "en" });
    env.context.t = (key) => texts[key.replace(/^settings\./, "")] ?? key;
    env.context.fetch = async () => ({ ok: true, json: async () => ({ default: null, services: [], kinds: KINDS }) });
    env.load("dashboard/notetaker/ai-services.js");
    env.load("dashboard/notetaker/settings.js");
    env.context.OnCueSettings.open(undefined, tab); await settle();
    assert.equal(env.document.querySelector(".st-title").textContent, selected);
    env.context.OnCueSettings.close();
  }
});
