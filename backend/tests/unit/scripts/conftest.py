from __future__ import annotations

import pytest
from backend.app.core.capabilities import CapabilityFlags, FullCapabilityReport, HardwareProfile
from backend.app.hardware.preflight import PreflightResult
from backend.app.services.startup_context import StartupContext


@pytest.fixture
def context() -> StartupContext:
    """What startup detects on a ready computer."""
    profile = HardwareProfile(os_name="windows", arch="amd64", profile_id="profile-test")
    return StartupContext(
        report=FullCapabilityReport(profile=profile, flags=CapabilityFlags(supports_local_stt=True)),
        profile=profile,
        extras=["hw-cpu-base"],
        preflight=PreflightResult(tokens=["import:onnxruntime"], dll_discovery_log=[], probe_errors={}),
        readiness={name: ("cpu", True, f"{name} ready") for name in ("stt", "tts", "llm", "wake")},
    )
