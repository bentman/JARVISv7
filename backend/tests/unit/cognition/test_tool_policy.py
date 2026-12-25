from __future__ import annotations

import pytest
from backend.app.cognition.prompt_chat_renderer import render_chat_prompt
from backend.app.cognition.prompt_envelope import PromptEnvelope, PromptSegment
from backend.app.cognition.tool_policy import ground_tool_prompt, tool_offer_budget
from backend.app.runtimes.llm.base import ToolDefinition
from backend.tests.unit.cognition.test_search_policy import Model

REQUEST = PromptEnvelope(
    segments=(
        PromptSegment("application", "instruction", True, "Required rules"),
        PromptSegment("memory", "context", False, "an old memory"),
        PromptSegment("user", "user_input", False, "what does the file say?"),
        PromptSegment("output", "contract", True, "Answer directly"),
    )
)


@pytest.mark.parametrize(("capacity", "offered"), [(8192, ["first", "second"]), (1800, ["first"]), (800, [])])
def test_only_tools_that_fit_the_model_are_offered(capacity: int, offered: list[str]) -> None:
    tools = tuple(ToolDefinition(name, "x" * 400, {"type": "object"}) for name in ("first", "second"))

    assert [tool.name for tool in tool_offer_budget(REQUEST, tools, Model(capacity=capacity))] == offered


def test_a_tool_result_is_shortened_to_fit_and_never_trusted() -> None:
    result = {"text": "file contents " * 500}
    lengths = []
    for capacity in (8192, 1800):
        prompt = ground_tool_prompt(REQUEST, tool_name="read", result=result, llm=Model(capacity=capacity))
        assert prompt is not None
        assert [part.authority for part in prompt.segments if part.trusted] == ["application", "application", "output"]
        chat = render_chat_prompt(prompt)
        assert "file contents" in chat.user_text and "file contents" not in chat.system_text
        assert "what does the file say?" in chat.user_text and "an old memory" not in chat.user_text
        lengths.append(len(chat.user_text))

    assert lengths[0] > lengths[1]
    assert ground_tool_prompt(REQUEST, tool_name="read", result=result, llm=Model(capacity=500)) is None
