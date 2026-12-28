import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import test from "node:test";
import vm from "node:vm";

import { createEnvironment, el, REPO_ROOT, settle } from "./dom_stub.mjs";

const HTML = readFileSync(resolve(REPO_ROOT, "dashboard/library.html"), "utf8");
const SCRIPTS = [...HTML.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((match) => match[1]);
// The catalog response is held back while the real i18n and page scripts run.
const CATALOG = {
  library: {
    ...JSON.parse(readFileSync(resolve(REPO_ROOT, "dashboard/i18n/en.json"), "utf8")).library,
    col_name: "Name", col_type: "Type", col_duration: "Duration", col_date: "Date",
    filter_all: "All types", filter_label: "Filter by type",
    type_call: "Call", type_meeting: "Meeting", type_self: "Recorded by me",
    coach_button_on: "Live coach: on", coach_waiting: "Live coach on, waiting for a recording",
    recording_now: "Recording", duration_min: "{minutes} min",
    months_short: "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec",
    row_actions: "Actions for {title}",
    no_transcript: "There is no transcript for this recording.",
    no_summary: "There is no summary for this recording yet.",
    restore: "Restore", delete_forever: "Delete permanently",
    empty: "No recordings yet.", rec_reason_wait: "Record is not ready yet.",
  },
  recorder: { model_failed: "Downloading the speech model failed." },
};
const SESSION = {
  id: "20261125-100000", title: "Morning recording", type: "call", status: "ready",
  duration_s: 120, started: "2026-11-25T10:00:00", deletable: true,
};

async function loadLibrary(hash = "") {
  const env = createEnvironment({
    language: "en",
    routes: {
      "/api/config": { language: "en", coach: { on: false, armed: true } },
      "/model": { state: "failed" },
      "/status": { phase: "recording", elapsed_s: 30 },
      [`/api/sessions/${SESSION.id}`]: { ...SESSION, transcript: "", summary: null },
      "/api/sessions": { sessions: [SESSION] },
      "/api/trash": { items: [{ id: SESSION.id, title: SESSION.title, date: "2026-11-25" }] },
    },
  });
  env.context.location.hash = hash;
  // Load the real formatters without mounting the menu, which has its own tests.
  env.load("dashboard/notetaker/app-menu.js");
  for (const match of HTML.matchAll(/<(\w+)\b[^>]*\bid="([^"]+)"[^>]*>/g)) {
    if (match[1] !== "template") env.mount(el(match[1], { id: match[2], hidden: /\bhidden\b/.test(match[0]) }));
  }
  env.context.Option = function Option(text, value) { return el("option", { textContent: text, value }); };
  // The shared DOM fixture accepts nodes in replaceChildren; this status also uses text.
  const modelBox = env.document.getElementById("model-box");
  const replace = modelBox.replaceChildren.bind(modelBox);
  modelBox.replaceChildren = (...nodes) => replace(...nodes.map((node) => (
    typeof node === "string" ? env.document.createTextNode(node) : node
  )));
  let releaseCatalog;
  const pendingCatalog = new Promise((resolve) => { releaseCatalog = resolve; });
  const fetch = env.context.fetch;
  env.context.fetch = async (url) => {
    if (url === "i18n/en.json") {
      await pendingCatalog;
      return { ok: true, json: async () => CATALOG };
    }
    return fetch(url);
  };
  const warnings = [];
  env.context.console = { ...console, warn: (...args) => warnings.push(args) };
  assert.equal(SCRIPTS.length, 2, "run both inline scripts in page order");
  vm.runInContext(SCRIPTS[0], env.context, { filename: "library.html:config" });
  env.load("dashboard/js/i18n.js");
  env.load("dashboard/js/coach-toggle.js");
  vm.runInContext(SCRIPTS[1], env.context, { filename: "library.html:main" });
  await settle();
  return {
    ...env, warnings,
    async finishCatalog() {
      releaseCatalog();
      await env.context.OnCueI18n.ready;
      await settle();
    },
  };
}

test("library filter and column labels use the catalog after a delayed load", async () => {
  const env = await loadLibrary();
  const get = (id) => env.document.getElementById(id);
  await env.finishCatalog();
  assert.deepEqual(get("type-filter").children.map((option) => [option.value, option.textContent]), [
    ["", "All types"], ["call", "Call"], ["meeting", "Meeting"], ["self", "Recorded by me"],
  ]);
  assert.equal(get("type-filter").getAttribute("aria-label"), "Filter by type");
  assert.equal(get("col-name").textContent, "Name");
  assert.equal(get("col-type").textContent, "Type");
  assert.equal(get("col-duration").textContent, "Duration");
  assert.equal(get("sort-date").textContent, "Date ↓");
  get("sort-date").click();
  assert.equal(get("sort-date").textContent, "Date ↑");
  get("sort-date").click();
  assert.equal(get("sort-date").textContent, "Date ↓");
  get("type-filter").value = "meeting";
  get("type-filter").fire("change");
  assert.equal(get("list").children.length, 0);
  get("type-filter").value = "call";
  get("type-filter").fire("change");
  assert.equal(get("list").children.length, 1);
});

test("all initial library translations and polling wait for the catalog", async () => {
  const env = await loadLibrary();
  const get = (id) => env.document.getElementById(id);
  assert.deepEqual(env.warnings, [], "no translation may fall back to a key before readiness");
  assert.equal(get("type-filter").children.length, 0);
  assert.equal(get("col-name").textContent, "");
  assert.equal(env.timers.intervals.length, 0);
  await env.finishCatalog();
  assert.equal(get("coach-btn").textContent, CATALOG.library.coach_button_on);
  assert.equal(get("switch-box").textContent, CATALOG.library.coach_waiting);
  assert.equal(get("model-box").textContent, CATALOG.recorder.model_failed);
  assert.equal(get("model-box").hidden, false);
  assert.equal(get("live-row").children[0].children[0].textContent, CATALOG.library.recording_now);
  assert.equal(get("list").children[0].children[1].children[1].textContent, "Call");
  assert.equal(get("list").children[0].children[2].textContent, "2 min");
  assert.equal(env.timers.intervals.length, 2);
  assert.equal(env.timers.timeouts.length, 1);
  assert.deepEqual(env.warnings, []);
});

test("opening a recording from the hash waits for translated detail text", async () => {
  const env = await loadLibrary(`#open=${SESSION.id}`);
  assert.deepEqual(env.warnings, []);
  await env.finishCatalog();
  assert.equal(env.document.getElementById("detail-view").hidden, false);
  assert.equal(env.document.getElementById("d-transcript").textContent, CATALOG.library.no_transcript);
  assert.equal(env.document.getElementById("d-hint").textContent, CATALOG.library.no_summary);
  assert.deepEqual(env.warnings, []);
});

test("opening trash from the hash waits for translated action labels", async () => {
  const env = await loadLibrary("#trash");
  assert.deepEqual(env.warnings, []);
  await env.finishCatalog();
  assert.equal(env.document.getElementById("trash-view").hidden, false);
  assert.deepEqual(env.document.getElementById("trash-list").querySelectorAll("button").map((node) => node.textContent), [
    CATALOG.library.restore, CATALOG.library.delete_forever,
  ]);
  assert.deepEqual(env.warnings, []);
});
