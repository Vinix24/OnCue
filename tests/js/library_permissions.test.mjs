import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { createEnvironment, el, settle } from "./dom_stub.mjs";

const html = readFileSync("dashboard/library.html", "utf8");
async function boot(state, failure = "", browser = false) {
  const env = createEnvironment({ language: "en" });
  let release, push;
  const calls = [], warnings = [];
  let read = () => { if (failure === "read") throw Error("unavailable"); return { microphone: state }; };
  env.context.OnCueI18n.ready = new Promise(resolve => { release = resolve; });
  env.context.console = { warn: (...args) => warnings.push(args) };
  for (const id of ["microphone-warning", "microphone-warning-text", "microphone-settings"]) {
    const tag = html.match(new RegExp(`<([a-z]+)\\b[^>]*id="${id}"[^>]*>`));
    assert.ok(tag);
    const node = el(tag[1], { id, hidden: /\bhidden\b/.test(tag[0]) });
    for (const [, key, value] of tag[0].matchAll(/([\w-]+)="([^"]*)"/g)) node.setAttribute(key, value);
    env.mount(node);
  }
  if (!browser) env.context.oncueShell = {
    getPermissions: () => read(),
    onPermissions(callback) { if (failure === "subscribe") throw Error("unavailable"); push = callback; },
    openSettings(pane) { calls.push(pane); if (failure === "settings") throw Error("unavailable"); },
    requestMicrophone() { assert.fail("the library must never request microphone access"); },
  };
  vm.runInContext(html.match(/<script id="library-permissions">([\s\S]*?)<\/script>/)[1], env.context);
  await settle();
  return { ...env, calls, warnings, get: id => env.document.getElementById(id),
    push: snapshot => push(snapshot), setRead: fn => { read = fn; },
    async ready() { release(); await settle(); },
  };
}

for (const state of ["denied", "restricted", "notDetermined", "unknown", undefined, null, 7, "authorized", "granted"]) {
  test(`microphone ${state}: only granted clears the warning`, async () => {
    const env = await boot(state);
    await env.ready();
    const banner = env.get("microphone-warning");
    assert.equal(banner.hidden, state === "granted");
    assert.equal(banner.classList.contains("failed"), ["denied", "restricted"].includes(state));
    if (state !== "granted") {
      const key = ["denied", "restricted", "notDetermined"].includes(state) ? state : "unknown";
      assert.equal(env.get("microphone-warning-text").textContent, env.context.t("library.mic_" + key));
    }
    env.push({ microphone: "granted" }); assert.equal(banner.hidden, true);
    env.push({ microphone: state }); await settle(); assert.equal(banner.hidden, state === "granted");
    assert.deepEqual(env.missingI18nKeys, []);
  });
}

for (const failure of ["read", "subscribe"]) {
  test(`${failure} failure stays visible`, async () => {
    const env = await boot("granted", failure);
    await env.ready();
    assert.equal(env.get("microphone-warning").hidden, false);
    assert.equal(env.get("microphone-warning-text").textContent, env.context.t("library.mic_unknown"));
    assert.equal(env.warnings.length, 1);
  });
}

test("settings failure keeps the last sentence instead of announcing a failed check", async () => {
  const env = await boot("denied", "settings");
  await env.ready();
  env.get("microphone-settings").click(); await settle();
  assert.deepEqual(env.calls, ["microphone"]);
  assert.equal(env.get("microphone-warning").hidden, false);
  assert.equal(env.get("microphone-warning-text").textContent, env.context.t("library.mic_denied"));
  assert.equal(env.warnings.length, 1);
});

test("browser has no warning; shell text and settings label wait for the catalog", async () => {
  const browser = await boot("denied", "", true); await browser.ready();
  assert.equal(browser.get("microphone-warning").hidden, true);
  const env = await boot();
  assert.equal(env.get("microphone-warning").hidden, true);
  assert.equal(env.get("microphone-warning-text").textContent, "");
  assert.equal(env.get("microphone-settings").textContent, "");
  await env.ready();
  assert.equal(env.get("microphone-warning").getAttribute("role"), "status");
  assert.equal(env.get("microphone-warning").getAttribute("aria-live"), "polite");
  assert.equal(env.get("microphone-warning").getAttribute("aria-labelledby"), "microphone-warning-text");
  assert.equal(env.get("microphone-settings").textContent, "Open Microphone settings");
  env.get("microphone-settings").click(); await settle();
  assert.deepEqual(env.calls, ["microphone"]);
});

test("re-check keeps the last sentence and ignores replies older than a push", async () => {
  const env = await boot("denied"); await env.ready();
  const text = env.get("microphone-warning-text");
  const previous = text.textContent;
  let finish;
  env.setRead(() => new Promise(resolve => { finish = resolve; }));
  env.push({ microphone: "unknown" }); await settle();
  assert.equal(text.textContent, previous);
  assert.equal(env.get("microphone-warning").hidden, false);
  env.push({ microphone: "granted" });
  finish({ microphone: "denied" }); await settle();
  assert.equal(env.get("microphone-warning").hidden, true);
  env.push({ microphone: "unknown" }); await settle();
  assert.equal(env.get("microphone-warning").hidden, true);
  assert.equal(text.textContent, previous);
  finish({ microphone: "unknown" }); await settle();
  assert.equal(env.get("microphone-warning").hidden, false);
  assert.equal(text.textContent, env.context.t("library.mic_unknown"));
});

test("missing, null and malformed snapshots never clear a warning", async () => {
  const env = await boot(); await env.ready();
  for (const snapshot of [undefined, null, {}, "granted", { microphone: {} }]) {
    env.push(snapshot);
    assert.equal(env.get("microphone-warning").hidden, false);
    assert.equal(env.get("microphone-warning-text").textContent, env.context.t("library.mic_unknown"));
  }
});

test("the library's bridge script has no requestMicrophone", () => {
  const swift = readFileSync("native/oncue-bar/Sources/OnCueBar/PermissionBridge.swift", "utf8");
  const script = swift.match(/static let script = """\n([\s\S]*?)\n\s*"""/)[1].replace(/^ {4}/gm, "") + "\n";
  const line = JSON.parse(swift.match(/static let requestLine = ("[^\n]*")/)[1]);
  assert.ok(script.includes(line));
  assert.doesNotMatch(script.replace(line, ""), /requestMicrophone/);
  const library = readFileSync("native/oncue-bar/Sources/OnCueBar/LibraryWindowController.swift", "utf8");
  assert.match(library, /PermissionBridge\(view: view, allowsRequest: false, loginItems: loginItems, consentNotifications: consentNotifications\)/);
});
