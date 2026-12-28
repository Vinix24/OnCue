/* The AI tab of the settings window: the register of AI services (list, default, remove, add, key).
 * A key only ever travels from a password field to the server; it is never shown, stored or logged here. */
(() => {
  const BASE = "/api/settings/ai-services";
  const call = async (method, path, body) => {
    try {
      const response = await fetch(path, {
        method, headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body),
      });
      const data = await response.json().catch(() => ({}));
      return { ok: response.ok && data.ok !== false, data };
    } catch (error) {
      return { ok: false, data: {} };
    }
  };

  const render = async (panel, { st, mk }) => {
    const status = mk("p", "st-status");
    status.setAttribute("role", "status");
    const body = mk("div", "st-ai");
    panel.append(mk("p", "", st("ai_text")), body, status);
    const kindName = (kind) => (kind === "custom" ? st("ai_kind_custom") : kind);
    const password = (label) => mk("input", "", undefined, { type: "password", autocomplete: "off", "aria-label": label, placeholder: label });

    // One request, then always a fresh list: the page is never patched by hand.
    // While a request is in flight the controls are off and a second action is ignored.
    let busy = false;
    const lock = (disabled) => {
      for (const tag of ["button", "input", "select"]) {
        for (const node of body.querySelectorAll(tag)) node.disabled = disabled;
      }
    };
    const act = async (method, path, payload) => {
      if (busy) return false;
      busy = true;
      lock(true);
      status.textContent = "";
      try {
        const result = await call(method, path, payload);
        if (result.ok) { await load(); return true; }
        // Show what is stored, not what the click suggested; the error text stays (a successful load leaves it).
        const message = result.data.message || st("save_failed");
        await load();
        status.textContent = message;
        if (result.data.reason === "register_unavailable") lock(true);
        return false;
      } finally {
        busy = false;
      }
    };

    const defaultRow = (id, text, checked, hint) => {
      const row = mk("label", "st-row");
      const radio = mk("input", "", undefined, { type: "radio", name: "ai-default", checked });
      radio.addEventListener("change", () => act("POST", `${BASE}/default`, { id }));
      row.append(radio, mk("span", "", text));
      if (hint) row.append(mk("span", "st-status", hint));
      return row;
    };

    const serviceRow = (service, data, mode) => {
      const row = mk("div", "st-ai-row");
      row.append(defaultRow(service.id, service.label, data.default === service.id, data.default === service.id ? st("ai_default") : ""));
      const line = [kindName(service.kind), service.model, st(`ai_tier_${service.tier}`)];
      if (mode !== "none") line.push(st(service.key_present ? "ai_key_stored" : "ai_key_missing"));
      row.append(mk("p", "st-status", line.filter(Boolean).join(" · ")));
      const actions = mk("div", "st-row");
      if (mode !== "none") {
        const input = password(st("ai_key_label"));
        const save = mk("button", "btn primary", st("ai_key_set"), { type: "button" });
        save.addEventListener("click", () => { if (input.value.trim()) act("POST", `${BASE}/${service.id}/key`, { key: input.value }); });
        actions.append(input, save);
        if (mode === "optional" && service.key_present) {
          const clear = mk("button", "btn", st("ai_key_clear"), { type: "button" });
          clear.addEventListener("click", () => act("POST", `${BASE}/${service.id}/key`, { key: null }));
          actions.append(clear);
        }
      }
      const remove = mk("button", "btn", st("ai_remove"), { type: "button" });
      remove.addEventListener("click", () => {
        const yes = mk("button", "btn primary", st("ai_remove"), { type: "button" });
        const no = mk("button", "btn", st("ai_cancel"), { type: "button" });
        yes.addEventListener("click", () => act("DELETE", `${BASE}/${service.id}`));
        no.addEventListener("click", () => confirmBox.replaceChildren());
        confirmBox.replaceChildren(mk("p", "st-status", st(data.default === service.id ? "ai_remove_ask_default" : "ai_remove_ask", { label: service.label })), yes, no);
      });
      const confirmBox = mk("div", "st-row");
      actions.append(remove);
      row.append(actions, confirmBox);
      return row;
    };

    const addForm = (data) => {
      const form = mk("div", "st-ai-add");
      const select = mk("select", "", undefined, { "aria-label": st("ai_add_kind") });
      for (const entry of data.kinds) select.append(mk("option", "", kindName(entry.kind), { value: entry.kind }));
      const label = mk("input", "", undefined, { type: "text", maxlength: "80", "aria-label": st("ai_add_label"), placeholder: st("ai_add_label") });
      const fields = mk("div", "st-field");
      const submit = mk("button", "btn primary", st("ai_add_submit"), { type: "button" });
      let inputs = {};
      let keyInput = null;
      const fill = () => {
        const entry = data.kinds.find((item) => item.kind === select.value);
        inputs = {}; keyInput = null;
        fields.replaceChildren();
        if (!entry) return;
        for (const name of entry.fields) {
          inputs[name] = mk("input", "", undefined, { type: "text", "aria-label": name.replace(/_/g, " "), placeholder: name.replace(/_/g, " ") });
          fields.append(inputs[name]);
        }
        if (entry.key !== "none") { keyInput = password(st("ai_key_label")); fields.append(keyInput); }
        if (entry.kind === "custom") fields.append(mk("p", "st-status", st("ai_custom_note")));
      };
      select.addEventListener("change", fill);
      submit.addEventListener("click", () => {
        const payload = { kind: select.value, label: label.value.trim(), fields: {} };
        for (const [name, input] of Object.entries(inputs)) payload.fields[name] = input.value.trim();
        if (keyInput && keyInput.value.trim()) payload.key = keyInput.value;
        act("POST", BASE, payload);
      });
      fill();
      form.append(mk("h3", "st-heading", st("ai_add")), select, label, fields, submit);
      return form;
    };

    async function load() {
      const result = await call("GET", BASE);
      if (!result.ok) {
        status.textContent = result.data.message || st("load_failed");
        body.replaceChildren();
        return;
      }
      const data = result.data;
      const modes = Object.fromEntries(data.kinds.map((entry) => [entry.kind, entry.key]));
      body.replaceChildren(
        defaultRow(null, st("ai_none"), data.default === null, st("ai_none_hint")),
        ...data.services.map((service) => serviceRow(service, data, modes[service.kind] || "none")),
        addForm(data),
      );
      // Same-page listeners (the recording-start choice) learn that the stored default may have changed.
      window.dispatchEvent(new CustomEvent("oncue-ai-services-changed"));
    }
    await load();
  };

  window.OnCueAiServices = { render };
})();
