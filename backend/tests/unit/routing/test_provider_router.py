from __future__ import annotations

import pytest
from backend.app.cognition.prompt_envelope import PromptEnvelope, PromptSegment
from backend.app.routing.provider_router import RoutedLLM
from backend.app.runtimes.llm.base import LLMBase, ToolCall, ToolCallResult, ToolDefinition
from backend.app.runtimes.llm.provider_runtime import ProviderRequestError
from backend.app.services.llm_provider_profiles import ProviderProfile, ProviderSelection

TOOLS = (ToolDefinition("search-public-web", "Search", {"type": "object"}),)
PROFILES = {
    "local": ProviderProfile("local", "Local", "openai_compatible", "http://127.0.0.1:8080/v1", "model", 8192, 30),
    "ollama": ProviderProfile("ollama", "Ollama", "ollama", "http://127.0.0.1:11434", "model", 8192, 30),
    "cloud": ProviderProfile("cloud", "Claude Pro", "anthropic", "https://api.anthropic.com/v1", "model", 8192, 30),
}


class _Runtime(LLMBase):
    """Answers with its own name, or fails, and counts how often it was asked."""

    def __init__(self, name: str, failure: Exception | None = None) -> None:
        self.name = name
        self.failure = failure
        self.calls = 0
        self.last_usage = {"total_tokens": 7}

    def generate(self, prompt: str, **kwargs: object) -> str:
        self.calls += 1
        if self.failure:
            raise self.failure
        return self.name

    def is_available(self) -> bool:
        return True

    def runtime_name(self) -> str:
        return self.name


class _ToolRuntime(_Runtime):
    def generate_with_tools(self, envelope, tools, **kwargs) -> ToolCallResult:
        return ToolCallResult(call=ToolCall(tools[0].name, {}))


def _router(*runtimes: _Runtime, primary: str = "local", cloud_allowed: bool = True) -> RoutedLLM:
    asked = {**{name: _Runtime(name) for name in PROFILES}, **{runtime.name: runtime for runtime in runtimes}}
    return RoutedLLM(profiles=PROFILES, runtimes=asked, selection=ProviderSelection(primary, "ollama", cloud_allowed, "cloud"))


def _ask(router: RoutedLLM, text: str = "answer this") -> str:
    return router.generate_envelope(PromptEnvelope((PromptSegment("user", "user_input", False, f"User: {text}"),)))


def _asked(router: RoutedLLM) -> list[tuple[str, str, str]]:
    return [(attempt.profile_id, attempt.trigger, attempt.outcome) for attempt in router.last_attempts]


def test_a_failed_model_falls_back_locally_and_then_to_the_cloud_only_if_allowed() -> None:
    down = (
        _Runtime("local", ProviderRequestError("offline", escalation_eligible=True)),
        _Runtime("ollama", RuntimeError("timed out")),
    )
    router = _router(*down)

    assert _ask(router) == "cloud"
    assert _asked(router) == [
        ("local", "primary", "failed"), ("ollama", "local_fallback", "failed"), ("cloud", "failure_escalation", "succeeded"),
    ]
    assert [attempt.reason for attempt in router.last_attempts] == ["offline", "timed out", None]
    assert router.last_attempts[-1].usage == {"total_tokens": 7}

    router = _router(*down, cloud_allowed=False)
    with pytest.raises(RuntimeError, match="timed out"):
        _ask(router)
    assert router.runtimes["cloud"].calls == 0  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "failure", [ProviderRequestError("bad key", escalation_eligible=False), RuntimeError("Safety refusal")]
)
def test_a_refusal_or_a_bad_key_is_not_passed_to_another_model(failure: Exception) -> None:
    router = _router(_Runtime("local", failure))

    with pytest.raises(type(failure), match=str(failure)):
        _ask(router)
    assert _asked(router) == [("local", "primary", "failed")]


@pytest.mark.parametrize(
    ("text", "answered_by"),
    [
        ("Please ask Claude about this", "cloud"),
        ("Use the cloud for this", "cloud"),
        ("Okay, could you send to Claude Pro", "cloud"),
        ("That was wrong. Escalate this.", "cloud"),
        ("Do not ask Claude; answer locally", "local"),
        ('What does the phrase "use cloud" do?', "local"),
        ("Why do businesses use the cloud?", "local"),
        ("Use cloud storage or a USB stick?", "local"),
        ("Should I ask Claude or a friend?", "local"),
        ("How do teams use Claude Pro?", "local"),
    ],
)
def test_the_cloud_is_used_when_the_user_asks_for_it(text: str, answered_by: str) -> None:
    assert _ask(_router(), text) == answered_by


@pytest.mark.parametrize(
    ("text", "cloud_allowed", "reason"),
    [("Use cloud for this", False, "disabled"), ("Ask OpenAI about this", True, "not configured")],
)
def test_a_cloud_request_that_cannot_be_met_asks_no_other_model(text: str, cloud_allowed: bool, reason: str) -> None:
    router = _router(cloud_allowed=cloud_allowed)

    with pytest.raises(RuntimeError, match=reason):
        _ask(router, text)
    assert _asked(router) == []


def test_a_cloud_model_chosen_as_the_main_model_answers_everything() -> None:
    router = _router(primary="cloud", cloud_allowed=False)

    assert [_ask(router, text) for text in ("answer this", "ask Claude about this", "use the cloud")] == ["cloud"] * 3


def test_a_model_without_tools_hands_the_request_to_one_that_has_them() -> None:
    envelope = PromptEnvelope((PromptSegment("user", "user_input", False, "look this up"),))
    router = _router(_ToolRuntime("cloud"))

    assert router.supports_tool_calling()
    assert router.generate_with_tools(envelope, TOOLS).call == ToolCall("search-public-web", {})
    assert [outcome for *_, outcome in _asked(router)] == ["failed", "failed", "succeeded"]
    assert not _router(_ToolRuntime("cloud"), cloud_allowed=False).supports_tool_calling()
