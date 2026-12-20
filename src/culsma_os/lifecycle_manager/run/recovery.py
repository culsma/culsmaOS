from dataclasses import dataclass, replace

from culsma_os.scheduler.models import ExecutionRecoveryPort
from culsma_os.program_manager.models import HostContractError, PendingEffectGroup
from culsma_os.event_journal.models import LogicalCompletion


@dataclass(frozen=True)
class RecoveryDecision:
    run_id: str
    action: str
    reason: str


class RunRecovery:
    """Reconcile unfinished runs from recorded execution evidence."""

    def __init__(
        self, tasks, execution, evidence, material, state, resources,
        projection=None, logical=None, finalization=None, motions=None,
        scheduler: ExecutionRecoveryPort | None = None,
    ):
        self.tasks = tasks
        self.execution = execution
        self.evidence = evidence
        self.material = material
        self.state = state
        self.resources = resources
        self.projection = projection
        self.logical = logical
        self.finalization = finalization
        self.motions = motions
        self.scheduler = scheduler

    def reconcile_unfinished_runs(self) -> tuple[RecoveryDecision, ...]:
        decisions = []
        reservations = self.resources.reservations
        for record in self.tasks.unfinished():
            if reservations is not None:
                owner = reservations.get(record.run_id)
                if record.body_outcome is not None and (owner is None or owner.status == "released"):
                    decisions.append(self.reconcile(record.run_id))
                    continue
                if owner is None or owner.status != "active" or owner.owner_id != reservations.owner_id:
                    continue
                with reservations.run_guard(record.run_id):
                    decisions.append(self.reconcile(record.run_id))
            else:
                decisions.append(self.reconcile(record.run_id))
        self.settle_registered_attempts()
        return tuple(decisions)

    def reconcile(self, run_id: str, *, prepare_restart: bool = False) -> RecoveryDecision:
        """Isolate a failed host contract to this run, regardless of which action reads it."""
        if (self.finalization is not None and self.finalization.cancellation is not None
                and self.finalization.cancellation.stopped_fault_requires_cancellation(run_id)):
            self.evidence.request_cancellation(run_id)
        if self.finalization is not None and self.evidence.cancellation_requested(run_id):
            return self.reconcile_finalization(run_id)
        try:
            if prepare_restart and self.scheduler is not None and not self.evidence.cancellation_requested(run_id):
                review = self.scheduler.interrupted.prepare(run_id)
                if review is not None:
                    return RecoveryDecision(run_id, "wait", review.status)
            return self.reconcile_execution(run_id)
        except HostContractError as error:
            return self.mark_reconciliation_required(run_id, str(error))

    def reconcile_execution(self, run_id: str) -> RecoveryDecision:
        record = self.tasks.get(run_id)
        if record.status == 'awaiting_setup':
            setup = self.tasks.setup
            if setup is not None and setup.enabled():
                try:
                    record = setup.recover_confirmation(run_id)
                except HostContractError:
                    raise
                except (ValueError, RuntimeError, KeyError) as error:
                    self.state.note_blocked(run_id, str(error))
                    return RecoveryDecision(run_id, 'wait', str(error))
            return RecoveryDecision(run_id, 'continue' if record.status == 'ready' else 'wait', record.status)
        if self.scheduler is not None:
            record = self.scheduler.reconcile(run_id)
            if record is not None:
                action = "wait" if record.status in {"needs_reconciliation", "paused"} else "continue"
                return RecoveryDecision(run_id, action, record.status)
        record = self.tasks.get(run_id)
        if self.finalization is not None and (record.body_outcome is not None or record.status == "cancel_requested"):
            return self.reconcile_finalization(run_id)
        reservations = self.resources.reservations
        if reservations is None:
            return self.reconcile_owned(run_id)
        with reservations.run_guard(run_id):
            return self.reconcile_owned(run_id)

    def resume(self, run_id, device_id):
        """Only explicit resume can request a new preparation or release a pause."""
        self.resources.system_state.restore_consumption(device_id, run_id=run_id)
        self.reconcile(run_id, prepare_restart=True)
        record = self.tasks.get(run_id)
        return self.tasks.resume_dispatch(run_id) if record.status == "paused" else record

    def reconcile_finalization(self, run_id: str) -> RecoveryDecision:
        record = self.finalization.finalize(run_id)
        action = "finalized" if record.status in {"completed", "failed", "cancelled"} else "wait"
        return RecoveryDecision(run_id, action, record.status)

    def reconcile_owned(self, run_id: str) -> RecoveryDecision:
        if self.motions is not None and not self.motions.reconcile(run_id):
            return RecoveryDecision(run_id, "wait", "MOTION_RECONCILIATION_REQUIRED")
        pending = self.execution.get_pending_action(run_id)
        if pending is None or self.evidence.find_attempt(pending.effect_id) is None:
            settlement = self.reconcile_settlement(run_id)
            if settlement is not None:
                return settlement
        if pending is None:
            return RecoveryDecision(run_id, "unchanged", "NO_PENDING_EFFECT")
        if isinstance(pending, PendingEffectGroup):
            return self.reconcile_group(run_id, pending)
        return self.reconcile_effect(run_id, pending)

    def reconcile_settlement(self, run_id):
        """A committed checkpoint can precede completion of the scheduler's bookkeeping."""
        record = self.tasks.get(run_id)
        if record.status not in {"ready", "needs_reconciliation"} or record.body_outcome is not None:
            return None
        active = [a for key in self.resources.active_attempts()
                  if (a := self.evidence.find_attempt_by_id(key)) is not None and a.run_id == run_id]
        if len(active) != 1:
            return None
        attempt = active[0]
        fact = self.evidence.find_evidence(attempt.effect_id)
        if (not attempt.matches_evidence(fact) or fact.outcome != "completed"
                or self.evidence.find_stop(attempt.attempt_id) is not None
                or not self.execution.host.batch_applied(record.checkpoint, (attempt.effect_id,))
                or not self.registration_complete(attempt, fact)):
            return None
        self.record_completion(attempt.effect_id)
        self.resources.settle(attempt.attempt_id, fact)
        if record.status == "needs_reconciliation":
            restored = self.state.restore_settled_pause(run_id, attempt.effect_id)
            return RecoveryDecision(run_id, "wait", restored.status)
        return RecoveryDecision(run_id, "continue", "REGISTERED_EVIDENCE")

    def reconcile_effect(self, run_id: str, pending) -> RecoveryDecision:
        attempt = self.evidence.find_attempt(pending.effect_id)
        if attempt is None:
            completion = self.evidence.find_logical_completion(pending.effect_id)
            if completion is not None and self.logical is not None:
                resolution = self.logical.complete(run_id, pending, completion.mode)
                self.state.register_receipt(run_id, resolution)
                self.record_completion(pending.effect_id)
                return RecoveryDecision(run_id, "continue", "LOGICAL_COMPLETION_REGISTERED")
            return RecoveryDecision(run_id, "queued", "NO_EXECUTION_INTENT")
        evidence = self.evidence.find_evidence(pending.effect_id)
        if evidence is None:
            return self.mark_reconciliation_required(run_id, "INTENT_WITHOUT_EVIDENCE")
        if attempt.run_id != run_id or not attempt.matches_evidence(evidence):
            return self.mark_reconciliation_required(run_id, "EVIDENCE_ATTEMPT_MISMATCH")
        self.material.bind(run_id, pending, evidence.mode)
        result = self.material.reconcile(pending, evidence)
        if result.ready:
            return self.register_receipt_and_settle(run_id, result.resolution, attempt, evidence, "REGISTERED_EVIDENCE")
        if evidence.outcome == "rejected":
            return self.register_rejection(attempt, evidence)
        return self.mark_reconciliation_required(run_id, result.reason or "UNKNOWN")

    def reconcile_group(self, run_id: str, pending) -> RecoveryDecision:
        attempt = self.evidence.find_attempt(pending.effect_id)
        if attempt is None:
            if self.logical is not None and all(self.logical.is_no_action(m) for m in pending.members):
                mode = getattr(self.execution.host, 'execution_mode', None) or 'simulation'
                resolution = self.logical.complete_group(run_id, pending, mode)
                self.state.register_receipt(run_id, resolution)
                self.record_completion(pending.effect_id)
                return RecoveryDecision(run_id, "continue", "LOGICAL_GROUP_REGISTERED")
            return RecoveryDecision(run_id, "queued", "NO_EXECUTION_INTENT")
        if attempt.context.get("description", {}).get("waves"):
            return self.reconcile_wave_group(run_id, pending, attempt)
        if attempt.context.get("description", {}).get("collective"):
            return self.reconcile_collective_group(run_id, pending, attempt)
        evidences = []
        self.material.bind(run_id, pending.members[0], attempt.mode)
        for member in pending.members:
            fact = self.evidence.find_completion(member.effect_id)
            if fact is None and self.logical is not None and self.logical.is_no_action(member):
                self.logical.complete(run_id, member, attempt.mode)
                fact = self.evidence.find_logical_completion(member.effect_id)
            if fact is None:
                return self.mark_reconciliation_required(run_id, "GROUP_EVIDENCE_INCOMPLETE")
            result = (self.material.reconcile_logical(member, fact) if isinstance(fact, LogicalCompletion)
                      else self.material.reconcile(member, fact))
            if not result.ready:
                return self.mark_reconciliation_required(run_id, result.reason or "GROUP_INCOMPLETE")
            evidences.append(fact)
        result = self.material.reconcile_group(pending, evidences)
        if not result.ready:
            return self.mark_reconciliation_required(run_id, result.reason or "GROUP_INCOMPLETE")
        aggregate = self.evidence.complete_group(attempt)
        return self.register_receipt_and_settle(run_id, result.resolution, attempt, aggregate, "GROUP_REGISTERED_EVIDENCE")

    def reconcile_collective_group(self, run_id: str, pending, attempt) -> RecoveryDecision:
        shared = self.evidence.find_evidence(pending.effect_id)
        if shared is None:
            return self.mark_reconciliation_required(run_id, "INTENT_WITHOUT_WAVE_EVIDENCE")
        self.material.bind(run_id, pending.members[0], attempt.mode)
        evidences = self.evidence.project_collective_members(attempt)
        if shared.outcome == "rejected":
            return self.register_rejection(attempt, shared, members=evidences)
        result = self.material.reconcile_collective_group(pending, evidences)
        if not result.ready:
            return self.mark_reconciliation_required(run_id, result.reason)
        return self.register_receipt_and_settle(run_id, result.resolution, attempt, shared, "COLLECTIVE_REGISTERED_EVIDENCE")

    def reconcile_wave_group(self, run_id: str, pending, attempt) -> RecoveryDecision:
        description = attempt.context["description"]
        if self.projection is None:
            raise ValueError("OS_GROUP_PROJECTION_NOT_CONFIGURED")
        projections = self.projection.prepare(pending, description["waves"])
        expected = self.projection.certificate(pending, projections)
        recorded = description.get("reorder_certificate")
        # Existing 96-well receipts used a narrower rule. Replay still checks the
        # exact ordered effects and both material fingerprints before accepting it.
        if isinstance(recorded, dict) and recorded.get("rule") == "uniform_common_source_distinct_targets_v1":
            expected = {**expected, "rule": recorded["rule"]}
        if expected != recorded:
            return self.mark_reconciliation_required(run_id, "COLLECTIVE_CERTIFICATE_MISMATCH")
        projected = {p.effect_id: p for p in projections}
        by_effect = {m.effect_id: m for m in pending.members}
        self.material.bind(run_id, pending.members[0], attempt.mode)
        for spec in description["waves"]:
            members = tuple(by_effect[i] for i in spec["member_effect_ids"])
            wave_attempt = self.evidence.find_attempt(spec["effect_id"])
            shared = self.evidence.find_evidence(spec["effect_id"])
            if wave_attempt is None or shared is None:
                reason = "WAVE_NOT_EXECUTED" if wave_attempt is None else "INTENT_WITHOUT_WAVE_EVIDENCE"
                if wave_attempt is not None:
                    self.material.mark_wave_uncertain(run_id, members, f"intent:{wave_attempt.attempt_id}")
                return self.mark_reconciliation_required(run_id, reason)
            facts = self.evidence.project_collective_members(wave_attempt)
            wave_pending = replace(pending, effect_id=spec["effect_id"], step_id=spec["step_id"], members=members,
                                   source_member_ids=tuple(m.prepared.runtime_step.step_id for m in members))
            result = self.material.reconcile_projected_wave(wave_pending, facts, tuple(projected[m.effect_id] for m in members))
            if not result.ready:
                return self.mark_reconciliation_required(run_id, result.reason)
        facts = tuple(self.evidence.find_evidence(m.effect_id) for m in pending.members)
        result = self.material.resolve_registered_group(pending, facts)
        if not result.ready:
            return self.mark_reconciliation_required(run_id, result.reason)
        aggregate = self.evidence.complete_group(attempt)
        return self.register_receipt_and_settle(run_id, result.resolution, attempt, aggregate, "WAVES_REGISTERED_EVIDENCE")

    def mark_reconciliation_required(self, run_id, reason) -> RecoveryDecision:
        self.state.mark_reconciliation_required(run_id, reason)
        return RecoveryDecision(run_id, "wait", reason)

    def record_completion(self, effect_id):
        if self.scheduler is not None:
            self.scheduler.record_completion(effect_id)

    def register_rejection(self, attempt, evidence, *, members=None) -> RecoveryDecision:
        self.state.register_rejection(attempt, evidence, "DEVICE_REJECTED", members=members)
        self.resources.settle(attempt.attempt_id, evidence)
        return RecoveryDecision(attempt.run_id, "continue", "DEVICE_REJECTED")

    def register_receipt_and_settle(self, run_id, resolution, attempt, evidence, reason) -> RecoveryDecision:
        self.state.register_receipt(run_id, resolution)
        self.record_completion(attempt.effect_id)
        self.resources.settle(attempt.attempt_id, evidence)
        return RecoveryDecision(run_id, "continue", reason)

    def registration_complete(self, attempt, evidence):
        if self.motions is not None and self.motions.is_move_attempt(attempt):
            return self.motions.registered(attempt, evidence)
        if "member_effect_ids" in attempt.context:
            return self.material.registered_group(attempt.context["member_effect_ids"])
        return self.material.registered(attempt.effect_id)

    def settle_registered_attempts(self):
        """Close attempts left open after registration but before settlement."""
        reservations = self.resources.reservations
        for attempt_id in self.resources.active_attempts():
            attempt = self.evidence.find_attempt_by_id(attempt_id)
            if attempt is None:
                continue
            if reservations is not None:
                owner = reservations.get(attempt.run_id)
                if owner is None or owner.status != "active" or owner.owner_id != reservations.owner_id:
                    continue
            evidence = self.evidence.find_evidence(attempt.effect_id)
            if attempt.matches_evidence(evidence) and self.registration_complete(attempt, evidence):
                self.resources.settle(attempt_id, evidence)
