// The models on this computer: what each one is, which one answers, and how it is served.
import { createDrafterChoices, memoryText } from "./model-drafters.js";
import { button, buttonRow, element, facts, field, listRow, option, statusBadge } from "./ui/dom.js";
import { confirmDestructive } from "./ui/confirm.js";
import { errorMessage } from "./ui/format.js";
import { disclosure, splitView } from "./ui/panel.js";

export const FIT_TEXT = {
  npu: "Runs on the NPU",
  gpu: "Fits on the GPU",
  moe_split: "Experts in RAM + GPU cache",
  split: "Shared by GPU and memory",
  memory: "Runs on the CPU",
  too_large: "Too big for this computer",
};
export const FIT_BADGE_STATE = {
  npu: "ready",
  gpu: "ready",
  moe_split: "degraded",
  split: "degraded",
  memory: "idle",
  too_large: "failed",
};
export const isMoeModel = (model) => Boolean(model?.expert_count && model.expert_count > 0);
const STORE_TEXT = {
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
const SETTING_LABELS = {
  context_size: "Context",
  moe_mode: "Model split",
  moe_cache_mib: "Expert cache on GPU (MiB)",
  moe_cache_cpu_share: "CPU share of cache misses",
  n_cpu_moe: "Expert layers in RAM",
  ...Object.fromEntries([...MAIN_SETTINGS, ...ADVANCED_SETTINGS].map(({ key, label }) => [key, label])),
};
const UNSET_TEXT = "Left to the model server";
// What llama.cpp uses when nothing sets a temperature.
const SERVER_TEMPERATURE = 0.8;

export function formatSize(bytes) {
  return bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.round(bytes / 1e6)} MB`;
}

function modelBadge(model, payload) {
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
  const splitNote = payload.loaded_moe_split
    ? payload.loaded_moe_cache_mib
      ? `, experts in RAM (${(payload.loaded_moe_cache_mib / 1024).toFixed(1)} GB GPU cache)`
      : ", experts in RAM"
    : "";
  const drafterNote = payload.loaded_with_drafter
    ? payload.loaded_drafter_id
      ? `, with drafter ${String(payload.loaded_drafter_id).split("/").pop()}`
      : ", with its drafter"
    : "";
  const entries = [
    ["Running now", loaded && payload.loaded_context && `${accelerator}, ${payload.loaded_context.toLocaleString()}-token context${splitNote}${drafterNote}`],
    ["File", `${model.quantization}, ${formatSize(model.size_bytes)}`],
    ["On this computer", memory],
    ["Longest context", model.context_length && `${model.context_length.toLocaleString()} tokens`],
    ["Type", [isMoeModel(model) ? `Mixture of experts (${model.expert_count} experts)` : null, model.size_label, model.architecture].filter(Boolean).join(", ")],
    ["Made from", (model.base_models || []).join(", ")],
    ["License", model.license],
    ["Stored in", STORE_TEXT[model.store]],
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

  const formatContextK = (size) => {
    const k = size / 1024;
    return Number.isInteger(k) ? `${k}k` : `${k.toFixed(1)}k`;
  };
  const autoOptText = (ctx) => (
    ctx > 0 ? `Automatic [${ctx.toLocaleString()} (~${Math.round(ctx / 1024)}k)]` : "Automatic"
  );
  const initialAuto = Number(
    model.memory?.auto_context
    || model.memory?.context
    || (model.overrides.context_size == null ? model.settings?.context_size : 0)
    || model.defaults?.context_size
    || 0,
  );
  const context = document.createElement("select");
  const sizes = new Set([...(model.context_sizes || []), model.overrides.context_size].filter(Boolean));
  const autoOpt = option("", autoOptText(initialAuto));
  context.append(
    autoOpt,
    ...[...sizes].sort((a, b) => a - b).map((size) => option(String(size), formatContextK(size))),
  );
  const contextRow = row("Context", context, context, "context_size", {
    unset: "The longest that fits, chosen by JARVIS",
    show: (value) => { context.value = value ?? ""; },
    read: () => (context.value === "" ? "" : Number(context.value)),
  });

  const moe = isMoeModel(model);
  const moeFields = moe ? (() => {
    const mode = document.createElement("select");
    mode.append(
      option("", "Automatic (recommended)"),
      option("cpu_experts", "Experts in RAM + GPU cache"),
      option("gpu", "Whole model on GPU"),
    );
    const modeRow = row("Model split", mode, mode, "moe_mode", {
      unset: "Puts experts in RAM when the model exceeds VRAM",
      show: (value) => { mode.value = value ?? ""; },
      read: () => mode.value,
    });
    const cacheMib = numberRow({ key: "moe_cache_mib", label: "Expert cache on GPU (MiB)", step: 256, placeholder: "Automatic", unset: "Sized from free GPU memory" });
    const cpuShare = numberRow({ key: "moe_cache_cpu_share", label: "CPU share of cache misses (0–1)", step: 0.05, placeholder: "0.00", unset: "0.00 (upload misses to GPU)" });
    const nCpuMoe = numberRow({ key: "n_cpu_moe", label: "Expert layers in RAM", step: 1, placeholder: "All when split", unset: "All layers when experts are in RAM" });
    return { modeRow, advanced: [cacheMib, cpuShare, nCpuMoe] };
  })() : null;

  const main = element("div", "", "panel-columns");
  main.append(contextRow, ...MAIN_SETTINGS.map(numberRow), ...(moeFields ? [moeFields.modeRow] : []));
  const advanced = disclosure("Advanced", "model:advanced");
  const advancedFields = element("div", "", "panel-columns");
  advancedFields.append(...ADVANCED_SETTINGS.map(numberRow), cacheRow, ...(moeFields ? moeFields.advanced : []));
  advanced.appendChild(advancedFields);

  reset.addEventListener("click", () => {
    for (const key of Object.keys(wanted)) delete wanted[key];
    return save();
  });
  refresh();
  const form = element("section", "", "panel-box");
  form.append(element("h3", "Settings"), temperature, main, advanced, status, buttonRow(reset));
  form.updateAutoContext = (ctx) => {
    const num = Number(ctx || 0);
    if (num > 0) autoOpt.textContent = autoOptText(num);
  };
  return form;
}

const formatGiB = (bytes) => {
  if (!bytes || bytes <= 0) return "0 MiB";
  return bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(2)} GiB` : `${Math.round(bytes / 1024 ** 2)} MiB`;
};

function createMemoryBar(model) {
  const box = element("div", "", "model-mem-box");
  const track = element("div", "", "model-mem-track");
  const vramSeg = element("div", "", "model-mem-vram");
  const drafterSeg = element("div", "", "model-mem-drafter");
  const kvSeg = element("div", "", "model-mem-kv");
  const ramSeg = element("div", "", "model-mem-ram");
  track.append(vramSeg, drafterSeg, kvSeg, ramSeg);
  const legend = element("div", "", "model-mem-legend");
  box.append(track, legend);

  const legendItem = (kind, text) => {
    const item = element("span");
    const dot = element("span", "", "model-mem-dot");
    dot.dataset.kind = kind;
    item.append(dot, text);
    return item;
  };

  const update = (estimate) => {
    const mem = estimate || model.memory;
    const totalGpu = Number(mem?.gpu_bytes ?? mem?.vram_bytes ?? 0);
    const ram = Number(mem?.ram_bytes || 0);
    const kv = Number(mem?.kv_bytes || 0);
    if (!mem || (!totalGpu && !ram && !kv)) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    const drafter = Number(mem.drafter_bytes || 0);
    const kvGpu = ram > 0 && totalGpu === 0 ? 0 : kv;
    const modelGpu = Math.max(0, totalGpu - drafter - kvGpu);
    const budget = Number(mem.gpu_total_bytes || 0);
    const used = modelGpu + drafter + kvGpu + ram;
    const scale = Math.max(budget, used, 1);
    const pct = (bytes) => `${((bytes / scale) * 100).toFixed(1)}%`;

    vramSeg.style.width = pct(modelGpu);
    drafterSeg.style.width = pct(drafter);
    kvSeg.style.width = pct(kvGpu);
    ramSeg.style.width = pct(ram);

    const items = [];
    if (modelGpu > 0) items.push(legendItem("vram", `${formatGiB(modelGpu)} Model GPU`));
    if (drafter > 0) items.push(legendItem("drafter", `${formatGiB(drafter)} Drafter`));
    if (kvGpu > 0) items.push(legendItem("kv", `${formatGiB(kvGpu)} Context`));
    if (ram > 0) items.push(legendItem("ram", `${formatGiB(ram)} System RAM`));
    legend.replaceChildren(...items);
  };

  update(model.memory);
  return { node: box, update };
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

  const drafterChoices = (model, memory, memBar, onAutoContext) => createDrafterChoices(model, handlers, {
    confirm: callbacks.confirm,
    downloading: callbacks.downloading,
    onDownload: callbacks.onDownloadDrafter,
    onRestartRequired: callbacks.onRestartRequired,
    onMemory: (estimate) => {
      memory.textContent = memoryText(estimate);
      memBar?.update(estimate);
      onAutoContext?.(estimate?.auto_context || estimate?.context);
    },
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
    const memBar = createMemoryBar(model);
    const form = settingsForm(model, handlers, {
      onRestartRequired: callbacks.onRestartRequired,
      onSaved: (updated) => {
        payload = updated;
        drafters?.load();
      },
    });
    drafters = drafterChoices(model, memory, memBar, (ctx) => form.updateAutoContext?.(ctx));
    drafterList = drafters?.load();
    const chosen = model.model_id === payload.selected_model_id;
    const inUse = chosen || model.model_id === payload.loaded_model_id;
    const getForNpu = model.npu_download && button("Get for NPU", {
      focusKey: "model:download",
      title: "GenieX needs its own copy to run this model on the NPU; until then it runs on the CPU",
      disabled: callbacks.downloading?.(),
      onClick: () => callbacks.onDownload?.(model),
    });
    const use = button(model.model_id === payload.loaded_model_id && chosen ? "In use" : chosen ? "Chosen" : "Use this model", {
      variant: "primary",
      focusKey: "model:use",
      disabled: chosen,
      onClick: () => choose(model),
    });
    const heading = element("div", "", "model-heading");
    const title = element("div");
    title.append(element("h3", model.title), element("p", model.repository, "panel-help"));
    heading.append(title, getForNpu ? buttonRow(getForNpu, use) : use);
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
      memBar.node,
      drafters?.node,
      form,
      buttonRow(button("Delete from this computer", {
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
    const notes = payload.note
      ? [element("p", `${payload.note.charAt(0).toUpperCase()}${payload.note.slice(1)}.`, "panel-help")]
      : [];
    if (!shown) {
      root.replaceChildren(...notes, element("p", "No models were found on this computer.", "panel-empty"));
      return;
    }
    const list = element("div", "", "panel-list");
    list.append(...models.map((model) => listRow(model.title, {
      meta: [isMoeModel(model) ? "MoE" : null, model.quantization, formatSize(model.size_bytes), FIT_TEXT[model.fit]].filter(Boolean).join(", "),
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
