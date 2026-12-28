import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import test from "node:test";
import vm from "node:vm";
import { createEnvironment, el, REPO_ROOT, settle } from "./dom_stub.mjs";

const HTML = readFileSync(resolve(REPO_ROOT, "dashboard/library.html"), "utf8");
const SCRIPTS = [...HTML.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(match => match[1]);
// Match the shipped English catalogue, which the server merges with the dashboard strings.
const CATALOG = {};
let section = "";
for (const line of readFileSync(resolve(REPO_ROOT, "config/i18n/en.yaml"), "utf8").split("\n")) {
  const head = /^(\w+):\s*$/.exec(line);
  if (head) section = head[1];
  const entry = /^  (\w+): (".*")$/.exec(line);
  if (entry) CATALOG[`${section}.${entry[1]}`] = JSON.parse(entry[2]);
}

async function boot(shell, coach = { on: false, armed: false }) {
  const session = { id: "20261206-100000", title: "Morning call", type: "call",
    status: "recording", started: "2026-12-06T10:00:00", duration_s: 65 };
  const routes = { "/api/config": { coach }, "/model": { state: "ready" },
    "/status": { phase: "recording", elapsed_s: 65 }, "/api/sessions": { sessions: [session] } };
  const env = createEnvironment({ language: "en", routes });
  env.context.t = (key, params = {}) => (CATALOG[key] ?? key)
    .replace(/\{(\w+)\}/g, (match, name) => (name in params ? String(params[name]) : match));
  env.context.location = { protocol: "http:", host: "127.0.0.1:9876", hash: "" };
  if (shell) env.context.oncueShell = { platform: "macos" };
  for (const [, tag, attrs] of HTML.matchAll(/<(\w+)\b([^>]*\bid="[^"]+"[^>]*)>/g)) {
    if (tag === "template") continue;
    const node = el(tag, { hidden: /\bhidden\b/.test(attrs) });
    for (const [, key, value] of attrs.matchAll(/([\w-]+)="([^"]*)"/g)) node.setAttribute(key, value);
    env.mount(node);
  }
  env.context.Option = function(text, value) { return el("option", { textContent: text, value }); };
  env.load("dashboard/notetaker/app-menu.js");
  vm.runInContext(SCRIPTS[0], env.context);
  env.load("dashboard/js/coach-toggle.js");
  env.load("dashboard/notetaker/ai-choice.js");
  vm.runInContext(SCRIPTS[1], env.context);
  await settle();
  const sent = [];
  for (const socket of env.sockets) socket.send = value => sent.push(JSON.parse(value));
  return { ...env, routes, session, sent, get: id => env.document.getElementById(id) };
}

function observeNavigation(row) {
  const navigations = [];
  row.addEventListener("click", () => navigations.push(row.href));
  return navigations;
}

for (const shell of [true, false]) {
  const mode = shell ? "shell" : "browser";

  test(`${mode}: live row is a named, focusable link in the existing window`, async () => {
    const env = await boot(shell);
    const row = env.get("live-row").children[0];
    assert.equal(row.tagName, "A");
    assert.equal(row.href, "/record");
    assert.equal(row.getAttribute("target"), null);
    assert.notEqual(row.getAttribute("tabindex"), "-1");
    assert.equal(row.getAttribute("aria-label"), `${env.context.t("library.recording_now")} 01:05`);
    row.focus();
    assert.ok(env.document.activeElement === row);
  });

  test(`${mode}: pointer activation never sends recording or coach commands`, async () => {
    for (const coach of [{ on: false, armed: false }, { on: true, armed: false }, { on: false, armed: true }]) {
      const env = await boot(shell, coach);
      const row = env.get("live-row").children[0];
      assert.equal(row.tagName, "A");
      assert.equal(row.href, "/record");
      const requests = [...env.fetchCalls];
      const before = JSON.stringify(coach);
      let prevented = false;
      row.fire("click", { preventDefault() { prevented = true; } });
      await settle();
      assert.equal(prevented, false);
      assert.deepEqual(env.fetchCalls, requests, "opening a view must not call any API");
      assert.deepEqual(env.sent, []);
      assert.equal(JSON.stringify(coach), before);
    }
  });

  test(`${mode}: Enter and Space activate once without scrolling or sending commands`, async () => {
    const env = await boot(shell);
    const row = env.get("live-row").children[0];
    const navigations = observeNavigation(row);
    const requests = [...env.fetchCalls];
    for (const key of ["Enter", " "]) {
      let prevented = false;
      row.fire("keydown", { key, preventDefault() { prevented = true; } });
      assert.equal(prevented, true);
      row.fire("keydown", { key, repeat: true });
    }
    row.fire("keydown", { key: "Escape" });
    await settle();
    assert.deepEqual(navigations, ["/record", "/record"]);
    assert.deepEqual(env.fetchCalls, requests);
    assert.deepEqual(env.sent, []);
  });

  test(`${mode}: refresh preserves focus, updates elapsed time, and removes the row after Stop`, async () => {
    const env = await boot(shell);
    const row = env.get("live-row").children[0];
    row.focus();
    env.routes["/status"].elapsed_s = 68;
    env.tickIntervals(); await settle();
    assert.ok(env.get("live-row").children[0] === row, "refresh must retain the focused link");
    assert.ok(env.document.activeElement === row);
    assert.equal(row.querySelector(".meta").textContent, "01:08");
    assert.equal(row.getAttribute("aria-label"), `${env.context.t("library.recording_now")} 01:08`);
    assert.equal(env.get("list").children.length, 0);
    for (const status of ["transcribing", "ready"]) {
      env.routes["/status"] = { phase: status };
      env.session.status = status;
      env.tickIntervals(); await settle();
      assert.equal(env.get("live-row").children.length, 0);
      assert.equal(env.get("list").children.length, 1);
      assert.equal(env.get("list").querySelector(".name-btn").textContent, env.session.title);
    }
  });

  test(`${mode}: only an explicit recording phase shows a live control or hides a session`, async () => {
    const env = await boot(shell);
    for (const status of [null, {}, { phase: null }, { phase: {} }, { phase: "unknown" }]) {
      env.routes["/status"] = status;
      env.tickIntervals(); await settle();
      assert.equal(env.get("live-row").children.length, 0);
      assert.equal(env.get("list").children.length, 1);
    }
  });
}
