import { appendText } from "./ui/dom.js";
import { formatTime, formatValue } from "./ui/format.js";

function appendField(containerEl, label, value) {
  const row = document.createElement("div");
  row.className = "wake-indicator-field";

  const labelEl = document.createElement("span");
  labelEl.className = "wake-indicator-label";
  labelEl.textContent = label;

  const valueEl = document.createElement("span");
  valueEl.className = "wake-indicator-value";
  valueEl.textContent = value;

  row.append(labelEl, valueEl);
  containerEl.appendChild(row);
}

// The indicator states whether wake is listening and, when it cannot, why; `fieldsEl` holds the
// provider and detection evidence inside a disclosure the shell owns, so a refresh never closes it.
export function renderWakeStatus(wakePayload, containerEl, fieldsEl = null) {
  if (!containerEl) return;

  const available = Boolean(wakePayload?.available);
  const active = Boolean(wakePayload?.active || wakePayload?.enabled);
  const monitoring = Boolean(wakePayload?.monitoring);
  const reason = wakePayload?.reason || "";

  containerEl.replaceChildren();
  let summary = "Unavailable. Use Talk instead.";
  if (available) summary = monitoring || wakePayload?.active ? "Listening for the wake word." : "Not listening. Use Talk, or start it here.";
  appendText(containerEl, summary, "p", "wake-indicator-summary");
  if (!available && reason) appendText(containerEl, reason, "p", "status-problem");

  containerEl.dataset.available = String(available);
  containerEl.dataset.active = String(active);
  containerEl.dataset.monitoring = String(monitoring);

  if (!fieldsEl) return;
  fieldsEl.replaceChildren();
  appendField(fieldsEl, "Provider", wakePayload?.provider || "Unknown");
  appendField(fieldsEl, "Available", formatValue(available));
  appendField(fieldsEl, "Enabled", formatValue(active));
  appendField(fieldsEl, "Listening", formatValue(monitoring));
  appendField(fieldsEl, "Detections", String(Number(wakePayload?.detection_count || 0)));
  appendField(fieldsEl, "Last detected", wakePayload?.last_detected ? formatTime(wakePayload.last_detected) : "Never");
  appendField(fieldsEl, "Score / threshold", `${formatDiagnostic(wakePayload?.last_score)} / ${formatDiagnostic(wakePayload?.threshold)}`);
  if (available && reason) appendField(fieldsEl, "Reason", reason);
}

function formatDiagnostic(value) {
  return Number.isFinite(Number(value)) ? Number(value).toFixed(3) : "n/a";
}
