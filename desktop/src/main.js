import { createApiClient } from "./api-client.js";
import { applyStored } from "./components/appearance-controls.js";
import { clearBackendDiagnostics, renderBackendDiagnostics } from "./components/backend-diagnostics.js";
import { renderConversationDebug } from "./components/conversation-debug.js";
import { renderDegradedList, selectedFamilyBlockers } from "./components/degraded-list.js";
import { renderReadiness as renderReadinessPanel } from "./components/readiness-panel.js";
import { createResidentVoicePresenter } from "./components/resident-voice.js";
import { renderServiceStatus } from "./components/service-status.js";
import { clearRestartRequired, closeSettings, markRestartRequired, openSettings, restartRequiredScopes } from "./components/settings-panel.js";
import { closeYourJarvisPanel, openYourJarvisPanel, yourJarvisPanelOpen } from "./components/your-jarvis-panel.js";
import { closeModelsPanel, modelsPanelOpen, openModelsPanel } from "./components/models-panel.js";
import { createActionsPanel } from "./components/actions-panel.js";
import { createExtensionsPanel } from "./components/extensions-panel.js";
import { createAgentsPanel, createHandoffStatus } from "./components/agents-panel.js";
import { errorMessage } from "./components/ui/format.js";
import { createAdvancedPanelCoordinator } from "./components/advanced-panel.js";
import { createDesktopState } from "./components/desktop-state.js";
import { renderWakeStatus } from "./components/wake-indicator.js";
import { createDesktopPolling } from "./components/desktop-polling.js";
import { createSearchStatus } from "./components/search-evidence.js";
import { createConversation } from "./components/conversation.js";
import { createConversationList } from "./components/conversation-list.js";

const healthEl = document.querySelector("#backend-health");
const endpointEl = document.querySelector("#backend-endpoint");
const sessionEl = document.querySelector("#session-id");
const turnCountEl = document.querySelector("#session-turn-count");
const wakeIndicatorEl = document.querySelector("#wake-indicator");
const wakeToggleEl = document.querySelector("#wake-toggle");
const thinkToggleEl = document.querySelector("#think-toggle");
const searchToggleEl = document.querySelector("#search-toggle");
const modelSelectEl = document.querySelector("#conversation-model-select");
const modelRestartButton = document.querySelector("#conversation-model-restart");
const contextUsageEl = document.querySelector("#context-usage");
const residentModeEl = document.querySelector("#resident-mode");
const residentTtsVoiceEl = document.querySelector("#resident-tts-voice");
const residentStatusEl = document.querySelector("#resident-voice-status");
const residentFieldsEl = document.querySelector("#resident-voice-fields");
const wakeFieldsEl = document.querySelector("#wake-fields");
const settingsRestartRequiredEl = document.querySelector("#settings-restart-required");
const settingsPanelEl = document.querySelector("#settings-panel");
const modelsPanelEl = document.querySelector("#models-panel");
const profilePanelEl = document.querySelector("#profile-panel");
const actionsPanelEl = document.querySelector("#actions-panel");
const extensionsPanelEl = document.querySelector("#extensions-panel");
const agentsPanelEl = document.querySelector("#agents-panel");
const advancedTriggerEl = document.querySelector("#advanced-controls-trigger");
const advancedDialogEl = document.querySelector("#advanced-panel");
const advancedRailEl = document.querySelector("#advanced-panel-rail");
const advancedCloseEl = document.querySelector("#advanced-panel-close");
const advancedDetailEl = document.querySelector(".advanced-panel-detail");
const advancedRestartEl = document.querySelector("#advanced-restart");
const advancedRestartTextEl = document.querySelector("#advanced-restart-text");
const advancedRestartButton = document.querySelector("#advanced-restart-now");
const readinessEl = document.querySelector("#readiness-panel");
const degradedEl = document.querySelector("#degraded-conditions");
const serviceStatusEl = document.querySelector("#service-status");
const errorEl = document.querySelector("#error-panel");
const retryStartButton = document.querySelector("#retry-start-backend");
const logEl = document.querySelector("#conversation-log");
const conversationEmptyEl = document.querySelector("#conversation-empty");
const diagnosticsEl = document.querySelector("#diagnostics");
const turnStatusAnchorEl = document.querySelector("#turn-status-anchor");
const formEl = document.querySelector("#text-form");
const inputEl = document.querySelector("#text-input");
const sendButton = document.querySelector("#send-button");
const pttButton = document.querySelector("#ptt-button");
const voiceStatusEl = document.querySelector("#voice-status");
const voiceDetailEl = document.querySelector("#voice-detail");
const backendDiagnosticsEl = document.querySelector("#backend-diagnostics");

const invoke = window.__TAURI__?.core?.invoke;
const api = createApiClient(invoke);
const searchStatus = createSearchStatus({
  label: document.querySelector("#search-status"),
  stopButton: document.querySelector("#search-stop"),
  cancelSearch: (sessionId, turnId) => api.cancelSearch(sessionId, turnId),
  onError: (error) => showError(String(error)),
});
const handoffStatus = createHandoffStatus({
  label: document.querySelector("#handoff-status"),
  endButton: document.querySelector("#handoff-end"),
  openButton: document.querySelector("#handoff-open"),
  openAgent: (profileId) => openAdvancedFocused("agents", () => agentsPanel.controller.selectAgent(profileId)),
  endHandoff: (sessionId) => api.endHandoff(sessionId),
  onEnded: () => refreshSessionStatus(),
  onError: (error) => showError(String(error)),
});

const actionsPanel = createActionsPanel(
  actionsPanelEl,
  {
    getActionCapabilities: (...args) => api.getActionCapabilities(...args),
    getPendingActions: (...args) => api.getPendingActions(...args),
    getActionAudit: (...args) => api.getActionAudit(...args),
    getActionStatus: (...args) => api.getActionStatus(...args),
    proposeAction: thenRecount((...args) => api.proposeAction(...args)),
    decideAction: thenRecount((...args) => api.decideAction(...args)),
    cancelAction: thenRecount((...args) => api.cancelAction(...args)),
  },
  { onClose: () => advancedPanel.requestClose() },
);

const extensionsPanel = createExtensionsPanel(
  extensionsPanelEl,
  {
    getExtensions: (...args) => api.getExtensions(...args),
    getExtensionErrors: (...args) => api.getExtensionErrors(...args),
    getExtensionDetail: (...args) => api.getExtensionDetail(...args),
    getExtensionBody: (...args) => api.getExtensionBody(...args),
    getExtensionDefinition: (...args) => api.getExtensionDefinition(...args),
    setExtensionState: (...args) => api.setExtensionState(...args),
    getExtensionRuntime: (...args) => api.getExtensionRuntime(...args),
    getExtensionRuns: (...args) => api.getExtensionRuns(...args),
    invokeExtension: thenRecount((...args) => api.invokeExtension(...args)),
    answerExtensionInput: (...args) => api.answerExtensionInput(...args),
    writeExtensionCredential: (...args) => api.writeExtensionCredential(...args),
    proposeAction: thenRecount((...args) => api.proposeAction(...args)),
    getExtensionOauth: (...args) => api.getExtensionOauth(...args),
    startExtensionOauth: (...args) => api.startExtensionOauth(...args),
    completeExtensionOauth: (...args) => api.completeExtensionOauth(...args),
    forgetExtensionOauth: (...args) => api.forgetExtensionOauth(...args),
    disconnectExtension: (...args) => api.disconnectExtension(...args),
    decideAction: thenRecount((...args) => api.decideAction(...args)),
    cancelAction: thenRecount((...args) => api.cancelAction(...args)),
  },
  { onClose: () => advancedPanel.requestClose() },
);
let desktopState = null;
const TTS_VOICE_STORAGE_KEY = "jarvisv7_active_tts_voice";
const RESIDENT_VOICE_MODE_STORAGE_KEY = "jarvisv7_active_resident_voice_mode";
let ttsVoicePreferenceRestored = false;
let residentVoiceModePreferenceRestored = false;

const agentsPanel = createAgentsPanel(
  agentsPanelEl,
  {
    listAgents: (...args) => api.listAgents(...args),
    listAgentRuns: (...args) => api.listAgentRuns(...args),
    listAgentTools: (...args) => api.listAgentTools(...args),
    invokeAgent: thenRecount((...args) => api.invokeAgent(...args)),
    cancelAgent: (...args) => api.cancelAgent(...args),
    createAgent: (...args) => api.createAgent(...args),
    updateAgent: (...args) => api.updateAgent(...args),
    deleteAgent: (...args) => api.deleteAgent(...args),
    setExtensionState: (...args) => api.setExtensionState(...args),
    getExtensions: (...args) => api.getExtensions(...args),
    getExtensionRuntime: (...args) => api.getExtensionRuntime(...args),
    getExtensionRuns: (...args) => api.getExtensionRuns(...args),
    invokeExtension: thenRecount((...args) => api.invokeExtension(...args)),
    answerExtensionInput: (...args) => api.answerExtensionInput(...args),
    getPendingActions: (...args) => api.getPendingActions(...args),
    decideAction: thenRecount((...args) => api.decideAction(...args)),
    cancelAction: thenRecount((...args) => api.cancelAction(...args)),
  },
  { onClose: () => advancedPanel.requestClose() },
);

const advancedPanel = createAdvancedPanelCoordinator({
  dismiss: () => closeAdvancedDialog(),
  categories: [
    {
      id: "profile",
      isOpen: () => yourJarvisPanelOpen(),
      open: () =>
        openYourJarvisPanel(profilePanelEl, {
          handlers: { getProfile: api.getProfile, saveProfileMemory: api.saveProfileMemory },
          onClose: () => advancedPanel.requestClose(),
        }),
      close: () => closeYourJarvisPanel(),
    },
    {
      id: "models",
      isOpen: () => modelsPanelOpen(),
      open: () =>
        openModelsPanel(modelsPanelEl, {
          handlers: {
            getLocalModels: api.getLocalModels,
            chooseLocalModel: api.chooseLocalModel,
            saveLocalModelSettings: api.saveLocalModelSettings,
            getModelDrafters: api.getModelDrafters,
            openModelFolder: api.openModelFolder,
            deleteLocalModel: api.deleteLocalModel,
            searchModelHub: api.searchModelHub,
            getHubRepository: api.getHubRepository,
            getHubToken: api.getHubToken,
            saveHubToken: api.saveHubToken,
            deleteHubToken: api.deleteHubToken,
            getModelDownload: api.getModelDownload,
            startModelDownload: api.startModelDownload,
            startDrafterDownload: api.startDrafterDownload,
            cancelModelDownload: api.cancelModelDownload,
            openWebPage: api.openSearchSource,
            rotateSecretStoreKey: api.rotateSecretStoreKey,
          },
          markRestartRequired: (scope) => {
            markRestartRequired(scope);
            updateSettingsRestartRequired(true);
          },
          onClose: () => advancedPanel.requestClose(),
        }),
      close: () => closeModelsPanel(),
    },
    {
      id: "settings",
      isOpen: () => !settingsPanelEl.hidden,
      open: () =>
        openSettings(settingsPanelEl, {
          getOperatorConfig: api.getOperatorConfig,
          writeOperatorConfig: api.writeOperatorConfig,
          onRestartRequiredChange: updateSettingsRestartRequired,
        }),
      close: () => closeSettings(),
    },
    { id: "actions", isOpen: () => actionsPanel.isOpen(), open: () => actionsPanel.open(), close: () => actionsPanel.close() },
    { id: "extensions", isOpen: () => extensionsPanel.isOpen(), open: () => extensionsPanel.open(), close: () => extensionsPanel.close() },
    { id: "agents", isOpen: () => agentsPanel.isOpen(), open: () => agentsPanel.open(), close: () => agentsPanel.close() },
  ],
});

let lastAdvancedCategoryId = "models";
const advancedScrollPositions = new Map();

// The detail pane is shared by every category, so its scroll position belongs to whichever
// category is showing. It is recorded while that content is still laid out - before a switch
// and before the dialog closes, since a closed dialog reports no scroll - and restored on return.
function rememberAdvancedScroll() {
  const active = advancedPanel.activeCategoryId();
  if (active && advancedDetailEl) advancedScrollPositions.set(active, advancedDetailEl.scrollTop);
}

function closeAdvancedDialog() {
  rememberAdvancedScroll();
  advancedDialogEl.close();
}

function renderAdvancedRail() {
  const active = advancedPanel.activeCategoryId();
  for (const button of advancedRailEl.querySelectorAll("button[data-category]")) {
    const category = button.dataset.category;
    button.setAttribute("aria-selected", category === active ? "true" : "false");
    button.querySelector(".rail-badge")?.remove();
    const count = advancedCounts[category];
    if (!count) continue;
    const badge = document.createElement("span");
    badge.className = "rail-badge";
    badge.textContent = count.text;
    badge.title = count.title;
    button.querySelector(".rail-name").appendChild(badge);
  }
}

// Counts of what is waiting on the operator, so it is visible from every section.
let advancedCounts = {};

async function refreshAdvancedCounts() {
  if (!advancedDialogEl.open) return;
  const pending = await api.getPendingActions().then((payload) => payload?.pending?.length || 0).catch(() => 0);
  advancedCounts = {
    actions: pending ? { text: String(pending), title: `${pending} waiting for your approval` } : null,
  };
  renderAdvancedRail();
}

function thenRecount(run) {
  return async (...args) => {
    try {
      return await run(...args);
    } finally {
      refreshAdvancedCounts();
    }
  };
}

async function openAdvancedCategory(categoryId) {
  rememberAdvancedScroll();
  const opened = await advancedPanel.openCategory(categoryId);
  if (opened) {
    lastAdvancedCategoryId = opened;
    if (advancedDetailEl) advancedDetailEl.scrollTop = advancedScrollPositions.get(opened) || 0;
  }
  renderAdvancedRail();
  refreshAdvancedCounts();
  return opened;
}

// Opens Advanced Controls on one category, then points that panel at the item the operator
// followed a link for.
async function openAdvancedFocused(categoryId, focus) {
  if (!advancedDialogEl.open) {
    advancedDialogEl.showModal();
    updateSettingsRestartRequired(restartRequiredScopes().length > 0);
  }
  try {
    if (await openAdvancedCategory(categoryId)) await focus();
  } catch (error) {
    showError(errorMessage(error));
  }
}

function setState(value, degraded = false) {
  desktopState?.renderSystemState(value, degraded);
  document.body.dataset.degraded = degraded ? "true" : "false";
}

function showError(message, systemState = null) {
  desktopState.showError(message, systemState);
  if (systemState) document.body.dataset.degraded = "false";
}

function clearError() {
  desktopState.clearError();
}

const conversation = createConversation({
  logEl,
  newMessagesEl: document.querySelector("#new-messages"),
  openSearchSource: (url) => api.openSearchSource(url),
  onError: (error) => showError(errorMessage(error)),
  onOpenAction: (proposalId) => openAdvancedFocused("actions", () => actionsPanel.controller.selectProposal(proposalId)),
  onOpenAgent: (profileId) => openAdvancedFocused("agents", () => agentsPanel.controller.selectAgent(profileId)),
  getTurns: (after) => api.getSessionTurns(after),
  decide: async (proposalId, outcome) => {
    await api.decideAction(proposalId, outcome);
    refreshAdvancedCounts();
    await refreshSessionStatus();
  },
});
// A local text turn renders from its own response; the feed waits so it cannot render it twice.
let localTurnPending = false;
let lastSeenTurnCount = null;
let shownSessionId = null;
let loadedContextWindow = null;
let latestContextUsage = null;
let modelSelectPendingRestart = false;
let backendRestarting = false;
const conversationList = createConversationList({
  listEl: document.querySelector("#conversation-list"),
  newEl: document.querySelector("#new-conversation"),
  api,
  onSwitched: () => refreshSessionStatus(),
  onError: (message) => showError(message),
});

const VOICE_PANEL_KEY = "jarvisv7_voice_panel";
const voicePanelToggle = document.querySelector("#voice-panel-toggle");

function showVoicePanel(open) {
  document.querySelector(".shell").dataset.voicePanel = open ? "open" : "closed";
  voicePanelToggle.setAttribute("aria-expanded", String(open));
  voicePanelToggle.textContent = open ? "Hide voice panel" : "Show voice panel";
}

showVoicePanel(window.localStorage?.getItem(VOICE_PANEL_KEY) !== "closed");
voicePanelToggle.addEventListener("click", () => {
  const open = voicePanelToggle.getAttribute("aria-expanded") !== "true";
  window.localStorage?.setItem(VOICE_PANEL_KEY, open ? "open" : "closed");
  showVoicePanel(open);
});

function appendMessage(role, text) {
  conversation.note(role, text);
}

function setTextEntryEnabled(enabled) {
  sendButton.disabled = !enabled;
  inputEl.disabled = !enabled;
}

const SEARCH_STAGE_LINES = {
  planning: "Planning web search…",
  searching: "Searching the web…",
  reading: "Reading sources…",
  synthesizing: "Writing reply from sources…",
};
const PRESENCE_LINES = {
  listening: "Listening…",
  transcribing: "Transcribing speech…",
  reasoning: "Thinking…",
  acting: "Running tool…",
  responding: "Writing reply…",
  speaking: "Speaking…",
};
const PRESENCE_BY_STATE = {
  LISTENING: "listening",
  TRANSCRIBING: "transcribing",
  REASONING: "reasoning",
  ACTING: "acting",
  RESPONDING: "responding",
  SPEAKING: "speaking",
};

function presenceLabel(state, activeSearch = null) {
  if (activeSearch && !["complete", "cancelled"].includes(activeSearch.stage)) {
    if (activeSearch.cancel_requested) return "Stopping search…";
    if (activeSearch.stage === "searching" && activeSearch.current_provider) {
      return `Searching the web (${activeSearch.current_provider})…`;
    }
    if (SEARCH_STAGE_LINES[activeSearch.stage]) return SEARCH_STAGE_LINES[activeSearch.stage];
  }
  const stage = PRESENCE_BY_STATE[state];
  return stage ? PRESENCE_LINES[stage] : "";
}

function renderPresence(state, activeSearch = null) {
  conversation.setPresence(presenceLabel(state, activeSearch));
}

// A text turn this window is waiting on keeps its status and line until the reply arrives, even if
// a poll reads the session as idle before the backend picks the turn up or after it finishes.
function renderTurnProgress(state, activeSearch = null) {
  if (localTurnPending && (!state || state === "IDLE")) return;
  desktopState?.renderTurnStatus(state);
  if (PRESENCE_BY_STATE[state] || activeSearch || !localTurnPending) renderPresence(state, activeSearch);
}

function setEmptyPrompt(text) {
  if (conversationEmptyEl && conversationEmptyEl.textContent !== text) conversationEmptyEl.textContent = text;
}

const residentVoice = createResidentVoicePresenter({
  pttButton,
  voiceStatusEl,
  residentModeEl,
  residentStatusEl,
  residentFieldsEl,
  setState: (state) => desktopState?.renderTurnStatus(state),
  showError,
  appendMessage,
  syncConversation: () => conversation.sync(),
});

desktopState = createDesktopState(document.querySelector(".shell"), turnStatusAnchorEl, errorEl);

function renderReadiness(readiness) {
  renderReadinessPanel(readiness, readinessEl);
  renderDegradedList(readiness, degradedEl);
  renderServiceStatus(readiness.services, serviceStatusEl);
  const archEl = document.querySelector("#backend-arch");
  if (archEl && readiness?.arch) {
    archEl.textContent = readiness.arch;
  }
  const selectedPathDegraded = selectedFamilyBlockers(readiness).length > 0;
  const degraded = readiness.status !== "ready" || readiness.requires_degraded_mode || selectedPathDegraded;
  desktopState.renderSystemState(degraded ? "DEGRADED" : "READY", degraded);
}

function formatTokenCount(tokens) {
  const value = Math.max(0, Number(tokens) || 0);
  if (value >= 10000) return `${Math.round(value / 1000)}K`;
  if (value >= 1000) return `${(value / 1000).toFixed(1)}K`;
  return String(value);
}

function updateContextUsage(usage = latestContextUsage) {
  latestContextUsage = usage && typeof usage === "object" ? usage : null;
  if (!contextUsageEl) return;
  const limit = Number(latestContextUsage?.context_window || loadedContextWindow || 0);
  const promptTokens = Number(latestContextUsage?.prompt_tokens || 0);
  if (promptTokens > 0) {
    const completionTokens = Number(latestContextUsage?.completion_tokens || 0);
    const total = Number(latestContextUsage?.total_tokens || (promptTokens + completionTokens));
    const pct = limit > 0 ? Math.round((total / limit) * 100) : 0;
    contextUsageEl.textContent = limit > 0
      ? `${formatTokenCount(total)} / ${formatTokenCount(limit)} (${pct}%)`
      : `${formatTokenCount(total)} tok`;
    contextUsageEl.title = `Last reply: ${promptTokens.toLocaleString()} prompt + ${completionTokens.toLocaleString()} reply = ${total.toLocaleString()}${limit > 0 ? ` / ${limit.toLocaleString()}` : ""} tokens`;
    contextUsageEl.dataset.state = pct >= 92 ? "err" : pct >= 75 ? "warn" : "ok";
    return;
  }
  if (limit > 0) {
    contextUsageEl.textContent = `0 / ${formatTokenCount(limit)}`;
    contextUsageEl.title = `Context window: ${limit.toLocaleString()} tokens`;
    delete contextUsageEl.dataset.state;
    return;
  }
  contextUsageEl.textContent = "";
  contextUsageEl.title = "Context window usage";
  delete contextUsageEl.dataset.state;
}

function renderModelSelector(payload) {
  loadedContextWindow = Number(payload?.loaded_context || 0) || null;
  updateContextUsage();
  if (!modelSelectEl) return;
  const models = Array.isArray(payload?.models) ? payload.models : [];
  const nextKeys = models.map((item) => item.model_id).join("\n");
  const currentKeys = [...modelSelectEl.options].map((opt) => opt.value).join("\n");
  if (!models.length) {
    if (currentKeys !== "" || modelSelectEl.options.length !== 1) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "Unavailable";
      modelSelectEl.replaceChildren(opt);
    }
    modelSelectEl.disabled = true;
    modelSelectPendingRestart = false;
    if (modelRestartButton) modelRestartButton.hidden = true;
    return;
  }
  if (currentKeys !== nextKeys) {
    modelSelectEl.replaceChildren(
      ...models.map((item) => {
        const opt = document.createElement("option");
        opt.value = item.model_id;
        const title = item.title || item.model_id;
        const quant = item.quantization && !title.includes(item.quantization) ? ` · ${item.quantization}` : "";
        opt.textContent = `${title}${quant}`;
        return opt;
      }),
    );
  }
  const selected = models.some((item) => item.model_id === payload.selected_model_id)
    ? payload.selected_model_id
    : models.some((item) => item.model_id === payload.loaded_model_id)
      ? payload.loaded_model_id
      : models[0].model_id;
  if (modelSelectEl.value !== selected) modelSelectEl.value = selected;
  modelSelectEl.disabled = false;
  modelSelectPendingRestart = Boolean(
    payload.selected_model_id && payload.loaded_model_id && payload.selected_model_id !== payload.loaded_model_id,
  );
  if (modelRestartButton) modelRestartButton.hidden = !modelSelectPendingRestart;
}

async function refreshModelSelector() {
  if (!api?.getLocalModels) return null;
  try {
    const payload = await api.getLocalModels();
    renderModelSelector(payload);
    return payload;
  } catch {
    return null;
  }
}

function renderSessionStatus(status) {
  sessionEl.textContent = status.session_id || "not active";
  if (turnCountEl) turnCountEl.textContent = String(status.turn_count ?? 0);
  const switched = status.session_id !== shownSessionId;
  if (switched) {
    if (shownSessionId !== null) conversation.reset();
    shownSessionId = status.session_id;
    lastSeenTurnCount = null;
    conversationList.refresh();
  }
  const turnUsage = status.latest_turn?.runtime_context?.context_usage || null;
  if (turnUsage || switched) {
    updateContextUsage(turnUsage);
  }
  conversation.renderPending(status.pending_approval || null);
  if (!localTurnPending && status.turn_count !== lastSeenTurnCount) {
    lastSeenTurnCount = status.turn_count;
    conversation.sync();
    conversationList.refresh();
  }
  renderConversationDebug(status, voiceDetailEl);
  residentVoice.renderResidentVoiceStatus(status);
  renderTurnProgress(status.state, status.active_search);
  searchStatus.render(status.active_search);
  handoffStatus.render(status);
  return status;
}

async function refreshSessionStatus() {
  return renderSessionStatus(await api.getSessionStatus());
}

function renderResidentVoiceUnavailable(error) {
  residentVoice.renderResidentModeStatus({
    mode: "ptt-only",
    available: false,
    vad_configured: false,
    barge_in_supported: false,
    barge_in_wired: false,
    degraded_reasons: [`resident voice status unavailable: ${String(error)}`],
    stream: { present: false, running: false, subscribers: 0, buffer_chunks: 0, dropped_chunks: 0, last_error: null },
  });
  renderResidentTtsVoiceSelector({ tts_voice: "", tts_supported_voices: [], tts_voice_restart_required: false });
}

async function refreshResidentVoiceStatus() {
  if (!api?.getResidentVoiceStatus) return null;
  try {
    let status = await api.getResidentVoiceStatus();
    status = await applyStoredResidentVoiceModeIfAvailable(status);
    status = await applyStoredTtsVoiceIfAvailable(status);
    residentVoice.renderResidentModeStatus(status);
    renderResidentTtsVoiceSelector(status);
    return status;
  } catch (error) {
    renderResidentVoiceUnavailable(error);
    return null;
  }
}

function renderResidentTtsVoiceSelector(status) {
  if (!residentTtsVoiceEl) return;
  const voices = Array.isArray(status.tts_supported_voices) ? status.tts_supported_voices : [];
  const currentVoice = status.tts_voice || "";
  const choices = voices.length ? voices : [""];
  // Rebuilding the options would close a dropdown the operator has open.
  if ([...residentTtsVoiceEl.options].map((option) => option.value).join("\n") !== choices.join("\n")) {
    residentTtsVoiceEl.replaceChildren(
      ...choices.map((voice) => {
        const option = document.createElement("option");
        option.value = voice;
        option.textContent = voice;
        return option;
      }),
    );
  }
  if (!voices.length) residentTtsVoiceEl.options[0].textContent = currentVoice || "Unavailable";
  const selected = voices.includes(currentVoice) ? currentVoice : choices[0];
  if (residentTtsVoiceEl.value !== selected) residentTtsVoiceEl.value = selected;
  residentTtsVoiceEl.disabled = !voices.length;
}

async function setResidentTtsVoice(voice, options = {}) {
  if (!api?.setResidentVoiceTtsVoice) return null;
  clearError();
  const status = await api.setResidentVoiceTtsVoice(voice);
  residentVoice.renderResidentModeStatus(status);
  renderResidentTtsVoiceSelector(status);
  if (options.persist !== false && status.tts_voice) {
    window.localStorage?.setItem(TTS_VOICE_STORAGE_KEY, status.tts_voice);
  }
  return status;
}

async function applyStoredResidentVoiceModeIfAvailable(status) {
  if (residentVoiceModePreferenceRestored) return status;
  residentVoiceModePreferenceRestored = true;
  let storedMode = window.localStorage?.getItem(RESIDENT_VOICE_MODE_STORAGE_KEY);
  if (storedMode === null) {
    storedMode = "ptt+wake";
  }
  const modes = ["ptt-only", "ptt+wake", "hands-free", "continuous"];
  if (!modes.includes(storedMode)) {
    window.localStorage?.removeItem(RESIDENT_VOICE_MODE_STORAGE_KEY);
    return status;
  }
  if (storedMode === status.mode) return status;
  return (await setResidentVoiceMode(storedMode, { persist: false })) || status;
}

async function applyStoredTtsVoiceIfAvailable(status) {
  if (ttsVoicePreferenceRestored) return status;
  ttsVoicePreferenceRestored = true;
  const storedVoice = window.localStorage?.getItem(TTS_VOICE_STORAGE_KEY);
  if (!storedVoice) return status;
  const voices = Array.isArray(status.tts_supported_voices) ? status.tts_supported_voices : [];
  if (!voices.includes(storedVoice)) {
    window.localStorage?.removeItem(TTS_VOICE_STORAGE_KEY);
    return status;
  }
  if (storedVoice === status.tts_voice) return status;
  return (await setResidentTtsVoice(storedVoice, { persist: false })) || status;
}

async function ensureResidentVoiceStream() {
  if (!api?.startResidentVoiceStream) return refreshResidentVoiceStatus();
  const current = await refreshResidentVoiceStatus();
  if (current?.stream?.running || current?.stream_running) return current;
  const started = await api.startResidentVoiceStream();
  residentVoice.renderResidentModeStatus(started);
  renderResidentTtsVoiceSelector(started);
  return started;
}

async function setResidentVoiceMode(mode, options = {}) {
  if (!api?.setResidentVoiceMode) return null;
  clearError();
  if (mode !== "ptt-only") {
    await ensureResidentVoiceStream();
  }
  const status = await api.setResidentVoiceMode(mode);
  residentVoice.renderResidentModeStatus(status);
  renderResidentTtsVoiceSelector(status);
  if (options.persist !== false && status.mode) {
    window.localStorage?.setItem(RESIDENT_VOICE_MODE_STORAGE_KEY, status.mode);
  }
  if (mode === "ptt+wake") {
    await startWakeMonitorIfAvailable();
  } else {
    await refreshWakeStatus();
  }
  await refreshSessionStatus();
  return status;
}

function renderWakeStatusPayload(status) {
  renderWakeStatus(status, wakeIndicatorEl, wakeFieldsEl);
  const listening = Boolean(status.active || status.monitoring);
  if (wakeToggleEl) {
    wakeToggleEl.disabled = !status.available;
    wakeToggleEl.textContent = listening ? "Stop" : "Start";
    wakeToggleEl.setAttribute("aria-label", listening ? "Stop wake monitoring" : "Start wake monitoring");
  }
  setEmptyPrompt(
    status.available && listening
      ? "Type a message, press Talk, or say the wake word."
      : "Type a message, or press Talk to speak.",
  );
  return status;
}

function renderWakeUnavailable(error) {
  return renderWakeStatusPayload({
    provider: "unknown",
    available: false,
    monitoring: false,
    active: false,
    enabled: false,
    reason: `Wake status could not be read: ${errorMessage(error)}`,
  });
}

async function refreshWakeStatus() {
  try {
    return renderWakeStatusPayload(await api.getWakeStatus());
  } catch (error) {
    renderWakeUnavailable(error);
    return null;
  }
}

async function refreshDesktopStatus() {
  try {
    const snapshot = await api.getDesktopStatus();
    if (backendRestarting) return snapshot.session;
    renderSessionStatus(snapshot.session);
    residentVoice.renderResidentModeStatus(snapshot.resident_voice);
    renderResidentTtsVoiceSelector(snapshot.resident_voice);
    renderWakeStatusPayload(snapshot.wake);
    return snapshot.session;
  } catch (error) {
    if (backendRestarting) throw error;
    renderResidentVoiceUnavailable(error);
    renderWakeUnavailable(error);
    throw error;
  }
}

async function startWakeMonitorIfAvailable() {
  const status = await refreshWakeStatus();
  if (!status?.available || status.active || status.monitoring) return status;
  return renderWakeStatusPayload(await api.startWakeMonitor());
}

const polling = createDesktopPolling({
  refreshSessionStatus,
  refreshDesktopStatus,
  onError: (error) => showError(errorMessage(error)),
});

const { startAllPolling, stopAllPolling } = polling;

async function completeBackendStart(startPayload) {
  renderBackendDiagnostics(startPayload.diagnostics, backendDiagnosticsEl);
  if (endpointEl && startPayload.diagnostics?.host && startPayload.diagnostics?.port) {
    endpointEl.textContent = `${startPayload.diagnostics.host}:${startPayload.diagnostics.port}`;
  }
  sessionEl.textContent = startPayload.session_id || "created";
  if (turnCountEl) turnCountEl.textContent = String(startPayload.turn_count ?? 0);
  healthEl.textContent = "ok";
  await ensureResidentVoiceStream();
  const readiness = await api.getReadiness();
  renderReadiness(readiness);
  await refreshModelSelector();
  startAllPolling();
}

function showStartFailure(error) {
  healthEl.textContent = "error";
  renderBackendDiagnostics(error.diagnostics || { failure: String(error) }, backendDiagnosticsEl);
  showError(errorMessage(error), "BACKEND_UNAVAILABLE");
  setEmptyPrompt("JARVIS did not start. Select Restart under Backend to try again.");
}

async function startDesktop() {
  clearError();
  clearBackendDiagnostics(backendDiagnosticsEl);
  setState("STARTING");
  setEmptyPrompt("Starting JARVIS…");
  healthEl.textContent = "starting";
  sendButton.disabled = true;
  inputEl.disabled = true;
  pttButton.disabled = true;

  if (!api) {
    showError("Tauri command bridge is unavailable; desktop backend lifecycle cannot start.", "BACKEND_UNAVAILABLE");
    healthEl.textContent = "error";
    return;
  }

  try {
    const startPayload = await api.startBackend();
    await completeBackendStart(startPayload);
    await conversation.sync();
    setTextEntryEnabled(true);
    pttButton.disabled = false;
    inputEl.focus();
  } catch (error) {
    showStartFailure(error);
  }
}

async function restartBackendForSettings() {
  backendRestarting = true;
  stopAllPolling();
  clearError();
  setState("STARTING");
  healthEl.textContent = "starting";
  setTextEntryEnabled(false);
  pttButton.disabled = true;
  if (modelSelectEl) modelSelectEl.disabled = true;
  ttsVoicePreferenceRestored = false;
  residentVoiceModePreferenceRestored = false;
  try {
    await api.stopBackend();
    const startPayload = await api.startBackend();
    backendRestarting = false;
    await completeBackendStart(startPayload);
    setTextEntryEnabled(true);
    pttButton.disabled = false;
  } catch (error) {
    backendRestarting = false;
    stopAllPolling();
    setTextEntryEnabled(false);
    pttButton.disabled = true;
    showStartFailure(error);
    throw error;
  }
}

function updateSettingsRestartRequired(required) {
  // One notice covers every category: the dialog's bar while it is open, the sidebar badge while
  // it is dismissed.
  advancedRestartEl.hidden = !required;
  advancedRestartTextEl.textContent = required ? "Your changes are saved. Restart the backend to start using them." : "";
  if (!settingsRestartRequiredEl) return;
  settingsRestartRequiredEl.hidden = !(required && !advancedDialogEl.open);
  settingsRestartRequiredEl.textContent = required ? "Restart required" : "";
}

async function applySavedChanges() {
  await restartBackendForSettings();
  clearRestartRequired();
  updateSettingsRestartRequired(false);
}

async function invokeResidentPtt() {
  if (pttButton.disabled || pttButton.dataset.captureState !== "idle") return;
  clearError();
  residentVoice.setCaptureState("processing");
  voiceStatusEl.textContent = "";
  desktopState?.setPendingState("LISTENING");
  renderPresence("LISTENING");
  try {
    const status = await api.invokeResidentPtt();
    residentVoice.renderResidentVoiceStatus(status);
    await refreshSessionStatus();
  } catch (error) {
    residentVoice.setCaptureState("idle");
    renderPresence("FAILED");
    voiceStatusEl.textContent = "Voice failed";
    showError(`Resident voice invocation failed: ${String(error)}`);
  }
}

async function submitText(text) {
  clearError();
  appendMessage("user", text);
  desktopState?.setPendingState("REASONING");
  renderPresence("REASONING");
  sendButton.disabled = true;
  localTurnPending = true;

  try {
    const response = await api.submitText(text, {
      enableThinking: thinkToggleEl?.getAttribute("aria-pressed") === "true",
      webSearch: searchToggleEl?.getAttribute("aria-pressed") !== "false",
    });
    conversation.setPresence("");
    desktopState?.renderTurnStatus(response.failure_reason ? "FAILED" : response.final_state);
    if (response.failure_reason) {
      showError(response.failure_reason);
    }
    if (response.context_usage) {
      updateContextUsage(response.context_usage);
    }
    conversation.renderTurn(
      { ...response, transcript: text, input_modality: "text" },
      { transcriptShown: true },
    );
    localTurnPending = false;
    await refreshSessionStatus();
  } catch (error) {
    conversation.setPresence("");
    desktopState?.renderTurnStatus("FAILED");
    showError(errorMessage(error));
    if (!inputEl.value) {
      inputEl.value = text;
    }
  } finally {
    localTurnPending = false;
    sendButton.disabled = false;
    inputEl.focus();
  }
}

const promptHistory = [];
let promptHistoryIndex = -1;
let promptHistoryDraft = "";

inputEl.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    if (event.shiftKey || event.isComposing) return;
    event.preventDefault();
    if (!sendButton.disabled) formEl.requestSubmit();
  } else if (event.key === "ArrowUp") {
    if (!promptHistory.length) return;
    if (inputEl.value.slice(0, inputEl.selectionStart).includes("\n")) return;
    if (promptHistoryIndex === -1 && inputEl.selectionStart !== 0 && inputEl.value) return;
    if (promptHistoryIndex === -1) {
      promptHistoryDraft = inputEl.value;
      promptHistoryIndex = promptHistory.length - 1;
    } else if (promptHistoryIndex > 0) {
      promptHistoryIndex -= 1;
    }
    inputEl.value = promptHistory[promptHistoryIndex];
    event.preventDefault();
  } else if (event.key === "ArrowDown") {
    if (promptHistoryIndex === -1) return;
    if (inputEl.value.slice(inputEl.selectionEnd).includes("\n")) return;
    if (promptHistoryIndex < promptHistory.length - 1) {
      promptHistoryIndex += 1;
      inputEl.value = promptHistory[promptHistoryIndex];
    } else {
      promptHistoryIndex = -1;
      inputEl.value = promptHistoryDraft;
    }
    event.preventDefault();
  }
});

inputEl.addEventListener("input", () => {
  if (promptHistoryIndex !== -1 && inputEl.value !== promptHistory[promptHistoryIndex]) {
    promptHistoryIndex = -1;
  }
});

formEl.addEventListener("submit", (event) => {
  event.preventDefault();
  const text = inputEl.value.trim();
  if (!text) return;
  if (!promptHistory.length || promptHistory[promptHistory.length - 1] !== text) {
    promptHistory.push(text);
  }
  promptHistoryIndex = -1;
  promptHistoryDraft = "";
  inputEl.value = "";
  submitText(text);
});

pttButton.addEventListener("click", (event) => {
  event.preventDefault();
  invokeResidentPtt();
});

for (const [el, key, fallback] of [
  [thinkToggleEl, "jarvis.composer.think", false],
  [searchToggleEl, "jarvis.composer.webSearch", false],
]) {
  if (!el) continue;
  let initial = fallback;
  try {
    const saved = globalThis.localStorage?.getItem(key);
    if (saved !== null && saved !== undefined) initial = saved === "true";
  } catch {}
  el.setAttribute("aria-pressed", String(initial));
  el.addEventListener("click", () => {
    const next = el.getAttribute("aria-pressed") !== "true";
    el.setAttribute("aria-pressed", String(next));
    try {
      globalThis.localStorage?.setItem(key, String(next));
    } catch {}
  });
}

if (residentModeEl) {
  residentModeEl.addEventListener("change", (event) => {
    setResidentVoiceMode(event.target.value).catch((error) => {
      showError(String(error));
      refreshResidentVoiceStatus().catch(() => undefined);
    });
  });
}

if (residentTtsVoiceEl) {
  residentTtsVoiceEl.addEventListener("change", () => {
    setResidentTtsVoice(residentTtsVoiceEl.value).catch((error) => showError(String(error)));
  });
}

if (modelSelectEl) {
  modelSelectEl.addEventListener("change", async () => {
    const nextId = modelSelectEl.value;
    if (!nextId || !api?.chooseLocalModel) return;
    clearError();
    modelSelectEl.disabled = true;
    try {
      const result = await api.chooseLocalModel(nextId);
      if (result.restart_required) {
        markRestartRequired("llm");
        updateSettingsRestartRequired(true);
        modelSelectPendingRestart = true;
      } else {
        modelSelectPendingRestart = false;
      }
      if (modelRestartButton) modelRestartButton.hidden = !modelSelectPendingRestart;
      await refreshModelSelector();
    } catch (error) {
      showError(errorMessage(error));
      await refreshModelSelector();
    } finally {
      modelSelectEl.disabled = modelSelectEl.options.length === 0 || !modelSelectEl.options[0].value;
    }
  });
}

if (modelRestartButton) {
  modelRestartButton.addEventListener("click", async () => {
    const label = modelRestartButton.textContent;
    modelRestartButton.disabled = true;
    modelRestartButton.textContent = "Restarting…";
    try {
      await applySavedChanges();
      await refreshModelSelector();
    } catch (error) {
      showError(errorMessage(error));
    } finally {
      modelRestartButton.textContent = label;
      modelRestartButton.disabled = false;
    }
  });
}

document.querySelector("#error-dismiss").addEventListener("click", () => {
  clearError();
  inputEl.focus();
});

advancedTriggerEl.addEventListener("click", () => {
  advancedDialogEl.showModal();
  updateSettingsRestartRequired(restartRequiredScopes().length > 0);
  openAdvancedCategory(lastAdvancedCategoryId).catch((error) => showError(String(error)));
});

advancedRestartButton.addEventListener("click", async () => {
  advancedRestartButton.disabled = true;
  advancedRestartTextEl.textContent = "Restarting the backend…";
  try {
    await applySavedChanges();
    // Remounting reloads the open category from the restarted backend and keeps its drafts.
    const active = advancedPanel.activeCategoryId();
    advancedPanel.closeActive();
    if (active) await openAdvancedCategory(active);
  } catch (error) {
    advancedRestartTextEl.textContent = `The restart failed: ${errorMessage(error)}`;
  } finally {
    advancedRestartButton.disabled = false;
  }
});

advancedCloseEl.addEventListener("click", () => closeAdvancedDialog());
// Escape closes a modal dialog natively; its cancel event is the last moment its content is laid out.
advancedDialogEl.addEventListener("cancel", () => rememberAdvancedScroll());

advancedDialogEl.addEventListener("click", (event) => {
  // A click reported against the dialog itself landed on the backdrop, not on panel content.
  if (event.target === advancedDialogEl) closeAdvancedDialog();
});

// showModal() gives Escape dismissal, focus containment and focus return for free; this single
// hook therefore covers Escape, the Close button and a backdrop click alike.
advancedDialogEl.addEventListener("close", () => {
  advancedPanel.closeActive();
  renderAdvancedRail();
  updateSettingsRestartRequired(restartRequiredScopes().length > 0);
  refreshModelSelector();
});

advancedRailEl.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-category]");
  if (!button) return;
  // Each panel focuses its own heading once mounted, so the rail does not claim focus itself.
  openAdvancedCategory(button.dataset.category).catch((error) => showError(String(error)));
});

if (wakeToggleEl) {
  wakeToggleEl.addEventListener("click", () => {
    api.toggleWakeMonitor()
      .then(renderWakeStatusPayload)
      .catch((error) => showError(String(error)));
  });
}

async function restartOrStartBackend() {
  clearError();
  const startupState = document.getElementById("startup-state");
  const stateVal = startupState?.dataset.state;
  if (stateVal === "FAILED" || stateVal === "BACKEND_UNAVAILABLE") {
    await startDesktop();
  } else {
    await restartBackendForSettings();
  }
}

if (retryStartButton) {
  retryStartButton.addEventListener("click", (event) => {
    event.stopPropagation();
    retryStartButton.disabled = true;
    restartOrStartBackend()
      .catch((error) => showError(errorMessage(error)))
      .finally(() => {
        retryStartButton.disabled = false;
      });
  });
}

if (settingsRestartRequiredEl) {
  settingsRestartRequiredEl.setAttribute("role", "button");
  settingsRestartRequiredEl.setAttribute("tabindex", "0");
  settingsRestartRequiredEl.title = "Click to restart backend now";
  const triggerRestart = () => {
    applySavedChanges().catch((error) => showError(errorMessage(error)));
  };
  settingsRestartRequiredEl.addEventListener("click", triggerRestart);
  settingsRestartRequiredEl.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      triggerRestart();
    }
  });
}

const systemStateCardEl = document.querySelector(".system-state-card");
if (systemStateCardEl) {
  systemStateCardEl.title = "Open diagnostics";
  systemStateCardEl.setAttribute("role", "button");
  systemStateCardEl.setAttribute("tabindex", "0");
  // Opens the section that explains the current state; a ready system opens the group alone.
  const openDiagnostics = () => {
    const stateVal = document.getElementById("startup-state")?.dataset.state;
    diagnosticsEl.open = true;
    let detail = null;
    if (stateVal === "DEGRADED" || document.body.dataset.degraded === "true") detail = document.querySelector(".degraded-detail");
    else if (stateVal === "FAILED" || stateVal === "BACKEND_UNAVAILABLE") detail = document.querySelector(".backend-diagnostics");
    if (detail) detail.open = true;
    (detail || diagnosticsEl).scrollIntoView?.({ block: "nearest" });
  };
  systemStateCardEl.addEventListener("click", openDiagnostics);
  systemStateCardEl.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      openDiagnostics();
    }
  });
}

if (pttButton) {
  pttButton.title = "Push to talk (Ctrl+Space)";
}

// Ctrl+Space types nothing, so it starts voice from the message box too and leaves the draft alone.
window.addEventListener("keydown", (event) => {
  if (!event.ctrlKey || event.code !== "Space" || event.repeat) return;
  if (document.querySelector("dialog[open]")) return;
  event.preventDefault();
  invokeResidentPtt();
});

// A reload keeps the backend and its session; closing the window shuts both down natively.
window.addEventListener("beforeunload", () => {
  stopAllPolling();
});

async function startApp() {
  applyStored();
  retryStartButton.disabled = true;
  await startDesktop();
  retryStartButton.disabled = false;
}

startApp();
