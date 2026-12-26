import { createModelDownload, createModelExplorer } from "./model-explorer.js";
import { createModelLibrary } from "./model-library.js";
import { createRenderStateKeeper } from "./render-state.js";
import { button } from "./ui/dom.js";
import { errorMessage } from "./ui/format.js";
import { renderPanelHeader } from "./ui/panel.js";

let activeContainer = null;
let keeper = null;
let generation = 0;
let panelHandlers = null;
let panelOptions = {};
let activeView = "library";
let shownModelId = null;
const exploreState = {};

function element(tagName, text = "", className = "") {
  const value = document.createElement(tagName);
  value.textContent = text;
  if (className) value.className = className;
  return value;
}

function panelHeader() {
  return renderPanelHeader("Models", { purpose: "Choose which model answers you." });
}

// Every view stays mounted, so a half-filled search survives a look at the models.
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

function renderModels(containerEl, models) {
  const refreshViews = () => {
    library?.render();
    explorer.render();
  };
  const download = createModelDownload(panelHandlers, {
    onChange: refreshViews,
    onInstalled: () => {
      library?.reload().catch(() => undefined);
      explorer.refresh();
    },
  });
  const explorer = createModelExplorer(exploreState, panelHandlers, download, { confirm: panelOptions.confirm });
  const library = models.error
    ? null
    : createModelLibrary(models, panelHandlers, {
      confirm: panelOptions.confirm,
      downloading: download.running,
      onDownload: (model) => download.start(model.repository, model.quantization),
      onDownloadDrafter: download.startDrafter,
      onDeleted: () => explorer.refresh(),
      shownModelId,
      onShown: (modelId) => { shownModelId = modelId; },
      onRestartRequired: () => panelOptions.markRestartRequired?.("model"),
    });

  const libraryNode = library?.node || element("p", models.error, "panel-error");
  const tabs = viewTabs([
    { id: "library", label: "Your models", node: libraryNode },
    { id: "explore", label: "Explore", node: explorer.node, onShow: explorer.show },
  ]);
  const children = [panelHeader(), tabs, download.node, libraryNode, explorer.node];
  if (keeper?.container === containerEl) keeper.render(...children);
  else containerEl.replaceChildren(...children);
  download.resume();
}

async function loadModelsPanel(containerEl) {
  const request = ++generation;
  if (!panelHandlers?.getLocalModels) {
    containerEl.replaceChildren(panelHeader(), element("p", "Models are unavailable.", "panel-error"));
    return;
  }
  const models = await panelHandlers.getLocalModels().catch((error) => ({
    error: `The models on this computer could not be listed: ${errorMessage(error)}`,
  }));
  if (request !== generation || activeContainer !== containerEl) return;
  renderModels(containerEl, models);
}

export async function openModelsPanel(containerEl, options = {}) {
  activeContainer = containerEl;
  panelHandlers = options.handlers || panelHandlers;
  panelOptions = { ...panelOptions, ...options };
  if (keeper?.container !== containerEl) {
    keeper = Object.assign(createRenderStateKeeper(containerEl), { container: containerEl });
  }
  containerEl.hidden = false;
  if (!containerEl.childNodes?.length) {
    containerEl.replaceChildren(panelHeader(), element("p", "Loading models…", "panel-help"));
  }
  await loadModelsPanel(containerEl);
  if (activeContainer !== containerEl) return;
  keeper.release();
  containerEl.querySelector("h2")?.focus();
}

export function closeModelsPanel() {
  if (!activeContainer) return;
  generation += 1;
  if (keeper?.container === activeContainer) keeper.retain();
  activeContainer.hidden = true;
  activeContainer.replaceChildren();
  activeContainer = null;
  shownModelId = null;
  panelOptions.onClose?.();
}

export function modelsPanelOpen() {
  return Boolean(activeContainer);
}
