"""Single run-state writer; device and resource facts stay with their owners."""
from dataclasses import replace
from .context import RunRecord, SemanticHostPort
from culsma_os.program_manager.models import EffectRejection, HostContractError, RunFinalizationProof
from culsma_os.scheduler.access.reservations import RunReleaseConfirmation


class RunTransitions:
    terminal_outcomes = {"completed": "succeeded", "failed": "failed", "cancelled": "cancelled"}

    def __init__(self, repository, host: SemanticHostPort, evidence):
        self.repository, self.host, self.evidence = repository, host, evidence

    def get(self, run_id):
        record = self.repository.get(run_id)
        # Legacy terminal status did not certify cleanup. Project conservatively
        # without mutating a database during status/report reads.
        if record.body_outcome is None and record.status in self.terminal_outcomes:
            return replace(record, status="finalizing", body_outcome=self.terminal_outcomes[record.status], body_error=record.error)
        return record

    def record_setup_error(self, run_id, error):
        return self.repository.save(replace(self.get(run_id), error=str(error)))

    def create_run(self, run_id, checkpoint, queue_submission=None, setup_required=False, *, simulation_station=None):
        record = RunRecord(run_id, "awaiting_setup" if setup_required else "ready", checkpoint,
            simulation_station=simulation_station)
        if queue_submission is not None:
            return self.repository.save(record, queue_submission=queue_submission)
        return self.repository.save(record)

    def mark_waiting(self, run_id, checkpoint):
        record = self.get(run_id)
        if record.status != "ready" or record.body_outcome is not None:
            raise ValueError("RUN_TRANSITION_INVALID")
        return self.repository.save(replace(record, checkpoint=checkpoint, status="waiting"))

    def begin_finalization(self, run_id, checkpoint=None, outcome="succeeded", error=None):
        return self._save_outcome(self.get(run_id), checkpoint, outcome, error)

    def _save_outcome(self, record, checkpoint, outcome, error):
        if outcome not in ("succeeded", "failed", "cancelled"):
            raise ValueError("RUN_BODY_OUTCOME_INVALID")
        if record.body_outcome is not None:
            return record
        return self.repository.save(replace(record, checkpoint=checkpoint or record.checkpoint,
            status="finalizing", body_outcome=outcome, error=error, body_error=error))

    def complete_finalization(self, run_id, proof):
        record = self.get(run_id)
        if not isinstance(proof, RunFinalizationProof) or (proof.run_id, proof.revision, proof.body_outcome) != (
                record.run_id, record.revision, record.body_outcome):
            raise ValueError("RUN_FINALIZATION_PROOF_INVALID")
        if record.status not in {"finalizing", "needs_reconciliation"}:
            raise ValueError("RUN_TRANSITION_INVALID")
        if proof.release is not None:
            if (not isinstance(proof.release, RunReleaseConfirmation)
                    or proof.release.run_id != run_id or proof.release.evidence_ids != proof.evidence_ids
                    or proof.release.revision > record.revision):
                raise ValueError("RUN_FINALIZATION_PROOF_INVALID")
        elif proof.evidence_ids or self.evidence is None or self.evidence.attempts_for_run(run_id):
            raise ValueError("RUN_FINALIZATION_PROOF_INVALID")
        status = {value: key for key, value in self.terminal_outcomes.items()}.get(record.body_outcome)
        if status is None:
            raise ValueError("RUN_BODY_OUTCOME_INVALID")
        return self.repository.save(replace(record, status=status,
            error=record.body_error if record.body_outcome == "failed" else None))

    def begin_cancelled_finalization(self, run_id):
        record = self.get(run_id)
        if record.status in ('completed', 'failed', 'cancelled') or record.body_outcome == 'cancelled':
            return record
        if not self.evidence.cancellation_requested(run_id):
            raise ValueError('RUN_CANCELLATION_NOT_REQUESTED')
        return self.repository.save(replace(record, status='finalizing', body_outcome='cancelled',
            body_error=record.body_error or record.error))

    def register_receipt(self, run_id, resolution):
        record = self.get(run_id)
        if record.body_outcome is not None:
            raise ValueError("RUN_TRANSITION_INVALID")
        pending = self.host.get_pending_action(record.checkpoint)
        if pending is None:
            return record
        checkpoint = self.host.resume(record.checkpoint, resolution)
        return self.repository.save(replace(record, checkpoint=checkpoint,
            status=record.status if record.status in {"paused", "cancel_requested"} else "ready", error=None))

    def register_rejection(self, attempt, evidence, reason, *, effect_id=None, members=None):
        """Commit the failed language checkpoint and OS outcome in one revision."""
        if not attempt.matches_evidence(evidence) or evidence.outcome != "rejected":
            raise HostContractError("EVIDENCE_ATTEMPT_MISMATCH")
        if members is not None and (not members or any(m.outcome != "rejected" for m in members)
                                    or [m.effect_id for m in members] != attempt.context["member_effect_ids"]):
            raise HostContractError("COLLECTIVE_EVIDENCE_INCOMPLETE")
        record = self.get(attempt.run_id)
        if record.body_outcome is not None:
            return record
        rejection = EffectRejection(effect_id or attempt.effect_id, evidence.evidence_id,
                                    attempt.attempt_id, attempt.mode, reason)
        checkpoint = self.host.resume(record.checkpoint, rejection)
        return self._save_outcome(record, checkpoint, "failed", reason)

    def register_batch(self, run_id, units, resolutions):
        record = self.get(run_id)
        if len(units) != len(resolutions) or not units:
            raise ValueError('BATCH_RESOLUTION_COVERAGE_INVALID')
        if self.host.batch_applied(record.checkpoint, tuple(unit.effect_id for unit in units)):
            return record
        if record.body_outcome is not None:
            raise ValueError('RUN_TRANSITION_INVALID')
        checkpoint = self.host.resume_batch(record.checkpoint, tuple(zip(units, resolutions)))
        return self.repository.save(replace(record, checkpoint=checkpoint,
            status=record.status if record.status in {'paused', 'cancel_requested'} else 'ready', error=None))

    def mark_reconciliation_required(self, run_id, reason):
        record = self.get(run_id)
        if record.status == "needs_reconciliation" and record.error == reason:
            return record
        return self.repository.save(replace(record, status="needs_reconciliation", error=reason))

    def restore_motion_waiting(self, run_id):
        record = self.get(run_id)
        if (record.status == "needs_reconciliation" and record.body_outcome is None
                and (record.error or "").startswith("MOTION_") and self.host.get_pending_action(record.checkpoint) is not None):
            return self.repository.save(replace(record, status="waiting", error=None))
        return record

    def restore_settled_pause(self, run_id, effect_id):
        record = self.get(run_id)
        if (record.status == "needs_reconciliation" and record.body_outcome is None
                and self.host.batch_applied(record.checkpoint, (effect_id,))
                and not self.evidence.cancellation_requested(run_id)):
            return self.repository.save(replace(record, status="paused", error=None))
        return record

    def restore_batch_pause(self, run_id):
        """An interrupted batch with a verified boundary still needs an explicit resume."""
        record = self.get(run_id)
        if (record.status == "needs_reconciliation" and record.body_outcome is None
                and self.host.get_pending_action(record.checkpoint) is not None
                and not self.evidence.cancellation_requested(run_id)):
            return self.repository.save(replace(record, status="paused", error=None))
        return record

    def mark_preparation_failed(self, run_id, error, prefix):
        from culsma_os.driver_framework.interactors import DeviceFaultInteractor
        faults = DeviceFaultInteractor().validate(getattr(error, 'faults', ()))
        if faults:
            record = self.get(run_id)
            self.repository.save(replace(record, faults=faults))
        return self.mark_failed(run_id, f'{prefix}: {error}')

    def mark_failed(self, run_id, reason):
        return self.begin_finalization(run_id, outcome="failed", error=reason)

    def pause_dispatch(self, run_id):
        record = self.get(run_id)
        if record.status in {"ready", "waiting"}:
            return self.repository.save(replace(record, status="paused"))
        return record

    def resume_dispatch(self, run_id):
        record = self.get(run_id)
        if record.status == "paused" and record.body_outcome is None:
            return self.repository.save(replace(record,
                status="waiting" if self.host.get_pending_action(record.checkpoint) else "ready", error=None))
        return record

    def request_cancel(self, run_id):
        record = self.get(run_id)
        if record.body_outcome is not None or record.status == "cancel_requested":
            return record
        return self.repository.save(replace(record, status="cancel_requested"))

    def note_blocked(self, run_id, reason):
        record = self.get(run_id)
        if record.status in {"ready", "awaiting_setup"} and record.error != reason:
            return self.repository.save(replace(record, error=reason))
        return record

    def publish_pending_events(self):
        for event in self.repository.pending_events():
            if event.status in self.terminal_outcomes and self.get(event.run_id).status != event.status:
                continue  # Never publish an unverified legacy terminal claim.
            self.evidence.record_run_event(event)
            self.repository.mark_published(event.event_id)

    def await_restart_setup(self, run_id):
        record = self.get(run_id)
        if (record.body_outcome is not None or record.status != 'needs_reconciliation'
                or self.evidence.cancellation_requested(run_id)):
            raise ValueError('SETUP_STATE_INVALID')
        return self.repository.save(replace(record, status='awaiting_setup', error=None))

    def replace_setup(self, run_id, checkpoint):
        record = self.get(run_id)
        if record.body_outcome is not None or record.status not in {'awaiting_setup', 'ready'}:
            raise ValueError('SETUP_STATE_INVALID')
        return self.repository.save(replace(record, checkpoint=checkpoint, status='awaiting_setup', error=None))

    def confirm_setup(self, run_id, prefix=()):
        """Publish the confirmed checkpoint and ready status in one revision."""
        record = self.get(run_id)
        if record.status == 'ready' and not prefix:
            return record
        if record.status not in {'awaiting_setup', 'ready'}:
            raise ValueError('SETUP_STATE_INVALID')
        checkpoint = self.host.resume_batch(record.checkpoint, prefix) if prefix else record.checkpoint
        return self.repository.save(replace(record, checkpoint=checkpoint, status='ready', error=None))
