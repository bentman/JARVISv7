// The models on this computer: what each one is, which one answers, and how it is served.
import { createDrafterChoices, memoryText } from "./model-drafters.js";
import { button, buttonRow, facts, field, listRow, option, statusBadge } from "./ui/dom.js";
import { confirmDestructive } from "./ui/confirm.js";
import { errorMessage } from "./ui/format.js";
import { disclosure, splitView } from "./ui/panel.js";

export const FIT_TEXT = {
  npu: "Runs on the NPU",
  gpu: "Fits on the GPU",
  split: "Shared by GPU and memory",
  memory: "Runs on the CPU",
  too_large: "Too big for this computer",
};
const STORE_TEXT = {
  jarvis: "JARVIS models folder",
  huggingface: "Hugging Face cache",
  geniex: "GenieX store",
};
const SOURCE_TEXT = {
  default: "JARVIS default",
  template: "Usual for this model family",
  file: "Set by the model file",
  you: "Your setting",
};
const MAIN_SETTINGS = [
  { key: "max_tokens", label: "Longest reply (tokens)", step: 64 },
];
const ADVANCED_SETTINGS = [
  { key: "top_p", label: "Top-p", step: 0.01 },
  { key: "top_k", label: "Top-k", step: 1 },
  { key: "min_p", label: "Min-p", step: 0.01 },
  { key: "repeat_penalty", label: "Repetition penalty", step: 0.01 },
  { key: "presence_penalty", label: "Presence penalty", step: 0.1 },
  { key: "gpu_layers", label: "Layers on the GPU", step: 1, placeholder: "Automatic", unset: "As many as fit, chosen by JARVIS" },
];
const SETTING_LABELS = { context_size: "Context", ...Object.fromEntries([...MAIN_SETTINGS, ...ADVANCED_SETTINGS].map(({ key, label }) => [key, label])) };
const UNSET_TEXT = "Left to the model server";
// What llama.cpp uses when nothing sets a temperature.
const SERVER_TEMPERATURE = 0.8;

function element(tagName, text = "", className = "") {
  const node = document.createElement(tagName);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

export function formatSize(bytes) {
  return bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.round(bytes / 1e6)} MB`;
}

function modelBadge(model, payload) {
  if (!model.installed) return statusBadge("Not downloaded", "idle");
  if (model.model_id === payload.loaded_model_id) return statusBadge("Answering", "ready");
  if (model.model_id === payload.selected_model_id) return statusBadge("Chosen", "running");
  return null;
}

// The folder gives way first on a narrow panel, so the file name stays readable.
function pathButton(model, payload, openFolder) {
  const cut = Math.max(model.shown_path.lastIndexOf("/"), model.shown_path.lastIndexOf("\\"));
  const node = button("", {
    variant: "ghost",
    focusKey: "model:path",
    title: `Open in ${payload.os_name === "windows" ? "Explorer" : "Files"}\n${model.path}`,
    onClick: openFolder,
  });
  node.classList.add("model-path");
  node.append(element("span", model.shown_path.slice(0, cut)), element("span", model.shown_path.slice(cut)));
  return node;
}

function modelFacts(model, payload, openFolder, memory) {
  const loaded = model.model_id === payload.loaded_model_id;
  const accelerator = String(payload.loaded_accelerator || "").split(".")[0].toUpperCase();
  const entries = [
    ["Running now", loaded && payload.loaded_context && `${accelerator}, ${payload.loaded_context.toLocaleString()}-token context${payload.loaded_with_drafter ? ", with its drafter" : ""}`],
    ["File", `${model.quantization}, ${formatSize(model.size_bytes)}`],
    ["On this computer", memory],
    ["Longest context", model.context_length && `${model.context_length.toLocaleString()} tokens`],
    ["Type", [model.architecture, model.size_label, model.expert_count && `${model.expert_count} experts`].filter(Boolean).join(", ")],
    ["Made from", (model.base_models || []).join(", ")],
    ["License", model.license],
    ["Stored in", model.installed && STORE_TEXT[model.store]],
    ["Path", model.shown_path && pathButton(model, payload, openFolder)],
  ];
  return facts(entries.filter(([, value]) => value));
}

// Settings save as they change. Only the operator's own values are sent; clearing one brings the
// model's value back.
function settingsForm(initial, handlers, callbacks) {
  let model = initial;
  let saving = Promise.resolve();
  const wanted = { ...model.overrides };
  const status = element("p", "Changes save automatically.", "panel-help");
  status.setAttribute("aria-live", "polite");
  const rows = [];
  const reset = button("Reset to standard", { focusKey: "model:reset" });

  const report = (text, failed = false) => {
    status.textContent = text;
    status.className = failed ? "panel-error" : "panel-help";
  };
  const refresh = () => {
    for (const row of rows) row.refresh();
    reset.disabled = Object.keys(model.overrides).length === 0;
  };
  const save = (changedKey = null) => {
    report("Saving…");
    const settings = { ...wanted };
    saving = saving.then(async () => {
      try {
        const result = await handlers.saveLocalModelSettings(model.model_id, settings);
        const payload = await handlers.getLocalModels();
        model = payload.models.find((item) => item.model_id === model.model_id) || model;
        refresh();
        report(result.restart_required ? "Saved. It applies after a restart." : "Saved.");
        if (result.restart_required) callbacks.onRestartRequired?.();
        callbacks.onSaved?.(payload);
      } catch (error) {
        // A refused value must not travel with the next change.
        if (changedKey && wanted[changedKey] === settings[changedKey]) {
          if (changedKey in model.overrides) wanted[changedKey] = model.overrides[changedKey];
          else delete wanted[changedKey];
        }
        const reason = errorMessage(error).replaceAll(/[a-z]+_[a-z_]+/g, (name) => SETTING_LABELS[name] || name);
        report(`Not saved: ${reason}`, true);
      }
    });
    return saving;
  };
  const change = (key, value) => {
    if (value === "") delete wanted[key];
    else wanted[key] = value;
    return save(key);
  };
  const row = (label, control, input, key, { unset = UNSET_TEXT, show, read }) => {
    const node = field(label, control);
    const source = element("span", "", "panel-help");
    node.appendChild(source);
    input.dataset.focusKey = `model:setting:${key}`;
    input.addEventListener("change", () => change(key, read()));
    rows.push({
      refresh() {
        source.textContent = SOURCE_TEXT[model.setting_sources[key]] || unset;
        // A value being typed stays as it is until the field is left.
        if (document.activeElement !== input || input.type === "range") show(model.settings[key]);
      },
    });
    return node;
  };
  const numberRow = ({ key, label, step, placeholder = "", unset }) => {
    const input = document.createElement("input");
    input.type = "number";
    input.step = String(step);
    input.placeholder = placeholder;
    return row(label, input, input, key, {
      unset,
      show: (value) => { input.value = value ?? ""; },
      read: () => (input.value === "" ? "" : Number(input.value)),
    });
  };

  const slider = document.createElement("input");
  slider.type = "range";
  slider.min = "0";
  slider.max = "2";
  slider.step = "0.05";
  slider.setAttribute("aria-label", "Temperature");
  const reading = element("output");
  slider.addEventListener("input", () => { reading.textContent = Number(slider.value).toFixed(2); });
  const scale = element("div", "", "model-temperature");
  scale.append(element("span", "Precise"), slider, element("span", "Creative"), reading);
  const temperature = row("Temperature", scale, slider, "temperature", {
    show: (value) => {
      slider.value = String(value ?? SERVER_TEMPERATURE);
      reading.textContent = Number(value ?? SERVER_TEMPERATURE).toFixed(2);
    },
    read: () => Number(slider.value),
  });

  const cache = document.createElement("select");
  cache.append(option("", "Automatic"), option("f16", "Full precision"), option("q8_0", "Compressed (saves memory)"));
  const cacheRow = row("Context memory", cache, cache, "cache_type", {
    unset: "Chosen by JARVIS",
    show: (value) => { cache.value = value ?? ""; },
    read: () => cache.value,
  });

  const context = document.createElement("select");
  const sizes = new Set([...(model.context_sizes || []), model.overrides.context_size].filter(Boolean));
  context.append(
    option("", "Automatic"),
    ...[...sizes].sort((a, b) => a - b).map((size) => option(String(size), `${size.toLocaleString()} tokens`)),
  );
  const contextRow = row("Context", context, context, "context_size", {
    unset: "The longest that fits, chosen by JARVIS",
    show: (value) => { context.value = value ?? ""; },
    read: () => (context.value === "" ? "" : Number(context.value)),
  });

  const main = element("div", "", "panel-columns");
  main.append(contextRow, ...MAIN_SETTINGS.map(numberRow));
  const advanced = disclosure("Advanced", "model:advanced");
  const advancedFields = element("div", "", "panel-columns");
  advancedFields.append(...ADVANCED_SETTINGS.map(numberRow), cacheRow);
  advanced.appendChild(advancedFields);

  reset.addEventListener("click", () => {
    for (const key of Object.keys(wanted)) delete wanted[key];
    return save();
  });
  refresh();
  const form = element("section", "", "panel-box");
  form.append(element("h3", "Settings"), temperature, main, advanced, status, buttonRow(reset));
  return form;
}

export function createModelLibrary(initial, handlers, callbacks = {}) {
  let payload = initial;
  let shownId = callbacks.shownModelId;
  let drafters = null;
  let drafterList = null;
  const root = element("div", "", "model-library");
  const status = element("p", "", "panel-notice");
  status.setAttribute("aria-live", "polite");

  const choose = async (model) => {
    status.className = "panel-notice";
    status.textContent = "Saving your choice…";
    try {
      const result = await handlers.chooseLocalModel(model.model_id);
      if (result.restart_required) callbacks.onRestartRequired?.();
      payload = await handlers.getLocalModels();
      render();
      status.textContent = result.restart_required ? `${model.title} answers after a restart.` : `${model.title} is answering.`;
    } catch (error) {
      status.className = "panel-error";
      status.textContent = `The model could not be chosen: ${errorMessage(error)}`;
    }
  };

  const remove = async (model) => {
    const shared = model.store === "huggingface" ? " Other programs that use the Hugging Face cache lose it too." : "";
    const confirm = callbacks.confirm || confirmDestructive;
    if (!await confirm(
      `${model.title} ${model.quantization} (${formatSize(model.size_bytes)}) is deleted from this computer.${shared} You can download it again later.`,
      { title: "Delete this model?", confirmLabel: "Delete model" },
    )) return;
    status.className = "panel-notice";
    status.textContent = "Deleting…";
    try {
      payload = await handlers.deleteLocalModel(model.model_id);
      render();
      status.textContent = `${model.title} ${model.quantization} was deleted.`;
      callbacks.onDeleted?.();
    } catch (error) {
      status.className = "panel-error";
      status.textContent = `The model could not be deleted: ${errorMessage(error)}`;
    }
  };

  const drafterChoices = (model, memory) => createDrafterChoices(model, handlers, {
    confirm: callbacks.confirm,
    downloading: callbacks.downloading,
    onDownload: callbacks.onDownloadDrafter,
    onRestartRequired: callbacks.onRestartRequired,
    onMemory: (estimate) => { memory.textContent = memoryText(estimate); },
    save: async (drafter) => {
      const { overrides } = payload.models.find((item) => item.model_id === model.model_id) || model;
      await handlers.saveLocalModelSettings(model.model_id, { ...overrides, drafter });
      payload = await handlers.getLocalModels();
      const pane = () => root.querySelector('[data-scroll-key="library-detail"]');
      const scroll = pane()?.scrollTop || 0;
      render();
      if (pane()) pane().scrollTop = scroll;
      await drafterList;
      drafters?.node.querySelector("input:checked")?.focus({ preventScroll: true });
    },
  });

  const detail = (model) => {
    const memory = element("span", FIT_TEXT[model.fit] || model.fit);
    drafters = model.installed ? drafterChoices(model, memory) : null;
    drafterList = drafters?.load();
    const chosen = model.model_id === payload.selected_model_id;
    const inUse = chosen || model.model_id === payload.loaded_model_id;
    const use = !model.installed ? button("Download", {
      variant: "primary",
      focusKey: "model:download",
      disabled: callbacks.downloading?.(),
      onClick: () => callbacks.onDownload?.(model),
    }) : button(model.model_id === payload.loaded_model_id && chosen ? "In use" : chosen ? "Chosen" : "Use this model", {
      variant: "primary",
      focusKey: "model:use",
      disabled: chosen || payload.fixed_by_environment,
      onClick: () => choose(model),
    });
    const heading = element("div", "", "model-heading");
    const title = element("div");
    title.append(element("h3", model.title), element("p", model.repository, "panel-help"));
    heading.append(title, use);
    return [
      heading,
      status,
      model.fit === "too_large" && element("p", "This model needs more memory than this computer has, so it may not start.", "panel-error"),
      modelFacts(model, payload, async () => {
        try {
          await handlers.openModelFolder(model.model_id);
        } catch (error) {
          status.className = "panel-error";
          status.textContent = `The folder could not be opened: ${errorMessage(error)}`;
        }
      }, memory),
      drafters?.node,
      model.installed && settingsForm(model, handlers, {
        onRestartRequired: callbacks.onRestartRequired,
        onSaved: (updated) => {
          payload = updated;
          drafters?.load();
        },
      }),
      model.installed && buttonRow(button("Delete from this computer", {
        variant: "danger",
        focusKey: "model:delete",
        disabled: inUse,
        title: inUse ? "Use another model before deleting this one" : "",
        onClick: () => remove(model),
      })),
    ];
  };

  const render = () => {
    const models = payload.models || [];
    const shown =
      models.find((model) => model.model_id === shownId) ||
      models.find((model) => model.model_id === payload.selected_model_id) ||
      models[0];
    const notes = [
      payload.fixed_by_environment && "LLM_MODEL_ID in .env sets the model. Clear it there to choose one here.",
      payload.note && `${payload.note.charAt(0).toUpperCase()}${payload.note.slice(1)}.`,
      callbacks.firstAnswer && `${callbacks.firstAnswer} answers first in Connections, so these models are used only if it fails.`,
    ].filter(Boolean).map((text) => element("p", text, "panel-help"));
    if (!shown) {
      root.replaceChildren(...notes, element("p", "No models were found on this computer.", "panel-empty"));
      return;
    }
    const list = element("div", "", "panel-list");
    list.append(...models.map((model) => listRow(model.title, {
      meta: [model.quantization, formatSize(model.size_bytes), FIT_TEXT[model.fit]].filter(Boolean).join(", "),
      badge: modelBadge(model, payload),
      selected: model === shown,
      focusKey: `model:row:${model.model_id}`,
      onClick: () => {
        shownId = model.model_id;
        callbacks.onShown?.(shownId);
        status.textContent = "";
        render();
        root.querySelector('.panel-row[aria-pressed="true"]')?.focus({ preventScroll: true });
      },
    })));
    root.replaceChildren(...notes, splitView([list], detail(shown), "library-"));
  };

  render();
  return {
    node: root,
    render,
    reload: async () => {
      payload = await handlers.getLocalModels();
      render();
    },
  };
}
