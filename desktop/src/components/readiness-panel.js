import { appendText } from "./ui/dom.js";
import { humanize } from "./ui/format.js";

const FAMILY_ORDER = ["llm", "stt", "tts", "wake"];

const FAMILY_LABELS = {
  stt: "Speech to text",
  tts: "Voice output",
  llm: "Language model",
  wake: "Wake word",
  ptt: "Push to talk",
};

const FAILED_REASON_TOKENS = ["MISSING", "unavailable"];

function appendCloudEscalation(payload, containerEl) {
  const escalation = document.createElement("div");
  escalation.className = "readiness-escalation";
  const escalationLabel = document.createElement("span");
  escalationLabel.className = "readiness-escalation-label";
  escalationLabel.textContent = "Cloud escalation";
  const escalationValue = document.createElement("span");
  escalationValue.className = "readiness-escalation-value status-value";
  const isEnabled = Boolean(payload?.cloud_escalation_enabled);
  escalationValue.dataset.status = isEnabled ? "positive" : "neutral";
  escalationValue.textContent = isEnabled ? "On" : "Off";
  escalation.append(escalationLabel, escalationValue);
  containerEl.appendChild(escalation);
}

function orderedFamilies(families) {
  const entries = families || {};
  const ordered = FAMILY_ORDER.filter((name) => entries[name]).map((name) => entries[name]);
  const remaining = Object.keys(entries)
    .filter((name) => !FAMILY_ORDER.includes(name))
    .sort()
    .map((name) => entries[name]);
  return [...ordered, ...remaining];
}

function classifyFamily(family) {
  if (family?.ready) return "ready";
  const reason = String(family?.reason || "");
  return FAILED_REASON_TOKENS.some((token) => reason.includes(token)) ? "failed" : "degraded";
}

function appendFamilyRow(family, listEl) {
  const item = document.createElement("li");
  const state = classifyFamily(family);
  const reason = family.reason || "No reason was reported.";
  item.className = `family readiness-family ${state}`;
  item.dataset.family = family.family || "unknown";
  item.dataset.readinessState = state;
  item.title = `${state}: ${reason}`;

  appendText(item, FAMILY_LABELS[family.family] || humanize(family.family || "unknown"), "strong");
  appendText(item, [family.runtime, family.device].filter(Boolean).join(" on ") || "No runtime selected", "span", "family-runtime");
  if (state !== "ready") appendText(item, reason, "span", "family-reason");
  listEl.appendChild(item);
}

function readinessRows(families) {
  const rows = orderedFamilies(families);
  const ptt = {
    family: "ptt",
    runtime: "microphone",
    ready: true,
    reason: "Manual push-to-talk capture is available from the desktop voice controls.",
  };
  const llmIndex = rows.findIndex((family) => family?.family === "llm");
  rows.splice(llmIndex >= 0 ? llmIndex + 1 : 0, 0, ptt);
  return rows;
}

export function renderReadiness(readinessPayload, containerEl) {
  if (!containerEl) return;

  containerEl.replaceChildren();
  containerEl.classList.remove("empty");

  if (!readinessPayload || typeof readinessPayload !== "object") {
    containerEl.textContent = "Readiness payload unavailable.";
    containerEl.classList.add("empty");
    return;
  }

  const list = document.createElement("ul");
  list.className = "families readiness-family-list";
  for (const family of readinessRows(readinessPayload.families)) {
    appendFamilyRow(family, list);
  }
  containerEl.appendChild(list);
  appendCloudEscalation(readinessPayload, containerEl);
}
