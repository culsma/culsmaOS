"""Preserve a device receipt boundary around each auxiliary fill."""
from collections import Counter
from dataclasses import replace
from uuid import uuid4

from culsma_os.device_manager.instruments import execution_models as instruments
from culsma_os.device_manager.instruments.pipetting import models as pipetting
from culsma_os.driver_framework.models import BatchOperation, ExecutionBatchIntent, MaterialExpectation, PlanContext, PreparedDevicePlan
from culsma_os.event_journal.models import ExecutionEvidence
from culsma_os.program_manager.interactors.codec import RuntimeCheckpointCodecInteractor
from culsma_os.device_manager.layout.models import LabwareMoveIntent, ResolvedContainerRef, SpaceBinding


class BatchStageCodec(RuntimeCheckpointCodecInteractor):
    """Only these station action types may be restored from a recorded run."""
    types = {**RuntimeCheckpointCodecInteractor.types, **{cls.__name__: cls for cls in (
        BatchOperation, ExecutionBatchIntent, MaterialExpectation, PlanContext,
        SpaceBinding, ResolvedContainerRef, LabwareMoveIntent,
        instruments.ProcessingMaterialVolume, instruments.EnvironmentCondition, instruments.ProcessingWaveIntent,
        instruments.ThermalHoldIntent, instruments.OrbitalShakeIntent, instruments.VortexIntent,
        instruments.ProcessingMethodProfile, instruments.CentrifugeIntent, instruments.MagneticReleaseIntent,
        instruments.MagneticSeparationIntent, pipetting.TransferIntent, pipetting.TransferAliquot,
        pipetting.MagneticFlowthroughTransferIntent, pipetting.CentrifugeSupernatantTransferIntent,
        pipetting.CentrifugePelletTransferIntent, pipetting.PipetteMixIntent)}}


class AcknowledgedBatchStages:
    @staticmethod
    def split_at_required_receipts(operations):
        stages, consecutive = [], []
        for operation in operations:
            if 'counterbalance_fill' in operation.description:
                if consecutive:
                    stages.append(tuple(consecutive))
                    consecutive.clear()
                stages.append((operation,))
            else:
                consecutive.append(operation)
        if consecutive:
            stages.append(tuple(consecutive))
        return tuple(stages)

    @classmethod
    def freeze_dispatch_stages(cls, intent, context):
        codec = BatchStageCodec()
        stages = cls.split_at_required_receipts(intent.operations)
        return codec.dumps((context, stages))

    @staticmethod
    def prepare_device_batch_for_stage(gateway, parent_id, step_id, index, operations, context):
        stage_context = replace(context, expected_material=operations[0].expected_material)
        stage_intent = ExecutionBatchIntent(f'{step_id}/stage/{index}', operations)
        return gateway.prepare_batch(f'{parent_id}/stage/{index}', stage_intent, stage_context, operations[0].bindings)

    @classmethod
    def prepare_stages_for_dispatch(cls, gateway, effect_id, intent, context, members):
        stages = cls.split_at_required_receipts(intent.operations)
        requirements = Counter()
        stage_for_effect = {}
        for index, operations in enumerate(stages, 1):
            stage = cls.prepare_device_batch_for_stage(gateway, effect_id, intent.step_id, index, operations, context)
            requirements.update(stage.description.get('resource_requirements', {}))
            stage_for_effect.update((op.effect_id, stage.effect_id) for op in operations)
        for member in members:
            member['stage_effect_id'] = stage_for_effect[member['effect_id']]
        description = {'resource_requirements': dict(requirements),
                       'dispatch_stages': cls.freeze_dispatch_stages(intent, context)}
        return PreparedDevicePlan(effect_id, intent, context, None, description)

    @staticmethod
    def execute_stages_in_receipt_order(scheduler, root, permit, *, allow_dispatch=True):
        """One persistent attempt per stage. An outstanding attempt is never resubmitted."""
        evidence = scheduler.evidence
        context, stages = BatchStageCodec().loads(root.context['description']['dispatch_stages'])
        if context.run_id != root.run_id or context.resource_ids != permit.resources or context.mode != root.mode:
            raise ValueError('BATCH_STAGE_CONTEXT_MISMATCH')
        completed = []
        for index, operations in enumerate(stages, 1):
            stage_id = f'{root.effect_id}/stage/{index}'
            fact = evidence.find_evidence(stage_id)
            if fact is None:
                if evidence.find_attempt(stage_id) is not None:
                    raise ValueError(f'BATCH_STAGE_RECEIPT_MISSING: {index}')
                if not allow_dispatch or scheduler.tasks.get(root.run_id).status == 'paused':
                    return None
                if evidence.cancellation_requested(root.run_id):
                    raise ValueError('BATCH_STAGE_CANCELLED')
                scheduler.resource.validate_active_permit(permit)
                scheduler.operations.space.validate_snapshot(root.run_id, context.layout_revision)
                gateway = scheduler.operations.gateway
                plan = AcknowledgedBatchStages.prepare_device_batch_for_stage(
                    gateway, root.effect_id, root.context['step_id'], index, operations, context)
                description = {**plan.description, 'batch_parent': root.effect_id,
                               'member_effect_ids': root.context['member_effect_ids']}
                if len(operations) == 1 and 'counterbalance_fill' in operations[0].description:
                    description.update(operations[0].description)
                    description['fill_effect_id'] = operations[0].effect_id
                plan = replace(plan, description=description)
                scheduler.resource.require_consumables(plan)
                attempt = scheduler.resource.system_state.record_intent(plan, str(uuid4()))
                receipt = gateway.execute_batch_stage(plan, permit, root, index, attempt.attempt_id)
                fact = scheduler.resource.system_state.apply(evidence.normalize(attempt, receipt))
            if fact.outcome != 'completed':
                raise ValueError(f'BATCH_STAGE_INCOMPLETE: {index} {fact.outcome}')
            completed.append(fact.evidence_id)
        return scheduler.resource.system_state.apply(ExecutionEvidence(root.attempt_id + ':receipt', root.run_id, root.effect_id,
            root.attempt_id, root.mode, 'completed', {'stage_receipts': completed}, {}))
