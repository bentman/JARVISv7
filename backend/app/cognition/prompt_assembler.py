from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import TYPE_CHECKING

from backend.app.cognition.prompt_envelope import PromptEnvelope, PromptSegment

if TYPE_CHECKING:
    from backend.app.memory.retrieval import RetrievedFact


def _retrieval_reference(fact: RetrievedFact) -> str:
    if fact.source_kind != "semantic":
        return f"{fact.session_id[:8]}/{fact.turn_id[:8]}"
    references: list[str] = []
    for ref in fact.source_evidence_refs[:3]:
        if ref.get("source_turn_id"):
            references.append(
                "/".join(
                    (
                        ref.get("source_session_id", "")[:8],
                        ref["source_turn_id"][:8],
                        ref.get("source_field", "source"),
                    )
                )
            )
        elif ref.get("action_id"):
            references.append(
                f"action:{ref['action_id'][:12]}@{ref.get('action_surface', 'local')}"
            )
    source_suffix = f"; sources={','.join(references)}" if references else ""
    return f"semantic:{fact.semantic_fact_id or 'unknown'}{source_suffix}"


def assemble_prompt_envelope(
    transcript: str,
    *,
    history: Sequence[dict[str, str]] = (),
    retrieved_context: list[RetrievedFact] | None = None,
) -> PromptEnvelope:
    """The conversation as it happened, the date, and anything recalled for this request."""
    segments = [PromptSegment("application", "instruction", True, f"Today's date is {date.today():%d %B %Y}.")]
    if retrieved_context:
        facts = (f"- [{_retrieval_reference(fact)}] {' '.join(fact.content.split())}" for fact in retrieved_context)
        segments.append(PromptSegment("retrieval", "context", False, "\n".join(("Relevant prior context:", *facts))))
    segments.append(PromptSegment("user", "user_input", False, transcript))
    return PromptEnvelope(segments=tuple(segments), history=tuple(history))
