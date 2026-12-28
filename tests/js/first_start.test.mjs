/**
 * dashboard/first-start.js — the notetaker's first-start wizard.
 *
 * Two product decisions are protected here:
 *  - page load runs only the silent checks (the speech model and speed); the
 *    route/tap check belongs to the voice card because it raises the macOS
 *    system-audio prompt;
 *  - a successful AI-service save shows the saved check mark and moves to the
 *    done card by itself, instead of asking for another "Not now" click.
 *
 * The module is driven the way a browser drives it: stub the endpoints, load
 * the real script, click the real buttons and read the DOM it produced.
 */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

import { createEnvironment, settle } from "./dom_stub.mjs";

const API = "/api/first-start";

// Only the first_start.* keys this test drives. t() falls back to the key
// name, so a missing entry fails an assertion visibly rather than quietly.
const STRINGS = {
  step_aria: "Step {current} of {total}",
  privacy_title: "Welcome to OnCue",
  privacy_local: "Recordings and transcripts stay on this Mac.",
  privacy_ai: "Only the text goes to an AI service.",
  privacy_consent: "You tell the people that you are recording.",
  privacy_agree_before: "I agree to the ",
  privacy_link: "privacy statement",
  privacy_agree_after: ".",
  continue: "Continue",
  voice_allow: "Your Mac may ask for the microphone.",
  voice_say: "Say a sentence.",
  voice_listening: "Listening…",
  voice_writing: "Writing down what OnCue heard…",
  voice_heard: "OnCue heard: '{text}'",
  summary_text: "An AI service is optional.",
  provider_label: "AI service",
  provider_none: "None",
  key_label: "API key",
  key_hint: "It stays on this Mac.",
  not_now: "Not now",
  set_up_ai: "Set up an AI service",
  save: "Save",
  saving: "Saving…",
  saved: "Saved. OnCue uses this AI service for summaries.",
  save_failed: "Saving failed. Try again.",
  fix_mic_failed: "OnCue could not start the microphone. Check that it is connected, then try again.",
  fix_transcribe_failed: "OnCue could not write down the test. Try again.",
  save_step_failed: "OnCue could not save this step. Try again.",
  try_again: "Try again",
  done_title: "You're ready.",
  open: "Open OnCue",
};

function fakeT(key, params = {}) {
  const name = key.replace(/^first_start\./, "");
  const value = Object.prototype.hasOwnProperty.call(STRINGS, name) ? STRINGS[name] : name;
  return value.replace(/\{(\w+)\}/g, (match, field) => (
    Object.prototype.hasOwnProperty.call(params, field) ? String(params[field]) : match
  ));
}

const BASE_ROUTES = {
  [`${API}/privacy`]: { complete: false, privacy_accepted: true },
  [`${API}/complete`]: { complete: true },
  [`${API}/restart`]: { complete: true },
  [`${API}/preflight`]: {
    speed: { ok: true, error: null },
    model: { ok: true, error: null },
  },
  [`${API}/voice-test/record`]: { status: "recorded", peak_db: -20, mean_db: -30, tap: "ok" },
  [`${API}/voice-test/transcribe`]: { status: "ok", transcript: "This is my first test." },
  [`${API}/voice-test/discard`]: { ok: true },
  [`${API}/provider-options`]: {
    provider: "openai",
    key_env: "OPENAI_API_KEY",
    key_present: false,
    options: [
      { id: "openai", key_env: "OPENAI_API_KEY", needs_key: true },
      { id: "ollama", key_env: null, needs_key: false },
    ],
  },
  [`${API}/provider`]: {
    ok: true,
    reason: "saved",
    message: "Saved. OnCue uses this AI service for summaries.",
    provider: "openai",
  },
  "/model": { state: "ready" },
  "/status": { phase: "idle" },
  // Last: it is a prefix of every route above, so the specific ones must win
  // the stub's first substring match.
  [API]: { complete: false },
};

async function boot(overrides = {}, setup = () => {}) {
  const env = createEnvironment({ routes: { ...BASE_ROUTES, ...overrides }, language: "en" });
  env.context.t = fakeT;
  env.context.OnCueI18n = { t: fakeT, ready: Promise.resolve(), DEFAULT_LANGUAGE: "en" };
  setup(env);
  env.load("dashboard/notetaker/provider-form.js"); // the page loads it before first-start.js
  env.load("dashboard/first-start.js");
  await settle(16);
  return env;
}

const overlayOf = (env) => env.document.getElementById("first-start-overlay");
const cardOf = (env) => overlayOf(env).querySelector(".fs-card");

async function runAllTimers(env) {
  for (let guard = 0; guard < 20 && env.timers.timeouts.length > 0; guard += 1) {
    const batch = env.timers.timeouts.splice(0);
    batch.forEach(({ fn }) => fn());
    await settle(16);
  }
}

async function runTimerWithDelay(env, delay) {
  const index = env.timers.timeouts.findIndex(({ delay: value }) => value === delay);
  assert.notEqual(index, -1, `expected a ${delay} ms timer to be scheduled`);
  const [{ fn }] = env.timers.timeouts.splice(index, 1);
  fn();
  await settle(16);
}

async function goToSummaryCard(env) {
  let card = cardOf(env);
  const box = card.querySelector(".fs-check input");
  box.checked = true;
  box.fire("change");
  const privacyContinue = card.querySelector(".fs-primary");
  assert.equal(privacyContinue.disabled, false);
  privacyContinue.click();
  await settle(16);

  // Card 2 records the sample as soon as it appears; the timer starts that.
  await runAllTimers(env);
  card = cardOf(env);
  const voiceContinue = card.querySelector(".fs-primary");
  assert.equal(voiceContinue.textContent, "Continue", "the voice card heard the sample");
  voiceContinue.click();
  await settle(16);
}

test("the card carries the OnCue mark and name as an <img> from assets", async () => {
  const env = await boot();
  const card = cardOf(env);
  const mark = card.querySelector(".fs-brand img");
  assert.ok(mark, "the OnCue mark must be in the card header");
  assert.match(mark.src, /\/assets\/oncue-mark\.svg$/);
  assert.equal(card.querySelector(".fs-brand-name").textContent, "OnCue");
  const dots = card.querySelectorAll(".fs-dot");
  assert.equal(dots.length, 4);
  assert.equal(dots[0].classList.contains("on"), true);
});

test("page load runs only the silent checks, never the voice/tap recording", async () => {
  const env = await boot();
  assert.ok(
    env.fetchCalls.includes(`${API}/preflight`),
    "the silent model/speed preflight should still run at page load",
  );
  assert.equal(
    env.fetchCalls.some((url) => url.includes("/voice-test/")),
    false,
    "the route/tap check may only run when the voice card opens",
  );
});

test("a successful AI-service save shows the saved mark and advances by itself", async () => {
  const env = await boot();
  await goToSummaryCard(env);
  const card = cardOf(env);

  const setup = card.querySelectorAll(".fs-action").find((node) => node.textContent === "Set up an AI service");
  setup.click();
  await settle(16);

  card.querySelector(".fs-field input").value = "sk-test-1234567";
  const save = card.querySelectorAll(".fs-action").find((node) => node.textContent === "Save");
  save.click();
  await settle(16);

  const saved = card.querySelector(".fs-ok");
  assert.ok(saved, "a saved row with a check mark must appear");
  assert.equal(saved.classList.contains("fs-hidden"), false, "the saved row must be visible");
  assert.match(saved.textContent, /Saved/);

  // Still card 3 until the short "moment" passes.
  await runTimerWithDelay(env, 900);
  assert.equal(cardOf(env).querySelector(".fs-title").textContent, "You're ready.");
  assert.equal(cardOf(env).querySelector(".fs-primary").textContent, "Open OnCue");
});

test("a failed save stays on card 3 and schedules no auto-advance", async () => {
  const env = await boot();
  // A failed save is a non-2xx response, not a 200 with ok:false.
  const baseFetch = env.context.fetch;
  env.context.fetch = async (url, options) => {
    env.fetchCalls.push(String(url));
    if (String(url).includes(`${API}/provider`)) {
      return {
        ok: false,
        json: async () => ({ ok: false, reason: "save_failed", message: "Saving failed. Try again." }),
      };
    }
    return baseFetch(url, options);
  };
  await goToSummaryCard(env);
  const card = cardOf(env);
  card.querySelectorAll(".fs-action").find((node) => node.textContent === "Set up an AI service").click();
  await settle(16);
  card.querySelector(".fs-field input").value = "sk-test-1234567";
  card.querySelectorAll(".fs-action").find((node) => node.textContent === "Save").click();
  await settle(16);

  const messages = card.querySelectorAll(".fs-message");
  assert.equal(messages[messages.length - 1].textContent, "Saving failed. Try again.");
  assert.equal(env.timers.timeouts.some(({ delay }) => delay === 900), false);
  assert.equal(card.querySelector(".fs-ok").classList.contains("fs-hidden"), true);
});

test("a failed model still asks the server to drop the voice sample", async () => {
  const env = await boot({ "/model": { state: "failed" } });
  const card = cardOf(env);
  card.querySelector(".fs-check input").checked = true;
  card.querySelector(".fs-check input").fire("change");
  card.querySelector(".fs-primary").click();
  await settle(16);
  await runAllTimers(env);
  assert.ok(env.fetchCalls.includes(`${API}/voice-test/transcribe`));
  assert.ok(cardOf(env).querySelector(".fs-fix"));
});

test("a failed model retries the download before the voice step runs", async () => {
  const env = await boot({ "/model": { state: "failed" } });
  let card = cardOf(env);
  card.querySelector(".fs-check input").checked = true;
  card.querySelector(".fs-check input").fire("change");
  card.querySelector(".fs-primary").click();
  await settle(16);
  await runAllTimers(env);
  card = cardOf(env);
  assert.equal(card.querySelector(".fs-primary").textContent, "Try again");
  const baseFetch = env.context.fetch;
  env.context.fetch = async (url, options) => {
    if (String(url).includes("/model/retry")) {
      env.fetchCalls.push(String(url));
      return { ok: true, json: async () => ({ state: "downloading" }) };
    }
    return baseFetch(url, options);
  };
  card.querySelector(".fs-primary").click();
  await settle(16);
  const retryIndex = env.fetchCalls.lastIndexOf("/model/retry");
  const recordIndex = env.fetchCalls.lastIndexOf(`${API}/voice-test/record`);
  assert.ok(retryIndex !== -1 && retryIndex < recordIndex, "the model retry must run before the voice step");
});

test("a rejected privacy save re-enables Continue and shows the save sentence", async () => {
  const env = await boot();
  const baseFetch = env.context.fetch;
  env.context.fetch = async (url, options) => {
    if (String(url).includes(`${API}/privacy`)) {
      env.fetchCalls.push(String(url));
      throw new Error("connection refused");
    }
    return baseFetch(url, options);
  };
  const card = cardOf(env);
  const box = card.querySelector(".fs-check input");
  box.checked = true;
  box.fire("change");
  const button = card.querySelector(".fs-primary");
  button.click();
  await settle(16);
  assert.equal(button.disabled, false, "Continue must be usable again after a rejected save");
  assert.equal(button.textContent, "Try again");
  assert.equal(card.querySelector(".fs-message").textContent, "OnCue could not save this step. Try again.");
  assert.equal(card.querySelector(".fs-title").textContent, "Welcome to OnCue");
});

test("running setup again audits first; a failed audit shows a retry instead of opening", async () => {
  const env = createEnvironment({ routes: BASE_ROUTES, language: "en" });
  env.context.t = fakeT;
  env.context.OnCueI18n = { t: fakeT, ready: Promise.resolve(), DEFAULT_LANGUAGE: "en" };
  let failRestart = true;
  const baseFetch = env.context.fetch;
  env.context.fetch = async (url, options) => {
    env.fetchCalls.push(String(url));
    if (String(url).includes(`${API}/restart`) && failRestart) {
      return { ok: false, json: async () => ({ detail: "OnCue could not save this step. Try again." }) };
    }
    return baseFetch(url, options);
  };
  const link = env.document.createElement("a");
  link.id = "setup-again";
  env.mount(link);
  env.load("dashboard/notetaker/provider-form.js"); // the page loads it before first-start.js
  env.load("dashboard/first-start.js");
  await settle(16);

  link.fire("click");
  await settle(16);
  let card = cardOf(env);
  assert.equal(card.querySelector(".fs-fix").textContent, "OnCue could not save this step. Try again.");
  assert.equal(card.querySelector(".fs-primary").textContent, "Try again");

  failRestart = false;
  card.querySelector(".fs-primary").click();
  await settle(16);
  assert.equal(cardOf(env).querySelector(".fs-title").textContent, "Welcome to OnCue");
});

async function openVoiceCard(env) {
  const card = cardOf(env);
  card.querySelector(".fs-check input").checked = true;
  card.querySelector(".fs-check input").fire("change");
  card.querySelector(".fs-primary").click();
  await settle(16);
  await runAllTimers(env);
}

test("a rejected voice request ends on the fix card with a usable Try again", async () => {
  const cases = [
    [`${API}/voice-test/record`, STRINGS.fix_mic_failed],
    [`${API}/voice-test/transcribe`, STRINGS.fix_transcribe_failed],
  ];
  for (const [path, sentence] of cases) {
    const env = await boot();
    const baseFetch = env.context.fetch;
    env.context.fetch = async (url, options) => {
      if (!String(url).includes(path)) return baseFetch(url, options);
      throw new Error("connection refused");
    };
    await openVoiceCard(env);
    assert.equal(cardOf(env).querySelector(".fs-fix").textContent, sentence, path);
    assert.equal(cardOf(env).querySelector(".fs-status"), null, path);
    assert.equal(cardOf(env).querySelector(".fs-primary").textContent, "Try again", path);
    assert.equal(cardOf(env).querySelector(".fs-primary").disabled, false, path);
  }
});
test("a retried voice card rebinds the open level socket to the new meter", async () => {
  const env = await boot();
  let fail = true;
  const baseFetch = env.context.fetch;
  env.context.fetch = async (url, options) => {
    if (fail && String(url).includes(`${API}/voice-test/record`)) throw new Error("connection refused");
    return baseFetch(url, options);
  };
  await openVoiceCard(env);
  fail = false;
  cardOf(env).querySelector(".fs-primary").click();
  const fill = cardOf(env).querySelector(".fs-meter span");
  env.sockets[0].deliver({ type: "voice_level", db: -30 });
  assert.equal(fill.style.width, "50%", "levels must reach the meter built by the retry");
});
test("every request in the wizard goes through the single request helper", () => {
  const source = readFileSync(new URL("../../dashboard/first-start.js", import.meta.url), "utf8");
  assert.equal((source.match(/\bfetch\s*\(/g) || []).length, 1, "only the helper may call fetch");
});

for (const [name, body, ok] of [["persisted", { complete: true }, true], ["bridge rejected", { complete: true }, true], ["false", { complete: false }, true],
  ["missing", {}, true], ["null", { complete: null }, true], ["malformed", "broken", true],
  ["unknown", { complete: "yes" }, true], ["numeric", { complete: 1 }, true], ["read failed", {}, false], ["complete 500", {}, false]]) {
  test(`standalone Done: ${name}`, async () => {
    const messages = [], events = [];
    const env = await boot({}, (env) => {
      env.document.body.dataset.standalone = "true";
      env.context.webkit = { messageHandlers: { oncueShell: { postMessage: (body) => name === "bridge rejected" ? Promise.reject(Error("bridge failed")) : messages.push(body.type) } } };
      env.context.addEventListener("oncue-first-start-complete", () => events.push("done"));
    });
    assert.equal(env.document.querySelector(".fs-overlay"), null);
    assert.equal(env.document.querySelector("main").getAttribute("inert"), null);
    await goToSummaryCard(env);
    cardOf(env).querySelector(".fs-primary").click();
    const fetch = env.context.fetch;
    env.context.fetch = async (url, options) => url === API || (name === "complete 500" && url === API + "/complete")
      ? { ok, status: ok ? 200 : 500, json: async () => body } : fetch(url, options);
    cardOf(env).querySelector(".fs-primary").click();
    await settle(16);
    assert.deepEqual(messages, name === "persisted" ? ["firstStartDone"] : []);
    assert.equal(events.length, name === "bridge rejected" ? 1 : messages.length);
    assert.equal(overlayOf(env).hidden, false, "only the shell's own recheck may close the window");
    if (name !== "persisted") assert.equal(cardOf(env).querySelector(".fs-primary").textContent, "Try again");
  });
}

test("standalone text waits for the real catalog loader", async () => {
  let release;
  const catalog = new Promise((resolve) => { release = resolve; });
  const env = await boot({}, (env) => {
    env.document.body.dataset.standalone = "true";
    const fetch = env.context.fetch;
    env.context.fetch = (url, options) => url === "i18n/en.json" ? catalog : fetch(url, options);
    env.load("dashboard/js/i18n.js");
  });
  assert.equal(overlayOf(env), null);
  assert.equal(env.document.body.textContent, "");
  release({ ok: true, json: async () => ({ first_start: STRINGS }) });
  await settle(16);
  assert.equal(cardOf(env).querySelector(".fs-title").textContent, "Welcome to OnCue");
  assert.doesNotMatch(env.document.body.textContent, /first_start\./);
});

test("browser Done keeps the overlay dismissal behavior without a bridge", async () => {
  const env = await boot();
  await goToSummaryCard(env);
  cardOf(env).querySelector(".fs-primary").click();
  cardOf(env).querySelector(".fs-primary").click();
  await settle(16);
  assert.equal(overlayOf(env).hidden, true);
});

test("library setup never offers or calls the native microphone request", async () => {
  const env = await boot({}, env => {
    env.context.oncueShell = new Proxy({}, { get() { assert.fail("library setup must not use the permission bridge"); } });
  });
  cardOf(env).querySelector(".fs-primary").click(); await settle();
  assert.equal(env.document.getElementById("fs-mic-ask"), null);
  assert.equal(env.document.getElementById("fs-microphone"), null);
});

for (const state of ["notDetermined", "granted", "denied", "restricted", "unknown", undefined, null, 7, "authorized", "throws", "subscriptionThrows"]) {
  test(`shell microphone ${state} stays honest in the card`, async () => {
    let push, calls = [], release;
    const ready = new Promise(resolve => { release = resolve; });
    const env = await boot({}, env => {
      env.document.body.dataset.standalone = "true";
      env.context.OnCueI18n.ready = ready;
      const native = {
        getPermissions() { if (state === "throws") throw Error("bridge unavailable"); return { microphone: state }; },
        onPermissions(callback) { push = snapshot => env.context.dispatchEvent(new env.context.CustomEvent("oncue-permissions", { detail: snapshot })); if (state === "subscriptionThrows") throw Error("subscription unavailable"); },
        requestMicrophone() { calls.push("request"); return { microphone: "granted" }; },
        openSettings(pane) { calls.push(pane); },
      };
      env.context.webkit = { messageHandlers: { oncueShell: { postMessage: ({ type, pane }) => native[type](pane) } } };
      const source = readFileSync("native/oncue-bar/Sources/OnCueBar/PermissionBridge.swift", "utf8");
      vm.runInContext(source.match(/static let script = """([\s\S]*?)"""/)[1], env.context);
      const subscribe = env.context.oncueShell.onPermissions;
      env.context.oncueShell.onPermissions = callback => { native.onPermissions(callback); subscribe(callback); };
    });
    assert.equal(push, undefined); assert.equal(overlayOf(env), null);
    release(); await settle(16);
    assert.deepEqual(calls, []);
    cardOf(env).querySelector(".fs-primary").click(); await settle(16);
    const status = env.document.getElementById("fs-microphone");
    assert.equal(status.dataset.state, ["notDetermined", "granted", "denied", "restricted"].includes(state) ? state : "unknown");
    assert.equal(status.getAttribute("aria-live"), "polite");
    const buttons = cardOf(env).querySelectorAll(".fs-action").slice(0, 3);
    assert.deepEqual(buttons.map(button => button.textContent), ["mic_ask", "mic_settings", "Try again"]);
    assert.equal(env.document.getElementById("fs-mic-ask"), buttons[0]);
    const shown = () => buttons.filter(button => !button.hidden).map(button => button.textContent);
    const expected = state === "granted" ? [] : state === "notDetermined" ? ["mic_ask"] : ["mic_settings", "Try again"];
    assert.deepEqual(shown(), expected);
    const focused = env.document.activeElement;
    assert.equal(focused, state === "granted" ? env.document.getElementById("fs-audio-check") : buttons[state === "notDetermined" ? 0 : 1]);
    if (state === "subscriptionThrows") return;
    push({ microphone: "notDetermined" }); buttons[0].click(); await settle(16);
    assert.equal(status.dataset.state, "granted");
    assert.deepEqual(shown(), []);
    push({ microphone: "denied" }); assert.equal(status.dataset.state, "denied");
    buttons[1].click(); await settle(16); assert.deepEqual(calls, ["request", "microphone"]);
    push({ microphone: "granted" }); buttons[2].click(); await settle(16);
    assert.equal(status.dataset.state === "granted", state === "granted");
    assert.equal(shown().length === 0, state === "granted");
    assert.equal(env.fetchCalls.some(url => url.includes("/voice-test/")), false);
  });
}
for (const state of ["granted", "denied", "unknown", "deferred", "busy", undefined, null, 7, "authorized", "network", "tone", "cleanup"]) {
  test(`system audio ${state}: explicit probe, honest row, one activation retry`, async () => {
    const url = "/api/permissions/system-audio/probe", calls = [], data = { status: state }; let visible, render, release;
    const pending = new Promise(resolve => { release = resolve; });
    const strings = { ...STRINGS, ...JSON.parse(readFileSync("dashboard/i18n/en.json", "utf8")).first_start, fix_tap_failed: "Allow audio recording in System Settings." };
    const env = await boot({ [url]: data }, env => {
      env.document.body.dataset.standalone = "true";
      env.context.t = key => strings[key.replace("first_start.", "")];
      env.context.OnCueI18n.languagePicker = (_, redraw) => { render = redraw; return env.document.createElement("select"); };
      env.context.oncueShell = { getPermissions: () => ({ microphone: "granted" }), onPermissions() {}, openSettings: pane => calls.push(pane) };
      env.document.addEventListener = (type, fn) => { if (type === "visibilitychange") visible = fn; };
      env.context.AudioContext = class {
        currentTime = 0; async resume() { await pending; if (state === "tone") throw Error("audio unavailable"); }
        createGain() { return { gain: {}, connect() {} }; }
        createOscillator() { return { connect() {}, start() {}, stop(time) { assert.equal(time, 1); this.onended(); } }; }
        async close() { if (state === "cleanup") throw Error("close failed"); calls.push("closed"); }
      };
    });
    assert.equal(env.fetchCalls.includes(url), false);
    cardOf(env).querySelector(".fs-primary").click(); await settle(16);
    assert.equal(env.fetchCalls.includes(url), false);
    let row = env.document.getElementById("fs-system-audio"), check = env.document.getElementById("fs-audio-check");
    assert.equal(row.textContent, "System audio: not checked yet.");
    const settingsButton = () => env.document.getElementById("fs-audio-settings");
    assert.equal(check.hidden, false); assert.equal(settingsButton().hidden, true);
    assert.equal(cardOf(env).querySelector(".fs-primary").disabled, true);
    if (state === "network") {
      const fetch = env.context.fetch;
      env.context.fetch = (path, options) => { if (path === url) throw Error("offline"); return fetch(path, options); };
    }
    check.click(); await settle(16);
    assert.equal(row.textContent, "System audio: checking...");
    assert.equal(check.disabled, true);
    assert.equal(cardOf(env).querySelector(".fs-primary").disabled, true);
    render();
    row = env.document.getElementById("fs-system-audio"); check = env.document.getElementById("fs-audio-check");
    assert.equal(row.textContent, "System audio: checking...");
    assert.equal(check.disabled, true);
    assert.equal(cardOf(env).querySelector(".fs-primary").disabled, true);
    release(); await settle(16);
    assert.equal(cardOf(env).querySelector(".fs-primary").disabled, row.dataset.state !== "granted");
    assert.equal(row.dataset.state === "granted", state === "granted");
    assert.equal(check.disabled, false); assert.equal(check.textContent, strings.try_again);
    assert.equal(check.hidden, row.dataset.state === "granted");
    assert.equal(settingsButton().hidden, row.dataset.state === "granted" || ["deferred", "busy"].includes(state));
    assert.equal(row.textContent, strings[state === "denied" ? "fix_tap_failed" : "system_audio_" + (["deferred", "busy"].includes(state) ? "checking" : row.dataset.state)]);
    if (state === "tone" || state === "network") return;
    if (!settingsButton().hidden) settingsButton().click();
    if (state !== "granted") assert.notEqual(row.dataset.state, "granted");
    data.status = "unknown";
    env.context.dispatchEvent(new env.context.CustomEvent("oncue-activated"));
    visible(); await settle(16);
    assert.equal(env.fetchCalls.filter(path => path === url).length, 2); assert.equal(row.dataset.state, "unknown");
  });
}

async function permissionCard() {
  const live = { microphone: "granted", status: "granted", phase: "idle", reads: 0, tones: 0 };
  const intervals = new Map(), events = new Map(); let timer = 0;
  const output = { muted: null };
  const env = await boot({ "/status": live, "/api/permissions/system-audio/probe": live, "/api/permissions/system-audio/output": output }, env => {
    env.document.body.dataset.standalone = "true";
    env.context.oncueShell = { onPermissions() {}, getPermissions() { live.reads++; return live; }, requestMicrophone() { live.microphone = live.answer; return live; } };
    env.document.addEventListener = (name, fn) => events.set(name, fn);
    env.context.setInterval = (fn, delay) => { assert.equal(delay, 5000); intervals.set(++timer, fn); return timer; };
    env.context.clearInterval = id => intervals.delete(id);
    env.context.AudioContext = class {
      currentTime = 0; async resume() { live.tones++; }
      createGain() { return { gain: {}, connect() {} }; }
      createOscillator() { return { connect() {}, start() {}, stop() { this.onended(); } }; }
      async close() {}
    };
  });
  const activate = async name => {
    if (name === "visibilitychange") events.get(name)();
    else env.context.dispatchEvent(new env.context.CustomEvent(name));
    await settle(32);
  };
  return { ...env, live, output, intervals, activate,
    row: () => env.document.getElementById("fs-system-audio"),
    async enter() { cardOf(env).querySelector(".fs-primary").click(); await settle(32); },
    async check() { env.document.getElementById("fs-audio-check").click(); await settle(32); },
    async poll() { [...intervals.values()].forEach(fn => fn()); await settle(32); },
  };
}

for (const activation of ["focus", "visibilitychange", "pageshow", "oncue-activated", "poll"]) {
  test(`permission ${activation} refreshes microphone; only native activation rechecks audio`, async () => {
    const env = await permissionCard(); await env.enter(); await env.check();
    assert.equal(env.row().dataset.state, "granted");
    for (const value of ["denied", "granted", undefined, null, 7, "authorized", "granted"]) {
      env.live.microphone = env.live.status = value;
      const reads = env.live.reads, tones = env.live.tones, requests = env.fetchCalls.length;
      if (activation === "poll") await env.poll(); else await env.activate(activation);
      assert.ok(env.live.reads > reads);
      const expected = ["denied", "granted"].includes(value) ? value : "unknown";
      const probes = activation === "oncue-activated" ? 1 : 0;
      assert.equal(env.live.tones, tones + probes);
      assert.deepEqual(env.fetchCalls.slice(requests), probes ? ["/status", "/api/permissions/system-audio/output", "/api/permissions/system-audio/probe"] : []);
      assert.equal(env.row().dataset.state, probes ? expected : "granted");
      assert.equal(env.document.getElementById("fs-microphone").dataset.state, expected);
    }
  });
}

test("audio check and try-again buttons probe; activation before a first check stays silent", async () => {
  const env = await permissionCard(); await env.enter(); await env.activate("oncue-activated");
  assert.equal(env.live.tones, 0); assert.equal(env.fetchCalls.filter(url => url.endsWith("/probe")).length, 0);
  for (const [index, status] of ["denied", "granted"].entries()) {
    env.live.status = status; await env.check();
    assert.equal(env.live.tones, index + 1);
    assert.equal(env.fetchCalls.filter(url => url.endsWith("/probe")).length, index + 1);
    assert.equal(env.row().dataset.state, status);
    assert.equal(env.document.getElementById("fs-audio-check").textContent, "Try again");
  }
});

test("permission polling belongs only to the visible card and stops on departure", async () => {
  const env = await permissionCard(); assert.equal(env.intervals.size, 0);
  await env.enter(); assert.equal(env.intervals.size, 1);
  assert.equal(env.live.tones, 0, "the first audio check remains an explicit action");
  await env.activate("focus"); assert.equal(env.intervals.size, 1);
  env.document.hidden = true; await env.activate("visibilitychange"); assert.equal(env.intervals.size, 0);
  env.document.hidden = false; await env.activate("visibilitychange"); assert.equal(env.intervals.size, 1);
  const queued = [...env.intervals.values()][0];
  skipSound(env).click(); assert.equal(env.intervals.size, 0);
  const reads = env.live.reads; queued(); await env.activate("oncue-activated");
  assert.equal(env.live.reads, reads); assert.equal(env.live.tones, 0);
});

test("permission polling stops on pagehide and restart", async () => {
  const env = await permissionCard(); await env.enter();
  await env.activate("pagehide"); assert.equal(env.intervals.size, 0);
  await env.activate("pageshow"); assert.equal(env.intervals.size, 1);
  env.context.OnCueFirstStart.open(); assert.equal(env.intervals.size, 0);
});

for (const phase of ["idle", "transcribing", "ready", "failed"]) {
  test(`permission checks resume in known non-recording phase ${phase}`, async () => {
    const env = await permissionCard(); env.live.phase = phase; await env.enter(); await env.check();
    assert.equal(env.row().dataset.state, "granted"); assert.equal(env.live.tones, 1);
  });
}

for (const [ok, body] of [[true, undefined], [true, null], [true, "broken"], [true, {}], [true, { phase: null }], [false, { phase: "idle" }]]) {
  test(`unreadable runtime response ${JSON.stringify(body)} never permits a probe`, async () => {
    const env = await permissionCard(); await env.enter(); await env.check();
    env.context.fetch = async () => ({ ok, json: async () => body });
    await env.activate("oncue-activated"); assert.equal(env.row().dataset.state, "unknown"); assert.equal(env.live.tones, 1);
  });
}

for (const phase of ["recording", undefined, null, 7, "unrecognised"]) {
  test(`permission refresh with runtime phase ${phase} starts no tone or capture`, async () => {
    const env = await permissionCard(); await env.enter(); await env.check();
    env.live.phase = phase;
    const probes = env.fetchCalls.filter(url => url.endsWith("/probe")).length;
    await env.poll(); await env.activate("oncue-activated"); await env.check();
    assert.equal(env.live.tones, 1);
    assert.equal(env.fetchCalls.filter(url => url.endsWith("/probe")).length, probes);
    assert.equal(env.row().dataset.state, phase === "recording" ? "checking" : "unknown");
    if (phase === "recording") assert.equal(env.row().textContent, "system_audio_checking");
    env.live.phase = "idle"; await env.poll(); assert.equal(env.live.tones, 1);
    await env.activate("oncue-activated"); assert.equal(env.row().dataset.state, "granted");
  });
}

for (const status of ["deferred", "busy"]) {
  test(`capture admission ${status} replaces a stale green with checking`, async () => {
    const env = await permissionCard(); await env.enter(); await env.check();
    env.live.status = status; await env.activate("oncue-activated");
    assert.equal(env.row().dataset.state, "checking"); assert.equal(env.row().textContent, "system_audio_checking");
    assert.equal(cardOf(env).querySelector(".fs-primary").disabled, true);
    env.live.status = "denied"; await env.poll(); assert.equal(env.row().dataset.state, "checking");
    await env.activate("oncue-activated"); assert.equal(env.row().dataset.state, "denied");
  });
}

test("activation and polling share an in-flight check that cannot start capture after departure", async () => {
  const env = await permissionCard(); await env.enter(); await env.check();
  let release, reads = 0;
  env.context.fetch = async () => { reads++; return new Promise(resolve => { release = resolve; }); };
  await env.activate("oncue-activated"); await env.poll(); await env.activate("oncue-activated"); assert.equal(reads, 1);
  env.context.OnCueFirstStart.open();
  release({ ok: true, json: async () => ({ phase: "idle" }) }); await settle(32);
  assert.equal(env.live.tones, 1); assert.equal(env.intervals.size, 0); assert.equal(reads, 1);
});

const PROBE = "/api/permissions/system-audio/probe";
const probes = (env) => env.fetchCalls.filter((url) => url === PROBE).length;
const nextButton = (env) => env.document.getElementById("fs-permissions-continue");
const skipSound = (env) => cardOf(env).querySelectorAll(".fs-action").find((node) => node.textContent === "sound_test_skip");
const askMicrophone = async (env, answer) => {
  env.live.microphone = "notDetermined"; env.live.answer = answer;
  await env.activate("focus");
  env.document.getElementById("fs-mic-ask").click(); await settle(32);
};

for (const answer of ["granted", "denied", "notDetermined", undefined, null, 7]) {
  test(`microphone answer ${answer}: the audio check follows only a grant, exactly once`, async () => {
    const env = await permissionCard(); await env.enter();
    assert.equal(env.live.tones, 0, "nothing plays before a click");
    await askMicrophone(env, answer); await env.poll();
    assert.equal(env.live.tones, answer === "granted" ? 1 : 0);
    assert.equal(probes(env), answer === "granted" ? 1 : 0);
  });
}

test("a muted Mac gets no tone and no probe, and the poll after unmuting does", async () => {
  const env = await permissionCard(); env.output.muted = true; await env.enter(); await env.check();
  await env.poll();
  assert.equal(env.row().dataset.state, "muted"); assert.equal(env.row().textContent, "system_audio_muted");
  assert.equal(env.live.tones, 0); assert.equal(probes(env), 0); assert.equal(nextButton(env).disabled, true);
  env.output.muted = false; await env.poll(); await env.poll();
  assert.equal(env.row().dataset.state, "granted");
  assert.equal(env.live.tones, 1); assert.equal(probes(env), 1);
});

for (const [microphone, status, muted] of [["granted", "granted", false], ["granted", "unknown", false], ["granted", "denied", false], ["granted", "granted", true], ["denied", "granted", false], ["unknown", "granted", false]]) {
  test(`Continue and Skip with microphone ${microphone}, audio ${status}, muted ${muted}`, async () => {
    const env = await permissionCard(); env.live.microphone = microphone; env.live.status = status; env.output.muted = muted;
    await env.enter(); await env.check();
    assert.equal(nextButton(env).disabled, !(microphone === "granted" && status === "granted" && !muted));
    assert.equal(skipSound(env).disabled, false);
    skipSound(env).click(); await settle(16);
    assert.equal(env.document.getElementById("fs-system-audio"), null);
  });
}

test("a resume() that never answers ends in unknown without a probe", async () => {
  const env = await permissionCard(); let closed = 0;
  env.context.AudioContext = class { resume() { return new Promise(() => {}); } async close() { closed++; } };
  await env.enter(); await env.check();
  assert.equal(env.row().dataset.state, "checking");
  await runTimerWithDelay(env, 2000);
  assert.equal(env.row().dataset.state, "unknown");
  assert.equal(closed, 1); assert.equal(probes(env), 0);
  assert.equal(env.document.getElementById("fs-audio-check").disabled, false);
});

test("activations during a running refresh give one audio check afterwards", async () => {
  const env = await permissionCard(); await env.enter(); await env.check();
  let release;
  env.context.oncueShell.getPermissions = () => new Promise((resolve) => { release = resolve; });
  await env.activate("focus");
  await env.activate("oncue-activated"); await env.activate("oncue-activated");
  assert.equal(probes(env), 1);
  env.context.oncueShell.getPermissions = () => env.live;
  release(env.live); await settle(64);
  assert.equal(probes(env), 2);
});

const DISCARD = `${API}/voice-test/discard`;
const skipButton = (env) => cardOf(env).querySelectorAll(".fs-action").find((node) => node.textContent === "voice_skip");
const discards = (env) => env.fetchCalls.filter((url) => url === DISCARD).length;

for (const moment of ["before recording", "during recording", "while the model downloads", "after a failed transcription"]) {
  test(`Skip test ${moment} deletes the sample and moves on`, async () => {
    let release;
    const env = await boot({
      ...(moment === "while the model downloads" ? { "/model": { state: "downloading", done: 1, total: 4 } } : {}),
      ...(moment === "after a failed transcription" ? { [`${API}/voice-test/transcribe`]: { status: "failed" } } : {}),
    });
    const fetch = env.context.fetch;
    env.context.fetch = async (url, options) => {
      if (moment === "during recording" && String(url).endsWith("/voice-test/record")) {
        await new Promise((resolve) => { release = resolve; });
      }
      return fetch(url, options);
    };
    cardOf(env).querySelector(".fs-check input").checked = true;
    cardOf(env).querySelector(".fs-check input").fire("change");
    cardOf(env).querySelector(".fs-primary").click();
    await settle(16);
    if (moment !== "before recording") await runTimerWithDelay(env, 0);
    const skip = skipButton(env);
    assert.equal(skip.type, "button", "a real button is keyboard reachable");
    skip.click();
    await settle(16);
    assert.equal(discards(env), 1);
    if (release) {
      assert.ok(skipButton(env), "no advance while the recording is still out");
      release();
      await settle(16);
    }
    await runAllTimers(env);
    assert.equal(discards(env), release ? 2 : 1, "a recording that returns late is deleted again");
    assert.equal(env.fetchCalls.filter((url) => url.endsWith("/voice-test/record")).length,
      moment === "before recording" ? 0 : 1, "no recording starts after Skip");
    assert.equal(cardOf(env).querySelector(".fs-text").textContent, "An AI service is optional.");
  });
}

for (const failing of [1, 2]) {
  test(`a failing delete request ${failing} shows the retry card and does not advance`, async () => {
    const env = await boot();
    const fetch = env.context.fetch;
    let release;
    let asked = 0;
    env.context.fetch = async (url, options) => {
      if (String(url).endsWith("/voice-test/record")) await new Promise((resolve) => { release = resolve; });
      if (url === DISCARD && ++asked === failing) return { ok: false, json: async () => ({}) };
      return fetch(url, options);
    };
    await openVoiceCardOnce(env);
    skipButton(env).click();
    await settle(16);
    release();
    await settle(16);
    assert.equal(asked, failing);
    assert.equal(cardOf(env).querySelector(".fs-fix").textContent, "OnCue could not save this step. Try again.");
    cardOf(env).querySelector(".fs-primary").click();
    await settle(16);
    assert.equal(cardOf(env).querySelector(".fs-text").textContent, "An AI service is optional.");
  });
}

test("a download poll changes only the status text and keeps focus", async () => {
  const model = { state: "downloading", done: 1, total: 4 };
  const env = await boot({ "/model": model });
  await openVoiceCardOnce(env);
  const skip = skipButton(env);
  const status = cardOf(env).querySelector(".fs-status");
  skip.focus();
  assert.equal(status.textContent, "voice_getting_model");
  let text = status.textContent;
  let writes = 0;
  Object.defineProperty(status, "textContent", { get: () => text, set: (value) => { text = value; writes += 1; } });
  await runTimerWithDelay(env, 1000);
  assert.equal(writes, 0, "unchanged text is not rewritten, so it is not announced again");
  model.state = "unknown-state";
  await runTimerWithDelay(env, 1000);
  assert.equal(cardOf(env).querySelector(".fs-status"), status);
  assert.equal(skipButton(env), skip);
  assert.equal(env.document.activeElement, skip);
  assert.equal(status.textContent, "Writing down what OnCue heard…");
  assert.equal(status.getAttribute("role"), "status");
  assert.equal(cardOf(env).querySelector(".fs-dots").getAttribute("role"), "img");
});

async function openVoiceCardOnce(env) {
  cardOf(env).querySelector(".fs-check input").checked = true;
  cardOf(env).querySelector(".fs-check input").fire("change");
  cardOf(env).querySelector(".fs-primary").click();
  await settle(16);
  await runTimerWithDelay(env, 0);
}
