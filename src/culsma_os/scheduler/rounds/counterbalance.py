"""Issue a spin only after its auxiliary transfers are acknowledged."""
from collections import Counter
from dataclasses import dataclass, replace

from culsma_os.resource_manager.models import ConsumableContract
from culsma_os.driver_framework.models import PlanContext
from .execution import PreparedProcessingRounds


@dataclass(frozen=True)
class PreparedCounterbalanceRounds(PreparedProcessingRounds):
    operations: tuple

    @staticmethod
    def prepare_round_action(gateway, operation, context):
        if 'counterbalance_fill' in operation.description:
            transfer_context = replace(context, expected_material=operation.expected_material)
            prepared = gateway.prepare(operation.effect_id, operation.intent, transfer_context, operation.bindings)
            return replace(prepared, description={**prepared.description, **operation.description,
                                                  'fill_effect_id': operation.effect_id})
        return gateway.prepare_processing(operation.effect_id, operation.intent, context, operation.bindings)

    @classmethod
    def prepare_spin_with_counterload(cls, parent, spin, plan, module, layout, device, gateway):
        resources = {f'{device.mode}:{device.device_id}:{b.labware}:{b.well}'
                     for op in plan.operations for b in op.bindings}
        resources.update(device.shared_resources)
        resources.add(f'{device.mode}:{device.device_id}:module:{module}')
        context = PlanContext(layout.run_id, device.device_id, device.mode, device.configuration_revision,
                              layout.revision, device.calibration_revision, tuple(sorted(resources)))
        actions = tuple(replace(op, effect_id=f'{parent}/round/{index}') for index, op in enumerate(plan.operations, 1))
        requirements = Counter()
        for action in actions:
            prepared = cls.prepare_round_action(gateway, action, context)
            requirements.update(ConsumableContract.quantities(ConsumableContract.from_plan(prepared)))
        return cls(parent, spin, context, (), {
            'processing_rounds': True, 'operation_kind': 'centrifuge',
            'member_effect_ids': [action.effect_id for action in actions],
            'member_step_ids': [action.intent.step_id for action in actions],
            'resource_requirements': dict(requirements)}, actions)

    def dispatch(self, scheduler, permit, attempt):
        for action in self.operations:
            if scheduler.evidence.cancellation_requested(attempt.run_id):
                raise ValueError('PROCESSING_ROUNDS_CANCELLED')
            scheduler.resource.validate_active_permit(permit)
            scheduler.space.validate_snapshot(attempt.run_id, self.context.layout_revision)
            member = self.prepare_round_action(scheduler.gateway, action, self.context)
            self.dispatch_member(scheduler, member, permit, attempt)
        return scheduler.evidence.complete_group(attempt)
