"""Instrument receipt checks independent of a device connection."""
from copy import deepcopy
from dataclasses import replace
import sqlite3

import pytest

from culsma_os.device_manager.instruments.receipts import InstrumentReceipts
from culsma_os.device_manager.instruments.magnet.receipts import MagneticReleaseReceipt
from culsma_os.device_manager.instruments.plate_transport.receipts import MovementReceipt
from culsma_os.event_journal.interactors.evidence import EvidenceInteractor
from culsma_os.event_journal.models import AttemptRecord, ExecutionEvidence
from culsma_os.event_journal.repositories.evidence import SqliteEvidenceRepository


@pytest.mark.parametrize('mode', ['physical', 'simulation'])
def test_transport_requires_matching_proof(mode):
    intent = dict(step_id='s', labware='plate', source='A', destination='B', position_revision=1)
    description = dict(operation_kind='labware_move', motion_intent=intent, required_access=['open'])
    attempt = AttemptRecord('a', 'r', 'e', mode, {'description': description})
    fields = MovementReceipt.batch_fields(description)
    assert fields == {'request': intent, 'phases': {'move': 'returned'}}
    payload = dict(fields, operation_kind='labware_move', completed_access=['open'])
    fact = ExecutionEvidence('id', 'r', 'e', 'a', mode, 'completed', payload, {})
    assert MovementReceipt.is_move_attempt(attempt)
    assert MovementReceipt.validate_completion(attempt, fact) == intent
    assert attempt.matches_evidence(fact)
    assert not attempt.matches_evidence(None)
    for field in ('run_id', 'effect_id', 'attempt_id', 'mode'):
        value = ('simulation' if mode == 'physical' else 'physical') if field == 'mode' else 'other'
        other = replace(fact, **{field: value})
        assert not attempt.matches_evidence(other)
        with pytest.raises(ValueError, match='MOTION_COMPLETION_UNCONFIRMED'):
            MovementReceipt.validate_completion(attempt, other)
    for key in ('operation_kind', 'completed_access', 'phases', 'request'):
        incomplete = deepcopy(payload)
        del incomplete[key]
        with pytest.raises(ValueError, match='MOTION_COMPLETION_UNCONFIRMED'):
            MovementReceipt.validate_completion(attempt, replace(fact, payload=incomplete))
    for other in (None, replace(fact, outcome='unknown'), replace(fact, outcome='rejected')):
        with pytest.raises(ValueError, match='MOTION_COMPLETION_UNCONFIRMED'):
            MovementReceipt.validate_completion(attempt, other)
    with pytest.raises(ValueError, match='MOTION_COMPLETION_UNCONFIRMED'):
        MovementReceipt.validate_completion(replace(attempt, mode='invalid'), replace(fact, mode='invalid'))


@pytest.mark.parametrize('kind, phase', [('remove_labware', 'verify_removed'),
    ('driver_managed_removal', 'verify_removed'), ('disengage', 'disengage')])
def test_release_proof_matches_retained_condition(kind, phase):
    activation = AttemptRecord('a', 'r', 'e', 'physical', {'step_id': 's', 'description':
        {'retained_condition': {'release_kind': kind}, 'module_id': 'm'}})
    description = dict(operation_kind='magnetic_release', module_id='m',
                       request={'producer_step_id': 's'}, phases={phase: 'returned'})
    fields = MagneticReleaseReceipt.batch_fields(description)
    assert fields == {k: description[k] for k in ('module_id', 'request', 'phases')}
    payload = dict(fields, operation_kind='magnetic_release')
    assert MagneticReleaseReceipt.confirms_release(activation, payload)
    payload['request']['producer_step_id'] = 'another'
    assert not MagneticReleaseReceipt.confirms_release(activation, payload)
    assert description['request']['producer_step_id'] == 's'


def test_new_action_can_add_fields_and_request_posting_without_journal_branches():
    class ExampleReceipt:
        operation_kind = 'example'
        requires_posting = True

        @staticmethod
        def batch_fields(description):
            return dict(example=description.pop('value'), shared_evidence_id='wrong',
                        root_effect_id='wrong', completion_coverage='wrong', operation_kind='wrong')

    rules = InstrumentReceipts([ExampleReceipt])
    member = dict(step_id='s', effect_id='e', description=dict(operation_kind='example', value=42))
    parent = AttemptRecord('a', 'r', 'root', 'physical', {'device_id': 'd', 'description':
        {'operation_kind': 'batch', 'execution_batch': {'members': [member]}}})
    assert not rules.requires_posting(parent)
    assert rules.batch_fields({'operation_kind': 'plain'}) == {}
    db = sqlite3.connect(':memory:')
    try:
        repo = SqliteEvidenceRepository(db, requires_posting=rules.requires_posting)
        journal = EvidenceInteractor(repo, None, batch_fields=rules.batch_fields)
        repo.record_intent(parent)
        with pytest.raises(ValueError, match='BATCH_MEMBER_EVIDENCE_INCOMPLETE'):
            journal.project_batch_member(parent, member)
        assert repo.find_attempt('e') is None
        journal.ingest(ExecutionEvidence('proof', 'r', 'root', 'a', 'physical', 'completed', {}, {}))
        child, fact = journal.project_batch_member(parent, member)
        assert child.context['description'] == member['description'] == {'operation_kind': 'example', 'value': 42}
        assert fact.payload == dict(operation_kind='example', example=42, shared_evidence_id='proof',
                                    root_effect_id='root', completion_coverage='derived_from_batch')
        assert rules.requires_posting(child)
        pending, = journal.pending_for_device('d')
        assert pending.attempt == child
        with db:
            db.execute('DROP TABLE os_open_attempts')
        upgraded = SqliteEvidenceRepository(db, requires_posting=rules.requires_posting)
        assert upgraded.pending_for_device('d') == (pending,)
        upgraded.acknowledge(child.attempt_id)
        assert upgraded.pending_for_device('d') == ()
    finally:
        db.close()
