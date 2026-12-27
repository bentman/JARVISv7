// In-app modal confirmation dialog rendered through the HTML <dialog> API.
// Non-blocking, accessible, styled to match JARVISv7 dark tokens, and preserves
// background polling during destructive action prompts.

import { button, buttonRow } from "./dom.js";

let nextConfirmDialogId = 0;

// The question opens next to the control that asked it, so answering takes no travel.
function placeBeside(dialog, asker) {
  if (!asker || asker === document.body || !asker.isConnected) return;
  const at = asker.getBoundingClientRect();
  const box = dialog.getBoundingClientRect();
  if (!box.width) return;
  const gap = 8;
  let top = at.bottom + gap;
  if (top + box.height > window.innerHeight - gap) top = at.top - box.height - gap;
  dialog.classList.add("beside");
  dialog.style.left = `${Math.max(gap, Math.min(at.left, window.innerWidth - box.width - gap))}px`;
  dialog.style.top = `${Math.max(gap, top)}px`;
}

export function showConfirmDialog({
  title = "Confirm Action",
  message = "Are you sure you want to proceed?",
  confirmLabel = "Confirm",
  confirmVariant = "danger",
  cancelLabel = "Cancel",
} = {}) {
  return new Promise((resolve) => {
    const titleId = `confirm-dialog-title-${++nextConfirmDialogId}`;
    const dialog = document.createElement("dialog");
    dialog.className = "confirm-dialog";
    dialog.setAttribute("aria-labelledby", titleId);

    const header = document.createElement("div");
    header.className = "confirm-dialog-header";
    const heading = document.createElement("h3");
    heading.id = titleId;
    heading.textContent = title;
    header.appendChild(heading);

    const body = document.createElement("div");
    body.className = "confirm-dialog-body";
    const text = document.createElement("p");
    text.textContent = message;
    body.appendChild(text);

    let settled = false;
    function finish(value) {
      if (settled) return;
      settled = true;
      try {
        dialog.close();
      } catch {
        // no-op if already closed
      }
      dialog.remove();
      resolve(value);
    }

    const cancelBtn = button(cancelLabel, {
      onClick: () => finish(false),
      focusKey: "confirm:cancel",
    });

    const confirmBtn = button(confirmLabel, {
      variant: confirmVariant,
      onClick: () => finish(true),
      focusKey: "confirm:action",
    });

    const footer = buttonRow(cancelBtn, confirmBtn);
    footer.className = "confirm-dialog-actions panel-buttons";

    dialog.append(header, body, footer);

    dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      finish(false);
    });

    const asker = document.activeElement;
    document.body.appendChild(dialog);

    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    } else {
      // Fallback in headless/mock environments lacking showModal
      dialog.setAttribute("open", "");
    }
    placeBeside(dialog, asker);

    cancelBtn.focus();
  });
}
