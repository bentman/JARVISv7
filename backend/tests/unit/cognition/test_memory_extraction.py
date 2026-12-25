from __future__ import annotations

import json

from backend.app.artifacts.turn_artifact import TurnArtifact
from backend.app.cognition.memory_extraction import MAX_TURN_FIELD_CHARS, MemoryCandidateExtractor
from backend.app.cognition.prompt_chat_renderer import render_chat_prompt
from backend.app.cognition.prompt_envelope import PromptEnvelope
from backend.app.memory.curation_contract import (
    MAX_CANDIDATES,
    MAX_MODEL_EXCERPT_CHARS,
    MAX_MODEL_TEXT_CHARS,
    MAX_MODEL_TURN_ID_CHARS,
)
from backend.app.runtimes.llm.base import LLMBase


class ScriptedLLM(LLMBase):
    def __init__(self, output: str) -> None:
        self.output = output
        self.envelopes: list[PromptEnvelope] = []

    def generate(self, prompt: str, **kwargs: object) -> str:
        raise AssertionError("extraction must keep trusted and untrusted text apart")

    def generate_envelope(self, envelope: PromptEnvelope, **kwargs: object) -> str:
        self.envelopes.append(envelope)
        return self.output

    def is_available(self) -> bool:
        return True

    def runtime_name(self) -> str:
        return "scripted"


def _turn(index: int, transcript: str, failure: str | None = None) -> TurnArtifact:
    return TurnArtifact(
        turn_id=f"turn-{index}", session_id="session-1", input_modality="text", final_state="IDLE",
        transcript=transcript, response_text="Noted.", failure_reason=failure,
    )


def test_memories_are_proposed_from_the_end_of_the_session_as_untrusted_text() -> None:
    evidence = {"source_turn_id": "turn-3", "source_field": "transcript", "excerpt": "I prefer tea"}
    llm = ScriptedLLM(json.dumps({"candidates": [{"text": "Prefers tea.", "evidence_refs": [evidence]}]}))
    turns = (_turn(1, "an older remark"), _turn(2, "x" * 600, "model stopped"), _turn(3, "I prefer tea"))

    result = MemoryCandidateExtractor(llm).extract(session_id="session-1", turns=turns)

    assert [proposal.text for proposal in result.proposals] == ["Prefers tea."]
    assert [(turn.turn_id, turn.transcript) for turn in result.persisted_turns] == [
        ("turn-2", "x" * MAX_TURN_FIELD_CHARS),
        ("turn-3", "I prefer tea"),
    ]
    [envelope] = llm.envelopes
    assert [part.authority for part in envelope.segments if part.trusted] == ["application", "output"]
    prompt = render_chat_prompt(envelope)
    assert "I prefer tea" in prompt.user_text and "I prefer tea" not in prompt.system_text
    session = json.loads(next(part.text for part in envelope.segments if part.authority == "session"))
    assert [(turn["turn_id"], turn["failed"]) for turn in session["turns"]] == [("turn-2", True), ("turn-3", False)]


def test_the_model_is_told_the_limits_its_answer_is_checked_against() -> None:
    llm = ScriptedLLM('{"candidates":[]}')

    MemoryCandidateExtractor(llm).extract(session_id="session-1", turns=())

    contract = render_chat_prompt(llm.envelopes[0]).system_text
    for limit in (
        f"0..{MAX_CANDIDATES} objects",
        f"text (1..{MAX_MODEL_TEXT_CHARS} chars)",
        f"source_turn_id (1..{MAX_MODEL_TURN_ID_CHARS} chars)",
        f"1..{MAX_MODEL_EXCERPT_CHARS} char substring",
    ):
        assert limit in contract
