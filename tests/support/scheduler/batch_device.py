from types import SimpleNamespace
from tests.support.common import FakeDevicePort


class BatchDevicePort(FakeDevicePort):
    execution_mode = 'batch'

    def __init__(self):
        super().__init__()
        self.outcome = 'completed'
        self.before_return = None

    def prepare_batch(self, step_id, operations):
        return SimpleNamespace(step_id=step_id, operations=operations)

    def describe_batch(self, plan):
        return {'member_step_ids': [o.intent.step_id for o in plan.operations],
                'resource_requirements': {'tips': sum(len(o.intent.aliquots) for o in plan.operations)}}

    def execute(self, plan, attempt_id):
        self.executions.append((plan, attempt_id))
        count = self.describe_batch(plan)['resource_requirements']['tips'] if self.outcome == 'completed' else 0
        self.remaining -= count
        if self.before_return is not None:
            self.before_return()
        return {'outcome': self.outcome, 'mode': 'simulation', 'step_id': plan.step_id,
                'configuration_revision': 'r1', 'consumed_resources': {'tips': count} if count else {},
                'payload': {'source': 'batch-test-double', 'feedback_scope': 'batch'}}
