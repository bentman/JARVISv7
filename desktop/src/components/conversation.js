// The conversation log is a projection of the backend's turns, whichever channel (typed, spoken,
// handed off) or interface (this desktop, an HTTP client, the ACP bridge, a panel decision)
// produced them. Turns are rendered once, keyed by turn id, so polling and local rendering never
// duplicate one.
import { capabilityTitle } from "./actions-panel.js";
import { renderSearchEvidence } from "./search-evidence.js";
import { appendText, button } from "./ui/dom.js";
import { errorMessage, formatTime, statusState, statusText } from "./ui/format.js";
import { renderMarkdown } from "./ui/markdown.js";
import { VERB } from "./ui/vocabulary.js";

const ORIGIN_TEXT = {
  api: "HTTP client",
  acp: "ACP client",
  panel: "Decided in a panel",
  extension: "Extension run",
  agent: "Agent run",
};

// A panel decision is recorded as the reply that settles the approval.
const PANEL_REPLIES = { confirm: "Approved", cancel: "Declined" };

const HISTORY_PAGE = 50;

export function turnChipLabels(turn) {
  const labels = [];
  if (turn.input_modality === "voice") labels.push("Voice");
  if (ORIGIN_TEXT[turn.origin]) labels.push(ORIGIN_TEXT[turn.origin]);
  return labels;
}

function chip(text, state = "", onClick = null) {
  const node = onClick ? button(text, { onClick }) : document.createElement("span");
  if (!onClick) node.textContent = text;
  node.className = "chip";
  if (state) node.dataset.state = state;
  return node;
}

function now() {
  return formatTime(new Date().toISOString(), { timeOnly: true });
}

export function createConversation({
  logEl,
  newMessagesEl = null,
  openSearchSource = () => undefined,
  onError = () => undefined,
  onOpenAction = null,
  onOpenAgent = null,
  getTurns = null,
  decide = null,
}) {
  const replies = new Map();
  let feedCursor = null;
  let syncing = null;
  // Which conversation the log shows; a load that outlives a switch renders nothing.
  let generation = 0;
  let approvalCard = null;
  let presenceLine = null;
  let following = true;
  let pendingKeydownHandler = null;

  function removePendingKeydownListener() {
    if (pendingKeydownHandler && typeof window !== "undefined" && typeof window.removeEventListener === "function") {
      window.removeEventListener("keydown", pendingKeydownHandler);
      pendingKeydownHandler = null;
    }
  }

  function isNearBottom() {
    return logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 60;
  }

  function scrollToEnd() {
    logEl.scrollTop = logEl.scrollHeight;
    following = true;
    if (newMessagesEl) newMessagesEl.hidden = true;
  }

  newMessagesEl?.addEventListener("click", scrollToEnd);
  logEl.addEventListener("scroll", () => {
    following = isNearBottom();
    if (following && newMessagesEl) newMessagesEl.hidden = true;
  });
  // The composer, the error bar, and diagnostics all take height from the log.
  if (typeof ResizeObserver === "function") {
    new ResizeObserver(() => {
      if (following) scrollToEnd();
    }).observe(logEl);
  }

  // Turns go above the presence line and the approval card, which always close the log. A reader
  // who has scrolled up is told about new entries instead of being moved to them.
  function place(article, { follow = false, announce = true } = {}) {
    const stay = !follow && !isNearBottom();
    const tail = [presenceLine, approvalCard].find((node) => node && node !== article && node.parentNode === logEl);
    if (tail) logEl.insertBefore(article, tail);
    else logEl.appendChild(article);
    if (!stay) scrollToEnd();
    else if (announce && newMessagesEl) newMessagesEl.hidden = false;
    return article;
  }

  // What the assistant is doing right now: one line with an activity dot and elapsed timer.
  let presenceStartedAt = 0;
  let presenceTimer = null;

  function stopPresenceTimer() {
    if (presenceTimer) {
      clearInterval(presenceTimer);
      presenceTimer = null;
    }
    presenceStartedAt = 0;
  }

  function updatePresenceElapsed() {
    const elapsedEl = presenceLine?.querySelector(".presence-elapsed");
    if (!elapsedEl || !presenceStartedAt) return;
    const secs = Math.floor((Date.now() - presenceStartedAt) / 1000);
    elapsedEl.textContent = secs >= 2 ? `${secs}s` : "";
  }

  function setPresence(text) {
    if (!text) {
      stopPresenceTimer();
      presenceLine?.remove();
      presenceLine = null;
      return;
    }
    if (presenceLine) {
      const line = presenceLine.querySelector("p");
      if (line.textContent !== text) line.textContent = text;
      presenceLine.dataset.stage = text.toLowerCase().replace(/[^a-z]+/g, "-").replace(/^-|-$/g, "");
      updatePresenceElapsed();
      return;
    }
    const line = document.createElement("div");
    line.className = "message presence";
    line.setAttribute("role", "status");
    line.setAttribute("aria-live", "polite");
    line.dataset.stage = text.toLowerCase().replace(/[^a-z]+/g, "-").replace(/^-|-$/g, "");
    const dot = document.createElement("span");
    dot.className = "presence-dot";
    dot.setAttribute("aria-hidden", "true");
    line.appendChild(dot);
    appendText(line, text, "p");
    appendText(line, "", "span", "presence-elapsed");
    presenceStartedAt = Date.now();
    presenceLine = place(line, { announce: false });
    if (typeof setInterval === "function") {
      presenceTimer = setInterval(updatePresenceElapsed, 1000);
      presenceTimer.unref?.();
    }
  }

  function entry(kind, { speaker = "", stamp = now(), chips = [], text = "" }) {
    const article = document.createElement("article");
    article.className = `message ${kind}`;
    const meta = document.createElement("div");
    meta.className = "message-meta";
    if (speaker) appendText(meta, speaker, "strong");
    appendText(meta, stamp, "span", "stamp");
    meta.append(...chips);
    article.appendChild(meta);
    if (kind === "assistant" || kind === "agent") {
      const body = document.createElement("div");
      body.className = "message-body";
      renderMarkdown(body, text || "(no text returned)", { openLink: openSearchSource });
      article.appendChild(body);
    } else {
      appendText(article, text || "(no text returned)", "p");
    }
    return article;
  }

  function actionChipText(action) {
    return `${capabilityTitle(action.capability_id)} · ${statusText(action.status)}`;
  }

  function actionChips(turn) {
    return (turn.actions || []).map((action) => {
      const node = chip(actionChipText(action), statusState(action.status), onOpenAction ? () => onOpenAction(action.proposal_id) : null);
      node.dataset.proposalId = action.proposal_id;
      return node;
    });
  }

  // An action proposed in one turn is settled in a later one; every chip for it shows where it is now.
  function refreshActionChips(turn) {
    for (const action of turn.actions || []) {
      for (const node of logEl.querySelectorAll(".chip[data-proposal-id]")) {
        if (node.dataset.proposalId !== action.proposal_id) continue;
        node.textContent = actionChipText(action);
        node.dataset.state = statusState(action.status);
      }
    }
  }

  // A system line, or the operator's own words before the turn comes back.
  function note(kind, text) {
    const speaker = kind === "system" ? "System" : kind === "user" ? "You" : "";
    return place(entry(kind, { speaker, text }), { follow: kind === "user" });
  }

  function appendReasoning(article, reasoning) {
    if (!reasoning || !String(reasoning).trim() || article.querySelector(".turn-reasoning")) return;
    const details = document.createElement("details");
    details.className = "turn-reasoning";
    appendText(details, "Reasoning", "summary");
    appendText(details, String(reasoning).trim(), "pre", "turn-reasoning-body");
    const bodyNode = article.querySelector(".message-body") || article.querySelector("p");
    if (bodyNode) article.insertBefore(details, bodyNode);
    else article.appendChild(details);
  }

  function renderTurn(turn, { transcriptShown = false } = {}) {
    if (!turn) return;
    const existing = turn.turn_id ? replies.get(turn.turn_id) : null;
    if (existing) {
      // Rendered locally before the feed carried its action evidence; add that evidence now.
      const meta = existing.querySelector(".message-meta");
      if (meta && !existing.dataset.actions && turn.actions?.length) {
        meta.append(...actionChips(turn));
        existing.dataset.actions = "true";
      }
      appendReasoning(existing, turn.reasoning);
      refreshActionChips(turn);
      return;
    }
    const stamp = turn.started_at ? formatTime(turn.started_at, { timeOnly: true }) : now();
    const chips = turnChipLabels(turn).map((label) => chip(label));
    if (turn.transcript && !transcriptShown) {
      const said = turn.origin === "panel" ? PANEL_REPLIES[turn.transcript.trim().toLowerCase()] || turn.transcript : turn.transcript;
      place(entry("user", { speaker: "You", stamp, chips, text: said }));
    }
    const agent = turn.agent;
    const replyChips = actionChips(turn);
    if (agent && onOpenAgent) replyChips.unshift(chip("Agent", "", () => onOpenAgent(agent.profile_id)));
    const reply = entry(agent ? "agent" : "assistant", {
      speaker: agent ? agent.display_name : "JARVIS",
      stamp,
      chips: transcriptShown ? [...chips, ...replyChips] : replyChips,
      text: turn.response_text || turn.failure_reason,
    });
    if (turn.turn_id) reply.dataset.turnId = turn.turn_id;
    if (turn.actions?.length) reply.dataset.actions = "true";
    appendReasoning(reply, turn.reasoning);
    renderSearchEvidence(reply, turn.search, openSearchSource, onError);
    if (turn.turn_id) replies.set(turn.turn_id, reply);
    place(reply);
    refreshActionChips(turn);
  }

  // Loads every turn after the last one this log has seen, including history at startup and
  // turns other interfaces made in the same session.
  function sync() {
    if (!getTurns) return Promise.resolve();
    if (syncing) return syncing;
    const shown = generation;
    syncing = (async () => {
      try {
        for (;;) {
          const page = await getTurns(feedCursor);
          if (shown !== generation) return;
          const turns = page?.turns || [];
          for (const turn of turns) {
            renderTurn(turn);
            feedCursor = turn.turn_id;
          }
          if (turns.length < HISTORY_PAGE) break;
        }
      } catch (error) {
        onError(errorMessage(error, "Conversation history is unavailable."));
      } finally {
        if (shown === generation) syncing = null;
      }
    })();
    return syncing;
  }

  // The approval the conversation is waiting on, answerable here as well as by reply or panel.
  function renderPending(pending) {
    if (!pending) {
      removePendingKeydownListener();
      approvalCard?.remove();
      approvalCard = null;
      return;
    }
    if (approvalCard?.dataset.proposalId === pending.proposal_id) return;
    removePendingKeydownListener();
    approvalCard?.remove();
    const card = entry("approval", { speaker: "Approval needed", text: pending.label || capabilityTitle(pending.capability_id) });
    card.dataset.proposalId = pending.proposal_id;
    if (pending.reason) appendText(card, pending.reason, "p", "panel-help");
    const buttons = document.createElement("div");
    buttons.className = "message-actions";
    const settle = (outcome) => async () => {
      for (const control of buttons.querySelectorAll("button")) control.disabled = true;
      try {
        await decide(pending.proposal_id, outcome);
        await sync();
      } catch (error) {
        onError(errorMessage(error, "That decision was not applied."));
        for (const control of buttons.querySelectorAll("button")) control.disabled = false;
      }
    };
    const approveBtn = button(VERB.approve, { variant: "primary", onClick: settle("approved"), disabled: !decide, title: "Approve (Ctrl+Enter or Alt+A)" });
    const declineBtn = button(VERB.decline, { onClick: settle("denied"), disabled: !decide, title: "Decline (Esc or Alt+D)" });
    buttons.append(approveBtn, declineBtn);
    if (onOpenAction) buttons.appendChild(button("Details", { variant: "ghost", onClick: () => onOpenAction(pending.proposal_id) }));
    card.appendChild(buttons);
    appendText(card, "Outside the message box: Ctrl+Enter approves, Esc declines.", "p", "panel-help");

    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      pendingKeydownHandler = (event) => {
        if (!approvalCard || approvalCard.dataset.proposalId !== pending.proposal_id) {
          removePendingKeydownListener();
          return;
        }
        const active = document.activeElement;
        const tag = (active?.tagName || "").toUpperCase();
        if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || active?.isContentEditable) {
          return;
        }
        if ((event.ctrlKey && event.key === "Enter") || (event.altKey && (event.key === "a" || event.key === "A"))) {
          event.preventDefault();
          if (!approveBtn.disabled) approveBtn.click();
        } else if ((event.altKey && (event.key === "d" || event.key === "D")) || (event.key === "Escape" && !document.querySelector("dialog[open]"))) {
          event.preventDefault();
          if (!declineBtn.disabled) declineBtn.click();
        }
      };
      window.addEventListener("keydown", pendingKeydownHandler);
    }

    logEl.appendChild(card);
    scrollToEnd();
    approvalCard = card;
  }

  // Empties the log for a different conversation; sync() then loads it.
  function reset() {
    generation += 1;
    syncing = null;
    feedCursor = null;
    replies.clear();
    renderPending(null);
    setPresence("");
    for (const node of [...logEl.children]) {
      if (!node.classList.contains("conversation-empty")) node.remove();
    }
    following = true;
    if (newMessagesEl) newMessagesEl.hidden = true;
  }

  return { note, setPresence, renderTurn, sync, renderPending, reset };
}
