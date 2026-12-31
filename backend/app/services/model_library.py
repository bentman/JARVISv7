"""Which local model the operator chose, and how it is served."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from backend.app.core.capabilities import HardwareProfile
from backend.app.core.settings import Settings, load_settings
from backend.app.hardware.llama_runtime import (
    MemoryEstimate,
    context_sizes,
    draft_methods,
    host_servers,
    memory_estimate,
    memory_fit,
    split_context,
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
    default_model_id,
    generation_settings,
    launch_settings,
    list_local_models,
    resolve_settings,
    validate_overrides,
)
from backend.app.models.llm_profiles import LLMServeProfileResolution, launch_options
from backend.app.services.local_llm_sidecar import DRAFTER_MIN_CONTEXT, fit_flags
from backend.app.services.secret_store import SecretStore

# Settings the server reads when it starts; every other one applies to the next reply.
_LAUNCH_SETTINGS = {
    "context_size": "ctx_size",
    "gpu_layers": "gpu_layers",
    "cache_type": "cache_type_k",
    "drafter": "drafter",
    "moe_mode": "moe_mode",
    "moe_cache_mib": "moe_cache_mib",
    "moe_cache_cpu_share": "moe_cache_cpu_share",
    "n_cpu_moe": "n_cpu_moe",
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
    def __init__(self, store: SecretStore, settings: Settings | None = None) -> None:
        self._store = store
        self._settings = settings or load_settings()

    def models(self) -> list[LocalModel]:
        return list_local_models()

    def model(self, model_id: str) -> LocalModel:
        for model in self.models():
            if model.model_id == model_id:
                return model
        raise ModelSettingsError(f"model is not on this computer: {model_id}")

    def choice(self) -> ModelChoice:
        """The model to serve: the operator's, else the default.

        The note says why it is not the operator's, and the model is None when neither is here.
        """
        note = None
        if chosen := self._store.chosen_model():
            try:
                return ModelChoice(self.model(chosen))
            except ModelSettingsError as exc:
                note = f"{exc}; using the default model"
        try:
            return ModelChoice(self.model(default_model_id()), note)
        except ModelSettingsError:
            missing = (
                f"the default model {default_model_id()} is not downloaded; "
                "run scripts/ensure_models.py --family llm"
            )
            return ModelChoice(None, f"{note}; {missing}" if note else missing)

    def selected_id(self) -> str:
        model = self.choice().model
        return model.model_id if model else default_model_id()

    def choose(self, model_id: str) -> str:
        self.model(model_id)
        # The default is not stored, so a changed default reaches whoever never chose another.
        self._store.choose_model(None if model_id == default_model_id() else model_id)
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
            drafter=self.drafter(model) if resolution.accelerator in {"gpu.cuda", "gpu.opencl"} and resolution.server == "llama" else None,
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
        settings = resolve_settings(model, self.overrides(model.model_id))
        if not uses_cuda(profile):
            model_max = (model.details.context_length if model.details else None) or 8192
            ram_budget = int((profile.memory_total_gb or 16) * 0.75 * 1024**3)
            arch = (model.details.architecture if model.details else "").lower()
            kv_per_tok = 40 * 1024 if any(a in arch for a in ("qwen35", "gemma4")) else 160 * 1024
            base_bytes = int(model.size_bytes * 1.15)
            extra_gpu_bytes = drafter.memory_bytes if drafter else 0
            candidates = sorted(set(context_sizes(model_max)) | {4096}, reverse=True)
            auto_ctx = candidates[-1]
            for ctx in candidates:
                if base_bytes + ctx * kv_per_tok + extra_gpu_bytes <= ram_budget:
                    auto_ctx = ctx
                    break
            fixed_ctx = settings.overrides.get("context_size")
            chosen = int(fixed_ctx) if isinstance(fixed_ctx, int) and fixed_ctx > 0 else auto_ctx
            kv_bytes = chosen * kv_per_tok
            need = base_bytes + kv_bytes + extra_gpu_bytes
            fits = need <= ram_budget
            shared_accel = (profile.gpu_available or profile.npu_available) and fits
            return MemoryEstimate(
                gpu_bytes=need if shared_accel else 0,
                ram_bytes=0 if shared_accel else need,
                context=chosen,
                fits=fits,
                auto_context=auto_ctx,
                drafter_bytes=extra_gpu_bytes,
                kv_bytes=kv_bytes,
            )
        launch = launch_settings(model, settings, launch_options("cuda", profile))
        context = int(launch["ctx_size"])
        fixed_context = "context_size" in settings.overrides
        extra_gpu_bytes = drafter.memory_bytes if drafter else 0
        gpu_total_bytes = int((profile.gpu_vram_gb or 0) * 1024**3)
        is_moe = bool(model.details and model.details.expert_count)
        explicit_cpu_moe = bool(launch.get("cpu_moe"))
        estimate = memory_estimate(
            model.files[0],
            [*fit_flags(launch), "--gpu-layers", str(launch["gpu_layers"])],
            context,
            fixed_context=fixed_context,
            extra_gpu_bytes=extra_gpu_bytes,
            gpu_total_bytes=gpu_total_bytes,
            cpu_moe=explicit_cpu_moe,
        )
        if (
            is_moe
            and not explicit_cpu_moe
            and settings.overrides.get("moe_mode") != "gpu"
            and (estimate is None or not estimate.fits)
        ):
            moe_context = context if fixed_context else split_context(model.files[0], context)
            moe_estimate = memory_estimate(
                model.files[0],
                [*fit_flags(launch), "--gpu-layers", str(launch["gpu_layers"])],
                moe_context,
                fixed_context=fixed_context,
                extra_gpu_bytes=extra_gpu_bytes,
                gpu_total_bytes=gpu_total_bytes,
                cpu_moe=True,
            )
            if moe_estimate is not None:
                estimate = moe_estimate
        auto_context = estimate.context if estimate else None
        if fixed_context and estimate is not None:
            auto_launch = launch_settings(model, resolve_settings(model, {k: v for k, v in settings.overrides.items() if k != "context_size"}), launch_options("cuda", profile))
            auto_est = memory_estimate(
                model.files[0],
                [*fit_flags(auto_launch), "--gpu-layers", str(auto_launch["gpu_layers"])],
                int(auto_launch["ctx_size"]),
                fixed_context=False,
                extra_gpu_bytes=extra_gpu_bytes,
                gpu_total_bytes=gpu_total_bytes,
                cpu_moe=explicit_cpu_moe,
            )
            if auto_est is not None:
                auto_context = auto_est.context
        if estimate is not None:
            estimate = replace(estimate, auto_context=auto_context, drafter_bytes=extra_gpu_bytes)
        if estimate and drafter and estimate.context < min(context or estimate.context, DRAFTER_MIN_CONTEXT):
            return replace(estimate, fits=False)
        return estimate

    @staticmethod
    def fit(model: LocalModel, profile: HardwareProfile) -> str:
        if "geniex" in host_servers(profile) and stored_model(model.entry) is not None:
            return "npu"
        return memory_fit(profile, model.size_bytes, is_moe=bool(model.details and model.details.expert_count))
