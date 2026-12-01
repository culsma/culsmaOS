"""Bridge program steps to public device preparation services."""
from dataclasses import replace
from culsma_os.scheduler.capacity import DeviceRounds, PreparedProcessingRounds
from .processing_intents import ThermalHoldPreparationInteractor
from .separation_intents import AgitationPreparationInteractor, DensityGradientPreparationInteractor, SeparationPreparationInteractor


class ProcessingIntentInteractor:
    """Use the same language mapping for placement, preflight and execution."""
    def __init__(self, planners=None):
        self.planners = ({
            'env_hold': ThermalHoldPreparationInteractor(),
            'agit': AgitationPreparationInteractor(),
            'sep': SeparationPreparationInteractor(),
            'frac': DensityGradientPreparationInteractor(),
        } if planners is None else dict(planners))

    def resolve(self, pending):
        planner = self.planners.get(pending.prepared.runtime_step.op)
        if planner is None:
            raise ValueError('PROCESSING_OPERATION_UNSUPPORTED')
        return planner.resolve_intent(pending)


class ProcessingPreparationInteractor:
    def __init__(self, space, device, gateway, device_id, intent_planners=None,
                 *, devices):
        self.space, self.device, self.device_id = space, device, device_id
        self.gateway = gateway
        self.intents = ProcessingIntentInteractor(intent_planners)
        self.devices = devices

    def resolve_intent(self, pending):
        return self.intents.resolve(pending)

    def prepare(self, request):
        intent = self.resolve_intent(request.pending)
        state = request.pending.physical_material_state()
        layout = self.space.bind(request.run_id, state, request.allocation_steps)
        device = self.device.get(self.device_id)
        preparer, selection = self.devices.select(intent, layout, device)
        bound, module = preparer.bind_selected(intent, selection, None)
        planned, _ = preparer.plan_rounds(bound, layout, state, selection[3])
        if isinstance(planned, DeviceRounds):
            if selection[3].get('round_exchange') == 'os_dock':
                from culsma_os.scheduler.dock_rounds import DockedProcessingRounds
                return DockedProcessingRounds.prepare(request, planned, bound, module, layout, device, preparer.placement)
            if 'holders_per_round' not in selection[3]:
                raise ValueError('PROCESSING_ROUNDS_REQUIRE_BATCH_EXECUTION')
            parent = request.pending.effect_id
            members = tuple(preparer.prepare_bound_execution(f'{parent}/round/{index}', item, module,
                            request.run_id, layout, device) for index, item in enumerate(planned.intents, 1))
            return PreparedProcessingRounds.from_members(parent, bound, members)
        return preparer.prepare_bound_execution(request.pending.effect_id, planned, module,
                                                request.run_id, layout, device)

    def preflight(self, pending, space, device, scope_id, allocation_steps, physical_positions=None):
        return self.assess_preflight(pending, space, device, scope_id, allocation_steps, physical_positions)[0]

    def assess_preflight(self, pending, space, device, scope_id, allocation_steps, physical_positions=None):
        intent = self.resolve_intent(pending)
        state = pending.physical_material_state()
        layout = space.preview(scope_id, state, allocation_steps)
        preparer, selection = self.devices.select(intent, layout, device, physical_positions)
        bound, _ = preparer.bind_selected(intent, selection, physical_positions)
        plan, checks = preparer.plan_rounds(bound, layout, state, selection[3])
        if isinstance(plan, DeviceRounds):
            plan = replace(plan, module_id=selection[2])
            if self.gateway is not None:
                batch_capable = self.gateway.preferred_execution_mode == 'batch'
            else:
                feedback = device.feedback_capabilities
                batch_capable = feedback is not None and 'batch' in feedback.completion_units
            if batch_capable and selection[3].get('round_exchange') == 'os_dock':
                raise ValueError('PROCESSING_DOCK_ROUNDS_REQUIRE_STEPWISE_EXECUTION')
            if not batch_capable and 'holders_per_round' not in selection[3] and selection[3].get('round_exchange') != 'os_dock':
                raise ValueError('PROCESSING_ROUNDS_REQUIRE_BATCH_EXECUTION')
        return plan, checks

    def bind_intent(self, intent, layout, device, physical_positions=None):
        return self.devices.bind_intent(intent, layout, device, physical_positions)
