import sqlite3
from types import SimpleNamespace

import pytest

from culsma_os.resource_manager.repository import SqliteInventoryUsageRepository
from culsma_os.resource_manager.interactors import InventoryUsageInteractor
from culsma_os.workspace_manager.state.loading import GuardedInventoryUsageInteractor
from culsma_os.workspace_manager.state.models import ResourceConflict
from culsma_os.workspace_manager.state.occupancy_repository import SqliteRunReservationRepository
from culsma_os.workspace_manager.state.positions_repository import SqliteLabwarePositionRepository


def test_existing_stock_positions_and_occupancy_survive_independent_reopen(tmp_path):
    path = tmp_path / 'station.sqlite3'
    lock = tmp_path / 'dispatch.lock'
    occupancy = SqliteRunReservationRepository(sqlite3.connect(path), lock)
    stock = SqliteInventoryUsageRepository(sqlite3.connect(path))
    positions_connection = sqlite3.connect(path)
    positions = SqliteLabwarePositionRepository(positions_connection)
    positions.initialize('robot', 'configuration', {'plate': 'E4'})
    claimed = occupancy.claim('station', 'run-a', 'owner-a', 'run-store', ('robot',))
    stock.record_usage('pickup', 'robot', {'tips': 1}, mode='physical', positions={'tips': ['65']})
    occupancy.close()
    stock.close()
    positions_connection.close()

    occupancy = SqliteRunReservationRepository(sqlite3.connect(path), lock)
    stock = SqliteInventoryUsageRepository(sqlite3.connect(path))
    positions_connection = sqlite3.connect(path)
    try:
        positions = SqliteLabwarePositionRepository(positions_connection)
        assert positions.get('robot') == ('configuration', 0, {'plate': 'E4'})
        assert occupancy.get('run-a') == claimed
        with pytest.raises(ResourceConflict, match='RUN_RESERVATION_OCCUPIED'):
            occupancy.claim('station', 'run-b', 'owner-b', 'other-store', ('robot',))
        assert stock.position_history('robot', 'physical') == [
            {'consumption': {'tips': 1}, 'positions': {'tips': ['65']}}]
        # Replay of the same receipt cannot spend the tip again.
        stock.record_usage('pickup', 'robot', {'tips': 1}, mode='physical', positions={'tips': ['65']})
        occupancy.release_run(claimed, {'reason': 'completed'})
        assert stock.usage('robot', mode='physical') == {'tips': 1}
        assert positions.get('robot')[2] == {'plate': 'E4'}
        occupancy.claim('station', 'run-b', 'owner-b', 'other-store', ('robot',))
    finally:
        occupancy.close()
        stock.close()
        positions_connection.close()


def test_inventory_updates_use_workspace_guard_without_inventory_knowing_it(tmp_path):
    path = tmp_path / 'station.sqlite3'
    lock = tmp_path / 'dispatch.lock'
    first = SqliteRunReservationRepository(sqlite3.connect(path), lock)
    second = SqliteRunReservationRepository(sqlite3.connect(path), lock)
    stock = SqliteInventoryUsageRepository(sqlite3.connect(path))
    usage = GuardedInventoryUsageInteractor(InventoryUsageInteractor(stock), second)
    receipt = SimpleNamespace(mode='physical', evidence_id='pickup', consumed_resources={'tips': 1},
                              payload={'consumable_positions': {'tips': ['65']}})
    try:
        with first.guard():
            with pytest.raises(ResourceConflict, match='STATION_DISPATCH_ACTIVE'):
                usage.record(receipt, 'robot')
        assert usage.known('robot', mode='physical') == {}
        assert usage.position_history('robot', 'physical') == []
        usage.record(receipt, 'robot')
        assert usage.known('robot', mode='physical') == {'tips': 1}
        assert usage.position_history('robot', 'physical')[0]['positions'] == {'tips': ['65']}
    finally:
        first.close()
        second.close()
        stock.close()
