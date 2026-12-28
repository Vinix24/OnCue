// Live coach on and off inside the running app: POST /api/coach/on|off, no restart, no other route.
// The state comes from `coach` in /api/config and, on the recorder page, from the /ws state message.
// Switching on goes to the dashboard page, the coach screen; `link` is the way back while it stays on.
(() => {
const post = async (path, body) => {
  await window.copilotAuthReady;
  const headers = { "Content-Type": "application/json", ...(typeof window.copilotAuthHeaders === "function" ? window.copilotAuthHeaders() : {}) };
  const response = await fetch(path, { method: "POST", headers, body: JSON.stringify(body || {}) });
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))).detail;
    throw new Error(typeof detail === "string" ? detail : String(response.status));
  }
};

const readCoach = async () => {
  const config = await (window.__configPromise || Promise.resolve({}));
  return config && typeof config.coach === "object" ? config.coach : null;
};

// mode "toggle": the library's Live coach button (on <-> off).
// mode "off": the dashboard's Notetaker button (only off, then to the recorder page).
const init = async ({ button, link, status, tr, mode }) => {
  if (!button) return;
  let coach = await readCoach();
  if (!coach) return; // a route without the coach endpoints shows no button
  button.hidden = false;
  const say = (text, failed) => {
    if (!status) return;
    status.hidden = !text;
    status.textContent = text || "";
    status.classList.toggle("failed", !!failed);
  };
  const render = (next) => {
    coach = next;
    if (mode === "toggle") button.textContent = tr(coach.on || coach.armed ? "coach_button_on" : "live_coach_button");
    if (link) link.hidden = !(coach.on || coach.armed);
    say(!coach.on && coach.armed ? tr("coach_waiting") : "", false);
  };
  render(coach);
  window.addEventListener("oncue:coach", (event) => render(event.detail));
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const turnOn = mode === "toggle" && !coach.on && !coach.armed; // armed counts as on: a click switches it off
      await post(turnOn ? "/api/coach/on" : "/api/coach/off", turnOn ? { config: { preset_name: "sales" } } : {});
      const next = await readCoachFresh();
      if (mode === "off") { window.location.assign("/record"); return; }
      if (turnOn) { window.location.assign("/dashboard/"); return; }
      render(next || { on: turnOn, armed: false, session: null });
    } catch (e) {
      say(tr(e && e.message === "no_recording" ? "coach_no_recording" : "coach_failed"), true);
    } finally {
      button.disabled = false;
    }
  });
};

const readCoachFresh = async () => {
  const config = await fetch("/api/config", { cache: "no-store" }).then((r) => r.json()).catch(() => ({}));
  return config && typeof config.coach === "object" ? config.coach : null;
};

window.OnCueCoachToggle = { init, apply: (coach) => window.dispatchEvent(new CustomEvent("oncue:coach", { detail: coach })) };
})();
