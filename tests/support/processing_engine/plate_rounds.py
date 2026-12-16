from dataclasses import replace
from culsma_os.device_manager.models import ExecutionFeedbackCapabilities
from tests.support.common import TestAddress
from tests.support.scheduler.batch_device import BatchDevicePort
from tests.support.processing_engine.processing_centrifuge_separation import SeparationContractFixture


class SpinBatchPort(BatchDevicePort):
    def describe_batch(self, plan):
        return {'member_step_ids': [op.intent.step_id for op in plan.operations],
                'resource_requirements': {'tips': sum(len(getattr(op.intent, 'aliquots', ()))
                                                      for op in plan.operations)}}


class FourPlates(SeparationContractFixture):
    outcome = 'completed'

    def build(self, context):
        _, snapshot, _, _, mapper = super().build(context)
        self.port = SpinBatchPort()
        self.port.outcome = self.outcome
        plates = list('ABCD')
        cap = {'labware': plates, 'sample_bucket_count': 2, 'balance_labware': 'D',
               'balance_policy': {'rated_imbalance_mg': 50000, 'tolerance_factor': .5}}
        snapshot = replace(snapshot, feedback_capabilities=ExecutionFeedbackCapabilities(('operation', 'batch')),
                           processing_capabilities={'centrifuge': {'rotor': cap}},
                           labware_geometries={p: (8, 12) for p in plates})
        slots = {f'entry.s{2+3*i}::well::A1::alloc': TestAddress(p, 'A1') for i, p in enumerate(plates)}
        slots['entry.s0::alloc'] = TestAddress('source', '1')
        limits = {(a.labware, a.well): 2200 for a in slots.values()}
        self.port.set_layout(limits, plates)
        return self.port, snapshot, slots, limits, mapper


class ShakerFixture(FourPlates):
    def build(self, context):
        port, device, slots, limits, mapper = super().build(context)
        capability = {'labware': list('ABCD'), 'plates_per_round': 1}
        return port, replace(device, processing_capabilities={self.operation: {'hhs': capability}}), slots, limits, mapper
