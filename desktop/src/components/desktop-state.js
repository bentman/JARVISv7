import { humanize } from "./ui/format.js";

// The word names what the assistant is doing; `step` places it on the track of a normal turn.
// Interrupted, recovering, and failed turns leave the track, so they have no step.
const TURN_STATES = {
  IDLE: { word: "Ready" },
  LISTENING: { word: "Listening", step: "LISTEN" },
  TRANSCRIBING: { word: "Transcribing", step: "TRANSCRIBE" },
  REASONING: { word: "Thinking", step: "REASON" },
  ACTING: { word: "Acting", step: "ACT" },
  RESPONDING: { word: "Responding", step: "RESPOND" },
  SPEAKING: { word: "Speaking", step: "SPEAK" },
  INTERRUPTED: { word: "Interrupted" },
  RECOVERING: { word: "Recovering" },
  FAILED: { word: "Failed" },
  BOOTSTRAP: { word: "Starting" },
  STARTING: { word: "Starting" },
  BACKEND_UNAVAILABLE: { word: "Offline" },
};

const TURN_STEPS = [
  ["LISTEN", "Listen"],
  ["TRANSCRIBE", "Transcribe"],
  ["REASON", "Think"],
  ["ACT", "Act"],
  ["RESPOND", "Respond"],
  ["SPEAK", "Speak"],
];

// Lifecycle states during which no turn can run, so the turn status shows them too.
const NO_TURN_STATES = new Set(["BOOTSTRAP", "STARTING", "BACKEND_UNAVAILABLE"]);

const SYSTEM_STATES = {
  BOOTSTRAP: { label: "Starting", color: "degraded" },
  STARTING: { label: "Starting", color: "degraded" },
  READY: { label: "Ready", color: "ready" },
  DEGRADED: { label: "Degraded", color: "degraded" },
  FAILED: { label: "Failed", color: "failed" },
  BACKEND_UNAVAILABLE: { label: "Backend unavailable", color: "failed" },
};

function createTurnStatusRail(stateEl) {
  const rail = document.createElement("div");
  rail.className = "turn-status-rail";
  rail.id = "turn-status-card";

  const word = document.createElement("strong");
  word.className = "turn-status-word";
  word.setAttribute("role", "status");

  const track = document.createElement("div");
  track.className = "turn-status-labels";
  track.setAttribute("aria-hidden", "true");
  for (const [step, text] of TURN_STEPS) {
    const labelEl = document.createElement("span");
    labelEl.className = "turn-status-label";
    labelEl.dataset.label = step;
    labelEl.textContent = text;
    track.appendChild(labelEl);
  }

  rail.append(word, track);
  stateEl.appendChild(rail);

  let current = "";
  function setState(stateKey) {
    const rawState = String(stateKey || "IDLE");
    if (rawState === current) return;
    current = rawState;
    const { word: text, step } = TURN_STATES[rawState] || { word: humanize(rawState.toLowerCase()) };
    rail.dataset.state = rawState;
    word.textContent = text;
    for (const labelEl of track.querySelectorAll(".turn-status-label")) {
      labelEl.classList.toggle("active", labelEl.dataset.label === step);
    }
  }

  setState("STARTING");
  return { setState, state: () => current };
}

export function createDesktopState(containerEl, turnStateContainerEl, errorEl = null) {
  const systemStateEl = containerEl.querySelector("#startup-state")?.parentElement;
  const turnStatus = createTurnStatusRail(turnStateContainerEl);

  function renderSystemState(status, degraded = false) {
    if (!systemStateEl) return;

    const rawState = String(status || "BOOTSTRAP");
    const stateInfo = SYSTEM_STATES[rawState] || { label: humanize(rawState.toLowerCase()), color: "degraded" };

    const labelEl = systemStateEl.querySelector(".label");
    if (labelEl) labelEl.textContent = "System State";

    const valueEl = systemStateEl.querySelector("strong");
    if (valueEl) {
      valueEl.textContent = stateInfo.label;
      valueEl.dataset.state = rawState;
    }

    systemStateEl.dataset.systemState = stateInfo.color;
    systemStateEl.dataset.degraded = degraded ? "true" : "false";

    if (NO_TURN_STATES.has(rawState)) turnStatus.setState(rawState);
    else if (NO_TURN_STATES.has(turnStatus.state())) turnStatus.setState("IDLE");
  }

  return {
    renderSystemState,

    // System State reports backend lifecycle and readiness; a failed operation is shown in the
    // error panel and the turn rail, and changes System State only when the caller names one.
    showError: (message, systemState = null) => {
      if (errorEl) {
        errorEl.textContent = message;
        errorEl.classList.remove("hidden");
      }
      if (systemState) renderSystemState(systemState);
    },

    clearError: () => {
      if (!errorEl) return;
      errorEl.textContent = "";
      errorEl.classList.add("hidden");
    },

    renderTurnStatus: (backendState, pendingState = null) => {
      const stateToUse = pendingState || backendState || "IDLE";
      turnStatus.setState(stateToUse);
    },

    setPendingState: (state) => {
      turnStatus.setState(state);
    },

    clearPendingState: () => {
      turnStatus.setState("IDLE");
    },
  };
}
