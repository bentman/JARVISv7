from __future__ import annotations

from pathlib import Path

from backend.app.actions.catalog import (
    MEMORY_RECORD_CONFIRM,
    MEMORY_RECORD_FORGET,
    PROVIDER_PROFILE_WRITE,
    CapabilityObservation,
)
from backend.app.artifacts import storage
from backend.app.artifacts.storage import (
    ACTION_LOG_ARCHIVE_NAME,
    ACTION_LOG_NAME,
    read_action_events,
)
from backend.app.services.capability_service import CapabilityService

READY = CapabilityObservation(
    memory_service_present=True,
    memory_curation_present=True,
    provider_store_present=True,
)


def service(evidence_dir: Path, **handlers) -> CapabilityService:
    return CapabilityService(
        observe=lambda: READY, handlers=handlers, evidence_dir=evidence_dir
    )


def confirm_arguments() -> dict:
    return {"fact_id": "fact-1", "expected_revision": 1}


def test_secret_arguments_are_masked_in_views_audit_and_the_durable_log(tmp_path: Path) -> None:
    instance = service(tmp_path, **{PROVIDER_PROFILE_WRITE: lambda args, op: {"ok": True}})

    view = instance.propose(
        capability_id=PROVIDER_PROFILE_WRITE,
        arguments={
            "name": "cloud",
            "kind": "openai",
            "endpoint": "https://api.openai.com/v1",
            "model": "gpt-4",
            "context_window": 8192,
            "timeout_seconds": 30,
            "api_key": "sk-do-not-leak-this-value",
        },
        proposed_by="operator",
        reason="operator added a provider profile",
    )

    raw = (tmp_path / ACTION_LOG_NAME).read_text(encoding="utf-8")
    assert "sk-do-not-leak-this-value" not in raw
    assert '"api_key": "***"' in raw
    assert view.arguments["api_key"] == "***"
    assert "sk-do-not-leak-this-value" not in str(instance.audit().records)


def test_an_approval_decision_is_recorded_durably(tmp_path: Path) -> None:
    instance = service(tmp_path, **{MEMORY_RECORD_FORGET: lambda args, op: {"ok": True}})
    parked = instance.propose(
        capability_id=MEMORY_RECORD_FORGET,
        arguments=confirm_arguments(),
        proposed_by="model",
        reason="the model proposed forgetting a fact",
    )

    instance.decide(proposal_id=parked.proposal_id, outcome="approved", decided_by="operator")

    kinds = [event["kind"] for event in read_action_events(tmp_path)]
    assert kinds.count("approval_record") == 1
    assert kinds.count("execution_result") == 1


def test_a_failing_evidence_sink_never_fails_an_action_that_already_ran(tmp_path: Path) -> None:
    unwritable = tmp_path / "log"
    unwritable.write_text("not a directory", encoding="utf-8")
    instance = service(unwritable, **{MEMORY_RECORD_CONFIRM: lambda args, op: {"ok": True}})

    view = instance.propose(
        capability_id=MEMORY_RECORD_CONFIRM,
        arguments=confirm_arguments(),
        proposed_by="operator",
        reason="operator confirmed the fact",
    )

    assert view.status == "success"
    assert len(instance.audit().records) == 3


def test_the_action_log_rotates_once_and_the_archive_stays_readable(
    tmp_path: Path, monkeypatch
) -> None:
    # Every governed action appends several records, so the log must be bounded; rotating
    # keeps the older evidence instead of truncating it.
    monkeypatch.setattr(storage, "ACTION_LOG_MAX_BYTES", 4096)
    instance = service(tmp_path, **{MEMORY_RECORD_CONFIRM: lambda args, op: {"ok": True}})

    for index in range(40):
        instance.propose(
            capability_id=MEMORY_RECORD_CONFIRM,
            arguments={"fact_id": f"fact-{index}", "expected_revision": 1},
            proposed_by="operator",
            reason="operator confirmed the fact",
        )

    assert (tmp_path / ACTION_LOG_ARCHIVE_NAME).is_file()
    assert (tmp_path / ACTION_LOG_NAME).stat().st_size <= storage.ACTION_LOG_MAX_BYTES
    events = read_action_events(tmp_path)
    # One archive is kept, so the reader still spans more than the live file alone and the
    # newest evidence is always present.
    assert len(events) > len(_read_log(tmp_path / ACTION_LOG_NAME))
    assert events[-3]["record"]["arguments"]["fact_id"] == "fact-39"
    assert [event["kind"] for event in events[-3:]] == [
        "action_proposal",
        "authorization_decision",
        "execution_result",
    ]


def _read_log(path: Path) -> list[str]:
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
