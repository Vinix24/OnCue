import assert from "node:assert/strict";
import test from "node:test";

import { createEnvironment, Element } from "./dom_stub.mjs";

function boot() {
  const env = createEnvironment();
  const ids = ["talk-time-bar", "rolling-self", "rolling-prospect", "cumulative-self", "cumulative-prospect"];
  const [bar, ...values] = ids.map((id) => {
    const node = new Element("span");
    node.id = id;
    return env.mount(node);
  });
  bar.style.setProperty = (name, value) => { bar.style[name] = value; };
  env.load("dashboard/js/app.js");
  env.context.startCallSockets();
  const socket = env.sockets.find(({ url }) => url.endsWith("/ws/talk-time"));
  return {
    send: (message) => socket.deliver(message),
    read: () => [...values.map((node) => node.textContent), bar.style["--self-percent"]],
  };
}

test("51.5 and 48.5 share one rounding decision in both time windows", () => {
  const { send, read } = boot();
  send({
    rolling_self_pct: 0.515, rolling_prospect_pct: 0.485,
    cumulative_self_pct: 51.5, cumulative_prospect_pct: 48.5,
  });
  assert.deepEqual(read(), ["52%", "48%", "52%", "48%", "52%"]);
});

test("before the first update and during silence no speaker is given 100 percent", () => {
  const { send, read } = boot();
  assert.deepEqual(read(), ["--", "--", "--", "--", "50%"]);
  send({ rollingSelfPct: 0, rollingProspectPct: 0, cumulativeSelfPct: 0, cumulativeProspectPct: 0 });
  assert.deepEqual(read(), ["0%", "0%", "0%", "0%", "0%"]);
  send({ rolling: { self_pct: 0, prospect_pct: 0 }, cumulative: { self_pct: 0, prospect_pct: 1 } });
  assert.deepEqual(read(), ["0%", "0%", "0%", "100%", "0%"]);
});
