"""Position identities survive shared-store replay without partial quantity commits."""
import sqlite3
from types import SimpleNamespace
import pytest
from culsma_os.resource_manager.repository import SqliteInventoryUsageRepository
from culsma_os.resource_manager.interactors import InventoryUsageInteractor


def test_shared_history_survives_reopen_and_partitions_mode(tmp_path):
    path, lock = tmp_path/'station.db', tmp_path/'station.lock'
    repo = SqliteInventoryUsageRepository(sqlite3.connect(path))
    repo.record_usage('legacy', 'robot', {'small':56}, mode='physical')
    repo.record_usage('new', 'robot', {'small':1}, mode='physical', positions={'small':['65']})
    repo.record_usage('sim', 'robot', {'small':1}, positions={'small':['1']})
    repo.close()
    repo = SqliteInventoryUsageRepository(sqlite3.connect(path))
    usage = InventoryUsageInteractor(repo)
    assert usage.position_history('robot', 'physical') == [
        {'consumption':{'small':56}, 'positions':{}},
        {'consumption':{'small':1}, 'positions':{'small':['65']}}]
    repo.record_usage('new', 'robot', {'small':1}, mode='physical', positions={'small':['65']})
    assert usage.known('robot', mode='physical') == {'small':57}
    with pytest.raises(ValueError, match='POSITIONS_CONFLICT'):
        repo.record_usage('new', 'robot', {'small':1}, mode='physical', positions={'small':['66']})
    assert usage.known('robot', mode='physical') == {'small':57}
    repo.close()


def test_invalid_positions_are_rejected_before_quantity_write(tmp_path):
    repo = SqliteInventoryUsageRepository(sqlite3.connect(':memory:'))
    usage = InventoryUsageInteractor(repo)
    receipt = SimpleNamespace(mode='physical', evidence_id='e', consumed_resources={'small':2},
                              payload={'consumable_positions':{'small':['65','65']}})
    with pytest.raises(ValueError, match='POSITIONS_INVALID'):
        usage.record(receipt, 'robot')
    assert usage.known('robot', mode='physical') == {}
    assert usage.position_history('robot', 'physical') == []
    receipt.payload['consumable_positions']['small'] = ['65','66']
    usage.record(receipt, 'robot')
    assert usage.known('robot', mode='physical') == {'small':2}
    repo.close()


def test_position_write_failure_rolls_back_quantity(tmp_path):
    repo = SqliteInventoryUsageRepository(sqlite3.connect(':memory:'))
    repo.connection.execute("CREATE TRIGGER fail_positions BEFORE INSERT ON os_station_usage_positions BEGIN SELECT RAISE(ABORT, 'fixture failure'); END")
    with pytest.raises(sqlite3.IntegrityError, match='fixture failure'):
        repo.record_usage('e', 'robot', {'small':1}, mode='physical', positions={'small':['65']})
    assert repo.usage('robot', mode='physical') == {}
    assert repo.position_history('robot', 'physical') == []
    repo.close()
