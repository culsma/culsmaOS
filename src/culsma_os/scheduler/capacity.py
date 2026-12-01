"""Ordered device rounds belonging to one protocol effect."""
from dataclasses import dataclass

from culsma_os.driver_framework.models import DeviceRounds, PlanContext


@dataclass(frozen=True)
class PreparedProcessingRounds:
    """One material effect with independently acknowledged device operations."""
    effect_id: str
    intent: object
    context: PlanContext
    members: tuple
    description: dict

    @classmethod
    def from_members(cls, effect_id, intent, members):
        if not members or any(m.context != members[0].context for m in members):
            raise ValueError('PROCESSING_ROUND_CONTEXT_MISMATCH')
        ids = [m.effect_id for m in members]
        steps = [m.intent.step_id for m in members]
        if len(set(ids)) != len(ids) or len(set(steps)) != len(steps) or effect_id in ids:
            raise ValueError('PROCESSING_ROUND_IDENTITIES_INVALID')
        if any(m.description.get('resource_requirements') for m in members):
            raise ValueError('PROCESSING_ROUND_CONSUMABLES_UNSUPPORTED')
        return cls(effect_id, intent, members[0].context, members, {
            'operation_kind': intent.capability, 'processing_rounds': True, 'resource_requirements': {},
            'member_effect_ids': ids, 'member_step_ids': steps})

    def dispatch(self, scheduler, permit, attempt):
        for member in self.members:
            scheduler.resource.validate_active_permit(permit)
            scheduler.space.validate_snapshot(self.context.run_id, self.context.layout_revision)
            if scheduler.evidence.cancellation_requested(self.context.run_id):
                raise ValueError('PROCESSING_ROUNDS_CANCELLED')
            self.dispatch_member(scheduler, member, permit, attempt, False)
        return scheduler.evidence.complete_group(attempt)

    def dispatch_member(self, scheduler, member, permit, attempt, is_move):
        from uuid import uuid4
        member_attempt = scheduler.evidence.record_intent(member, str(uuid4()))
        if is_move:
            scheduler.motions.motion.record_intent(member_attempt)
        receipt = scheduler.gateway.execute_processing_round(self, member, permit, attempt.attempt_id, member_attempt.attempt_id)
        evidence = scheduler.evidence.ingest(scheduler.evidence.normalize(member_attempt, receipt))
        if is_move and evidence.outcome == 'rejected':
            scheduler.motions.motion.reject(member_attempt, evidence)
        if evidence.outcome != 'completed':
            raise ValueError(f'PROCESSING_ROUND_INCOMPLETE: {member.intent.step_id} {evidence.outcome}')
        if is_move:
            scheduler.motions.motion.register(member_attempt, evidence)
