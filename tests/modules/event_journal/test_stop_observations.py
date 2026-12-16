import sqlite3
from contextlib import nullcontext
from types import SimpleNamespace
from culsma_os.system.state.manager import SystemStateManager
from culsma_os.system.state.ownership import StateScope
from culsma_os.system.state.consumables import ConsumableUsage
from unittest.mock import Mock
import pytest
from culsma_os.event_journal.repositories.evidence import SqliteEvidenceRepository
from culsma_os.event_journal.interactors.evidence import EvidenceInteractor
from culsma_os.event_journal.models import AttemptRecord, ExecutionEvidence


def stop_manager(evidence, usage, mode='physical'):
    device = SimpleNamespace(device_id='robot', mode=mode, simulation_scope='station')
    inspection = SimpleNamespace(store=SimpleNamespace(scope=StateScope('test', None)))
    return SystemStateManager(inspection, device=device, evidence=evidence, usage=usage)


def test_stop_observation_is_separate_durable_and_reserves_unknown_consumption():
    db = sqlite3.connect(':memory:')
    repository = SqliteEvidenceRepository(db)
    journal = EvidenceInteractor(repository, Mock())
    manager = stop_manager(evidence=journal, usage=ConsumableUsage(
        Mock(recorded=Mock(return_value=False)), SimpleNamespace(guard=nullcontext, get=lambda run: SimpleNamespace(station_id='test'))))
    attempt = AttemptRecord('attempt', 'run', 'effect', 'physical',
        {'device_id': 'robot', 'description': {'resource_requirements': {'tips': 2}}})
    repository.record_intent(attempt)
    receipt = ExecutionEvidence('receipt', 'run', 'effect', 'attempt', 'physical', 'unknown', {}, {'tips': 1})
    journal.ingest(receipt)
    proof = {'attempt_id': 'attempt', 'mode': 'physical', 'state': 'stopped', 'evidence_ref': 'agent-job'}
    assert not journal.cancellation_requested('run')
    with pytest.raises(ValueError, match='ATTEMPT_STOP_INVALID'):
        manager.apply_stop(attempt, proof)
    journal.request_cancellation('run')
    journal.request_cancellation('run')
    assert journal.cancellation_requested('run')
    stop = manager.apply_stop(attempt, proof)
    assert stop['reserved_consumption'] == {'tips': 1}
    assert manager.apply_stop(attempt, proof) == stop
    assert journal.find_stop('attempt') == stop
    assert journal.find_evidence('effect') == receipt
    assert journal.known_consumption('robot', 'physical') == {'tips': 2}
    assert repository.find_stop('missing') is None
    with pytest.raises(ValueError, match='ATTEMPT_STOP_CONFLICT'):
        repository.record_stop('attempt', {**stop, 'mode': 'simulation'})
    restarted = EvidenceInteractor(SqliteEvidenceRepository(db), Mock(), Mock())
    restarted.usage.record.assert_not_called()
    # An empty replacement ledger must import even receipts already closed in the old one.
    restarted.usage.source_imported.return_value = False
    restarted.usage.recorded.return_value = False
    stop_manager(evidence=restarted, usage=ConsumableUsage(
        restarted.usage, SimpleNamespace(guard=nullcontext, get=lambda run: SimpleNamespace(station_id='test')), source='old-run-store')).restore('robot')
    assert restarted.usage.record.call_count == 2
    assert restarted.find_stop('attempt') == stop
    db.close()


@pytest.mark.parametrize('field,value', [('attempt_id', 'other'), ('mode', 'physical'), ('state', 'running')])
def test_stop_must_match_attempt(field, value):
    repository = SqliteEvidenceRepository(sqlite3.connect(':memory:'))
    journal = EvidenceInteractor(repository, Mock())
    manager = stop_manager(mode='simulation', evidence=journal, usage=ConsumableUsage(
        Mock(recorded=Mock(return_value=False)), SimpleNamespace(guard=nullcontext, get=lambda run: SimpleNamespace(station_id='test'))))
    attempt = AttemptRecord('a', 'r', 'e', 'simulation', {'description': {}, 'device_id': 'robot'})
    repository.record_intent(attempt)
    journal.request_cancellation('r')
    proof = {'attempt_id': 'a', 'mode': 'simulation', 'state': 'stopped', 'evidence_ref': 'job', field: value}
    with pytest.raises(ValueError, match='ATTEMPT_STOP_INVALID'):
        manager.apply_stop(attempt, proof)


def test_stop_preserves_reserved_addresses_separately_from_observed_pickups(tmp_path):
    from culsma_os.resource_manager.repository import SqliteInventoryUsageRepository
    from culsma_os.resource_manager.interactors import InventoryUsageInteractor
    station = SqliteInventoryUsageRepository(sqlite3.connect(':memory:'))
    repository = SqliteEvidenceRepository(sqlite3.connect(':memory:'))
    journal = EvidenceInteractor(repository, Mock(), InventoryUsageInteractor(station))
    attempt = AttemptRecord('attempt', 'run', 'effect', 'physical', {'device_id':'robot', 'description':{
        'resource_requirements':{'small':2,'large':1},
        'resource_positions':{'small':['65','66'],'large':['1']}}})
    repository.record_intent(attempt)
    receipt = ExecutionEvidence('receipt', 'run', 'effect', 'attempt', 'physical', 'unknown',
                                {'consumable_positions':{'small':['65']}}, {'small':1})
    manager = stop_manager(evidence=journal, usage=ConsumableUsage(
        journal.usage, SimpleNamespace(guard=nullcontext, get=lambda run: SimpleNamespace(station_id='test'))))
    manager.apply(receipt)
    journal.request_cancellation('run')
    stop = manager.apply_stop(attempt, {'attempt_id':'attempt','mode':'physical','state':'stopped','evidence_ref':'job'})
    assert stop['reserved_positions'] == {'small':['66'],'large':['1']}
    assert stop['reserved_consumption'] == {'small':1,'large':1}
    assert journal.find_evidence('effect').consumed_resources == {'small':1}
    expected = [{'consumption':{'small':1}, 'positions':{'small':['65']}},
                {'consumption':{'small':1,'large':1}, 'positions':{'small':['66'],'large':['1']}}]
    assert journal.consumable_position_history('robot','physical') == expected
    assert journal.consumable_position_history('robot','physical','run') == expected
    manager.restore('robot')
    assert journal.consumable_position_history('robot','physical') == expected
    assert journal.consumable_position_history('robot','simulation') == []
    station.close()


@pytest.mark.parametrize('owners, returned, active, picked, expected', [
    (['a','b','c'], [], ['a'], [], ['61']),
    (['a','b','c'], [], ['a'], ['61'], []),
    (['a','b','c'], ['a'], ['b'], ['61'], ['62']),
    (['a','b','c'], ['a'], ['b'], ['61','62'], []),
    (['a','b','c'], ['a'], ['b'], [], ['61','62']),
    (['a','b','b'], ['a'], ['b'], ['61'], ['62','63']),
    (['a','b','c'], ['a'], ['b','c'], ['61'], ['62','63']),
    (['c','c','c'], ['a'], ['b'], [], []),
    # Unverifiable boundaries, incomplete plans and conflicting pickups retain the maximum.
    (['a','b','c'], ['a'], ['c'], ['61'], ['62','63']),
    (['a','b','c'], ['a'], ['b'], ['63'], ['61','62']),
    (['a','b'], ['a'], ['b'], ['61'], ['62','63']),
    (['a','c','b'], ['a'], ['b'], ['61'], ['62','63']),
    (None, ['a'], ['b'], ['61'], ['62','63']),
])
def test_stopped_method_limits_reservations_to_started_steps(owners, returned, active, picked, expected):
    description = {
        'member_step_ids': ['a','b','c'],
        'execution_batch': {'members': [{'step_id': step} for step in 'abc']},
        'resource_requirements': {'rack': 3}, 'resource_positions': {'rack': ['61','62','63']}}
    if owners is not None:
        description['resource_step_ids'] = {'rack': owners}
    attempt = AttemptRecord('job', 'run', 'effect', 'simulation', {'description': description})
    candidate = {'state': 'stopped', 'attempt_id': 'job', 'evidence_ref': 'trace',
                 'returned_step_ids': returned, 'interrupted_step_ids': active}
    receipt = ExecutionEvidence('receipt', 'run', 'effect', 'job', 'simulation', 'unknown',
        {'restart_candidate': candidate, 'consumable_positions': {'rack': picked}}, {'rack': len(picked)})
    proof = {'restart_candidate': candidate} if returned else {}
    if not returned:
        assert attempt.stop_boundary(receipt) == candidate
        assert attempt.restart_candidate(receipt) is None
    counts, positions = ConsumableUsage.stop_reservation(attempt, proof, receipt)
    assert counts.get('rack', 0) == len(expected)
    assert positions.get('rack', []) == expected
    assert description['resource_positions']['rack'] == ['61','62','63']


def test_upgrade_preserves_pending_receipts_and_unresolved_attempts_across_reopen(tmp_path):
    import json
    from dataclasses import asdict
    path = tmp_path / 'old.sqlite3'
    with sqlite3.connect(path) as db:
        db.executescript('''
            CREATE TABLE os_attempts(attempt_id TEXT PRIMARY KEY,effect_id TEXT UNIQUE,record TEXT);
            CREATE TABLE os_evidence(evidence_id TEXT PRIMARY KEY,effect_id TEXT UNIQUE,record TEXT);
        ''')
        for identity in ('waiting','unknown','no-change','unposted'):
            attempt = AttemptRecord(identity,'run',identity,'simulation',{'device_id':'robot'})
            db.execute('INSERT INTO os_attempts VALUES(?,?,?)', (identity,identity,json.dumps(asdict(attempt))))
            if identity != 'waiting':
                fact = ExecutionEvidence(identity,'run',identity,identity,'simulation',
                                         'unknown' if identity == 'unknown' else 'completed', {},
                                         {'tips':1} if identity == 'unposted' else {})
                db.execute('INSERT INTO os_evidence VALUES(?,?,?)', (identity,identity,json.dumps(asdict(fact))))
    with sqlite3.connect(path) as db:
        repo = SqliteEvidenceRepository(db)
        assert set(db.execute('SELECT attempt_id FROM os_open_attempts')) == {('waiting',),('unknown',),('unposted',)}
        repo.acknowledge('unposted')
        repo.acknowledge('unknown')
    with sqlite3.connect(path) as db:
        SqliteEvidenceRepository(db)
        assert set(db.execute('SELECT attempt_id FROM os_open_attempts')) == {('waiting',),('unknown',)}
        assert db.execute('SELECT count(*) FROM os_evidence').fetchone() == (3,)
