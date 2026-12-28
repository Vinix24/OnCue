import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { createEnvironment, el, settle } from "./dom_stub.mjs";

const HTML = readFileSync("dashboard/library.html", "utf8");
const scripts = [...HTML.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
const FORMS = ["short", "full", "actions"].map(id => ({ id, label_key: "summary_form_" + id }));
const ROW = id => ({ id, title: "Call " + id, type: "call", status: "ready", deletable: true, started: id, duration_s: 60 });
const FULL = { schema_version: 1, form: "full", fields: {
  action_items: ["Send the offer", ""], overview: "Went <b>well</b>", open_questions: [], decisions: ["Go"], topics: [], extra: "x",
} };
const json = (data, status = 200, headers = {}) => ({ ok: status < 400, status, headers: { get: k => headers[k] ?? null }, json: async () => data });

async function boot({ summaries = {}, shell = false } = {}) {
  const env = createEnvironment({ language: "en" });
  const calls = [], state = { stored: { full: FULL }, jobs: {}, post: () => json({ status: "running" }, 202), summaries };
  env.context.location = { protocol: "http:", host: "localhost:9876", hash: "" };
  if (shell) env.context.oncueShell = { platform: "macos" };
  for (const [, tag, attrs] of HTML.matchAll(/<(\w+)\b([^>]*\bid="[^"]+"[^>]*)>/g)) {
    if (tag === "template") continue;
    const node = env.document.createElement(tag);
    node.hidden = /\bhidden\b/.test(attrs);
    for (const [, key, value] of attrs.matchAll(/([\w-]+)="([^"]*)"/g)) node.setAttribute(key, value);
    env.mount(node);
  }
  const dashboardT = env.context.t, catalog = {};
  let section;
  for (const line of readFileSync("config/i18n/en.yaml", "utf8").split("\n")) {
    const head = /^(\w+):\s*$/.exec(line), entry = /^  (\w+): (".*")$/.exec(line);
    if (head) section = head[1];
    if (entry) catalog[`${section}.${entry[1]}`] = JSON.parse(entry[2]);
  }
  env.context.t = (key, params = {}) => catalog[key] ?? dashboardT(key, params);
  env.context.Option = function(text, value) { return el("option", { textContent: text, value }); };
  env.context.fetch = async (url, options = {}) => {
    const method = options.method || "GET";
    calls.push({ url, method });
    if (url === "/api/config") return json({ coach: { on: false, armed: false } });
    if (url === "/model") return json({ state: "ready" });
    if (url === "/status") return json({ phase: "idle" });
    if (url === "/api/folders") return json({ folders: [] });
    if (url === "/api/summary-forms") return json({ forms: FORMS });
    if (url === "/api/sessions") return state.list ? state.list() : json({ sessions: [ROW("a")] });
    const m = /^\/api\/sessions\/(\w+)(?:\/summaries(?:\/(\w+))?)?$/.exec(url);
    if (!m) throw Error(`Unexpected request: ${method} ${url}`);
    if (!url.includes("/summaries")) return json({ id: m[1], title: "Call " + m[1], transcript: state.transcripts?.[m[1]] ?? "Me: hello", summary: state.reports?.[m[1]] ?? null, audio_removed: !!state.removed?.[m[1]] });
    if (method === "POST") return state.post(m[2]);
    if (m[2]) return state.stored[m[2]] ? json(state.stored[m[2]]) : json({ reason: "summary_not_found" }, 404);
    return json({ summaries: FORMS.map(f => ({ id: f.id, exists: !!state.stored[f.id], job: state.jobs[f.id] ?? null })) });
  };
  env.load("dashboard/notetaker/app-menu.js");
  vm.runInContext(scripts[0], env.context);
  env.load("dashboard/js/coach-toggle.js");
  env.load("dashboard/notetaker/ai-choice.js");
  vm.runInContext(scripts[1], env.context);
  await settle();
  return Object.assign(env, { calls, state, get: id => env.document.getElementById(id),
    open: async id => { vm.runInContext(`openSession(${JSON.stringify(id)})`, env.context); await settle(); },
    runTimers: async delay => { env.timers.timeouts.filter(t => t.delay === delay).forEach(t => t.fn()); await settle(); },
  });
}
const labels = env => env.get("d-chooser").children.map(b => b.textContent);
const pick = (env, text) => { env.get("d-chooser").children.find(b => b.textContent === text).click(); return settle(); };
const text = env => env.get("d-summary").textContent;

test("the chooser lists the report summary and the three forms; the report is the default", async () => {
  const env = await boot();
  env.state.reports = { a: { short_summary: "Report text" } };
  await env.open("a");
  assert.deepEqual(labels(env), ["Report summary", "Short report", "Full report", "Action items only"]);
  assert.equal(env.get("tab-summary").disabled, false);
  assert.equal(text(env), "Report text");
});

test("a recording with a transcript but no report opens the summary tab on the first form", async () => {
  const env = await boot();
  await env.open("a");
  assert.equal(env.get("tab-summary").disabled, false);
  assert.deepEqual(labels(env), ["Short report", "Full report", "Action items only"]);
  assert.ok(env.get("d-summary").querySelector("button"));
});

test("a stored full form renders its sections in field order, skips empty fields, keeps model text literal", async () => {
  const env = await boot();
  await env.open("a"); await pick(env, "Full report");
  assert.deepEqual(env.get("d-summary").children.map(c => c.textContent),
    ["Overview", "Went <b>well</b>", "Decisions", "Go", "Action items", "Send the offer"]);
  assert.equal(env.get("d-summary").querySelectorAll("b").length, 0);
});

test("Make -> 202 -> polling -> done shows the form", async () => {
  const env = await boot();
  env.state.stored = {};
  env.state.post = () => { env.state.jobs.short = { status: "running", reason: null }; return json({ status: "running" }, 202); };
  await env.open("a");
  const posts = () => env.calls.filter(c => c.method === "POST");
  env.get("d-summary").querySelector("button").click(); await settle();
  assert.equal(posts().length, 1);
  assert.match(posts()[0].url, /\/api\/sessions\/a\/summaries\/short$/);
  assert.equal(text(env), "Making the summary…");
  await env.runTimers(2000); assert.equal(text(env), "Making the summary…");
  env.state.stored.short = { fields: { summary: "Short text", action_items: ["Call back"] } };
  env.state.jobs.short = { status: "done", reason: null };
  await env.runTimers(2000);
  assert.deepEqual(env.get("d-summary").children.map(c => c.textContent), ["Summary", "Short text", "Action items", "Call back"]);
});

for (const [reason, expected] of [
  ["generation_failed", "The summary could not be made. Try again."],
  ["transcript_missing", "This recording has no transcript to summarise."],
  ["summary_corrupt", "The stored summary could not be read. Make it again."],
  ["something_new", "Something went wrong with this summary. Try again."],
  [null, "Something went wrong with this summary. Try again."],
]) test(`a failed job shows the text for reason ${reason}`, async () => {
  const env = await boot();
  env.state.stored = {}; env.state.jobs.short = { status: "failed", reason };
  await env.open("a");
  assert.match(text(env), new RegExp(expected.replace(/[.]/g, "\\.")));
  assert.equal(env.get("d-summary").querySelector("button").disabled, false);
});

const WARNING = "No AI service is set up yet, so OnCue cannot make this summary.";

test("no_ai_service from the POST shows the warning and one button that opens the AI tab of the settings", async () => {
  const env = await boot();
  const opened = [];
  env.context.OnCueSettings = { open: (from, tab) => opened.push(tab) };
  env.state.stored = {};
  env.state.post = () => json({ reason: "no_ai_service" }, 409);
  await env.open("a");
  env.get("d-summary").querySelector("button").click(); await settle();
  const buttons = env.get("d-summary").querySelectorAll("button");
  assert.equal(env.get("d-summary").querySelector("p").textContent, WARNING);
  assert.deepEqual(buttons.map(b => b.textContent), ["Set up an AI service"]);
  buttons[0].click();
  assert.deepEqual(opened, ["ai"]);
});

test("a failed job with reason no_ai_service shows the same warning, not a retry button", async () => {
  const env = await boot();
  env.state.stored = {}; env.state.jobs.short = { status: "failed", reason: "no_ai_service" };
  await env.open("a");
  assert.match(text(env), /No AI service is set up yet/);
  assert.equal(env.get("d-summary").querySelectorAll("button").some(b => b.textContent === "Make this summary"), false);
});

test("a recording's other failures keep the retry button", async () => {
  const env = await boot();
  env.state.stored = {}; env.state.jobs.short = { status: "failed", reason: "generation_failed" };
  await env.open("a");
  assert.deepEqual(env.get("d-summary").querySelectorAll("button").map(b => b.textContent), ["Make this summary"]);
});

test("an unknown job status or a done job without a stored form never shows a summary", async () => {
  for (const job of [{ status: "weird", reason: null }, { status: "done", reason: null }]) {
    const env = await boot();
    env.state.stored = {}; env.state.jobs.short = job;
    await env.open("a");
    assert.match(text(env), /Something went wrong/);
  }
});

test("a 429 disables the button until Retry-After", async () => {
  const env = await boot();
  env.state.stored = {}; env.state.post = () => json({ reason: "summary_job_running" }, 429, { "Retry-After": "7" });
  await env.open("a");
  env.get("d-summary").querySelector("button").click(); await settle();
  const button = env.get("d-summary").querySelector("button");
  assert.match(text(env), /Another summary is being made, try again in a moment\./);
  assert.equal(button.disabled, true);
  await env.runTimers(2000); assert.equal(button.disabled, true);
  await env.runTimers(7000); assert.equal(button.disabled, false);
});

test("opening another recording while a job polls stops the poll and paints nothing into the new one", async () => {
  const env = await boot();
  env.state.stored = {}; env.state.jobs.short = { status: "running", reason: null };
  env.state.reports = { b: { short_summary: "B report" } };
  await env.open("a");
  assert.equal(text(env), "Making the summary…");
  const before = env.calls.length;
  await env.open("b");
  assert.equal(text(env), "B report");
  await env.runTimers(2000);
  assert.equal(env.calls.slice(before).filter(c => c.url.endsWith("/api/sessions/a/summaries")).length, 0);
  assert.equal(text(env), "B report");
});

test("a late summaries response from the previous recording is dropped", async () => {
  const env = await boot(), fetch = env.context.fetch;
  let release;
  env.state.stored = {}; env.state.reports = { b: { short_summary: "B report" } };
  env.context.fetch = async (url, options) => {
    if (url === "/api/sessions/a/summaries") await new Promise(r => { release = r; });
    return fetch(url, options);
  };
  await env.open("a"); await env.open("b"); release(); await settle();
  assert.equal(text(env), "B report");
});

test("a late Move completion does not close an open New folder form", async () => {
  const env = await boot(), fetch = env.context.fetch;
  let release;
  await settle();
  env.context.fetch = async (url, options) => {
    if (url === "/api/folders" && !release) await new Promise(r => { release = r; });
    return fetch(url, options);
  };
  env.get("list").querySelector(".more-btn").fire("click", { stopPropagation() {} });
  env.get("list").querySelectorAll("button").find(b => b.textContent === "Move to folder").click(); await settle();
  env.get("folder-new").click();
  const form = env.get("folder-editor").querySelector("form");
  release(); await settle();
  assert.equal(form.isConnected, true);
  assert.equal(env.get("list").querySelector("select"), null);
});

test("a list failure keeps the connection-lost message", async () => {
  const env = await boot({ shell: true });
  env.sockets[0].deliver({ type: "state", phase: "bogus" });
  const lost = env.get("list-error").textContent;
  assert.ok(lost);
  env.state.list = () => json({ detail: "down" }, 500);
  vm.runInContext("loadList()", env.context); await settle();
  assert.equal(env.get("list-error").textContent, lost);
});

test("a stale Make button posts nothing after another form was chosen while a poll is pending", async () => {
  const env = await boot(), fetch = env.context.fetch;
  env.state.stored = {};
  await env.open("a");
  const old = env.get("d-summary").querySelector("button");
  let release;
  env.context.fetch = async (url, options) => {
    if (url === "/api/sessions/a/summaries" && !release) await new Promise(r => { release = r; });
    return fetch(url, options);
  };
  await pick(env, "Full report");
  assert.equal(env.get("d-summary").querySelector("button"), null);
  old.click(); await settle();
  release(); await settle();
  const posts = env.calls.filter(c => c.method === "POST");
  assert.equal(posts.filter(c => c.url.endsWith("/summaries/short")).length, 0);
  assert.ok(posts.every(c => c.url.endsWith("/summaries/full")));
  const fresh = env.get("d-summary").querySelector("button");
  fresh.click(); await settle();
  assert.deepEqual(env.calls.filter(c => c.method === "POST").map(c => c.url), ["/api/sessions/a/summaries/full"]);
});

test("a failed summary-forms request keeps the report summary and shows a note", async () => {
  const env = await boot(), fetch = env.context.fetch, warned = [];
  env.context.console = { warn: (...a) => warned.push(a) };
  env.context.fetch = async (url, options) => url === "/api/summary-forms" ? json({ detail: "down" }, 500) : fetch(url, options);
  env.state.reports = { a: { short_summary: "Report text" } };
  await env.open("a");
  assert.equal(text(env), "Report text");
  assert.equal(env.get("d-forms-note").hidden, false);
  assert.equal(env.get("d-forms-note").textContent, "The other summary forms could not be loaded.");
  assert.equal(warned.length, 1);
  await env.open("a");
  assert.equal(env.get("d-forms-note").hidden, false);
});

test("the forms note stays hidden when the forms load", async () => {
  const env = await boot();
  env.state.reports = { a: { short_summary: "Report text" } };
  await env.open("a");
  assert.equal(env.get("d-forms-note").hidden, true);
});

test("the new summary keys exist in all five catalogues", () => {
  const keys = ["summary_report", "summary_chooser_label", "summary_make", "summary_forms_unavailable", "summary_making", "summary_busy", "summary_failed_generation_failed",
    "summary_failed_transcript_missing", "summary_failed_summary_corrupt", "summary_failed_generic",
    ...["summary", "overview", "topics", "decisions", "action_items", "open_questions"].map(f => "summary_field_" + f)];
  for (const lang of ["en", "nl", "de", "es", "fr"]) {
    const yaml = readFileSync(`config/i18n/${lang}.yaml`, "utf8");
    for (const key of keys) assert.match(yaml, new RegExp(`^  ${key}: "`, "m"), `${lang}: ${key}`);
  }
});

const toc = env => env.get("d-toc").querySelectorAll("button").map(b => b.textContent);
const href = env => env.get("d-dl-summary").getAttribute("href");

test("the table of contents lists the sections of a stored full form and rebuilds on a switch to short", async () => {
  const env = await boot();
  env.state.stored.short = { fields: { summary: "Short text", action_items: ["Call back"] } };
  await env.open("a"); env.get("tab-summary").click(); await pick(env, "Full report");
  assert.deepEqual(toc(env), ["Overview", "Decisions", "Action items"]);
  assert.equal(env.get("d-toc").hidden, false);
  await pick(env, "Short report");
  assert.deepEqual(toc(env), ["Summary", "Action items"]);
});

test("a click on an entry scrolls to the section and focuses its heading", async () => {
  const env = await boot();
  await env.open("a"); env.get("tab-summary").click(); await pick(env, "Full report");
  env.get("d-toc").querySelectorAll("button")[1].click();
  const heading = env.get("d-summary").querySelectorAll("h3")[1];
  assert.equal(heading.id, "d-section-decisions");
  assert.equal(heading.scrolledIntoView, true);
  assert.equal(env.document.activeElement, heading);
});

test("one section gives no table of contents, and model text with markup stays literal in the entries", async () => {
  const env = await boot();
  env.state.stored.short = { fields: { summary: "", action_items: ["<img src=x>"] } };
  await env.open("a"); env.get("tab-summary").click(); await pick(env, "Short report");
  assert.equal(env.get("d-toc").hidden, true);
  assert.deepEqual(toc(env), []);
  await pick(env, "Full report");
  assert.ok(toc(env).every(label => !label.includes("<")));
  assert.equal(env.get("d-toc").querySelectorAll("img").length, 0);
});

test("the summary link follows what the tab shows and is disabled with nothing to download", async () => {
  const env = await boot();
  env.state.reports = { a: { short_summary: "Report text", keywords: ["x"] } };
  await env.open("a");
  assert.equal(href(env), "/api/sessions/a/summary.md");
  assert.equal(env.get("d-dl-summary").getAttribute("aria-disabled"), null);
  assert.equal(env.get("d-dl-transcript").getAttribute("href"), "/api/sessions/a/transcript.txt");
  await pick(env, "Full report");
  assert.equal(href(env), "/api/sessions/a/summary.md?form=full");
  env.state.stored = {};
  await pick(env, "Short report");
  assert.equal(href(env), null);
  assert.equal(env.get("d-dl-summary").getAttribute("aria-disabled"), "true");
  env.state.transcripts = { b: "" };
  await env.open("b");
  assert.equal(env.get("d-dl-transcript").getAttribute("href"), null);
  assert.equal(env.get("d-dl-transcript").getAttribute("aria-disabled"), "true");
});

const attr = (env, id, name = "href") => env.get(id).getAttribute(name);
const GROUPS = {
  transcript: { "d-dl-transcript": "txt", "d-dl-transcript-md": "md", "d-dl-transcript-docx": "docx" },
  summary: { "d-dl-summary": "md", "d-dl-summary-docx": "docx" },
};

test("the export links point at the right routes for the report summary and for a form", async () => {
  const env = await boot();
  env.state.reports = { a: { short_summary: "Report text" } };
  await env.open("a");
  for (const [id, ext] of Object.entries(GROUPS.transcript)) assert.equal(attr(env, id), `/api/sessions/a/transcript.${ext}`);
  assert.equal(attr(env, "d-dl-summary"), "/api/sessions/a/summary.md");
  assert.equal(attr(env, "d-dl-summary-docx"), "/api/sessions/a/summary.docx");
  // Plain links with the download attribute, so the Mac shell's download handling applies.
  for (const id of [...Object.keys(GROUPS.transcript), ...Object.keys(GROUPS.summary)]) assert.match(HTML, new RegExp(`<a class="btn" id="${id}" download `));
  await pick(env, "Full report");
  assert.equal(attr(env, "d-dl-summary"), "/api/sessions/a/summary.md?form=full");
  assert.equal(attr(env, "d-dl-summary-docx"), "/api/sessions/a/summary.docx?form=full");
  assert.equal(attr(env, "d-dl-transcript-docx"), "/api/sessions/a/transcript.docx");
  assert.equal(env.get("d-copy-summary").disabled, false);
  assert.equal(env.get("d-copy-transcript").disabled, false);
});

test("everything is disabled with nothing to download, Copy included", async () => {
  const env = await boot();
  env.state.stored = {};
  await env.open("a");
  assert.equal(attr(env, "d-dl-audio"), "/api/sessions/a/audio");
  assert.match(HTML, /<a class="btn" id="d-dl-audio" download /);
  env.state.removed = { b: true };
  await env.open("b");
  assert.equal(attr(env, "d-dl-audio"), null);
  assert.equal(attr(env, "d-dl-audio", "aria-disabled"), "true");
  await env.open("a");
  assert.equal(env.get("d-copy-summary").disabled, true);
  assert.equal(attr(env, "d-dl-summary-docx"), null);
  assert.equal(attr(env, "d-dl-summary-docx", "aria-disabled"), "true");
  env.state.transcripts = { b: "" };
  await env.open("b");
  for (const id of Object.keys(GROUPS.transcript)) {
    assert.equal(attr(env, id), null);
    assert.equal(attr(env, id, "aria-disabled"), "true");
  }
  assert.equal(env.get("d-copy-transcript").disabled, true);
  assert.equal(env.get("d-copy-summary").disabled, true);
});

function withClipboard(env, { item = true, failWrite = false, failFetch = false } = {}) {
  const log = { fetched: [], written: [], text: [] };
  const plain = env.context.fetch;
  env.context.fetch = async (url, options) => {
    if (/\/(transcript\.txt|summary\.md)/.test(url)) {
      log.fetched.push(url);
      if (failFetch) return json({}, 500);
      return { ok: true, status: 200, text: async () => "copied:" + url };
    }
    return plain(url, options);
  };
  env.context.Blob = Blob;
  env.context.navigator = { clipboard: {
    write: async items => { if (failWrite) throw Error("denied"); log.written.push(await (await items[0].items["text/plain"]).text()); },
    writeText: async text => { if (failWrite) throw Error("denied"); log.text.push(text); },
  } };
  if (item) env.context.ClipboardItem = function(items) { this.items = items; };
  else delete env.context.ClipboardItem;
  return log;
}

test("Copy writes the fetched transcript and the shown summary through ClipboardItem", async () => {
  const env = await boot();
  const log = withClipboard(env);
  env.state.reports = { a: { short_summary: "Report text" } };
  await env.open("a"); await pick(env, "Full report");
  env.get("d-copy-transcript").click(); await settle();
  env.get("d-copy-summary").click(); await settle();
  assert.deepEqual(log.written, ["copied:/api/sessions/a/transcript.txt", "copied:/api/sessions/a/summary.md?form=full"]);
  assert.equal(env.get("d-copy-status").textContent, "Copied to the clipboard.");
  assert.equal(env.get("d-copy-status").hidden, false);
});

test("Copy falls back to writeText when ClipboardItem is missing", async () => {
  const env = await boot();
  const log = withClipboard(env, { item: false });
  await env.open("a");
  env.get("d-copy-transcript").click(); await settle();
  assert.deepEqual(log.text, ["copied:/api/sessions/a/transcript.txt"]);
  assert.deepEqual(log.written, []);
});

for (const [name, options] of [["a clipboard failure", { failWrite: true }], ["a failed fetch", { failFetch: true }], ["a failed fallback write", { item: false, failWrite: true }]]) {
  test(`${name} shows the status and never claims it was copied`, async () => {
    const env = await boot();
    withClipboard(env, options);
    const warned = [];
    env.context.console = { warn: (...args) => warned.push(args) };
    await env.open("a");
    env.get("d-copy-transcript").click(); await settle();
    assert.equal(env.get("d-copy-status").textContent, "Could not copy.");
    assert.equal(env.get("d-copy-status").hidden, false);
    assert.doesNotMatch(env.get("d-copy-status").textContent, /Copied/);
  });
}

test("the new export keys exist in all five catalogues", () => {
  const keys = ["download_transcript_group", "download_summary_group", "download_txt", "download_md", "download_docx", "download_audio_group", "download_audio", "copy", "copied", "copy_failed"];
  for (const lang of ["en", "nl", "de", "es", "fr"]) {
    const yaml = readFileSync(`config/i18n/${lang}.yaml`, "utf8");
    for (const key of keys) assert.match(yaml, new RegExp(`^  ${key}: "`, "m"), `${lang}: ${key}`);
  }
});
