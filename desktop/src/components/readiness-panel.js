import { appendText } from "./ui/dom.js";
import { humanize } from "./ui/format.js";

const FAMILY_ORDER = ["llm", "stt", "tts", "wake"];

const FAMILY_LABELS = {
  stt: "Speech to text",
  tts: "Voice output",
  llm: "Language model",
  wake: "Wake word",
};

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
  return family?.ready ? "ready" : "failed";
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
  for (const family of orderedFamilies(readinessPayload.families)) {
    appendFamilyRow(family, list);
  }
  containerEl.appendChild(list);
}
