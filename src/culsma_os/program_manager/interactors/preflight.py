"""Read-only model projection before a new program's first external effect."""
from copy import deepcopy
from culsma.common.diagnostics import Diagnostic
from culsma.driver.base import DriverResult
from culsma.driver.groups import GroupDriverResult
from culsma.pipeline.plan_nodes import PlanStepTree
from culsma.runtime.executor import run
from culsma_os.driver_framework.adapters.semantic import SemanticReplayDriver
from ..models import OperationPreflightPort, ConditionPreflightPort
from .replay import ReplayEffectInteractor
from .workflow_simulation import WorkflowSimulationInteractor


class ProgramPreflightInteractor:
    def __init__(self, space, snapshot, planners: dict[str, OperationPreflightPort], max_rounds=10000, motion=None, conditions: ConditionPreflightPort | None = None):
        self.space, self.snapshot = space, deepcopy(snapshot)
        self.planners = dict(planners)
        self.max_rounds = max_rounds
        self.motion, self.conditions = motion, conditions

    def inspect(self, plan, state, scope_id, *, workflow=None, counterbalance=None):
        projection = deepcopy(state)
        data = {"plan": plan, "scope_id": scope_id, "confirmed": [], "schema": 3}
        if counterbalance is not None:
            data['workspace'] = {'counterbalance': counterbalance}
        if workflow is not None:
            data["workflow_simulation"] = workflow
        effects = PreflightEffectInteractor(data, projection, self)
        effects.motion_projection = None
        if self.motion is not None:
            try:
                self.motion.validate_routes(plan, scope_id)
                effects.motion_projection = self.motion.positions()
            except ValueError as error:
                effects.diagnostics.append(Diagnostic("PREFLIGHT_MOTION_REJECTED", str(error), plan.span))
        result = run(plan, SemanticReplayDriver(effects), projection, max_scheduler_rounds=self.max_rounds)
        if result.ok and not effects.diagnostics and self.conditions is not None and effects.motion_projection is not None:
            try:
                effects.retained_conditions, effects.motion_projection = self.conditions.release(
                    effects.retained_conditions, effects.motion_projection)
            except ValueError as error:
                effects.diagnostics.append(Diagnostic("PREFLIGHT_CONDITION_RELEASE_REJECTED", str(error), plan.span))
        diagnostics = [*effects.diagnostics, *(d for d in result.diagnostics if d.severity == "error")]
        if not result.ok and not any(d.severity == "error" for d in diagnostics):
            diagnostics.append(Diagnostic("PREFLIGHT_PROJECTION_INCOMPLETE", "Model projection did not finish", plan.span))
        report = {
            "schema": "culsma_preflight_v1",
            "status": "rejected" if diagnostics else "passed",
            "configuration_revision": self.snapshot.configuration_revision,
            "projected_path_complete": result.ok,
            "checked_effects": effects.checked_effects,
            "transfer_checks": effects.transfer_checks,
            "centrifuge_balance_estimates": effects.centrifuge_balance_estimates,
            "diagnostics": [d.to_dict() for d in diagnostics],
            "deferred_checks": ["vendor preparation and unadvertised parameter bounds", "live readiness and consumables", "physical outcomes and non-projected paths"],
        }
        if self.snapshot.supports_transfer is None:
            report["deferred_checks"].append("legacy device has no explicit transfer capability declaration")
        return report, diagnostics

    def validate_effect(self, pending, plan, scope_id, physical_positions=None):
        step = pending.prepared.runtime_step
        planner = self.planners.get(step.op)
        if planner is None:
            raise ValueError("PREFLIGHT_OPERATION_UNSUPPORTED")
        allocations = tuple(s for protocol in plan.plans for s in PlanStepTree.leaves(protocol.steps) if s.op == "AllocContainer")
        assess = getattr(planner, 'assess_preflight', None)
        if assess is not None:
            _, checks = assess(pending, self.space, self.snapshot, scope_id, allocations, physical_positions)
            return checks
        planner.preflight(pending, self.space, self.snapshot, scope_id, allocations, physical_positions=physical_positions)
        return ()


class PreflightEffectInteractor(ReplayEffectInteractor):
    """Project success in a private state; never create an execution resolution."""
    def __init__(self, data, state, preflight):
        super().__init__(data, state, None)
        self.preflight = preflight
        self.diagnostics = []
        from culsma_os.device_manager.instruments.centrifuge.preparation.state import CounterbalanceLedger
        resources = (data.get('workspace') or {}).get('counterbalance')
        self.counterbalance_ledger = CounterbalanceLedger(resources) if resources else None
        self.counterbalance_plan = None
        self.checked_effects = 0
        self.transfer_checks = []
        self.centrifuge_balance_estimates = []
        self.retained_conditions = ()

    def validate(self, pending):
        self.checked_effects += 1
        try:
            if self.preflight.motion is not None and self.motion_projection is not None:
                allocations = tuple(s for p in self.data["plan"].plans for s in PlanStepTree.leaves(p.steps) if s.op == "AllocContainer")
                if self.preflight.conditions is not None:
                    self.retained_conditions, self.motion_projection = self.preflight.conditions.before_effect(
                        pending, self.retained_conditions, self.motion_projection)
                self.motion_projection = self.preflight.motion.validate_preflight(pending, allocations, self.motion_projection)
            self.counterbalance_plan = None
            positions = self.motion_projection[1] if self.motion_projection is not None else None
            planner = self.preflight.planners.get(pending.prepared.runtime_step.op)
            if self.counterbalance_ledger and hasattr(planner, 'assess_counterbalance_preparation'):
                allocations = tuple(s for p in self.data['plan'].plans for s in PlanStepTree.leaves(p.steps) if s.op == 'AllocContainer')
                self.counterbalance_plan = planner.assess_counterbalance_preparation(
                    pending, self.preflight.space, self.preflight.snapshot, self.data['scope_id'],
                    allocations, positions, self.counterbalance_ledger)
            if self.counterbalance_plan is None:
                checks = self.preflight.validate_effect(pending, self.data["plan"], self.data["scope_id"], positions)
            else:
                checks = list(self.counterbalance_plan.checks)
                transfer = self.preflight.planners['Mutation']
                for operation in self.counterbalance_plan.operations:
                    if 'counterbalance_fill' in operation.description:
                        transfer.preparation.validate_intent(operation.intent, self.preflight.snapshot)
                        if transfer.transfer_assessor is not None:
                            checks.extend(transfer.transfer_assessor.assess_transfer(
                                operation.intent, operation.bindings, operation.expected_material))
            for check in checks:
                if check.get('check') == 'centrifuge_balance':
                    self.centrifuge_balance_estimates.append(check)
                    continue
                self.transfer_checks.append(check)
                if check['status'] == 'incompatible':
                    raise ValueError(check['message'])
            if self.preflight.conditions is not None and self.motion_projection is not None:
                self.retained_conditions, self.motion_projection = self.preflight.conditions.after_effect(
                    pending, allocations, self.retained_conditions, self.motion_projection)
        except (ValueError, NotImplementedError) as error:
            step = pending.prepared.runtime_step
            self.diagnostics.append(Diagnostic("PREFLIGHT_OPERATION_REJECTED", str(error), step.span, node_id=step.step_id))

    def execute(self, step):
        simulated = WorkflowSimulationInteractor.execute_step(self.data, step)
        if simulated is not None:
            return simulated
        if step.op in self.bootstrap_ops:
            return DriverResult(True, "PREFLIGHT_DECLARATION", {"internal": True})
        self.validate(self.prepare_effect(step))
        return DriverResult(True, "PREFLIGHT_PROJECTED", {"projection_only": True})

    def execute_group(self, request):
        pending = self.prepare_group_effect(request)
        for member in pending.members:
            self.validate(member)
        return GroupDriverResult(request.source_member_ids,
            tuple(DriverResult(True, "PREFLIGHT_PROJECTED", {"projection_only": True}) for member in pending.members))
