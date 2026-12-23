import { appendText } from "./ui/dom.js";
import { formatValue, humanize } from "./ui/format.js";

const ACTIVE_TEXT = {
  TRANSCRIBING: "Transcribing",
  REASONING: "Thinking",
  ACTING: "Acting",
  RESPONDING: "Responding",
  SPEAKING: "Speaking",
};

export function createResidentVoicePresenter(options) {
  const {
    pttButton,
    voiceStatusEl,
    residentModeEl,
    residentStatusEl,
    residentFieldsEl = null,
    setState,
    showError,
    appendMessage,
    syncConversation = null,
  } = options;
  let lastRenderedResidentTurnKey = "";
  function boolText(value) {
    return formatValue(Boolean(value));
  }

  // The options are fixed in the markup; touching the control only on a real change keeps an open
  // dropdown usable while status polls.
  function setModeControl(status) {
    if (!residentModeEl) return;
    const known = [...residentModeEl.options].some((option) => option.value === status.mode);
    const mode = known ? status.mode : "ptt-only";
    if (residentModeEl.value !== mode) residentModeEl.value = mode;
    residentModeEl.disabled = !status.ptt_supported;
    residentModeEl.title = status.ptt_supported ? "Resident voice mode" : "Resident voice mode is unavailable.";
  }

  function voiceSummary(status, stream) {
    if (status.follow_up_listening) return "Listening for a follow-up.";
    if (!status.available) return "Voice is unavailable.";
    return stream.running ? "Microphone on." : "Microphone stream is not running.";
  }

  function renderResidentModeStatus(status) {
    if (!residentStatusEl) return;
    setModeControl(status);
    const stream = status.stream || {
      present: status.stream_present,
      running: status.stream_running,
      subscribers: status.stream_subscribers,
      buffer_chunks: status.stream_buffer_chunks,
      dropped_chunks: status.stream_dropped_chunks,
      last_error: status.stream_last_error,
    };
    const degradedReasons = Array.isArray(status.degraded_reasons) ? status.degraded_reasons : [];
    const rows = [
      ["Audio stream", stream.present ? (stream.running ? "Running" : "Stopped") : "Not started"],
      ["Speech detection", boolText(status.vad_configured)],
      ["Interrupt while speaking", status.barge_in_supported ? (status.barge_in_wired ? "Yes" : "Supported, not wired") : "No"],
    ];
    if (stream.subscribers > 0) rows.push(["Listeners", String(stream.subscribers)]);
    if (stream.dropped_chunks > 0) rows.push(["Dropped audio", String(stream.dropped_chunks)]);
    if (status.follow_up_listening) rows.push(["Listening for a follow-up", boolText(status.follow_up_listening)]);
    if (status.continuous_active) rows.push(["Continuous", boolText(status.continuous_active)]);
    if (status.follow_up_listening && status.follow_up_source) rows.push(["Follow-up after", humanize(status.follow_up_source)]);
    residentStatusEl.replaceChildren();
    appendText(residentStatusEl, voiceSummary(status, stream), "p", "resident-voice-summary");
    for (const reason of degradedReasons) appendText(residentStatusEl, reason, "p", "status-problem");
    residentFieldsEl?.replaceChildren(
      ...rows.map(([label, value]) => {
        const row = document.createElement("div");
        row.className = "resident-voice-status-field";
        const labelEl = document.createElement("span");
        const valueEl = document.createElement("span");
        labelEl.className = "resident-voice-status-label";
        labelEl.textContent = label;
        valueEl.className = "resident-voice-status-value";
        valueEl.textContent = value;
        row.append(labelEl, valueEl);
        return row;
      }),
    );
    residentStatusEl.dataset.available = status.available ? "true" : "false";
    residentStatusEl.dataset.streamRunning = stream.running ? "true" : "false";
  }

  const CAPTURE_TEXT = { idle: "Talk", recording: "Listening…", processing: "Working…" };

  function setCaptureState(state) {
    pttButton.dataset.captureState = state;
    pttButton.disabled = state !== "idle";
    pttButton.setAttribute("aria-pressed", state === "recording" ? "true" : "false");
    pttButton.textContent = CAPTURE_TEXT[state] || CAPTURE_TEXT.idle;
  }

  function appendResidentVoiceCompletion(status) {
    if (!status.last_transcript && !status.last_response && !status.failure_reason) return;
    const latestTurn = status.latest_turn;
    const latestTurnIsVoice = latestTurn?.input_modality === "voice";
    if (latestTurn && !latestTurnIsVoice && status.state !== "FAILED") return;
    const key = latestTurnIsVoice && latestTurn?.turn_id
      ? [latestTurn.turn_id, latestTurn.final_state ?? "", latestTurn.failure_reason ?? ""].join("|")
      : [
          status.invocation_source ?? "",
          status.state ?? "",
          status.last_transcript ?? "",
          status.last_response ?? "",
          status.failure_reason ?? "",
        ].join("|");
    if (key === lastRenderedResidentTurnKey) return;
    lastRenderedResidentTurnKey = key;
    // With a conversation feed the voice turn arrives with every other turn, attributed and deduped.
    if (syncConversation && latestTurnIsVoice) {
      syncConversation();
      return;
    }
    if (status.last_transcript) appendMessage("user", status.last_transcript);
    appendMessage("assistant", status.last_response || status.failure_reason, { search: latestTurn?.search });
  }

  function renderResidentVoiceStatus(status) {
    const state = status.state || "IDLE";
    const source = status.invocation_source || "";
    const isResidentVoice = source === "ptt" || source === "wake" || source === "barge_in" || source === "hands_free" || source === "continuous";
    if (!isResidentVoice) {
      // A restarted backend forgets the capture it was running, so the control must not wait for it.
      if (state === "IDLE" && pttButton.dataset.captureState !== "idle") {
        setCaptureState("idle");
        voiceStatusEl.textContent = "";
      }
      return;
    }

    if (state === "LISTENING") {
      setCaptureState("recording");
      voiceStatusEl.textContent = "Speak now";
      setState("LISTENING");
      return;
    }
    if (ACTIVE_TEXT[state]) {
      setCaptureState("processing");
      voiceStatusEl.textContent = ACTIVE_TEXT[state];
      setState(state);
      return;
    }
    if (state === "FAILED") {
      setCaptureState("idle");
      voiceStatusEl.textContent = "Voice failed";
      if (status.failure_reason) showError(status.failure_reason);
      appendResidentVoiceCompletion(status);
      return;
    }
    if (state === "IDLE") {
      setCaptureState("idle");
      voiceStatusEl.textContent = "";
      appendResidentVoiceCompletion(status);
    }
  }

  return {
    renderResidentVoiceStatus,
    renderResidentModeStatus,
    setCaptureState,
    appendResidentVoiceCompletion,
  };
}
