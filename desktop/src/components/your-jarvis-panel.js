// Your Jarvis: the profile in use and the memory every conversation reads. The backend owns both.
import { button, buttonRow, facts } from "./ui/dom.js";
import { errorMessage } from "./ui/format.js";
import { createPanelLifecycle, messageRegion, renderPanelHeader, section, sectionState } from "./ui/panel.js";

let lifecycle = null;
let handlers = null;
let state = { profile: null, draft: "", loading: false, notice: "", error: "" };

const unsaved = () => Boolean(state.profile) && state.draft !== state.profile.memory;

function update(changes) {
  state = { ...state, ...changes };
  lifecycle?.draw(state);
}

function received(profile, notice = "") {
  update({ profile, draft: profile.memory, loading: false, notice, error: "" });
}

async function load() {
  // An edit left unsaved is still there on return.
  if (unsaved()) return;
  update({ loading: true, notice: "", error: "" });
  try {
    received(await handlers.getProfile());
  } catch (error) {
    update({ loading: false, error: errorMessage(error, "Your profile is unavailable.") });
  }
}

async function save() {
  try {
    received(await handlers.saveProfileMemory(state.draft, state.profile.memory), "Saved.");
  } catch (error) {
    update({ notice: "", error: errorMessage(error, "Your memory was not saved.") });
  }
}

async function reload() {
  update({ profile: null, draft: "" });
  await load();
}

function memoryBox() {
  const box = section("Memory");
  const help = document.createElement("p");
  help.className = "panel-help";
  help.textContent = "Every conversation reads these notes. Ask Jarvis to remember something, or write them here, one fact to a line.";
  const editor = document.createElement("textarea");
  editor.rows = 14;
  editor.value = state.draft;
  editor.dataset.focusKey = "profile:memory";
  editor.setAttribute("aria-label", "Memory notes");
  const count = document.createElement("p");
  count.className = "panel-help";
  const saveButton = button("Save", { variant: "primary", focusKey: "profile:save", onClick: save });
  const reloadButton = button("Discard changes", { focusKey: "profile:discard", onClick: reload });
  // Typing updates these in place: redrawing the panel would move the caret.
  const describe = () => {
    const length = state.draft.trim().length;
    const limit = state.profile.memory_limit;
    count.textContent = `${length.toLocaleString("en-US")} of ${limit.toLocaleString("en-US")} characters`;
    saveButton.disabled = !unsaved() || length > limit;
    reloadButton.disabled = !unsaved() && !state.error;
  };
  editor.addEventListener("input", () => {
    state.draft = editor.value;
    describe();
  });
  describe();
  box.append(help, editor, count, buttonRow(reloadButton, saveButton));
  return box;
}

function render() {
  const header = renderPanelHeader("Your Jarvis", { purpose: "The profile in use and what it remembers about you." });
  const messages = messageRegion(state);
  if (!state.profile) {
    const waiting = section("");
    sectionState(waiting, { loading: state.loading, error: state.error, thing: "your profile" });
    return [header, waiting];
  }
  const profile = section("Profile");
  profile.appendChild(facts([
    ["Assistant", state.profile.display_name],
    ["Profile", state.profile.profile_id],
  ]));
  return [header, messages, profile, memoryBox()];
}

export function openYourJarvisPanel(container, options) {
  handlers = options.handlers;
  lifecycle ??= createPanelLifecycle(container, { load, render, onClose: options.onClose });
  return lifecycle.open();
}

export function closeYourJarvisPanel() {
  lifecycle?.close();
}

export function yourJarvisPanelOpen() {
  return Boolean(lifecycle?.isOpen());
}
