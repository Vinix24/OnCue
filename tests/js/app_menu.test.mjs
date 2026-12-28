/**
 * dashboard/notetaker/app-menu.js — the duration the recordings list shows.
 * Pure function, loaded in node:vm with a document stub that has no #app-menu,
 * so the module exposes its formatter without mounting the menu.
 */

import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..");
const SOURCE = readFileSync(resolve(ROOT, "dashboard/notetaker/app-menu.js"), "utf8");

function load() {
  const context = {
    window: {},
    document: { readyState: "complete", getElementById: () => null, addEventListener: () => {} },
    console,
    setTimeout,
  };
  vm.createContext(context);
  vm.runInContext(SOURCE, context);
  return context.window.OnCueAppMenu;
}

function format(seconds) {
  const t = (key, params) => `${key}:${JSON.stringify(params)}`;
  return load().formatDuration(seconds, t);
}

test("a session under an hour reads as minutes, not as a time of day", () => {
  assert.equal(format(1325), 'duration_min:{"minutes":22}');
});

test("under a minute reads as less than a minute", () => {
  assert.equal(format(0), "duration_lt_min:undefined");
  assert.equal(format(59), "duration_lt_min:undefined");
});

test("an hour or more reads as hours and minutes", () => {
  assert.equal(format(3900), 'duration_hm:{"hours":1,"minutes":5}');
  assert.equal(format(3600), 'duration_hm:{"hours":1,"minutes":0}');
});

test("missing or negative input never produces a broken duration", () => {
  assert.equal(format(null), "duration_lt_min:undefined");
  assert.equal(format(-90), "duration_lt_min:undefined");
  assert.equal(format("nonsense"), "duration_lt_min:undefined");
});

test("the date reads as day, month, year and time", () => {
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  assert.equal(load().formatDate("2026-11-20T19:11:05", months), "20 Nov 2026 · 19:11");
});

test("Cmd+K opens the search, Escape closes it, arrows move, Enter opens", () => {
  const { searchKeyAction } = load();
  assert.equal(searchKeyAction({ key: "k", metaKey: true }, false), "open");
  assert.equal(searchKeyAction({ key: "k" }, false), null);
  assert.equal(searchKeyAction({ key: "Escape" }, true), "close");
  assert.equal(searchKeyAction({ key: "ArrowDown" }, true), "next");
  assert.equal(searchKeyAction({ key: "Enter" }, true), "enter");
  assert.equal(searchKeyAction({ key: "Enter" }, false), null);
});

test("an older search response that arrives last is ignored, and clearing drops all", () => {
  const latest = load().latestOnly();
  const older = latest.begin();
  const newer = latest.begin();
  assert.equal(latest.isCurrent(newer), true);
  assert.equal(latest.isCurrent(older), false);
  latest.invalidate();
  assert.equal(latest.isCurrent(newer), false);
});
