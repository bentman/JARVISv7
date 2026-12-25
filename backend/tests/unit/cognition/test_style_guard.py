from __future__ import annotations

import pytest
from backend.app.cognition.style_guard import Modality, apply_personality_style_guard
from backend.app.personality.loader import load_personality_profile
from backend.app.personality.policy import compile_personality_policy


@pytest.mark.parametrize("modality", ["text", "voice"])
@pytest.mark.parametrize(
    ("profile", "reply", "shown"),
    [
        ("default", "Sure, ready now.", "Sure, ready now."),
        ("concise", "Sure, ready now.", "ready now."),
        ("concise", "Okay.\n\n- one\n- two", "- one\n- two"),
        ("concise", "Sure!", "Sure!"),
        ("concise", "Absolutely not.", "Absolutely not."),
    ],
)
def test_only_a_no_intro_personality_drops_an_opening_pleasantry(
    profile: str, modality: Modality, reply: str, shown: str
) -> None:
    policy = compile_personality_policy(load_personality_profile(profile))

    assert apply_personality_style_guard(reply, policy, modality=modality) == shown
