import { createAppearanceControls } from "./appearance-controls.js";
import { createRenderStateKeeper } from "./render-state.js";
import { appendText, button, buttonRow, field as labeledField } from "./ui/dom.js";
import { errorMessage } from "./ui/format.js";
import { disclosure, renderPanelHeader, section as panelSection } from "./ui/panel.js";

// Operator words for the settings this panel knows; anything else shows the backend's description.
const FIELD_LABELS = {
  JARVIS_LANGUAGE: "Assistant language",
  SEARXNG_PORT: "Port",
  SEARXNG_BASE_URL: "Server address",
  TAVILY_API_KEY: "API key",
};

const FIELD_HELP = {
  SEARXNG_BASE_URL: "Leave empty to use the server on this computer.",
};

// Each search service shows its own settings only while it is on.
const SEARCH_SERVICES = [
  { toggle: "USE_SEARXNG", name: "SearXNG", about: "Your own SearXNG server.", keys: ["SEARXNG_PORT", "SEARXNG_BASE_URL"] },
  { toggle: "USE_DDGS", name: "DuckDuckGo", about: "Nothing to set up.", keys: [] },
  { toggle: "USE_TAVILY", name: "Tavily", about: "Needs a Tavily API key.", keys: ["TAVILY_API_KEY"] },
];

const restartScopes = new Set();

let activeContainer = null;
let keeper = null;
let loadedFields = [];
let fieldControls = new Map();
let statusEl = null;
let dirtyEl = null;
let saveButton = null;
let discardButton = null;
let serviceSettings = [];
let settingsGeneration = 0;
let restartRequiredChangeHandler = null;
let getConfigHandler = null;
let writeConfigHandler = null;

export function restartScopeDisables(scopes, scope) {
  return [...(scopes || [])].includes(scope);
}

export function restartRequiredScopes() {
  return [...restartScopes];
}

export function clearRestartRequired() {
  restartScopes.clear();
  notifyRestartRequiredChange();
  if (activeContainer) renderPanel(activeContainer, loadedFields);
}

export function markRestartRequired(scope) {
  restartScopes.add(scope);
  notifyRestartRequiredChange();
  // Only the operator form is rendered here; a provider-scoped mark must not repaint it.
  if (activeContainer && scope === "operator") renderPanel(activeContainer, loadedFields);
}

function operatorRestartRequired() {
  return restartScopeDisables(restartScopes, "operator");
}

function anyRestartRequired() {
  return restartScopes.size > 0;
}

function fieldLabel(field) {
  return FIELD_LABELS[field.key] || String(field.description || field.key).replace(/\.$/, "");
}

function isBooleanField(field) {
  return !field.secret && ["true", "false"].includes(String(field.value || "").toLowerCase());
}

function currentFieldValue(field, control) {
  if (field.secret) return control.value.trim();
  if (control.type === "checkbox") return control.checked ? "true" : "false";
  return control.value;
}

function fieldChanged(field, control) {
  if (field.secret) return currentFieldValue(field, control) !== "";
  return currentFieldValue(field, control) !== String(field.value ?? "");
}

function changedFields() {
  const changed = {};
  for (const field of loadedFields) {
    const control = fieldControls.get(field.key);
    if (control && fieldChanged(field, control)) changed[field.key] = currentFieldValue(field, control);
  }
  return changed;
}

function updateDirtyState() {
  for (const { toggle, body } of serviceSettings) {
    body.hidden = (toggle.type === "checkbox" ? String(toggle.checked) : toggle.value) !== "true";
  }
  if (!dirtyEl) return;
  const count = Object.keys(changedFields()).length;
  const locked = operatorRestartRequired();
  if (locked) dirtyEl.textContent = "Restart the backend to make more changes.";
  else if (count) dirtyEl.textContent = `${count} unsaved change${count === 1 ? "" : "s"}`;
  else dirtyEl.textContent = "Language and search changes apply after a restart.";
  saveButton.disabled = locked || !count;
  discardButton.hidden = locked || !count;
}

function discardChanges() {
  for (const field of loadedFields) {
    const control = fieldControls.get(field.key);
    if (!control) continue;
    if (control.type === "checkbox") control.checked = String(field.value).toLowerCase() === "true";
    else control.value = field.secret ? "" : field.value ?? "";
  }
  setStatus("");
  updateDirtyState();
}

function setStatus(message, kind = "notice") {
  if (!statusEl) return;
  statusEl.textContent = message;
  statusEl.className = kind === "error" ? "panel-error" : "panel-notice";
}

function notifyRestartRequiredChange() {
  if (restartRequiredChangeHandler) {
    restartRequiredChangeHandler(anyRestartRequired(), { scopes: restartRequiredScopes() });
  }
}

function renderField(field, { label: labelText = fieldLabel(field), help = FIELD_HELP[field.key] || "" } = {}) {
  const input = Array.isArray(field.options) && field.options.length > 0 ? document.createElement("select") : document.createElement("input");

  input.name = field.key;
  input.title = field.key;
  input.disabled = !field.editable || operatorRestartRequired();
  // Secrets are never kept as drafts; everything else survives a re-render.
  if (!field.secret) input.dataset.draftKey = `setting:${field.key}`;

  if (field.secret) {
    input.type = "password";
    input.value = "";
    input.placeholder = field.has_value ? "Stored. Enter a new one to replace it." : "Not set";
  } else if (input.tagName === "SELECT") {
    for (const optionValue of field.options) {
      const option = document.createElement("option");
      option.value = optionValue;
      option.textContent = optionValue;
      input.appendChild(option);
    }
    input.value = field.value || field.options[0] || "";
  } else if (isBooleanField(field)) {
    input.type = "checkbox";
    input.checked = String(field.value).toLowerCase() === "true";
  } else {
    input.type = "text";
    input.value = field.value ?? "";
  }

  input.addEventListener("input", updateDirtyState);
  input.addEventListener("change", updateDirtyState);
  fieldControls.set(field.key, input);

  if (input.type === "checkbox") {
    const label = document.createElement("label");
    label.className = "panel-choice";
    label.appendChild(input);
    appendText(label, labelText);
    if (help) appendText(label, help, "span", "panel-help");
    return label;
  }
  return labeledField(labelText, input, { help });
}

function fieldSectionTitle(field) {
  return field.section || "Operator";
}

function groupedFields(fields) {
  const groups = [];
  for (const field of fields) {
    const title = fieldSectionTitle(field);
    let group = groups.find((candidate) => candidate.title === title);
    if (!group) {
      group = { title, primary: [], advanced: [] };
      groups.push(group);
    }
    if (field.advanced) group.advanced.push(field);
    else group.primary.push(field);
  }
  return groups;
}

function renderFieldGroup(group) {
  const section = panelSection(group.title);
  const columns = document.createElement("div");
  columns.className = "panel-columns";
  for (const field of group.primary) columns.appendChild(renderField(field));
  section.appendChild(columns);
  if (group.advanced.length > 0) {
    const more = disclosure("More options", `settings:${group.title}`);
    for (const field of group.advanced) more.appendChild(renderField(field));
    section.appendChild(more);
  }
  return section;
}

function renderSearchServices(fields) {
  const section = panelSection("Web search");
  appendText(section, "Turn on the services JARVIS may use to look things up.", "p", "panel-help");
  for (const service of SEARCH_SERVICES) {
    const toggle = fields.get(service.toggle);
    if (!toggle) continue;
    const row = document.createElement("div");
    row.className = "settings-service";
    row.appendChild(renderField(toggle, { label: service.name, help: service.about }));
    const settings = service.keys.map((key) => fields.get(key)).filter(Boolean);
    if (settings.length) {
      const body = document.createElement("div");
      body.className = "panel-columns settings-service-body";
      for (const field of settings) body.appendChild(renderField(field));
      row.appendChild(body);
      serviceSettings.push({ toggle: fieldControls.get(service.toggle), body });
    }
    section.appendChild(row);
  }
  return section;
}

function settingsHeader() {
  return renderPanelHeader("Settings", { purpose: "Language, look, and where JARVIS searches the web." });
}

function renderMessage(containerEl, text, kind = "panel-help") {
  const message = document.createElement("p");
  message.className = kind;
  message.textContent = text;
  containerEl.replaceChildren(settingsHeader(), message);
}

function renderMissingEnv(containerEl) {
  renderMessage(containerEl, "Create a .env file (copy .env.example) before operator settings can be edited.", "panel-error");
}

function renderPanel(containerEl, fields) {
  loadedFields = (fields || []).filter((field) => !field.key.startsWith("REDIS_"));
  fieldControls = new Map();
  serviceSettings = [];

  const byKey = new Map(loadedFields.map((field) => [field.key, field]));
  const placed = new Set(["JARVIS_LANGUAGE"]);
  for (const service of SEARCH_SERVICES) {
    // Settings of a service without its toggle fall through to their backend section.
    if (byKey.has(service.toggle)) for (const key of [service.toggle, ...service.keys]) placed.add(key);
  }

  const form = document.createElement("form");
  const language = byKey.get("JARVIS_LANGUAGE");
  if (language) {
    const section = panelSection("Language");
    const columns = document.createElement("div");
    columns.className = "panel-columns";
    columns.appendChild(renderField(language));
    section.appendChild(columns);
    form.appendChild(section);
  }
  form.appendChild(createAppearanceControls());
  if (SEARCH_SERVICES.some((service) => byKey.has(service.toggle))) form.appendChild(renderSearchServices(byKey));
  for (const group of groupedFields(loadedFields.filter((field) => !placed.has(field.key)))) {
    form.appendChild(renderFieldGroup(group));
  }

  dirtyEl = document.createElement("p");
  dirtyEl.className = "panel-help";
  statusEl = document.createElement("p");
  statusEl.setAttribute("aria-live", "polite");
  saveButton = button("Save changes", { type: "submit", focusKey: "settings:save" });
  discardButton = button("Discard", { focusKey: "settings:discard", onClick: discardChanges });
  const footer = document.createElement("div");
  footer.className = "settings-footer";
  footer.append(dirtyEl, statusEl, buttonRow(discardButton, saveButton));
  form.appendChild(footer);
  form.addEventListener("submit", saveSettings);

  const children = [settingsHeader(), form];
  if (keeper) keeper.render(...children);
  else containerEl.replaceChildren(...children);
  updateDirtyState();
}

async function saveSettings(event) {
  event.preventDefault();
  if (!writeConfigHandler) {
    setStatus("Save unavailable.");
    return;
  }
  const fields = changedFields();
  if (Object.keys(fields).length === 0) {
    setStatus("No changes to save.");
    return;
  }
  let payload;
  try {
    payload = await writeConfigHandler(fields);
  } catch (error) {
    setStatus(errorMessage(error, "Save failed."), "error");
    return;
  }
  // The saved values are now the known values, so a re-render shows them rather than the
  // values that were loaded before the save.
  const written = new Set(payload.written || []);
  loadedFields = loadedFields.map((item) => (
    written.has(item.key) && !item.secret ? { ...item, value: fields[item.key] } : item
  ));
  // markRestartRequired re-renders, which replaces statusEl, so report the outcome afterwards.
  markRestartRequired("operator");
  const rejected = payload.rejected?.length ?? 0;
  setStatus(
    rejected ? `Saved ${written.size}; ${rejected} could not be saved.` : `Saved ${written.size} setting${written.size === 1 ? "" : "s"}.`,
    rejected ? "error" : "notice",
  );
}

function settingsStale(request, containerEl) {
  return request !== settingsGeneration || activeContainer !== containerEl;
}

async function loadSettings(containerEl) {
  const request = ++settingsGeneration;
  if (!getConfigHandler) {
    renderMessage(containerEl, "Settings unavailable.", "panel-error");
    return;
  }
  let payload;
  try {
    payload = await getConfigHandler();
  } catch (error) {
    if (settingsStale(request, containerEl)) return;
    renderMessage(containerEl, errorMessage(error, "Settings unavailable."), "panel-error");
    return;
  }
  if (settingsStale(request, containerEl)) return;
  if (payload.detail?.error === "env_file_missing") {
    renderMissingEnv(containerEl);
    return;
  }
  renderPanel(containerEl, payload.fields || []);
}

export async function openSettings(containerEl, options = {}) {
  activeContainer = containerEl;
  restartRequiredChangeHandler = options.onRestartRequiredChange || restartRequiredChangeHandler;
  getConfigHandler = options.getOperatorConfig || getConfigHandler;
  writeConfigHandler = options.writeOperatorConfig || writeConfigHandler;
  if (!keeper || keeper.container !== containerEl) keeper = Object.assign(createRenderStateKeeper(containerEl), { container: containerEl });
  containerEl.hidden = false;
  if (!loadedFields.length) renderMessage(containerEl, "Loading settings…");
  notifyRestartRequiredChange();
  await loadSettings(containerEl);
  keeper.release();
  containerEl.querySelector("h2")?.focus();
}

export function closeSettings() {
  if (!activeContainer) return;
  keeper?.retain();
  activeContainer.hidden = true;
  activeContainer.replaceChildren();
  activeContainer = null;
  settingsGeneration += 1;
  loadedFields = [];
  fieldControls = new Map();
  statusEl = null;
  dirtyEl = null;
  notifyRestartRequiredChange();
}
