// One button per offered layer plus No; the assistant starts only on its own click (plan rule B11).

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";

import { REPO_ROOT, createEnvironment, el, settle } from "./dom_stub.mjs";

const HTML = readFileSync(join(REPO_ROOT, "dashboard/consent.html"), "utf8");
const AUTOSTART = JSON.parse(readFileSync(join(REPO_ROOT, "dashboard/i18n/en.json"), "utf8")).autostart;
const STRINGS = Object.fromEntries(Object.entries(AUTOSTART).map(([key, value]) => [`autostart.${key}`, value]));

function boot() {
  const env = createEnvironment({ language: "en" });
  const posts = [];
  for (const [, tag, attrs] of HTML.matchAll(/<(\w+)\s+([^>]*\bid="[^"]+"[^>]*)>/g)) {
    const node = el(tag);
    for (const [, key, value] of attrs.matchAll(/([\w-]+)="([^"]*)"/g)) {
      if (key === "class") node.className = value;
      else node.setAttribute(key, value);
    }
    env.mount(node);
  }
  const t = (key) => STRINGS[key] || key;
  env.context.t = t;
  env.context.OnCueI18n = { t, ready: Promise.resolve(), DEFAULT_LANGUAGE: "en" };
  env.context.fetch = async (url, init) => {
    if (url === "/api/v1/auth/session-token") return { ok: true, json: async () => ({ token: "layers-test-token" }) };
    posts.push({ url, body: JSON.parse(init.body) });
    return { ok: true, status: 200, json: async () => ({ status: "ok" }) };
  };
  env.load("dashboard/js/autostart-consent.js");
  const socket = env.sockets.find((s) => s.url.endsWith("/ws/system"));
  const get = (id) => env.document.getElementById(`autostart-${id}`);
  const offer = (offered) => socket.deliver({ type: "autostart_consent_required", prompt_id: "p1", process: "Call", offered_layers: offered });
  return { get, offer, posts };
}

const visible = (get) => ["confirm-btn", "assist-btn", "decline-btn"].filter((id) => !get(id).classList.contains("hidden")).map((id) => (id === "decline-btn" ? "No" : get(id).textContent)); // the markup parser keeps no inner text

test("without the assistant offered only the notes button and No are shown", () => {
  const { get, offer } = boot();
  offer(["notes"]);
  assert.deepEqual(visible(get), ["Only take notes", "No"]);
});

test("with the assistant offered both layer buttons and No are shown", () => {
  const { get, offer } = boot();
  offer(["notes", "notes_plus_assist"]);
  assert.deepEqual(visible(get), ["Only take notes", "Notes + sales help", "No"]);
});

test("the plain confirm posts notes even when the assistant is offered", async () => {
  const { get, offer, posts } = boot();
  offer(["notes", "notes_plus_assist"]);
  get("confirm-btn").click();
  await settle(16);
  assert.deepEqual(posts, [{ url: "/api/autostart/confirm", body: { prompt_id: "p1", layer: "notes" } }]);
});

test("the assistant button posts notes_plus_assist and locks every button", async () => {
  const { get, offer, posts } = boot();
  offer(["notes", "notes_plus_assist"]);
  get("assist-btn").click();
  get("confirm-btn").click();
  await settle(16);
  assert.deepEqual(posts, [{ url: "/api/autostart/confirm", body: { prompt_id: "p1", layer: "notes_plus_assist" } }]);
  assert.deepEqual(["confirm-btn", "assist-btn", "decline-btn"].map((id) => get(id).disabled), [true, true, true]);
});
