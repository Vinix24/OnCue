/* The OnCue app menu for the notetaker pages (library + recorder). Built here so the
 * pages carry only an empty <nav>. Text comes from window.t (the config/i18n "menu"
 * section, served by scripts/record_server.py); Pro state from /api/entitlements. */
(() => {
  const UPGRADE_URL = window.PRO_UPGRADE_URL;
  const LOCK_SVG = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="4" y="10" width="16" height="10" rx="2"></rect><path d="M8 10V7a4 4 0 0 1 8 0v3"></path></svg>';
  // Features a user can reach today; the id is the capability id in auth/license_format.py.
  const PRO_ITEMS = [
    { id: "system.autostart", key: "pro_autostart" },
    { id: "audio.calltap", key: "pro_calltap" },
    { id: "coaching.deep_insights", key: "pro_deep_insights" },
    { id: "presentation.dynamic_slides", key: "pro_dynamic_slides" },
  ];

  // "22 min" under an hour, "1 h 5 min" from an hour; `t` is the caller's library translator.
  const formatDuration = (seconds, t) => {
    const total = Math.max(0, Math.floor(Number(seconds) || 0));
    if (total < 60) return t("duration_lt_min");
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    return hours > 0 ? t("duration_hm", { hours, minutes }) : t("duration_min", { minutes });
  };

  // "20 Nov 2026 · 19:11" from an ISO local timestamp; `months` is the translated month list.
  const formatDate = (iso, months) => {
    const match = /^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d)/.exec(String(iso || ""));
    if (!match) return String(iso || "");
    return `${Number(match[3])} ${months[Number(match[2]) - 1]} ${match[1]} · ${match[4]}:${match[5]}`;
  };

  // What a key press means for the search box; `open` is whether the box is showing.
  const searchKeyAction = (event, open) => {
    if ((event.metaKey || event.ctrlKey) && String(event.key).toLowerCase() === "k") return "open";
    if (!open) return null;
    if (event.key === "Escape") return "close";
    if (event.key === "ArrowDown") return "next";
    if (event.key === "ArrowUp") return "previous";
    if (event.key === "Enter") return "enter";
    return null;
  };

  const ICONS = {
    call: '<path d="M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a2 2 0 0 1-2 2A16 16 0 0 1 3 6a2 2 0 0 1 2-2z"></path>',
    meeting: '<rect x="3" y="6" width="13" height="12" rx="2"></rect><path d="M16 10l5-3v10l-5-3z"></path>',
    self: '<rect x="9" y="3" width="6" height="11" rx="3"></rect><path d="M5 11a7 7 0 0 0 14 0M12 18v3"></path>',
  };
  // Only the newest request may render; invalidate() drops every outstanding one.
  const latestOnly = () => {
    let generation = 0;
    return { begin: () => ++generation, isCurrent: (token) => token === generation, invalidate: () => { generation += 1; } };
  };
  const typeIcon = (type) => {
    const icon = mk("span", "type-icon");
    icon.innerHTML = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[type] || ICONS.meeting}</svg>`;
    return icon;
  };
  const etaText = (progress, t) => {
    const minutes = progress?.minutes_left;
    if (typeof minutes !== "number") return "";
    return minutes < 1 ? t("recorder.progress_eta_lt_min") : t("recorder.progress_eta", { minutes });
  };
  const paintProgress = (box, progress, t) => {
    const fraction = progress?.fraction;
    box.hidden = typeof fraction !== "number";
    if (box.hidden) return;
    box.textContent = "";
    const bar = mk("span", "progress-bar");
    const fill = mk("span", "progress-fill");
    fill.style.width = Math.round(Math.min(Math.max(fraction, 0), 1) * 100) + "%";
    bar.append(fill);
    box.append(bar, mk("span", "progress-eta", etaText(progress, t)));
  };
  if (typeof window !== "undefined") {
    window.OnCueAppMenu = { formatDuration, formatDate, searchKeyAction, latestOnly, typeIcon, etaText, paintProgress, setCount: () => {} };
  }

  const mk = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const lib = (key, params) => window.t(`library.${key}`, params);

  const loadEntitlements = async () => {
    // Fail-closed: a failed or malformed read never unlocks a Pro item.
    try {
      const response = await fetch("/api/entitlements");
      if (!response.ok) return { pro: false, features: [] };
      const data = await response.json();
      if (!data || data.pro !== true || !Array.isArray(data.features)) return { pro: false, features: [] };
      return { pro: true, features: data.features };
    } catch (error) {
      return { pro: false, features: [] };
    }
  };

  const closePopover = () => document.querySelectorAll(".pro-popover").forEach((node) => node.remove());

  const showPopover = (item, tr, featureKey) => {
    closePopover();
    const box = mk("div", "pro-popover");
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", tr(`${featureKey}_title`));
    box.append(mk("p", "pro-popover-desc", tr(`${featureKey}_desc`)), mk("p", "pro-popover-label", tr("available_in_pro")));
    const link = mk("a", "pro-popover-link", UPGRADE_URL.replace(/^https?:\/\//, ""));
    link.href = UPGRADE_URL;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    const close = mk("button", "pro-popover-close", "×");
    close.type = "button";
    close.setAttribute("aria-label", tr("close"));
    close.addEventListener("click", closePopover);
    box.append(link, close);
    document.body.append(box);
    const rect = item.getBoundingClientRect();
    const { width, height } = box.getBoundingClientRect();
    box.style.left = `${Math.max(12, Math.min(rect.right + 8, window.innerWidth - width - 12))}px`;
    box.style.top = `${Math.max(12, Math.min(rect.top, window.innerHeight - height - 12))}px`;
  };

  const setStatus = (statusEl, text, failed) => {
    statusEl.textContent = text;
    statusEl.classList.toggle("is-error", !!failed);
  };

  const checkUpdate = async (button, statusEl) => {
    button.disabled = true;
    setStatus(statusEl, lib("update_checking"), false);
    try {
      const response = await fetch("/api/update-check");
      if (!response.ok) throw new Error(String(response.status));
      const data = await response.json();
      if (!data || data.error) throw new Error((data && data.error && data.error.message) || lib("update_unreachable"));
      if (data.update_available === false && data.current_version) {
        setStatus(statusEl, lib("update_latest", { version: data.current_version }), false);
      } else if (data.update_available === true && data.latest_version) {
        setStatus(statusEl, lib("update_available", { version: data.latest_version }), false);
      } else {
        throw new Error(lib("update_invalid_response"));
      }
    } catch (error) {
      setStatus(statusEl, lib("update_error", { message: (error && error.message) || lib("update_unreachable") }), true);
    } finally {
      button.disabled = false;
    }
  };

  // Trash entry at the bottom of the menu, with the number of items. The library page
  // opens its trash view on the "oncue-open-trash" event; other pages go to /#trash.
  const trashItem = (tr) => {
    const item = mk("button", "app-menu-item app-menu-trash", tr("trash"));
    item.type = "button";
    const count = mk("span", "app-menu-count", "");
    item.append(count);
    const refresh = async () => {
      try {
        const response = await fetch("/api/trash");
        if (!response.ok) return;
        count.textContent = `(${(await response.json()).count})`;
      } catch (e) { /* keep the last count */ }
    };
    item.addEventListener("click", () => {
      if (window.location.pathname === "/") window.dispatchEvent(new Event("oncue-open-trash"));
      else window.location.assign("/#trash");
    });
    window.addEventListener("oncue-trash-changed", refresh);
    refresh();
    return item;
  };

  // Cmd+K search over titles and transcripts (GET /api/sessions?q=, local only).
  let searchBox = null;
  let searchTimer = null;
  const searchRequests = latestOnly();
  const closeSearch = () => {
    clearTimeout(searchTimer);
    searchRequests.invalidate();
    if (searchBox) searchBox.remove();
    searchBox = null;
  };
  const openResult = (row) => {
    const detail = { id: row.id, line: row.match ? row.match.line_no : null };
    closeSearch();
    const handled = !document.dispatchEvent(new CustomEvent("oncue-open-recording", { detail, cancelable: true }));
    if (handled) return;
    window.location.assign(`/#open=${encodeURIComponent(detail.id)}${detail.line === null ? "" : `&line=${detail.line}`}`);
  };
  const runSearch = async (query, list) => {
    const token = searchRequests.begin();
    list.replaceChildren();
    if (!query.trim()) return;
    let rows;
    try {
      const response = await fetch(`/api/sessions?q=${encodeURIComponent(query.trim())}`);
      if (!response.ok) throw new Error(String(response.status));
      rows = (await response.json()).sessions;
    } catch (error) {
      if (searchRequests.isCurrent(token)) list.append(mk("li", "search-note", lib("search_failed")));
      return;
    }
    if (!searchRequests.isCurrent(token)) return;
    if (!searchBox || rows.length === 0) {
      if (searchBox) list.append(mk("li", "search-note", lib("search_empty")));
      return;
    }
    const months = lib("months_short").split(" ");
    for (const row of rows) {
      const item = mk("li");
      const button = mk("button", "search-result");
      button.type = "button";
      button.append(mk("span", "search-result-title", row.title), mk("span", "search-result-date", formatDate(row.started, months)));
      if (row.match) button.append(mk("span", "search-result-line", row.match.line));
      button.addEventListener("click", () => openResult(row));
      item.append(button);
      list.append(item);
    }
  };
  const openSearch = () => {
    if (searchBox) return;
    searchBox = mk("div", "search-overlay");
    searchBox.setAttribute("role", "dialog");
    searchBox.setAttribute("aria-label", lib("search"));
    const panel = mk("div", "search-panel");
    const input = mk("input", "search-input");
    input.type = "search";
    input.placeholder = lib("search_placeholder");
    input.setAttribute("aria-label", lib("search"));
    const list = mk("ul", "search-results");
    input.addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchRequests.invalidate();
      searchTimer = setTimeout(() => runSearch(input.value, list), 200);
    });
    panel.addEventListener("keydown", (event) => {
      const action = searchKeyAction(event, true);
      const buttons = [...list.querySelectorAll(".search-result")];
      const at = buttons.indexOf(document.activeElement);
      if (action === "close") {
        input.value = "";
        closeSearch();
      } else if (action === "next" || action === "previous") {
        event.preventDefault();
        const target = action === "next" ? buttons[at + 1] : buttons[at - 1];
        if (target) target.focus();
        else if (action === "previous") input.focus();
      } else if (action === "enter" && at === -1 && buttons.length) {
        event.preventDefault();
        buttons[0].click();
      }
    });
    searchBox.addEventListener("click", (event) => {
      if (event.target === searchBox) closeSearch();
    });
    panel.append(input, list);
    searchBox.append(panel);
    document.body.append(searchBox);
    input.focus();
  };

  // The app shell's Cmd+K: the same path as the key handler below.
  window.oncueShellFocusSearch = () => {
    openSearch();
    return true;
  };

  const render = async (nav) => {
    const tr = (key, params) => window.t(`menu.${key}`, params);
    const coachButton = document.getElementById("coach-btn");
    const updateButton = document.getElementById("update-btn");
    const config = await (window.__configPromise || Promise.resolve({})).catch(() => ({}));
    const entitlements = await loadEntitlements();
    const statusEl = mk("div", "app-menu-status");
    statusEl.setAttribute("role", "status");

    const brand = mk("div", "app-menu-brand");
    const mark = mk("img");
    mark.src = "/assets/oncue-mark.svg";
    mark.alt = "OnCue";
    brand.append(mark, mk("span", "", "OnCue"));
    const recordings = mk("a", "app-menu-item is-active", tr("recordings"));
    recordings.href = "/";
    if (window.location.pathname === "/") recordings.setAttribute("aria-current", "page");
    const count = mk("span", "app-menu-count");
    recordings.append(count);
    const search = mk("button", "app-menu-item", lib("search"));
    search.type = "button";
    search.append(mk("span", "app-menu-hint", "⌘K"));
    search.addEventListener("click", () => openSearch());
    nav.replaceChildren(brand, recordings, search);
    window.OnCueAppMenu.setCount = (n) => { count.textContent = String(n); };
    fetch("/api/sessions").then((r) => (r.ok ? r.json() : null)).then((data) => {
      if (data && Array.isArray(data.sessions)) window.OnCueAppMenu.setCount(data.sessions.length);
    }).catch(() => {}); // vnx-silent-except: the count is decoration; the list page shows its own failure

    if (coachButton) {
      coachButton.className = "app-menu-item";
      nav.append(coachButton);
    }
    const coachLink = document.getElementById("coach-open");
    if (coachLink) {
      coachLink.className = "app-menu-item";
      nav.append(coachLink);
    }

    const settings = mk("button", "app-menu-item", tr("settings"));
    settings.type = "button";
    settings.addEventListener("click", () => window.OnCueSettings && window.OnCueSettings.open(settings));
    nav.append(settings);
    if (updateButton) {
      updateButton.className = "app-menu-item";
      nav.append(updateButton);
    } else {
      const check = mk("button", "app-menu-item", lib("update_button"));
      check.type = "button";
      check.addEventListener("click", () => checkUpdate(check, statusEl));
      nav.append(check);
    }

    nav.append(mk("div", "app-menu-heading", tr("pro")));
    for (const feature of PRO_ITEMS) {
      const granted = entitlements.pro && entitlements.features.includes(feature.id);
      const item = mk(granted ? "div" : "button", "app-menu-item", tr(`${feature.key}_title`));
      item.dataset.feature = feature.id;
      if (granted) {
        item.classList.add("has-where");
        item.append(mk("span", "app-menu-where", tr(`${feature.key}_where`)));
      } else {
        item.type = "button";
        const lock = mk("span", "app-menu-lock");
        lock.innerHTML = LOCK_SVG;
        item.append(lock);
        item.addEventListener("click", () => showPopover(item, tr, feature.key));
      }
      nav.append(item);
    }
    nav.append(trashItem(tr));
    nav.append(statusEl);
  };

  const mount = () => {
    const nav = document.getElementById("app-menu");
    if (!nav) return;
    const ready = (window.OnCueI18n && window.OnCueI18n.ready) || Promise.resolve();
    ready.then(() => render(nav)).catch(() => render(nav));
  };
  if (typeof document !== "undefined") {
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", mount);
    else mount();
    document.addEventListener("click", (event) => {
      if (event.target.closest && !event.target.closest(".pro-popover") && !event.target.closest("[data-feature]")) closePopover();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") closePopover();
      if (searchKeyAction(event, !!searchBox) === "open") {
        event.preventDefault();
        openSearch();
      }
    });
  }
})();
