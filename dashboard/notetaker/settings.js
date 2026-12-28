/* Settings window of the notetaker pages: a modal dialog with tabs on the left. Opened by the
 * app menu's Settings entry and Cmd+, ; the AI tab manages the register of AI services. */
(() => {
  const PRIVACY_URL = "https://github.com/Vinix24/OnCue/blob/main/docs/PRIVACY.md";
  const THEME_KEY = "oncue-theme";
  const THEMES = ["system", "light", "dark"];
  const TABS = ["appearance", "recording", "ai", "whats_new", "about"];
  const st = (key, params) => window.t(`settings.${key}`, params);
  const mk = (tag, cls, text, props) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return props ? Object.assign(node, props) : node;
  };
  const getJson = async (path) => {
    const response = await fetch(path);
    if (!response.ok) throw new Error(String(response.status));
    return response.json();
  };
  const post = (path, body) => fetch(path, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });

  const storedTheme = () => {
    try { const value = window.localStorage.getItem(THEME_KEY); return THEMES.includes(value) ? value : "system"; } catch (error) { return "system"; }
  };
  const applyTheme = (theme) => {
    if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
    else delete document.documentElement.dataset.theme;
  };
  applyTheme(storedTheme());

  let refreshLoginItem = null;
  window.addEventListener("oncue-activated", () => refreshLoginItem?.());
  const renderLoginItem = (panel) => {
    const shell = window.oncueShell;
    if (shell?.platform !== "macos") return;
    const row = mk("label", "st-row");
    const box = mk("input", "", undefined, { id: "login-item", type: "checkbox", disabled: true });
    const status = mk("p", "st-status", "", { id: "login-item-status" });
    status.setAttribute("role", "status");
    box.setAttribute("aria-describedby", status.id);
    const approval = mk("button", "btn", st("login_item_settings"), { id: "login-item-settings", type: "button", hidden: true });
    row.append(box, mk("span", "", st("login_item_label")));
    panel.append(row, status, approval);
    let busy = false;
    const failed = () => { box.checked = false; status.textContent = st("login_item_failed"); };
    const update = async (method, ...args) => {
      if (busy) return;
      busy = true;
      box.checked = false; box.disabled = true; approval.hidden = true; status.textContent = "";
      try {
        const answer = await shell[method](...args);
        const state = ["enabled", "requiresApproval", "notRegistered", "notFound"].includes(answer?.status) ? answer.status : "unknown";
        box.checked = state === "enabled";
        box.disabled = ["notFound", "unknown"].includes(state);
        approval.hidden = state !== "requiresApproval";
        status.textContent = ["enabled", "notRegistered"].includes(state) ? "" : st(`login_item_${state}`);
      } catch (error) { failed(); box.disabled = false; }
      finally { busy = false; }
    };
    box.addEventListener("change", () => update("setLoginItem", box.checked));
    approval.addEventListener("click", async () => {
      try { if (await shell.openLoginItemsSettings() !== true) throw new Error("Login item action failed"); }
      catch (error) { failed(); }
    });
    refreshLoginItem = () => update("getLoginItem");
    refreshLoginItem();
  };

  const renderAppearance = (panel) => {
    const group = mk("fieldset", "st-group");
    group.append(mk("legend", "", st("theme_label")));
    const current = storedTheme();
    for (const theme of THEMES) {
      const label = mk("label", "st-row");
      const radio = mk("input", "", undefined, { type: "radio", name: "oncue-theme", value: theme, checked: theme === current });
      radio.addEventListener("change", () => {
        try { window.localStorage.setItem(THEME_KEY, theme); } catch (error) { /* the theme still applies for this page */ }
        applyTheme(theme);
      });
      label.append(radio, mk("span", "", st(`theme_${theme}`)));
      group.append(label);
    }
    panel.append(group);
    if (window.OnCueI18n.languagePicker) {
      panel.append(window.OnCueI18n.languagePicker(), window.OnCueI18n.languagePicker(true));
    }
    renderLoginItem(panel);
    renderConsentNotification(panel);
  };

  // Opt-in, default off: turning it on is the only moment the shell asks macOS for permission.
  const renderConsentNotification = (panel) => {
    const shell = window.oncueShell;
    if (shell?.platform !== "macos" || !shell.getConsentNotifications) return;
    const row = mk("label", "st-row");
    const box = mk("input", "", undefined, { id: "consent-notification", type: "checkbox", disabled: true });
    const status = mk("p", "st-status", "", { id: "consent-notification-status" });
    status.setAttribute("role", "status"); box.setAttribute("aria-describedby", status.id);
    row.append(box, mk("span", "", st("consent_notification_label")));
    panel.append(row, status);
    const update = async (method, ...args) => {
      box.disabled = true; status.textContent = "";
      try {
        const answer = await shell[method](...args);
        box.checked = answer?.enabled === true;
        if (box.checked && answer.status !== "authorized") status.textContent = st("consent_notification_denied");
      } catch (error) { box.checked = false; status.textContent = st("save_failed"); } finally { box.disabled = false; }
    };
    box.addEventListener("change", () => update("setConsentNotifications", box.checked));
    update("getConsentNotifications");
  };

  const renderRecording = async (panel) => {
    const [values, devices] = await Promise.all([getJson("/api/settings/recording"), getJson("/devices")]);
    const status = mk("p", "st-status");
    status.setAttribute("role", "status");
    const save = async (patch, revert) => {
      status.textContent = "";
      let ok = false;
      try { ok = (await post("/api/settings/recording", patch)).ok; } catch (error) { ok = false; }
      if (!ok) revert();
      status.textContent = ok ? st("saved") : st("save_failed");
      return ok;
    };
    const micLabel = mk("label", "st-field", st("mic_label"));
    const select = mk("select");
    select.append(mk("option", "", st("mic_default"), { value: "" }));
    for (const mic of devices.mics || []) select.append(mk("option", "", mic.name, { value: String(mic.index) }));
    select.value = values.mic;
    let micValue = select.value;
    select.addEventListener("change", async () => {
      if (await save({ mic: select.value }, () => { select.value = micValue; })) micValue = select.value;
    });
    micLabel.append(select);
    panel.append(micLabel);
    for (const [key, label] of [["keep_audio", "keep_audio_label"], ["autostart", "autostart_label"], ["calendar_context", "calendar_context_label"]]) {
      const row = mk("label", "st-row");
      const box = mk("input", "", undefined, { type: "checkbox", checked: values[key] === true });
      box.addEventListener("change", () => save({ [key]: box.checked }, () => { box.checked = !box.checked; }));
      row.append(box, mk("span", "", st(label)));
      panel.append(row);
    }
    if (values.calendar_ics?.supported === true) {
      const ics = mk("div", "st-field");
      const input = mk("input", "", undefined, { type: "password", autocomplete: "off", maxlength: "2000", "aria-label": st("calendar_ics_label"), placeholder: st("calendar_ics_label") });
      const saved = mk("span", "st-status", st("calendar_ics_saved"));
      const saveBtn = mk("button", "btn primary", st("calendar_ics_save"), { type: "button" });
      const removeBtn = mk("button", "btn", st("calendar_ics_remove"), { type: "button" });
      const show = (present) => { saved.hidden = !present; removeBtn.hidden = !present; };
      show(values.calendar_ics.present === true);
      saveBtn.addEventListener("click", async () => {
        const url = input.value.trim();
        if (!url) return;
        if (await save({ calendar_ics_url: url }, () => {})) { input.value = ""; show(true); }
      });
      removeBtn.addEventListener("click", async () => {
        if (await save({ calendar_ics_url: "" }, () => {})) { input.value = ""; show(false); }
      });
      ics.append(input, saveBtn, saved, removeBtn);
      panel.append(ics);
    }
    panel.append(status);
  };

  const renderAi = async (panel) => {
    await window.OnCueAiServices.render(panel, { st, mk });
  };

  const renderWhatsNew = async (panel) => {
    let data;
    try {
      data = await getJson("/api/settings/whats-new");
    } catch (error) {
      if (error.message !== "404") throw error;
      panel.append(mk("p", "st-status", st("whats_new_empty")));
      return;
    }
    panel.append(mk("h3", "st-heading", st("whats_new_heading", { version: data.version })));
    panel.append(mk("pre", "st-pre", data.text));
  };

  const renderAbout = async (panel) => {
    const config = await (window.__configPromise || Promise.resolve({}));
    const entitlements = await getJson("/api/entitlements");
    const status = mk("p", "st-status");
    status.setAttribute("role", "status");
    const check = mk("button", "btn", st("update_button"), { type: "button" });
    check.addEventListener("click", async () => {
      check.disabled = true;
      const lib = (key, params) => window.t(`library.${key}`, params);
      status.textContent = lib("update_checking");
      try {
        const data = await getJson("/api/update-check");
        if (data.update_available === true && data.latest_version) status.textContent = lib("update_available", { version: data.latest_version });
        else if (data.update_available === false && data.current_version) status.textContent = lib("update_latest", { version: data.current_version });
        else throw new Error(lib("update_invalid_response"));
      } catch (error) {
        status.textContent = lib("update_error", { message: (error && error.message) || lib("update_unreachable") });
      }
      check.disabled = false;
    });
    const link = mk("a", "", st("privacy_link"), { href: PRIVACY_URL, target: "_blank", rel: "noopener noreferrer" });
    const licence = entitlements.pro === true ? st("licence_pro") : st("licence_free");
    const privacy = mk("p");
    privacy.append(link);
    panel.append(mk("p", "", st("about_version", { version: config.version || "" })), mk("p", "", `${st("licence_label")}: ${licence}`), check, status, privacy);
  };

  const RENDERERS = { appearance: renderAppearance, recording: renderRecording, ai: renderAi, whats_new: renderWhatsNew, about: renderAbout };

  // The app's settings window shows only this dialog: closing it would leave an empty window.
  const standalone = () => document.body.dataset.settingsWindow === "true";

  let dialog = null;
  let opener = null;

  const close = () => {
    if (!dialog) return;
    refreshLoginItem = null;
    dialog.remove();
    dialog = null;
    const shell = document.querySelector(".app-shell");
    if (shell) shell.removeAttribute("inert");
    if (opener && opener.isConnected) opener.focus();
    opener = null;
  };

  const open = (from, tab) => {
    if (dialog) return;
    opener = from || document.activeElement;
    const overlay = mk("div", "st-overlay");
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-modal", "true");
    overlay.setAttribute("aria-label", st("title"));
    const box = mk("div", "st-box");
    const tabs = mk("div", "st-tabs");
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-orientation", "vertical");
    const panel = mk("div", "st-panel");
    panel.setAttribute("role", "tabpanel");
    const closeButton = mk("button", "st-close", "×", { type: "button" });
    closeButton.setAttribute("aria-label", st("close"));
    closeButton.addEventListener("click", close);
    closeButton.hidden = standalone();
    let run = 0;
    const show = async (name) => {
      const mine = ++run;
      refreshLoginItem = null;
      for (const tab of tabs.children) tab.setAttribute("aria-selected", String(tab.dataset.tab === name));
      panel.replaceChildren();
      const body = mk("div", "st-body");
      body.append(mk("h2", "st-title", st(`tab_${name}`)));
      try {
        await RENDERERS[name](body);
      } catch (error) {
        body.append(mk("p", "st-status is-error", st("load_failed")));
      }
      if (mine === run) panel.replaceChildren(body);
    };
    for (const name of TABS) {
      const tab = mk("button", "st-tab", st(`tab_${name}`), { type: "button" });
      tab.setAttribute("role", "tab");
      tab.dataset.tab = name;
      tab.addEventListener("click", () => show(name));
      tabs.append(tab);
    }
    box.append(tabs, panel, closeButton);
    overlay.append(box);
    document.body.append(overlay);
    const shell = document.querySelector(".app-shell");
    if (shell) shell.setAttribute("inert", "");
    dialog = overlay;
    const first = TABS.includes(tab) ? tab : TABS[0];
    show(first);
    Array.from(tabs.children).find(button => button.dataset.tab === first).focus();
  };

  window.OnCueSettings = { open, close };
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && dialog && !standalone()) {
      event.preventDefault();
      close();
    } else if (event.key === "," && (event.metaKey || event.ctrlKey) && !dialog) {
      event.preventDefault();
      open();
    }
  });
})();
