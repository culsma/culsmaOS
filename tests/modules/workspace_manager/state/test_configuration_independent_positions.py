"""Configuration changes do not change physical position facts."""
import sqlite3
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from culsma_os.workspace_manager.state.positions import LabwareMotionInteractor
from culsma_os.workspace_manager.state.positions_repository import SqliteLabwarePositionRepository


def test_initialize_and_read_inherit_positions_with_a_new_configuration():
    repo = SqliteLabwarePositionRepository(sqlite3.connect(':memory:'))
    repo.initialize('robot', 'old-configuration', {'plate': 'E3'})
    snapshot = SimpleNamespace(device_id='robot', configuration_revision='new-configuration',
                               motion_capabilities={'initial_locations': {'plate': 'E4'}})
    motion = LabwareMotionInteractor(repo, None, snapshot, 'run-store')
    evidence = SimpleNamespace(attempts_for_device=lambda _: ())
    reservations = SimpleNamespace(station_guard=nullcontext, run_stores=lambda: ())
    motion.initialize(evidence, reservations)
    assert motion.positions() == (0, {'plate': 'E3'})
    assert repo.get('robot') == ('old-configuration', 0, {'plate': 'E3'})
    snapshot.motion_capabilities = {}
    motion = LabwareMotionInteractor(repo, None, snapshot, 'run-store')
    motion.initialize(evidence, reservations)
    assert motion.positions() == (0, {'plate': 'E3'})


def test_position_write_uses_position_revision_not_configuration_identity():
    repo = SqliteLabwarePositionRepository(sqlite3.connect(':memory:'))
    repo.initialize('robot', 'old', {'plate': 'E3'})
    repo.apply('robot', 'new', {'plate': 'E4'}, 0, {'plate': 'E4'}, {'effect_id': 'move'})
    assert repo.get('robot') == ('new', 1, {'plate': 'E4'})
    with pytest.raises(ValueError, match='MOTION_POSITION_REVISION_CONFLICT'):
        repo.apply('robot', 'newer', {}, 0, {'plate': 'E3'}, {'effect_id': 'stale'})
    assert repo.get('robot') == ('new', 1, {'plate': 'E4'})
    assert repo.registration('stale') is None


def test_completed_old_attempt_can_register_after_configuration_changes():
    repo = SqliteLabwarePositionRepository(sqlite3.connect(':memory:'))
    repo.initialize('robot', 'old', {'plate': 'E3'})
    motion = LabwareMotionInteractor(repo, None, SimpleNamespace(device_id='robot',
        configuration_revision='new', motion_capabilities={'initial_locations': {'plate': 'E3'}}))
    from culsma_os.event_journal.models import AttemptRecord
    intent = {'step_id': 'move', 'labware': 'plate', 'source': 'E3',
              'destination': 'E4', 'position_revision': 0}
    attempt = AttemptRecord('attempt', 'run', 'move', 'simulation', {
        'configuration_revision': 'old', 'description': {'operation_kind': 'labware_move', 'motion_intent': intent}})
    receipt = SimpleNamespace(outcome='completed', mode='simulation', evidence_id='receipt',
        attempt_id='attempt', run_id='run', effect_id='move', payload={
            'operation_kind': 'labware_move', 'request': intent, 'phases': {'move': 'returned'}})
    assert motion.validate_completion(attempt, receipt) == intent
    motion.register(attempt, receipt)
    assert motion.positions() == (1, {'plate': 'E4'})
    motion.register(attempt, receipt)
    assert motion.positions() == (1, {'plate': 'E4'})
    assert repo.pending('robot') == ()


def test_legacy_adoption_compares_state_not_configuration_provenance():
    repo = SqliteLabwarePositionRepository(sqlite3.connect(':memory:'), run_store='old-store')
    repo.initialize('robot', 'new', {'plate': 'E3'})
    repo.adopt('robot', ('old', 0, {'plate': 'E3'}), {}, 'legacy-import')
    assert repo.get('robot') == ('new', 0, {'plate': 'E3'})
