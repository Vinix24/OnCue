import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { readFileSync } from "node:fs";
import { createEnvironment, Element, settle } from "./dom_stub.mjs";
const html = readFileSync(new URL("../../dashboard/silence.html", import.meta.url), "utf8");
function load() {
  const env = createEnvironment(), messages = [], posts = [];
  for (const [, tag, id] of html.matchAll(/<(\w+)[^>]* id="([^"]+)"/g)) {
    env.mount(Object.assign(new Element(tag), { id, focus() { this.focused = true; } }));
  }
  env.context.t = key => key; // Exercise the English fallback when the catalog cannot load.
  env.context.webkit = { messageHandlers: { oncueShell: { postMessage: msg => messages.push(msg) } } };
  env.context.fetch = async (url, options) => { posts.push([url, JSON.parse(options.body)]); return { ok: true, json: async () => ({ ok: true }) }; };
  vm.runInContext([...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)[1], env.context);
  const node = id => env.document.getElementById(id);
  const prompt = { state: "pending", asked_at: env.context.Date.now() / 1000, deadline: env.context.Date.now() / 1000 + 120 };
  const state = (silence_prompt = prompt, phase = "recording") => env.sockets.at(-1).deliver({ type: "state", phase, silence_prompt });
  return { ...env, node, messages, posts, prompt, state };
}
test("pending shows the accessible question; resolved hides it", () => {
  const e = load();
  assert.equal(e.node("question").hidden, true);
  e.state(); assert.deepEqual([e.node("question").hidden, e.node("keep").focused], [false, true]);
  assert.deepEqual([e.messages.at(-1).pending.state, e.messages.at(-1).type], ["pending", "silenceState"]);
  assert.equal(e.node("text").textContent, "The recording is still running. Keep recording?");
  assert.equal(e.node("consequence").textContent, "No answer? The recording stops when the timer reaches 0.");
  assert.match(html, /role="alertdialog" aria-labelledby="text" aria-describedby="consequence countdown error"/);
  e.state({ ...e.prompt, state: "resolved" });
  assert.deepEqual([e.node("question").hidden, e.messages.at(-1).pending], [true, null]);
});
test("stopped, ready and invalid state cannot leave a pending question visible", () => {
  const e = load();
  for (const phase of ["stopped", "ready", undefined, null, 42, "unknown"]) {
    e.state(); e.sockets[0].deliver({ type: "state", phase, silence_prompt: e.prompt });
    assert.equal(e.node("question").hidden, true);
  }
  for (const prompt of [undefined, null, {}, ...[null, 42, "unknown"].map(state => ({ ...e.prompt, state })),
    ...[undefined, null, "bad"].map(deadline => ({ ...e.prompt, deadline }))]) {
    e.state(); e.sockets[0].deliver({ type: "state", phase: "recording", silence_prompt: prompt });
    assert.equal(e.node("question").hidden, true);
  }
  e.state(); e.sockets[0].deliver({ type: "stopped" }); assert.equal(e.node("question").hidden, true);
  e.state(); e.sockets[0].onmessage({ data: "{" }); assert.equal(e.node("question").hidden, true);
});
test("connection loss hides; reconnect waits for the server's current pending or resolved state", () => {
  const e = load();
  for (const prompt of [e.prompt, { ...e.prompt, state: "resolved" }]) {
    e.state(); e.sockets.at(-1).onerror(); assert.equal(e.node("question").hidden, true);
    e.sockets.at(-1).onclose(); e.timers.timeouts.at(-1).fn();
    assert.equal(e.node("question").hidden, true);
    e.state(prompt); assert.equal(e.node("question").hidden, prompt.state !== "pending");
  }
  assert.equal(e.posts.length, 0);
});
for (const answer of ["keep", "stop"]) test(`${answer} posts the existing contract and waits for server resolution`, async () => {
  const e = load(); e.state(); e.node(answer).click(); await settle();
  assert.deepEqual(e.posts, [["/api/recording/silence-answer", { answer }]]);
  assert.equal(e.node("question").hidden, false);
  e.state(null); assert.equal(e.node("question").hidden, true);
});
for (const failure of ["http", "network", "json", "body-null", undefined, null, false, "unknown"]) test(`failed answer (${failure}) shows error then hides without success`, async () => {
  const e = load(); e.state();
  e.context.fetch = async () => {
    if (failure === "network") throw new Error("offline");
    return { ok: failure !== "http", json: async () => { if (failure === "json") throw new Error("bad JSON"); return failure === "body-null" ? null : { ok: failure === "http" ? true : failure }; } };
  };
  e.node("keep").click(); await settle();
  assert.equal(e.node("error").textContent, "The answer did not reach OnCue.");
  assert.deepEqual([e.node("question").hidden, e.node("keep").disabled], [false, true]);
  e.timers.timeouts.at(-1).fn(); e.state();
  assert.deepEqual([e.node("question").hidden, e.messages.at(-1).pending], [true, null]);
  e.state(null, "ready"); e.state(); assert.equal(e.node("question").hidden, false);
});
test("a late failed answer cannot affect the reconnected question", async () => {
  const e = load(); let reject;
  e.context.fetch = () => new Promise((resolve, fail) => { reject = fail; });
  e.state(); e.node("keep").click(); e.sockets[0].onclose(); e.timers.timeouts.at(-1).fn(); e.state();
  reject(new Error("old connection")); await settle();
  assert.equal(e.node("error").textContent, ""); assert.equal(e.node("question").hidden, false);
});
test("countdown uses the absolute deadline, never goes negative and never sends a stop", () => {
  const e = load(); delete e.context.webkit; e.state();
  assert.equal(e.node("countdown").textContent, "2:00");
  e.advanceClock(119500); e.tickIntervals(); assert.equal(e.node("countdown").textContent, "0:00");
  e.advanceClock(60000); e.state(); e.tickIntervals();
  assert.equal(e.node("countdown").textContent, "0:00");
  assert.deepEqual([e.node("keep").disabled, e.posts.length], [true, 0]);
});
test("the prospect-quiet reason shows its own text with the minutes, keeping the consequence line", () => {
  const e = load();
  e.state({ ...e.prompt, reason: "prospect_quiet", minutes: 3 });
  assert.equal(e.node("text").textContent, "The other side has been quiet for 3 minutes. Is the call over?");
  assert.equal(e.node("consequence").textContent, "No answer? The recording stops when the timer reaches 0.");
  e.state({ ...e.prompt, reason: "silence" });
  assert.equal(e.node("text").textContent, "The recording is still running. Keep recording?");
});
