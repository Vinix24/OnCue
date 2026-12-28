/** The coach screen: the library keeps a way back, and the dashboard follows a recording it did not start. */
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const source = (path) => readFileSync(new URL(`../../dashboard/${path}`, import.meta.url), "utf8");

for (const [coach, hidden] of [[{ on: true }, false], [{ armed: true }, false], [{ on: false, armed: false }, true]]) {
  test(`the way back to the coach screen for ${JSON.stringify(coach)}`, async () => {
    const window = { __configPromise: Promise.resolve({ coach }), addEventListener() {} };
    new Function("window", source("js/coach-toggle.js"))(window);
    const link = { hidden: true };
    const button = { hidden: true, addEventListener() {} };
    await window.OnCueCoachToggle.init({ button, link, tr: (k) => k, mode: "toggle" });
    assert.equal(link.hidden, hidden);
  });
}

test("a call_started or start_call opens the call view once and keeps the replayed panels", () => {
  const sockets = {};
  const calls = [];
  const classes = new Set();
  const window = {
    OnCueI18n: { ready: Promise.resolve() },
    t: (k) => k,
    showCallView: () => calls.push("view"),
    startCallSockets: (options) => calls.push(options),
  };
  const document = {
    body: { classList: { add: (...c) => c.forEach((x) => classes.add(x)), remove: (...c) => c.forEach((x) => classes.delete(x)), contains: (c) => classes.has(c) } },
    getElementById: (id) => (id.startsWith("sent-") ? { style: {}, textContent: "" } : null),
    querySelector: () => null,
    querySelectorAll: () => [],
  };
  class WebSocket {
    constructor(url) { this.url = url; }
    addEventListener(name, fn) { if (name === "message") sockets[this.url.split("/ws/")[1]] = fn; }
  }
  new Function("window", "document", "WebSocket", "MutationObserver", source("js/dashboard-shell.js"))(
    window, document, WebSocket, class { observe() {} });
  const send = (type) => sockets.config({ data: JSON.stringify({ type }) });
  send("call_ended");
  assert.deepEqual(calls, []);
  send("call_started");
  send("start_call");
  assert.deepEqual(calls, ["view", { keepPanels: true }]);
});
