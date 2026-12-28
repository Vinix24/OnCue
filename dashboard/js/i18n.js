// Vanilla-JS i18n mechanism mirroring oncue.core.i18n:
// dotted-key catalog resolution with {name} interpolation, falling back to
// the default language (en) when a key or catalog is missing. No build step:
// catalogs are plain JSON files under dashboard/i18n/, served by the same
// static mount as the rest of the dashboard.
//
// Active language comes from the shared /api/config fetch (window.__configPromise,
// set up in index.html) so the dashboard always mirrors the backend LANGUAGE
// env var instead of tracking a second config source. nl remains a fully
// supported first-class toggle -- the default/fallback language is en.
(() => {
const DEFAULT_LANGUAGE = "en";
const catalogPath = (lang) => `i18n/${lang}.json`;

const catalogs = {};
let activeLang = DEFAULT_LANGUAGE;

const fetchCatalog = async (lang) => {
  try {
    const response = await fetch(catalogPath(lang));
    if (!response.ok) {
      return {};
    }
    const data = await response.json();
    return data && typeof data === "object" ? data : {};
  } catch (error) {
    console.warn(`i18n: could not load catalog for "${lang}"`, error);
    return {};
  }
};

const resolvePath = (catalog, key) => {
  let node = catalog;
  for (const part of key.split(".")) {
    if (node == null || typeof node !== "object" || !(part in node)) {
      return undefined;
    }
    node = node[part];
  }
  return typeof node === "string" ? node : undefined;
};

const interpolate = (template, params) => {
  if (!params) {
    return template;
  }
  return template.replace(/\{(\w+)\}/g, (match, name) => (
    Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : match
  ));
};

/**
 * Resolve `key` (dotted path, e.g. "coaching.suggestion_empty_state") for the
 * active language, falling back to the default language, then to the key
 * itself. Mirrors oncue.core.i18n.t()'s resolution order.
 */
const t = (key, params) => {
  const active = catalogs[activeLang] || {};
  const fallback = catalogs[DEFAULT_LANGUAGE] || {};
  const value = resolvePath(active, key) ?? resolvePath(fallback, key);
  if (value === undefined) {
    console.warn(`i18n: missing message key "${key}" (lang=${activeLang})`);
    return key;
  }
  return interpolate(value, params);
};

// A refusal code becomes words; a sentence from the server is shown as it is.
const coachReason = (value) => {
  if (!/^[a-z0-9_]+$/.test(value)) return value;
  const key = `coach_reason.${value}`;
  const known = [activeLang, DEFAULT_LANGUAGE].some((lang) => resolvePath(catalogs[lang] || {}, key) !== undefined);
  return t(known ? key : "coach_reason.failed");
};

const applyDataI18n = () => {
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const key = el.getAttribute("data-i18n");
    if (key) {
      el.textContent = t(key);
    }
  });

  document.querySelectorAll("[data-i18n-attr]").forEach((el) => {
    const spec = el.getAttribute("data-i18n-attr") || "";
    spec.split(",").forEach((pair) => {
      const separatorIndex = pair.indexOf(":");
      if (separatorIndex === -1) {
        return;
      }
      const attr = pair.slice(0, separatorIndex).trim();
      const key = pair.slice(separatorIndex + 1).trim();
      if (attr && key) {
        el.setAttribute(attr, t(key));
      }
    });
  });
};

const resolveActiveLanguage = async () => {
  try {
    config = await (window.__configPromise || Promise.resolve({}));
    const lang = config && typeof config.language === "string" ? config.language.trim().toLowerCase() : "";
    return lang || DEFAULT_LANGUAGE;
  } catch (error) {
    return DEFAULT_LANGUAGE;
  }
};

let config = {};
let serverLanguage;
const preferredLanguage = (languages, supported) => {
  for (const language of languages || []) {
    const code = language.toLowerCase().split("-")[0];
    if (supported.some(item => item.code === code)) return code;
  }
  return DEFAULT_LANGUAGE;
};
const useLanguage = async (code) => {
  if (!catalogs[code]) catalogs[code] = await fetchCatalog(code);
  activeLang = code;
  document.documentElement.lang = code;
  applyDataI18n();
};
const saveLanguage = async (code, spoken = false) => {
  const response = await fetch("/api/settings/language", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ [spoken ? "call_language" : "language"]: code }),
  });
  if (!response.ok || (await response.json()).ok !== true) throw new Error(t("settings.save_failed"));
  if (spoken) config.call_language = code;
  else {
    config.language_selected = true;
    config.language = serverLanguage = code;
    await useLanguage(code);
  }
};
const prepareFirstStart = async () => {
  if (config.language_selected !== true) {
    await useLanguage(preferredLanguage(window.navigator?.languages, config.supported_languages || []));
  }
};
const languagePicker = (spoken = false, onChange = () => location.reload()) => {
  const label = document.createElement("label");
  label.className = "st-field";
  label.textContent = t(spoken ? "settings.call_language_label" : "settings.language_label");
  const select = document.createElement("select");
  const status = document.createElement("span");
  status.setAttribute("role", "status");
  const options = [...(config.supported_languages || [])];
  if (spoken) options.unshift({ code: "", native_name: t("settings.language_auto") });
  for (const item of options) {
    const option = document.createElement("option");
    option.value = item.code;
    option.textContent = item.native_name + (item.beta ? ` (${t("settings.language_beta")})` : "");
    select.append(option);
  }
  let previous = spoken ? config.call_language || "" : activeLang;
  select.value = previous;
  select.addEventListener("change", async () => {
    select.disabled = true;
    try {
      await saveLanguage(select.value, spoken);
      previous = select.value;
      status.textContent = t("settings.saved");
      onChange();
    } catch (error) {
      select.value = previous;
      status.textContent = t("settings.save_failed");
    } finally { select.disabled = false; }
  });
  label.append(select, status);
  return label;
};

const whenDomReady = () => new Promise((resolve) => {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", resolve, { once: true });
  } else {
    resolve();
  }
});

// Resolved once the active language + catalogs are loaded and data-i18n /
// data-i18n-attr elements have been translated. Future callers that need
// t() before the DOM is hydrated should `await window.OnCueI18n.ready`.
const ready = (async () => {
  activeLang = serverLanguage = await resolveActiveLanguage();
  catalogs[DEFAULT_LANGUAGE] = await fetchCatalog(DEFAULT_LANGUAGE);
  catalogs[activeLang] = activeLang === DEFAULT_LANGUAGE
    ? catalogs[DEFAULT_LANGUAGE]
    : await fetchCatalog(activeLang);
  await whenDomReady();
  document.documentElement.lang = activeLang;
  applyDataI18n();
  // Polling also reaches separate native windows that do not share browser storage.
  setInterval(async () => {
    try {
      const response = await fetch("/api/config");
      if (!response.ok) return;
      const fresh = await response.json();
      if (typeof fresh.language === "string" && fresh.language !== serverLanguage) location.reload();
    } catch (error) { console.warn("i18n: language refresh failed", error); }
  }, 3000);
})();

window.OnCueI18n = { t, coachReason, applyDataI18n, ready, DEFAULT_LANGUAGE, preferredLanguage, prepareFirstStart, languagePicker,
  saveLanguage, persistLanguage: () => saveLanguage(activeLang) };
window.t = t;
})();
