/**
 * dashboard/notetaker/app-menu.js — the app shell's Cmd+K forward.
 * window.oncueShellFocusSearch must exist on the library page and open the same search box
 * the in-page Cmd+K key handler opens.
 */

import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..");
const SOURCE = readFileSync(resolve(ROOT, "dashboard/notetaker/app-menu.js"), "utf8");
const LIBRARY = readFileSync(resolve(ROOT, "dashboard/library.html"), "utf8");

function node() {
  return {
    className: "",
    children: [],
    listeners: {},
    setAttribute() {},
    addEventListener(name, fn) { this.listeners[name] = fn; },
    append(...items) { this.children.push(...items); },
    remove() { this.removed = true; },
    focus() { this.focused = true; },
  };
}

function load() {
  const body = node();
  const keydown = [];
  const document = {
    readyState: "complete",
    body,
    getElementById: () => null,
    createElement: node,
    addEventListener: (name, fn) => { if (name === "keydown") keydown.push(fn); },
  };
  const context = { window: { t: (key) => key }, document, console, setTimeout, clearTimeout };
  vm.createContext(context);
  vm.runInContext(SOURCE, context);
  return { window: context.window, body, keydown };
}

test("the library page loads app-menu.js, which exposes the shell's search handler", () => {
  assert.match(LIBRARY, /<script src="\/js\/app-menu\.js"><\/script>/);
  assert.equal(typeof load().window.oncueShellFocusSearch, "function");
});

test("the shell handler opens the search box and reports it", () => {
  const { window, body } = load();
  assert.equal(window.oncueShellFocusSearch(), true);
  assert.equal(body.children.length, 1);
  assert.equal(body.children[0].className, "search-overlay");
});

test("the shell handler and the in-page Cmd+K key open the same box", () => {
  const { body, keydown } = load();
  let prevented = false;
  for (const handler of keydown) handler({ key: "k", metaKey: true, preventDefault: () => { prevented = true; } });
  assert.equal(prevented, true);
  assert.equal(body.children.length, 1);
  assert.equal(body.children[0].className, "search-overlay");
});

test("a second call while the box is open does not open another", () => {
  const { window, body } = load();
  window.oncueShellFocusSearch();
  window.oncueShellFocusSearch();
  assert.equal(body.children.length, 1);
});
