"""Bridge program steps to public device preparation services."""
from dataclasses import replace
from culsma_os.driver_framework.models import DeviceRounds
from culsma_os.scheduler.rounds.execution import PreparedProcessingRounds
from culsma_os.scheduler.rounds.planning import ProcessingPoolPlanner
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
                 *, devices, evidence=None):
        self.space, self.device, self.device_id = space, device, device_id
        self.gateway = gateway
        self.intents = ProcessingIntentInteractor(intent_planners)
        self.devices = devices
        self.pool = ProcessingPoolPlanner()
        self.evidence = evidence

    def resolve_intent(self, pending):
        return self.intents.resolve(pending)

    def prepare(self, request):
        intent = self.resolve_intent(request.pending)
        state = request.pending.physical_material_state()
        layout = self.space.bind(request.run_id, state, request.allocation_steps)
        device = self.device.get(self.device_id)
        pooled = self.pool.plan(intent, layout, device, self.devices)
        if pooled is not None:
            modules = device.processing_modules(intent)
            if all(modules[m].get('round_exchange') == 'os_dock' for m in pooled.selected_modules()):
                from culsma_os.scheduler.rounds.docked import DockedProcessingRounds
                owner = self.devices.preparer_for(intent.capability, modules[pooled.module_ids[0]])
                return DockedProcessingRounds.prepare(request, pooled, intent, None, layout, device, owner.placement)
            raise ValueError('PROCESSING_ROUNDS_REQUIRE_METHOD_COMPILER')
        preparer, selection = self.devices.select(intent, layout, device)
        bound, module = preparer.bind_selected(intent, selection, None)
        workspace = self.space.program_workspace(request.run_id) if self.evidence is not None else None
        if (bound.capability == 'centrifuge' and selection[3].get('sample_bucket_count') == 2
                and workspace and workspace.get('counterbalance')):
            from culsma_os.device_manager.instruments.centrifuge.preparation.state import CounterbalanceLedger
            from culsma_os.device_manager.instruments.centrifuge.preparation.planning import CounterbalancePlanner
            from culsma_os.scheduler.rounds.counterbalance import PreparedCounterbalanceRounds
            ledger = CounterbalanceLedger.restore_confirmed_fills(workspace['counterbalance'], request.run_id, self.evidence)
            plan = CounterbalancePlanner().plan_spin_preparation(request.pending.effect_id, bound, layout, state, selection[3], ledger)
            return PreparedCounterbalanceRounds.prepare_spin_with_counterload(request.pending.effect_id, bound, plan,
                                                                              module, layout, device, self.gateway)
        planned, _ = preparer.plan_rounds(bound, layout, state, selection[3])
        if isinstance(planned, DeviceRounds):
            if selection[3].get('round_exchange') == 'os_dock':
                from culsma_os.scheduler.rounds.docked import DockedProcessingRounds
                return DockedProcessingRounds.prepare(request, planned, bound, module, layout, device, preparer.placement)
            if 'holders_per_round' not in selection[3]:
                raise ValueError('PROCESSING_ROUNDS_REQUIRE_METHOD_COMPILER')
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
        pooled = self.pool.plan(intent, layout, device, self.devices, physical_positions)
        if pooled is not None:
            modules = device.processing_modules(intent)
            capabilities = [modules[m] for m in pooled.selected_modules()]
            self.require_round_execution(capabilities)
            return pooled, ()
        preparer, selection = self.devices.select(intent, layout, device, physical_positions)
        bound, _ = preparer.bind_selected(intent, selection, physical_positions)
        plan, checks = preparer.plan_rounds(bound, layout, state, selection[3])
        if isinstance(plan, DeviceRounds):
            plan = replace(plan, module_id=selection[2])
            self.require_round_execution([selection[3]])
        return plan, checks

    def assess_counterbalance_preparation(self, pending, space, device, scope_id, allocations, positions, ledger):
        intent = self.resolve_intent(pending)
        if intent.capability not in ('centrifuge', 'centrifuge_separation'):
            return None
        state = pending.physical_material_state()
        layout = space.preview(scope_id, state, allocations)
        owner, selection = self.devices.select(intent, layout, device, positions)
        bound, _ = owner.bind_selected(intent, selection, positions)
        if selection[3].get('sample_bucket_count') != 2:
            return None
        from culsma_os.device_manager.instruments.centrifuge.preparation.planning import CounterbalancePlanner
        plan = CounterbalancePlanner().plan_spin_preparation(pending.effect_id, bound, layout, state, selection[3], ledger)
        return plan

    def require_round_execution(self, capabilities):
        if self.gateway is not None:
            can_compile = self.gateway.method_compiler is not None
        else:
            # Offline previews have no live gateway. Receipt scope alone
            # says nothing about a driver's ability to compose a method.
            can_compile = all(c.get('round_exchange') == 'native_method' for c in capabilities)
        if can_compile and any(c.get('round_exchange') == 'os_dock' for c in capabilities):
            raise ValueError('PROCESSING_DOCK_ROUNDS_REQUIRE_OS_HANDOFF')
        if not can_compile and any('holders_per_round' not in c and c.get('round_exchange') != 'os_dock'
                                     for c in capabilities):
            raise ValueError('PROCESSING_ROUNDS_REQUIRE_METHOD_COMPILER')

    def bind_intent(self, intent, layout, device, physical_positions=None):
        return self.devices.bind_intent(intent, layout, device, physical_positions)
