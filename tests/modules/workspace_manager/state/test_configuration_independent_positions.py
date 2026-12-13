"""Configuration changes do not change physical position facts."""
import sqlite3
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from culsma_os.device_manager.instruments.plate_transport.receipts import MovementReceipt

from culsma_os.workspace_manager.state.labware_positions import LabwarePositions
from culsma_os.workspace_manager.state.storage.positions import SqliteLabwarePositionRepository


def test_initialize_and_read_inherit_positions_with_a_new_configuration():
    repo = SqliteLabwarePositionRepository(sqlite3.connect(':memory:'))
    repo.initialize('robot', 'old-configuration', {'plate': 'E3'})
    snapshot = SimpleNamespace(device_id='robot', configuration_revision='new-configuration',
                               motion_capabilities={'initial_locations': {'plate': 'E4'}})
    motion = LabwarePositions(repo, snapshot, 'run-store', movement=MovementReceipt)
    evidence = SimpleNamespace(pending_for_device=lambda _: ())
    reservations = SimpleNamespace(station_guard=nullcontext, run_stores=lambda: ())
    motion.initialize(evidence, reservations)
    assert motion.positions() == (0, {'plate': 'E3'})
    assert motion.manual_placement('robot') is None
    assert repo.get('robot') == ('old-configuration', 0, {'plate': 'E3'})
    snapshot.motion_capabilities = {}
    motion = LabwarePositions(repo, snapshot, 'run-store', movement=MovementReceipt)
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


@pytest.mark.parametrize('mode', ['simulation', 'physical'])
def test_completed_old_attempt_can_register_after_configuration_changes(mode):
    repo = SqliteLabwarePositionRepository(sqlite3.connect(':memory:'))
    repo.initialize('robot', 'old', {'plate': 'E3'})
    motion = LabwarePositions(repo, SimpleNamespace(device_id='robot', mode=mode,
        configuration_revision='new', motion_capabilities={'initial_locations': {'plate': 'E3'}}), movement=MovementReceipt)
    from culsma_os.event_journal.models import AttemptRecord
    intent = {'step_id': 'move', 'labware': 'plate', 'source': 'E3',
              'destination': 'E4', 'position_revision': 0}
    attempt = AttemptRecord('attempt', 'run', 'move', mode, {
        'configuration_revision': 'old', 'description': {'operation_kind': 'labware_move', 'motion_intent': intent}})
    receipt = SimpleNamespace(outcome='completed', mode=mode, evidence_id='receipt',
        attempt_id='attempt', run_id='run', effect_id='move', payload={
            'operation_kind': 'labware_move', 'request': intent, 'phases': {'move': 'returned'}})
    motion.register(attempt, receipt)
    assert MovementReceipt.validate_completion(attempt, receipt) == intent
    assert motion.positions() == (1, {'plate': 'E4'})
    motion.register(attempt, receipt)
    assert motion.positions() == (1, {'plate': 'E4'})
    assert repo.pending('robot') == ()


def test_legacy_adoption_compares_state_not_configuration_provenance():
    repo = SqliteLabwarePositionRepository(sqlite3.connect(':memory:'), run_store='old-store')
    repo.initialize('robot', 'new', {'plate': 'E3'})
    repo.adopt('robot', ('old', 0, {'plate': 'E3'}), {}, 'legacy-import')
    assert repo.get('robot') == ('new', 0, {'plate': 'E3'})


def test_legacy_verification_is_scoped_and_invalidated_by_archived_position_or_proof_change():
    db = sqlite3.connect(':memory:')
    source = sqlite3.connect(':memory:')
    try:
        archived = SqliteLabwarePositionRepository(source)
        archived.initialize('robot', 'original', {'plate': 'E3'})
        repo = SqliteLabwarePositionRepository(db, source, 'run-store')
        assert not repo.legacy_verified('robot', 'simulation')
        repo.adopt('robot', archived.get('robot'), {}, 'proof')
        repo.mark_legacy_verified('robot', 'simulation', 'proof')
        assert repo.legacy_verified('robot', 'simulation')
        assert not repo.legacy_verified('robot', 'physical')
        with source:
            source.execute("INSERT INTO os_motion_registrations VALUES('move','{}')")
        assert not repo.legacy_verified('robot', 'simulation')
        repo.mark_legacy_verified('robot', 'simulation', 'proof')
        with source:
            source.execute('UPDATE os_labware_positions SET revision=revision+1')
        assert not repo.legacy_verified('robot', 'simulation')
        assert repo.get('robot')[1:] == (0, {'plate': 'E3'})
    finally:
        source.close()
        db.close()
