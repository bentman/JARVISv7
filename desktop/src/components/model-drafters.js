// The drafter a model answers with: each choice, the memory it takes, and its download.
import { formatSize } from "./model-library.js";
import { confirmDestructive } from "./ui/confirm.js";
import { button, statusBadge } from "./ui/dom.js";
import { errorMessage } from "./ui/format.js";

const NO_DRAFTER = "none";
const GIBIBYTE = 1024 ** 3;
const SOURCE_TEXT = {
  model: "Published with this model",
  reviewed: "Made for this model",
  "built-in": "Built into this model",
  declared: "Made for this model, says its publisher",
};

function element(tagName, text = "", className = "") {
  const node = document.createElement(tagName);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

const gigabytes = (bytes) => (bytes / GIBIBYTE).toFixed(1);

export function memoryText(memory) {
  return `About ${gigabytes(memory.gpu_bytes)} of ${gigabytes(memory.gpu_total_bytes)} GB GPU memory and ${gigabytes(memory.ram_bytes)} GB RAM, ${memory.context.toLocaleString()}-token context`;
}

function choiceName(choice) {
  if (choice.drafter_id === NO_DRAFTER) return "No drafter";
  return choice.repository ? `${choice.method} by ${choice.repository.split("/")[0]}` : choice.method;
}

function choiceNote(choice) {
  if (choice.drafter_id === NO_DRAFTER) return "The model answers on its own";
  if (choice.source === "base") return `Made for ${choice.target.split("/").pop()}, which this model was trained from, so it may help less`;
  return SOURCE_TEXT[choice.source] || "";
}

// `callbacks.save` stores the operator's choice and shows the model again.
export function createDrafterChoices(model, handlers, callbacks) {
  const node = element("section", "", "panel-box model-drafters");
  node.hidden = true;
  const status = element("p", "", "panel-help");
  status.setAttribute("aria-live", "polite");
  const list = element("ul");
  node.append(
    element("h3", "Drafter"),
    element("p", "A drafter guesses the next words so the model answers faster. The model still checks every guess.", "panel-help"),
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
  const row = (choice) => {
    const item = element("li");
    const name = element("div");
    name.append(element("strong", choiceName(choice)), element("p", choiceNote(choice), "panel-help"));
    const memory = element("div");
    if (choice.memory) {
      memory.append(
        element("span", `${gigabytes(choice.memory.gpu_bytes)} GB GPU, ${gigabytes(choice.memory.ram_bytes)} GB RAM`),
        element("p", choice.memory.fits
          ? `${choice.memory.context.toLocaleString()}-token context`
          : choice.drafter_id === NO_DRAFTER ? "Shared by GPU and memory" : "Too big for the GPU, so it is not used", "panel-help"),
      );
    }
    const badge = element("span");
    if (choice.active) badge.append(statusBadge("Chosen", "running"));
    else if (choice.recommended) badge.append(statusBadge("Suggested", "ready"));
    const actions = element("div", "", "model-drafter-actions");
    if (!choice.installed) {
      const get = button("Download", {
        variant: choice.recommended ? "primary" : "",
        focusKey: `model:drafter-download:${choice.drafter_id}`,
        disabled: callbacks.downloading?.(),
        onClick: () => callbacks.onDownload?.(choice.drafter_id),
      });
      get.setAttribute("aria-label", `Download ${choiceName(choice)}, ${formatSize(choice.size_bytes)}`);
      actions.append(get);
    } else if (!choice.active) {
      const use = button("Use", {
        focusKey: `model:drafter-use:${choice.drafter_id}`,
        onClick: () => callbacks.save(choice.drafter_id).catch((error) => report(`Not saved: ${errorMessage(error)}`, true)),
      });
      use.setAttribute("aria-label", `Use ${choiceName(choice)}`);
      actions.append(use);
      if (choice.size_bytes) {
        const drop = button("Delete", {
          variant: "danger",
          focusKey: `model:drafter-delete:${choice.drafter_id}`,
          onClick: () => remove(choice),
        });
        drop.setAttribute("aria-label", `Delete ${choiceName(choice)}`);
        actions.append(drop);
      }
    }
    item.append(name, element("span", choice.size_bytes ? formatSize(choice.size_bytes) : ""), memory, badge, actions);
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
      if (active?.memory) callbacks.onMemory?.(active.memory);
      if (restart) callbacks.onRestartRequired?.();
    } catch (error) {
      if (current !== request) return;
      node.hidden = false;
      report(`Drafters could not be listed: ${errorMessage(error)}`, true);
    }
  };

  return { node, load, render };
}
