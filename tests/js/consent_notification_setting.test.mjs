import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { createEnvironment, settle } from "./dom_stub.mjs";

async function boot(answer, { platform = "macos", fail = false } = {}) {
  const env = createEnvironment({ language: "en" });
  const calls = [];
  env.context.webkit = { messageHandlers: { oncueShell: { postMessage: async message => {
    if (!message.type.endsWith("ConsentNotifications")) return { status: "notRegistered" };
    calls.push(JSON.parse(JSON.stringify(message)));
    if (fail) throw Error("Notification action failed");
    return message.type === "setConsentNotifications" ? { enabled: message.enabled, status: answer.status } : answer;
  } } } };
  const swift = readFileSync("native/oncue-bar/Sources/OnCueBar/PermissionBridge.swift", "utf8");
  vm.runInContext(swift.match(/static let script = """\n([\s\S]*?)\n\s*"""/)[1], env.context);
  // Delete inside the context: on Node 20 and 22 a delete from outside leaves the page's own global in place.
  if (platform === null) vm.runInContext("delete window.oncueShell", env.context); else env.context.oncueShell.platform = platform;
  env.load("dashboard/notetaker/settings.js");
  env.context.OnCueSettings.open(); await settle();
  const note = () => env.document.querySelector("#consent-notification-status").textContent;
  return { calls, box: env.document.querySelector("#consent-notification"), note, t: key => env.context.t(`settings.${key}`) };
}

for (const platform of [null, "windows"]) test(`notification row absent outside the Mac shell: ${platform}`, async () => {
  assert.equal((await boot({ enabled: false }, { platform })).box, null);
});

test("off by default; reading it never asks macOS, turning it on sends the opt-in", async () => {
  const env = await boot({ enabled: false, status: "authorized" });
  assert.equal(env.box.checked, false); assert.equal(env.note(), "");
  assert.deepEqual(env.calls, [{ type: "getConsentNotifications" }]);
  env.box.checked = true; env.box.fire("change"); await settle();
  assert.deepEqual(env.calls.at(-1), { type: "setConsentNotifications", enabled: true });
  assert.equal(env.box.checked, true); assert.equal(env.note(), "");
});

for (const status of ["denied", "notDetermined", "unavailable", "unknown", undefined]) test(`on but ${status}: window still asks`, async () => {
  const env = await boot({ enabled: true, status });
  assert.equal(env.box.checked, true); assert.equal(env.note(), env.t("consent_notification_denied"));
});

test("a failed bridge call shows unchecked with the failure note", async () => {
  const env = await boot({ enabled: true, status: "authorized" }, { fail: true });
  assert.equal(env.box.checked, false); assert.equal(env.note(), env.t("save_failed"));
});

test("every bridge that serves the Settings dialog gets the consent-notification controller", () => {
  const dir = "native/oncue-bar/Sources/OnCueBar/";
  for (const file of ["SettingsWindowController.swift", "LibraryWindowController.swift"]) {
    const bridges = readFileSync(dir + file, "utf8").match(/PermissionBridge\([^\n]*/g);
    assert.ok(bridges?.length, file);
    for (const line of bridges) assert.match(line, /loginItems: loginItems, consentNotifications: consentNotifications/, file);
  }
  const app = readFileSync(dir + "ShellAppDelegate.swift", "utf8");
  assert.match(app, /LibraryWindowController\(actions: self, loginItems: loginItems, consentNotifications: consentNotifications\)/);
});
