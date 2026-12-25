from __future__ import annotations

import pytest
from backend.app.core.capabilities import HardwareProfile
from backend.app.core.settings import Settings
from backend.app.models.catalog import ModelCatalogError, load_catalog
from backend.app.models.llm_selection import select_llm_model

LARGE, PORTABLE = "assistant-qwen3-8b-q5-balanced", "assistant-qwen3-4b-q4-portable"


@pytest.mark.parametrize(
    ("hardware", "expected"),
    [
        ({"arch": "amd64", "gpu_vendor": "nvidia", "cuda_available": True}, LARGE),
        ({"arch": "amd64", "gpu_vendor": "nvidia", "gpu_available": True}, PORTABLE),
        ({"arch": "amd64", "gpu_vendor": "amd", "gpu_available": True}, PORTABLE),
        ({"arch": "arm64", "npu_vendor": "qualcomm", "npu_available": True}, PORTABLE),
        ({"arch": "amd64"}, PORTABLE),
    ],
    ids=["cuda", "nvidia-without-cuda", "amd-gpu", "qualcomm-npu", "cpu"],
)
def test_the_hardware_picks_a_shipped_model_unless_the_user_named_one(hardware: dict, expected: str) -> None:
    profile = HardwareProfile(**hardware)
    other = PORTABLE if expected == LARGE else LARGE

    assert select_llm_model(profile, settings=Settings()) == expected
    assert select_llm_model(profile, settings=Settings(llm_model_id=f" {other} ")) == other
    with pytest.raises(ModelCatalogError, match="missing-model"):
        select_llm_model(profile, settings=Settings(llm_model_id="missing-model"))


def test_shipped_models_answer_without_thinking_and_stop_at_the_next_turn() -> None:
    models = load_catalog("llm")["models"]

    assert {LARGE, PORTABLE} <= set(models)
    for model in models.values():
        defaults = model["generation_defaults"]
        assert defaults["chat_template_kwargs"] == {"enable_thinking": False}
        assert {"\nUser:", "\nAssistant:"} <= set(defaults["stop"])
