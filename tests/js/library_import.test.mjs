import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { createEnvironment, el, settle } from "./dom_stub.mjs";

const HTML = readFileSync("dashboard/library.html", "utf8");
const scripts = [...HTML.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
const json = (data, status = 200) => ({ ok: status < 400, status, headers: { get: () => null }, json: async () => data });

async function boot() {
  const env = createEnvironment({ language: "en" });
  const calls = [], state = { reply: () => json({ session_id: "s1" }, 201), gate: null };
  env.context.location = { protocol: "http:", host: "localhost:9876", hash: "" };
  for (const [, tag, attrs] of HTML.matchAll(/<(\w+)\b([^>]*\bid="[^"]+"[^>]*)>/g)) {
    if (tag === "template") continue;
    const node = env.document.createElement(tag);
    node.hidden = /\bhidden\b/.test(attrs);
    for (const [, key, value] of attrs.matchAll(/([\w-]+)="([^"]*)"/g)) node.setAttribute(key, value);
    env.mount(node);
  }
  const catalog = {};
  let section;
  for (const line of readFileSync("config/i18n/en.yaml", "utf8").split("\n")) {
    const head = /^(\w+):\s*$/.exec(line), entry = /^  (\w+): (".*")$/.exec(line);
    if (head) section = head[1];
    if (entry) catalog[`${section}.${entry[1]}`] = JSON.parse(entry[2]);
  }
  const dashboardT = env.context.t;
  env.context.t = (key, params = {}) => key in catalog
    ? catalog[key].replace(/\{(\w+)\}/g, (_m, k) => params[k] ?? "") : dashboardT(key, params);
  env.context.Option = function(text, value) { return el("option", { textContent: text, value }); };
  env.context.fetch = async (url, options = {}) => {
    if (url === "/api/config") return json({ coach: { on: false, armed: false } });
    if (url === "/model") return json({ state: "ready" });
    if (url === "/status") return json({ phase: "idle" });
    if (url === "/api/folders") return json({ folders: [] });
    if (url === "/api/sessions") { calls.push({ url: "list" }); return json({ sessions: [] }); }
    if (url.startsWith("/api/library/import")) {
      calls.push({ url, type: options.headers["Content-Type"], body: options.body });
      if (state.gate) await state.gate;
      return state.reply();
    }
    throw Error("Unexpected request: " + url);
  };
  env.load("dashboard/notetaker/app-menu.js");
  vm.runInContext(scripts[0], env.context);
  env.load("dashboard/js/coach-toggle.js");
  vm.runInContext(scripts[1], env.context);
  await settle();
  const get = id => env.document.getElementById(id);
  const pick = async file => { get("import-file").files = [file]; get("import-file").fire("change"); await settle(); };
  const imports = () => calls.filter(c => c.url !== "list");
  return { env, calls, state, get, pick, imports, status: () => get("import-status") };
}
const file = (name, type = "") => ({ name, type });

test("each accepted extension, in either case, goes to its route with its name and content type", async () => {
  const cases = [
    ["a b.wav", "audio/wav", "/api/library/import", "audio/wav"],
    ["A.WAV", "", "/api/library/import", "application/octet-stream"],
    ["a.mp3", "audio/mpeg", "/api/library/import", "audio/mpeg"],
    ["A.MP3", "audio/x-other", "/api/library/import", "application/octet-stream"],
    ["a.m4a", "audio/x-m4a", "/api/library/import", "audio/x-m4a"],
    ["A.M4A", "", "/api/library/import", "application/octet-stream"],
    ["a.json", "application/json", "/api/library/import/transcript", "application/json"],
    ["A.JSON", "", "/api/library/import/transcript", "application/octet-stream"],
    ["a.md", "text/markdown", "/api/library/import/transcript", "text/markdown"],
    ["A.MD", "text/plain", "/api/library/import/transcript", "application/octet-stream"],
  ];
  for (const [name, type, route, sent] of cases) {
    const t = await boot(), f = file(name, type);
    await t.pick(f);
    const [call] = t.imports();
    assert.equal(call.url, route + "?name=" + encodeURIComponent(name), name);
    assert.equal(call.type, sent, name);
    assert.equal(call.body, f);
  }
});

test("an unknown extension sends nothing and lists the accepted types", async () => {
  for (const name of ["a.zip", "a", "wav", "a.txt.exe"]) {
    const t = await boot();
    await t.pick(file(name));
    assert.equal(t.imports().length, 0, name);
    assert.equal(t.status().hidden, false);
    assert.match(t.status().textContent, /\.wav, \.mp3, \.m4a, \.json, \.md/);
    assert.equal(t.get("import-btn").disabled, false);
  }
});

test("the button is disabled during an upload, a second pick sends nothing, and 201 refreshes the list", async () => {
  const t = await boot();
  let release;
  t.state.gate = new Promise(r => { release = r; });
  const before = t.calls.filter(c => c.url === "list").length;
  await t.pick(file("a.wav"));
  assert.equal(t.get("import-btn").disabled, true);
  assert.equal(t.status().getAttribute("role"), "status");
  assert.match(t.status().textContent, /a\.wav/);
  await t.pick(file("b.mp3"));
  assert.equal(t.imports().length, 1);
  release();
  await settle();
  assert.equal(t.get("import-btn").disabled, false);
  assert.equal(t.status().hidden, true);
  assert.ok(t.calls.filter(c => c.url === "list").length > before);
});

const OUTCOMES = [
  [413, {}, "import_too_large"], [415, {}, "import_unsupported"], [415, { detail: "needs_mac" }, "import_unsupported"],
  [415, { detail: "undecodable" }, "import_unsupported"], [504, { detail: "conversion_timeout" }, "import_timeout"],
  [503, {}, "import_no_transcription"], [400, { detail: "no_segments" }, "import_no_text"],
  [400, { detail: "unknown_format" }, "import_bad_transcript"], [400, { detail: "invalid_json" }, "import_bad_transcript"],
  [400, { detail: "times_backwards" }, "import_bad_transcript"], [400, { detail: "missing or unsafe file name" }, "import_bad_transcript"],
  [500, { detail: "boom" }, "import_failed"], [404, {}, "import_failed"],
];
for (const [status, body, key] of OUTCOMES) {
  test(`${status} ${JSON.stringify(body)} shows ${key} and re-enables the button`, async () => {
    const t = await boot();
    t.state.reply = () => json(body, status);
    await t.pick(file("a.json"));
    const text = t.status().textContent;
    assert.equal(t.status().hidden, false);
    assert.notEqual(text, "");
    assert.ok(!text.includes(String(body.detail ?? "\u0000")), "raw server text is not shown");
    const keys = Object.fromEntries(OUTCOMES.map(o => [o[2], t.env.context.t("library." + o[2])]));
    assert.equal(text, keys[key]);
    assert.equal(t.get("import-btn").disabled, false);
  });
}

test("a network error, a 201 without a session id and server markup stay a literal generic failure", async () => {
  const t = await boot();
  t.state.reply = () => { throw Error("<b>down</b>"); };
  await t.pick(file("a.wav"));
  assert.equal(t.status().textContent, t.env.context.t("library.import_failed"));
  assert.equal(t.get("import-btn").disabled, false);
  t.state.reply = () => json({}, 201);
  await t.pick(file("a.wav"));
  assert.equal(t.status().textContent, t.env.context.t("library.import_failed"));
  t.state.reply = () => json({ detail: "<img src=x onerror=alert(1)>" }, 400);
  await t.pick(file("a.md"));
  assert.equal(t.status().textContent, t.env.context.t("library.import_bad_transcript"));
  assert.equal(t.status().children.length, 0);
});
