import { confirmDestructive } from "./ui/confirm.js";
import { appendText, button, buttonRow, details, facts, field, listRow, option, statusBadge } from "./ui/dom.js";
import { errorMessage, formatTime, humanize, isConflict, statusText } from "./ui/format.js";
import { createPanelLifecycle, disclosure, messageRegion, renderPanelHeader, section, sectionState, splitView } from "./ui/panel.js";
import { TEXT } from "./ui/vocabulary.js";

const MEMORY_KINDS = [
  "unclassified",
  "user_preference",
  "personal_fact",
  "project_fact",
  "decision",
  "commitment",
  "relationship",
  "summary",
];

const MEMORY_STATES = [
  "pending_review",
  "active",
  "disputed",
  "superseded",
  "expired",
  "forgotten",
];


export function formatCurationResult(result) {
  if (!result) return "";
  return [
    humanize(result.reason_code),
    `proposed ${result.candidates_proposed}`,
    `pending review ${result.pending_review_created}`,
    `active ${result.active_records_created}`,
    `rejected ${result.candidates_rejected}`,
    `duplicates ${result.duplicate_noops}`,
    `reinforced ${result.records_reinforced}`,
    `superseded/disputed ${result.records_superseded_or_disputed}`,
    `failures ${result.failure_count}`,
  ].join(" · ");
}

function copyState(state) {
  return {
    ...state,
    filters: { ...state.filters },
    layers: state.layers ? { ...state.layers, layers: [...(state.layers.layers || [])] } : null,
    retentionPolicy: state.retentionPolicy ? { ...state.retentionPolicy } : null,
    list: state.list ? { ...state.list, records: [...(state.list.records || [])] } : null,
  };
}

export function createMemoryPanelController(handlers, render = () => undefined) {
  const state = {
    filters: { lifecycleState: null, kind: null, query: null, offset: 0, limit: 20 },
    policy: null,
    layers: null,
    retentionPolicy: null,
    curation: null,
    list: null,
    detail: null,
    correction: null,
    listLoading: false,
    detailLoading: false,
    mutationPending: false,
    policyPending: false,
    listError: "",
    detailError: "",
    policyError: "",
    contractError: "",
    curationError: "",
    conflict: "",
    notice: "",
  };
  let listSequence = 0;
  let detailSequence = 0;

  function emit() {
    render(copyState(state));
  }

  async function refreshPolicy() {
    try {
      state.policy = await handlers.getMemoryPolicy();
      state.policyError = "";
    } catch (error) {
      state.policyError = errorMessage(error, "Memory policy is unavailable.");
    }
    emit();
    return state.policy;
  }

  async function refreshCuration() {
    try {
      state.curation = await handlers.getMemoryCurationStatus();
      state.curationError = "";
    } catch (error) {
      state.curationError = errorMessage(error, "Memory curation status is unavailable.");
    }
    emit();
    return state.curation;
  }

  async function refreshContracts() {
    if (!handlers.getMemoryLayers || !handlers.getArtifactRetentionPolicy) return null;
    try {
      const [layers, retentionPolicy] = await Promise.all([
        handlers.getMemoryLayers(),
        handlers.getArtifactRetentionPolicy(),
      ]);
      state.layers = layers;
      state.retentionPolicy = retentionPolicy;
      state.contractError = "";
    } catch (error) {
      state.contractError = errorMessage(error, "Memory contracts are unavailable.");
    }
    emit();
    return { layers: state.layers, retentionPolicy: state.retentionPolicy };
  }

  async function refreshList(filters = {}) {
    const request = ++listSequence;
    state.filters = { ...state.filters, ...filters };
    state.listLoading = true;
    state.listError = "";
    emit();
    try {
      const payload = await handlers.listMemories(state.filters);
      if (request !== listSequence) return null;
      state.list = payload;
      state.listError = "";
      return payload;
    } catch (error) {
      if (request !== listSequence) return null;
      state.listError = errorMessage(error, "Memory records are unavailable.");
      return null;
    } finally {
      if (request === listSequence) {
        state.listLoading = false;
        emit();
      }
    }
  }

  async function selectMemory(factId) {
    const request = ++detailSequence;
    state.detailLoading = true;
    state.detailError = "";
    emit();
    try {
      const payload = await handlers.getMemoryDetail(factId);
      if (request !== detailSequence) return null;
      state.detail = payload;
      state.detailError = "";
      return payload;
    } catch (error) {
      if (request !== detailSequence) return null;
      state.detailError = errorMessage(error, "Memory detail is unavailable.");
      return null;
    } finally {
      if (request === detailSequence) {
        state.detailLoading = false;
        emit();
      }
    }
  }

  async function updatePolicy(enabled) {
    if (state.policyPending || !state.policy) return null;
    state.policyPending = true;
    state.policyError = "";
    state.conflict = "";
    state.notice = "";
    emit();
    try {
      state.policy = await handlers.updateMemoryPolicy(enabled, state.policy.revision);
      state.notice = `Learning from conversations is ${state.policy.automatic_curation_enabled ? "on" : "off"}.`;
      await refreshCuration();
      return state.policy;
    } catch (error) {
      if (isConflict(error)) {
        state.conflict = "The memory policy changed elsewhere. Current backend policy was reloaded.";
        await refreshPolicy();
        await refreshCuration();
      } else {
        state.policyError = errorMessage(error, "Memory policy could not be updated.");
      }
      return null;
    } finally {
      state.policyPending = false;
      emit();
    }
  }

  async function reloadAfterMutation(factId) {
    await Promise.all([selectMemory(factId), refreshList()]);
  }

  async function mutate(action, payload = {}) {
    const current = state.detail?.record;
    if (state.mutationPending || !current) return null;
    const operation = handlers[`${action}Memory`];
    if (!operation) return null;
    state.mutationPending = true;
    state.detailError = "";
    state.conflict = "";
    state.notice = "";
    emit();
    try {
      let result;
      if (action === "correct") {
        result = await operation(
          current.fact_id,
          current.revision,
          payload.replacementText,
          payload.replacementValue || null,
          payload.reason || null,
        );
        state.correction = result;
        state.notice = "Correction saved.";
        await reloadAfterMutation(result.replacement.fact_id);
      } else {
        result = await operation(current.fact_id, current.revision, payload.reason || null);
        state.notice =
          action === "forget"
            ? "Memory forgotten."
            : action === "confirm"
              ? "Memory confirmed."
              : "Memory disputed.";
        await reloadAfterMutation(current.fact_id);
      }
      return result;
    } catch (error) {
      if (isConflict(error)) {
        state.conflict = "This memory changed elsewhere. Current backend detail was reloaded; your attempted change was not applied.";
        await reloadAfterMutation(current.fact_id);
      } else {
        state.detailError = errorMessage(error, `Memory ${action} failed. The displayed record was retained.`);
      }
      return null;
    } finally {
      state.mutationPending = false;
      emit();
    }
  }

  async function forget(confirmForget) {
    const current = state.detail?.record;
    if (!current) return null;
    const confirmed = await confirmForget(
      "Forget this memory? JARVIS stops using it. The conversations it came from are not erased.",
    );
    if (!confirmed) return null;
    return mutate("forget");
  }

  async function load() {
    state.conflict = "";
    state.notice = "";
    await Promise.all([refreshPolicy(), refreshContracts(), refreshCuration(), refreshList()]);
  }

  function cancelPendingReads() {
    listSequence += 1;
    detailSequence += 1;
    state.listLoading = false;
    state.detailLoading = false;
  }

  emit();
  return {
    load,
    refreshPolicy,
    refreshContracts,
    refreshCuration,
    refreshList,
    selectMemory,
    updatePolicy,
    confirm: (reason = null) => mutate("confirm", { reason }),
    correct: (payload) => mutate("correct", payload),
    dispute: (reason = null) => mutate("dispute", { reason }),
    forget,
    cancelPendingReads,
    snapshot: () => copyState(state),
  };
}

export function memoryActionsEnabled(record, mutationPending) {
  return Boolean(record) && !mutationPending;
}

export function curationActivityState(status) {
  if (!status.service_available || !status.processor_available || status.retry_blocked) return "blocked";
  if (status.degraded) return "degraded";
  if (status.drain_active || status.current_job_id || Number(status.processing_count) > 0) return "running";
  return "idle";
}

const CURATION_TEXT = { blocked: "Unavailable", degraded: "Degraded", running: "Processing", idle: "Idle" };
const LIFECYCLE_TEXT = { pending_review: "Needs your review", active: "In use" };

function renderAutomaticMemory(state) {
  const node = document.createElement("div");
  node.className = "memory-automatic";
  if (state.policy) {
    const label = document.createElement("label");
    label.className = "panel-choice";
    const toggle = document.createElement("input");
    toggle.type = "checkbox";
    toggle.checked = Boolean(state.policy.automatic_curation_enabled);
    toggle.disabled = state.policyPending;
    toggle.dataset.focusKey = "memory:policy";
    toggle.addEventListener("change", () => state.actions.updatePolicy(toggle.checked));
    label.append(toggle, document.createTextNode("Learn from conversations"));
    node.appendChild(label);
    appendText(node, "JARVIS saves things worth remembering as you talk. You can correct or forget any of them.", "p", "panel-help");
  } else if (!state.policyError) {
    appendText(node, TEXT.loading("memory settings"), "p", "panel-help");
  }
  return node;
}

// The curation queue and layer contracts explain how memory behaves; they are not needed to use it.
function renderInternals(state) {
  const node = disclosure("How memory is working", "memory:internals", "panel-internals");
  const columns = document.createElement("div");
  columns.className = "panel-columns";
  columns.append(renderCuration(state), renderContracts(state));
  node.appendChild(columns);
  return node;
}

function renderCuration(state) {
  const node = section("Learning");
  const status = state.curation;
  if (!status) {
    if (!state.curationError) appendText(node, TEXT.loading("status"), "p", "panel-help");
    return node;
  }
  const statusName = curationActivityState(status);
  node.appendChild(statusBadge(CURATION_TEXT[statusName], statusName));
  node.appendChild(facts([
    ["Updated", formatTime(status.last_updated_at)],
    ["Waiting", status.pending_count],
    ["In progress", status.processing_count],
    ["Failed", status.failed_count],
    ["Last result", humanize(status.degraded_reason || status.last_result_reason)],
  ]));
  const jobs = details([["Current job", status.current_job_id]], null, `Recent jobs (${status.jobs_returned || 0})`);
  for (const job of status.recent_jobs || []) {
    const jobResult = formatCurationResult(job.result);
    appendText(jobs, `${statusText(job.status)}: ${jobResult || humanize(job.last_reason || job.blocked_reason || "no reason")}. Queued ${formatTime(job.enqueued_at)}, finished ${formatTime(job.completed_at)}.`, "p", "panel-help");
  }
  node.appendChild(jobs);
  return node;
}

function renderContracts(state) {
  const node = section("Storage");
  if (sectionState(node, { error: state.contractError })) return node;
  const layerRows = state.layers?.layers || [];
  if (!layerRows.length && !state.retentionPolicy) {
    appendText(node, TEXT.loading("storage rules"), "p", "panel-help");
    return node;
  }
  const count = (value) => layerRows.filter((item) => item.implementation_state === value).length;
  if (state.retentionPolicy?.source_artifact_erasure_scope) {
    appendText(node, state.retentionPolicy.source_artifact_erasure_scope, "p", "panel-help");
  }
  node.appendChild(facts([
    ["Implemented layers", count("implemented")],
    ["Defined next", count("defined_next")],
    ["Decisions required", count("decision_required")],
    ["Artifact owner", humanize(state.retentionPolicy?.source_artifact_owner)],
    ["Physical erasure", state.retentionPolicy?.physical_erasure_available],
  ]));
  return node;
}

function renderFilters(state) {
  const form = document.createElement("form");
  form.className = "memory-filters";
  const search = document.createElement("input");
  search.type = "search";
  search.maxLength = 240;
  search.placeholder = "Search memories";
  search.setAttribute("aria-label", "Search memories");
  search.value = state.filters.query || "";
  search.dataset.draftKey = "memory:search";

  const kind = document.createElement("select");
  kind.setAttribute("aria-label", "Kind of memory");
  kind.dataset.focusKey = "memory:kind";
  kind.appendChild(option("", "Every kind"));
  for (const value of MEMORY_KINDS) kind.appendChild(option(value, humanize(value)));
  kind.value = state.filters.kind || "";

  const lifecycle = document.createElement("select");
  lifecycle.setAttribute("aria-label", "State of the memory");
  lifecycle.dataset.focusKey = "memory:lifecycle";
  lifecycle.appendChild(option("", "In use or needs review"));
  for (const value of MEMORY_STATES) lifecycle.appendChild(option(value, humanize(value, LIFECYCLE_TEXT)));
  lifecycle.value = state.filters.lifecycleState || "";

  const apply = () => state.actions.refreshList({
    query: search.value.trim() || null,
    kind: kind.value || null,
    lifecycleState: lifecycle.value || null,
    offset: 0,
  });
  kind.addEventListener("change", apply);
  lifecycle.addEventListener("change", apply);
  const submit = button("Search", { type: "submit", disabled: state.listLoading, focusKey: "memory:apply" });
  submit.className = "btn-secondary";
  form.append(search, submit, lifecycle, kind);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    apply();
  });
  return form;
}

function renderList(state) {
  if (state.listError) return [appendText(document.createElement("div"), state.listError, "p", "panel-error")];
  if (!state.list) return [appendText(document.createElement("div"), TEXT.loading("memories"), "p", "panel-help")];
  const records = [...(state.list.records || [])].sort((a, b) => (
    Number(b.lifecycle_state === "pending_review") - Number(a.lifecycle_state === "pending_review")
      || String(b.updated_at || "").localeCompare(String(a.updated_at || ""))
  ));
  const list = document.createElement("div");
  list.className = "panel-list";
  const { query, kind, lifecycleState } = state.filters;
  if (!records.length) {
    appendText(
      list,
      query || kind || lifecycleState
        ? "No memories match. Try a different search or filter."
        : "Nothing is remembered yet. With learning turned on, memories appear here as you talk.",
      "p",
      "panel-help",
    );
  }
  for (const record of records) {
    list.appendChild(listRow(record.text, {
      meta: `${humanize(record.kind)}, ${formatTime(record.updated_at)}`,
      badge: record.lifecycle_state === "active" ? null : statusBadge(
        record.lifecycle_state === "pending_review" ? "Review" : humanize(record.lifecycle_state),
        record.lifecycle_state === "pending_review" ? "degraded" : "idle",
      ),
      selected: state.detail?.record?.fact_id === record.fact_id,
      focusKey: `memory:${record.fact_id}`,
      onClick: () => state.actions.selectMemory(record.fact_id),
    }));
  }
  if (state.list.results_truncated) {
    appendText(list, "More memories match. Search or filter to see them.", "p", "panel-help");
  }
  return [list];
}

function renderEvidence(detail) {
  const container = document.createElement("div");
  const evidence = details([], null, `Where it came from (${detail.evidence_total})`);
  for (const item of detail.evidence || []) {
    appendText(evidence, `${humanize(item.authority)}, ${formatTime(item.observed_at)}`, "p", "panel-help");
    evidence.appendChild(facts([["Session", item.source_session_id], ["Turn", item.source_turn_id], ["Field", item.source_field]]));
  }
  if (detail.evidence_truncated) appendText(evidence, "Additional evidence is not shown.", "p", "panel-help");

  const events = details([], null, `History (${detail.events_total})`);
  for (const item of detail.events || []) {
    appendText(events, `${formatTime(item.occurred_at)}: ${humanize(item.event_type)}, from ${humanize(item.prior_state, LIFECYCLE_TEXT)} to ${humanize(item.resulting_state, LIFECYCLE_TEXT)} (${humanize(item.reason_code)})`, "p", "panel-help");
  }
  if (detail.events_truncated) appendText(events, "Additional lifecycle events are not shown.", "p", "panel-help");
  container.append(evidence, events);
  return container;
}

function renderReview(state, record) {
  const enabled = memoryActionsEnabled(record, state.mutationPending);
  return buttonRow(
    button("Confirm", { variant: record.lifecycle_state === "active" ? "" : "primary", title: "This is right", disabled: !enabled, onClick: () => state.actions.confirm(), focusKey: "memory:confirm" }),
    button("Dispute", { title: "This may be wrong", disabled: !enabled, onClick: () => state.actions.dispute(), focusKey: "memory:dispute" }),
    button("Forget", { variant: "danger", title: "Stop using this memory", disabled: !enabled, onClick: () => state.actions.forget(), focusKey: "memory:forget" }),
  );
}

function renderCorrection(state, record) {
  const text = document.createElement("textarea");
  text.required = true;
  text.maxLength = 240;
  text.value = record.text || "";
  text.dataset.draftKey = `memory:${record.fact_id}:replacement-text`;
  const value = document.createElement("input");
  value.type = "text";
  value.maxLength = 160;
  value.value = record.value || "";
  value.dataset.draftKey = `memory:${record.fact_id}:replacement-value`;
  const form = document.createElement("form");
  form.className = "panel-form";
  form.append(
    field("What it should say", text),
    field("Short value (optional)", value),
    buttonRow(button("Save correction", {
      type: "submit",
      disabled: !memoryActionsEnabled(record, state.mutationPending),
      focusKey: "memory:correct",
    })),
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const replacementText = text.value.trim();
    if (!replacementText) return;
    state.actions.correct({ replacementText, replacementValue: value.value.trim() || null });
  });
  const node = disclosure("Correct this memory", "memory:correct");
  node.appendChild(form);
  return node;
}

function renderDetail(state) {
  const node = section("");
  if (state.detailLoading) appendText(node, TEXT.loading("the memory"), "p", "panel-help");
  if (state.detailError) appendText(node, state.detailError, "p", "panel-error");
  const detail = state.detail;
  if (!detail) {
    if (!state.detailLoading && !state.detailError) {
      appendText(node, "Choose a memory to confirm, correct, or forget it.", "p", "panel-empty");
    }
    return node;
  }
  const record = detail.record;
  appendText(node, record.text, "p", "memory-claim");
  node.appendChild(renderReview(state, record));
  if (state.correction) {
    appendText(node, `${humanize(state.correction.relation)}: the corrected memory replaces the original.`, "p", "panel-notice");
    node.appendChild(details([
      ["Original", state.correction.original.fact_id],
      ["Replacement", state.correction.replacement.fact_id],
    ]));
  }
  node.appendChild(facts([
    ["State", humanize(record.lifecycle_state, LIFECYCLE_TEXT)],
    ["Used in answers", record.eligible_for_normal_retrieval],
    ["Kind", humanize(record.kind)],
    ["Source", humanize(record.evidence_authority)],
    ["Updated", formatTime(record.updated_at)],
    ["Expires", formatTime(record.expires_at)],
  ]));
  node.append(renderCorrection(state, record), renderEvidence(detail));
  node.appendChild(details([
    ["Value", record.value],
    ["Confidence", record.confidence],
    ["Importance", record.importance],
    ["Reinforcement", record.reinforcement_count],
    ["Created", formatTime(record.created_at)],
    ["Confirmed", formatTime(record.confirmed_at)],
    ["Memory", record.fact_id],
    ["Revision", record.revision],
    ["Replaced by", record.superseded_by_fact_id],
  ]));
  appendText(
    node,
    detail.forgetting_scope || "Forgetting stops JARVIS using this memory. It does not erase the conversations it came from.",
    "p",
    "panel-help",
  );
  return node;
}

function renderPanel(state) {
  const errors = [state.conflict, state.policyError, state.contractError, state.curationError].filter(Boolean).join(" ");
  return [
    renderPanelHeader("Memory", { purpose: "What JARVIS remembers about you. Confirm it, correct it, or make it forget." }),
    messageRegion({ notice: state.notice, error: errors }),
    renderAutomaticMemory(state),
    splitView([renderFilters(state), ...renderList(state)], [renderDetail(state)]),
    renderInternals(state),
  ];
}

export function createMemoryPanel(container, handlers, options = {}) {
  const confirmForget = options.confirmForget || confirmDestructive;
  let controller;
  const actions = {
    refreshList: (filters) => controller.refreshList(filters),
    selectMemory: (factId) => controller.selectMemory(factId),
    updatePolicy: (enabled) => controller.updatePolicy(enabled),
    confirm: () => controller.confirm(),
    correct: (payload) => controller.correct(payload),
    dispute: () => controller.dispute(),
    forget: () => controller.forget(confirmForget),
  };
  const lifecycle = createPanelLifecycle(container, {
    load: () => controller.load(),
    render: (state) => renderPanel({ ...state, actions }),
    cancelPendingReads: () => controller.cancelPendingReads(),
    onClose: options.onClose,
  });
  controller = createMemoryPanelController(handlers, lifecycle.draw);
  return { open: lifecycle.open, close: lifecycle.close, isOpen: lifecycle.isOpen, controller };
}
