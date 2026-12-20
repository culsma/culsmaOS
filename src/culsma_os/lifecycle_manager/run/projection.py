"""Collect typed operations in private language state, without execution claims."""
from culsma_os.driver_framework.models import DeviceRounds
from culsma.driver.interface import DriverResult, ExecutionStatus, GroupDriverResult
from culsma.pipeline.plan_nodes import PlanStepTree
from culsma.runtime.executor import RuntimeExecutor
from culsma_os.driver_framework.adapters.semantic import LanguageActionAdapter
from culsma_os.driver_framework.models import BatchOperation
from culsma_os.program_manager.interactors.preflight import PreflightEffectInteractor
from culsma_os.program_manager.interactors.workflow_simulation import WorkflowSimulationInteractor


class RunProjection:
    def __init__(self, host):
        self.host = host

    def project_remaining_actions(self, checkpoint):
        data = self.host.decode_checkpoint(checkpoint)
        if data['finished']:
            return (), ()
        if self.host.preflight is None:
            raise ValueError('BATCH_PROJECTION_UNAVAILABLE')
        effects = ProjectedActions(data, self.host.preflight, self.host.codec)
        motion = self.host.preflight.motion
        effects.motion_projection = motion.positions() if motion is not None else None
        pending = data["pending"]
        if pending is None:
            raise ValueError("BATCH_PROJECTION_UNAVAILABLE")
        receipt = effects.project_pending(pending)
        result = RuntimeExecutor.resume(data["state"], LanguageActionAdapter(effects),
                                        step_id=pending.step_id, receipt=receipt)
        if not result.ok or effects.diagnostics:
            raise ValueError('BATCH_PROJECTION_REJECTED')
        if effects.units and self.host.codec.fingerprint(effects.units[0]) != self.host.codec.fingerprint(data['pending']):
            raise ValueError('BATCH_PROJECTION_PREFIX_MISMATCH')
        if effects.batch_conditions is not None:
            effects.operations.extend(effects.batch_conditions.finish())
        return tuple(effects.units), tuple(effects.operations)


class ProjectedActions(PreflightEffectInteractor):
    def __init__(self, data, preflight, codec):
        super().__init__(data, preflight)
        self.codec = codec
        self.units, self.operations = [], []
        from culsma_os.scheduler.conditions import BatchProcessingConditionInteractor
        self.batch_conditions = (BatchProcessingConditionInteractor(preflight.conditions.processing, preflight.snapshot)
            if preflight.conditions is not None else None)
        self.allocations = tuple(s for p in data['plan'].plans for s in PlanStepTree.leaves(p.steps) if s.op == 'AllocContainer')

    def project_pending(self, pending):
        """Include the prepared first action and project only its unstarted suffix."""
        self.continue_after(pending)
        return self.project_action(pending)

    def project_action(self, pending):
        from culsma_os.program_manager.models import PendingEffectGroup
        self.units.append(pending)
        reply = DriverResult.from_status(ExecutionStatus.PROJECTED, "BATCH_PROJECTED", {"projection_only": True})
        if isinstance(pending, PendingEffectGroup):
            for member in pending.members:
                self.collect(member)
            return GroupDriverResult(tuple(m.step_id for m in pending.members), (reply,) * len(pending.members))
        self.collect(pending)
        return reply

    def collect(self, pending):
        preflight = self.preflight
        if self.batch_conditions is not None:
            self.operations.extend(self.batch_conditions.before_effect(pending))
        moves = ()
        if preflight.motion is not None and self.motion_projection is not None:
            revision, positions = self.motion_projection
            moves, _ = preflight.motion.route_intents(pending, self.allocations, positions, revision)
        self.validate(pending)
        if self.diagnostics or self.retained_conditions:
            raise ValueError('BATCH_RETAINED_CONDITION_UNSUPPORTED' if self.retained_conditions else 'BATCH_PROJECTION_REJECTED')
        positions = self.motion_projection[1] if self.motion_projection is not None else None
        layout = preflight.space.preview(self.data['scope_id'], pending.physical_material_state(), self.allocations)
        for ordinal, move in enumerate(moves):
            self.operations.append(BatchOperation(f'{pending.effect_id}/motion/{ordinal}', move, layout.bindings))
        if self.counterbalance_plan is not None:
            self.operations.extend(self.counterbalance_plan.operations)
            return
        planner = preflight.planners[pending.prepared.runtime_step.op]
        intent = planner.preflight(pending, preflight.space, preflight.snapshot,
            self.data['scope_id'], self.allocations, physical_positions=positions)
        if isinstance(intent, DeviceRounds):
            self.operations.extend(intent.operations(pending.effect_id, layout.bindings))
        elif intent is not None:
            description = self.batch_conditions.describe(pending,intent,layout,positions) if self.batch_conditions is not None else {}
            expected_material = ()
            if hasattr(intent, 'aliquots'):
                context = planner.prepare_context(layout.run_id, layout, preflight.snapshot, pending.physical_material_state())
                expected_material = context.expected_material
            self.operations.append(BatchOperation(pending.effect_id, intent, layout.bindings, description,
                                                  expected_material=expected_material))
        from culsma_os.program_manager.interactors.magnetic_intents import MagneticEnvironmentInteractor
        if self.batch_conditions is not None and MagneticEnvironmentInteractor.ends_field_scope(pending.prepared.runtime_step):
            self.operations.extend(self.batch_conditions.finish())

    def execute_prepared(self, request):
        step = request.driver_step
        simulated = WorkflowSimulationInteractor.execute_step(self.data, step, projection=True)
        if simulated is not None:
            return simulated
        if step.op in self.bootstrap_ops:
            return DriverResult.from_status(ExecutionStatus.PROJECTED, 'BATCH_DECLARATION', {'internal': True})
        return self.project_action(self.prepare_effect(request))

    def execute_group(self, request):
        return self.project_action(self.prepare_group_effect(request))
