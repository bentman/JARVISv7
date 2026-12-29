import { test } from "node:test";
import { strict as assert } from "node:assert";
import { bootDesktop, desktopResponses } from "./support.mjs";

const text = (app, selector) => app.$(selector)?.textContent ?? "";
const optionValues = (select) => [...select.options].map((option) => option.value);

async function started(options) {
  const app = await bootDesktop(options);
  await app.until(() => text(app, "#backend-health") === "ok" && !app.$("#send-button").disabled, "desktop startup");
  return app;
}

test("startup must render backend readiness, session, and voice controls from the backend", async () => {
  const session = { session_id: "session-1", state: "LISTENING", turn_count: 0, active: true };
  const app = await started({
    responses: {
      get_session_status: session,
      get_desktop_status: () => ({ session, resident_voice: desktopResponses().get_resident_voice_status, wake: desktopResponses().get_wake_status }),
    },
  });
  try {
    assert.equal(text(app, "#session-id"), "session-1");
    assert.equal(text(app, "#session-turn-count"), "0");
    assert.equal(text(app, "#startup-state"), "Ready", "System State must come from readiness");
    assert.equal(text(app, "#backend-arch"), "amd64", "backend summary must show Arch");
    const readiness = text(app, "#readiness-panel");
    assert.ok(readiness.includes("Language model"), "readiness must show the language model");
    assert.ok(!readiness.includes("Status"), "readiness must not repeat the status fact");
    assert.ok(!readiness.includes("Profile"), "readiness must not include removed Profile fact");
    assert.equal(app.$("#degraded-conditions").hidden, true, "a ready host must not show degraded rows");
    await app.until(() => app.commands().includes("get_desktop_status"), "the consolidated status poll");
    assert.ok(text(app, "#voice-detail").includes("state: LISTENING"), "conversation debug must render from session status");
    const activeRail = [...app.document.querySelectorAll(".turn-status-label.active")].map((node) => node.dataset.label);
    assert.deepEqual(activeRail, ["LISTEN"], "the turn rail must follow the backend session state");

    assert.deepEqual(optionValues(app.$("#resident-tts-voice")), ["bf_isabella", "am_adam"], "voices must come from the backend");
    assert.equal(app.$("#resident-tts-voice").value, "bf_isabella");
    assert.deepEqual(optionValues(app.$("#resident-mode")), ["ptt-only", "ptt+wake", "hands-free", "continuous"]);

    assert.equal(app.document.querySelectorAll("#conversation-log .message.system").length, 0, "lifecycle facts belong to System State, not the conversation");

    const commands = app.commands();
    assert.ok(commands.indexOf("get_resident_voice_status") < commands.indexOf("get_readiness"),
      "the resident stream must be ensured before readiness is read");
    assert.ok(!commands.includes("start_wake_monitor"), "startup must not start wake monitoring on its own");
  } finally {
    app.close();
  }
});

test("a blocked readiness family must make System State Degraded and list why", async () => {
  const app = await started({
    responses: {
      get_readiness: {
        status: "ready", arch: "amd64", profile_id: "profile-1",
        families: { stt: { family: "stt", ready: false, reason: "STT model missing" }, llm: { family: "llm", ready: true } },
        services: {},
      },
    },
  });
  try {
    assert.equal(text(app, "#startup-state"), "Degraded");
    assert.equal(app.$("#degraded-conditions").hidden, false);
    assert.ok(text(app, "#degraded-conditions").includes("STT model missing"));
  } finally {
    app.close();
  }
});

test("a failed backend start must show its diagnostics and Backend unavailable", async () => {
  const failure = { failure: "backend exited", diagnostics: { python_path: "C:\\py\\python.exe", host: "127.0.0.1", port: 8765 } };
  const app = await bootDesktop({ responses: { start_backend: new Error(JSON.stringify(failure)) } });
  try {
    await app.until(() => text(app, "#backend-health") === "error", "the startup failure");
    assert.equal(text(app, "#startup-state"), "Backend unavailable");
    assert.equal(text(app, "#error-panel"), "backend exited");
    assert.ok(text(app, "#backend-diagnostics").includes("python_path: C:\\py\\python.exe"), "launch diagnostics must render");
    assert.equal(app.$("#send-button").disabled, true, "text entry must stay disabled without a backend");
  } finally {
    app.close();
  }

  let backendUp = true;
  const restarted = await started({
    responses: {
      start_backend: () => {
        if (!backendUp) throw new Error(JSON.stringify(failure));
        return { session_id: "session-1", turn_count: 0, diagnostics: {} };
      },
    },
  });
  try {
    const restart = restarted.$("#retry-start-backend");
    backendUp = false;
    restart.click();
    assert.equal(restart.disabled, true, "a restart in progress must not be started twice");
    await restarted.until(() => text(restarted, "#startup-state") === "Backend unavailable", "the failed restart");
    assert.equal(text(restarted, ".turn-status-word"), "Offline");
    assert.equal(text(restarted, "#error-panel"), "backend exited");
    assert.equal(restarted.$("#send-button").disabled, true);
    await restarted.until(() => !restart.disabled, "Restart to be available again");
    backendUp = true;
    restart.click();
    await restarted.until(() => text(restarted, "#startup-state") === "Ready" && !restarted.$("#send-button").disabled, "the recovery");
  } finally {
    restarted.close();
  }

  const bridgeless = await bootDesktop({ bridge: false });
  try {
    await bridgeless.until(() => text(bridgeless, "#backend-health") === "error", "the missing bridge");
    assert.equal(text(bridgeless, "#startup-state"), "Backend unavailable");
    assert.match(text(bridgeless, "#error-panel"), /Tauri command bridge is unavailable/);
  } finally {
    bridgeless.close();
  }
});

test("a text turn must render as text, and a failed turn must not fail System State", async () => {
  let reply = { final_state: "IDLE", response_text: "<b>Hello</b>" };
  let presenceWhilePending = [];
  let wordWhilePending = "";
  const app = await started({ responses: {
    submit_text: async () => {
      // An idle status read while the turn is pending must not end it on screen.
      const read = app.commands().filter((command) => command === "get_desktop_status").length;
      app.document.dispatchEvent(new app.window.Event("visibilitychange"));
      await new Promise((resolve) => setTimeout(resolve, 30));
      assert.ok(app.commands().filter((command) => /get_(desktop|session)_status/.test(command)).length > read);
      wordWhilePending = text(app, ".turn-status-word");
      presenceWhilePending = presence();
      return reply;
    },
  } });
  const presence = () => [...app.document.querySelectorAll("#conversation-log .message.presence p")].map((node) => node.textContent);
  try {
    const submit = async (words) => {
      const turnsBefore = app.commands().filter((command) => command === "submit_text").length;
      app.$("#text-input").value = words;
      app.$("#text-form").dispatchEvent(new app.window.Event("submit", { cancelable: true }));
      await app.until(
        () => app.commands().filter((command) => command === "submit_text").length > turnsBefore && !app.$("#send-button").disabled,
        "the turn to finish",
      );
    };
    const sessionReads = () => app.commands().filter((command) => command === "get_session_status").length;
    const sessionReadsBefore = sessionReads();
    await submit("hi there");
    await app.until(() => sessionReads() > sessionReadsBefore, "the session refresh after a turn");
    assert.deepEqual(app.calls.find((call) => call.command === "submit_text").args, { text: "hi there", webSearch: false });
    const assistant = [...app.document.querySelectorAll("#conversation-log .message.assistant")].at(-1);
    assert.equal(assistant.querySelector("p").textContent, "<b>Hello</b>", "backend text must render as text, not markup");
    assert.equal(assistant.querySelector("b"), null);
    assert.deepEqual(presenceWhilePending, ["Thinking…"], "the reasoning presence line must show while the turn runs");
    assert.equal(wordWhilePending, "Thinking", "the turn status must agree with the pending turn");
    assert.deepEqual(presence(), [], "presence must leave with the turn");

    reply = { final_state: "FAILED", failure_reason: "model timed out", response_text: "" };
    await submit("again");
    await app.until(() => text(app, "#error-panel") === "model timed out", "the turn failure");
    assert.equal(text(app, "#startup-state"), "Ready", "a failed turn must not replace System State");
    assert.deepEqual(presence(), []);
    app.$("#error-dismiss").click();
    assert.ok(app.$("#error-panel").classList.contains("hidden"), "an error must be dismissible");
  } finally {
    app.close();
  }
});

test("the conversation must show every interface's turns and let the approval it waits on be decided from the card or Actions", async () => {
  const turn = (fields) => ({ input_modality: "text", agent: null, final_state: "IDLE", failure_reason: null, actions: [], ...fields });
  const history = [
    turn({ turn_id: "t1", origin: "desktop", transcript: "hello", response_text: "Hi." }),
    turn({
      turn_id: "t2", origin: "acp", transcript: "write the notes", response_text: "Shall I run it?",
      actions: [{ proposal_id: "p-1", capability_id: "fs.write_file", status: "pending" }],
    }),
  ];
  const pending = { proposal_id: "p-1", capability_id: "fs.write_file", label: "Run notes write_file", reason: "" };
  let session = { session_id: "session-1", state: "IDLE", turn_count: 2, active: true, pending_approval: pending };
  const app = await started({
    responses: {
      get_session_status: () => session,
      get_desktop_status: () => ({ session, resident_voice: desktopResponses().get_resident_voice_status, wake: desktopResponses().get_wake_status }),
      get_session_turns: (args) => ({ session_id: "session-1", turns: history.slice(history.findIndex((item) => item.turn_id === args.after) + 1) }),
      decide_action: () => {
        history.push(turn({
          turn_id: "t3", origin: "panel", transcript: "Confirm", response_text: "Done.",
          actions: [{ proposal_id: "p-1", capability_id: "fs.write_file", status: "success" }],
        }));
        session = { ...session, turn_count: 3, pending_approval: null };
        return { proposal_id: "p-1", status: "succeeded" };
      },
      get_action_status: (args) => ({ proposal_id: args.proposalId, capability_id: "fs.write_file", status: "pending", records: [] }),
    },
  });
  try {
    const entries = () => [...app.document.querySelectorAll("#conversation-log .message")];
    const said = (kind) => entries().filter((node) => node.classList.contains(kind)).map((node) => node.querySelector("p").textContent);
    assert.deepEqual(said("user"), ["hello", "write the notes"], "turns from every interface must load at startup");
    assert.deepEqual(said("assistant"), ["Hi.", "Shall I run it?"]);
    const acpReply = entries().find((node) => node.dataset.turnId === "t2");
    assert.equal(acpReply.querySelector(".message-meta strong").textContent, "JARVIS", "the reply must name its speaker");
    const acpAsk = entries().find((node) => node.querySelector("p").textContent === "write the notes");
    assert.ok(acpAsk.textContent.includes("ACP client"), "a bridge turn must carry its origin");

    const card = () => app.$("#conversation-log .message.approval");
    await app.until(() => card(), "the approval card");
    assert.equal(card().querySelector("p").textContent, "Run notes write_file");

    const actionChip = [...acpReply.querySelectorAll("button.chip")].find((node) => node.textContent.includes("Pending"));
    actionChip.click();
    await app.until(() => app.calls.some((call) => call.command === "get_action_status"), "the linked action");
    assert.equal(app.$("#advanced-panel").open, true, "an action chip must open Advanced Controls");
    assert.deepEqual(app.calls.find((call) => call.command === "get_action_status").args, { proposalId: "p-1" });
    app.$("#advanced-panel-close").click();

    [...card().querySelectorAll("button")].find((node) => node.textContent === "Approve").click();
    await app.until(() => !card() && said("user").length === 3, "the decision and the turn it ran");
    assert.deepEqual(app.calls.find((call) => call.command === "decide_action").args, { proposalId: "p-1", outcome: "approved", reason: null });
    assert.equal(said("user").at(-1), "Approved", "a panel decision must read as the operator's answer");
    assert.equal(said("assistant").at(-1), "Done.");
    assert.equal(entries().filter((node) => node.dataset.turnId === "t2").length, 1, "a turn must render once however often it is synced");
    assert.ok(actionChip.textContent.includes("Completed"), "the turn that asked must show how its action ended, not that it is still waiting");
  } finally {
    app.close();
  }
});

test("saved preferences must be restored only when the backend still offers them", async () => {
  const restored = await started({
    storage: { jarvisv7_active_tts_voice: "am_adam" },
  });
  try {
    assert.deepEqual(restored.calls.find((call) => call.command === "set_resident_voice_tts_voice")?.args, { voice: "am_adam" });
    assert.equal(restored.$("#resident-tts-voice").value, "am_adam");
  } finally {
    restored.close();
  }

  const stale = await started({ storage: { jarvisv7_active_tts_voice: "gone_voice" } });
  try {
    assert.ok(!stale.commands().includes("set_resident_voice_tts_voice"));
    assert.equal(stale.window.localStorage.getItem("jarvisv7_active_tts_voice"), null, "an unsupported saved voice must be cleared");
  } finally {
    stale.close();
  }
});

test("choosing a voice mode must go through the backend, and a wake outage must fall back to PTT", async () => {
  const app = await started({ responses: { get_wake_status: new Error("wake service down") } });
  try {
    const mode = app.$("#resident-mode");
    mode.value = "hands-free";
    mode.dispatchEvent(new app.window.Event("change"));
    await app.until(() => app.window.localStorage.getItem("jarvisv7_active_resident_voice_mode") === "hands-free", "the saved mode");
    assert.deepEqual(app.calls.find((call) => call.command === "set_resident_voice_mode")?.args, { mode: "hands-free" });
    await app.until(() => text(app, "#wake-indicator").includes("Use Talk instead"), "the wake fallback");
    assert.ok(text(app, "#wake-indicator").includes("wake service down"), "a wake failure must show its reason in the open");
    assert.equal(app.$("#wake-toggle").disabled, true);
  } finally {
    app.close();
  }
});

test("Advanced Controls must open one dialog, switch categories through the rail, and close from the backdrop", async () => {
  const app = await started();
  try {
    const dialog = app.$("#advanced-panel");
    const selected = () => [...app.document.querySelectorAll("#advanced-panel-rail button[data-category]")]
      .filter((button) => button.getAttribute("aria-selected") === "true").map((button) => button.dataset.category);
    assert.equal(dialog.parentElement, app.document.body, "the dialog must sit outside the main shell");

    app.$("#advanced-controls-trigger").click();
    assert.equal(dialog.open, true);
    await app.until(() => selected().join() === "models", "the models category");
    assert.ok(app.commands().includes("get_local_models"), "Models must mount from the backend");
    assert.equal(app.$("#models-panel").hidden, false);
    const detailPane = app.document.querySelector(".advanced-panel-detail");
    const choose = async (category) => {
      app.document.querySelector(`#advanced-panel-rail button[data-category="${category}"]`).click();
      await app.until(() => selected().join() === category, `the ${category} category`);
    };
    detailPane.scrollTop = 150;

    await choose("extensions");
    assert.equal(detailPane.scrollTop, 0, "a category must not inherit another category's scroll position");
    const draft = () => app.document.querySelector('#extensions-panel [data-draft-key="add-tool:name"]');
    const addTool = () => app.document.querySelector('#extensions-panel [data-focus-key="add:tool"]');
    await app.until(() => addTool(), "the Add local tool button");
    addTool().click();
    await app.until(() => draft(), "the Add local tool form");
    draft().value = "Changelog writer";

    await choose("agents");
    assert.ok(app.commands().includes("list_agents"), "the Agents category must mount");
    assert.equal(app.$("#models-panel").hidden, true, "switching must close the previous category");
    assert.equal(app.$("#extensions-panel").hidden, true);

    await choose("extensions");
    await app.until(() => draft()?.value === "Changelog writer", "the unsent draft to survive a category switch");
    await choose("models");
    assert.equal(detailPane.scrollTop, 150, "returning to a category must restore where it was scrolled");
    await choose("agents");

    dialog.dispatchEvent(new app.window.MouseEvent("click", { bubbles: true }));
    assert.equal(dialog.open, false, "a backdrop click must close the dialog");
    assert.deepEqual(selected(), [], "closing must clear the rail selection");
    assert.equal(app.$("#agents-panel").hidden, true, "closing must unmount the active category");

    app.$("#advanced-controls-trigger").click();
    await app.until(() => selected().join() === "agents", "reopening on the last category");
    app.$("#advanced-panel-close").click();
    assert.equal(dialog.open, false, "the Close control must close the dialog");
  } finally {
    app.close();
  }
});

test("Advanced Controls must count what waits on the operator and restart once for saved changes", async () => {
  const fields = [{ key: "SEARXNG_PORT", section: "Optional Services", description: "SearXNG service port.", value: "8910", editable: true }];
  const app = await started({
    responses: {
      get_pending_actions: { pending: [{ proposal_id: "p-1" }, { proposal_id: "p-2" }] },
      get_operator_config: { fields },
      write_operator_config: { written: ["SEARXNG_PORT"], rejected: [] },
    },
  });
  try {
    const badge = (category) => text(app, `#advanced-panel-rail button[data-category="${category}"] .rail-badge`);
    const bar = app.$("#advanced-restart");
    app.$("#advanced-controls-trigger").click();
    await app.until(() => badge("actions") === "2", "the waiting count");
    assert.equal(badge("settings"), "", "a section with nothing waiting must show no count");
    assert.equal(bar.hidden, true);

    app.document.querySelector('#advanced-panel-rail button[data-category="settings"]').click();
    const save = () => app.document.querySelector('#settings-panel [data-focus-key="settings:save"]');
    const port = () => app.document.querySelector('#settings-panel [name="SEARXNG_PORT"]');
    await app.until(() => save(), "the settings form");
    assert.equal(save().disabled, true, "there must be nothing to save before a change");
    port().value = "8911";
    port().dispatchEvent(new app.window.Event("input"));
    assert.equal(save().disabled, false);
    save().click();
    await app.until(() => !bar.hidden, "the restart notice");
    app.document.querySelector('#advanced-panel-rail button[data-category="agents"]').click();
    await app.until(() => !app.$("#agents-panel").hidden, "another section");
    assert.equal(bar.hidden, false, "the restart notice must follow the operator to every section");

    app.$("#advanced-restart-now").click();
    await app.until(() => bar.hidden, "the restart");
    assert.ok(app.commands().includes("stop_backend"), "Restart now must restart the backend");
    assert.equal(app.$("#agents-panel").hidden, false, "the open section must survive the restart");
  } finally {
    app.close();
  }
});

test("the composer must send on Enter, keep new lines, and start voice without losing the draft", async () => {
  const app = await started({ responses: { invoke_resident_ptt: { session_id: "session-1", state: "IDLE", turn_count: 0 } } });
  try {
    const input = app.$("#text-input");
    const press = (init) => {
      const event = new app.window.KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init });
      input.dispatchEvent(event);
      return event;
    };
    const count = (command) => app.commands().filter((name) => name === command).length;

    input.value = "first line";
    assert.equal(press({ key: "Enter", shiftKey: true }).defaultPrevented, false, "Shift+Enter must insert a line");
    press({ key: "Enter", isComposing: true });
    assert.equal(count("submit_text"), 0, "confirming an IME composition must not send");

    app.$("#advanced-controls-trigger").click();
    press({ code: "Space", key: " ", ctrlKey: true });
    assert.equal(count("invoke_resident_ptt"), 0, "voice must not start behind an open dialog");
    app.$("#advanced-panel-close").click();

    press({ code: "Space", key: " ", ctrlKey: true });
    assert.equal(count("invoke_resident_ptt"), 1, "Ctrl+Space must work from the message box");
    assert.equal(input.value, "first line", "starting voice must keep the draft");

    press({ key: "Enter" });
    await app.until(() => count("submit_text") === 1, "Enter to send");
  } finally {
    app.close();
  }
});

test("status refreshes must leave the voice controls and open details alone", async () => {
  const app = await started();
  try {
    await app.until(() => app.commands().includes("get_desktop_status"), "the first status poll");
    const voices = [...app.$("#resident-tts-voice").options];
    const modes = [...app.$("#resident-mode").options];
    const details = app.$("#resident-voice-fields").closest("details");
    details.open = true;
    const polls = app.commands().filter((command) => command === "get_desktop_status").length;
    app.document.dispatchEvent(new app.window.Event("visibilitychange"));
    await new Promise((resolve) => setTimeout(resolve, 3100));
    app.document.dispatchEvent(new app.window.Event("visibilitychange"));
    await app.until(() => app.commands().filter((command) => command === "get_desktop_status").length > polls, "another status poll");
    assert.ok([...app.$("#resident-tts-voice").options].every((option, index) => option === voices[index]), "a poll must not rebuild the voice list");
    assert.ok([...app.$("#resident-mode").options].every((option, index) => option === modes[index]), "a poll must not rebuild the mode list");
    assert.equal(details.open, true);
    assert.ok(text(app, "#resident-voice-fields").includes("Audio stream"));
  } finally {
    app.close();
  }
});

test("a reader who has scrolled up must be told about new messages, not moved", async () => {
  let scrollUp = () => undefined;
  const app = await started({ responses: { submit_text: () => {
    scrollUp();
    return { final_state: "IDLE", response_text: "Hello." };
  } } });
  try {
    const log = app.$("#conversation-log");
    const jump = app.$("#new-messages");
    Object.defineProperties(log, { scrollHeight: { value: 1000 }, clientHeight: { value: 200 } });
    scrollUp = () => { log.scrollTop = 100; };
    app.$("#text-input").value = "hello";
    app.$("#text-form").dispatchEvent(new app.window.Event("submit", { cancelable: true }));
    await app.until(() => !jump.hidden, "the new-messages button");
    assert.equal(log.scrollTop, 100);
    jump.click();
    assert.equal(log.scrollTop, 1000);
    assert.equal(jump.hidden, true);
  } finally {
    app.close();
  }
});

test("prompt draft must be restored on submit_text failure, and prompt history recalls prior entries", async () => {
  let shouldFail = false;
  const app = await started({
    responses: {
      submit_text: () => {
        if (shouldFail) throw new Error("IPC transport timeout");
        return { final_state: "IDLE", response_text: "Done" };
      },
    },
  });
  try {
    const input = app.$("#text-input");
    const form = app.$("#text-form");

    // Successful submission adds to history
    input.value = "prompt one";
    form.dispatchEvent(new app.window.Event("submit", { cancelable: true }));
    await app.until(() => !app.$("#send-button").disabled, "the first turn to settle");
    assert.equal(input.value, "", "input is emptied on successful turn");

    input.value = "prompt two";
    form.dispatchEvent(new app.window.Event("submit", { cancelable: true }));
    await app.until(() => !app.$("#send-button").disabled, "the second turn to settle");
    assert.equal(input.value, "", "input is emptied on successful turn");

    // First ArrowUp recalls latest history item
    input.dispatchEvent(new app.window.KeyboardEvent("keydown", { key: "ArrowUp", bubbles: true }));
    assert.equal(input.value, "prompt two", "first ArrowUp recalls the latest prompt");

    // Consecutive ArrowUp navigates further back
    input.dispatchEvent(new app.window.KeyboardEvent("keydown", { key: "ArrowUp", bubbles: true }));
    assert.equal(input.value, "prompt one", "consecutive ArrowUp navigates further back");

    // ArrowDown navigates forward
    input.dispatchEvent(new app.window.KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
    assert.equal(input.value, "prompt two", "ArrowDown navigates forward");

    input.dispatchEvent(new app.window.KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
    assert.equal(input.value, "", "final ArrowDown restores draft");

    // Failed submission restores prompt draft
    shouldFail = true;
    input.value = "important unsent draft";
    form.dispatchEvent(new app.window.Event("submit", { cancelable: true }));
    await app.until(() => text(app, "#error-panel").includes("IPC transport timeout"), "turn failure");
    assert.equal(input.value, "important unsent draft", "failed turn restores the unsent draft");
  } finally {
    app.close();
  }
});

test("Your models must save a changed setting, bring back the model's value, and mark a restart only when one is needed", async () => {
  const model = {
    model_id: "org/Small-GGUF:Q4_K_M", title: "Small", repository: "org/Small-GGUF", quantization: "Q4_K_M",
    shown_path: "C:\\hub\\Small-Q4_K_M.gguf", path: "C:\\hub\\Small-Q4_K_M.gguf",
    size_bytes: 5e9, store: "huggingface", npu_download: false, fit: "gpu", base_models: [], context_sizes: [4096, 8192],
    settings: { temperature: 0.7, top_k: 20 }, setting_sources: { temperature: "file", top_k: "template" }, overrides: {},
  };
  const other = { ...model, model_id: "org/Big-GGUF:Q8_0", title: "Big" };
  const saved = [];
  const listing = () => ({
    models: [model, other], selected_model_id: model.model_id, loaded_model_id: model.model_id,
    loaded_context: 8192, loaded_accelerator: "cuda", note: null, os_name: "windows",
  });
  const app = await started({ responses: {
    get_local_models: listing,
    save_local_model_settings: (args) => {
      if (args.settings.top_k > 500) throw JSON.stringify({ status: 400, body: { detail: { message: "top_k must be between 0 and 500" } } });
      saved.push(args.settings);
      model.overrides = args.settings;
      model.settings = { temperature: 0.7, top_k: 20, ...args.settings };
      model.setting_sources = { temperature: "file", top_k: "template", ...Object.fromEntries(Object.keys(args.settings).map((key) => [key, "you"])) };
      return { restart_required: "context_size" in args.settings };
    },
    choose_local_model: { restart_required: true },
    open_model_folder: () => { throw new Error("no file manager"); },
  } });
  try {
    app.$("#advanced-controls-trigger").click();
    const setting = (key) => app.$(`[data-focus-key="model:setting:${key}"]`);
    await app.until(() => setting("top_k"), "the model settings");
    const change = (key, value) => {
      setting(key).value = value;
      setting(key).dispatchEvent(new app.window.Event("change"));
    };
    const source = (key) => setting(key).closest("label").lastElementChild.textContent;
    const path = app.$('[data-focus-key="model:path"]');
    assert.equal(path.textContent, "C:\\hub\\Small-Q4_K_M.gguf");
    assert.match(path.title, /^Open in Explorer/);
    path.click();
    await app.until(() => app.$(".model-library").textContent.includes("The folder could not be opened: no file manager"), "the failure");
    assert.deepEqual(app.calls.at(-1), { command: "open_model_folder", args: { modelId: model.model_id } });
    assert.equal(source("top_k"), "Usual for this model family");
    change("top_k", "900");
    await app.until(() => app.$(".model-library").textContent.includes("Not saved: Top-k must be between 0 and 500"), "the refusal");
    change("top_p", "0.9");
    await app.until(() => source("top_p") === "Your setting", "a later change despite the refused one");
    change("top_p", "");
    await app.until(() => source("top_p") !== "Your setting", "the cleared setting");
    change("top_k", "5");
    await app.until(() => source("top_k") === "Your setting", "the saved setting");
    change("context_size", "4096");
    await app.until(() => app.$(".advanced-restart") && !app.$(".advanced-restart").hidden, "the restart notice");
    app.$('[data-focus-key="model:reset"]').click();
    await app.until(() => source("top_k") === "Usual for this model family", "the model's own value");
    assert.equal(setting("top_k").value, "20");
    assert.deepEqual(saved, [{ top_p: 0.9 }, {}, { top_k: 5 }, { top_k: 5, context_size: 4096 }, {}]);

    assert.equal(app.$('[data-focus-key="model:use"]').disabled, true, "the model in use needs no choosing");
    app.$(`[data-focus-key="model:row:${other.model_id}"]`).click();
    app.$('[data-focus-key="model:use"]').click();
    await app.until(() => app.calls.some((call) => call.command === "choose_local_model"), "the choice");
    assert.deepEqual(app.calls.find((call) => call.command === "choose_local_model").args, { modelId: other.model_id });
  } finally {
    app.close();
  }
});

test("a drafter must show its memory, download, and be used once the operator picks it", async () => {
  const model = {
    model_id: "org/Small-GGUF:Q4_K_M", title: "Small", repository: "org/Small-GGUF", quantization: "Q4_K_M",
    size_bytes: 4e8, store: "huggingface", npu_download: false, fit: "gpu", base_models: [],
    settings: {}, setting_sources: {}, overrides: { top_k: 5 },
  };
  const gibibyte = 1024 ** 3;
  const memory = (gpu, fits = true) => ({ gpu_bytes: gpu * gibibyte, gpu_total_bytes: 12 * gibibyte, ram_bytes: gibibyte / 2, context: 32768, fits });
  const drafter = (id, extra) => ({ drafter_id: id, repository: id.split("/").slice(0, 2).join("/"), method: "DFlash2", source: "reviewed", target: "", size_bytes: 7e8, installed: false, recommended: false, active: false, ...extra });
  let installed = false;
  let chosen = null;
  const app = await started({ responses: {
    get_local_models: () => ({ models: [{ ...model, overrides: { ...model.overrides, ...(chosen && { drafter: chosen }) } }], selected_model_id: model.model_id, loaded_model_id: model.model_id, note: null }),
    get_model_drafters: () => ({
      note: null,
      restart_required: installed && chosen !== "none",
      choices: [
        { ...drafter("none"), repository: "", method: "", source: "", size_bytes: 0, installed: true, active: !installed || chosen === "none", memory: memory(7.8) },
        drafter("a/D/d-dflash2.gguf", { recommended: true, installed, active: installed && chosen !== "none", memory: memory(9.4) }),
        drafter("c/M/m-dflash2.gguf", { source: "declared", installed: true, store: "geniex", memory: memory(9.4) }),
        drafter("b/Big/big-dflash2.gguf", { source: "declared", memory: memory(10.5, false) }),
      ],
    }),
    start_drafter_download: () => {
      installed = true;
      return { download: { repository: "a/D", quantization: "drafter", state: "running", total_bytes: 7e8, downloaded_bytes: 0, error: null } };
    },
    get_model_download: () => ({ download: installed ? { repository: "a/D", quantization: "drafter", state: "completed", total_bytes: 7e8, downloaded_bytes: 7e8, error: null } : null }),
    save_local_model_settings: ({ settings }) => {
      chosen = settings.drafter;
      return { restart_required: true };
    },
  } });
  try {
    app.$("#advanced-controls-trigger").click();
    await app.until(() => app.$(".model-drafters li"), "the drafter choices");
    assert.match(app.$(".model-drafters").textContent, /9\.4 of 12\.0 GB GPU0\.5 GB RAM/);
    assert.match(app.$(".model-drafters").textContent, /Already on this computer, in GenieX/);
    assert.equal(app.$('[data-focus-key="model:drafter-delete:c/M/m-dflash2.gguf"]'), null, "another app's file is not JARVIS's to delete");
    assert.match(app.$(".model-drafters").textContent, /Too big for the GPU, so it is not used/);
    assert.match(app.$(".model-library").textContent, /About 7\.8 of 12\.0 GB GPU memory/);
    app.$('[data-focus-key="model:drafter-download:a/D/d-dflash2.gguf"]').click();
    await app.until(() => app.$(".model-library").textContent.includes("About 9.4 of 12.0 GB GPU memory"), "the new estimate");
    await app.until(() => app.$(".advanced-restart") && !app.$(".advanced-restart").hidden, "the restart notice");
    app.$('[data-focus-key="model:drafter-use:none"]').click();
    await app.until(() => app.$(".model-library").textContent.includes("About 7.8 of 12.0 GB GPU memory"), "the estimate without a drafter");
    await app.until(() => app.document.activeElement?.dataset.focusKey === "model:drafter-use:none", "focus on the new choice");
    assert.deepEqual(app.calls.find((call) => call.command === "save_local_model_settings").args.settings, { top_k: 5, drafter: "none" });
  } finally {
    app.close();
  }
});

test("an MoE model must display split status, controls, and expert-cache drafter memory", async () => {
  const model = {
    model_id: "unsloth/MoE-35B-A3B-GGUF:UD-Q4_K_S", title: "MoE-35B-A3B", repository: "unsloth/MoE-35B-A3B-GGUF",
    quantization: "UD-Q4_K_S", size_bytes: 20.9e9, store: "huggingface", npu_download: false, fit: "moe_split",
    architecture: "qwen35moe", size_label: "35B-A3B", expert_count: 256, base_models: [],
    context_sizes: [32768, 131072], settings: {}, setting_sources: {}, overrides: {},
  };
  const gib = 1024 ** 3;
  const saved = [];
  const app = await started({ responses: {
    get_local_models: () => ({
      models: [model], selected_model_id: model.model_id, loaded_model_id: model.model_id,
      loaded_context: 131072, loaded_accelerator: "gpu.cuda", loaded_with_drafter: true,
      loaded_drafter_id: "org/D/m-dflash2.gguf", loaded_moe_split: true, loaded_moe_cache_mib: 2560, note: null,
    }),
    get_model_drafters: () => ({
      note: null, restart_required: false,
      choices: [{
        drafter_id: "org/D/m-dflash2.gguf", repository: "org/D", method: "DFlash2", source: "declared",
        target: "", size_bytes: 3.1e8, installed: true, store: "huggingface", recommended: false, active: true,
        memory: { gpu_bytes: 7.6 * gib, gpu_total_bytes: 12 * gib, ram_bytes: 17.7 * gib, context: 131072, fits: true, moe_split: true, moe_cache_mib: 2560 },
      }],
    }),
    save_local_model_settings: ({ settings }) => {
      saved.push(settings);
      model.overrides = settings;
      return { restart_required: true };
    },
  } });
  try {
    app.$("#advanced-controls-trigger").click();
    await app.until(() => app.$('[data-focus-key="model:setting:moe_mode"]'), "the MoE split selector");
    assert.match(app.$(`[data-focus-key="model:row:${model.model_id}"]`).textContent, /MoE, UD-Q4_K_S, 20\.9 GB, Experts in RAM \+ GPU cache/);
    assert.match(app.$(".model-library").textContent, /experts in RAM \(2\.5 GB GPU cache\), with drafter m-dflash2\.gguf/);
    assert.match(app.$(".model-library").textContent, /incl\. 2\.5 GB expert cache/);
    assert.match(app.$(".model-drafters").textContent, /Experts in RAM \(17\.7 GB\), 2\.5 GB GPU cache, 131,072-token context/);
    const moeMode = app.$('[data-focus-key="model:setting:moe_mode"]');
    moeMode.value = "cpu_experts";
    moeMode.dispatchEvent(new app.window.Event("change"));
    await app.until(() => saved.length === 1, "the saved MoE mode");
    assert.deepEqual(saved[0], { moe_mode: "cpu_experts" });
  } finally {
    app.close();
  }
});

test("Explore must search, download the chosen version, and show the model once it is on this computer", async () => {
  const hubModel = { repository: "org/Small-GGUF", downloads: 1200, likes: 3, updated_at: null, gated: false, architecture: "qwen3", parameters: 6e8, context_length: 4096 };
  const installed = {
    model_id: "org/Small-GGUF:Q4_K_M", title: "Small", repository: "org/Small-GGUF", quantization: "Q4_K_M",
    size_bytes: 4e8, store: "huggingface", npu_download: false, fit: "gpu", base_models: [],
    settings: {}, setting_sources: {}, overrides: {},
  };
  let models = [];
  let download = null;
  const listing = () => ({ models, selected_model_id: "", loaded_model_id: null, note: null });
  const app = await started({ responses: {
    get_local_models: listing,
    search_model_hub: { models: [hubModel] },
    get_hub_repository: () => ({
      model: hubModel, license: "apache-2.0", base_models: [], size_label: "0.6B", expert_count: null,
      versions: [{ quantization: "Q4_K_M", size_bytes: 4e8, fit: "gpu", recommended: true, installed_model_id: models.length ? installed.model_id : null }],
    }),
    start_model_download: (args) => {
      download = { ...args, state: "running", total_bytes: 4e8, downloaded_bytes: 0, error: null };
      return { download };
    },
    get_model_download: () => {
      if (download) {
        models = [installed];
        download = { ...download, state: "completed", downloaded_bytes: 4e8 };
      }
      return { download };
    },
    delete_local_model: () => {
      models = [];
      return listing();
    },
  } });
  try {
    app.$("#advanced-controls-trigger").click();
    await app.until(() => app.$('[data-focus-key="models:view:explore"]'), "the Explore tab");
    assert.equal(app.calls.some((call) => call.command === "search_model_hub"), false, "Hugging Face is contacted only from Explore");
    app.$('[data-focus-key="models:view:explore"]').click();
    await app.until(() => app.$('[data-focus-key="model:download:Q4_K_M"]'), "the versions");
    app.$('[data-focus-key="model:download:Q4_K_M"]').click();
    await app.until(() => app.$(".model-download").textContent.includes("Downloading Small-GGUF Q4_K_M"), "the progress");
    assert.equal(app.$('[data-focus-key="model:download:Q4_K_M"]').disabled, true, "one download runs at a time");
    await app.until(() => app.$(`[data-focus-key="model:row:${installed.model_id}"]`), "the new model in Your models");
    await app.until(() => app.$(".model-versions")?.textContent.includes("On this computer"), "the installed version");

    app.$('[data-focus-key="model:delete"]').click();
    await app.until(() => app.$('[data-focus-key="confirm:action"]'), "the confirmation");
    assert.equal(app.calls.some((call) => call.command === "delete_local_model"), false, "nothing is deleted before the answer");
    app.$('[data-focus-key="confirm:action"]').click();
    await app.until(() => !app.$(`[data-focus-key="model:row:${installed.model_id}"]`), "the model to leave the list");
    await app.until(() => app.$('[data-focus-key="model:download:Q4_K_M"]'), "the version to be offered again");
  } finally {
    app.close();
  }
});

test("Explore must filter by family and queue a chosen drafter download after the model", async () => {
  const hubModel = { repository: "unsloth/Qwen3.6-35B-A3B-GGUF", downloads: 5000, likes: 40, updated_at: null, gated: false, architecture: "qwen35moe", parameters: 35e9, context_length: 262144, is_moe: true };
  const drafterId = "org/Qwen3.6-35B-A3B-DFlash2-GGUF/dflash2-Q4_K_M.gguf";
  const queries = [];
  const startedDownloads = [];
  let stage = "idle";
  const app = await started({ responses: {
    get_local_models: () => ({ models: [], selected_model_id: "", loaded_model_id: null, note: null }),
    search_model_hub: (args) => {
      queries.push(args.query);
      return { models: [hubModel] };
    },
    get_hub_repository: () => ({
      model: hubModel, license: "apache-2.0", base_models: [], size_label: "35B-A3B", expert_count: 256,
      versions: [{ quantization: "UD-Q4_K_S", size_bytes: 20.9e9, fit: "moe_split", recommended: true, installed_model_id: null }],
      drafters: [{ drafter_id: drafterId, repository: "org/Qwen3.6-35B-A3B-DFlash2-GGUF", method: "DFlash2", source: "reviewed", target: "", size_bytes: 3.1e8, installed: false, store: "", recommended: true }],
    }),
    start_model_download: (args) => {
      startedDownloads.push(["model", args]);
      stage = "model_done";
      return { download: { repository: args.repository, quantization: args.quantization, state: "running", total_bytes: 20.9e9, downloaded_bytes: 0, error: null } };
    },
    start_drafter_download: (args) => {
      startedDownloads.push(["drafter", args]);
      stage = "drafter_done";
      return { download: { repository: "org/Qwen3.6-35B-A3B-DFlash2-GGUF", quantization: "drafter", state: "running", total_bytes: 3.1e8, downloaded_bytes: 0, error: null } };
    },
    get_model_download: () => {
      if (stage === "model_done") return { download: { repository: hubModel.repository, quantization: "UD-Q4_K_S", state: "completed", total_bytes: 20.9e9, downloaded_bytes: 20.9e9, error: null } };
      if (stage === "drafter_done") return { download: { repository: "org/Qwen3.6-35B-A3B-DFlash2-GGUF", quantization: "drafter", state: "completed", total_bytes: 3.1e8, downloaded_bytes: 3.1e8, error: null } };
      return { download: null };
    },
  } });
  try {
    app.$("#advanced-controls-trigger").click();
    await app.until(() => app.$('[data-focus-key="models:view:explore"]'), "the Explore tab");
    app.$('[data-focus-key="models:view:explore"]').click();
    await app.until(() => app.$('[data-focus-key="model:family:qwen"]'), "the family selector");
    app.$('[data-focus-key="model:family:qwen"]').click();
    await app.until(() => queries.includes("qwen"), "the Qwen family query");
    await app.until(() => app.$(`[data-focus-key="model:explore-drafter:${drafterId}"]`), "the compatible drafter");
    assert.match(app.$(".model-explorer").textContent, /1 Qwen model found\./);
    assert.match(app.$(`[data-focus-key="model:hub:${hubModel.repository}"]`).textContent, /MoE/);
    assert.match(app.$(".model-versions").textContent, /Experts in RAM \+ GPU cache/);
    app.$(`[data-focus-key="model:explore-drafter:${drafterId}"]`).click();
    await app.until(() => app.$('[data-focus-key="model:download:UD-Q4_K_S"]')?.textContent === "Download + drafter", "the paired download button");
    app.$('[data-focus-key="model:download:UD-Q4_K_S"]').click();
    await app.until(() => startedDownloads.length === 2, "the queued drafter download");
    assert.deepEqual(startedDownloads[0], ["model", { repository: hubModel.repository, quantization: "UD-Q4_K_S" }]);
    assert.deepEqual(startedDownloads[1], ["drafter", { drafterId }]);
  } finally {
    app.close();
  }
});

test("saved conversations must be continued, started and deleted from the list, and the log must follow", async () => {
  const titles = { "session-1": "Solar panels", "session-0": "Trip plans" };
  const turns = { "session-1": "They reach about 24 percent.", "session-0": "Take the early train." };
  let active = "session-1";
  const saved = ["session-1", "session-0"];
  const status = () => ({ session_id: active, state: "IDLE", turn_count: turns[active] ? 1 : 0, active: true });
  const app = await started({
    responses: {
      get_session_status: status,
      get_desktop_status: () => ({ session: status(), resident_voice: desktopResponses().get_resident_voice_status, wake: desktopResponses().get_wake_status }),
      get_session_turns: ({ after }) => ({
        session_id: active,
        turns: after || !turns[active] ? [] : [{ turn_id: `turn-${active}`, transcript: titles[active], response_text: turns[active] }],
      }),
      list_conversations: () => ({
        active_session_id: active,
        conversations: saved.map((id) => ({ session_id: id, title: titles[id], updated_at: "2026-01-01T00:00:00Z", turn_count: 1 })),
      }),
      open_conversation: ({ sessionId }) => { active = sessionId; return status(); },
      new_conversation: () => { active = "session-2"; return { session_id: active }; },
      delete_conversation: ({ sessionId }) => { saved.splice(saved.indexOf(sessionId), 1); return status(); },
    },
  });
  const log = () => text(app, "#conversation-log");
  const rows = () => [...app.document.querySelectorAll(".conversation-open")];
  try {
    await app.until(() => rows().length === 2 && log().includes(turns["session-1"]), "the current conversation and the list");
    assert.equal(rows()[0].getAttribute("aria-current"), "true");

    rows()[1].click();
    await app.until(() => log().includes(turns["session-0"]), "the reopened conversation");
    assert.ok(!log().includes(turns["session-1"]), "the previous conversation must leave the log");

    app.$("#new-conversation").click();
    await app.until(() => !log().includes(turns["session-0"]), "an empty log for a new conversation");
    assert.equal(text(app, "#session-id"), "session-2");

    app.$(".conversation-list li:last-child button:last-child").click();
    await app.until(() => app.$("dialog[open]"), "the delete confirmation");
    assert.ok(!app.commands().includes("delete_conversation"), "nothing is deleted before it is confirmed");
    [...app.$("dialog[open]").querySelectorAll("button")].find((node) => node.textContent === "Delete").click();
    await app.until(() => rows().length === 1, "the deleted conversation to leave the list");
  } finally {
    app.close();
  }
});

test("Your Jarvis must show the profile, save an edit to its memory, and keep the edit when the save is refused", async () => {
  const profile = { profile_id: "default", display_name: "Jarvis", memory: "- Keeps bees.\n", memory_limit: 4000 };
  let refuse = true;
  const app = await started({ responses: {
    get_profile: profile,
    save_profile_memory: ({ memory }) => {
      if (refuse) throw JSON.stringify({ status: 409, body: { detail: { message: "The notes changed while you were editing." } } });
      return { ...profile, memory };
    },
  } });
  try {
    app.$("#advanced-controls-trigger").click();
    app.document.querySelector('#advanced-panel-rail button[data-category="profile"]').click();
    const editor = () => app.$('[data-focus-key="profile:memory"]');
    const save = () => app.$('[data-focus-key="profile:save"]');
    await app.until(() => editor(), "the memory editor");
    assert.ok(text(app, "#profile-panel").includes("Jarvis"));
    assert.equal(save().disabled, true, "nothing to save yet");
    editor().value = "- Keeps two cats.\n";
    editor().dispatchEvent(new app.window.Event("input"));
    save().click();
    await app.until(() => text(app, "#profile-panel").includes("changed while you were editing"), "the refusal");
    assert.equal(editor().value, "- Keeps two cats.\n", "a refused edit must not be lost");
    assert.deepEqual(app.calls.at(-1).args, { memory: "- Keeps two cats.\n", previous: "- Keeps bees.\n" });
    refuse = false;
    save().click();
    await app.until(() => text(app, "#profile-panel").includes("Saved."), "the save");
  } finally {
    app.close();
  }
});

test("model selector, context usage, reasoning toggle, and Markdown replies must reflect backend state", async () => {
  let selected = "m1";
  let loaded = "m1";
  const app = await started({
    responses: {
      get_local_models: () => ({
        models: [
          { model_id: "m1", title: "Granite", quantization: "Q4_K_M" },
          { model_id: "m2", title: "Qwen", quantization: "Q6_K" },
        ],
        selected_model_id: selected,
        loaded_model_id: loaded,
        loaded_context: 49152,
      }),
      choose_local_model: ({ modelId }) => {
        selected = modelId;
        return { restart_required: selected !== loaded };
      },
      start_backend: () => {
        loaded = selected;
        return { session_id: "session-1", turn_count: 0, diagnostics: {} };
      },
      submit_text: {
        turn_id: "t-md",
        session_id: "session-1",
        final_state: "IDLE",
        reasoning: "Step-by-step thought",
        context_usage: { prompt_tokens: 1000, completion_tokens: 200, total_tokens: 1200, context_window: 49152 },
        response_text: "1. **First**\n\n1. **Second**\n\n| Col | Val |\n| :--- | ---: |\n| **Key** | a\\|b |\n\n> Quoted *note*",
      },
    },
  });
  try {
    await app.until(() => !app.$("#conversation-model-select").disabled, "model selector loaded");
    assert.equal(app.$("#conversation-model-select").value, "m1");
    assert.equal(text(app, "#context-usage"), "0 / 49K");
    assert.equal(app.$("#conversation-model-restart").hidden, true);

    app.$("#text-input").value = "check";
    app.$("#text-form").dispatchEvent(new app.window.Event("submit", { cancelable: true }));
    await app.until(() => text(app, "#context-usage") === "1.2K / 49K (2%)", "context meter updated");

    const reply = app.$("#conversation-log .message.assistant");
    const reasoning = reply.querySelector("details.turn-reasoning");
    assert.equal(reasoning.open, false);
    assert.equal(reasoning.querySelector("pre").textContent, "Step-by-step thought");
    assert.equal(reply.querySelector("ol").children.length, 2, "loose ordered lists must stay one <ol>");
    assert.equal(reply.querySelector("table tbody td:nth-child(2)").textContent, "a|b");
    assert.equal(reply.querySelector("blockquote em").textContent, "note");

    app.$("#conversation-model-select").value = "m2";
    app.$("#conversation-model-select").dispatchEvent(new app.window.Event("change"));
    await app.until(() => !app.$("#conversation-model-restart").hidden, "restart button shown");
    app.$("#conversation-model-restart").click();
    await app.until(() => loaded === "m2" && app.$("#conversation-model-restart").hidden && text(app, "#startup-state") === "Ready", "smooth restart");
    assert.ok(app.$("#error-panel").classList.contains("hidden"), "restart must not flash poll errors");
  } finally {
    app.close();
  }
});
