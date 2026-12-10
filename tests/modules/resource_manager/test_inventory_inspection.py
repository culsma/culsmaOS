import json
import sqlite3

from culsma_os.resource_manager.repository import InventoryInspectionRepository
from culsma_os.storage import ReadOnlyDatabaseSnapshot


def test_missing_inventory_is_unavailable_without_creating_a_database(tmp_path):
    path = tmp_path / 'missing.sqlite3'
    with ReadOnlyDatabaseSnapshot(path) as snapshot:
        inventory = InventoryInspectionRepository(snapshot)
        assert not inventory.available()
        assert inventory.usage() == []
        assert inventory.supply_loads() == []
    assert not path.exists()


def test_inventory_reads_legacy_usage_and_loads_without_workspace_tables(tmp_path):
    path = tmp_path / 'stock.sqlite3'
    load = {'request_id': 'replacement', 'resource_id': 'tips', 'positions': ['65'], 'baseline': 2}
    with sqlite3.connect(path) as connection:
        connection.execute('CREATE TABLE os_station_usage(evidence_id TEXT PRIMARY KEY, device_id TEXT, consumption TEXT)')
        connection.execute('INSERT INTO os_station_usage VALUES(?,?,?)', ('receipt', 'scope', '{"tips":2}'))
        connection.execute('CREATE TABLE os_supply_loads(sequence INTEGER PRIMARY KEY, record TEXT)')
        connection.execute('INSERT INTO os_supply_loads VALUES(?,?)', (1, json.dumps(load)))
    before = path.read_bytes()
    with ReadOnlyDatabaseSnapshot(path) as snapshot:
        inventory = InventoryInspectionRepository(snapshot)
        assert inventory.available()
        assert inventory.usage() == [{'evidence_id': 'receipt', 'device_id': 'scope',
                                     'consumption': {'tips': 2}, 'mode': 'simulation'}]
        assert inventory.supply_loads() == [load]
    assert path.read_bytes() == before
