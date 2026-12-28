import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { createEnvironment } from "./dom_stub.mjs";

const nl = JSON.parse(readFileSync("dashboard/i18n/nl.json", "utf8"));
const en = JSON.parse(readFileSync("dashboard/i18n/en.json", "utf8"));

async function boot() {
  const env = createEnvironment({ routes: { "i18n/en.json": en, "i18n/nl.json": nl }, language: "nl" });
  env.context.__configPromise = Promise.resolve({ language: "nl" });
  env.load("dashboard/js/i18n.js");
  await env.context.OnCueI18n.ready;
  return env;
}

test("the talk-time bar gives each speaker their own share, with you on the left", () => {
  const css = readFileSync("dashboard/css/dashboard.css", "utf8");
  const rule = css.match(/\.talk-time-bar::before\s*\{([^}]*)\}/)[1].replace(/\/\*[\s\S]*?\*\//g, "");
  const [, fallback] = rule.match(/(?:^|[;\s])width:\s*var\(--self-percent,\s*(\d+)%\)/);
  assert.equal(fallback, "50");
  const [, top, right = top, , left = right] = rule.match(/inset:\s*([^;\s]+)(?:\s+([^;\s]+))?(?:\s+([^;\s]+))?(?:\s+([^;\s]+))?;/);
  assert.deepEqual([left, right], ["0", "auto"]);
  assert.doesNotMatch(rule, /(?:^|[;\s])left:/);
  const width = rule.match(/(?:^|[;\s])width:\s*([^;]+);/)[1];
  for (const share of [0, 30, 50, 100]) {
    const self = Number(width.replace(/var\(--self-percent,[^)]*\)/, `${share}%`).replace("%", ""));
    assert.deepEqual([self, 100 - self], [share, 100 - share]);
  }
});

test("a refusal code becomes words, an unknown code a general text, a sentence stays", async () => {
  const { context } = await boot();
  const { coachReason } = context.OnCueI18n;
  assert.equal(coachReason("no_audio"), nl.coach_reason.no_audio);
  assert.equal(coachReason("attach_failed"), nl.coach_reason.failed);
  assert.equal(coachReason("Klant Acme staat alleen lokaal toe."), "Klant Acme staat alleen lokaal toe.");
});

test("the first load sets the page language", async () => {
  const { document } = await boot();
  assert.equal(document.documentElement.lang, "nl");
});
