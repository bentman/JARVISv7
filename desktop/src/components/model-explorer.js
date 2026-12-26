// Finding models on Hugging Face: search, the versions of one model, and the download in progress.
import { FIT_TEXT, formatSize } from "./model-library.js";
import { confirmDestructive } from "./ui/confirm.js";
import { button, buttonRow, facts, field, listRow, option, statusBadge } from "./ui/dom.js";
import { errorMessage } from "./ui/format.js";
import { disclosure, splitView } from "./ui/panel.js";

const HUB_URL = "https://huggingface.co";
const ORDERS = [
  ["trending_score", "Trending"],
  ["downloads", "Most downloaded"],
  ["likes", "Most liked"],
  ["last_modified", "Newest"],
];
const TOKEN_TEXT = {
  jarvis: "Downloads use the token saved in JARVIS.",
  computer: "Downloads use the Hugging Face token already set up on this computer. A token saved here is used instead.",
  none: "No token is set. Public models work without one; a token makes downloads faster and opens models that need a sign-in.",
};
const POLL_MS = 1000;

function element(tagName, text = "", className = "") {
  const node = document.createElement(tagName);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

const compact = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });
const shortName = (repository) => repository.split("/").pop();
const owner = (repository) => repository.split("/")[0];
const downloadName = (download) => `${shortName(download.repository)} ${download.quantization}`;

// One download runs at a time, whichever view started it, so its progress sits above both views.
export function createModelDownload(handlers, { onChange = () => {}, onInstalled = () => {} } = {}) {
  const node = element("div", "", "model-download");
  node.hidden = true;
  const message = element("p");
  message.setAttribute("aria-live", "polite");
  const bar = element("progress");
  bar.setAttribute("aria-label", "Download progress");
  const amount = element("span", "", "panel-help");
  const cancel = button("Cancel download", {
    focusKey: "model:download-cancel",
    onClick: async () => {
      cancel.disabled = true;
      try {
        apply((await handlers.cancelModelDownload()).download);
      } catch (error) {
        say(`The download could not be cancelled: ${errorMessage(error)}`, true);
        cancel.disabled = false;
      }
    },
  });
  const progress = element("div", "", "model-download-progress");
  progress.append(bar, amount, cancel);
  node.append(message, progress);
  let running = false;

  const say = (text, failed = false) => {
    node.hidden = false;
    if (message.textContent !== text) message.textContent = text;
    message.className = failed ? "panel-error" : "panel-notice";
  };
  const apply = (download) => {
    const wasRunning = running;
    running = download?.state === "running";
    progress.hidden = !running;
    if (running) {
      say(`Downloading ${downloadName(download)}`);
      cancel.disabled = false;
      bar.max = download.total_bytes;
      if (download.downloaded_bytes) bar.value = Math.min(download.downloaded_bytes, download.total_bytes);
      else bar.removeAttribute("value");
      amount.textContent = download.downloaded_bytes
        ? `${formatSize(download.downloaded_bytes)} of ${formatSize(download.total_bytes)}`
        : `${formatSize(download.total_bytes)}, starting`;
    } else if (wasRunning && download) {
      if (download.state === "completed") say(`${downloadName(download)} is ready in Your models.`);
      else if (download.state === "cancelled") say(`The download of ${downloadName(download)} was cancelled.`);
      else say(`${downloadName(download)} was not downloaded: ${download.error}`, true);
    }
    if (running !== wasRunning) {
      onChange();
      if (running) setTimeout(poll, POLL_MS);
      else if (download?.state === "completed") onInstalled();
    }
  };
  const poll = async () => {
    if (!running || !node.isConnected) return;
    try {
      apply((await handlers.getModelDownload()).download);
    } catch (error) {
      amount.textContent = `Progress is unavailable: ${errorMessage(error)}`;
    }
    if (running) setTimeout(poll, POLL_MS);
  };

  const begin = async (name, request) => {
    say(`Checking ${name}…`);
    progress.hidden = true;
    try {
      apply((await request()).download);
    } catch (error) {
      say(`The download could not start: ${errorMessage(error)}`, true);
    }
  };

  return {
    node,
    running: () => running,
    start: (repository, quantization) =>
      begin(`${shortName(repository)} ${quantization}`, () => handlers.startModelDownload(repository, quantization)),
    startDrafter: (drafterId) => begin("the drafter", () => handlers.startDrafterDownload(drafterId)),
    resume: async () => {
      try {
        apply((await handlers.getModelDownload()).download);
      } catch {
        // Nothing is shown until the operator asks for a download.
      }
    },
  };
}

function tokenSettings(handlers, { onError, confirm }) {
  const box = disclosure("Hugging Face token", "models:hub-token", "model-token");
  const status = element("p", "", "panel-help");
  status.setAttribute("aria-live", "polite");
  const input = element("input");
  input.type = "password";
  input.autocomplete = "off";
  input.dataset.focusKey = "model:token";
  const save = button("Save token", { type: "submit", focusKey: "model:token-save" });
  const remove = button("Remove token", { variant: "danger", focusKey: "model:token-remove" });
  const show = ({ source }) => {
    status.className = "panel-help";
    status.textContent = TOKEN_TEXT[source || "none"];
    remove.hidden = source !== "jarvis";
  };
  const change = async (work) => {
    save.disabled = remove.disabled = true;
    try {
      show(await work());
      input.value = "";
    } catch (error) {
      status.className = "panel-error";
      status.textContent = errorMessage(error);
    } finally {
      save.disabled = remove.disabled = false;
    }
  };
  const form = element("form", "", "panel-form");
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!input.value.trim()) return;
    status.className = "panel-help";
    status.textContent = "Checking the token with Hugging Face…";
    change(() => handlers.saveHubToken(input.value.trim()));
  });
  remove.addEventListener("click", () => change(() => handlers.deleteHubToken()));
  const rotate = button("Rotate encryption key", { variant: "ghost", focusKey: "model:key-rotate" });
  rotate.addEventListener("click", async () => {
    if (!(await confirm("Rotate the encryption key? Your stored keys are encrypted again with a new one."))) return;
    status.className = "panel-help";
    status.textContent = "Rotating the encryption key…";
    try {
      await handlers.rotateSecretStoreKey();
      status.textContent = "Encryption key rotated.";
    } catch (error) {
      status.className = "panel-error";
      status.textContent = `Key rotation failed: ${errorMessage(error)}`;
    }
  });
  remove.hidden = true;
  form.append(
    status,
    field("Token", input, { help: "Stored encrypted on this computer. A read-only token is enough." }),
    buttonRow(save, remove, button("Get a token", {
      variant: "ghost",
      onClick: () => handlers.openWebPage(`${HUB_URL}/settings/tokens`).catch(onError),
    }), rotate),
  );
  box.append(form);
  return {
    node: box,
    load: async () => {
      try {
        show(await handlers.getHubToken());
      } catch (error) {
        status.className = "panel-error";
        status.textContent = errorMessage(error);
      }
    },
  };
}

// `state` outlives the panel's re-renders, so a search stays on screen.
export function createModelExplorer(state, handlers, download, { confirm = confirmDestructive } = {}) {
  const root = element("div", "", "model-explorer");
  const status = element("p", "", "panel-help");
  status.setAttribute("aria-live", "polite");
  const results = element("div", "", "model-results");
  let searchRequest = 0;
  let openRequest = 0;

  const report = (text, failed = false) => {
    status.textContent = text;
    status.className = failed ? "panel-error" : "panel-help";
  };
  const token = tokenSettings(handlers, { onError: (error) => report(errorMessage(error), true), confirm });

  const query = element("input");
  query.type = "search";
  query.placeholder = "Name of a model, such as qwen3 or gemma";
  query.value = state.query || "";
  query.dataset.focusKey = "model:search";
  const order = element("select");
  order.dataset.focusKey = "model:search-order";
  order.append(...ORDERS.map(([value, label]) => option(value, label, value === state.order)));

  const search = async () => {
    const request = ++searchRequest;
    state.query = query.value.trim();
    state.order = order.value;
    report("Searching Hugging Face…");
    try {
      const { models } = await handlers.searchModelHub(state.query, state.order);
      if (request !== searchRequest) return;
      state.models = models;
      state.repository = null;
      state.opened = null;
      report(models.length ? "" : `No models match “${state.query}”. Try a shorter name.`);
      render();
      if (models.length) await open(models[0].repository);
    } catch (error) {
      if (request === searchRequest) report(`Hugging Face could not be searched: ${errorMessage(error)}`, true);
    }
  };
  const open = async (repository) => {
    const request = ++openRequest;
    state.repository = repository;
    state.opened = null;
    state.openError = "";
    render();
    try {
      const opened = await handlers.getHubRepository(repository);
      if (request !== openRequest) return;
      state.opened = opened;
    } catch (error) {
      if (request !== openRequest) return;
      state.openError = errorMessage(error);
    }
    render();
  };

  const versionRow = (model, version) => {
    const row = element("li");
    const name = element("strong", version.quantization);
    const size = element("span", formatSize(version.size_bytes));
    const fit = element("span", FIT_TEXT[version.fit] || version.fit, "panel-help");
    const note = element("span");
    if (version.recommended) note.append(statusBadge("Suggested", "ready"));
    const action = version.installed_model_id
      ? element("span", "On this computer", "panel-help")
      : button("Download", {
        variant: version.recommended ? "primary" : "",
        focusKey: `model:download:${version.quantization}`,
        disabled: download.running(),
        onClick: async () => {
          if (version.fit === "too_large" && !await confirm(
            `${shortName(model.repository)} ${version.quantization} needs more memory than this computer has, so it may not start. It takes ${formatSize(version.size_bytes)} on disk.`,
            { title: "Download a model that is too big?", confirmLabel: "Download" },
          )) return;
          download.start(model.repository, version.quantization);
        },
      });
    if (action.tagName === "BUTTON") action.setAttribute("aria-label", `Download ${version.quantization}, ${formatSize(version.size_bytes)}`);
    row.append(name, size, fit, note, action);
    return row;
  };

  const detail = () => {
    const model = (state.models || []).find((item) => item.repository === state.repository);
    if (!model) return [];
    const heading = element("div", "", "model-heading");
    const title = element("div");
    title.append(element("h3", shortName(model.repository)), element("p", `By ${owner(model.repository)}`, "panel-help"));
    heading.append(title, button("Open on Hugging Face", {
      variant: "ghost",
      focusKey: "model:hub-page",
      onClick: () => handlers.openWebPage(`${HUB_URL}/${model.repository}`).catch((error) => report(errorMessage(error), true)),
    }));
    if (state.openError) return [heading, element("p", state.openError, "panel-error")];
    if (!state.opened) return [heading, element("p", "Loading versions…", "panel-help")];
    const { model: about, license, base_models: bases, size_label: sizeLabel, expert_count: experts, versions } = state.opened;
    const entries = [
      ["Type", [about.architecture, about.parameters ? `${compact.format(about.parameters)} parameters` : sizeLabel, experts && `${experts} experts`].filter(Boolean).join(", ")],
      ["Longest context", about.context_length && `${about.context_length.toLocaleString()} tokens`],
      ["Made from", (bases || []).join(", ")],
      ["License", license],
      ["Popularity", `${compact.format(about.downloads)} downloads, ${compact.format(about.likes)} likes`],
      ["Updated", about.updated_at && new Date(about.updated_at).toLocaleDateString()],
    ];
    const list = element("ul", "", "model-versions");
    // Some models have dozens of versions, so the suggested one leads.
    const ordered = [...versions].sort((a, b) => Number(b.recommended) - Number(a.recommended));
    list.append(...ordered.map((version) => versionRow(about, version)));
    return [
      heading,
      about.gated && element("p", "This model asks you to accept its terms on Hugging Face first. Open its page, accept them, then save your token below.", "panel-notice"),
      facts(entries.filter(([, value]) => value)),
      element("h3", "Versions"),
      versions.length
        ? element("p", "Smaller versions are faster and need less memory. Larger ones are more accurate.", "panel-help")
        : element("p", "This model has no version JARVIS can run.", "panel-empty"),
      list,
    ];
  };

  const render = () => {
    const models = state.models || [];
    if (!models.length) {
      results.replaceChildren();
      return;
    }
    const list = element("div", "", "panel-list");
    list.append(...models.map((model) => listRow(shortName(model.repository), {
      meta: [
        owner(model.repository),
        model.parameters && `${compact.format(model.parameters)} parameters`,
        `${compact.format(model.downloads)} downloads`,
      ].filter(Boolean).join(", "),
      badge: model.gated ? statusBadge("Needs sign-in", "idle") : null,
      selected: model.repository === state.repository,
      focusKey: `model:hub:${model.repository}`,
      onClick: () => {
        const loading = open(model.repository);
        results.querySelector('.panel-row[aria-pressed="true"]')?.focus({ preventScroll: true });
        return loading;
      },
    })));
    const scroll = results.querySelector('[data-scroll-key="explore-list"]')?.scrollTop || 0;
    results.replaceChildren(splitView([list], detail(), "explore-"));
    results.querySelector('[data-scroll-key="explore-list"]').scrollTop = scroll;
  };

  const form = element("form", "", "model-search");
  form.append(field("Search Hugging Face", query), field("Sort by", order), button("Search", { type: "submit", variant: "primary", focusKey: "model:search-go" }));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    search();
  });
  order.addEventListener("change", search);
  root.append(form, status, results, token.node);
  render();

  return {
    node: root,
    // Hugging Face is contacted only once the operator opens this view.
    show: () => {
      if (state.models) return;
      search();
      token.load();
    },
    refresh: () => (state.repository ? open(state.repository) : undefined),
    render,
  };
}
