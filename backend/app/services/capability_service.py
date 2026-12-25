from __future__ import annotations

import json
import threading
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar
from uuid import uuid4

from backend.app.actions.boundaries import (
    ActionCancelledError,
    ActionOperation,
    ExecutionBoundary,
    bound_result,
    bounded_deadline,
    run_bounded,
)
from backend.app.actions.catalog import (
    AgentCapabilityRecord,
    CapabilityObservation,
    build_descriptors,
)
from backend.app.actions.contracts import (
    ActionCancellationRecord,
    ApprovalAuditRecord,
    ApprovalOutcome,
    AuthorizationContext,
    AuthorizationDecision,
    CapabilityDescriptor,
    CapabilityRegistry,
    ExecutionResultRecord,
    ExecutionStatus,
    ModelActionProposal,
    capability_title,
)
from backend.app.actions.sessions import SessionCallOutcomeUnknownError
from backend.app.artifacts.storage import append_action_event

CapabilityHandler = Callable[[dict[str, Any], ActionOperation], dict[str, Any]]
T = TypeVar("T")

MAX_PENDING = 8
PENDING_TTL_S = 300.0
MAX_AUDIT_RECORDS = 100
MAX_ARGUMENT_BYTES = 8_000
SECRET_MASK = "***"
SECRET_ARGUMENT_KEYS = frozenset({"api_key", "tavily_api_key", "secret", "token", "password"})
SECRET_FIELD_KEYS = frozenset({"TAVILY_API_KEY"})

DEFAULT_BOUNDARY = ExecutionBoundary(
    storage_roots=(), timeout_ms=30_000, cancellable=False, max_result_bytes=16_000
)


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(slots=True)
class CapabilityServiceError(Exception):
    status_code: int
    error: str
    message: str

    def detail(self) -> dict[str, str]:
        return {"error": self.error, "message": self.message}


@dataclass(frozen=True, slots=True)
class CapabilityView:
    capability_id: str
    effect_class: str
    readiness: str
    availability: str
    authorization_rule: str
    approval_mode: str
    execution_owner: str
    unavailable_explanation: str
    input_schema: dict[str, Any]
    result_schema: dict[str, Any]
    timeout_policy: dict[str, Any]
    cancellation_policy: dict[str, Any]
    executable: bool
    label: str = ""


@dataclass(frozen=True, slots=True)
class CapabilityCatalogView:
    capabilities: list[CapabilityView] = field(default_factory=list)
    problems: list[dict[str, str]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ActionProposalView:
    proposal_id: str
    capability_id: str
    status: str
    outcome: str
    reason: str
    arguments: dict[str, Any]
    approval_id: str | None = None
    expires_at: str | None = None
    execution: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class PendingApprovalView:
    proposal_id: str
    capability_id: str
    approval_id: str
    arguments: dict[str, Any]
    reason: str
    expires_at: str | None
    # "actions" for a proposal made through the actions API, "conversation" for one a turn
    # asked the user about; a conversation approval is settled by a turn, so it has no expiry.
    origin: str = "actions"
    label: str = ""
    proposed_by: str = "operator"


@dataclass(frozen=True, slots=True)
class ActionAuditView:
    records: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class _PendingProposal:
    proposal: ModelActionProposal
    decision: AuthorizationDecision
    created_at: float
    expires_at: str
    definition_claim: dict[str, Any] = field(default_factory=dict)
    decided: bool = False
    status: str = "awaiting_approval"
    execution: dict[str, Any] | None = None


@dataclass(slots=True)
class _HeldTurnApproval:
    """An approval a conversation turn asked the user for, held by the turn engine.

    `settle(proposal_id, approved)` answers it through a conversation turn, so the decision
    and its result read the same whether it came from a reply, the conversation card, or a panel.
    """

    proposal: ModelActionProposal
    approval_id: str
    label: str
    settle: Callable[[str, bool], Any]


_TURN_EVIDENCE_KINDS: dict[type, str] = {
    ModelActionProposal: "action_proposal",
    AuthorizationDecision: "authorization_decision",
    ApprovalAuditRecord: "approval_record",
    ActionCancellationRecord: "action_cancellation",
}


class CapabilityService:
    def __init__(
        self,
        *,
        observe: Callable[[], CapabilityObservation],
        handlers: dict[str, CapabilityHandler] | None = None,
        on_event: Callable[[str, dict[str, object]], None] | None = None,
        evidence_dir: Path | None = None,
    ) -> None:
        self._observe = observe
        self._handlers = dict(handlers or {})
        self._on_event = on_event
        self._evidence_dir = evidence_dir
        self._lock = threading.RLock()
        self._registry = CapabilityRegistry()
        self._pending: dict[str, _PendingProposal] = {}
        self._held: dict[str, _HeldTurnApproval] = {}
        self._audit: deque[dict[str, Any]] = deque(maxlen=MAX_AUDIT_RECORDS)
        self._active: dict[str, ActionOperation] = {}
        self._extension_bindings: (
            Callable[[], list[tuple[CapabilityDescriptor, CapabilityHandler | None]]] | None
        ) = None
        self._handler_providers: list[Callable[[], dict[str, CapabilityHandler]]] = []
        self._problems: list[dict[str, str]] = []
        self._contexts: dict[str, AuthorizationContext] = {}
        self.refresh()

    def bind_extensions(
        self, provider: Callable[[], list[tuple[CapabilityDescriptor, CapabilityHandler | None]]]
    ) -> None:
        self._extension_bindings = provider
        self.refresh()

    def bind_handler_provider(
        self, provider: Callable[[], dict[str, CapabilityHandler]]
    ) -> None:
        """Bind executors for descriptors another source already owns.

        The provider is re-read on every refresh, so a capability whose descriptor is rebuilt
        from live observation cannot end up served without its executor.
        """
        self._handler_providers.append(provider)
        self.refresh()

    def handler(self, capability_id: str) -> CapabilityHandler | None:
        with self._lock:
            return self._handlers.get(capability_id)

    def refresh(self) -> None:
        registry = CapabilityRegistry()
        observation = self._observe()
        problems: list[dict[str, str]] = [
            {"capability_id": capability_id, "reason": reason}
            for capability_id, reason in observation.agent_errors
        ]
        bindings = self._extension_bindings() if self._extension_bindings else []
        descriptors = [*build_descriptors(observation), *(item for item, _ in bindings)]
        for descriptor in descriptors:
            # One malformed descriptor must not take the whole governed loop offline; it is
            # reported in the catalog instead of hidden.
            try:
                registry.register(descriptor)
            except Exception as exc:
                problems.append(
                    {"capability_id": descriptor.capability_id, "reason": handler_error(exc)}
                )
        provided: dict[str, CapabilityHandler] = {}
        for provider in self._handler_providers:
            with suppress(Exception):
                provided.update(provider())
        with self._lock:
            for descriptor, handler in bindings:
                if handler is not None:
                    self._handlers[descriptor.capability_id] = handler
            self._handlers.update(provided)
            self._registry = registry
            self._problems = problems
            self._evict_expired()

    def descriptor(self, capability_id: str) -> CapabilityDescriptor | None:
        with self._lock:
            return self._registry.get(capability_id)

    def catalog(self) -> CapabilityCatalogView:
        self.refresh()
        with self._lock:
            descriptors = [self._registry.get(row["capability_id"]) for row in self._registry.snapshot()]
            problems = sorted(self._problems, key=lambda item: item["capability_id"])
        return CapabilityCatalogView(
            capabilities=[self._view(descriptor) for descriptor in descriptors if descriptor],
            problems=problems,
        )

    def authorize_turn(
        self, proposal: ModelActionProposal, context: AuthorizationContext
    ) -> AuthorizationDecision:
        with self._lock:
            return self._registry.authorize(proposal, context)

    def execute_authorized(
        self,
        proposal: ModelActionProposal,
        context: AuthorizationContext,
        *,
        definition_claim: dict[str, Any] | None = None,
        interactive_input_allowed: bool = False,
    ) -> tuple[AuthorizationDecision | None, ExecutionResultRecord]:
        """Run a proposal a conversation turn already authorized.

        The turn engine owns proposal identity, conversational approval, and turn-artifact
        evidence; this re-runs the approval ladder against current state and executes through
        the same path the operator API uses. A turn must still answer even when the
        capability has gone away, so state changes return a failure record rather than raising.
        """
        self.refresh()
        descriptor = self.descriptor(proposal.capability_id)
        if descriptor is None:
            return None, self._turn_failure(proposal, "capability is no longer registered")
        if definition_claim is not None:
            current = dict(descriptor.metadata_claims.get("definition", {}))
            if current != definition_claim:
                return None, self._turn_failure(
                    proposal, "extension changed after approval; propose the action again"
                )
        with self._lock:
            decision = self._registry.authorize(proposal, context)
        if decision.outcome != "allowed":
            return decision, self._turn_failure(proposal, decision.reason)
        return decision, self._run(
            proposal, descriptor, interactive_input_allowed=interactive_input_allowed,
            context=context,
        )

    def _turn_failure(self, proposal: ModelActionProposal, error: str) -> ExecutionResultRecord:
        now = utc_now_iso()
        record = ExecutionResultRecord(
            proposal_id=proposal.proposal_id,
            capability_id=proposal.capability_id,
            status="failure",
            result={},
            started_at=now,
            completed_at=now,
            error=error,
        )
        self._record("execution_result", record, proposal.capability_id)
        return record

    def propose(
        self,
        *,
        capability_id: str,
        arguments: dict[str, Any],
        proposed_by: str,
        reason: str,
        caller: str = "actions_api",
        session_id: str = "api",
        turn_id: str | None = None,
    ) -> ActionProposalView:
        self.refresh()
        descriptor = self.descriptor(capability_id)
        if descriptor is None:
            raise CapabilityServiceError(404, "unknown_capability", "capability is not registered")
        if descriptor.approval_mode == "turn_boundary":
            raise CapabilityServiceError(
                409,
                "turn_boundary_capability",
                "this capability is proposed and executed inside a conversation turn",
            )
        if _argument_bytes(arguments) > MAX_ARGUMENT_BYTES:
            raise CapabilityServiceError(
                413, "arguments_too_large", "action arguments exceed the accepted size"
            )

        proposal_id = uuid4().hex
        proposal = ModelActionProposal(
            proposal_id=proposal_id,
            capability_id=capability_id,
            arguments=dict(arguments),
            proposed_by=proposed_by,
            reason=reason,
        )
        context = AuthorizationContext(
            session_id=session_id, turn_id=turn_id or f"api:{proposal_id}", caller=caller
        )
        with self._lock:
            self._contexts[proposal_id] = context
            decision = self._registry.authorize(proposal, context)
        self._record("action_proposal", proposal, capability_id)
        self._record("authorization_decision", decision, capability_id)

        if decision.outcome == "approval_required":
            # Only a parked proposal needs its context later; eviction owns it from here.
            return self._park(proposal, decision)
        try:
            if decision.outcome == "denied":
                return self._view_proposal(proposal, decision, status="denied")
            return self._execute(proposal, descriptor, decision)
        finally:
            with self._lock:
                self._contexts.pop(proposal_id, None)

    def invoke_operator_capability(
        self,
        *,
        capability_id: str,
        arguments: dict[str, Any],
        proposed_by: str = "operator",
        reason: str,
    ) -> ActionProposalView:
        """Authorize and execute one capability on the operator's own already-specified
        request, through the same handler-dispatch (`_execute`/`_run`) a model proposal
        uses once approved - not the standalone `execute_operator_action`, which calls a
        caller-supplied callable directly and so cannot give a capability access to its
        own `ActionOperation` (cancellation, boundary, elicitation routing) the way
        extension invocation needs.

        Mirrors `propose()` exactly except the `AuthorizationContext` carries
        `operator_approved=True`: a clear, specific operator request is its own
        authorization, so a `requires_approval`
        capability the operator invoked directly - through a dedicated Invoke path, not
        the generic propose/park surface - executes immediately instead of parking for a
        second decision on a request the operator already made. A capability that is
        still refused outright (disabled, unavailable, invalid arguments, an explicit
        `deny` rule) reports `denied` without executing, exactly as `propose()` already
        does for those same outcomes - `operator_approved` only ever removes the
        `approval_required` outcome, never the `denied` one.
        """
        self.refresh()
        descriptor = self.descriptor(capability_id)
        if descriptor is None:
            raise CapabilityServiceError(404, "unknown_capability", "capability is not registered")
        if descriptor.approval_mode == "turn_boundary":
            raise CapabilityServiceError(
                409,
                "turn_boundary_capability",
                "this capability is proposed and executed inside a conversation turn",
            )
        if _argument_bytes(arguments) > MAX_ARGUMENT_BYTES:
            raise CapabilityServiceError(
                413, "arguments_too_large", "action arguments exceed the accepted size"
            )

        proposal_id = uuid4().hex
        proposal = ModelActionProposal(
            proposal_id=proposal_id,
            capability_id=capability_id,
            arguments=dict(arguments),
            proposed_by=proposed_by,
            reason=reason,
        )
        approval_id = uuid4().hex
        context = AuthorizationContext(
            session_id="api",
            turn_id=f"api:{proposal_id}",
            caller="operator_api",
            operator_approved=True,
            approval_id=approval_id,
        )
        with self._lock:
            decision = self._registry.authorize(proposal, context)
        self._record("action_proposal", proposal, capability_id)
        self._record("authorization_decision", decision, capability_id)
        if decision.outcome != "allowed":
            return self._view_proposal(proposal, decision, status="denied")
        if descriptor.authorization_rule == "requires_approval":
            self._record(
                "approval_record",
                ApprovalAuditRecord(
                    approval_id=approval_id,
                    proposal_id=proposal_id,
                    capability_id=capability_id,
                    outcome="approved",
                    decided_by="operator_api",
                    decided_at=utc_now_iso(),
                    reason=reason,
                ),
                capability_id,
            )
        return self._execute(proposal, descriptor, decision)

    def hold_turn_approval(
        self,
        proposal: ModelActionProposal,
        approval_id: str,
        *,
        label: str,
        settle: Callable[[str, bool], Any],
    ) -> None:
        """List an approval a conversation turn is waiting on in the shared pending inbox."""
        with self._lock:
            self._held[proposal.proposal_id] = _HeldTurnApproval(proposal, approval_id, label, settle)

    def release_turn_approval(self, proposal_id: str) -> None:
        with self._lock:
            self._held.pop(proposal_id, None)

    def record_turn_evidence(self, record: Any) -> None:
        """Mirror a turn's governance record into the shared action audit."""
        kind = _TURN_EVIDENCE_KINDS.get(type(record))
        if kind is not None:
            self._record(kind, record, record.capability_id)

    def _settle_held(self, held: _HeldTurnApproval, approved: bool) -> ActionProposalView:
        proposal = held.proposal
        try:
            held.settle(proposal.proposal_id, approved)
        except LookupError as exc:
            raise CapabilityServiceError(
                409, "already_decided", "this action was already settled in the conversation"
            ) from exc
        except RuntimeError as exc:
            with self._lock:
                self._held.setdefault(proposal.proposal_id, held)
            raise CapabilityServiceError(
                409, "conversation_busy", "the conversation is answering a turn; try again when it finishes"
            ) from exc
        with self._lock:
            execution = next(
                (
                    record["record"] for record in reversed(self._audit)
                    if record.get("proposal_id") == proposal.proposal_id and record["kind"] == "execution_result"
                ),
                None,
            )
        status = execution["status"] if execution else ("success" if approved else "denied")
        return ActionProposalView(
            proposal_id=proposal.proposal_id,
            capability_id=proposal.capability_id,
            status=status,
            outcome="allowed" if approved else "denied",
            reason="settled in the conversation",
            arguments=mask_arguments(proposal.capability_id, proposal.arguments),
            approval_id=held.approval_id,
            execution=execution,
        )

    def decide(
        self,
        *,
        proposal_id: str,
        outcome: ApprovalOutcome,
        decided_by: str,
        reason: str | None = None,
    ) -> ActionProposalView:
        with self._lock:
            held = self._held.pop(proposal_id, None)
        if held is not None:
            return self._settle_held(held, outcome == "approved")
        with self._lock:
            self._evict_expired()
            pending = self._pending.get(proposal_id)
            if pending is None:
                raise CapabilityServiceError(
                    404, "unknown_proposal", "no pending action awaits this decision"
                )
            if pending.decided:
                raise CapabilityServiceError(
                    409, "already_decided", "this action has already been decided"
                )
            pending.decided = True
            proposal = pending.proposal

        approval = ApprovalAuditRecord(
            approval_id=pending.decision.approval_id or uuid4().hex,
            proposal_id=proposal_id,
            capability_id=proposal.capability_id,
            outcome=outcome,
            decided_by=decided_by,
            decided_at=utc_now_iso(),
            reason=reason,
        )
        self._record("approval_record", approval, proposal.capability_id)

        if outcome == "denied":
            with self._lock:
                pending.status = "denied"
            return self._view_proposal(proposal, pending.decision, status="denied")

        # Availability can change between proposal and approval, so the ladder runs again.
        self.refresh()
        descriptor = self.descriptor(proposal.capability_id)
        if descriptor is None:
            with self._lock:
                pending.status = "denied"
            raise CapabilityServiceError(
                409, "capability_unavailable", "capability is no longer registered"
            )
        if descriptor.metadata_claims.get("definition", {}) != pending.definition_claim:
            with self._lock:
                pending.status = "denied"
            raise CapabilityServiceError(409, "definition_changed", "extension changed; propose the action again")
        original = self._contexts.get(proposal_id)
        context = AuthorizationContext(
            session_id=original.session_id if original else "api",
            turn_id=original.turn_id if original else f"api:{proposal_id}",
            caller=original.caller if original else "actions_api",
            operator_approved=True,
            approval_id=approval.approval_id,
        )
        with self._lock:
            decision = self._registry.authorize(proposal, context)
        self._record("authorization_decision", decision, proposal.capability_id)
        if decision.outcome != "allowed":
            with self._lock:
                pending.status = "denied"
            return self._view_proposal(proposal, decision, status="denied")
        view = self._execute(proposal, descriptor, decision)
        with self._lock:
            pending.status = view.status
            pending.execution = view.execution
        return view

    def status(self, proposal_id: str) -> ActionProposalView:
        with self._lock:
            self._evict_expired()
            held = self._held.get(proposal_id)
            if held is not None:
                return ActionProposalView(
                    proposal_id=proposal_id,
                    capability_id=held.proposal.capability_id,
                    status="awaiting_approval",
                    outcome="approval_required",
                    reason=held.proposal.reason,
                    arguments=mask_arguments(held.proposal.capability_id, held.proposal.arguments),
                    approval_id=held.approval_id,
                )
            pending = self._pending.get(proposal_id)
            if pending is not None:
                return self._view_proposal(
                    pending.proposal, pending.decision, status=pending.status,
                    expires_at=pending.expires_at, execution=pending.execution,
                )
            for record in reversed(self._audit):
                if record.get("proposal_id") == proposal_id and record["kind"] == "execution_result":
                    return ActionProposalView(
                        proposal_id=proposal_id,
                        capability_id=str(record["capability_id"]),
                        status=str(record["record"]["status"]),
                        outcome="allowed",
                        reason="execution recorded",
                        arguments={},
                        execution=record["record"],
                    )
        raise CapabilityServiceError(404, "unknown_proposal", "no action matches this identifier")

    def cancel(self, proposal_id: str) -> bool:
        with self._lock:
            held = self._held.pop(proposal_id, None)
        if held is not None:
            # Cancelling an approval the conversation asked for is declining it there.
            self._settle_held(held, False)
            return True
        with self._lock:
            operation = self._active.get(proposal_id)
            if operation is not None:
                operation.cancel.set()
                return True
            pending = self._pending.get(proposal_id)
            if pending is not None and pending.decided:
                return False
            self._pending.pop(proposal_id, None)
        if pending is None:
            return False
        self._record(
            "action_cancellation",
            ActionCancellationRecord(
                proposal_id=proposal_id,
                capability_id=pending.proposal.capability_id,
                cancelled_by="operator",
                cancelled_at=utc_now_iso(),
                reason="approval cancelled before execution",
            ),
            pending.proposal.capability_id,
        )
        return True

    def pending(self) -> list[PendingApprovalView]:
        with self._lock:
            self._evict_expired()
            return [
                PendingApprovalView(
                    proposal_id=proposal_id,
                    capability_id=item.proposal.capability_id,
                    approval_id=item.decision.approval_id or "",
                    arguments=mask_arguments(item.proposal.capability_id, item.proposal.arguments),
                    reason=item.proposal.reason,
                    expires_at=item.expires_at,
                    proposed_by=item.proposal.proposed_by,
                )
                for proposal_id, item in sorted(self._pending.items())
                if not item.decided
            ] + [
                PendingApprovalView(
                    proposal_id=proposal_id,
                    capability_id=held.proposal.capability_id,
                    approval_id=held.approval_id,
                    arguments=mask_arguments(held.proposal.capability_id, held.proposal.arguments),
                    reason=held.proposal.reason,
                    expires_at=None,
                    origin="conversation",
                    label=held.label,
                    proposed_by=held.proposal.proposed_by,
                )
                for proposal_id, held in sorted(self._held.items())
            ]

    def audit(self, *, limit: int = 20) -> ActionAuditView:
        with self._lock:
            records = list(self._audit)[-limit:]
        return ActionAuditView(records=list(reversed(records)))

    def execute_operator_action(
        self,
        capability_id: str,
        arguments: dict[str, Any],
        operation: Callable[[], T],
    ) -> T:
        """Authorize, execute, and record one direct operator request.

        The owning service's typed error is recorded and then re-raised, so route status
        codes and conflict payloads stay exactly what they were before convergence.
        """
        self.refresh()
        proposal_id = uuid4().hex
        started_at = utc_now_iso()
        proposal = ModelActionProposal(
            proposal_id=proposal_id,
            capability_id=capability_id,
            arguments=mask_arguments(capability_id, arguments),
            proposed_by="operator",
            reason="direct operator request",
        )
        approval_id = uuid4().hex
        context = AuthorizationContext(
            session_id="api",
            turn_id=f"api:{proposal_id}",
            caller="operator_api",
            operator_approved=True,
            approval_id=approval_id,
        )
        with self._lock:
            descriptor = self._registry.get(capability_id)
            decision = self._registry.authorize(proposal, context)
        self._record("action_proposal", proposal, capability_id)
        self._record("authorization_decision", decision, capability_id)
        if descriptor is not None and descriptor.authorization_rule == "requires_approval":
            self._record(
                "approval_record",
                ApprovalAuditRecord(
                    approval_id=approval_id,
                    proposal_id=proposal_id,
                    capability_id=capability_id,
                    outcome="approved",
                    decided_by="operator_api",
                    decided_at=started_at,
                    reason="direct operator request",
                ),
                capability_id,
            )
        # An operator request carries its own authority, so availability and readiness are
        # recorded but do not gate: the owning service reports those conditions with more
        # fidelity than a descriptor explanation can.
        if _blocks_operator_action(descriptor, decision):
            raise CapabilityServiceError(403, "not_authorized", decision.reason)

        boundary = (
            ExecutionBoundary.from_mapping(descriptor.boundaries)
            if descriptor is not None and descriptor.boundaries
            else DEFAULT_BOUNDARY
        )
        action = ActionOperation(
            "api", f"api:{proposal_id}", proposal_id, capability_id, boundary
        )
        with self._lock:
            self._active[proposal_id] = action
        try:
            with bounded_deadline(action):
                value = operation()
        except Exception as exc:
            self._record(
                "execution_result",
                ExecutionResultRecord(
                    proposal_id=proposal_id,
                    capability_id=capability_id,
                    status="failure",
                    result={},
                    started_at=started_at,
                    completed_at=utc_now_iso(),
                    error=handler_error(exc),
                ),
                capability_id,
            )
            raise
        finally:
            with self._lock:
                self._active.pop(proposal_id, None)

        artifacts: dict[str, Any] = {"duration_ms": round(action.elapsed_ms(), 3)}
        if action.expired():
            artifacts["timeout_exceeded"] = True
        self._record(
            "execution_result",
            ExecutionResultRecord(
                proposal_id=proposal_id,
                capability_id=capability_id,
                status="success",
                result=bound_result(_recordable(value), boundary.max_result_bytes, artifacts),
                started_at=started_at,
                completed_at=utc_now_iso(),
                artifacts=artifacts,
            ),
            capability_id,
        )
        return value

    def _execute(
        self,
        proposal: ModelActionProposal,
        descriptor: CapabilityDescriptor,
        decision: AuthorizationDecision,
    ) -> ActionProposalView:
        record = self._run(proposal, descriptor)
        return self._view_proposal(
            proposal, decision, status=record.status, execution=record.to_dict()
        )

    def _run(
        self,
        proposal: ModelActionProposal,
        descriptor: CapabilityDescriptor,
        *,
        interactive_input_allowed: bool = True,
        context: AuthorizationContext | None = None,
    ) -> ExecutionResultRecord:
        """Execute one authorized proposal.

        Both the operator API path and the conversation path run through here, so there is
        one execution implementation, one boundary, and one evidence record.
        """
        handler = self._handlers.get(proposal.capability_id)
        started_at = utc_now_iso()
        if handler is None:
            record = ExecutionResultRecord(
                proposal_id=proposal.proposal_id,
                capability_id=proposal.capability_id,
                status="failure",
                result={},
                started_at=started_at,
                completed_at=utc_now_iso(),
                error="capability has no application-owned execution handler",
            )
            self._record("execution_result", record, proposal.capability_id)
            return record

        boundary = (
            ExecutionBoundary.from_mapping(descriptor.boundaries)
            if descriptor.boundaries
            else DEFAULT_BOUNDARY
        )
        context = context or self._contexts.get(proposal.proposal_id)
        operation = ActionOperation(
            context.session_id if context else "api",
            context.turn_id if context else f"api:{proposal.proposal_id}", proposal.proposal_id,
            proposal.capability_id, boundary,
        )
        operation.interactive_input_allowed = interactive_input_allowed
        with self._lock:
            self._active[proposal.proposal_id] = operation
        status: ExecutionStatus = "success"
        result: dict[str, Any] = {}
        artifacts: dict[str, Any] = {}
        error: str | None = None
        try:
            result, artifacts = run_bounded(
                operation, lambda op: handler(proposal.arguments, op)
            )
        except ActionCancelledError:
            status, error = "cancelled", None
        except SessionCallOutcomeUnknownError as exc:
            # A timeout or cancellation left the shared session mechanism
            # (backend/app/actions/sessions.py) unable to tell whether the far side
            # already executed this call. Collapsing this into "failure" - as this
            # branch used to, since it did not exist as its own case - reads to an
            # operator as "this did not happen", which could encourage repeating a call
            # that may have already run. `outcome_unknown` is its own `ExecutionStatus`
            # for exactly this reason, distinct from both "failure" and "success".
            status, error = "outcome_unknown", handler_error(exc)
        except Exception as exc:
            status, error = "failure", handler_error(exc)
        finally:
            with self._lock:
                self._active.pop(proposal.proposal_id, None)

        record = ExecutionResultRecord(
            proposal_id=proposal.proposal_id,
            capability_id=proposal.capability_id,
            status=status,
            result=result,
            started_at=started_at,
            completed_at=utc_now_iso(),
            error=error,
            artifacts=artifacts,
        )
        self._record("execution_result", record, proposal.capability_id)
        if status == "cancelled":
            self._record(
                "action_cancellation",
                ActionCancellationRecord(
                    proposal_id=proposal.proposal_id,
                    capability_id=proposal.capability_id,
                    cancelled_by="operator",
                    cancelled_at=utc_now_iso(),
                    reason="execution cancelled or timed out",
                ),
                proposal.capability_id,
            )
        return record

    def _park(
        self, proposal: ModelActionProposal, decision: AuthorizationDecision
    ) -> ActionProposalView:
        approval_id = decision.approval_id or uuid4().hex
        decision = AuthorizationDecision(
            proposal_id=decision.proposal_id,
            capability_id=decision.capability_id,
            outcome=decision.outcome,
            reason=decision.reason,
            approval_required=True,
            approval_id=approval_id,
        )
        now = datetime.now(UTC)
        expires_at = datetime.fromtimestamp(now.timestamp() + PENDING_TTL_S, tz=UTC).isoformat()
        with self._lock:
            self._evict_expired()
            # A refresh can drop the capability before this; deciding the approval reports that.
            descriptor = self._registry.get(proposal.capability_id)
            claims = descriptor.metadata_claims if descriptor else {}
            if len(self._pending) >= MAX_PENDING:
                oldest = min(self._pending, key=lambda key: self._pending[key].created_at)
                self._pending.pop(oldest)
            self._pending[proposal.proposal_id] = _PendingProposal(
                proposal=proposal,
                decision=decision,
                created_at=now.timestamp(),
                expires_at=expires_at,
                definition_claim=dict(claims.get("definition", {})),
            )
        return self._view_proposal(
            proposal, decision, status="awaiting_approval", expires_at=expires_at
        )

    def _evict_expired(self) -> None:
        cutoff = datetime.now(UTC).timestamp() - PENDING_TTL_S
        for proposal_id in [
            key for key, item in self._pending.items() if item.created_at < cutoff
        ]:
            self._pending.pop(proposal_id, None)
            self._contexts.pop(proposal_id, None)

    def _view(self, descriptor: CapabilityDescriptor) -> CapabilityView:
        return CapabilityView(
            capability_id=descriptor.capability_id,
            effect_class=descriptor.effect_class,
            readiness=descriptor.readiness,
            availability=descriptor.availability,
            authorization_rule=descriptor.authorization_rule,
            approval_mode=descriptor.approval_mode,
            execution_owner=descriptor.execution_owner,
            unavailable_explanation=descriptor.unavailable_explanation,
            input_schema=descriptor.input_schema,
            result_schema=descriptor.result_schema,
            timeout_policy=descriptor.timeout_policy,
            cancellation_policy=descriptor.cancellation_policy,
            executable=descriptor.capability_id in self._handlers,
            label=descriptor.label or capability_title(descriptor.capability_id),
        )

    def _view_proposal(
        self,
        proposal: ModelActionProposal,
        decision: AuthorizationDecision,
        *,
        status: str,
        expires_at: str | None = None,
        execution: dict[str, Any] | None = None,
    ) -> ActionProposalView:
        return ActionProposalView(
            proposal_id=proposal.proposal_id,
            capability_id=proposal.capability_id,
            status=status,
            outcome=decision.outcome,
            reason=decision.reason,
            arguments=mask_arguments(proposal.capability_id, proposal.arguments),
            approval_id=decision.approval_id,
            expires_at=expires_at,
            execution=execution,
        )

    def _record(self, kind: str, record: Any, capability_id: str) -> None:
        payload = record.to_dict()
        if "arguments" in payload:
            payload["arguments"] = mask_arguments(capability_id, payload["arguments"])
        if "result" in payload:
            payload["result"] = mask_arguments(capability_id, payload["result"])
        entry = {
            "kind": kind,
            "capability_id": capability_id,
            "proposal_id": payload.get("proposal_id"),
            "recorded_at": utc_now_iso(),
            "record": payload,
        }
        with self._lock:
            self._audit.append(entry)
        if self._evidence_dir is not None:
            # Durable evidence must not depend on an active session or survive only in memory.
            with suppress(Exception):
                append_action_event(entry, self._evidence_dir)
        if self._on_event is not None:
            # A timeline sink must never be able to fail an action that already ran.
            with suppress(Exception):
                self._on_event(f"action.{kind}", dict(entry))


def _blocks_operator_action(
    descriptor: CapabilityDescriptor | None, decision: AuthorizationDecision
) -> bool:
    if descriptor is None:
        return True
    if decision.outcome == "allowed":
        return False
    return descriptor.authorization_rule == "deny" or decision.reason.startswith(
        "invalid arguments:"
    )


def _recordable(value: Any) -> dict[str, Any]:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, dict):
        return value
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        with suppress(Exception):
            return dump(mode="json")
    return {"value": str(value)[:256]}


def _argument_bytes(arguments: dict[str, Any]) -> int:
    return len(json.dumps(arguments, default=str).encode("utf-8"))


def mask_arguments(capability_id: str, arguments: Any) -> dict[str, Any]:
    if not isinstance(arguments, dict):
        return {}
    masked: dict[str, Any] = {}
    for key, value in arguments.items():
        if key.lower() in SECRET_ARGUMENT_KEYS:
            masked[key] = SECRET_MASK
        elif key == "fields" and isinstance(value, dict):
            masked[key] = {
                name: SECRET_MASK if name in SECRET_FIELD_KEYS else item
                for name, item in value.items()
            }
        else:
            masked[key] = value
    return masked


def handler_error(exc: Exception) -> str:
    message = getattr(exc, "message", None)
    if isinstance(message, str) and message:
        return message[:256]
    if isinstance(exc, (ValueError, RuntimeError)):
        return str(exc)[:256]
    return "capability execution failed"


def execute_operator_action(
    service: CapabilityService | None,
    capability_id: str,
    arguments: dict[str, Any],
    operation: Callable[[], T],
) -> T:
    if service is None:
        return operation()
    return service.execute_operator_action(capability_id, arguments, operation)


def build_capability_handlers(
    *,
    memory_service_provider: Callable[[], Any],
    operator_config: Any = None,
    provider_store_factory: Callable[[], Any] | None = None,
    env_file: Any = None,
    model_downloads: Any = None,
    loaded_model_provider: Callable[[], str | None] = lambda: None,
) -> dict[str, CapabilityHandler]:
    from backend.app.actions import catalog

    def memory(operation: str) -> CapabilityHandler:
        def handler(arguments: dict[str, Any], _operation: ActionOperation) -> dict[str, Any]:
            service = memory_service_provider()
            if service is None:
                raise CapabilityServiceError(503, "unavailable", "memory service is unavailable")
            return asdict(getattr(service, operation)(**arguments))

        return handler

    def memory_lifecycle(operation: str) -> CapabilityHandler:
        def handler(arguments: dict[str, Any], _operation: ActionOperation) -> dict[str, Any]:
            service = memory_service_provider()
            if service is None:
                raise CapabilityServiceError(503, "unavailable", "memory service is unavailable")
            arguments = dict(arguments)
            fact_id = arguments.pop("fact_id")
            return asdict(getattr(service, operation)(fact_id, **arguments))

        return handler

    handlers: dict[str, CapabilityHandler] = {
        catalog.MEMORY_RECORD_CONFIRM: memory_lifecycle("confirm"),
        catalog.MEMORY_RECORD_DISPUTE: memory_lifecycle("dispute"),
        catalog.MEMORY_RECORD_CORRECT: memory_lifecycle("correct"),
        catalog.MEMORY_RECORD_FORGET: memory_lifecycle("forget"),
        catalog.MEMORY_POLICY_UPDATE: memory("update_policy"),
    }

    if operator_config is not None and env_file is not None:
        def write_operator_config(
            arguments: dict[str, Any], _operation: ActionOperation
        ) -> dict[str, Any]:
            return asdict(operator_config.write(arguments["fields"], env_file=env_file))

        handlers[catalog.OPERATOR_CONFIG_WRITE] = write_operator_config

    if provider_store_factory is not None:
        def profile_write(
            arguments: dict[str, Any], _operation: ActionOperation
        ) -> dict[str, Any]:
            arguments = dict(arguments)
            profile_id = arguments.pop("profile_id", None)
            store = provider_store_factory()
            profile = (
                store.update_profile(profile_id, **arguments)
                if profile_id
                else store.create_profile(**arguments)
            )
            return {"profile_id": profile.profile_id, "readiness_state": profile.readiness_state}

        def profile_delete(
            arguments: dict[str, Any], _operation: ActionOperation
        ) -> dict[str, Any]:
            provider_store_factory().delete_profile(arguments["profile_id"])
            return {"deleted": True}

        def selection_update(
            arguments: dict[str, Any], _operation: ActionOperation
        ) -> dict[str, Any]:
            return asdict(provider_store_factory().set_selection(**arguments))

        def rotate_secret(
            _arguments: dict[str, Any], _operation: ActionOperation
        ) -> dict[str, Any]:
            provider_store_factory().rotate_key()
            return {"rotated": True}

        def connectivity_test(
            arguments: dict[str, Any], _operation: ActionOperation
        ) -> dict[str, Any]:
            from backend.app.services.llm_provider_service import (
                provider_model_discovery,
                resolve_provider_test_target,
            )

            store = provider_store_factory()
            draft = {key: value for key, value in arguments.items() if key != "profile_id"}
            profile, api_key = resolve_provider_test_target(store, arguments["profile_id"], draft)
            if profile.kind == "managed_llama_cpp":
                return {"status": "configured", "models": []}
            models = provider_model_discovery(store, profile, api_key=api_key)
            return {"status": "ready", "models": [item.get("id") for item in models]}

        def choose_local_model(
            arguments: dict[str, Any], _operation: ActionOperation
        ) -> dict[str, Any]:
            from backend.app.hardware.profiler import run_profiler
            from backend.app.services.model_library import ModelLibrary

            library = ModelLibrary(provider_store_factory())
            return {"model_id": library.choose(arguments["model_id"], run_profiler().profile)}

        def save_local_model_settings(
            arguments: dict[str, Any], _operation: ActionOperation
        ) -> dict[str, Any]:
            from backend.app.services.model_library import ModelLibrary

            library = ModelLibrary(provider_store_factory())
            settings, _ = library.save_settings(arguments["model_id"], arguments["settings"])
            return {"model_id": arguments["model_id"], "settings": settings}

        def download_local_model(
            arguments: dict[str, Any], _operation: ActionOperation
        ) -> dict[str, Any]:
            from backend.app.hardware.profiler import run_profiler
            from backend.app.services.model_hub import ModelHub

            if model_downloads is None:
                raise CapabilityServiceError(503, "unavailable", "model downloads are unavailable")
            hub = ModelHub(provider_store_factory())
            if drafter_id := arguments.get("drafter_id"):
                return asdict(model_downloads.start_drafter(hub, drafter_id))
            return asdict(
                model_downloads.start(
                    hub,
                    arguments["repository"],
                    arguments["quantization"],
                    run_profiler().profile,
                )
            )

        def remove_local_model(
            arguments: dict[str, Any], _operation: ActionOperation
        ) -> dict[str, Any]:
            from backend.app.hardware.profiler import run_profiler
            from backend.app.services.model_downloads import delete_local_model
            from backend.app.services.model_library import ModelLibrary

            delete_local_model(
                ModelLibrary(provider_store_factory()),
                arguments["model_id"],
                run_profiler().profile,
                loaded_model_provider(),
            )
            return {"model_id": arguments["model_id"], "deleted": True}

        def write_hub_token(
            arguments: dict[str, Any], _operation: ActionOperation
        ) -> dict[str, Any]:
            from backend.app.services.model_hub import ModelHub

            ModelHub(provider_store_factory()).save_token(arguments["token"])
            return {"saved": True}

        def remove_hub_token(
            _arguments: dict[str, Any], _operation: ActionOperation
        ) -> dict[str, Any]:
            from backend.app.services.model_hub import ModelHub

            ModelHub(provider_store_factory()).remove_token()
            return {"deleted": True}

        handlers[catalog.LOCAL_MODEL_DOWNLOAD] = download_local_model
        handlers[catalog.LOCAL_MODEL_DELETE] = remove_local_model
        handlers[catalog.MODEL_HUB_TOKEN_WRITE] = write_hub_token
        handlers[catalog.MODEL_HUB_TOKEN_DELETE] = remove_hub_token
        handlers[catalog.LOCAL_MODEL_CHOOSE] = choose_local_model
        handlers[catalog.LOCAL_MODEL_SETTINGS] = save_local_model_settings
        handlers[catalog.PROVIDER_PROFILE_WRITE] = profile_write
        handlers[catalog.PROVIDER_PROFILE_DELETE] = profile_delete
        handlers[catalog.PROVIDER_SELECTION_UPDATE] = selection_update
        handlers[catalog.PROVIDER_SECRET_ROTATE] = rotate_secret
        handlers[catalog.PROVIDER_CONNECTIVITY_TEST] = connectivity_test

    return handlers


def build_agent_handlers(
    *,
    agent_registry_provider: Callable[[], Any],
    engine_provider: Callable[[], Any],
    extension_handler: Callable[[str], CapabilityHandler | None] | None = None,
) -> dict[str, CapabilityHandler]:
    """Executors for the `agent-invoke-*` descriptors the catalog builds from the registry.

    An internal-runtime agent runs through TurnEngine: inside the proposing turn, in the mode
    that turn is delegating in (as_tool, router_selected, or handoff), or otherwise as its
    own turn (direct). An ACP-runtime agent runs through its ACP definition's
    already-authorized prompt operation.
    """
    from backend.app.actions import catalog
    from backend.app.agents.invocation import AgentInvoker
    from backend.app.services.extension_runtime_service import operation_id

    registry = agent_registry_provider()
    if registry is None:
        return {}
    invoker = AgentInvoker(registry)

    def invoke_acp(profile: Any, prompt: str, operation: ActionOperation) -> dict[str, Any]:
        if "direct" not in profile.invocation_modes:
            raise ValueError(f"agent {profile.profile_id} does not support direct invocation")
        acp_handler = extension_handler(
            operation_id(f"acp:{profile.runtime['adapter_id']}", "prompt")
        ) if extension_handler else None
        if acp_handler is None:
            raise ValueError(f"ACP definition '{profile.runtime['adapter_id']}' is not available")
        result = acp_handler({"prompt": f"{profile.instructions}\n\n{prompt}"}, operation)
        return {
            "agent_id": profile.profile_id,
            "status": "success",
            "output": result.get("output", {}),
            "turn_id": operation.turn_id,
            "session_id": operation.session_id,
            "error": None,
        }

    def invoke(profile_id: str) -> CapabilityHandler:
        def handler(arguments: dict[str, Any], operation: ActionOperation) -> dict[str, Any]:
            profile = registry.get(profile_id)
            if profile is None:
                raise ValueError(f"unknown agent profile: {profile_id}")
            if profile.runtime_kind == "acp":
                return invoke_acp(profile, arguments["prompt"], operation)
            mode = engine_provider().in_turn_mode(operation.turn_id)
            result = invoker.invoke(
                profile_id, arguments["prompt"], mode or "direct", engine_provider, operation
            )
            # Inside a turn a failed delegation is a failed action, so the turn explains it
            # instead of answering from an empty result. An agent paused for approval is not
            # a failure: its question becomes the turn's answer.
            if mode is not None and result.status not in {"success", "awaiting_approval"}:
                raise RuntimeError(result.error or "agent run failed")
            return result.to_dict()

        return handler

    def write_profile(arguments: dict[str, Any], _operation: ActionOperation) -> dict[str, Any]:
        return registry.write_profile(
            arguments["profile"], expected_fingerprint=arguments.get("expected_fingerprint")
        )

    def delete_profile(arguments: dict[str, Any], _operation: ActionOperation) -> dict[str, Any]:
        return registry.delete_profile(
            arguments["profile_id"], expected_fingerprint=arguments.get("expected_fingerprint")
        )

    return {
        catalog.AGENT_PROFILE_WRITE: write_profile,
        catalog.AGENT_PROFILE_DELETE: delete_profile,
        **{
            f"agent-invoke-{profile.profile_id}": invoke(profile.profile_id)
            for profile in registry.profiles()
        },
    }


def build_extension_handlers(
    *,
    extension_service_provider: Callable[[], Any],
    extension_runtime_provider: Callable[[], Any] | None = None,
) -> dict[str, CapabilityHandler]:
    """Executors for the extension descriptors the catalog builds from live observation."""
    from backend.app.actions import catalog

    def set_state(arguments: dict[str, Any], _operation: ActionOperation) -> dict[str, Any]:
        service = extension_service_provider()
        if service is None:
            raise CapabilityServiceError(503, "unavailable", "extension catalog is unavailable")
        # Session teardown for a disabled/retired extension lives inside
        # ExtensionService.set_state itself (its own `session_closer`), not here - the
        # operator-facing POST /extensions/{id}/state route calls that same method
        # directly, bypassing this handler entirely, so teardown wired only at this
        # layer previously left that route's own disable path not actually closing
        # anything (confirmed directly: reverting to handler-only wiring reproduces
        # the route's disable leaving the process alive while the capability-handler
        # path still passes).
        return asdict(
            service.set_state(
                extension_id=arguments["extension_id"],
                state=arguments["state"],
                expected_revision=arguments.get("expected_revision"),
                reason=arguments.get("reason"),
            )
        )

    def _runtime() -> Any:
        runtime = extension_runtime_provider() if extension_runtime_provider else None
        if runtime is None:
            raise CapabilityServiceError(503, "unavailable", "extension runtime is unavailable")
        return runtime

    def write_definition(arguments: dict[str, Any], _operation: ActionOperation) -> dict[str, Any]:
        payload = {
            "name": arguments["name"],
            "version": arguments["version"],
            "definition": arguments["definition"],
        }
        for key in ("enabled", "dependencies", "metadata"):
            if key in arguments:
                payload[key] = arguments[key]
        return _runtime().write_definition(
            arguments["family"], arguments["local_id"], payload,
            expected_fingerprint=arguments.get("expected_fingerprint"),
        )

    def delete_definition(arguments: dict[str, Any], _operation: ActionOperation) -> dict[str, Any]:
        return _runtime().delete_definition(arguments["family"], arguments["local_id"])

    def write_skill(arguments: dict[str, Any], _operation: ActionOperation) -> dict[str, Any]:
        return _runtime().write_skill(arguments["local_id"], arguments["body"])

    def delete_skill(arguments: dict[str, Any], _operation: ActionOperation) -> dict[str, Any]:
        return _runtime().delete_skill(arguments["local_id"])

    def disconnect(arguments: dict[str, Any], _operation: ActionOperation) -> dict[str, Any]:
        return _runtime().disconnect(arguments["extension_id"])

    return {
        catalog.EXTENSION_STATE_UPDATE: set_state,
        catalog.EXTENSION_DEFINITION_WRITE: write_definition,
        catalog.EXTENSION_DEFINITION_DELETE: delete_definition,
        catalog.EXTENSION_SKILL_WRITE: write_skill,
        catalog.EXTENSION_SKILL_DELETE: delete_skill,
        catalog.EXTENSION_MCP_DISCONNECT: disconnect,
    }


def observe_capabilities(
    *,
    settings_provider: Callable[[], Any],
    memory_service_provider: Callable[[], Any],
    provider_store_factory: Callable[[], Any] | None = None,
    operator_config_keys: tuple[str, ...] = (),
    env_file: Any = None,
    extension_catalog_present: bool = False,
    agent_registry_provider: Callable[[], Any] | None = None,
) -> CapabilityObservation:
    from backend.app.actions.catalog import ProviderObservation
    from backend.app.services.llm_provider_profiles import SecretStoreLockedError

    settings = settings_provider()
    memory_service = memory_service_provider()
    providers: tuple[ProviderObservation, ...] = ()
    store_present = False
    store_locked = False
    if provider_store_factory is not None:
        try:
            profiles = provider_store_factory().list_profiles(settings)
            providers = tuple(
                ProviderObservation(
                    profile_id=profile.profile_id,
                    kind=profile.kind,
                    readiness_state=profile.readiness_state,
                    cloud_eligible=profile.cloud_eligible,
                    builtin=profile.builtin,
                )
                for profile in profiles
            )
            store_present = True
        except SecretStoreLockedError:
            store_present, store_locked = True, True
        except Exception:
            store_present = False

    agent_capability_records: tuple[AgentCapabilityRecord, ...] = ()
    agent_registry_present = False
    agent_errors: tuple[tuple[str, str], ...] = ()
    if agent_registry_provider is not None:
        registry = agent_registry_provider()
        if registry is not None:
            agent_registry_present = True
            agent_capability_records = tuple(registry.to_capability_records())
            agent_errors = tuple(registry.errors())

    return CapabilityObservation(
        search_providers=(
            ("ddgs", bool(getattr(settings, "use_ddgs", False))),
            ("searxng", bool(getattr(settings, "use_searxng", False))),
            ("tavily", bool(getattr(settings, "use_tavily", False))),
        ),
        memory_service_present=memory_service is not None,
        memory_curation_present=getattr(memory_service, "curation_service", None) is not None,
        provider_store_present=store_present,
        provider_store_locked=store_locked,
        providers=providers,
        operator_config_present=bool(env_file is not None and env_file.is_file()),
        operator_config_keys=operator_config_keys,
        extension_catalog_present=extension_catalog_present,
        agents=agent_capability_records,
        agent_errors=agent_errors,
        agent_registry_present=agent_registry_present,
    )


__all__ = [
    "ActionAuditView",
    "ActionProposalView",
    "CapabilityCatalogView",
    "CapabilityHandler",
    "CapabilityService",
    "CapabilityServiceError",
    "CapabilityView",
    "PendingApprovalView",
    "build_agent_handlers",
    "build_capability_handlers",
    "build_extension_handlers",
    "execute_operator_action",
    "mask_arguments",
    "observe_capabilities",
]
