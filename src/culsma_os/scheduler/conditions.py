"""Run-owned retained conditions and separately journaled OS release effects."""
from uuid import uuid4
from culsma_os.device_manager.instruments.magnet.receipts import MagneticReleaseReceipt
from culsma_os.device_manager.instruments.execution_models import MagneticReleaseIntent
from culsma_os.system.layout.models import ResolvedContainerRef
from culsma_os.driver_framework.models import PlanContext


class ProcessingConditionInteractor:
    def __init__(self, evidence, gateway, resource, motions=None, preparation=None):
        self.evidence, self.gateway, self.resource = evidence, gateway, resource
        from culsma_os.device_manager.instruments.magnet.interactors import MagnetExecutionPreparationInteractor
        self.preparation = preparation or MagnetExecutionPreparationInteractor(gateway)
        self.motions = motions

    def activations(self, run_id):
        return tuple(a for a in self.evidence.attempts_for_run(run_id)
                     if a.context.get("description", {}).get("retained_condition", {}).get("kind") == "magnetic_field")

    def release_id(self, activation):
        return f"{activation.effect_id}/condition-release"

    def release_completed(self, activation):
        attempt = self.evidence.find_attempt(self.release_id(activation))
        fact = self.evidence.find_evidence(self.release_id(activation))
        condition = activation.context["description"]["retained_condition"]
        passive = condition.get("release_kind") == "remove_labware"
        if passive and (self.motions is None or not self.motions.condition_release_registered(activation)):
            return False
        return (attempt is not None and attempt.matches_evidence(fact)
                and fact.run_id == activation.run_id and fact.mode == activation.mode
                and attempt.context["configuration_revision"] == activation.context["configuration_revision"]
                and fact.outcome == "completed" and MagneticReleaseReceipt.confirms_release(activation, fact.payload))

    def outstanding(self, run_id):
        return tuple(a for a in self.activations(run_id) if not self.release_completed(a))

    def is_release_attempt(self, attempt):
        return any(self.release_id(a) == attempt.effect_id for a in self.activations(attempt.run_id))

    def resume_operations(self, run_id, operations):
        """Restore an already active condition and its original release, never its activation."""
        from dataclasses import replace
        from culsma_os.driver_framework.models import BatchOperation
        active = self.outstanding(run_id)
        if not active:
            return operations
        if len(active) != 1 or not operations:
            raise ValueError('PROCESSING_CONDITION_ACTIVATION_UNCERTAIN')
        activation = active[0]
        receipt = self.evidence.find_evidence(activation.effect_id)
        if not activation.matches_evidence(receipt) or receipt.payload.get('completion_coverage') != 'operator_confirmed_prefix':
            raise ValueError('PROCESSING_CONDITION_ACTIVATION_UNCERTAIN')
        parent = self.evidence.find_attempt(receipt.payload['root_effect_id'])
        steps = parent.context['description']['execution_batch']['members']
        release_id = self.release_id(activation)
        indices = [s['effect_id'] for s in steps]
        start, end = indices.index(operations[0].effect_id), indices.index(release_id)
        segment = operations[:end-start]
        if (start >= end or [op.effect_id for op in segment] != indices[start:end]
                or steps[end]['description'].get('system_effect') != 'condition_release'):
            raise ValueError('BATCH_REPLAY_MISMATCH')
        description = activation.context['description']
        targets = tuple(ResolvedContainerRef(t) for t in description['retained_condition']['targets'])
        intent = MagneticReleaseIntent(release_id, targets, activation.context['step_id'])
        first = operations[0]
        condition = {'producer_step_id': intent.producer_step_id, 'module_id': description['module_id'],
                     **description['retained_condition']}
        first = replace(first, description={**first.description, 'initial_condition': condition})
        release = BatchOperation(release_id, intent, first.bindings, steps[end]['description'])
        return (first, *segment[1:], release, *operations[len(segment):])

    def before_effect(self, run_id, pending):
        if not self.activations(run_id) or self.evidence.find_attempt(pending.effect_id) is not None:
            return True
        from culsma_os.program_manager.interactors.magnetic_intents import MagneticEnvironmentInteractor
        if (not MagneticEnvironmentInteractor().retains(pending)
                or MagneticEnvironmentInteractor.starts_field_scope(pending)):
            # Completed releases are settled idempotently, including crash recovery.
            self.finish(run_id)
        return True

    def after_effect(self, run_id, pending):
        from culsma_os.program_manager.interactors.magnetic_intents import MagneticEnvironmentInteractor
        if MagneticEnvironmentInteractor.ends_field_scope(pending.prepared.runtime_step):
            self.finish(run_id)

    def finish(self, run_id):
        for activation in self.activations(run_id):
            release_id = self.release_id(activation)
            attempted = self.evidence.find_attempt(release_id)
            if self.release_completed(activation):
                self.resource.settle(attempted.attempt_id, self.evidence.find_evidence(release_id))
                continue
            if attempted is not None:
                raise ValueError("PROCESSING_CONDITION_RELEASE_UNCERTAIN")
            fact = self.evidence.find_evidence(activation.effect_id)
            if fact is None or fact.outcome != "completed":
                raise ValueError("PROCESSING_CONDITION_ACTIVATION_UNCERTAIN")
            desc = activation.context["description"]
            targets = tuple(ResolvedContainerRef(t) for t in desc["retained_condition"]["targets"])
            intent = MagneticReleaseIntent(release_id, targets, activation.context["step_id"])
            fields = {key: activation.context[key] for key in PlanContext.__dataclass_fields__}
            fields["resource_ids"] = tuple(fields["resource_ids"])
            context = PlanContext(**fields)
            plan = self.preparation.prepare_release(release_id, intent, context)
            # No-action preparation proves a live condition before any removal.
            if desc["retained_condition"].get("release_kind") == "remove_labware":
                if self.motions is None:
                    raise ValueError("PROCESSING_RELEASE_MOTION_UNAVAILABLE")
                self.motions.finish_condition(activation)
            attempt_id = str(uuid4())
            permit = self.resource.begin(plan, attempt_id)
            try:
                self.resource.require_consumables(plan)
                self.resource.validate_permit(permit)
                attempt = self.resource.system_state.record_intent(plan, attempt_id)
                self.resource.authorize_dispatch(permit)
                receipt = self.gateway.execute(plan, permit, attempt_id)
                value = self.resource.system_state.apply(self.evidence.normalize(attempt, receipt))
                if not self.release_completed(activation):
                    raise ValueError("PROCESSING_CONDITION_RELEASE_UNCERTAIN")
                self.resource.settle(attempt_id, value)
            except BaseException:
                if self.evidence.find_attempt(release_id) is None:
                    self.resource.abandon_preparation(permit)
                raise


class ProcessingConditionProjectionInteractor:
    """Project passive condition releases locally; never prepare or execute a device."""
    def __init__(self, processing, space, snapshot, placement):
        self.processing, self.space = processing, space
        self.snapshot, self.placement = snapshot, placement

    def before_effect(self, pending, retained, projected):
        from culsma_os.program_manager.interactors.magnetic_intents import MagneticEnvironmentInteractor
        if retained and (not MagneticEnvironmentInteractor().retains(pending)
                         or MagneticEnvironmentInteractor.starts_field_scope(pending)):
            return self.release(retained, projected)
        return retained, projected

    def after_effect(self, pending, allocations, retained, projected):
        from culsma_os.program_manager.interactors.magnetic_intents import MagneticEnvironmentInteractor
        retained = self.retain_after_effect(pending, allocations, retained, projected)
        if MagneticEnvironmentInteractor.ends_field_scope(pending.prepared.runtime_step):
            return self.release(retained, projected)
        return retained, projected

    def retain_after_effect(self, pending, allocations, retained, projected):
        from culsma_os.device_manager.instruments.execution_models import MagneticSeparationIntent, ProjectedConditionRelease
        if pending.prepared.runtime_step.op != 'sep':
            return retained
        intent = self.processing.resolve_intent(pending)
        if not isinstance(intent, MagneticSeparationIntent):
            return retained
        layout = self.space.preview(self.space.scope_for_effect(pending), pending.physical_material_state(), allocations)
        _, module = self.processing.bind_intent(intent, layout, self.snapshot, projected[1])
        capability = self.snapshot.processing_capabilities[intent.capability][module]
        destination = capability.get('release_destination')
        if destination is None:
            return retained
        if any(condition.module_id == module for condition in retained):
            raise ValueError('PROCESSING_CONDITION_ALREADY_RETAINED')
        labware = next(b.labware for b in layout.bindings if b.reference in intent.targets)
        return (*retained, ProjectedConditionRelease(module, labware, f'module:{module}', destination))

    def release(self, retained, projected):
        for condition in retained:
            projected = self.placement.project_move(condition.labware, condition.source,
                                                    condition.destination, projected)
        return (), projected


class BatchProcessingConditionInteractor:
    """Plan driver-managed retained conditions; no device calls or state registration."""
    def __init__(self, processing, snapshot):
        self.processing, self.snapshot = processing, snapshot
        self.retained = []
        self.retained_environment = None

    @staticmethod
    def field_environment(pending):
        """Keep the source ENV identity, including its source span, through a batch."""
        from culsma_os.program_manager.interactors.magnetic_intents import MagneticEnvironmentInteractor
        step = pending.prepared.runtime_step
        if not MagneticEnvironmentInteractor.has_outer_field(step):
            return None
        gate = step.gate or {}
        return gate.get('env_layers', [{'env': gate.get('env', {})}])

    def before_effect(self, pending):
        from culsma_os.program_manager.interactors.magnetic_intents import MagneticEnvironmentInteractor
        new_scope = MagneticEnvironmentInteractor.starts_field_scope(pending)
        environment = self.field_environment(pending)
        if (self.retained and self.retained_environment is not None
                and environment is not None and environment != self.retained_environment):
            return self.finish()
        return () if MagneticEnvironmentInteractor().retains(pending) and not new_scope else self.finish()

    def describe(self, pending, intent, layout, positions):
        from dataclasses import asdict
        from culsma_os.device_manager.instruments.execution_models import MagneticSeparationIntent
        if not isinstance(intent, MagneticSeparationIntent):
            return {}
        _, module = self.processing.bind_intent(intent, layout, self.snapshot, positions)
        capability = self.snapshot.processing_capabilities[intent.capability][module]
        if capability.get('condition_release') != 'driver_managed_removal' or capability.get('batch_condition_release') is not True:
            raise ValueError('BATCH_RETAINED_CONDITION_UNSUPPORTED')
        if self.retained:
            raise ValueError('PROCESSING_CONDITION_ALREADY_RETAINED')
        condition={'kind':'magnetic_field','release_kind':'driver_managed_removal',
                   'targets':[target.container_id for target in intent.targets]}
        self.retained.append((pending.effect_id, intent, module, layout.bindings))
        self.retained_environment = self.field_environment(pending)
        return {'operation_kind':'magnetic_separation','module_id':module,
                'retained_condition':condition,'request':asdict(intent)}

    def finish(self):
        from dataclasses import asdict
        from culsma_os.driver_framework.models import BatchOperation
        result=[]
        for effect_id, producer, module, bindings in self.retained:
            release_id=effect_id+'/condition-release'
            intent=MagneticReleaseIntent(release_id,producer.targets,producer.step_id)
            result.append(BatchOperation(release_id,intent,bindings,
                {'operation_kind':'magnetic_release','module_id':module,'system_effect':'condition_release',
                 'request':asdict(intent),'phases':{'verify_removed':'returned'}}))
        self.retained=[]
        self.retained_environment = None
        return tuple(result)
