import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { REPO_ROOT, createEnvironment, el, settle } from "./dom_stub.mjs";

const HTML = readFileSync(join(REPO_ROOT, "dashboard/consent.html"), "utf8");
const PROMPT = { prompt_id: "p1", process: "Call", offered_layers: ["notes"] };
function boot(status = 200) {
  const env = createEnvironment({ language: "en" });
  const messages = [], posts = [], errors = [];
  for (const [, tag, attrs] of HTML.matchAll(/<(\w+)\s+([^>]*\bid="[^"]+"[^>]*)>/g)) {
    const node = el(tag);
    for (const [, key, value] of attrs.matchAll(/([\w-]+)="([^"]*)"/g)) {
      if (key === "class") node.className = value;
      else node.setAttribute(key, value);
    }
    env.mount(node);
  }
  env.context.webkit = { messageHandlers: { oncueShell: { postMessage: (m) => messages.push(JSON.parse(JSON.stringify(m))) } } };
  env.context.console = { ...console, error: (...args) => errors.push(args) };
  env.context.fetch = async (url, init) => {
    if (url === "/api/v1/auth/session-token") return { ok: true, json: async () => ({ token: "consent-test-token" }) };
    posts.push({ url, body: JSON.parse(init.body), headers: { ...init.headers } });
    return { ok: status === 200, status, json: async () => ({ status: "ok" }) };
  };
  for (const [, src] of HTML.matchAll(/<script src="(js\/(?:copilot-auth|autostart-consent)\.js)"/g)) env.load(`dashboard/${src}`);
  const socket = env.sockets.find((s) => s.url.endsWith("/ws/system"));
  const get = (id) => env.document.getElementById(`autostart-${id}`);
  return { env, socket, get, messages, posts, errors, show: () => socket.deliver({ type: "consent_snapshot", pending: PROMPT }) };
}

test("the page uses the shared scripts and native buttons in Yes/No tab order", () => {
  assert.doesNotMatch(HTML, /<base\b/);
  assert.match(HTML, /js\/i18n\.js[\s\S]*js\/copilot-auth\.js[\s\S]*js\/autostart-consent\.js/);
  const { get } = boot();
  assert.equal(get("consent-prompt").getAttribute("role"), "alertdialog");
  const buttons = [...HTML.matchAll(/<button id="([^"]+)" type="button" tabindex="0"/g)].map((m) => m[1]);
  assert.deepEqual(buttons, ["autostart-confirm-btn", "autostart-assist-btn", "autostart-decline-btn"]); // Native buttons handle Enter.
});

test("a prompt shows and posts its id and offered layers to the bridge", () => {
  const { show, get, messages, socket } = boot();
  show();
  assert.equal(get("consent-prompt").classList.contains("hidden"), false);
  assert.deepEqual(messages.at(-1), { type: "consentState", pending: PROMPT });
  assert.equal(get("assist-btn").classList.contains("hidden"), true);
  socket.deliver({ type: "autostart_consent_required", ...PROMPT, offered_layers: ["notes", "notes_plus_assist"] });
  assert.equal(get("assist-btn").classList.contains("hidden"), false);
});

for (const outcome of ["confirmed", "declined", "expired"]) {
  test(`${outcome} hides only the matching prompt and posts null`, () => {
    const { show, socket, messages, get } = boot();
    show();
    socket.deliver({ type: "consent_resolved", prompt_id: "p2", outcome });
    assert.equal(messages.length, 1);
    socket.deliver({ type: "consent_resolved", prompt_id: "p1", outcome });
    assert.equal(get("consent-prompt").classList.contains("hidden"), true);
    assert.deepEqual(messages.at(-1), { type: "consentState", pending: null });
  });
}

test("null snapshot hides; malformed JSON and unknown messages do not alter the prompt", () => {
  const { show, socket, messages, errors } = boot();
  show();
  socket.listeners.get("message").forEach((fn) => fn({ data: "{" }));
  for (const value of [null, {}, { type: "unknown" }]) socket.deliver(value);
  assert.equal(errors.length, 1);
  assert.equal(messages.length, 1);
  socket.deliver({ type: "consent_snapshot", pending: null });
  assert.deepEqual(messages.at(-1), { type: "consentState", pending: null });
});

for (const [button, endpoint, status] of [["confirm", "confirm", 200], ["decline", "decline", 200], ["confirm", "confirm", 409]]) {
  test(`${button} HTTP ${status} keeps the answer contract and hides after the outcome`, async () => {
    const { env, show, get, posts, messages } = boot(status);
    show();
    get(`${button}-btn`).click();
    await settle(16);
    assert.deepEqual(posts, [{ url: `/api/autostart/${endpoint}`, body: { prompt_id: "p1", ...(button === "confirm" ? { layer: "notes" } : {}) },
      headers: { "Content-Type": "application/json", "X-Sales-Copilot-Token": "consent-test-token" } }]);
    env.timers.timeouts.find((timer) => timer.delay === 4000).fn();
    assert.deepEqual(messages.at(-1), { type: "consentState", pending: null });
    assert.equal(get("consent-prompt").classList.contains("hidden"), true);
  });
}
