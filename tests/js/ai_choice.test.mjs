import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { createEnvironment, el, settle } from "./dom_stub.mjs";

// Synthetic data only.
const SERVICES = [
  { id: "a1", label: "Team router", kind: "openrouter", model: "model-a", tier: "public", key_present: true },
  { id: "b2", label: "Local box", kind: "ollama", model: "model-b", tier: "local", key_present: false },
];

async function boot(page, { listing = { default: "a1", services: SERVICES, kinds: [] }, listFails = false } = {}) {
  const routes = { "/model": { state: "ready" }, "/status": { phase: "idle" }, "/api/sessions": { sessions: [] }, "/api/config": { coach: { on: false } } };
  const env = createEnvironment({ language: "en", routes });
  const plain = env.context.fetch;
  const control = { failing: listFails };
  env.context.fetch = async (url, ...rest) => {
    if (!String(url).includes("/api/settings/ai-services")) return plain(url, ...rest);
    if (control.failing) throw new Error("offline");
    return { ok: true, json: async () => listing };
  };
  env.context.location = { protocol: "http:", host: "127.0.0.1:9876", hash: "" };
  env.context.oncueShell = {};
  const html = readFileSync(`dashboard/${page}.html`, "utf8");
  for (const [, tag, attrs] of html.matchAll(/<(\w+)\b([^>]*\bid="[^"]+"[^>]*)>/g)) {
    if (tag === "template") continue;
    const node = el(tag);
    for (const [, key, value] of attrs.matchAll(/([\w-]+)="([^"]*)"/g)) node.setAttribute(key, value);
    env.mount(node);
  }
  env.context.Option = function(text, value) { return el("option", { textContent: text, value }); };
  env.load("dashboard/notetaker/ai-choice.js");
  if (page === "library") {
    env.load("dashboard/notetaker/app-menu.js");
    env.load("dashboard/js/coach-toggle.js");
    env.document.getElementById("model-box").replaceChildren = function(...nodes) { this.textContent = nodes.join(""); };
  }
  vm.runInContext([...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)[1], env.context);
  await settle();
  const sent = [];
  env.sockets[0].send = value => {
    const message = JSON.parse(value);
    if (page === "recorder") delete message.mic; // the recorder always sends its microphone choice too
    sent.push(message);
  };
  env.sockets[0].deliver({ type: "state", phase: "idle" });
  const get = id => env.document.getElementById(id);
  const start = () => {
    if (page === "library") {
      env.context.dispatchEvent({ type: "oncue-first-start-complete" });
      get("rec").fire("click", { preventDefault() {} });
    } else if (page === "recorder") get("rec").fire("click");
    else env.context.oncueBar.toggle();
  };
  return { ...env, sent, get, start, control, select: () => get("ai-choice").querySelector("select") };
}

for (const page of ["library", "bar", "recorder"]) {
  test(`${page}: the list shows the services and None with the default preselected`, async () => {
    const e = await boot(page);
    const options = e.select().children;
    assert.deepEqual(options.map(o => o.value), ["", "a1", "b2"]);
    const none = e.context.t("recorder.ai_choice_none");
    if (page === "bar") {
      assert.equal(options[0].textContent, e.context.t("recorder.ai_choice_none_short"));
      assert.equal(options[0].title, none);
      assert.equal(options[0].getAttribute("aria-label"), none);
      e.select().value = "";
      e.select().fire("change");
      assert.ok(e.select().getAttribute("title").startsWith(none));
      e.select().value = "a1";
      e.select().fire("change");
      assert.ok(e.select().getAttribute("title").startsWith("Team router"));
    } else assert.equal(options[0].textContent, none);
    assert.ok(options[1].textContent.includes("Team router") && options[1].textContent.includes(e.context.t("recorder.ai_tier_public")));
    assert.ok(options[2].textContent.includes(e.context.t("recorder.ai_tier_local")));
    assert.equal(e.select().value, "a1");
    assert.equal(e.get("ai-choice").hidden, false);
  });

  test(`${page}: an untouched list starts without ai_service`, async () => {
    const e = await boot(page);
    e.start();
    assert.deepEqual(e.sent, [{ action: "start" }]);
  });

  test(`${page}: None sends null and a service sends its id`, async () => {
    for (const [value, field] of [["", null], ["b2", "b2"]]) {
      const e = await boot(page);
      e.select().value = value;
      e.select().fire("change");
      e.start();
      assert.deepEqual(e.sent, [{ action: "start", ai_service: field }]);
    }
  });

  test(`${page}: no default means None is preselected and sends nothing untouched`, async () => {
    const e = await boot(page, { listing: { default: null, services: SERVICES, kinds: [] } });
    assert.equal(e.select().value, "");
    e.start();
    assert.deepEqual(e.sent, [{ action: "start" }]);
  });

  test(`${page}: a failed or malformed list shows no list and starts without the field`, async () => {
    for (const options of [{ listFails: true }, { listing: { default: "a1" } }, { listing: { default: 5, services: [] } }]) {
      const e = await boot(page, options);
      assert.equal(e.get("ai-choice").hidden, true);
      e.start();
      assert.deepEqual(e.sent, [{ action: "start" }]);
    }
  });
}

const pick = (e, value) => { e.select().value = value; e.select().fire("change"); };

for (const page of ["library", "bar", "recorder"]) {
  test(`${page}: selecting a service and then None again still sends null`, async () => {
    const e = await boot(page, { listing: { default: null, services: SERVICES, kinds: [] } });
    pick(e, "a1");
    pick(e, "");
    e.start();
    assert.deepEqual(e.sent, [{ action: "start", ai_service: null }]);
  });

  test(`${page}: selecting another service and then the preselected default sends its id`, async () => {
    const e = await boot(page);
    pick(e, "b2");
    pick(e, "a1");
    e.start();
    assert.deepEqual(e.sent, [{ action: "start", ai_service: "a1" }]);
  });

  test(`${page}: an untouched list re-reads after a change event and on focus, and still sends no field`, async () => {
    for (const eventName of ["oncue-ai-services-changed", "focus"]) {
      const listing = { default: null, services: SERVICES, kinds: [] };
      const e = await boot(page, { listing });
      assert.equal(e.select().value, "");
      listing.default = "b2";
      e.context.dispatchEvent({ type: eventName });
      await settle();
      assert.equal(e.select().value, "b2");
      e.start();
      assert.deepEqual(e.sent, [{ action: "start" }]);
    }
  });

  test(`${page}: a touched list is not replaced by a refresh`, async () => {
    const listing = { default: null, services: SERVICES, kinds: [] };
    const e = await boot(page, { listing });
    pick(e, "a1");
    listing.default = "b2";
    e.context.dispatchEvent({ type: "oncue-ai-services-changed" });
    await settle();
    assert.equal(e.select().value, "a1");
    e.start();
    assert.deepEqual(e.sent, [{ action: "start", ai_service: "a1" }]);
  });

  test(`${page}: a failed refresh keeps the list as it is`, async () => {
    const e = await boot(page);
    const working = e.context.fetch;
    e.context.fetch = async (url, ...rest) => {
      if (String(url).includes("/api/settings/ai-services")) throw new Error("offline");
      return working(url, ...rest);
    };
    e.context.dispatchEvent({ type: "focus" });
    await settle();
    assert.equal(e.select().value, "a1");
    e.start();
    assert.deepEqual(e.sent, [{ action: "start" }]);
  });
}

for (const page of ["library", "bar", "recorder"]) {
  const late = async () => {
    const e = await boot(page, { listFails: true });
    assert.equal(e.get("ai-choice").hidden, true);
    e.start();
    assert.deepEqual(e.sent, [{ action: "start" }]);
    e.sent.length = 0;
    e.sockets[0].deliver({ type: "state", phase: "idle" });
    e.control.failing = false;
    return e;
  };

  for (const eventName of ["oncue-ai-services-changed", "focus"]) {
    test(`${page}: a failed first read builds the list on ${eventName} and an untouched start sends no field`, async () => {
      const e = await late();
      e.context.dispatchEvent({ type: eventName });
      await settle();
      assert.equal(e.get("ai-choice").hidden, false);
      assert.deepEqual(e.select().children.map(o => o.value), ["", "a1", "b2"]);
      assert.equal(e.select().value, "a1");
      e.start();
      assert.deepEqual(e.sent, [{ action: "start" }]);
    });
  }

  test(`${page}: after a late build, choosing None sends null`, async () => {
    const e = await late();
    e.context.dispatchEvent({ type: "focus" });
    await settle();
    pick(e, "");
    e.start();
    assert.deepEqual(e.sent, [{ action: "start", ai_service: null }]);
  });

  test(`${page}: a trigger after the late build refreshes and does not create a second select`, async () => {
    const e = await late();
    e.context.dispatchEvent({ type: "focus" });
    await settle();
    e.context.dispatchEvent({ type: "oncue-ai-services-changed" });
    e.context.dispatchEvent({ type: "focus" });
    await settle();
    assert.equal(e.get("ai-choice").querySelectorAll("select").length, 1);
    assert.equal(e.select().children.length, 3);
  });

  test(`${page}: a still failing read keeps the list hidden and a later success builds it`, async () => {
    const e = await late();
    e.control.failing = true;
    e.context.dispatchEvent({ type: "focus" });
    await settle();
    assert.equal(e.get("ai-choice").hidden, true);
    e.control.failing = false;
    e.context.dispatchEvent({ type: "focus" });
    await settle();
    assert.equal(e.get("ai-choice").hidden, false);
  });
}

test("library: the choice sits in the Record actions with a visible label, not beside the heading", async () => {
  const html = readFileSync("dashboard/library.html", "utf8");
  const head = html.match(/<div class="page-head">([\s\S]*?)<\/div>\s*<\/div>\s*<div class="note" id="switch-box"/)[1];
  const actions = head.match(/<div class="rec-actions">([\s\S]*?)<\/div>\s*<p class="hint rec-reason"/)[1];
  assert.ok(actions.includes('id="ai-choice"') && actions.indexOf('id="rec"') < actions.indexOf('id="ai-choice"'));
  assert.equal(head.split('id="ai-choice"').length - 1, 1);
  const e = await boot("library");
  const host = e.get("ai-choice");
  assert.equal(host.hidden, false);
  const label = host.querySelector("label");
  assert.ok(label.textContent.includes(e.context.t("recorder.ai_choice_short")));
  assert.equal(e.select().value, "a1");
  assert.ok(!host.textContent.includes(e.context.t("recorder.ai_choice_note")));
});

test("every language has the short None label", () => {
  for (const language of ["en", "nl", "de", "es", "fr"]) {
    assert.match(readFileSync(`config/i18n/${language}.yaml`, "utf8"), /\n +ai_choice_none_short: "[^"]+"/);
  }
});
