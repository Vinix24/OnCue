/**
 * Autostart consent prompt: subscribes to /ws/system, shows a non-modal
 * prompt when a meeting app or phone call is detected, and lets the user
 * confirm or decline runtime auto-arm.
 *
 * Detection alone never starts a session — the explicit per-call consent
 * tick (POST /api/autostart/confirm) is the only path to arm. This is a
 * hard product rule (see core/autostart_monitor.py). The prompt also
 * listens on /ws/config for start_call so a call started manually (or by
 * another consent source) cleans up any stale prompt.
 */
(() => {
const DEFAULT_WS_BASE_URL = typeof location !== "undefined" ? `ws://${location.host}` : "ws://localhost:8760";
const getSystemWsUrl = () => `${window.WS_BASE_URL || DEFAULT_WS_BASE_URL}/ws/system`;
const getConfigWsUrl = () => `${window.WS_BASE_URL || DEFAULT_WS_BASE_URL}/ws/config`;

const promptEl = document.getElementById("autostart-consent-prompt");
const processNameEl = document.getElementById("autostart-process-name");
const confirmBtn = document.getElementById("autostart-confirm-btn");
const assistBtn = document.getElementById("autostart-assist-btn");
const declineBtn = document.getElementById("autostart-decline-btn");
const questionEl = document.getElementById("autostart-question");
const outcomeEl = document.getElementById("autostart-outcome");

if (!promptEl) {
  return;
}

let pendingProcess = null;
let pendingPromptId = null;
let offeredLayers = ["notes"];
const NOTES_LAYER = "notes";
const ASSIST_LAYER = "notes_plus_assist";
const answerButtons = () => [confirmBtn, assistBtn, declineBtn].filter(Boolean);

const notifyShell = (pending) => {
  window.webkit?.messageHandlers?.oncueShell?.postMessage({ type: "consentState", pending });
};

const humanizeProcess = (process) => {
  if (!process) {
    return "";
  }
  // avconferenced is the macOS telephony daemon — show a human label
  if (process === "avconferenced") {
    return window.t("autostart.process_phone_call");
  }
  return process;
};

const showPrompt = (promptId, processName, offered) => {
  pendingPromptId = promptId || null;
  pendingProcess = processName;
  offeredLayers = Array.isArray(offered) && offered.length > 0 ? offered : ["notes"];
  // One button per offered layer; through the data-i18n keys, so a later applyDataI18n keeps the text.
  [
    [confirmBtn, "autostart.layer_notes_button"],
    [assistBtn, "autostart.layer_assist_button"],
    [questionEl, "autostart.prompt_prefix_notes"],
  ].forEach(([element, key]) => {
    if (element) {
      element.setAttribute("data-i18n", key);
      element.textContent = window.t(key);
    }
  });
  if (assistBtn) {
    assistBtn.classList.toggle("hidden", !offeredLayers.includes(ASSIST_LAYER));
  }
  if (processNameEl) {
    processNameEl.textContent = humanizeProcess(processName);
  }
  promptEl.classList.remove("hidden");
  if (outcomeEl) {
    outcomeEl.classList.add("hidden");
    outcomeEl.textContent = "";
  }
  answerButtons().forEach((button) => {
    button.disabled = false;
  });
  notifyShell({ prompt_id: pendingPromptId, process: pendingProcess, offered_layers: offeredLayers });
};

const hidePrompt = () => {
  promptEl.classList.add("hidden");
  pendingProcess = null;
  pendingPromptId = null;
  notifyShell(null);
};

const showOutcome = (key, reason) => {
  if (!outcomeEl) {
    return;
  }
  outcomeEl.textContent = window.t(key).replace("{reason}", reason || "");
  outcomeEl.classList.remove("hidden");
  // Auto-dismiss the full prompt after a short read window, unless a newer
  // prompt has replaced the one this outcome belongs to.
  const shownId = pendingPromptId;
  setTimeout(() => {
    if (pendingPromptId === shownId) {
      hidePrompt();
    }
  }, 4000);
};

const postAutostart = async (endpoint, promptId, layer) => {
  await (window.copilotAuthReady || Promise.resolve());
  const headers = { "Content-Type": "application/json" };
  if (typeof window.copilotAuthHeaders === "function") {
    Object.assign(headers, window.copilotAuthHeaders());
  }
  const response = await fetch(endpoint, {
    method: "POST",
    headers,
    body: JSON.stringify(layer ? { prompt_id: promptId, layer } : { prompt_id: promptId }),
  });
  if (!response.ok) {
    const refusal = await response.json().catch(() => null);
    const error = new Error(`${endpoint} POST failed: HTTP ${response.status}`);
    error.detail = refusal && typeof refusal.detail === "string" ? refusal.detail : null;
    throw error;
  }
  return response;
};

const answerYes = async (layer) => {
  if (answerButtons().some((button) => button.disabled)) {
    return;
  }
  answerButtons().forEach((button) => {
    button.disabled = true;
  });
  try {
    // The assistant starts only on an explicit choice of an offered layer.
    const response = await postAutostart("/api/autostart/confirm", pendingPromptId, layer);
    const answer = await response.json().catch(() => null);
    if (answer && answer.layer_refused) {
      showOutcome("autostart.coach_refused", window.OnCueI18n.coachReason(answer.layer_refused));
    } else {
      showOutcome("autostart.confirmed");
    }
  } catch (error) {
    if (error.message.includes("409")) {
      // The prompt expired or was already handled before the user clicked.
      showOutcome("autostart.expired");
    } else if (error.message.includes("403") && error.detail) {
      // The server refused the assistant and started nothing: say why.
      showOutcome("autostart.coach_refused", window.OnCueI18n.coachReason(error.detail));
    } else {
      console.warn("autostart confirm failed:", error.message);
      answerButtons().forEach((button) => {
        button.disabled = false;
      });
    }
  }
};

if (confirmBtn) {
  confirmBtn.addEventListener("click", () => answerYes(NOTES_LAYER));
}

if (assistBtn) {
  assistBtn.addEventListener("click", () => answerYes(ASSIST_LAYER));
}

if (declineBtn) {
  declineBtn.addEventListener("click", async () => {
    if (declineBtn.disabled) {
      return;
    }
    answerButtons().forEach((button) => {
      button.disabled = true;
    });
    try {
      await postAutostart("/api/autostart/decline", pendingPromptId);
      showOutcome("autostart.declined");
    } catch (error) {
      if (error.message.includes("409")) {
        showOutcome("autostart.expired");
      } else {
        // Decline is best-effort; even if the POST fails (e.g. hub down),
        // hide the prompt so the user isn't stuck.
        console.warn("autostart decline failed:", error.message);
        hidePrompt();
      }
    }
  });
}

/* ---- /ws/system subscription — autostart_consent_required messages ---- */

let systemRetryCount = 0;

const connectSystem = () => {
  const socket = new WebSocket(getSystemWsUrl());

  socket.addEventListener("message", (event) => {
    try {
      const payload = JSON.parse(event.data);
      if (payload && payload.type === "autostart_consent_required") {
        showPrompt(payload.prompt_id, payload.process || "", payload.offered_layers);
      } else if (payload && payload.type === "consent_resolved") {
        if (payload.prompt_id && payload.prompt_id === pendingPromptId) {
          hidePrompt();
        }
      } else if (payload && payload.type === "consent_snapshot") {
        // The server's current state: show its open prompt, or remove one this
        // view still shows after missing the resolution while it was away.
        if (payload.pending) {
          showPrompt(payload.pending.prompt_id, payload.pending.process || "", payload.pending.offered_layers);
        } else {
          hidePrompt();
        }
      }
    } catch (error) {
      console.error("Invalid system message", error);
    }
  });

  socket.addEventListener("close", () => {
    const delay = Math.min(1000 * 2 ** systemRetryCount, 30000);
    systemRetryCount += 1;
    setTimeout(connectSystem, delay);
  });

  socket.addEventListener("open", () => {
    systemRetryCount = 0;
  });

  socket.addEventListener("error", () => {
    socket.close();
  });
};

connectSystem();

/* ---- /ws/config subscription — zombie-prompt prevention ---- */

let configRetryCount = 0;

const connectConfig = () => {
  const socket = new WebSocket(getConfigWsUrl());

  socket.addEventListener("message", (event) => {
    try {
      const payload = JSON.parse(event.data);
      if (payload && (payload.type === "start_call" || payload.type === "call_started")) {
        // A call started (manually or via auto-arm) — hide any stale prompt
        hidePrompt();
      }
    } catch (_error) {
      // Ignore parse errors on config channel
    }
  });

  socket.addEventListener("close", () => {
    const delay = Math.min(1000 * 2 ** configRetryCount, 30000);
    configRetryCount += 1;
    setTimeout(connectConfig, delay);
  });

  socket.addEventListener("open", () => {
    configRetryCount = 0;
  });

  socket.addEventListener("error", () => {
    socket.close();
  });
};

connectConfig();
})();
