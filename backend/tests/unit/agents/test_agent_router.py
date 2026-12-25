from __future__ import annotations

import pytest
from backend.app.agents.router import AgentRouter, ends_handoff


@pytest.mark.parametrize(
    ("utterance", "task"),
    [
        ("notes: tidy these bullets", "tidy these bullets"),
        ("Hey Notes tidy these bullets", "tidy these bullets"),
        ("please ask notes to tidy these bullets", "tidy these bullets"),
        ("@meeting-notes tidy these bullets", "tidy these bullets"),
        ("Meeting notes, tidy these bullets", "tidy these bullets"),
        ("What do my notes say about the budget?", None),
        ("Notesworthy, tidy these", None),
        ("Notes", None),
    ],
)
def test_an_agent_takes_a_turn_only_when_addressed_by_name(registry, document, utterance, task) -> None:
    registry.write_profile(document())

    route = AgentRouter(registry).route(utterance)

    assert (route and (route.profile.profile_id, route.task, route.reason)) == (
        task and ("meeting-notes", task, "")
    )


def test_the_longest_name_wins_when_names_share_a_prefix(registry, document) -> None:
    registry.write_profile(document(profile_id="scribe", display_name="Hey Notes"))
    registry.write_profile(document(profile_id="notes", display_name="Notes"))

    route = AgentRouter(registry).route("Hey Notes, draft the summary")

    assert route is not None and route.profile.profile_id == "scribe"


@pytest.mark.parametrize(
    ("utterance", "agent"),
    [
        ("Hand me over to Notes", "meeting-notes"),
        ("hand off to notes.", "meeting-notes"),
        ("Talk to Notes please", "meeting-notes"),
        ("switch to meeting notes", "meeting-notes"),
        ("talk to Notes about the budget", None),
    ],
)
def test_only_a_complete_handoff_phrase_hands_over(registry, document, utterance, agent) -> None:
    registry.write_profile(document())

    request = AgentRouter(registry).handoff_request(utterance)

    assert (request and (request.profile.profile_id, request.reason)) == (agent and (agent, ""))


@pytest.mark.parametrize(
    ("fields", "off", "addressed", "handoff"),
    [
        (
            {"invocation_modes": ["direct"]}, False,
            "isn't set to answer when addressed by name", "isn't set to take over the conversation",
        ),
        (
            {"runtime": {"kind": "acp", "adapter_id": "coder"}}, False,
            "reachable only directly", "reachable only directly",
        ),
        ({}, True, "Agent is disabled.", "Agent is disabled."),
    ],
)
def test_an_agent_that_cannot_take_the_turn_says_why(
    registry, document, disable, fields, off, addressed, handoff
) -> None:
    registry.write_profile(document(**fields))
    if off:
        disable("agent:meeting-notes")
    router = AgentRouter(registry)

    assert addressed in router.route("Notes, tidy these").reason
    assert handoff in router.handoff_request("talk to Notes").reason


@pytest.mark.parametrize(
    ("utterance", "ends"),
    [
        ("go back to jarvis.", True),
        ("Stop the handoff!", True),
        ("Back to Jarvis later, keep going", False),
    ],
)
def test_the_end_of_a_handoff_is_an_exact_phrase(utterance: str, ends: bool) -> None:
    assert ends_handoff(utterance) is ends
