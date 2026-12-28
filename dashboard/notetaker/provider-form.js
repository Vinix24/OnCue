/* The AI-service form of the first-start wizard (card 3) and the settings AI tab: one copy. */
(() => {
  const API = "/api/first-start";
  const t = (key, params) => window.t("first_start." + key, params);
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  };
  const request = async (path, options) => {
    let response;
    try { response = await fetch(path, options); } catch (error) {
      console.warn("[provider-form] request failed", path, error);
      return { ok: false, data: {} };
    }
    let data = null;
    try { data = await response.json(); } catch (error) { console.warn("[provider-form] unreadable body", path); }
    const ok = response.ok === true && typeof data === "object" && data !== null && !Array.isArray(data);
    return { ok, data: ok ? data : {} };
  };
  // Display names only. Where the text goes comes from the server's tier (the privacy gate's rule);
  // an option without a known tier gets no tag.
  const NAMES = { ollama: "Ollama", azure: "Azure OpenAI", vertex: "Google Vertex AI", openrouter: "OpenRouter" };
  const TIERS = ["local", "tenant", "public"];
  const providerText = ({ id, tier }) => {
    const name = Object.hasOwn(NAMES, id) ? NAMES[id] : id.charAt(0).toUpperCase() + id.slice(1);
    return TIERS.includes(tier) ? `${name} (${t("provider_kind_" + tier)})` : name;
  };
  const checkIcon = () => {
    const icon = el("span", "fs-check-icon");
    icon.innerHTML = '<svg width="18" height="18" viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="8.5" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M6 10.2l2.6 2.6L14.2 7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>';
    return icon;
  };

  const build = (onSaved, saveClass = "fs-action") => {
    let options = null;
    const panel = el("div", "fs-hidden");
    const providerLabel = el("label", "fs-field", t("provider_label"));
    const select = el("select");
    providerLabel.append(select);
    const keyLabel = el("label", "fs-field", t("key_label"));
    const key = el("input");
    key.type = "password";
    key.autocomplete = "off";
    keyLabel.append(key);
    const save = el("button", saveClass, t("save"));
    save.type = "button";
    const keyHint = el("p", "fs-message", t("key_hint"));
    panel.append(providerLabel, keyLabel, keyHint, save);
    const message = el("p", "fs-message");
    const saved = el("div", "fs-ok fs-hidden");
    const savedText = el("span");
    saved.append(checkIcon(), savedText);
    const updateKeyField = () => {
      const option = ((options && options.options) || []).find((item) => item.id === select.value);
      keyLabel.classList.toggle("fs-hidden", option ? !option.needs_key : true);
      keyHint.classList.toggle("fs-hidden", keyLabel.classList.contains("fs-hidden"));
    };
    // "None" is the empty value: nothing is sent, so no service gets stored. A service that is
    // already configured cannot be cleared from here, so the button waits for a real choice.
    const configured = () => Boolean(options && options.provider) && options.provider !== "none";
    const syncSave = () => { save.disabled = configured() && select.value === ""; };
    select.addEventListener("change", () => { updateKeyField(); syncSave(); });
    save.addEventListener("click", async () => {
      save.disabled = true;
      message.textContent = t("saving");
      if (options && select.value === "") {
        message.textContent = "";
        panel.classList.add("fs-hidden");
        savedText.textContent = t("saved");
        saved.classList.remove("fs-hidden");
        if (onSaved) onSaved();
        return;
      }
      const result = await request(API + "/provider", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider: select.value, key: key.value }),
      });
      if (!result.ok) {
        message.textContent = result.data.message || t("save_failed");
        save.textContent = t("try_again");
        save.disabled = false;
        return;
      }
      key.value = "";
      message.textContent = "";
      panel.classList.add("fs-hidden");
      savedText.textContent = result.data.message || t("saved");
      saved.classList.remove("fs-hidden");
      if (onSaved) onSaved();
    });
    const show = async () => {
      panel.classList.remove("fs-hidden");
      if (options) return;
      const result = await request(API + "/provider-options");
      if (!result.ok || !Array.isArray(result.data.options)) {
        message.textContent = t("generic_error");
        return;
      }
      options = result.data;
      select.replaceChildren();
      const none = el("option", null, t("provider_none"));
      none.value = "";
      select.append(none);
      for (const option of options.options) {
        const item = el("option", null, providerText(option));
        item.value = option.id;
        select.append(item);
      }
      // "none", empty or missing mean no service. A configured id the server does not offer (an
      // older .env) gets its own option so the list is never empty and the setting stays visible.
      if (configured() && !options.options.some((option) => option.id === options.provider)) {
        const current = el("option", null, options.provider);
        current.value = options.provider;
        select.append(current);
      }
      select.value = configured() ? options.provider : "";
      updateKeyField();
      syncSave();
    };
    return { nodes: [panel, saved, message], show };
  };
  window.OnCueProviderForm = { build, checkIcon };
})();
