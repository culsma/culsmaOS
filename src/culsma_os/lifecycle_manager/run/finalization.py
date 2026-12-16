class RunFinalization:
    """One idempotent completion path for normal execution and crash recovery."""

    def __init__(self, tasks, state, safety, reservations, conditions, resource, evidence):
        self.tasks, self.state, self.safety = tasks, state, safety
        self.reservations, self.conditions = reservations, conditions
        self.resource, self.evidence = resource, evidence
        self.cancellation = None

    def finalize(self, run_id):
        record = self.tasks.get(run_id)
        if (record.status == 'needs_reconciliation' and self.cancellation is not None
                and self.cancellation.stopped_fault_requires_cancellation(run_id)):
            self.evidence.request_cancellation(run_id)
            record = self.tasks.request_cancel(run_id)
        if record.status in {"completed", "failed", "cancelled"}:
            return record
        if record.body_outcome is None and record.status != "cancel_requested" and not self.evidence.cancellation_requested(run_id):
            return record
        owner = self.reservations.get(run_id) if self.reservations else None
        if owner is not None and owner.status == "active":
            if owner.owner_id != self.reservations.owner_id:
                return record
            with self.reservations.run_guard(run_id):
                return self.finalize_owned(run_id, owner)
        return self.finalize_owned(run_id, owner)

    def finalize_owned(self, run_id, owner):
        self.safety.repair_system_effects(run_id)
        record = self.tasks.get(run_id)
        if self.evidence.cancellation_requested(run_id) and self.cancellation is not None:
            try:
                self.cancellation.reconcile(run_id)
            except Exception as error:
                return self.state.mark_reconciliation_required(run_id, f'CANCELLATION_PENDING: {error}')
            if self.safety.effects_release_proof(run_id) is not None:
                record = self.state.begin_cancelled_finalization(run_id)
        if record.body_outcome is None and (record.status == "cancel_requested" or self.evidence.cancellation_requested(run_id)):
            if self.safety.effects_release_proof(run_id) is None:
                return record  # An in-flight action may still return and settle normally.
            record = self.state.begin_finalization(run_id, outcome="cancelled")
        proof = self.safety.effects_release_proof(run_id)
        if proof is None:
            return self.state.mark_reconciliation_required(run_id, "FINALIZATION_EVIDENCE_INCOMPLETE")
        if owner is not None and owner.status == "active":
            try:
                if self.conditions is not None:
                    self.conditions.finish(run_id)
            except Exception as error:
                return self.state.mark_reconciliation_required(run_id, f"PROCESSING_CONDITION_RELEASE_PENDING: {error}")
            self.settle_run(run_id)
            if self.has_unsettled_permits(run_id):
                return self.state.mark_reconciliation_required(run_id, "FINALIZATION_PERMITS_UNSETTLED")
            if not self.reservations.finish(run_id):
                return self.state.mark_reconciliation_required(run_id, "FINALIZATION_RELEASE_UNCONFIRMED")
        elif owner is None and (proof["evidence_ids"] or (self.conditions and self.conditions.activations(run_id))):
            return self.state.mark_reconciliation_required(run_id, "FINALIZATION_RESERVATION_MISSING")
        return self.complete_finalization(run_id, owner)

    def complete_finalization(self, run_id, owner):
        from culsma_os.program_manager.models import RunFinalizationProof

        # A released reservation is a durable fact, not permission to reacquire or
        # redispatch. Revalidate its evidence through the owning public boundary.
        release = self.reservations.release_confirmation(run_id) if owner is not None else None
        if owner is not None and release is None:
            return self.state.mark_reconciliation_required(run_id, "FINALIZATION_RELEASE_UNCONFIRMED")
        if owner is not None and owner.status == "released":
            self.settle_run(run_id)
        if self.has_unsettled_permits(run_id):
            return self.state.mark_reconciliation_required(run_id, "FINALIZATION_PERMITS_UNSETTLED")
        verified = self.safety.release_proof(run_id)
        if verified is None:
            return self.state.mark_reconciliation_required(run_id, "FINALIZATION_EVIDENCE_INCOMPLETE")
        record = self.tasks.get(run_id)
        confirmation = RunFinalizationProof(run_id, record.revision, record.body_outcome,
            tuple(verified["evidence_ids"]), release)
        return self.state.complete_finalization(run_id, confirmation)

    def settle_run(self, run_id):
        """Release permits only after the station has reconciled the attempt."""
        for attempt in self.evidence.attempts_for_run(run_id):
            receipt = self.evidence.find_evidence(attempt.effect_id)
            stop = self.evidence.find_stop(attempt.attempt_id)
            self.resource.system_state.reconcile_consumption(attempt, receipt, stop)
            if stop is not None:
                self.resource.settle_stop(attempt, stop)
            if receipt is not None:
                self.resource.settle(attempt.attempt_id, receipt)

    def has_unsettled_permits(self, run_id):
        for attempt_id in self.resource.active_attempts():
            attempt = self.evidence.find_attempt_by_id(attempt_id)
            if attempt is None or attempt.run_id == run_id:
                return True
        return False
