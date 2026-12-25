from __future__ import annotations

import pytest
from backend.app.cognition.responder import bound_single_turn_response, sanitize_for_tts


@pytest.mark.parametrize(
    ("written", "spoken"),
    [
        ("This is **important**, `really`.", "This is important, really."),
        ("say ```python\nprint('x')\n``` done", "say done"),
        ("one\x01two\n\nthree", "one two three"),
    ],
    ids=["emphasis", "code-block", "control-characters"],
)
def test_speech_leaves_out_what_should_not_be_read_aloud(written: str, spoken: str) -> None:
    assert sanitize_for_tts(written) == spoken


@pytest.mark.parametrize(
    "reply",
    ["Assistant: Yes.\nTo the user: enjoy.", "Yes.\nTo the user: enjoy.\nUser: another question\nAssistant: another answer"],
    ids=["labelled", "invented-turns"],
)
def test_a_reply_is_one_turn_without_labels(reply: str) -> None:
    assert bound_single_turn_response(reply) == "Yes.\nTo the user: enjoy."
