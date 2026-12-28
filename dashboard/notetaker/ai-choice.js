/* The AI service choice at the start of a recording (library, bar and recorder).
 * Lists the register from /api/settings/ai-services plus "None", the default preselected. The start message
 * gets an ai_service field only once the user touched the selection: null for "None", a service id otherwise.
 * No list (a failed request) means no field: the recording follows the default, as before. A failed first read
 * keeps the choice hidden, but the same two triggers as the refresh (oncue-ai-services-changed and window focus)
 * retry it; the first successful read builds the list once, later triggers only refresh it. */
(() => {
  const mount = async (host, t, { inlineNote = true, visibleLabel = false, shortNone = false } = {}) => {
    const read = async () => {
      try {
        const response = await fetch("/api/settings/ai-services");
        const data = response.ok ? await response.json() : null;
        const valid = data && Array.isArray(data.services) && (data.default === null || typeof data.default === "string");
        return valid ? data : null;
      } catch (error) {
        return null;
      }
    };
    // No list exists until a read succeeded: extra() then returns {} and the recording follows the default.
    let select = null;
    let building = false;
    // Once the user changed the selection the choice is explicit: every start sends it, also when it equals the
    // preselection again. An untouched list sends nothing and follows the stored default.
    let touched = false;
    // A narrow host (the bar) shows a short "None" and keeps the full words as title and accessible name. The
    // select's title follows the selection, so a cut-off service name can still be read.
    const describe = () => {
      if (!shortNone || !select) return;
      const chosen = [...select.children].find((node) => node.value === select.value);
      select.setAttribute("title", `${chosen?.title || chosen?.textContent || ""}. ${t("recorder.ai_choice_note")}`);
    };
    const fill = (listing) => {
      select.replaceChildren();
      const option = (value, text) => {
        const node = document.createElement("option");
        node.value = value;
        node.textContent = text;
        select.append(node);
        return node;
      };
      const none = option("", t(shortNone ? "recorder.ai_choice_none_short" : "recorder.ai_choice_none"));
      if (shortNone) {
        none.title = t("recorder.ai_choice_none");
        none.setAttribute("aria-label", t("recorder.ai_choice_none"));
      }
      for (const service of listing.services) option(service.id, `${service.label} · ${t(`recorder.ai_tier_${service.tier}`)}`);
      const known = listing.default !== null && listing.services.some((service) => service.id === listing.default);
      select.value = known ? listing.default : "";
      describe();
    };
    const build = async (listing) => {
      building = true;
      try {
        if (window.OnCueI18n) await window.OnCueI18n.ready;
        const created = document.createElement("select");
        created.setAttribute("aria-label", t("recorder.ai_choice_label"));
        created.addEventListener("change", () => { touched = true; describe(); });
        select = created;
        fill(listing);
        if (visibleLabel) {
          // Compact form: a short visible label in front of the select, the note moves into the tooltip.
          const label = document.createElement("label");
          label.className = "ai-choice-label";
          const text = document.createElement("span");
          text.textContent = t("recorder.ai_choice_short");
          label.append(text, select);
          host.replaceChildren(label);
        } else host.replaceChildren(select);
        if (inlineNote && !visibleLabel) {
          const note = document.createElement("span");
          note.className = "hint";
          note.textContent = t("recorder.ai_choice_note");
          host.append(note);
        } else {
          select.setAttribute("title", t("recorder.ai_choice_note"));
          describe();
        }
        host.hidden = false;
      } finally {
        building = false;
      }
    };
    // The stored default can change in the AI tab (this page, or the settings window): an untouched list re-reads it.
    // A failed read keeps the list as it is; a touched list is never replaced. Without a list yet, a successful
    // read builds it (once).
    const refresh = async () => {
      if (touched || building) return;
      const fresh = await read();
      if (!fresh || touched || building) return;
      if (select) fill(fresh);
      else await build(fresh);
    };
    const first = await read();
    if (first) await build(first);
    else host.hidden = true;
    window.addEventListener("oncue-ai-services-changed", refresh);
    window.addEventListener("focus", refresh);
    return { extra: () => (select && touched ? { ai_service: select.value === "" ? null : select.value } : {}) };
  };
  window.OnCueAiChoice = { mount };
})();
