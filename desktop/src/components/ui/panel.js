// The frame every Advanced Controls panel shares: header, message region, section states, and a
// lifecycle that keeps drafts, scroll, and focus across refreshes and category switches.
import { createRenderStateKeeper } from "../render-state.js";
import { appendText } from "./dom.js";
import { TEXT } from "./vocabulary.js";

export function renderPanelHeader(title, { purpose = "", action = null } = {}) {
  const header = document.createElement("div");
  header.className = "panel-header";
  const text = document.createElement("div");
  const heading = appendText(text, title, "h2");
  heading.tabIndex = -1;
  if (purpose) appendText(text, purpose, "p", "panel-purpose");
  header.appendChild(text);
  if (action) header.appendChild(action);
  return header;
}

// A panel re-render replaces its DOM, so which disclosures are open is kept here.
const openDisclosures = new Set();

// For a control that re-renders the panel as it closes its own disclosure: the browser reports the
// toggle only after that render has already reopened it.
export function closeDisclosure(key) {
  openDisclosures.delete(key);
}

// A list beside the item chosen from it. Each side scrolls on its own and keeps its position.
export function splitView(list, detail, scrollPrefix = "") {
  const layout = document.createElement("div");
  layout.className = "panel-split";
  for (const [key, children] of [["list", list], ["detail", detail]]) {
    const column = document.createElement("div");
    column.className = `panel-split-${key}`;
    column.dataset.scrollKey = `${scrollPrefix}${key}`;
    column.append(...children.filter(Boolean));
    layout.appendChild(column);
  }
  return layout;
}

export function disclosure(summary, key, className = "") {
  const node = document.createElement("details");
  if (className) node.className = className;
  node.open = openDisclosures.has(key);
  node.addEventListener("toggle", () => {
    if (node.open) openDisclosures.add(key);
    else openDisclosures.delete(key);
  });
  appendText(node, summary, "summary");
  return node;
}

// Notices and errors are separate channels announced to assistive technology.
export function messageRegion({ notice = "", error = "" } = {}) {
  const region = document.createElement("div");
  region.className = "panel-messages";
  region.setAttribute("aria-live", "polite");
  if (notice) appendText(region, notice, "p", "panel-notice");
  if (error) appendText(region, error, "p", "panel-error");
  return region;
}

export function section(title) {
  const node = document.createElement("section");
  node.className = "panel-box";
  if (title) appendText(node, title, "h3");
  return node;
}

// Renders the loading, error, or empty line for a section. Returns true when it rendered one,
// so the caller stops there.
export function sectionState(parent, { loading = false, error = "", empty = false, thing = "items" }) {
  if (loading) {
    appendText(parent, TEXT.loading(thing), "p", "panel-help");
    return true;
  }
  if (error) {
    appendText(parent, error, "p", "panel-error");
    return true;
  }
  if (empty) {
    appendText(parent, TEXT.empty(thing), "p", "panel-help");
    return true;
  }
  return false;
}

// `render(state)` returns the panel's children. `poll`, when given, runs every second while
// `poll.active()` is true and no field has focus, so typing is never interrupted.
export function createPanelLifecycle(container, { load, render, cancelPendingReads = () => {}, onClose, poll = null }) {
  const keeper = createRenderStateKeeper(container);
  let open = false;
  let timer = null;
  let latest = null;

  function draw(state) {
    latest = state;
    if (open) keeper.render(...render(state));
  }

  async function show() {
    open = true;
    container.hidden = false;
    if (latest) keeper.render(...render(latest));
    await load();
    keeper.release();
    if (poll) {
      timer = window.setInterval(() => {
        if (!poll.active()) return;
        const active = document.activeElement;
        if (active && ["INPUT", "TEXTAREA", "SELECT"].includes(active.tagName)) return;
        poll.run();
      }, 1000);
    }
    container.querySelector("h2")?.focus();
  }

  function close() {
    if (!open) return;
    open = false;
    cancelPendingReads();
    if (timer) {
      window.clearInterval(timer);
      timer = null;
    }
    keeper.retain();
    container.hidden = true;
    container.replaceChildren();
    onClose?.();
  }

  return { draw, open: show, close, isOpen: () => open };
}
