// The saved conversations: the current one is marked, any of them can be continued or deleted.
import { confirmDestructive } from "./ui/confirm.js";
import { button } from "./ui/dom.js";
import { errorMessage, formatTime } from "./ui/format.js";

export function createConversationList({
  listEl,
  newEl,
  api,
  onSwitched,
  onError = () => undefined,
  confirm = confirmDestructive,
}) {
  async function refresh() {
    if (!api) return;
    try {
      render(await api.listConversations());
    } catch (error) {
      onError(errorMessage(error, "Saved conversations are unavailable."));
    }
  }

  async function change(action, failure) {
    try {
      await action();
      await onSwitched();
    } catch (error) {
      onError(errorMessage(error, failure));
    }
    await refresh();
  }

  function row(item, current) {
    const node = document.createElement("li");
    const open = button(item.title, {
      variant: "ghost",
      title: `${item.title} (${formatTime(item.updated_at)})`,
      onClick: () => current || change(() => api.openConversation(item.session_id), "That conversation could not be opened."),
    });
    open.classList.add("conversation-open");
    if (current) open.setAttribute("aria-current", "true");
    const remove = button("Delete", {
      variant: "ghost",
      title: `Delete ${item.title}`,
      onClick: async () => {
        const approved = await confirm(`Delete "${item.title}"? Its messages and voice recordings are removed from this computer.`, {
          title: "Delete conversation",
          confirmLabel: "Delete",
        });
        if (approved) await change(() => api.deleteConversation(item.session_id), "That conversation was not deleted.");
      },
    });
    node.append(open, remove);
    return node;
  }

  function render({ active_session_id: activeId, conversations = [] } = {}) {
    listEl.replaceChildren(...conversations.map((item) => row(item, item.session_id === activeId)));
  }

  newEl?.addEventListener("click", () => change(() => api.newConversation(), "A new conversation was not started."));

  return { refresh };
}
