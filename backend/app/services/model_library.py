"""Which local model the operator chose, and how it is served."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from backend.app.core.capabilities import HardwareProfile
from backend.app.core.settings import Settings, load_settings
from backend.app.hardware.llama_runtime import (
    MemoryEstimate,
    draft_methods,
    host_servers,
    memory_estimate,
    memory_fit,
    uses_cuda,
)
from backend.app.models.drafters import (
    NO_DRAFTER,
    Drafter,
    known_drafters,
    ranked,
    recommended_drafter,
    selected_drafter,
)
from backend.app.models.geniex_store import stored_model
from backend.app.models.library import (
    LocalModel,
    ModelSettingsError,
    generation_settings,
    launch_settings,
    list_local_models,
    resolve_settings,
    validate_overrides,
)
from backend.app.models.llm_profiles import LLMServeProfileResolution
from backend.app.models.llm_selection import select_llm_model
from backend.app.services.llm_provider_profiles import LLMProviderProfileStore
from backend.app.services.local_llm_sidecar import DRAFTER_MIN_CONTEXT, fit_flags

# Settings the server reads when it starts; every other one applies to the next reply.
_LAUNCH_SETTINGS = {
    "context_size": "ctx_size",
    "gpu_layers": "gpu_layers",
    "cache_type": "cache_type_k",
    "drafter": "drafter",
}


@dataclass(frozen=True, slots=True)
class ModelChoice:
    model: LocalModel | None
    note: str | None = None


@dataclass(frozen=True, slots=True)
class DrafterChoice:
    """One way to serve a model: with a drafter, or None for the model alone."""

    drafter: Drafter | None
    recommended: bool
    active: bool
    memory: MemoryEstimate | None


class ModelLibrary:
    def __init__(self, store: LLMProviderProfileStore, settings: Settings | None = None) -> None:
        self._store = store
        self._settings = settings or load_settings()

    @property
    def fixed_by_environment(self) -> bool:
        """`LLM_MODEL_ID` in `.env` overrides the operator's choice here."""
        return bool((self._settings.llm_model_id or "").strip())

    def models(self) -> list[LocalModel]:
        return list_local_models()

    def model(self, model_id: str) -> LocalModel:
        for model in self.models():
            if model.model_id == model_id:
                return model
        raise ModelSettingsError(f"model is not on this computer: {model_id}")

    def choice(self) -> ModelChoice:
        """The operator's model, or None with a reason when the standard model has to answer."""
        chosen = None if self.fixed_by_environment else self._store.chosen_model()
        if chosen is None:
            return ModelChoice(None)
        try:
            return ModelChoice(self.model(chosen))
        except ModelSettingsError as exc:
            return ModelChoice(None, f"{exc}; using the standard model")

    def selected_id(self, profile: HardwareProfile) -> str:
        chosen = self.choice().model
        return chosen.model_id if chosen else select_llm_model(profile, settings=self._settings)

    def choose(self, model_id: str, profile: HardwareProfile) -> str:
        if self.fixed_by_environment:
            raise ModelSettingsError("LLM_MODEL_ID in .env sets the model; clear it to choose one here")
        if not self.model(model_id).installed:
            raise ModelSettingsError(f"model is not downloaded: {model_id}")
        standard = select_llm_model(profile, settings=self._settings)
        self._store.choose_model(None if model_id == standard else model_id)
        return model_id

    def overrides(self, model_id: str) -> dict[str, Any]:
        return self._store.model_settings(model_id)

    def save_settings(self, model_id: str, settings: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Replace the operator's settings; also says whether the server must restart to use them."""
        model = self.model(model_id)
        cleaned = validate_overrides(model, settings)
        if "drafter" in cleaned:
            chosen = selected_drafter(model, cleaned["drafter"])
            if chosen is None and cleaned["drafter"] != NO_DRAFTER:
                raise ModelSettingsError(f"drafter is not downloaded: {cleaned['drafter']}")
            if chosen == selected_drafter(model, None):
                # The usual drafter stays automatic, so a better one can replace it later.
                del cleaned["drafter"]
        previous = self.overrides(model_id)
        self._store.save_model_settings(model_id, cleaned)
        return cleaned, any(previous.get(key) != cleaned.get(key) for key in _LAUNCH_SETTINGS)

    def generation(self, model_id: str) -> dict[str, Any]:
        model = self.model(model_id)
        return generation_settings(model, resolve_settings(model, self.overrides(model_id)))

    def configure(self, resolution: LLMServeProfileResolution) -> LLMServeProfileResolution:
        model = self.model(resolution.model_id)
        settings = resolve_settings(model, self.overrides(model.model_id))
        return replace(
            resolution,
            launch=launch_settings(model, settings, resolution.launch),
            generation_defaults=generation_settings(model, settings),
            drafter=self.drafter(model) if resolution.accelerator == "gpu.cuda" and resolution.server == "llama" else None,
            fixed_launch=frozenset(
                option for key, option in _LAUNCH_SETTINGS.items() if key in settings.overrides
            ),
        )

    @staticmethod
    def uses_drafters(profile: HardwareProfile) -> bool:
        """A drafter pays off only beside its model on a GPU."""
        return uses_cuda(profile) and bool(draft_methods())

    def drafter(self, model: LocalModel) -> Drafter | None:
        """The drafter this model starts with next."""
        drafter = selected_drafter(model, self.overrides(model.model_id).get("drafter"))
        return drafter if drafter and drafter.option in draft_methods() else None

    def drafter_choices(
        self, model: LocalModel, profile: HardwareProfile, published: list[Drafter]
    ) -> list[DrafterChoice]:
        """The model alone, then each drafter it can use, with the memory every choice takes."""
        methods = draft_methods()
        drafters = [item for item in ranked([*known_drafters(model), *published]) if item.option in methods]
        recommended, active = recommended_drafter(drafters), self.drafter(model)
        return [
            DrafterChoice(
                drafter=drafter,
                recommended=drafter is not None and drafter is recommended,
                active=(drafter.drafter_id if drafter else None) == (active.drafter_id if active else None),
                memory=self._memory(model, profile, drafter),
            )
            for drafter in (None, *drafters)
        ]

    def _memory(
        self, model: LocalModel, profile: HardwareProfile, drafter: Drafter | None
    ) -> MemoryEstimate | None:
        served = next(
            (
                item
                for item in model.entry.config["serve_profiles"].values()
                if (item["os"], item["arch"], item["accelerator"], item.get("command"))
                == (profile.os_name, profile.arch, "gpu.cuda", "llama")
            ),
            None,
        )
        if served is None or not model.files:
            return None
        settings = resolve_settings(model, self.overrides(model.model_id))
        launch = launch_settings(model, settings, served["launch"])
        context = int(launch["ctx_size"])
        estimate = memory_estimate(
            model.files[0],
            [*fit_flags(launch), "--gpu-layers", str(launch["gpu_layers"])],
            context,
            fixed_context="context_size" in settings.overrides,
            extra_gpu_bytes=drafter.memory_bytes if drafter else 0,
            gpu_total_bytes=int((profile.gpu_vram_gb or 0) * 1024**3),
        )
        if estimate and drafter and estimate.context < min(context, DRAFTER_MIN_CONTEXT):
            return replace(estimate, fits=False)
        return estimate

    @staticmethod
    def fit(model: LocalModel, profile: HardwareProfile) -> str:
        if "geniex" in host_servers(profile) and stored_model(model.entry) is not None:
            return "npu"
        return memory_fit(profile, model.size_bytes)
