import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { createEnvironment, el, settle } from "./dom_stub.mjs";

const HTML = readFileSync("dashboard/library.html", "utf8");
const scripts = [...HTML.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
const FOLDER = "a".repeat(32), SECOND = "b".repeat(32);
async function boot(shell = false) {
  const env = createEnvironment({ language: "en" });
  const rows = [
    { id: "20261207-100000", title: "Project call", folder_id: FOLDER },
    { id: "20261207-110000", title: "Unfiled call", folder_id: null },
  ].map(s => ({ ...s, type: "call", status: "ready", deletable: true, started: s.id, duration_s: 60 }));
  let folders = [{ id: FOLDER, name: "Projects" }];
  const calls = [], handlers = {};
  env.document.addEventListener = (name, fn) => (handlers[name] ||= []).push(fn);
  env.context.location = { protocol: "http:", host: "localhost:9876", hash: "" };
  if (shell) env.context.oncueShell = { platform: "macos" };
  for (const [, tag, attrs] of HTML.matchAll(/<(\w+)\b([^>]*\bid="[^"]+"[^>]*)>/g)) {
    if (tag === "template") continue;
    const node = env.document.createElement(tag);
    node.hidden = /\bhidden\b/.test(attrs);
    for (const [, key, value] of attrs.matchAll(/([\w-]+)="([^"]*)"/g)) node.setAttribute(key, value);
    env.mount(node);
  }
  const dashboardT = env.context.t;
  const catalog = {};
  let section;
  for (const line of readFileSync("config/i18n/en.yaml", "utf8").split("\n")) {
    const head = /^(\w+):\s*$/.exec(line), entry = /^  (\w+): (".*")$/.exec(line);
    if (head) section = head[1];
    if (entry) catalog[`${section}.${entry[1]}`] = JSON.parse(entry[2]);
  }
  env.context.t = (key, params = {}) => catalog[key]
    ? catalog[key].replace(/\{(\w+)\}/g, (m, k) => params[k] ?? m) : dashboardT(key, params);
  env.context.Option = function(text, value) { return el("option", { textContent: text, value }); };
  env.context.fetch = async (url, options = {}) => {
    const method = options.method || "GET", body = options.body && JSON.parse(options.body);
    calls.push({ url, method, body });
    if (env.reply && method !== "GET") return env.reply;
    if (env.failure && method !== "GET") return { ok: false, json: async () => ({ detail: env.failure }) };
    let data;
    if (url === "/api/config") data = { coach: { on: false, armed: false } };
    else if (url === "/model") data = { state: "ready" };
    else if (url === "/status") data = { phase: "recording", elapsed_s: 65 };
    else if (url.startsWith("/api/sessions") && method === "GET") {
      const filter = new URL(url, "http://localhost").searchParams.get("folder_id");
      data = { sessions: rows.filter(s => !filter || s.folder_id === (filter === "none" ? null : filter)) };
    } else if (url === "/api/folders" && method === "GET") {
      data = { folders: folders.map(f => ({ ...f, session_count: rows.filter(s => s.folder_id === f.id).length })) };
    } else if (url === "/api/folders" && method === "POST") {
      data = { id: SECOND, name: body.name, session_count: 0 }; folders.push(data);
    } else if (method === "PATCH") {
      data = folders.find(f => url.endsWith(f.id)); data.name = body.name;
      data.session_count = rows.filter(s => s.folder_id === data.id).length;
    } else if (method === "DELETE") {
      const id = url.split("/").at(-1);
      folders = folders.filter(f => f.id !== id);
      rows.forEach(s => { if (s.folder_id === id) s.folder_id = null; }); data = { ok: true };
    } else if (method === "PUT") {
      const row = rows.find(s => url.includes(s.id)); row.folder_id = body.folder_id;
      data = { id: row.id, folder_id: body.folder_id };
    } else throw Error(`Unexpected request: ${method} ${url}`);
    return { ok: true, json: async () => JSON.parse(JSON.stringify(data)) };
  };
  env.load("dashboard/notetaker/app-menu.js");
  vm.runInContext(scripts[0], env.context);
  env.load("dashboard/js/coach-toggle.js");
  env.load("dashboard/notetaker/ai-choice.js");
  vm.runInContext(scripts[1], env.context);
  await settle();
  return Object.assign(env, { calls, rows, get: id => env.document.getElementById(id),
    key: key => (handlers.keydown || []).forEach(fn => fn({ key, preventDefault() {} })),
  });
}
const button = (root, text) => {
  const found = root.querySelectorAll("button").find(b => b.textContent === text || b.getAttribute("aria-label") === text);
  assert.ok(found, `button: ${text}`); return found;
};
const titles = env => env.get("list").querySelectorAll(".name-btn").map(n => n.textContent);
const submit = async form => { form.fire("submit"); await settle(); };

for (const shell of [false, true]) {
  test(`${shell ? "shell" : "browser"}: folder filters use the API and keep live first`, async () => {
    const env = await boot(shell), live = env.get("live-row").children[0];
    assert.ok(HTML.indexOf('id="live-row"') < HTML.indexOf('id="rec-table"'));
    assert.match(env.get("folder-list").textContent, /Projects.*1/);
    for (const [id, expected] of [[FOLDER, ["Project call"]], ["none", ["Unfiled call"]], ["", ["Unfiled call", "Project call"]]]) {
      env.get("folder-list").querySelectorAll(".folder-filter").find(b => b.dataset.folder === id).click();
      await settle();
      assert.deepEqual(titles(env), expected);
      assert.ok(env.calls.some(c => c.url === "/api/sessions" + (id ? `?folder_id=${id}` : "")));
      assert.equal(env.get("live-row").children[0], live);
      assert.equal(env.get("folder-list").querySelectorAll(".folder-filter").find(b => b.dataset.folder === id).getAttribute("aria-pressed"), "true");
    }
  });
}

const folderMenu = (env, name) => {
  const more = button(env.get("folder-list"), `Actions for folder ${name}`);
  more.fire("click", { stopPropagation() {} });
  return more;
};
const folderAction = (env, name, label) => { folderMenu(env, name); button(env.get("folder-list"), label).click(); };
test("Rename and Delete of a folder sit in a menu that Escape closes and returns focus from", async () => {
  const env = await boot();
  const list = env.get("folder-list");
  assert.equal(list.querySelectorAll(".row-menu").length, 0);
  assert.equal(list.querySelectorAll("button").some(b => ["Rename", "Delete"].includes(b.textContent)), false);
  const more = folderMenu(env, "Projects");
  assert.equal(more.getAttribute("aria-haspopup"), "menu");
  assert.equal(more.getAttribute("aria-expanded"), "true");
  const items = list.querySelectorAll(".row-menu-item");
  assert.deepEqual(items.map(b => b.textContent), ["Rename", "Delete"]);
  assert.equal(env.document.activeElement, items[0]);
  env.key("Escape");
  assert.equal(list.querySelectorAll(".row-menu").length, 0);
  assert.equal(more.getAttribute("aria-expanded"), "false");
  assert.equal(env.document.activeElement, more);
  assert.equal(list.querySelectorAll(".more-btn").length, 1);
});

test("create and rename a folder; polling preserves the active field", async () => {
  const env = await boot();
  env.get("folder-new").click();
  let form = env.get("folder-editor").querySelector("form"), input = form.querySelector("input");
  input.value = "Archive"; input.focus(); env.tickIntervals(); await settle();
  assert.equal(env.document.activeElement, input);
  await submit(form);
  assert.ok(env.calls.some(c => c.method === "POST" && c.body.name === "Archive"));
  folderAction(env, "Archive", "Rename folder Archive");
  form = env.get("folder-editor").querySelector("form"); form.querySelector("input").value = "Next quarter";
  await submit(form);
  assert.ok(env.calls.some(c => c.method === "PATCH" && c.url.endsWith(SECOND) && c.body.name === "Next quarter"));
  assert.match(env.get("folder-list").textContent, /Next quarter/);
});

test("delete requires inline confirmation and moves recordings to unfiled", async () => {
  const env = await boot();
  const open = () => folderAction(env, "Projects", "Delete folder Projects");
  open();
  assert.match(env.get("folder-editor").textContent, /Not in a folder.*not deleted/);
  assert.equal(env.calls.filter(c => c.method === "DELETE").length, 0);
  button(env.get("folder-editor"), "Cancel").click();
  assert.equal(env.calls.filter(c => c.method === "DELETE").length, 0);
  env.get("folder-list").querySelectorAll(".folder-filter").find(b => b.dataset.folder === FOLDER).click(); await settle();
  open(); await submit(env.get("folder-editor").querySelector("form"));
  assert.equal(env.calls.filter(c => c.method === "DELETE").length, 1);
  assert.equal(env.rows.length, 2);
  assert.ok(env.rows.every(s => s.folder_id === null));
  assert.deepEqual(titles(env), ["Unfiled call", "Project call"]);
});

test("move choices include unfiled; Escape cancels and restores row focus", async () => {
  const env = await boot(true);
  async function openMove() {
    const row = env.get("list").children.find(r => r.querySelector(".name-btn").textContent === "Project call");
    row.querySelector(".more-btn").fire("click", { stopPropagation() {} });
    button(row, "Move to folder").click(); await settle();
    return row.querySelector("form");
  }
  let form = await openMove(), select = form.querySelector("select");
  assert.equal(select.getAttribute("aria-label"), "Move Project call to folder");
  assert.deepEqual(select.children.map(o => o.textContent), ["Not in a folder", "Projects"]);
  env.tickIntervals(); await settle(); assert.equal(env.document.activeElement, select);
  env.key("Escape"); await settle();
  assert.equal(env.document.activeElement.className, "more-btn");
  assert.equal(env.calls.filter(c => c.method === "PUT").length, 0);
  form = await openMove(); form.querySelector("select").value = ""; await submit(form);
  assert.equal(env.rows[0].folder_id, null);
  form = await openMove(); form.querySelector("select").value = FOLDER; await submit(form);
  assert.equal(env.rows[0].folder_id, FOLDER);
  assert.deepEqual(env.calls.filter(c => c.method === "PUT").map(c => c.body), [{ folder_id: null }, { folder_id: FOLDER }]);
});

for (const [detail, message] of [
  ["folder name already exists", "A folder with this name already exists."],
  ["folder names must contain 1 to 80 characters", "Use 1 to 80 characters."],
  ["folder names cannot contain separators or control characters", "Folder names cannot contain /, \\ or control characters."],
]) test(`API validation appears beside the name field: ${detail}`, async () => {
  const env = await boot(); env.failure = detail; env.get("folder-new").click();
  const form = env.get("folder-editor").querySelector("form"), input = form.querySelector("input");
  input.value = "Invalid"; await submit(form);
  assert.equal(form.querySelector(".folder-error").textContent, message);
  assert.equal(input.getAttribute("aria-invalid"), "true");
  assert.equal(input.getAttribute("aria-describedby"), form.querySelector(".folder-error").id);
  assert.equal(env.get("folder-editor").querySelector("input"), input);
});

test("all shipped catalogs contain the folder strings", () => {
  const keys = ["folders", "folder_all", "folder_none", "folder_create", "folder_name", "folder_rename_label", "folder_actions_label", "folder_delete_label", "folder_delete", "folder_delete_confirm", "folder_move", "folder_move_label", "folder_duplicate", "folder_length", "folder_characters", "folder_failed", "folder_empty"];
  for (const lang of ["en", "nl", "de", "es", "fr"]) {
    const catalog = JSON.parse(readFileSync(`dashboard/i18n/${lang}.json`, "utf8")).library;
    for (const key of keys) assert.equal(typeof catalog[key], "string", `${lang}: ${key}`);
  }
});

test("an older folder-filter reply cannot replace a newer selection", async () => {
  const env = await boot(), fetch = env.context.fetch;
  let release;
  env.context.fetch = async (url, options) => {
    if (url.endsWith(`folder_id=${FOLDER}`)) await new Promise(resolve => { release = resolve; });
    return fetch(url, options);
  };
  const choose = id => env.get("folder-list").querySelectorAll(".folder-filter").find(b => b.dataset.folder === id).click();
  choose(FOLDER); await settle(); choose("none"); await settle(); release(); await settle();
  assert.deepEqual(titles(env), ["Unfiled call"]);
});

test("failed folder reads keep an error visible and do not offer stale move choices", async () => {
  const env = await boot(), fetch = env.context.fetch;
  env.context.fetch = (url, options) => url === "/api/folders"
    ? Promise.resolve({ ok: false, json: async () => ({ detail: "recording folder storage unavailable" }) }) : fetch(url, options);
  env.get("list").querySelector(".more-btn").fire("click", { stopPropagation() {} });
  button(env.get("list"), "Move to folder").click(); await settle();
  assert.equal(env.get("folder-list-error").hidden, false);
  assert.equal(env.get("list").querySelector("select"), null);
});

test("UUID recordings also offer move, and moving out of a selected folder refreshes it", async () => {
  const env = await boot();
  env.rows[0].id = "3f2b8c1e-9a44-4d1b-8e0a-5c6d7e8f9a0b";
  env.get("folder-list").querySelectorAll(".folder-filter").find(b => b.dataset.folder === FOLDER).click(); await settle();
  env.get("list").querySelector(".more-btn").fire("click", { stopPropagation() {} });
  button(env.get("list"), "Move to folder").click(); await settle();
  const form = env.get("list").querySelector("form"); form.querySelector("select").value = "";
  await submit(form);
  assert.deepEqual(titles(env), []);
  assert.match(env.get("folder-list").textContent, /Projects0/);
  assert.equal(env.document.activeElement, env.get("folder-new"));
});

for (const value of [undefined, null, "true", "unknown", false]) {
  test(`HTTP success evidence ${String(value)} never closes the create editor`, async () => {
    const env = await boot();
    env.reply = { ok: value, json: async () => ({ id: SECOND, name: "Archive", session_count: 0 }) };
    env.get("folder-new").click(); const form = env.get("folder-editor").querySelector("form");
    form.querySelector("input").value = "Archive"; await submit(form);
    assert.ok(form.querySelector(".folder-error").textContent);
    assert.equal(form.isConnected, true);
  });
  test(`delete acknowledgement ${String(value)} never clears the confirmation`, async () => {
    const env = await boot(); env.reply = { ok: true, json: async () => ({ ok: value }) };
    folderAction(env, "Projects", "Delete folder Projects");
    const form = env.get("folder-editor").querySelector("form"); await submit(form);
    assert.ok(form.querySelector(".folder-error").textContent);
    assert.equal(form.isConnected, true);
    assert.equal(env.rows[0].folder_id, FOLDER);
  });
}

for (const data of [undefined, null, {}, { id: "unknown", name: "Unknown", session_count: "1", folder_id: "unknown" }]) {
  for (const action of ["create", "rename", "move"]) test(`${action}: invalid response ${JSON.stringify(data)} keeps the editor open`, async () => {
    const env = await boot();
    if (action === "move") {
      env.get("list").querySelector(".more-btn").fire("click", { stopPropagation() {} });
      button(env.get("list"), "Move to folder").click(); await settle();
    } else if (action === "create") env.get("folder-new").click();
    else folderAction(env, "Projects", "Rename folder Projects");
    env.reply = { ok: true, json: async () => data };
    const form = env.document.querySelector(".folder-form");
    await submit(form);
    assert.ok(form.querySelector(".folder-error").textContent);
    assert.equal(form.isConnected, true);
  });
}

test("switching editors and sorting cancel a move without losing keyboard controls", async () => {
  const env = await boot();
  const openMove = async () => {
    env.get("list").querySelector(".more-btn").fire("click", { stopPropagation() {} });
    button(env.get("list"), "Move to folder").click(); await settle();
  };
  await openMove(); env.get("folder-new").click();
  assert.equal(env.get("list").querySelector("select"), null);
  assert.equal(env.get("folder-editor").querySelector("input"), env.document.activeElement);
  env.key("Escape"); await openMove(); env.get("sort-date").click();
  assert.equal(env.get("list").querySelector("select"), null);
  assert.equal(env.get("list").querySelectorAll(".name-btn").length, 2);
});

test("polling during a slow folder read cannot cancel opening the move selector", async () => {
  const env = await boot(), fetch = env.context.fetch;
  let release, hold = true;
  env.context.fetch = async (url, options) => {
    if (url === "/api/folders" && hold) {
      hold = false; await new Promise(resolve => { release = resolve; });
    }
    return fetch(url, options);
  };
  env.get("list").querySelector(".more-btn").fire("click", { stopPropagation() {} });
  button(env.get("list"), "Move to folder").click(); await settle();
  env.tickIntervals(); await settle(); release(); await settle();
  const select = env.get("list").querySelector("select");
  assert.ok(select);
  assert.equal(env.document.activeElement, select);
});
