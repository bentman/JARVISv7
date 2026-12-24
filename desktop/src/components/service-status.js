import { appendText } from "./ui/dom.js";

const SERVICE_LABELS = {
  redis: "Redis cache",
  searxng: "SearXNG search",
};

const STATE_LABELS = { reachable: "Reachable", unavailable: "Unavailable", off: "Off" };

function serviceLabel(name) {
  return SERVICE_LABELS[name] || name;
}

function statusKind(status) {
  if (status?.reachable) return "reachable";
  return status?.reason === "not configured" ? "off" : "unavailable";
}

function searxngDetail(status) {
  if (statusKind(status) === "off") return "not configured";
  const reason = String(status?.reason || "unknown");
  const container = reason.includes("container reachable") || status?.reachable ? "container reachable" : "container unavailable";
  const json = reason.includes("json usable") ? "json usable" : "json not enabled";
  return `${container}; ${json}`;
}

function serviceDetail(name, status) {
  if (name === "redis") {
    return status?.reachable && status?.endpoint ? status.endpoint : status?.reason || "unknown";
  }
  if (name === "searxng") {
    return searxngDetail(status);
  }
  return status?.reason || "unknown";
}

// A working or switched-off service needs no explanation; SearXNG without JSON is reachable but cannot be searched.
function needsAttention(name, status) {
  if (statusKind(status) === "off") return false;
  return !status?.reachable || (name === "searxng" && !String(status.reason || "").includes("json usable"));
}

function renderLine(name, status) {
  const row = document.createElement("div");
  const kind = statusKind(status);
  const detail = serviceDetail(name, status);
  row.className = "service-status-row";
  row.title = detail;

  const dot = appendText(row, "", "span", "service-status-dot");
  dot.dataset.status = kind;
  const label = appendText(row, serviceLabel(name), "strong");
  appendText(label, " optional", "small");
  const state = appendText(row, STATE_LABELS[kind], "span", "service-status-state");
  state.dataset.status = kind;
  if (needsAttention(name, status)) appendText(row, detail, "span", "service-status-detail");
  return row;
}

export function renderServiceStatus(servicesPayload, containerEl) {
  if (!servicesPayload) {
    containerEl.textContent = "Service status unavailable.";
    return;
  }

  const rows = [];
  for (const name of ["redis", "searxng"]) {
    rows.push(renderLine(name, servicesPayload[name]));
  }
  containerEl.replaceChildren(...rows);
}
