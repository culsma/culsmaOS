"""Read-only model projection before a new program's first external effect."""
from copy import copy, deepcopy
from culsma.common.diagnostics import Diagnostic
from culsma.driver.interface import DriverResult, ExecutionStatus, GroupDriverResult
from culsma.pipeline.plan_nodes import PlanStepTree
from culsma.runtime.executor import run
from culsma_os.device_manager.models import TransferConstraintError, TransferLimitation
from culsma_os.driver_framework.adapters.semantic import LanguageActionAdapter
from ..models import OperationPreflightPort, ConditionPreflightPort
from .actions import ActionMapping
from culsma_os.resource_manager.interactors import SupplyProjection
from culsma_os.resource_manager.models import ConsumableContract, StockBasis
from .workflow_simulation import WorkflowSimulationInteractor


class ConsumableProjection:
    """A private transfer assessor and running balance, discarded after inspect()."""
    def __init__(self, assessor, stock):
        self.assessor = assessor
        self.stock = deepcopy(stock)
        self.supplies = SupplyProjection()
        self.projector = None
        self.deferred = set()
        self.shared_resources = {}

    def begin_group(self, planner, members):
        # Only the issuing driver can prove sharing inside this dispatch unit.
        shared = getattr(self.assessor, 'shared_resources', None)
        if not callable(shared) or not planner or any(
                (m.prepared.runtime_step.gate or {}).get('runtime_conditions') for m in members):
            return
        try:
            intents = tuple(planner.resolve_execution(m).intent for m in members)
        except (ValueError, NotImplementedError):
            return  # Normal per-member validation supplies the diagnostic.
        if all(i is not None for i in intents):
            self.shared_resources = shared(intents)

    def break_sequence(self):
        stop = getattr(self.projector, 'break_sequence', None)
        if stop is not None:
            stop()

    def assess_transfer(self, intent, bindings, expectations):
        factory = getattr(self.assessor, 'consumable_projection', None)
        if factory is None or any(row.get('status') == 'history_only' for row in self.stock.values()):
            self.deferred.add('transfer consumables')
            return self.assessor.assess_transfer(intent, bindings, expectations) if self.assessor else ()
        if self.projector is None:
            self.projector = factory(deepcopy(self.stock))
        checks, requirements = self.projector.project_transfer(intent, bindings, expectations)
        projected = ConsumableContract.projected(requirements)
        shared = self.shared_resources.get(intent.step_id, ()) if self.shared_resources else ()
        errors = []
        for requirement in projected:
            name = requirement.resource_id
            if name in shared:
                continue
            item = self.supplies.add_pickups(requirement, self.stock.get(name, {}))
            if item.basis in (StockBasis.UPPER_BOUND, StockBasis.UNKNOWN):
                self.deferred.add(f'confirmed availability of {name}')
            if item.remaining is not None and item.remaining < 0:
                errors.append(f"{name} requires {item.required} in total, at most {item.initial} available")
        if errors:
            raise ValueError('OS_CONSUMABLES_INSUFFICIENT: ' + ', '.join(errors))
        return checks


class ProgramPreflightInteractor:
    def __init__(self, space, snapshot, planners: dict[str, OperationPreflightPort], max_rounds=10000, motion=None, conditions: ConditionPreflightPort | None = None, *, read_state=None):
        self.space, self.snapshot = space, deepcopy(snapshot)
        self.read_state = read_state
        self.planners = dict(planners)
        self.max_rounds = max_rounds
        self.motion, self.conditions = motion, conditions

    def inspect(self, plan, state, scope_id, *, workflow=None, counterbalance=None, current=None, completed=()):
        if current is None and self.read_state is not None:
            current = self.read_state()
        # A concurrent preview or a subsequent batch must never see this ledger.
        local = copy(self)
        local.planners = dict(self.planners)
        transfer = self.planners.get('Mutation')
        inventory = ConsumableProjection(getattr(transfer, 'transfer_assessor', None),
                                         (current or {}).get('consumables', {}))
        if hasattr(transfer, 'transfer_assessor'):
            local.planners['Mutation'] = copy(transfer)
            local.planners['Mutation'].transfer_assessor = inventory
        data = {"plan": plan, "scope_id": scope_id, "confirmed": [], "schema": 3}
        if counterbalance is not None:
            data['workspace'] = {'counterbalance': counterbalance}
        if workflow is not None:
            data["workflow_simulation"] = workflow
        effects = PreflightEffectInteractor(data, local)
        effects.completed = tuple(completed)
        effects.inventory = inventory
        effects.motion_projection = None
        if self.motion is not None:
            try:
                self.motion.validate_routes(plan, scope_id)
                if current is None:
                    effects.motion_projection = self.motion.positions()
                else:
                    positions = current['positions']
                    if positions['status'] == 'unknown':
                        raise ValueError('SETUP_DEVICE_POSITION_UNKNOWN')
                    effects.motion_projection = positions['revision'], deepcopy(positions['current'] or {})
            except ValueError as error:
                effects.diagnostics.append(Diagnostic("PREFLIGHT_MOTION_REJECTED", str(error), plan.span))
        result = run(plan, LanguageActionAdapter(effects), state, max_scheduler_rounds=self.max_rounds)
        if result.ok and not effects.diagnostics and self.conditions is not None and effects.motion_projection is not None:
            try:
                effects.retained_conditions, effects.motion_projection = self.conditions.release(
                    effects.retained_conditions, effects.motion_projection)
            except ValueError as error:
                effects.diagnostics.append(Diagnostic("PREFLIGHT_CONDITION_RELEASE_REJECTED", str(error), plan.span))
        if effects.cursor != len(effects.completed):
            raise ValueError('BATCH_REPLAY_MISMATCH')
        diagnostics = [*effects.diagnostics, *(d for d in result.diagnostics if d.severity == "error")]
        if not result.ok and not any(d.severity == "error" for d in diagnostics):
            diagnostics.append(Diagnostic("PREFLIGHT_PROJECTION_INCOMPLETE", "Model projection did not finish", plan.span))
        # A restart skips completed steps. The original source load is not a new baseline.
        water = None
        if counterbalance and completed:
            inventory.deferred.add('counterbalance water after restart')
        elif counterbalance and not diagnostics:
            source = counterbalance['water_source']
            fills = (amount for check in effects.centrifuge_balance_estimates
                     for amount in check.get('planned_fill_uL', {}).values())
            water = inventory.supplies.water(source['labware'], source['well'], source['volume_uL'], fills)
        report = {
            "schema": "culsma_preflight_v1",
            "status": "rejected" if diagnostics else "passed",
            "configuration_revision": self.snapshot.configuration_revision,
            "projected_path_complete": result.ok,
            "checked_effects": effects.checked_effects,
            "system_id": (current or {}).get('system_id'),
            "consumables": inventory.supplies.counts(),
            "supply_estimates": inventory.supplies.estimates(water),
            "transfer_checks": effects.transfer_checks,
            "centrifuge_balance_estimates": effects.centrifuge_balance_estimates,
            "diagnostics": effects.diagnostic_records(diagnostics),
            "deferred_checks": ["vendor preparation and unadvertised parameter bounds", "live readiness",
                                *sorted(inventory.deferred), "physical outcomes and non-projected paths"],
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


class PreflightEffectInteractor(ActionMapping):
    """Project success in a private state; never create an execution resolution."""
    projection_only = True

    def __init__(self, data, preflight):
        super().__init__(data, None)
        self.preflight = preflight
        self.diagnostics = []
        self.transfer_limitations: dict[int, tuple[TransferLimitation, ...]] = {}
        from culsma_os.device_manager.instruments.centrifuge.preparation.state import CounterbalanceLedger
        resources = (data.get('workspace') or {}).get('counterbalance')
        self.counterbalance_ledger = CounterbalanceLedger(resources) if resources else None
        self.counterbalance_plan = None
        self.checked_effects = 0
        self.inventory = None
        self.completed = ()
        self.cursor = 0
        self.transfer_checks = []
        self.centrifuge_balance_estimates = []
        self.retained_conditions = ()

    def diagnostic_records(self, diagnostics):
        """Enrich only the report. Checkpoints retain standard language diagnostics."""
        records = [d.to_dict() for d in diagnostics]
        for index, limitations in self.transfer_limitations.items():
            records[index].update(device_id=self.preflight.snapshot.device_id,
                                  execution_mode=str(self.preflight.snapshot.mode),
                                  transfer_limitations=[
                                      {'requirement': item.requirement, 'status': item.status.value,
                                       'reason': item.reason} for item in limitations])
        return records

    def already_completed(self, unit):
        if self.cursor >= len(self.completed):
            return False
        if unit.effect_id != self.completed[self.cursor]:
            raise ValueError('BATCH_REPLAY_MISMATCH')
        self.cursor += 1
        return True

    def validate(self, pending):
        self.checked_effects += 1
        try:
            if self.inventory and pending.prepared.runtime_step.op != 'Mutation':
                self.inventory.break_sequence()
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
        except TransferConstraintError as error:
            step = pending.prepared.runtime_step
            device = self.preflight.snapshot
            reasons = ' '.join(f'{item.requirement} ({item.status.value}): {item.reason}'
                               for item in error.limitations)
            self.transfer_limitations[len(self.diagnostics)] = error.limitations
            self.diagnostics.append(Diagnostic(
                'PREFLIGHT_OPERATION_REJECTED', f'{error.code}: {device.device_id} ({device.mode}) — {reasons}',
                step.span, node_id=step.step_id))
        except (ValueError, NotImplementedError) as error:
            step = pending.prepared.runtime_step
            code = getattr(error, 'code', None)
            message = f'{code}: {error}' if code and not str(error).startswith(str(code)) else str(error)
            self.diagnostics.append(Diagnostic("PREFLIGHT_OPERATION_REJECTED", message, step.span, node_id=step.step_id))

    def execute_prepared(self, request):
        step = request.driver_step
        simulated = WorkflowSimulationInteractor.execute_step(self.data, step, projection=True)
        if simulated is not None:
            if self.inventory:
                self.inventory.break_sequence()
            return simulated
        if step.op in self.bootstrap_ops:
            return DriverResult.from_status(ExecutionStatus.PROJECTED, "PREFLIGHT_DECLARATION", {"internal": True})
        pending = self.prepare_effect(request)
        if not self.already_completed(pending):
            self.validate(pending)
        return DriverResult.from_status(ExecutionStatus.PROJECTED, "PREFLIGHT_PROJECTED", {"projection_only": True})

    def execute_group(self, request):
        pending = self.prepare_group_effect(request)
        if not self.already_completed(pending):
            if self.inventory:
                self.inventory.begin_group(self.preflight.planners.get('Mutation'), pending.members)
            try:
                for member in pending.members:
                    self.validate(member)
            finally:
                if self.inventory:
                    self.inventory.shared_resources = {}
        return GroupDriverResult(request.member_ids,
            tuple(DriverResult.from_status(ExecutionStatus.PROJECTED, "PREFLIGHT_PROJECTED", {"projection_only": True}) for member in pending.members))
