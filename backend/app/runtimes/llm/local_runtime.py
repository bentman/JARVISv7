from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
from backend.app.cognition.prompt_chat_renderer import render_chat_prompt
from backend.app.cognition.prompt_envelope import PromptEnvelope
from backend.app.core.settings import load_settings
from backend.app.models.llm_profiles import openai_api_base, server_origin
from backend.app.runtimes.llm.base import (
    LLMBase,
    ToolCall,
    ToolCallResult,
    ToolDefinition,
)
from backend.app.runtimes.llm.json_grammar import schema_grammar
from backend.app.services.local_llm_sidecar import LocalLLMSidecarStatus

_ORIGINAL_GET = httpx.get
_ORIGINAL_POST = httpx.post


DEFAULT_LLAMA_CPP_BASE_URL = "http://127.0.0.1:8080"
_HEALTH_PATHS = ("/health", "/healthz")
# llama.cpp compiles offered tool schemas into a sampling grammar and rejects the whole
# request when a repetition bound reaches its limit. The application still validates the
# full schema before a proposed call is authorized.
_GRAMMAR_REPETITION_LIMIT = 2000
# A GenieX request that fills the context takes about a minute before its first token.
_GENIEX_READ_TIMEOUT_SECONDS = 90.0
_REPETITION_BOUNDS = frozenset({"minLength", "maxLength", "minItems", "maxItems"})
SidecarRecovery = Callable[[], LocalLLMSidecarStatus]


class LlamaCppLLM(LLMBase):
    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        generation_defaults: dict[str, Any] | None = None,
        timeout: float | None = None,
        sidecar_status: Callable[[], LocalLLMSidecarStatus] | None = None,
        sidecar_recover: SidecarRecovery | None = None,
        managed: bool | None = None,
        route: str | None = None,
        serve_profile_id: str | None = None,
        accelerator: str | None = None,
        selected_reason: str | None = None,
        model_mode: str | None = None,
        model_policy: str | None = None,
        model_role: str | None = None,
        model_selection_reason: str | None = None,
        context_size: int = 2048,
    ) -> None:
        settings = load_settings()
        self._explicit_base_url = base_url is not None
        self.base_url = (base_url or settings.llama_cpp_base_url or DEFAULT_LLAMA_CPP_BASE_URL).rstrip("/")
        self.api_base_url = openai_api_base(self.base_url)
        self.model = model or settings.llama_cpp_model_name or "local-llama-cpp"
        self.generation_defaults = generation_defaults or {}
        self.timeout = timeout if timeout is not None else settings.llama_cpp_timeout_seconds
        self.sidecar_status = sidecar_status
        self.sidecar_recover = sidecar_recover
        self.managed = settings.llama_cpp_managed if managed is None else managed
        self.route = route
        self.serve_profile_id = serve_profile_id
        self.accelerator = accelerator
        self.selected_reason = selected_reason
        self.model_mode = model_mode
        self.model_policy = model_policy
        self.model_role = model_role
        self.model_selection_reason = model_selection_reason
        self.context_size = context_size
        self.reason = "not probed"
        self.client = httpx.Client()

    def is_available(self) -> bool:
        if not self._sidecar_ready():
            return False

        models_reason = self._probe_models_endpoint()
        if models_reason is None:
            self.reason = "llama.cpp /v1/models reachable"
            return True

        health_reason = self._probe_health_endpoint()
        if health_reason is None:
            self.reason = "llama.cpp health endpoint reachable"
            return True

        self.reason = f"llama.cpp unavailable: {models_reason}; {health_reason}"
        return False

    def generate(self, prompt: str, **kwargs: object) -> str:
        payload = self._chat_payload(prompt)
        payload.update(kwargs)
        return self._generate_chat_payload(payload)

    def generate_envelope(self, envelope: PromptEnvelope, **kwargs: object) -> str:
        chat_prompt = render_chat_prompt(envelope)
        payload = self._chat_payload_from_messages(chat_prompt.messages)
        payload.update(chat_prompt.generation)
        payload.update(kwargs)
        return self._generate_chat_payload(payload)

    def _generate_chat_payload(self, payload: dict[str, Any]) -> str:
        try:
            data = self._post_chat_completion(payload)
        except httpx.TransportError as exc:
            if self._recover_sidecar():
                try:
                    data = self._post_chat_completion(payload)
                except Exception as retry_exc:
                    raise RuntimeError(f"llama.cpp chat completion failed after sidecar recovery: {retry_exc}") from retry_exc
            else:
                raise RuntimeError(f"llama.cpp chat completion failed: {exc}") from exc
        except Exception as exc:
            raise RuntimeError(f"llama.cpp chat completion failed: {exc}") from exc

        generated = _chat_completion_text(data)
        if not generated.strip():
            raise RuntimeError("llama.cpp chat completion returned an empty response")
        return generated

    def runtime_name(self) -> str:
        return "llama.cpp"

    def context_window(self) -> int:
        return self.context_size

    def generate_structured(self, envelope: PromptEnvelope, schema: dict[str, object]) -> str:
        return self.generate_envelope(envelope, response_format={"type": "json_object", "schema": schema})

    def generate_with_tools(
        self, envelope: PromptEnvelope, tools: tuple[ToolDefinition, ...], **kwargs: object
    ) -> ToolCallResult:
        """Offer tools over the OpenAI-compatible chat surface.

        llama.cpp only honors tools when the server runs with --jinja and the model's chat
        template declares a tool section; otherwise it silently returns ordinary content,
        which is indistinguishable from declining. The caller records what was offered so
        "nothing was chosen" stays visible rather than being asserted as a decision.
        """
        chat_prompt = render_chat_prompt(envelope)
        payload = self._chat_payload_from_messages(chat_prompt.messages)
        payload.update(chat_prompt.generation)
        payload.update(kwargs)
        payload["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": _grammar_safe_schema(tool.input_schema),
                },
            }
            for tool in tools
        ]
        payload["tool_choice"] = "auto"
        try:
            data = self._post_chat_completion(payload)
        except httpx.TransportError as exc:
            if not self._recover_sidecar():
                raise RuntimeError(f"llama.cpp chat completion failed: {exc}") from exc
            try:
                data = self._post_chat_completion(payload)
            except Exception as retry_exc:
                raise RuntimeError(
                    f"llama.cpp chat completion failed after sidecar recovery: {retry_exc}"
                ) from retry_exc
        except Exception as exc:
            raise RuntimeError(f"llama.cpp chat completion failed: {exc}") from exc

        choices = data.get("choices") if isinstance(data, dict) else None
        message = choices[0].get("message") if isinstance(choices, list) and choices else None
        message = message if isinstance(message, dict) else {}
        calls = message.get("tool_calls")
        if isinstance(calls, list) and calls:
            function = calls[0].get("function") if isinstance(calls[0], dict) else None
            if isinstance(function, dict) and isinstance(function.get("name"), str):
                raw = function.get("arguments", {})
                arguments = raw if isinstance(raw, dict) else json.loads(raw or "{}")
                return ToolCallResult(call=ToolCall(function["name"], arguments))
            raise RuntimeError("llama.cpp returned an unparsable tool call")
        generated = _chat_completion_text(data)
        if not generated.strip():
            raise RuntimeError("llama.cpp chat completion returned an empty response")
        return ToolCallResult(text=generated)

    def _sidecar_ready(self) -> bool:
        if self.sidecar_status is not None:
            status = self.sidecar_status()
            if not status.running:
                self.reason = status.degraded_reason or status.last_error or "managed llama.cpp sidecar is not running"
                return False
            self._apply_sidecar_status(status)
            return True

        if self._explicit_base_url or self.managed:
            return True
        self.reason = "managed llama.cpp sidecar is disabled"
        return False

    def _apply_sidecar_status(self, status: LocalLLMSidecarStatus) -> None:
        if status.base_url:
            self.base_url = status.base_url.rstrip("/")
            self.api_base_url = openai_api_base(self.base_url)
        if status.model_id:
            self.model = status.model_id
        if status.route:
            self.route = status.route
        if status.serve_profile_id:
            self.serve_profile_id = status.serve_profile_id
        if status.accelerator:
            self.accelerator = status.accelerator

    def _recover_sidecar(self) -> bool:
        if self.sidecar_recover is None:
            return False
        try:
            status = self.sidecar_recover()
        except Exception as exc:
            self.reason = f"managed llama.cpp sidecar recovery failed: {exc}"
            return False
        if not status.running:
            self.reason = status.degraded_reason or status.last_error or "managed llama.cpp sidecar recovery did not start the sidecar"
            return False
        self._apply_sidecar_status(status)
        return True

    def _post_chat_completion(self, payload: dict[str, Any]) -> Any:
        post_func = httpx.post if httpx.post is not _ORIGINAL_POST else self.client.post
        response = post_func(
            f"{self.api_base_url}/chat/completions",
            json=payload,
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()

    def _probe_models_endpoint(self) -> str | None:
        try:
            get_func = httpx.get if httpx.get is not _ORIGINAL_GET else self.client.get
            response = get_func(f"{self.api_base_url}/models", timeout=10.0)
            response.raise_for_status()
            data = response.json()
        except Exception as exc:
            return f"/v1/models unavailable: {exc}"
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            return "/v1/models returned invalid payload"
        return None

    def _probe_health_endpoint(self) -> str | None:
        last_reason = "health endpoint unavailable"
        get_func = httpx.get if httpx.get is not _ORIGINAL_GET else self.client.get
        for path in _HEALTH_PATHS:
            try:
                response = get_func(f"{server_origin(self.base_url)}{path}", timeout=10.0)
                response.raise_for_status()
            except Exception as exc:
                last_reason = f"{path} unavailable: {exc}"
                continue
            return None
        return last_reason

    def _chat_payload(self, prompt: str) -> dict[str, Any]:
        return self._chat_payload_from_messages([{"role": "user", "content": prompt}])

    def _chat_payload_from_messages(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
        }
        defaults = dict(self.generation_defaults)
        _copy_default(defaults, payload, "temperature")
        _copy_default(defaults, payload, "top_p")
        _copy_default(defaults, payload, "top_k")
        _copy_default(defaults, payload, "repeat_penalty")
        _copy_default(defaults, payload, "max_tokens")
        _copy_default(defaults, payload, "stop")
        _copy_default(defaults, payload, "chat_template_kwargs")
        return payload


class GenieXLLM(LlamaCppLLM):
    """The same chat surface served by GenieX, which differs in what it accepts and enforces."""

    def _apply_sidecar_status(self, status: LocalLLMSidecarStatus) -> None:
        # GenieX knows the model by its store name, not by the catalog id the status carries.
        served = self.model
        super()._apply_sidecar_status(status)
        self.model = served

    def _post_chat_completion(self, payload: dict[str, Any]) -> Any:
        # Streamed even though the caller wants one reply: GenieX stops generating for a
        # disconnected client only while streaming.
        request = {**payload, "stream": True, "stream_options": {"include_usage": True}}
        template = request.pop("chat_template_kwargs", None) or {}
        request["enable_think"] = bool(template.get("enable_thinking", False))
        if "repeat_penalty" in request:
            request["repetition_penalty"] = request.pop("repeat_penalty")
        response_format = request.pop("response_format", None)
        if response_format is not None:
            request["grammar_string"] = schema_grammar(response_format["schema"])
        stop = request.pop("stop", None) or []

        content: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        usage: dict[str, Any] = {}
        finished = False
        with self.client.stream(
            "POST",
            f"{self.api_base_url}/chat/completions",
            json=request,
            timeout=max(self.timeout, _GENIEX_READ_TIMEOUT_SECONDS),
        ) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                data = line.removeprefix("data:").strip()
                if not line.startswith("data:") or data == "[DONE]":
                    continue
                chunk = json.loads(data)
                if chunk.get("error"):
                    raise RuntimeError(f"GenieX failed during generation: {chunk['error']}")
                usage = chunk.get("usage") or usage
                for choice in chunk.get("choices") or []:
                    finished = finished or bool(choice.get("finish_reason"))
                    delta = choice.get("delta") or {}
                    content.append(delta.get("content") or "")
                    for part in delta.get("tool_calls") or []:
                        call = calls.setdefault(part.get("index", 0), {"name": "", "arguments": ""})
                        function = part.get("function") or {}
                        call["name"] += function.get("name") or ""
                        call["arguments"] += function.get("arguments") or ""
        if not finished:
            raise RuntimeError("GenieX ended the reply before finishing it")
        # GenieX silently drops the start of a prompt that does not fit, system prompt included.
        prompt_tokens = int(usage.get("prompt_tokens", 0))
        if prompt_tokens >= self.context_size:
            raise RuntimeError(
                f"the prompt is {prompt_tokens} tokens but the context holds {self.context_size}"
            )
        text = "".join(content)
        for marker in stop:
            text = text.split(marker, 1)[0]
        message: dict[str, Any] = {"content": text}
        if calls:
            message["tool_calls"] = [{"function": call} for _, call in sorted(calls.items())]
        return {"choices": [{"message": message}], "usage": usage}


def _grammar_safe_schema(schema: Any) -> Any:
    if isinstance(schema, dict):
        return {
            key: _grammar_safe_schema(value)
            for key, value in schema.items()
            if not (
                key in _REPETITION_BOUNDS
                and isinstance(value, int)
                and value >= _GRAMMAR_REPETITION_LIMIT
            )
        }
    if isinstance(schema, list):
        return [_grammar_safe_schema(item) for item in schema]
    return schema


def _copy_default(source: dict[str, Any], target: dict[str, Any], key: str) -> None:
    value = source.get(key)
    if value is not None:
        target[key] = value


def _chat_completion_text(data: Any) -> str:
    if not isinstance(data, dict):
        raise RuntimeError("llama.cpp chat completion returned invalid JSON payload")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise RuntimeError("llama.cpp chat completion returned no choices")
    first_choice = choices[0]
    if not isinstance(first_choice, dict):
        raise RuntimeError("llama.cpp chat completion returned invalid choice")
    message = first_choice.get("message")
    if isinstance(message, dict):
        content = message.get("content")
        if isinstance(content, str):
            return content
    text = first_choice.get("text")
    if isinstance(text, str):
        return text
    raise RuntimeError("llama.cpp chat completion returned no text")



