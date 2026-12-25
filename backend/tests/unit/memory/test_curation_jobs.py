from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from backend.app.memory.curation import CurationJob, CurationJobStatus, OperationStatus, StoreResult
from backend.app.memory.semantic import SemanticMemory

_LATER = "2099-01-01T00:00:00+00:00"


@pytest.fixture
def memory(tmp_path: Path) -> SemanticMemory:
    store = SemanticMemory(tmp_path / "memory.sqlite")
    assert store.update_policy(automatic_curation_enabled=True, expected_revision=1).status is OperationStatus.SUCCESS
    return store


def _enqueue(memory: SemanticMemory, session_id: str, artifact: str = "session.json") -> OperationStatus:
    return memory.enqueue_curation_job(session_id=session_id, artifact_ref=artifact, policy_revision=2).status


def _claim(memory: SemanticMemory, boot: str = "boot", at: str | None = None) -> StoreResult[CurationJob]:
    return memory.claim_curation_job(
        worker_id=boot, boot_id=boot, max_attempts=3, lease_seconds=120, claimed_at=at
    )


def _claimed(memory: SemanticMemory, boot: str = "boot", at: str | None = None) -> tuple[str, str]:
    job = _claim(memory, boot, at).value
    assert job is not None and job.claim_token is not None
    assert job.status is CurationJobStatus.PROCESSING
    return job.session_id, job.claim_token


def test_a_session_is_queued_once_and_retried_until_attempts_run_out(memory: SemanticMemory) -> None:
    assert _enqueue(memory, "session-1") is OperationStatus.SUCCESS
    assert _enqueue(memory, "session-1") is OperationStatus.NO_CHANGE
    assert _enqueue(memory, "session-1", "different.json") is OperationStatus.CONFLICT

    for attempt in (1, 2, 3):
        session_id, token = _claimed(memory, at=_LATER.replace("2099", str(2098 + attempt)))
        failed = memory.fail_curation_job(
            session_id=session_id, lease_token=token, boot_id="boot", reason="processor_error", error="broken"
        ).value
        assert failed is not None
        assert failed.attempt_count == attempt
        assert failed.status is (CurationJobStatus.RETRY_WAIT if attempt < 3 else CurationJobStatus.FAILED)
    assert _claim(memory, at="2199-01-01T00:00:00+00:00").status is OperationStatus.NOT_FOUND


def test_only_one_worker_gets_a_job(memory: SemanticMemory) -> None:
    _enqueue(memory, "session-1")

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = {result.status for result in pool.map(lambda boot: _claim(memory, boot), ("one", "two"))}

    assert statuses == {OperationStatus.SUCCESS, OperationStatus.NOT_FOUND}


def test_a_job_interrupted_by_a_restart_is_run_again_and_the_old_run_ignored(memory: SemanticMemory) -> None:
    _enqueue(memory, "session-1")
    session_id, old_token = _claimed(memory, "old-boot")
    assert memory.list_curation_jobs(max_attempts=3).value == ()

    assert memory.recover_stale_curation_jobs(current_boot_id="new-boot").value == 1
    _, new_token = _claimed(memory, "new-boot")

    late = memory.complete_curation_job(session_id=session_id, lease_token=old_token, boot_id="old-boot", reason="late")
    assert late.status is OperationStatus.CONFLICT
    unchanged = memory.read_curation_job(session_id).value
    assert unchanged is not None and unchanged.last_result_reason != "late"
    done = memory.complete_curation_job(session_id=session_id, lease_token=new_token, boot_id="new-boot").value
    assert done is not None and done.status is CurationJobStatus.SUCCEEDED


def test_a_finished_job_reports_what_it_did(memory: SemanticMemory) -> None:
    _enqueue(memory, "session-1")
    session_id, token = _claimed(memory)

    def complete(proposed: int) -> StoreResult[CurationJob]:
        return memory.complete_curation_job(
            session_id=session_id, lease_token=token, boot_id="boot", reason="reviewed",
            candidates_proposed=proposed, candidates_rejected=1, pending_review_created=2, duplicate_noops=1,
        )

    assert complete(4).status is OperationStatus.INVALID
    done = complete(3).value
    assert done is not None
    assert done.status is CurationJobStatus.SUCCEEDED
    assert done.last_result_reason == "reviewed"
    assert (
        done.result_candidates_proposed,
        done.result_candidates_rejected,
        done.result_pending_review_created,
        done.result_duplicate_noops,
    ) == (3, 1, 2, 1)


def test_turning_automatic_memory_off_cancels_every_job(memory: SemanticMemory) -> None:
    for name in ("waiting", "running"):
        _enqueue(memory, name)
    session_id, token = _claimed(memory)

    memory.update_policy(automatic_curation_enabled=False, expected_revision=2)
    memory.complete_curation_job(session_id=session_id, lease_token=token, boot_id="boot")

    jobs = memory.list_curation_jobs(max_attempts=4, include_terminal=True).value
    assert jobs is not None
    assert [job.status for job in jobs] == [CurationJobStatus.CANCELLED] * 2
