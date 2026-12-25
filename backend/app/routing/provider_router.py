from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import TypeVar

from backend.app.cognition.prompt_envelope import PromptEnvelope
from backend.app.runtimes.llm.base import (
    LLMBase,
    ToolCallingUnavailableError,
    ToolCallResult,
    ToolDefinition,
)
from backend.app.runtimes.llm.provider_runtime import ProviderRequestError
from backend.app.services.llm_provider_profiles import ProviderProfile, ProviderSelection

# Only an instruction counts, not a question or remark that mentions a cloud provider.
_INSTRUCTION = (
    r"(?:^|(?<=[.!?])\s)\s*(?:user:\s*)?"
    r"(?:(?:please|just|now|ok|okay|hey|jarvis|(?:can|could|would|will)\s+you|i(?:'d\s+like|\s+want)\s+you\s+to)\b[\s,]*)*"
)
_CLOUD_REQUEST = re.compile(
    _INSTRUCTION + r"(?:use\s+(?:the\s+)?cloud(?=[.!?,]|\s+(?:for|to|and|instead|now|please|model|provider)\b|\s*$)"
    r"|escalate\s+(?:this|that|the\s+request)\b|ask\s+(?:openai|claude|anthropic)\b)",
    re.IGNORECASE | re.MULTILINE,
)
_NEGATED_CLOUD_REQUEST = re.compile(
    r"\b(?:do\s+not|don't|never|without)\b.{0,40}\b(?:cloud|escalat|openai|claude|anthropic)\b",
    re.IGNORECASE,
)

_Result = TypeVar("_Result")


@dataclass(frozen=True, slots=True)
class ProviderAttempt:
    profile_id: str
    profile_name: str
    provider_kind: str
    trigger: str
    outcome: str
    duration_ms: float
    reason: str | None = None
    usage: dict[str, int] | None = None


class RoutedLLM(LLMBase):
    def __init__(
        self,
        *,
        profiles: dict[str, ProviderProfile],
        runtimes: dict[str, LLMBase],
        selection: ProviderSelection,
    ) -> None:
        self.profiles = profiles
        self.runtimes = runtimes
        self.selection = selection
        self.last_attempts: list[ProviderAttempt] = []
        self.reason = "not probed"

    def runtime_name(self) -> str:
        return self.runtimes[self.selection.primary_profile_id].runtime_name()

    def context_window(self) -> int:
        return self.runtimes[self.selection.primary_profile_id].context_window()

    def is_available(self) -> bool:
        runtime = self.runtimes[self.selection.primary_profile_id]
        available = runtime.is_available()
        self.reason = getattr(runtime, "reason", "ready" if available else "unavailable")
        return available

    def generate(self, prompt: str, **kwargs: object) -> str:
        from backend.app.cognition.prompt_envelope import PromptSegment

        return self.generate_envelope(
            PromptEnvelope((PromptSegment("user", "user_input", False, prompt),)),
            **kwargs,
        )

    def generate_envelope(self, envelope: PromptEnvelope, **kwargs: object) -> str:
        return self._execute(envelope, lambda runtime: runtime.generate_envelope(envelope, **kwargs))

    def generate_structured(self, envelope: PromptEnvelope, schema: dict[str, object]) -> str:
        return self._execute(envelope, lambda runtime: runtime.generate_structured(envelope, schema))

    def generate_with_tools(
        self, envelope: PromptEnvelope, tools: tuple[ToolDefinition, ...], **kwargs: object
    ) -> ToolCallResult:
        return self._execute(
            envelope, lambda runtime: runtime.generate_with_tools(envelope, tools, **kwargs)
        )

    def supports_tool_calling(self) -> bool:
        return any(
            self.runtimes[profile_id].supports_tool_calling()
            for profile_id, _ in self._candidates()
        )

    def _candidates(self) -> list[tuple[str, str]]:
        candidates: list[tuple[str, str]] = [(self.selection.primary_profile_id, "primary")]
        if self.selection.local_fallback_profile_id:
            candidates.append((self.selection.local_fallback_profile_id, "local_fallback"))
        if self.selection.cloud_escalation_enabled and self.selection.cloud_profile_id:
            candidates.append((self.selection.cloud_profile_id, "failure_escalation"))
        return candidates

    def evidence(self) -> dict[str, object]:
        return {
            "primary_profile_id": self.selection.primary_profile_id,
            "cloud_escalation_enabled": self.selection.cloud_escalation_enabled,
            "attempts": [asdict(attempt) for attempt in self.last_attempts],
        }

    def _execute(
        self, envelope: PromptEnvelope, invoke: Callable[[LLMBase], _Result]
    ) -> _Result:
        self.last_attempts = []
        explicit_cloud = self._explicit_cloud_request(envelope)
        if explicit_cloud:
            target = self._explicit_cloud_target(envelope)
            return self._attempt(target, "explicit_request", invoke)

        candidates = self._candidates()

        last_error: Exception | None = None
        for index, (profile_id, trigger) in enumerate(candidates):
            try:
                return self._attempt(profile_id, trigger, invoke)
            except Exception as exc:
                last_error = exc
                if not self._eligible_failure(exc):
                    raise
                remaining = candidates[index + 1 :]
                if not remaining:
                    raise
        assert last_error is not None
        raise last_error

    def _attempt(
        self, profile_id: str, trigger: str, invoke: Callable[[LLMBase], _Result]
    ) -> _Result:
        profile = self.profiles[profile_id]
        runtime = self.runtimes[profile_id]
        started = time.perf_counter()
        try:
            response = invoke(runtime)
        except Exception as exc:
            self.last_attempts.append(
                ProviderAttempt(
                    profile.profile_id,
                    profile.name,
                    profile.kind,
                    trigger,
                    "failed",
                    (time.perf_counter() - started) * 1000.0,
                    reason=self._safe_reason(exc),
                )
            )
            raise
        usage = getattr(runtime, "last_usage", None)
        self.last_attempts.append(
            ProviderAttempt(
                profile.profile_id,
                profile.name,
                profile.kind,
                trigger,
                "succeeded",
                (time.perf_counter() - started) * 1000.0,
                usage=dict(usage) if isinstance(usage, dict) else None,
            )
        )
        return response

    def _explicit_cloud_request(self, envelope: PromptEnvelope) -> bool:
        user_text = self._user_text(envelope)
        if _NEGATED_CLOUD_REQUEST.search(user_text):
            return False
        if _CLOUD_REQUEST.search(user_text):
            return True
        for profile_id in {
            self.selection.primary_profile_id,
            self.selection.cloud_profile_id,
        }:
            profile = self.profiles.get(profile_id or "")
            if not profile or not profile.cloud_eligible:
                continue
            if self._names_profile(profile, user_text):
                return True
        return False

    def _explicit_cloud_target(self, envelope: PromptEnvelope) -> str:
        user_text = self._user_text(envelope)
        primary = self.profiles[self.selection.primary_profile_id]
        permitted = [primary] if primary.cloud_eligible else []
        if self.selection.cloud_escalation_enabled and self.selection.cloud_profile_id:
            configured = self.profiles[self.selection.cloud_profile_id]
            if configured.profile_id not in {profile.profile_id for profile in permitted}:
                permitted.append(configured)
        if not permitted:
            raise RuntimeError("cloud escalation is disabled; enable it in Model Providers")

        requested_kind = None
        if re.search(r"\b(?:ask|use)\s+openai\b", user_text, re.IGNORECASE):
            requested_kind = "openai"
        elif re.search(r"\b(?:ask|use)\s+(?:claude|anthropic)\b", user_text, re.IGNORECASE):
            requested_kind = "anthropic"
        if requested_kind:
            for profile in permitted:
                if profile.kind == requested_kind:
                    return profile.profile_id
            raise RuntimeError("the requested cloud provider is not configured for this session")

        for profile in permitted:
            if self._names_profile(profile, user_text):
                return profile.profile_id
        if primary.cloud_eligible:
            return primary.profile_id
        assert self.selection.cloud_profile_id is not None
        return self.selection.cloud_profile_id

    @staticmethod
    def _names_profile(profile: ProviderProfile, user_text: str) -> bool:
        request = _INSTRUCTION + rf"(?:use|ask|send\s+to)\s+(?:the\s+)?{re.escape(profile.name)}\b"
        return re.search(request, user_text, re.IGNORECASE | re.MULTILINE) is not None

    @staticmethod
    def _user_text(envelope: PromptEnvelope) -> str:
        return "\n".join(
            segment.text for segment in envelope.segments if segment.authority == "user"
        )

    @staticmethod
    def _eligible_failure(exc: Exception) -> bool:
        # A runtime with no tool protocol has not failed; the next candidate may have one.
        if isinstance(exc, ToolCallingUnavailableError):
            return True
        if isinstance(exc, ProviderRequestError):
            return exc.escalation_eligible
        lowered = str(exc).casefold()
        blocked = (
            "authentication",
            "credential",
            "unauthorized",
            "forbidden",
            "context",
            "safety",
            "refusal",
            "invalid request",
            "http 400",
        )
        return not any(token in lowered for token in blocked)

    @staticmethod
    def _safe_reason(exc: Exception) -> str:
        if isinstance(exc, ProviderRequestError):
            return str(exc)
        text = str(exc)
        return text[:240] if text else type(exc).__name__
