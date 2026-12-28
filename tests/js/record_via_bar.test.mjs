import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { createEnvironment, el, settle } from "./dom_stub.mjs";

async function boot(page, shell = true, clock = null, withChoice = true) {
  const routes = { "/model": { state: "ready" }, "/status": { phase: "recording" },
    "/api/sessions": { sessions: [] }, "/api/config": { coach: { on: false } } };
  const env = createEnvironment({ language: "en", routes });
  if (clock) {
    clock.enable({ apis: ["setTimeout"] });
    env.context.setTimeout = setTimeout;
    env.context.clearTimeout = clearTimeout;
  }
  env.context.location = { protocol: "http:", host: "127.0.0.1:9876", hash: "" };
  if (shell) env.context.oncueShell = {};
  const messages = [], sent = [];
  if (shell) env.context.webkit = { messageHandlers: { oncueBarState: {
    postMessage: m => messages.push(JSON.parse(JSON.stringify(m))),
  } } };
  const html = readFileSync(`dashboard/${page}.html`, "utf8");
  for (const [, tag, attrs] of html.matchAll(/<(\w+)\b([^>]*\bid="[^"]+"[^>]*)>/g)) {
    if (tag === "template") continue;
    const node = el(tag);
    for (const [, key, value] of attrs.matchAll(/([\w-]+)="([^"]*)"/g)) node.setAttribute(key, value);
    env.mount(node);
  }
  env.context.Option = function(text, value) { return el("option", { textContent: text, value }); };
  if (withChoice) env.load("dashboard/notetaker/ai-choice.js");
  if (page === "library") {
    env.load("dashboard/notetaker/app-menu.js");
    env.load("dashboard/js/coach-toggle.js");
    env.document.getElementById("model-box").replaceChildren = function(...nodes) {
      this.textContent = nodes.join("");
    };
  }
  vm.runInContext([...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)[1], env.context);
  await settle();
  const socket = env.sockets[0];
  if (socket) socket.send = value => sent.push(JSON.parse(value));
  const state = (phase, extra = {}) => socket.deliver({ type: "state", phase, ...extra });
  const click = () => { let prevented = false;
    env.document.getElementById("rec").fire("click", { preventDefault() { prevented = true; } });
    return prevented;
  };
  return { ...env, routes, messages, sent, socket, state, click, get: id => env.document.getElementById(id) };
}

test("shell Record uses start once, waits for setup and state, and never navigates", async () => {
  const e = await boot("library");
  assert.equal(e.click(), true); assert.deepEqual(e.sent, []);
  e.context.dispatchEvent({ type: "oncue-first-start-complete" });
  assert.equal(e.click(), true); assert.deepEqual(e.sent, []);
  e.state("incomplete");
  assert.equal(e.get("list-error").hidden, true);
  assert.equal(e.click(), true); e.click();
  assert.deepEqual(e.sent, [{ action: "start" }]);
  assert.equal(e.socket.url, "ws://127.0.0.1:9876/ws");
  assert.equal(e.get("live-row").querySelector("a").href, "/record");
});

test("browser keeps both recorder links and opens no recording socket", async () => {
  const e = await boot("library", false);
  assert.equal(e.click(), false);
  assert.equal(e.get("rec").getAttribute("href"), "/record");
  assert.equal(e.get("live-row").children[0].href, "/record");
  assert.equal(e.sockets.length, 0);
});

test("start errors and disconnection stay visible; missing or unknown phase cannot enable Record", async () => {
  const e = await boot("library");
  e.context.dispatchEvent({ type: "oncue-first-start-complete" });
  for (const phase of [undefined, null, {}, "unknown", "recording"]) {
    e.state(phase); e.click(); assert.deepEqual(e.sent, []);
    if (phase !== "recording") assert.equal(e.get("list-error").hidden, false);
  }
  e.state("idle");
  e.socket.onmessage({ data: "{" }); e.click(); assert.deepEqual(e.sent, []);
  assert.equal(e.get("list-error").hidden, false);
  e.state("idle"); e.click();
  e.socket.deliver({ type: "error", reason: "Capture unavailable" });
  assert.equal(e.get("list-error").hidden, false);
  assert.match(e.get("list-error").textContent, /Capture unavailable/);
  e.socket.deliver({ type: "error" });
  assert.equal(e.get("list-error").textContent, e.context.t("recorder.bar_start_failed"));
  e.socket.close(); e.socket.onclose(); e.click();
  assert.equal(e.get("list-error").hidden, false);
  assert.equal(e.sent.length, 1);
  e.timers.timeouts.find(t => t.delay === 2000).fn();
  assert.equal(e.sockets.length, 2);
});

test("after Stop polling replaces the live row with transcribing, then ready", async () => {
  const e = await boot("library");
  e.routes["/status"] = { phase: "transcribing" };
  const session = { id: "20261125-100000", title: "Recording", type: "call", status: "transcribing" };
  e.routes["/api/sessions"].sessions = [session];
  e.tickIntervals(); await settle();
  assert.equal(e.get("live-row").children.length, 0);
  assert.equal(e.get("list").querySelector(".badge").textContent, e.context.t("library.status_transcribing"));
  session.status = "ready";
  e.tickIntervals(); await settle();
  assert.equal(e.get("list").querySelector(".badge"), null);
});

test("bar reports phase transitions once, retains recording until Stop is confirmed, and reports loss", async () => {
  const e = await boot("bar");
  e.state("idle"); e.state("recording"); e.state("recording");
  e.state("recording", { paused: true }); e.state("recording", { paused: true });
  e.context.oncueBar.toggle();
  assert.deepEqual(e.sent, [{ action: "stop" }]);
  assert.deepEqual(e.messages.map(m => m.phase), ["idle", "recording", "paused"]);
  e.socket.close(); e.socket.onclose();
  e.state("recording"); e.state("transcribing"); e.state("ready");
  for (const timer of e.timers.timeouts.filter(t => t.delay === 4000)) timer.fn();
  assert.deepEqual(e.messages.map(m => m.phase), ["idle", "recording", "paused", "lost", "recording", "transcribing", "notice"]);
});

test("bar without the native bridge retains working controls", async () => {
  const e = await boot("bar", false);
  e.state("idle"); e.context.oncueBar.toggle();
  assert.deepEqual(e.sent, [{ action: "start" }]);
  assert.deepEqual(e.messages, []);
});

test("idle start errors show for eight seconds; a new error renews the notice", async t => {
  const e = await boot("bar", true, t.mock.timers);
  e.state("idle");
  e.socket.deliver({ type: "error", reason: "Capture unavailable" });
  assert.deepEqual(e.messages, [{ phase: "idle" }, { phase: "notice" }]);
  assert.equal(e.get("info").textContent, e.context.t("recorder.bar_start_failed"));
  t.mock.timers.tick(7999);
  assert.equal(e.messages.at(-1).phase, "notice");
  e.socket.deliver({ type: "error", reason: "Capture unavailable" });
  t.mock.timers.tick(7999);
  assert.equal(e.messages.length, 2);
  t.mock.timers.tick(1);
  assert.deepEqual(e.messages.at(-1), { phase: "idle" });
  assert.equal(e.get("info").textContent, e.context.t("recorder.bar_ready"));
  e.socket.deliver({ type: "error" });
  assert.equal(e.messages.at(-1).phase, "notice");
  t.mock.timers.tick(8000);
  assert.equal(e.messages.at(-1).phase, "idle");
});

test("failed recording is noticed once until the next recording", async t => {
  const e = await boot("bar", true, t.mock.timers);
  e.state("failed", { reason: "Capture unavailable" });
  assert.deepEqual(e.messages, [{ phase: "notice" }]);
  assert.equal(e.get("info").textContent, e.context.t("recorder.bar_failed"));
  t.mock.timers.tick(7000);
  e.state("failed");
  t.mock.timers.tick(1000);
  assert.deepEqual(e.messages.at(-1), { phase: "failed" });
  e.state("failed");
  assert.equal(e.messages.length, 2);
  e.state("recording"); e.state("failed");
  assert.equal(e.messages.at(-1).phase, "notice");
});

test("auto-stop notice lasts eight seconds across transcribing and ready", async t => {
  const e = await boot("bar", true, t.mock.timers);
  e.state("recording"); e.state("transcribing", { auto_stop_s: 120 });
  assert.equal(e.messages.at(-1).phase, "notice");
  t.mock.timers.tick(1000);
  e.state("ready", { auto_stop_s: 120 });
  t.mock.timers.tick(6999);
  assert.equal(e.get("info").textContent, e.context.t("recorder.auto_stopped", { seconds: 120 }));
  assert.deepEqual(e.messages.map(m => m.phase), ["recording", "notice"]);
  t.mock.timers.tick(1);
  assert.equal(e.messages.at(-1).phase, "notice");
  assert.equal(e.get("info").textContent, e.context.t("recorder.bar_done"));
  t.mock.timers.tick(8000);
  assert.equal(e.messages.at(-1).phase, "ready");
  e.state("ready", { auto_stop_s: 120 });
  assert.equal(e.messages.length, 3);
});

test("auto-stop expires during transcription and is shown again for a new recording", async t => {
  const e = await boot("bar", true, t.mock.timers);
  e.state("recording"); e.state("transcribing", { auto_stop_s: 120 });
  t.mock.timers.tick(8000);
  assert.equal(e.messages.at(-1).phase, "transcribing");
  e.state("ready", { auto_stop_s: 120 });
  assert.equal(e.messages.at(-1).phase, "notice");
  t.mock.timers.tick(8000);
  assert.equal(e.messages.at(-1).phase, "ready");
  e.state("recording"); e.state("ready", { auto_stop_s: 120 });
  assert.equal(e.messages.at(-1).phase, "notice");
});

test("a new recording cancels a notice", async t => {
  const e = await boot("bar", true, t.mock.timers);
  e.state("idle"); e.socket.deliver({ type: "error" });
  t.mock.timers.tick(1000);
  e.state("recording");
  t.mock.timers.tick(8000);
  assert.equal(e.messages.at(-1).phase, "recording");
});

test("after Stop, ready is noticed for eight seconds and then reports ready", async t => {
  const e = await boot("bar", true, t.mock.timers);
  e.state("recording"); e.click(); e.state("transcribing"); e.state("ready");
  assert.deepEqual(e.messages.map(m => m.phase), ["recording", "transcribing", "notice"]);
  t.mock.timers.tick(7999);
  assert.equal(e.messages.at(-1).phase, "notice");
  assert.equal(e.get("info").textContent, e.context.t("recorder.bar_done"));
  t.mock.timers.tick(1);
  assert.deepEqual(e.messages.at(-1), { phase: "ready" });
  e.state("ready");
  assert.equal(e.messages.length, 4);
  e.state("transcribing"); e.state("ready");
  assert.equal(e.messages.at(-1).phase, "notice");
});

test("incomplete is noticed like failed", async t => {
  const e = await boot("bar", true, t.mock.timers);
  e.state("transcribing"); e.state("incomplete");
  assert.equal(e.messages.at(-1).phase, "notice");
  assert.equal(e.get("info").textContent, e.context.t("recorder.bar_failed"));
  t.mock.timers.tick(8000);
  assert.deepEqual(e.messages.at(-1), { phase: "incomplete" });
});

test("shell logo asks for the library and opens no link", async () => {
  const e = await boot("bar");
  let prevented = false;
  e.get("library").fire("click", { preventDefault() { prevented = true; } });
  assert.equal(prevented, true);
  assert.deepEqual(e.messages, [{ action: "showLibrary" }]);
});

test("standalone logo keeps its link", async () => {
  const e = await boot("bar", false);
  let prevented = false;
  e.get("library").fire("click", { preventDefault() { prevented = true; } });
  assert.equal(prevented, false);
  assert.deepEqual(e.messages, []);
});

test("record, pause and mark have translated accessible names once i18n is ready", async () => {
  const e = await boot("bar");
  const labels = () => ["rec", "pause", "mark"].map(id => e.get(id).getAttribute("aria-label"));
  const named = (...keys) => keys.map(key => e.context.t(`recorder.${key}`));
  assert.deepEqual(labels(), named("rec_title", "pause_title", "mark_title"));
  e.state("recording");
  assert.deepEqual(labels(), named("bar_stop_title", "pause_title", "mark_title"));
  e.state("recording", { paused: true });
  assert.deepEqual(labels(), named("bar_stop_title", "resume_title", "mark_title"));
});

test("standalone keeps its existing error and auto-stop text lifetime", async t => {
  const e = await boot("bar", false, t.mock.timers);
  e.state("idle"); e.socket.deliver({ type: "error" });
  t.mock.timers.tick(8000);
  assert.equal(e.get("info").textContent, e.context.t("recorder.bar_start_failed"));
  e.state("failed"); t.mock.timers.tick(8000);
  assert.equal(e.get("info").textContent, e.context.t("recorder.bar_failed"));
  e.state("ready", { auto_stop_s: 120 }); t.mock.timers.tick(4000);
  assert.equal(e.get("info").textContent, e.context.t("recorder.bar_ready"));
  e.state("incomplete");
  assert.equal(e.get("info").textContent, e.context.t("recorder.bar_ready"));
});

test("without window.OnCueAiChoice the library still installs Record and starts without ai_service", async () => {
  const e = await boot("library", true, null, false);
  assert.equal(e.context.OnCueAiChoice, undefined);
  e.context.dispatchEvent({ type: "oncue-first-start-complete" });
  e.state("idle");
  e.click();
  assert.deepEqual(e.sent, [{ action: "start" }]);
});

test("without window.OnCueAiChoice the bar still installs Record and starts without ai_service", async () => {
  const e = await boot("bar", true, null, false);
  assert.equal(e.context.OnCueAiChoice, undefined);
  e.state("idle");
  e.context.oncueBar.toggle();
  assert.deepEqual(e.sent, [{ action: "start" }]);
});

test("bar keeps Record disabled with the recorder's reason until the model is ready", async (t) => {
  const e = await boot("bar", false, t.mock.timers);
  const poll = async (model) => { e.routes["/model"] = model; t.mock.timers.tick(5000); await settle(); };
  const rec = e.get("rec"), info = e.get("info");
  for (const state of ["missing", "downloading", "failed", "unknown", undefined]) {
    await poll({ state, done: 0, total: 0, error: null });
    e.state("transcribing", { waiting_for_model: true });
    assert.equal(rec.disabled, true, String(state));
    assert.equal(rec.title, "recorder.waiting_for_model");
    e.state("idle");
    assert.equal(rec.disabled, true);
    assert.equal(rec.title, info.textContent);
    assert.match(info.textContent, /model/);
    e.state("recording");
    assert.equal(rec.disabled, false, "stop stays possible");
  }
  await poll({ state: "ready" });
  e.state("transcribing", { waiting_for_model: true });
  assert.equal(rec.disabled, false);
});

test("bar lets Record start a new recording while the previous one is transcribing", async () => {
  const e = await boot("bar");
  await settle();
  e.state("transcribing");
  assert.equal(e.get("bar").classList.contains("transcribing"), true);  // hides the choice for the next recording
  assert.equal(e.get("rec").disabled, false);
  e.click();
  assert.equal(e.sent.length, 1);
  assert.equal(e.sent[0].action, "start");
});
