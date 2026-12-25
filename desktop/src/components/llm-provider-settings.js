import { createModelDownload, createModelExplorer } from "./model-explorer.js";
import { createModelLibrary } from "./model-library.js";
import { createRenderStateKeeper } from "./render-state.js";
import { confirmDestructive } from "./ui/confirm.js";
import { button, buttonRow, field, listRow, option, statusBadge } from "./ui/dom.js";
import { errorMessage, humanize, statusText } from "./ui/format.js";
import { disclosure, renderPanelHeader, section as panelSection, splitView } from "./ui/panel.js";

export const PROVIDER_TYPES = {
  unsloth: {
    label: "Unsloth (Local)",
    kind: "openai_compatible",
    endpoint: "http://127.0.0.1:4444/v1",
    context_window: 8192,
    timeout_seconds: 60,
    model: "default",
    fixedEndpoint: false,
    defaultName: "Unsloth Local",
  },
  llama_cpp: {
    label: "llama.cpp (Local)",
    kind: "openai_compatible",
    endpoint: "http://127.0.0.1:8080/v1",
    context_window: 8192,
    timeout_seconds: 60,
    model: "default",
    fixedEndpoint: false,
    defaultName: "llama.cpp Local",
  },
  ollama: {
    label: "Ollama (Local)",
    kind: "ollama",
    endpoint: "http://127.0.0.1:11434",
    context_window: 8192,
    timeout_seconds: 60,
    model: "llama3.2",
    fixedEndpoint: false,
    defaultName: "Ollama Local",
  },
  vllm: {
    label: "vLLM (Local)",
    kind: "openai_compatible",
    endpoint: "http://127.0.0.1:8000/v1",
    context_window: 8192,
    timeout_seconds: 60,
    model: "default",
    fixedEndpoint: false,
    defaultName: "vLLM Local",
  },
  openai_compatible: {
    label: "Custom OpenAI-compatible",
    kind: "openai_compatible",
    endpoint: "http://127.0.0.1:8080/v1",
    context_window: 8192,
    timeout_seconds: 60,
    model: "custom",
    fixedEndpoint: false,
    defaultName: "Custom OpenAI-compatible",
  },
  openai: {
    label: "OpenAI (Cloud)",
    kind: "openai",
    endpoint: "https://api.openai.com/v1",
    context_window: 128000,
    timeout_seconds: 60,
    model: "gpt-4o-mini",
    fixedEndpoint: true,
    defaultName: "OpenAI Cloud",
  },
  anthropic: {
    label: "Anthropic (Cloud)",
    kind: "anthropic",
    endpoint: "https://api.anthropic.com/v1",
    context_window: 200000,
    timeout_seconds: 60,
    model: "claude-sonnet-5-5",
    fixedEndpoint: true,
    defaultName: "Anthropic Cloud",
  },
};

const KNOWN_DEFAULT_NAMES = new Set([
  ...Object.values(PROVIDER_TYPES).map((p) => p.defaultName),
  ...Object.values(PROVIDER_TYPES).map((p) => p.label),
  "",
]);

const KIND_LABELS = {
  managed_llama_cpp: "Managed llama.cpp",
  ollama: "Ollama",
  openai_compatible: "OpenAI-compatible",
  openai: "OpenAI",
  anthropic: "Anthropic",
};

let pendingProfileFeedback = null;

export function profileToProviderType(profile) {
  if (!profile) return "llama_cpp";
  if (profile.kind === "managed_llama_cpp") return "llama_cpp";
  if (profile.kind === "ollama") return "ollama";
  if (profile.kind === "openai") return "openai";
  if (profile.kind === "anthropic") return "anthropic";
  if (profile.kind === "openai_compatible") {
    const ep = String(profile.endpoint || "");
    if (ep.includes(":4444")) return "unsloth";
    if (ep.includes(":8080")) return "llama_cpp";
    if (ep.includes(":8000")) return "vllm";
    return "openai_compatible";
  }
  return "openai_compatible";
}

function element(tagName, text = "", className = "") {
  const value = document.createElement(tagName);
  value.textContent = text;
  if (className) value.className = className;
  return value;
}

function setStatus(node, text, kind = "notice") {
  node.textContent = text;
  node.className = kind === "error" ? "panel-error" : "panel-notice";
}

function profileActiveStatus(profile, selection) {
  if (!profile) return null;
  if (profile.profile_id === selection?.primary_profile_id) return "Answers first";
  if (profile.profile_id === selection?.local_fallback_profile_id) return "Fallback";
  if (profile.profile_id === selection?.cloud_profile_id) return "Cloud";
  return null;
}

function profileOption(profile, selectedId) {
  return option(profile.profile_id, profile.name, profile.profile_id === selectedId);
}

function profileMeta(profile) {
  const typeLabel = PROVIDER_TYPES[profileToProviderType(profile)]?.label || humanize(profile.kind, KIND_LABELS);
  return [profile.builtin ? "Built in" : typeLabel, profile.model].filter(Boolean).join(", ");
}

function fillProfileSelect(select, profiles, selectedId, emptyLabel = null) {
  select.replaceChildren();
  if (emptyLabel !== null) select.appendChild(option("", emptyLabel, !selectedId));
  for (const profile of profiles) select.appendChild(profileOption(profile, selectedId));
}

function selectedProfile(profiles, profileId) {
  return profiles.find((profile) => profile.profile_id === profileId) || null;
}

function localProfiles(profiles) {
  return profiles.filter(
    (profile) =>
      ["managed_llama_cpp", "ollama", "openai_compatible"].includes(profile.kind) &&
      !profile.cloud_eligible,
  );
}

function cloudProfiles(profiles) {
  return profiles.filter((profile) => profile.cloud_eligible);
}

function profilePayload(controls) {
  const selectedType = PROVIDER_TYPES[controls.type.value] || PROVIDER_TYPES.openai_compatible;
  return {
    name: controls.name.value.trim(),
    kind: selectedType.kind,
    endpoint: selectedType.fixedEndpoint ? selectedType.endpoint : controls.endpoint.value.trim() || null,
    model: controls.model.value.trim() || null,
    context_window: Number(controls.context.value) || selectedType.context_window,
    timeout_seconds: Number(controls.timeout.value) || selectedType.timeout_seconds,
    api_key: controls.credential.value.trim() || null,
    clear_api_key: controls.removeCredential.checked,
  };
}

export function providerSelectionPayload(primaryId, fallbackId, escalationEnabled, cloudId) {
  return {
    primary_profile_id: primaryId,
    local_fallback_profile_id: fallbackId || null,
    cloud_escalation_enabled: Boolean(escalationEnabled),
    cloud_profile_id: cloudId || null,
  };
}

export function defaultEditingProfile(profiles, selection, preferredProfileId = null) {
  const available = Array.isArray(profiles) ? profiles : [];
  return (
    selectedProfile(available, preferredProfileId) ||
    available.find((profile) => !profile.builtin) ||
    selectedProfile(available, selection?.primary_profile_id) ||
    available[0] ||
    null
  );
}

export function builtinProfileNotice(profile) {
  return profile?.builtin
    ? "JARVIS manages this profile, so it cannot be edited. Duplicate it to make a version you can change."
    : "";
}

export function providerRestartDisabled(scopes) {
  return [...(scopes || [])].includes("provider");
}

export function providerChoiceGroups(profiles) {
  return {
    local: localProfiles(profiles).map((profile) => profile.profile_id),
    cloud: cloudProfiles(profiles).map((profile) => profile.profile_id),
  };
}

function updateEndpointState(controls, builtin = false) {
  const selectedType = PROVIDER_TYPES[controls.type.value] || PROVIDER_TYPES.openai_compatible;
  const isFixed = selectedType.fixedEndpoint;
  controls.endpoint.disabled = builtin || isFixed;
  controls.endpoint.placeholder = isFixed
    ? "Provider endpoint is fixed"
    : selectedType.endpoint;
  if (!builtin && isFixed) {
    controls.endpoint.value = selectedType.endpoint;
  }
}

function setProfileFields(profile, controls, selection = null) {
  const editable = Boolean(profile && !profile.builtin);
  const typeKey = profileToProviderType(profile);
  const typePreset = PROVIDER_TYPES[typeKey] || PROVIDER_TYPES.llama_cpp;

  controls.type.value = typeKey;
  controls.name.value = profile?.name || typePreset.defaultName;
  controls.endpoint.value = profile?.endpoint || (profile ? "" : typePreset.endpoint);
  controls.model.value = profile?.model || (profile ? "" : typePreset.model);
  controls.context.value = String(profile?.context_window || typePreset.context_window);
  controls.timeout.value = String(profile?.timeout_seconds || typePreset.timeout_seconds);
  controls.credential.value = "";
  controls.credential.placeholder = profile?.has_secret ? "Stored. Enter a new one to replace it." : "Only if the server needs one";
  controls.removeCredential.checked = false;
  controls.removeCredential.disabled = !editable || !profile?.has_secret;

  for (const control of [
    controls.name,
    controls.type,
    controls.endpoint,
    controls.model,
    controls.context,
    controls.timeout,
    controls.credential,
  ]) {
    control.disabled = !editable && Boolean(profile);
  }

  const activeRole = profileActiveStatus(profile, selection);
  controls.heading.textContent = profile?.name || "New profile";

  if (controls.notice) {
    controls.notice.textContent = builtinProfileNotice(profile);
    controls.notice.hidden = !profile?.builtin;
  }

  controls.save.textContent = profile ? "Save profile" : "Create profile";
  controls.save.disabled = Boolean(profile?.builtin);

  const isProtectedActive = Boolean(activeRole);
  controls.delete.disabled = !profile || profile.builtin || isProtectedActive;
  if (isProtectedActive) {
    controls.delete.title = "This profile is in use. Choose another one in the order above before deleting it.";
  } else if (profile?.builtin) {
    controls.delete.title = "Built-in profiles cannot be deleted.";
  } else {
    controls.delete.title = "Delete this profile";
  }

  controls.test.disabled = false;
  updateEndpointState(controls, profile?.builtin === true);
}

export function createLlmProviderSettings(payload, handlers, callbacks = {}) {
  const profiles = Array.isArray(payload?.profiles) ? payload.profiles : [];
  const selection = payload?.selection || {};
  const section = document.createElement("section");
  section.className = "model-provider-settings";

  const status = element("p");
  status.setAttribute("aria-live", "polite");
  const locked = providerRestartDisabled(callbacks.restartScopes);

  const route = panelSection("Order of use");
  const primary = document.createElement("select");
  const fallback = document.createElement("select");
  const escalation = document.createElement("input");
  const cloud = document.createElement("select");
  const warning = element("p", "", "panel-help");
  const saveSelection = button("Save order", { variant: "primary", focusKey: "provider:save-selection" });

  escalation.type = "checkbox";
  escalation.checked = Boolean(selection.cloud_escalation_enabled);
  primary.dataset.draftKey = "provider-selection:primary";
  fallback.dataset.draftKey = "provider-selection:fallback";
  escalation.dataset.draftKey = "provider-selection:escalation";
  cloud.dataset.draftKey = "provider-selection:cloud";
  fillProfileSelect(primary, profiles, selection.primary_profile_id);
  fillProfileSelect(fallback, localProfiles(profiles), selection.local_fallback_profile_id, "Nothing else");
  fillProfileSelect(cloud, cloudProfiles(profiles), selection.cloud_profile_id, "No cloud profile");
  cloud.disabled = !escalation.checked;

  const renderWarning = () => {
    const profile = selectedProfile(profiles, primary.value);
    warning.textContent = profile?.cloud_eligible
      ? "Your first model is in the cloud, so parts of each conversation and your memories may be sent to it."
      : escalation.checked
        ? "The cloud model can be used when you ask for it or when a local model fails."
        : "No cloud model is used.";
  };
  primary.addEventListener("change", renderWarning);
  escalation.addEventListener("change", () => {
    cloud.disabled = !escalation.checked;
    renderWarning();
  });
  renderWarning();

  const escalationLabel = document.createElement("label");
  escalationLabel.className = "panel-choice";
  escalationLabel.append(escalation, element("span", "Allow cloud use"));
  const cloudControls = document.createElement("div");
  cloud.setAttribute("aria-label", "Cloud model");
  cloudControls.append(escalationLabel, cloud);

  const steps = document.createElement("ol");
  steps.className = "model-route";
  for (const [className, control] of [
    ["model-route-step", field("Answers first", primary)],
    ["model-route-step", field("If that fails", fallback)],
    ["model-route-step model-route-cloud", cloudControls],
  ]) {
    const step = document.createElement("li");
    step.className = className;
    step.appendChild(control);
    steps.appendChild(step);
  }
  const routeFooter = document.createElement("div");
  routeFooter.className = "model-route-footer";
  routeFooter.append(warning, saveSelection);
  route.append(steps, routeFooter, status);
  if (locked) route.appendChild(element("p", "Restart the backend to make more changes here.", "panel-help"));

  saveSelection.addEventListener("click", async () => {
    setStatus(status, "Saving the order…");
    try {
      await handlers.updateLlmSelection(
        providerSelectionPayload(primary.value, fallback.value, escalation.checked, cloud.value),
      );
      setStatus(status, "Order saved. It applies after a restart.");
      callbacks.onRestartRequired?.();
    } catch (error) {
      setStatus(status, `The order could not be saved: ${errorMessage(error)}`, "error");
    }
  });

  const newProfile = button("New profile", { focusKey: "provider:new" });
  const duplicate = button("Duplicate", { focusKey: "provider:duplicate" });
  duplicate.title = "Copy this profile into a new one you can change";
  const heading = element("h3");

  const name = document.createElement("input");
  const typeSelect = document.createElement("select");
  const sortedTypes = Object.entries(PROVIDER_TYPES).sort((a, b) =>
    a[1].label.localeCompare(b[1].label),
  );
  for (const [key, preset] of sortedTypes) {
    typeSelect.appendChild(option(key, preset.label));
  }

  const endpoint = document.createElement("input");
  const model = document.createElement("input");
  const modelSelect = document.createElement("select");
  modelSelect.className = "model-select-dropdown hidden";
  modelSelect.id = "llm-provider-model-select";
  modelSelect.setAttribute("aria-label", "Discovered Model ID");
  const modelList = document.createElement("datalist");
  const context = document.createElement("input");
  const timeout = document.createElement("input");
  const credential = document.createElement("input");
  const removeCredential = document.createElement("input");
  const save = button("Save profile", { variant: "primary", focusKey: "provider:save" });
  const test = button("Test connection", { focusKey: "provider:test" });
  const remove = button("Delete profile", { variant: "danger", focusKey: "provider:delete" });
  const rotate = button("Rotate encryption key", { focusKey: "provider:rotate" });
  const profileStatus = element("p");
  profileStatus.setAttribute("aria-live", "polite");
  const profileNotice = element("p");
  profileNotice.className = "panel-help";

  const controls = {
    name,
    type: typeSelect,
    kind: typeSelect,
    endpoint,
    model,
    context,
    timeout,
    credential,
    removeCredential,
    save,
    test,
    delete: remove,
    notice: profileNotice,
    heading,
  };

  let editingProfile = defaultEditingProfile(profiles, selection, callbacks.preferredProfileId);
  const rows = new Map(profiles.map((profile) => {
    const role = profileActiveStatus(profile, selection);
    return [profile.profile_id, listRow(profile.name, {
      meta: profileMeta(profile),
      badge: role ? statusBadge(role, "ready") : null,
      focusKey: `provider:row:${profile.profile_id}`,
      onClick: () => showProfile(profile),
    })];
  }));
  const markEditing = () => {
    for (const [profileId, row] of rows) row.setAttribute("aria-pressed", String(profileId === editingProfile?.profile_id));
  };
  markEditing();

  modelList.id = "llm-provider-models";
  model.setAttribute("list", modelList.id);
  context.type = "number";
  context.min = "512";
  context.max = "2000000";
  timeout.type = "number";
  timeout.min = "1";
  timeout.max = "600";
  credential.type = "password";
  removeCredential.type = "checkbox";

  const populateModelSelect = (models) => {
    if (Array.isArray(models) && models.length > 0) {
      modelSelect.replaceChildren(
        option("", `Select from ${models.length} discovered model${models.length === 1 ? "" : "s"}…`),
        ...models.map((item) => {
          const ctxText = item.context_window ? ` (${item.context_window} ctx)` : "";
          const opt = option(item.id, `${item.display_name || item.id}${ctxText}`);
          if (item.context_window) opt.dataset.contextWindow = String(item.context_window);
          return opt;
        }),
        option("__custom__", "Custom / manual Model ID…"),
      );
      modelSelect.classList.remove("hidden");
      if (models.some((item) => item.id === model.value)) {
        modelSelect.value = model.value;
      }
    } else {
      modelSelect.replaceChildren();
      modelSelect.classList.add("hidden");
    }
  };

  modelSelect.addEventListener("change", () => {
    if (modelSelect.value && modelSelect.value !== "__custom__") {
      model.value = modelSelect.value;
      const selectedOpt = modelSelect.options[modelSelect.selectedIndex];
      if (selectedOpt?.dataset?.contextWindow) {
        context.value = selectedOpt.dataset.contextWindow;
      }
      model.dispatchEvent(new Event("input", { bubbles: true }));
    } else if (modelSelect.value === "__custom__") {
      model.focus();
    }
  });

  model.addEventListener("input", () => {
    if (modelSelect.options?.length) {
      modelSelect.value = [...modelSelect.options].some((opt) => opt.value === model.value) ? model.value : "";
    }
  });

  const keyFields = () => {
    const scope = editingProfile?.profile_id || "new";
    for (const [key, control] of Object.entries({ name, type: typeSelect, endpoint, model, context, timeout })) {
      control.dataset.draftKey = `provider:${scope}:${key}`;
    }
  };
  keyFields();
  setProfileFields(editingProfile, controls, selection);

  if (pendingProfileFeedback) {
    setStatus(profileStatus, pendingProfileFeedback.text, pendingProfileFeedback.kind);
    pendingProfileFeedback = null;
  }

  function showProfile(profile) {
    editingProfile = profile;
    callbacks.onEditingProfile?.(profile.profile_id);
    markEditing();
    keyFields();
    setProfileFields(editingProfile, controls, selection);
    modelSelect.replaceChildren();
    modelSelect.classList.add("hidden");
    profileStatus.textContent = "";
  }

  newProfile.addEventListener("click", () => {
    editingProfile = null;
    callbacks.onEditingProfile?.(null);
    markEditing();
    keyFields();
    setProfileFields(null, controls, selection);

    modelSelect.replaceChildren();
    modelSelect.classList.add("hidden");
    setStatus(profileStatus, "Choose a type, check the details, then create the profile.");
    typeSelect.focus();
  });

  duplicate.addEventListener("click", () => {
    const sourceProfile = editingProfile || profiles[0];
    if (!sourceProfile) return;
    editingProfile = null;
    callbacks.onEditingProfile?.(null);
    markEditing();
    keyFields();

    setProfileFields(null, controls, selection);
    controls.name.value = `${sourceProfile.name} (Copy)`;
    const typeKey = profileToProviderType(sourceProfile);
    controls.type.value = typeKey;
    updateEndpointState(controls);
    if (sourceProfile.endpoint) controls.endpoint.value = sourceProfile.endpoint;
    if (sourceProfile.model) controls.model.value = sourceProfile.model;
    controls.context.value = String(sourceProfile.context_window || 8192);
    controls.timeout.value = String(sourceProfile.timeout_seconds || 60);

    modelSelect.replaceChildren();
    modelSelect.classList.add("hidden");
    setStatus(profileStatus, `Copied from "${sourceProfile.name}". Change what you need, then create the profile.`);
    controls.name.focus();
  });

  typeSelect.addEventListener("change", () => {
    const preset = PROVIDER_TYPES[typeSelect.value] || PROVIDER_TYPES.llama_cpp;
    updateEndpointState(controls);
    if (!controls.endpoint.disabled) {
      controls.endpoint.value = preset.endpoint;
    }
    controls.model.value = preset.model;
    controls.context.value = String(preset.context_window);
    controls.timeout.value = String(preset.timeout_seconds);
    if (!editingProfile || KNOWN_DEFAULT_NAMES.has(controls.name.value.trim())) {
      controls.name.value = preset.defaultName || preset.label;
    }
    modelSelect.replaceChildren();
    modelSelect.classList.add("hidden");
  });

  save.addEventListener("click", async () => {
    setStatus(profileStatus, editingProfile ? "Saving profile…" : "Creating profile…");
    try {
      const wasSelected =
        editingProfile &&
        [selection.primary_profile_id, selection.local_fallback_profile_id, selection.cloud_profile_id].includes(
          editingProfile.profile_id,
        );
      const isNew = !editingProfile;
      const profileName = controls.name.value.trim() || "Profile";
      const saved = editingProfile
        ? await handlers.updateLlmProfile(editingProfile.profile_id, profilePayload(controls))
        : await handlers.createLlmProfile(profilePayload(controls));

      pendingProfileFeedback = {
        text: isNew
          ? `Profile "${profileName}" created.`
          : `Profile "${profileName}" saved.${wasSelected ? " It applies after a restart." : ""}`,
        kind: "notice",
      };

      if (wasSelected) callbacks.onRestartRequired?.();
      await callbacks.reload?.({ selectProfileId: saved?.profile_id || editingProfile?.profile_id || null });
    } catch (error) {
      setStatus(profileStatus, `The profile could not be saved: ${errorMessage(error)}`, "error");
    }
  });

  test.addEventListener("click", async () => {
    setStatus(profileStatus, "Testing connection…");
    try {
      const payload = editingProfile?.builtin ? null : profilePayload(controls);
      const profileId = editingProfile?.profile_id || "new";
      const result = await handlers.testLlmProfile(profileId, payload);
      const models = result.models || [];
      modelList.replaceChildren(
        ...models.map((item) => option(item.id, item.display_name || item.id)),
      );
      populateModelSelect(models);
      const reachable = ["ready", "configured"].includes(result.status);
      const modelCountText = models.length > 0 ? ` (${models.length} model${models.length === 1 ? "" : "s"} discovered)` : "";
      setStatus(profileStatus, `${statusText(result.status)}: ${result.reason}${modelCountText}`, reachable ? "notice" : "error");
    } catch (error) {
      setStatus(profileStatus, `Connection test failed: ${errorMessage(error)}`, "error");
    }
  });

  const confirm = callbacks.confirm || confirmDestructive;
  remove.addEventListener("click", async () => {
    if (!editingProfile) return;
    if (!(await confirm(`Delete the provider profile "${editingProfile.name}"?`))) return;
    setStatus(profileStatus, "Deleting profile…");
    try {
      await handlers.deleteLlmProfile(editingProfile.profile_id);
      pendingProfileFeedback = {
        text: `Profile "${editingProfile.name}" deleted.`,
        kind: "notice",
      };
      await callbacks.reload?.({ selectProfileId: null });
    } catch (error) {
      setStatus(profileStatus, `The profile could not be deleted: ${errorMessage(error)}`, "error");
    }
  });

  rotate.addEventListener("click", async () => {
    if (!(await confirm("Rotate the encryption key? Your stored keys are encrypted again with a new one."))) return;
    setStatus(profileStatus, "Rotating the encryption key…");
    try {
      await handlers.rotateSecretStoreKey();
      setStatus(profileStatus, "Encryption key rotated.");
    } catch (error) {
      setStatus(profileStatus, `Key rotation failed: ${errorMessage(error)}`, "error");
    }
  });

  const removeCredentialLabel = document.createElement("label");
  removeCredentialLabel.className = "panel-choice";
  removeCredentialLabel.append(removeCredential, element("span", "Remove stored credential"));
  const modelWrapper = document.createElement("div");
  modelWrapper.append(modelSelect, model);

  const form = document.createElement("div");
  form.className = "panel-columns";
  form.append(
    field("Provider type", typeSelect),
    field("Display name", name),
    field("Endpoint", endpoint),
    field("Model ID", modelWrapper),
    field("API key", credential),
  );
  const more = disclosure("More options", "provider:more");
  const moreFields = document.createElement("div");
  moreFields.className = "panel-columns";
  moreFields.append(field("Context window (tokens)", context), field("Time limit (seconds)", timeout), removeCredentialLabel);
  more.appendChild(moreFields);

  const listHead = document.createElement("div");
  listHead.className = "panel-split-head";
  listHead.append(element("h3", "Profiles"), newProfile);
  const list = document.createElement("div");
  list.className = "panel-list";
  list.append(...rows.values());
  const storedKeys = disclosure("Stored API keys", "provider:keys");
  storedKeys.append(
    element("p", "API keys are encrypted on this computer.", "panel-help"),
    buttonRow(rotate),
  );

  section.append(route, splitView(
    [listHead, list, storedKeys],
    [heading, profileNotice, form, modelList, more, profileStatus, buttonRow(save, test, duplicate, remove)],
  ));

  if (locked) {
    for (const control of [
      saveSelection, save, remove, rotate, newProfile, duplicate,
      primary, fallback, escalation, cloud,
      name, typeSelect, endpoint, model, context, timeout, credential, removeCredential,
    ]) {
      control.disabled = true;
    }
  }
  return section;
}

let activeProviderContainer = null;
let providerKeeper = null;
let providerGeneration = 0;
let providerHandlers = null;
let providerOptions = {};
let preferredProfileId = null;
let activeView = "library";
let shownModelId = null;
const exploreState = {};

function providerHeader() {
  return renderPanelHeader("Models", { purpose: "Choose which model answers you, and what happens when it can't." });
}

function providerUnavailable(containerEl, message) {
  containerEl.replaceChildren(providerHeader(), element("p", message, "panel-error"));
}

// Every view stays mounted, so a half-filled connection survives a look at the models.
function viewTabs(views) {
  const tabs = element("div", "", "panel-tabs");
  tabs.setAttribute("role", "tablist");
  const buttons = views.map(({ id, label }) => {
    const tab = button(label, { variant: "ghost", focusKey: `models:view:${id}` });
    tab.setAttribute("role", "tab");
    return tab;
  });
  const show = (index) => {
    activeView = views[index].id;
    views.forEach(({ node }, position) => {
      node.hidden = position !== index;
      buttons[position].setAttribute("aria-selected", String(position === index));
      buttons[position].tabIndex = position === index ? 0 : -1;
    });
    views[index].onShow?.();
  };
  buttons.forEach((tab, index) => {
    tab.addEventListener("click", () => show(index));
    tab.addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
      const next = (index + (event.key === "ArrowRight" ? 1 : -1) + buttons.length) % buttons.length;
      show(next);
      buttons[next].focus();
    });
  });
  tabs.append(...buttons);
  show(Math.max(0, views.findIndex(({ id }) => id === activeView)));
  return tabs;
}

function firstAnswerName(payload) {
  const primary = selectedProfile(payload?.profiles || [], payload?.selection?.primary_profile_id);
  return primary && primary.kind !== "managed_llama_cpp" ? primary.name : null;
}

function renderProviderPanel(containerEl, payload, models) {
  const refreshViews = () => {
    library?.render();
    explorer.render();
  };
  const download = createModelDownload(providerHandlers, {
    onChange: refreshViews,
    onInstalled: () => {
      library?.reload().catch(() => undefined);
      explorer.refresh();
    },
  });
  const explorer = createModelExplorer(exploreState, providerHandlers, download, { confirm: providerOptions.confirm });
  const library = models.error
    ? null
    : createModelLibrary(models, providerHandlers, {
      confirm: providerOptions.confirm,
      downloading: download.running,
      onDownload: (model) => download.start(model.repository, model.quantization),
      onDownloadDrafter: download.startDrafter,
      onDeleted: () => explorer.refresh(),
      shownModelId,
      firstAnswer: firstAnswerName(payload),
      onShown: (modelId) => { shownModelId = modelId; },
      onRestartRequired: () => providerOptions.markRestartRequired?.("model"),
    });
  const scopes = providerOptions.restartRequiredScopes?.() || [];
  const settings = createLlmProviderSettings(payload, providerHandlers, {
    preferredProfileId,
    restartScopes: scopes,
    onRestartRequired: () => {
      providerOptions.markRestartRequired?.("provider");
      loadProviderSettings(containerEl);
    },
    reload: (result = {}) => {
      if ("selectProfileId" in result) preferredProfileId = result.selectProfileId;
      return loadProviderSettings(containerEl);
    },
    onEditingProfile: (profileId) => {
      preferredProfileId = profileId;
    },
  });

  const libraryNode = library?.node || element("p", models.error, "panel-error");
  const tabs = viewTabs([
    { id: "library", label: "Your models", node: libraryNode },
    { id: "explore", label: "Explore", node: explorer.node, onShow: explorer.show },
    { id: "connections", label: "Connections", node: settings },
  ]);
  const children = [providerHeader(), tabs, download.node, libraryNode, explorer.node, settings];
  if (providerKeeper?.container === containerEl) providerKeeper.render(...children);
  else containerEl.replaceChildren(...children);
  download.resume();
}

async function loadProviderSettings(containerEl) {
  const request = ++providerGeneration;
  if (!providerHandlers?.getLlmConfig) {
    providerUnavailable(containerEl, "Models are unavailable.");
    return;
  }
  let payload;
  let models;
  try {
    [payload, models] = await Promise.all([
      providerHandlers.getLlmConfig(),
      providerHandlers.getLocalModels().catch((error) => ({
        error: `The models on this computer could not be listed: ${errorMessage(error)}`,
      })),
    ]);
  } catch (error) {
    if (request !== providerGeneration || activeProviderContainer !== containerEl) return;
    providerUnavailable(containerEl, `Models could not be loaded: ${errorMessage(error)}`);
    return;
  }
  if (request !== providerGeneration || activeProviderContainer !== containerEl) return;
  renderProviderPanel(containerEl, payload, models);
}

export async function openProviderSettings(containerEl, options = {}) {
  activeProviderContainer = containerEl;
  providerHandlers = options.handlers || providerHandlers;
  providerOptions = { ...providerOptions, ...options };
  if (providerKeeper?.container !== containerEl) {
    providerKeeper = Object.assign(createRenderStateKeeper(containerEl), { container: containerEl });
  }
  containerEl.hidden = false;
  if (!containerEl.childNodes?.length) {
    containerEl.replaceChildren(providerHeader(), element("p", "Loading models…", "panel-help"));
  }
  await loadProviderSettings(containerEl);
  if (activeProviderContainer !== containerEl) return;
  providerKeeper.release();
  containerEl.querySelector("h2")?.focus();
}

export function closeProviderSettings() {
  if (!activeProviderContainer) return;
  providerGeneration += 1;
  if (providerKeeper?.container === activeProviderContainer) providerKeeper.retain();
  activeProviderContainer.hidden = true;
  activeProviderContainer.replaceChildren();
  activeProviderContainer = null;
  preferredProfileId = null;
  shownModelId = null;
  providerOptions.onClose?.();
}

export function providerSettingsOpen() {
  return Boolean(activeProviderContainer);
}
