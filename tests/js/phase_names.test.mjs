import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { createEnvironment, el } from "./dom_stub.mjs";

for (const source of ["manual", "auto"]) {
  test(`the phase names follow the chosen language after a ${source} change`, () => {
    const env = createEnvironment({ language: "nl" });
    // The HTML carries the English names when app.js loads.
    const buttons = ["Discovery", "Pitch", "Closing"].map((name) =>
      env.mount(el("button", { className: "phase-button", dataset: { phase: name.toLowerCase() }, textContent: name })));
    env.load("dashboard/js/app.js");
    vm.runInContext(`setActivePhase("pitch", "${source}")`, env.context);
    const t = env.context.t;
    const note = source === "auto" ? ` (${t("header.phase_auto_indicator")})` : "";
    assert.deepEqual(buttons.map((button) => button.textContent), [
      t("header.phase_discovery"), `${t("header.phase_pitch")}${note}`, t("header.phase_closing"),
    ]);
    assert.equal(t("header.phase_discovery"), "Verkennen");
  });
}
