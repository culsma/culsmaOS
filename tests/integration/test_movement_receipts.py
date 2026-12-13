"""OS composition and SQLite restart with synthetic receipts only. No driver dispatch."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from culsma_os.driver_framework.interactors import NormalizedReceiptInteractor
from culsma_os.driver_framework.models import PlanContext
from tests.support.common import FakeSessionFactory


class TransportFixture(FakeSessionFactory):
    def build(self, context):
        port, snapshot, bindings, capacities, mapper = super().build(context)
        snapshot = replace(snapshot, mode='physical', motion_capabilities={
            'initial_locations': {'plate': 'D1'}, 'destinations': ['D1', 'D2']})
        return port, snapshot, bindings, capacities, mapper


@pytest.mark.integration
@pytest.mark.parametrize('batch', [False, True])
def test_completed_move_survives_restart_until_posted(tmp_path, batch):
    factory = TransportFixture()
    request = dict(step_id='move', labware='plate', source='D1', destination='D2', position_revision=0)
    description = dict(operation_kind='labware_move', motion_intent=request)
    member = dict(step_id='move', effect_id='transport', description=description)
    operation = 'batch' if batch else 'move'
    plan = SimpleNamespace(context=PlanContext('run', 'fake', 'physical', 'r1', 'layout', 'calibration', ()),
        effect_id='root' if batch else 'transport', intent=SimpleNamespace(step_id=operation),
        description=dict(operation_kind='batch', execution_batch={'members': [member]}) if batch else description)
    payload = {} if batch else dict(operation_kind='labware_move', request=request,
                                    phases={'move': 'returned'}, position_measured=False)
    app = factory.open(tmp_path)
    try:
        app.client.start()
        workspace = app.client.lifecycle.operations.resource.workspace
        journal = app.client.lifecycle.evidence
        attempt = workspace.record_intent(plan, 'attempt')
        receipt = NormalizedReceiptInteractor().map(plan, dict(mode='physical', outcome='completed',
            configuration_revision='r1', step_id=operation, consumed_resources={}, payload=payload))
        root = journal.ingest(journal.normalize(attempt, receipt))
        if batch:
            child, fact = journal.project_batch_member(attempt, member)
            assert fact.payload['shared_evidence_id'] == root.evidence_id
            assert fact.payload['completion_coverage'] == 'derived_from_batch'
            assert 'position_measured' not in fact.payload
        else:
            assert root.payload['position_measured'] is False
        assert workspace.positions.positions() == (0, {'plate': 'D1'})
    finally:
        app.close()

    app = factory.open(tmp_path)
    try:
        app.client.start()
        workspace = app.client.lifecycle.operations.resource.workspace
        journal = app.client.lifecycle.evidence
        pending, = journal.pending_for_device('fake')
        assert pending.attempt.effect_id == 'transport'
        assert workspace.positions.positions() == (0, {'plate': 'D1'})
        assert app.client.lifecycle.operations.motions.reconcile_attempt(pending.attempt)
        assert journal.pending_for_device('fake') == ()
        assert workspace.positions.positions() == (1, {'plate': 'D2'})
        assert app.client.lifecycle.operations.motions.reconcile_attempt(pending.attempt)
        assert workspace.positions.positions() == (1, {'plate': 'D2'})
    finally:
        app.close()
