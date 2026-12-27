// The drafter a model answers with: each choice, the memory it takes, and its download.
import { formatSize } from "./model-library.js";
import { confirmDestructive } from "./ui/confirm.js";
import { button, element } from "./ui/dom.js";
import { errorMessage } from "./ui/format.js";

const NO_DRAFTER = "none";
const GIBIBYTE = 1024 ** 3;
const SOURCE_TEXT = {
  model: "Published with this model",
  reviewed: "Made for this model",
  "built-in": "Built into this model",
  declared: "Its publisher says it is made for this model",
};
// JARVIS's own downloads need no explaining; a file another app keeps does.
const STORE_TEXT = { geniex: "GenieX" };

const gigabytes = (bytes) => (bytes / GIBIBYTE).toFixed(1);

export function memoryText(memory) {
  if (memory.moe_split) {
    const cache = memory.moe_cache_mib ? ` (incl. ${(memory.moe_cache_mib / 1024).toFixed(1)} GB expert cache)` : "";
    return `About ${gigabytes(memory.gpu_bytes)} of ${gigabytes(memory.gpu_total_bytes)} GB GPU memory${cache} and ${gigabytes(memory.ram_bytes)} GB RAM (experts in RAM), ${memory.context.toLocaleString()}-token context`;
  }
  return `About ${gigabytes(memory.gpu_bytes)} of ${gigabytes(memory.gpu_total_bytes)} GB GPU memory and ${gigabytes(memory.ram_bytes)} GB RAM, ${memory.context.toLocaleString()}-token context`;
}

function choiceName(choice) {
  if (choice.drafter_id === NO_DRAFTER) return "No drafter";
  return choice.repository ? `${choice.method} by ${choice.repository.split("/")[0]}` : choice.method;
}

function choiceNote(choice) {
  if (choice.drafter_id === NO_DRAFTER) return "The model answers on its own";
  const origin = choice.source === "base"
    ? `Made for ${choice.target.split("/").pop()}, which this model was trained from, so it may help less`
    : SOURCE_TEXT[choice.source] || "";
  return [
    choice.recommended ? `Suggested. ${origin}` : origin,
    STORE_TEXT[choice.store] && `Already on this computer, in ${STORE_TEXT[choice.store]}`,
  ].filter(Boolean).join(". ");
}

// Every bar has the whole GPU as its length, so the choices compare at a glance.
function memoryUse(choice) {
  const node = element("div", "", "drafter-memory");
  const { memory } = choice;
  if (!memory) return node;
  const bar = element("progress");
  bar.max = memory.gpu_total_bytes;
  bar.value = Math.min(memory.gpu_bytes, memory.gpu_total_bytes);
  bar.dataset.mode = !memory.fits ? "overflow" : memory.moe_split ? "moe-split" : "fits";
  bar.setAttribute("aria-hidden", "true");
  const amount = `${gigabytes(memory.gpu_bytes)} of ${gigabytes(memory.gpu_total_bytes)} GB GPU`;
  const rest = memory.fits
    ? memory.moe_split
      ? `Experts in RAM (${gigabytes(memory.ram_bytes)} GB)${memory.moe_cache_mib ? `, ${(memory.moe_cache_mib / 1024).toFixed(1)} GB GPU cache` : ""}, ${memory.context.toLocaleString()}-token context`
      : `${gigabytes(memory.ram_bytes)} GB RAM, ${memory.context.toLocaleString()}-token context`
    : choice.drafter_id === NO_DRAFTER
      ? `${gigabytes(memory.ram_bytes)} GB RAM shared with the GPU, ${memory.context.toLocaleString()}-token context`
      : "Too big for the GPU, so it is not used";
  node.append(element("span", amount), bar, element("p", rest, "panel-help"));
  return node;
}

// `callbacks.save` stores the operator's choice and shows the model again.
export function createDrafterChoices(model, handlers, callbacks) {
  const node = element("section", "", "panel-box model-drafters");
  node.hidden = true;
  const status = element("p", "", "panel-help");
  status.setAttribute("aria-live", "polite");
  const list = element("ul");
  list.setAttribute("role", "radiogroup");
  list.setAttribute("aria-label", "Drafter");
  node.append(
    element("h3", "Drafter"),
    element("p", "Guesses the next words so the model answers faster. The model still checks every guess, so its answers stay as good.", "panel-help"),
    status,
    list,
  );
  let request = 0;
  let shown = [];

  const report = (text, failed = false) => {
    status.textContent = text;
    status.className = failed ? "panel-error" : "panel-help";
  };
  const remove = async (choice) => {
    if (!await (callbacks.confirm || confirmDestructive)(
      `${choiceName(choice)} (${formatSize(choice.size_bytes)}) is deleted from this computer. You can download it again later.`,
      { title: "Delete this drafter?", confirmLabel: "Delete drafter" },
    )) return;
    try {
      await handlers.deleteLocalModel(choice.drafter_id);
      await load();
    } catch (error) {
      report(errorMessage(error), true);
    }
  };
  const use = (choice) => callbacks.save(choice.drafter_id).catch((error) => {
    render();
    report(`Not saved: ${errorMessage(error)}`, true);
  });
  const row = (choice) => {
    const item = element("li");
    item.setAttribute("role", "none");
    const label = element("label", "", "drafter-choice");
    const pick = element("input");
    pick.type = "radio";
    pick.name = "model-drafter";
    pick.checked = choice.active;
    pick.disabled = !choice.installed;
    pick.dataset.focusKey = `model:drafter-use:${choice.drafter_id}`;
    pick.addEventListener("change", () => use(choice));
    const name = element("span");
    name.append(element("strong", choiceName(choice)), element("span", choiceNote(choice), "panel-help"));
    label.append(pick, name);
    const action = element("div");
    if (!choice.installed) {
      const get = button(`Download ${formatSize(choice.size_bytes)}`, {
        variant: choice.recommended ? "primary" : "",
        focusKey: `model:drafter-download:${choice.drafter_id}`,
        disabled: callbacks.downloading?.(),
        onClick: () => callbacks.onDownload?.(choice.drafter_id),
      });
      get.setAttribute("aria-label", `Download ${choiceName(choice)}, ${formatSize(choice.size_bytes)}`);
      action.append(get);
    } else if (choice.store === "huggingface" && !choice.active) {
      const drop = button("Delete", {
        variant: "ghost",
        focusKey: `model:drafter-delete:${choice.drafter_id}`,
        onClick: () => remove(choice),
      });
      drop.setAttribute("aria-label", `Delete ${choiceName(choice)}, ${formatSize(choice.size_bytes)}`);
      action.append(drop);
    }
    item.append(label, memoryUse(choice), action);
    return item;
  };
  const render = () => list.replaceChildren(...shown.map(row));

  const load = async () => {
    const current = ++request;
    try {
      const { choices, note, restart_required: restart } = await handlers.getModelDrafters(model.model_id);
      if (current !== request) return;
      shown = choices;
      node.hidden = !choices.length;
      report([
        note,
        choices.length === 1 && !note && "No drafter is published for this model yet.",
        restart && "This choice applies after a restart.",
      ].filter(Boolean).join(" "));
      render();
      const active = choices.find((choice) => choice.active);
      // A drafter that does not fit is left out, so the model runs as it would without one.
      const served = active?.memory?.fits === false ? choices.find((choice) => choice.drafter_id === NO_DRAFTER) : active;
      if (served?.memory) callbacks.onMemory?.(served.memory);
      if (restart) callbacks.onRestartRequired?.();
    } catch (error) {
      if (current !== request) return;
      node.hidden = false;
      report(`Drafters could not be listed: ${errorMessage(error)}`, true);
    }
  };

  return { node, load, render };
}
