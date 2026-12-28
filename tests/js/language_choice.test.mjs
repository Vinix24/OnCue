import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { createEnvironment, settle } from "./dom_stub.mjs";

const catalogs = Object.fromEntries(["en", "nl", "de", "fr", "es"].map(code => [code, JSON.parse(readFileSync(`dashboard/i18n/${code}.json`, "utf8"))]));
const supported = Object.keys(catalogs).map(code => ({ code, native_name: catalogs[code].settings.language_native, beta: code === "de" }));
const privacy = { step_aria: "{current} / {total}", privacy_title: "Welcome", privacy_local: "Local", privacy_ai: "Optional", privacy_consent: "Ask first", privacy_link: "Privacy", privacy_agree_before: "I agree", privacy_agree_after: ".", continue: "Continue" };
async function boot(languages = ["en"], selected = false) {
  const config = { language: "en", language_selected: selected, supported_languages: supported };
  const routes = { "/api/config": config, "/api/settings/language": { ok: true }, "/api/first-start/preflight": {}, "/api/first-start": { complete: false } };
  for (const code of Object.keys(catalogs)) routes[`i18n/${code}.json`] = { ...catalogs[code], first_start: { ...privacy, privacy_title: code === "nl" ? "Welkom" : "Welcome" }, settings: { ...catalogs[code].settings, saved: "Saved", save_failed: "Save failed", ...Object.fromEntries(["title", "close", "tab_appearance", "tab_recording", "tab_ai", "tab_whats_new", "tab_about", "theme_label", "theme_system", "theme_light", "theme_dark"].map(key => [key, key.replaceAll("_", " ")])) } };
  const env = createEnvironment({ routes, language: "en" });
  env.context.__configPromise = Promise.resolve(config);
  env.context.navigator = { languages };
  env.context.location.reload = () => { env.reloaded = true; };
  env.load("dashboard/js/i18n.js");
  await env.context.OnCueI18n.ready;
  return env;
}

for (const [languages, expected] of [[["nl-NL"], "nl"], [["de-AT"], "de"], [["ja"], "en"], [["ja", "fr-FR"], "fr"]]) {
  test(`preferred language ${languages}`, async () => {
    const env = await boot(languages);
    assert.equal(env.context.OnCueI18n.preferredLanguage(languages, supported), expected);
    assert.equal(env.context.OnCueI18n.preferredLanguage(["de-AT"], supported.filter(x => x.code !== "de")), "en");
  });
}

test("first card detects Dutch, switches in place, and persists its selection", async () => {
  const env = await boot(["nl-NL"]);
  env.load("dashboard/notetaker/provider-form.js");
  env.load("dashboard/first-start.js");
  await settle(20);
  const card = env.document.querySelector(".fs-card");
  assert.equal(card.querySelector(".fs-title").textContent, "Welkom");
  const select = card.querySelector("select");
  assert.equal(select.value, "nl");
  assert.match(select.textContent, /bètavertaling/);
  const writes = [], fetch = env.context.fetch;
  env.context.fetch = (url, options) => { if (options?.method === "POST") writes.push(JSON.parse(options.body)); return fetch(url, options); };
  select.value = "en";
  select.fire("change");
  await settle(20);
  assert.equal(card.querySelector(".fs-title").textContent, "Welcome");
  assert.deepEqual(writes, [{ language: "en" }]);
  assert.doesNotMatch(card.textContent, /first_start\.|settings\./);
  await env.context.OnCueI18n.persistLanguage();
  assert.deepEqual(writes[1], { language: "en" });
});

test("saved choice ignores later system language changes", async () => {
  const env = await boot(["nl-NL"], true);
  await env.context.OnCueI18n.prepareFirstStart();
  assert.equal(env.context.OnCueI18n.languagePicker().querySelector("select").value, "en");
});

test("failed language save restores the selection and shows the error", async () => {
  const env = await boot();
  const label = env.context.OnCueI18n.languagePicker();
  const select = label.querySelector("select");
  env.context.fetch = async () => ({ ok: false });
  select.value = "de"; select.fire("change"); await settle(12);
  assert.equal(select.value, "en");
  assert.match(label.textContent, /Save failed/);
  assert.equal(env.reloaded, undefined);
});

test("appearance has app and call pickers and other windows reload", async () => {
  const env = await boot();
  env.load("dashboard/notetaker/settings.js");
  env.context.OnCueSettings.open(); await settle(12);
  assert.equal(env.document.querySelectorAll("select").length, 2);
  assert.match(env.document.querySelectorAll("select")[1].textContent, /Detect automatically/);
  env.context.fetch = async () => ({ ok: true, json: async () => ({ language: "fr" }) });
  await env.timers.intervals.find(x => x.delay === 3000).fn();
  assert.equal(env.reloaded, true);
});
