// First-start wizard on the notetaker start page: privacy, a voice test that
// also raises the macOS prompts, an optional AI service, done. Vanilla JS.
(() => {
  const standalone = document.body.dataset.standalone === "true";
  const permissionStep = standalone && window.oncueShell ? 1 : 0;
  let microphone = "unknown";
  let systemAudio = "unknown", audioDeferred = false, probingAudio = false, audioChecked = false;
  let permissionTimer = null, refreshingPermissions = false, audioRecheck = false;
  const API = "/api/first-start";
  const t = (key, params) => window.t("first_start." + key, params);
  const FIX = {
    mic_denied: { key: "fix_mic_denied", pane: "microphone" },
    mic_silent: { key: "fix_mic_silent", pane: "microphone" },
    mic_failed: { key: "fix_mic_failed" },
    tap_failed: { key: "fix_tap_failed", pane: "system_audio" },
    model_failed: { key: "fix_model_failed" },
    empty_transcript: { key: "fix_empty_transcript" },
    transcribe_failed: { key: "fix_transcribe_failed" },
  };
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  };
  // One request path: a refused connection or non-OK answer is a result, never a throw.
  const request = async (path, options) => {
    let response;
    try { response = await fetch(path, options); } catch (error) {
      console.warn("[first-start] request failed", path, error);
      return { ok: false, data: {} };
    }
    let data = null; try { data = await response.json(); } catch (error) { console.warn("[first-start] unreadable body", path, error); }
    // A non-object body is not evidence of success: the callers only see data when ok.
    const ok = response.ok === true && typeof data === "object" && data !== null && !Array.isArray(data); if (!ok) console.warn("[first-start] request rejected", path, response.status);
    return { ok, data: ok ? data : {} };
  };
  const post = (path, body) => request(API + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  const dispatch = (name, detail) => window.dispatchEvent(new CustomEvent(name, { detail }));

  let overlay = null;
  let card = null;
  let step = 1;
  let complete = false;
  let preflight = null;
  let voice = { status: "idle", text: "", fix: null, model: null };
  let voiceRun = 0;
  let pendingRecord = null;
  let modelTimer = null;
  let saveTimer = null;
  let socket = null;

  function build() {
    overlay = el(standalone ? "main" : "div", standalone ? "fs-standalone" : "fs-overlay");
    overlay.id = "first-start-overlay";
    if (!standalone) {
      overlay.setAttribute("role", "dialog");
      overlay.setAttribute("aria-modal", "true");
    }
    overlay.hidden = true;
    card = el("div", "fs-card");
    overlay.append(card);
    document.body.append(overlay);
    document.getElementById("setup-again")?.addEventListener("click", (event) => {
      event.preventDefault();
      restart();
    });
  }

  // Audit before the card opens; a failed write opens a retry card, never the wizard.
  async function restart() {
    const result = await post("/restart").catch(() => null);
    if (result && result.ok) open();
    else showSaveError(restart);
  }

  function showSaveError(onRetry) {
    stopPermissionPolling();
    voiceRun += 1;
    overlay.hidden = false;
    if (!standalone) document.querySelector("main")?.setAttribute("inert", "");
    card.replaceChildren();
    const body = el("div", "fs-body fade");
    card.append(brand(), body);
    body.append(el("p", "fs-fix", t("save_step_failed")));
    card.append(footer(t("try_again"), onRetry));
  }

  function brand() {
    const wrap = el("div", "fs-brand");
    const mark = el("img", "fs-brand-mark");
    // The mark is an <img> on purpose: the logo PR replaces the SVG file itself.
    mark.src = "/assets/oncue-mark.svg";
    mark.alt = "";
    wrap.append(mark, el("span", "fs-brand-name", "OnCue"));
    return wrap;
  }

  const checkIcon = () => window.OnCueProviderForm.checkIcon();

  function okRow(text) {
    const row = el("div", "fs-ok");
    row.append(checkIcon(), el("span", null, text));
    return row;
  }

  function footer(primaryLabel, onPrimary, opts = {}) {
    const bar = el("div", "fs-footer");
    const secondary = el("div", "fs-secondary");
    if (opts.secondaryLabel) {
      const link = el("button", "fs-action", opts.secondaryLabel);
      link.type = "button";
      link.addEventListener("click", opts.onSecondary);
      secondary.append(link);
    }
    const primary = el("button", "fs-primary", primaryLabel);
    primary.type = "button";
    primary.disabled = !!opts.disabled;
    primary.addEventListener("click", onPrimary);
    bar.append(secondary, primary);
    return bar;
  }

  function render() {
    if (step !== 2) stopPermissionPolling();
    card.replaceChildren();
    const dots = el("div", "fs-dots");
    dots.setAttribute("role", "img");
    dots.setAttribute("aria-label", t("step_aria", { current: step, total: 4 + permissionStep }));
    for (let index = 1; index <= 4 + permissionStep; index += 1) dots.append(el("span", "fs-dot" + (index <= step ? " on" : "")));
    const body = el("div", "fs-body fade");
    card.append(brand(), dots, body);
    const pages = [renderPrivacy, ...(permissionStep ? [renderPermissions] : []), renderVoice, renderSummary, renderDone];
    pages[step - 1](body);
    if (step === 2 + permissionStep && voice.status === "idle") {
      setTimeout(() => { if (step === 2 + permissionStep && voice.status === "idle") startVoice(); }, 0);
    }
  }

  function renderPrivacy(body) {
    if (window.OnCueI18n.languagePicker) body.append(window.OnCueI18n.languagePicker(false, render));
    body.append(el("h1", "fs-title", t("privacy_title")));
    const lines = el("ul", "fs-lines");
    for (const key of ["privacy_local", "privacy_ai", "privacy_consent"]) lines.append(el("li", null, t(key)));
    body.append(lines);
    const label = el("label", "fs-check");
    const box = el("input");
    box.type = "checkbox";
    const words = el("span");
    const link = el("a", null, t("privacy_link"));
    link.href = "https://github.com/Vinix24/OnCue/blob/main/docs/PRIVACY.md";
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    words.append(document.createTextNode(t("privacy_agree_before")), link, document.createTextNode(t("privacy_agree_after")));
    label.append(box, words);
    const message = el("p", "fs-message");
    body.append(label, message);
    const button = el("button", "fs-primary", t("continue"));
    button.type = "button";
    button.disabled = true;
    box.addEventListener("change", () => { button.disabled = !box.checked; });
    button.addEventListener("click", async () => {
      button.disabled = true;
      // A refused connection is not an answer: the step stays unrecorded and
      // the button must be usable again with the card's own sentence.
      const result = await post("/privacy").catch(() => null);
      if (!result || !result.ok) {
        message.textContent = (result && result.data.detail) || t("save_step_failed");
        button.textContent = t("try_again");
        button.disabled = false;
        return;
      }
      setStep(2);
    });
    const bar = el("div", "fs-footer");
    bar.append(el("div", "fs-secondary"), button);
    card.append(bar);
  }

  // Only the actions that make sense for a state show. An unreadable state is not
  // "granted": it keeps the ways to repair and re-read.
  const MIC_ACTIONS = { granted: [], notDetermined: ["ask"], denied: ["settings", "retry"], restricted: ["settings", "retry"], unknown: ["settings", "retry"] };

  function focusFirstAction() {
    [...card.querySelectorAll("button")].find((button) => !button.disabled && !button.hidden)?.focus();
  }
  // A hidden button cannot keep the focus.
  function keepFocus() {
    const active = document.activeElement;
    if (active && active.hidden && [...card.querySelectorAll("button")].includes(active)) focusFirstAction();
  }

  // pending: a bridge call is under way, so the buttons stay as they are until it answers.
  function updatePermissions(snapshot, pending = false) {
    microphone = ["notDetermined", "granted", "denied", "restricted"].includes(snapshot?.microphone) ? snapshot.microphone : "unknown";
    const status = document.getElementById("fs-microphone");
    if (status) { status.dataset.state = microphone; status.textContent = t("mic_" + microphone); }
    const ask = document.getElementById("fs-mic-ask");
    if (ask) ask.disabled = microphone !== "notDetermined";
    if (pending || !status) return;
    for (const button of status.parentNode.querySelectorAll("button")) button.hidden = !MIC_ACTIONS[microphone].includes(button.dataset.action);
    updateContinue();
    keepFocus();
  }

  async function permissionCall(method, ...args) {
    updatePermissions(null, true);
    try {
      let snapshot = await window.oncueShell[method](...args);
      if (method === "openSettings") snapshot = await window.oncueShell.getPermissions();
      updatePermissions(snapshot);
    } catch (error) { updatePermissions(null); console.warn("[permissions] bridge failed", error); }
  }

  // Only two proven grants open Continue; Skip is the way past everything else.
  function updateContinue() {
    const next = document.getElementById("fs-permissions-continue");
    if (next) next.disabled = probingAudio || audioDeferred || microphone !== "granted" || systemAudio !== "granted";
  }

  function updateSystemAudio(status) {
    systemAudio = ["granted", "denied", "deferred", "busy", "muted"].includes(status) ? status : "unknown";
    const row = document.getElementById("fs-system-audio");
    // A muted Mac keeps its sentence during a retry, so the row does not flip every poll.
    const checking = (probingAudio && systemAudio !== "muted") || audioDeferred;
    const key = checking ? "system_audio_checking" : !audioChecked ? "system_audio_unchecked"
      : systemAudio === "denied" ? "fix_tap_failed" : "system_audio_" + (systemAudio === "busy" ? "deferred" : systemAudio);
    if (row) { row.dataset.state = checking ? "checking" : systemAudio; if (row.textContent !== t(key)) row.textContent = t(key); }
    const button = document.getElementById("fs-audio-check");
    if (button) { button.disabled = probingAudio; button.textContent = t(audioChecked ? "try_again" : "system_audio_check"); }
    updateContinue();
    const granted = !checking && systemAudio === "granted";
    if (button) button.hidden = granted;
    const settings = document.getElementById("fs-audio-settings");
    if (settings) settings.hidden = !audioChecked || checking || granted;
    if (button && !probingAudio) keepFocus();
  }

  // A blocked web view can leave resume() pending for good.
  function resumeInTime(audio) {
    let timer;
    const late = new Promise((resolve) => { timer = setTimeout(() => resolve(false), 2000); });
    return Promise.race([audio.resume().then(() => true), late]).finally(() => clearTimeout(timer));
  }

  async function checkSystemAudio() {
    if (probingAudio || !permissionsVisible()) return;
    probingAudio = true; audioChecked = true; audioDeferred = false;
    updateSystemAudio(systemAudio);
    let audio;
    try {
      const runtime = await request("/status");
      if (!permissionsVisible()) return;
      if (runtime.ok && runtime.data.phase === "recording") { audioDeferred = true; return; }
      // Only a known non-recording phase permits a tone and probe. The endpoint
      // also owns the capture lock, covering a recording that starts after this read.
      if (!runtime.ok || !["idle", "transcribing", "ready", "failed"].includes(runtime.data.phase) || pendingRecord) { updateSystemAudio("unknown"); return; }
      const output = await request("/api/permissions/system-audio/output");
      if (!permissionsVisible()) return;
      if (output.ok && output.data.muted === true) { updateSystemAudio("muted"); return; }
      if (systemAudio === "muted") updateSystemAudio("unknown");
      audio = new window.AudioContext();
      const resumed = await resumeInTime(audio);
      if (!resumed || !permissionsVisible()) {
        if (!resumed) updateSystemAudio("unknown");
        await audio.close(); return;
      }
      const tone = audio.createOscillator(), gain = audio.createGain();
      gain.gain.value = 0.02; tone.connect(gain); gain.connect(audio.destination);
      tone.onended = () => audio.close().catch(error => console.warn("[permissions] tone cleanup failed", error));
      tone.start(); tone.stop(audio.currentTime + 1);
      const result = await request("/api/permissions/system-audio/probe", { method: "POST" });
      audioDeferred = result.ok && ["deferred", "busy"].includes(result.data.status);
      if (!audioDeferred) updateSystemAudio(result.ok ? result.data.status : "unknown");
    } catch (error) {
      updateSystemAudio("unknown"); console.warn("[permissions] tone failed", error);
      if (audio) await audio.close().catch(error => console.warn("[permissions] tone cleanup failed", error));
    } finally { probingAudio = false; updateSystemAudio(systemAudio); }
  }

  const permissionsVisible = () => permissionStep && !document.hidden && overlay && !overlay.hidden && step === 2 && document.getElementById("fs-system-audio");
  function stopPermissionPolling() {
    if (permissionTimer !== null) clearInterval(permissionTimer);
    permissionTimer = null;
  }
  async function recheckPermissions(checkAudio = false) {
    if (!permissionsVisible()) return;
    if (refreshingPermissions) { audioRecheck = audioRecheck || checkAudio; return; }
    refreshingPermissions = true;
    try { await Promise.all([permissionCall("getPermissions"), checkAudio && audioChecked ? checkSystemAudio() : Promise.resolve()]); }
    finally { refreshingPermissions = false; }
    if (audioRecheck) { audioRecheck = false; await recheckPermissions(true); }
  }
  function watchPermissions(event) {
    if (!permissionsVisible()) { stopPermissionPolling(); return; }
    if (permissionTimer === null) permissionTimer = setInterval(() => recheckPermissions(systemAudio === "muted" && !audioDeferred), 5000);
    // Only the native activation relay and a muted Mac replay the check automatically.
    recheckPermissions(event?.type === "oncue-activated");
  }

  function renderPermissions(body) {
    body.append(el("h1", "fs-title", t("mic_title")), el("p", "fs-text", t("sound_test_intro")));
    const row = el("div", "fs-perm");
    row.setAttribute("role", "group");
    row.setAttribute("aria-label", t("mic_title"));
    const status = el("p", "fs-permission");
    status.id = "fs-microphone";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    const actions = el("div", "fs-actions");
    for (const [action, label, method, args] of [["ask", "mic_ask", "requestMicrophone", []], ["settings", "mic_settings", "openSettings", ["microphone"]], ["retry", "try_again", "getPermissions", []]]) {
      const button = el("button", "fs-action", t(label));
      button.type = "button";
      button.dataset.action = action;
      if (action === "ask") button.id = "fs-mic-ask";
      button.addEventListener("click", async () => {
        await permissionCall(method, ...args);
        if (action === "ask" && microphone === "granted") await checkSystemAudio();
      });
      actions.append(button);
    }
    row.append(status, actions);
    body.append(row);
    const audioRow = el("div", "fs-perm"), audioStatus = el("p", "fs-permission"), audioActions = el("div", "fs-actions");
    audioRow.setAttribute("role", "group"); audioRow.setAttribute("aria-label", t("system_audio_check"));
    audioStatus.id = "fs-system-audio"; audioStatus.setAttribute("role", "status"); audioStatus.setAttribute("aria-live", "polite");
    const check = el("button", "fs-action"), settings = el("button", "fs-action", t("system_audio_settings"));
    check.id = "fs-audio-check"; settings.id = "fs-audio-settings"; check.type = settings.type = "button";
    check.addEventListener("click", checkSystemAudio);
    settings.addEventListener("click", () => { audioChecked = true; audioDeferred = false; updateSystemAudio("unknown"); permissionCall("openSettings", "system_audio"); });
    audioActions.append(check, settings); audioRow.append(audioStatus, audioActions); body.append(audioRow);
    const bar = footer(t("continue"), () => setStep(3), { secondaryLabel: t("sound_test_skip"), onSecondary: () => setStep(3) });
    bar.querySelector(".fs-primary").id = "fs-permissions-continue";
    card.append(bar);
    updatePermissions({ microphone });
    updateSystemAudio(systemAudio);
    focusFirstAction();
    watchPermissions();
  }

  function statusText() {
    const model = voice.model;
    if (model && model.state === "downloading") {
      const percent = model.total ? Math.floor((100 * model.done) / model.total) : null;
      return percent == null ? t("voice_getting_model_unknown") : t("voice_getting_model", { percent });
    }
    return voice.status === "waiting" ? t("voice_writing") : t("voice_listening");
  }

  // A skipped test keeps no voice sample. The next card only opens once the
  // server confirms the deletion; otherwise the retry card asks again.
  async function skipVoice() {
    const recording = pendingRecord;
    const run = ++voiceRun;
    if (modelTimer) clearTimeout(modelTimer);
    modelTimer = null;
    voice = { status: "skipped", text: "", fix: null, model: null };
    let result = await post("/voice-test/discard");
    if (result.ok && recording) {
      // The first request may have overtaken the recording: delete again once it has ended.
      await recording.catch(() => null); // however it ended, delete again
      result = await post("/voice-test/discard");
    }
    if (run !== voiceRun) return;
    if (!result.ok) { showSaveError(skipVoice); return; }
    setStep(3 + permissionStep);
  }

  function voiceFooter(...args) {
    const bar = footer(...args);
    const skip = el("button", "fs-action", t("voice_skip"));
    skip.type = "button";
    skip.addEventListener("click", skipVoice);
    bar.querySelector(".fs-secondary").append(skip);
    return bar;
  }

  function renderVoice(body) {
    body.append(el("p", "fs-text", t("voice_allow")), el("h1", "fs-title", t("voice_say")));
    if (voice.fix) {
      body.append(el("p", "fs-fix", t(voice.fix.key)));
      const options = { secondaryLabel: voice.fix.pane ? t("open_settings") : null };
      if (voice.fix.pane) options.onSecondary = () => post("/open-settings", { pane: voice.fix.pane });
      card.append(voiceFooter(t("try_again"), retryVoice, options));
      return;
    }
    const meter = el("div", "fs-meter");
    const fill = el("span");
    meter.append(fill);
    const status = el("p", "fs-status");
    status.setAttribute("role", "status");
    body.append(meter, status);
    if (voice.status === "heard") {
      body.append(okRow(t("voice_heard", { text: voice.text })));
      card.append(footer(t("continue"), () => setStep(3 + permissionStep)));
    } else {
      status.textContent = statusText();
      card.append(voiceFooter(t("continue"), () => {}, { disabled: true }));
    }
    if (voice.status === "recording") ensureSocket(fill);
  }

  function renderSummary(body) {
    body.append(el("p", "fs-text", t("summary_text")));
    const form = window.OnCueProviderForm.build(() => {
      // Saved: a check mark for a moment, then card 4 by itself. No extra
      // "not now" click is needed to leave a card the user already finished.
      if (saveTimer) clearTimeout(saveTimer);
      saveTimer = setTimeout(() => { saveTimer = null; if (step === 3 + permissionStep) setStep(4 + permissionStep); }, 900);
    });
    body.append(...form.nodes);
    const options = { secondaryLabel: t("set_up_ai"), onSecondary: form.show };
    card.append(footer(t("not_now"), () => setStep(4 + permissionStep), options));
  }

  function renderDone(body) {
    body.append(el("h1", "fs-title", t("done_title")));
    const finish = async () => {
      try { await window.OnCueI18n.persistLanguage?.(); }
      catch (error) { return showSaveError(finish); }
      const result = await post("/complete");
      // The setup is not complete until its decision is on record.
      if (!result.ok) return showSaveError(finish);
      if (standalone) {
        const saved = await request(API);
        if (!saved.ok || saved.data.complete !== true) return showSaveError(finish);
      }
      complete = true;
      dispatch("oncue-first-start-complete", {});
      if (standalone) await Promise.resolve(window.webkit?.messageHandlers?.oncueShell?.postMessage({ type: "firstStartDone" })).catch(() => showSaveError(finish));
      else hide();
    };
    card.append(footer(t("open"), finish));
  }

  function setStep(next) {
    step = next;
    if (modelTimer) clearTimeout(modelTimer);
    modelTimer = null;
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = null;
    render();
  }

  function ensureSocket(fill) {
    // Rebind every call: a retry rebuilds the meter while the socket stays open.
    if (!socket || socket.readyState > 1) {
      try {
        socket = new WebSocket(`ws://${location.host}/ws`);
      } catch (error) {
        return;
      }
    }
    socket.onmessage = (event) => {
      let message = null;
      try { message = JSON.parse(event.data); } catch (error) { return; }
      if (message.type !== "voice_level" || !fill.isConnected) return;
      fill.style.width = Math.max(0, Math.min(100, ((Number(message.db) + 60) / 60) * 100)) + "%";
    };
  }

  function showFix(reason) {
    voice = { status: "fix", text: "", fix: FIX[reason] || FIX.transcribe_failed, model: null };
    render();
  }

  async function waitForModel(run) {
    // An unreadable model state must not leave the card on "Writing down…".
    const read = await request("/model");
    if (run !== voiceRun) return;
    if (!read.ok) { showFix("model_failed"); return; }
    const model = read.data;
    voice.model = model;
    // Only the text changes: a full render would drop keyboard focus every second.
    const status = card.querySelector(".fs-status");
    const text = statusText();
    // Rewriting the same text would make a screen reader announce it on every poll.
    if (status && status.textContent !== text) status.textContent = text;
    if (model && model.state === "failed") {
      // That endpoint owns the sample delete; returning here left the WAV on disk.
      await post("/voice-test/transcribe");
      if (run !== voiceRun) return;
      showFix("model_failed");
      return;
    }
    if (!model || model.state !== "ready") {
      modelTimer = setTimeout(() => waitForModel(run), 1000);
      return;
    }
    const result = await post("/voice-test/transcribe");
    if (run !== voiceRun) return;
    if (!result.ok) { showFix("transcribe_failed"); return; }
    const data = result.data;
    if (data.status === "model_downloading") { modelTimer = setTimeout(() => waitForModel(run), 1000); return; }
    if (data.status === "ok") {
      voice = { status: "heard", text: data.transcript, fix: null, model: null };
      render();
      return;
    }
    showFix(data.reason || (data.status === "empty" ? "empty_transcript" : "transcribe_failed"));
  }

  // The fix card's "Try again" restarts a failed model download before the
  // voice step runs, so a dropped connection recovers.
  async function retryVoice() {
    if (voice.fix && voice.fix.key === FIX.model_failed.key) {
      const run = ++voiceRun;
      const retried = await request("/model/retry", { method: "POST" });
      if (run !== voiceRun) return;
      if (!retried.ok) { showFix("model_failed"); return; }
    }
    startVoice();
  }

  async function startVoice() {
    const run = ++voiceRun;
    if (modelTimer) clearTimeout(modelTimer);
    voice = { status: "recording", text: "", fix: null, model: null };
    render();
    const recording = post("/voice-test/record");
    pendingRecord = recording;
    const result = await recording;
    if (pendingRecord === recording) pendingRecord = null;
    if (run !== voiceRun) return;
    if (!result.ok) { showFix("mic_failed"); return; }
    if (result.data.status !== "recorded") { showFix(result.data.reason || "mic_failed"); return; }
    voice.status = "waiting";
    render();
    waitForModel(run);
  }

  function hide() {
    stopPermissionPolling();
    overlay.hidden = true;
    if (!standalone) document.querySelector("main")?.removeAttribute("inert");
    if (modelTimer) clearTimeout(modelTimer);
    modelTimer = null;
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = null;
  }

  function open() {
    if (!overlay) return;
    voiceRun += 1;
    systemAudio = "unknown"; audioDeferred = false; audioChecked = false;
    overlay.hidden = false;
    if (!standalone) document.querySelector("main")?.setAttribute("inert", "");
    preflight = Promise.resolve(preflight || post("/preflight").then((result) => result.data).catch(() => null));
    voice = { status: "idle", text: "", fix: null, model: null };
    setStep(1);
    preflight.then((data) => { preflight = data; });
  }

  async function start() {
    if (document.readyState === "loading") {
      await new Promise((resolve) => document.addEventListener("DOMContentLoaded", resolve, { once: true }));
    }
    if (window.OnCueI18n?.ready) await window.OnCueI18n.ready;
    if (permissionStep) {
      for (const event of ["focus", "oncue-activated", "pageshow"]) window.addEventListener(event, watchPermissions);
      document.addEventListener("visibilitychange", watchPermissions);
      window.addEventListener("pagehide", stopPermissionPolling);
      try { window.oncueShell.onPermissions(updatePermissions); permissionCall("getPermissions"); }
      catch (error) { updatePermissions(null); console.warn("[permissions] subscription failed", error); }
    }
    build();
    const state = await request(API);
    complete = state.ok && state.data.complete === true;
    dispatch("oncue-first-start-state", { complete });
    if (!complete) { await window.OnCueI18n.prepareFirstStart?.(); open(); }
    else if (standalone) { overlay.hidden = false; setStep(4 + permissionStep); }
    else hide();
  }

  window.OnCueFirstStart = { start, open, isComplete: () => complete };
  start();
})();
