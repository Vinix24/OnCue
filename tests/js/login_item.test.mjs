import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { createEnvironment, settle } from "./dom_stub.mjs";

async function boot(status = "notRegistered", platform = "macos") {
  const env = createEnvironment({ language: "en" });
  const calls = [];
  const native = { answer: { status }, fail: false };
  env.context.webkit = { messageHandlers: { oncueShell: { postMessage: async message => {
    if (message.type.endsWith("ConsentNotifications")) return { enabled: false, status: "notDetermined" };
    calls.push(JSON.parse(JSON.stringify(message)));
    if (native.fail) throw Error("Login item action failed");
    return message.type === "openLoginItemsSettings" ? true : native.answer;
  } } } };
  const swift = readFileSync("native/oncue-bar/Sources/OnCueBar/PermissionBridge.swift", "utf8");
  vm.runInContext(swift.match(/static let script = """\n([\s\S]*?)\n\s*"""/)[1], env.context);
  // Delete inside the context: on Node 20 and 22 a delete from outside leaves the page's own global in place.
  if (platform === null) vm.runInContext("delete window.oncueShell", env.context); else env.context.oncueShell.platform = platform;
  env.load("dashboard/notetaker/settings.js");
  env.context.OnCueSettings.open(); await settle();
  const get = selector => env.document.querySelector(selector);
  return { ...env, calls, native, box: () => get("#login-item"), note: () => get("#login-item-status"),
    approval: () => get("#login-item-settings"),
    async activate() { env.context.dispatchEvent(new env.context.CustomEvent("oncue-activated")); await settle(); },
    async toggle(enabled) { this.box().checked = enabled; this.box().fire("change"); await settle(); },
  };
}

for (const platform of [null, "windows"]) test(`login row absent outside Mac shell: ${platform}`, async () => {
  const env = await boot("enabled", platform);
  assert.equal(env.box(), null); assert.deepEqual(env.calls, []);
});

for (const status of ["enabled", "requiresApproval", "notRegistered", "notFound", "unknown"]) {
  test(`native status ${status} renders honestly`, async () => {
    const env = await boot(status);
    assert.ok(env.box()); assert.equal(env.box().checked, status === "enabled");
    assert.equal(env.box().disabled, ["notFound", "unknown"].includes(status));
    assert.equal(env.approval().hidden, status !== "requiresApproval");
    assert.equal(env.note().textContent, ["enabled", "notRegistered"].includes(status) ? "" : env.context.t(`settings.login_item_${status}`));
    assert.deepEqual(env.calls, [{ type: "getLoginItem" }]);
    assert.deepEqual(env.fetchCalls, []); assert.deepEqual(env.storage, {});
    assert.equal(env.missingI18nKeys.filter(key => key.includes("login_item")).length, 0);
  });
}

for (const answer of [undefined, null, {}, { status: null }, { status: 1 }, { status: "future" }]) {
  for (const method of ["get", "set"]) test(`${method} rejects missing or invalid evidence: ${JSON.stringify(answer)}`, async () => {
    const env = await boot(); env.native.answer = answer;
    if (method === "get") await env.activate(); else await env.toggle(true);
    assert.equal(env.box().checked, false); assert.equal(env.box().disabled, true);
    assert.equal(env.note().textContent, env.context.t("settings.login_item_unknown"));
  });
}

test("toggle uses the returned status, opens approval settings and re-reads on activation", async () => {
  const env = await boot(); env.native.answer = { status: "requiresApproval" };
  await env.toggle(true); assert.equal(env.box().checked, false); assert.equal(env.approval().hidden, false);
  env.approval().click(); await settle();
  env.native.answer = { status: "enabled" }; await env.activate(); assert.equal(env.box().checked, true);
  env.native.answer = { status: "notRegistered" }; await env.toggle(false); assert.equal(env.box().checked, false);
  env.native.answer = { status: "enabled" }; await env.toggle(true); assert.equal(env.box().checked, true);
  assert.deepEqual(env.calls, [{ type: "getLoginItem" }, { type: "setLoginItem", enabled: true },
    { type: "openLoginItemsSettings" }, { type: "getLoginItem" }, { type: "setLoginItem", enabled: false }, { type: "setLoginItem", enabled: true }]);
  assert.deepEqual(env.fetchCalls, []); assert.deepEqual(env.storage, {});
});

for (const operation of ["read", "enable", "disable", "settings"]) test(`${operation} failure leaves the switch off with an error`, async () => {
  const env = await boot(operation === "settings" ? "requiresApproval" : "enabled"); env.native.fail = true;
  if (operation === "read") await env.activate();
  else if (operation === "settings") { env.approval().click(); await settle(); }
  else await env.toggle(operation === "enable");
  assert.equal(env.box().checked, false);
  assert.equal(env.note().textContent, env.context.t("settings.login_item_failed"));
});

test("activation stops reading after leaving Appearance or closing settings", async () => {
  const env = await boot();
  env.document.querySelectorAll(".st-tab").find(tab => tab.dataset.tab === "about").click(); await settle();
  await env.activate(); assert.equal(env.calls.length, 1);
  env.document.querySelectorAll(".st-tab")[0].click(); await settle(); assert.equal(env.calls.length, 2);
  env.context.OnCueSettings.close(); await env.activate(); assert.equal(env.calls.length, 2);
});

test("pending mutation stays off and cannot be overwritten by an activation read", async () => {
  const env = await boot("enabled"); let reject;
  env.native.answer = new Promise((resolve, fail) => { reject = fail; });
  env.box().checked = false; env.box().fire("change"); await settle();
  assert.equal(env.box().checked, false); assert.equal(env.box().disabled, true);
  await env.activate(); assert.equal(env.calls.length, 2);
  reject(Error("Login item action failed")); await settle();
  assert.equal(env.box().checked, false); assert.equal(env.box().disabled, false);
  assert.equal(env.note().textContent, env.context.t("settings.login_item_failed"));
});

test("login strings exist in all five static catalogs", () => {
  for (const language of ["en", "nl", "de", "fr", "es"]) {
    const { settings } = JSON.parse(readFileSync(`dashboard/i18n/${language}.json`, "utf8"));
    for (const key of ["label", "requiresApproval", "notFound", "unknown", "failed", "settings"]) assert.ok(settings[`login_item_${key}`]);
  }
});
