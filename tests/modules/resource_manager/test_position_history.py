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


def test_reconciliation_compares_quantity_positions_mode_and_device_without_mutating():
    repo = SqliteInventoryUsageRepository(sqlite3.connect(':memory:'))
    inventory = InventoryUsageInteractor(repo)
    fact = SimpleNamespace(evidence_id='id', mode='physical', consumed_resources={'box': 1},
                           payload={'consumable_positions': {'box': ['9']}})
    try:
        assert not inventory.recorded(fact, 'robot')
        repo.record_usage('id', 'robot', {'box': 1}, mode='physical')
        assert not inventory.recorded(fact, 'robot')
        inventory.record(fact, 'robot')
        before = repo.connection.total_changes
        assert inventory.recorded(fact, 'robot')
        assert not inventory.recorded(fact, 'other')
        assert not repo.matches_usage('id', 'robot', {'box': 2}, 'physical', {'box': ['9']})
        assert not repo.matches_usage('id', 'robot', {'box': 1}, 'simulation', {'box': ['9']})
        assert not repo.matches_usage('id', 'robot', {'box': 1}, 'physical', {'box': ['10']})
        assert repo.connection.total_changes == before
    finally:
        repo.close()


def test_upgrade_materializes_only_latest_load_and_active_positions_once(tmp_path):
    import json
    from culsma_os.resource_manager.repository import SqliteSupplyLoadRepository
    path = tmp_path / 'old.sqlite3'
    with sqlite3.connect(path) as db:
        db.executescript('''
            CREATE TABLE os_station_usage(evidence_id TEXT PRIMARY KEY,device_id TEXT,consumption TEXT,mode TEXT);
            CREATE TABLE os_station_usage_positions(evidence_id TEXT PRIMARY KEY,positions TEXT);
            CREATE TABLE os_supply_loads(sequence INTEGER PRIMARY KEY,request_id TEXT,device_id TEXT,record TEXT);
        ''')
        for index, identity in enumerate(('old','pick','a:stop')):
            db.execute('INSERT INTO os_station_usage VALUES(?,?,?,?)', (identity,'robot','{"a":1}','physical'))
            db.execute('INSERT INTO os_station_usage_positions VALUES(?,?)',
                       (identity,json.dumps({'a':[str(index + 1)]})))
        for key, baseline in [('original',0),('refill',1)]:
            record = dict(device_id='robot',mode='physical',resource_id='a',status='applied',
                          request_id=key,positions=['1','2','3'],baseline=baseline)
            db.execute('INSERT INTO os_supply_loads(request_id,device_id,record) VALUES(?,?,?)',
                       (key,'robot',json.dumps(record)))
    with sqlite3.connect(path) as db:
        repo = SqliteSupplyLoadRepository(db)
        row = repo.stock.current('robot','physical')['a']
        assert row['total'] == 3 and row['reserved'] == 1
        assert row['remaining'] == 1 and row['available'] == ['1']
        assert row['load']['request_id'] == 'refill' and row['blocked'] == ['2','3']
        assert not repo.stock.current('robot','simulation')
    with sqlite3.connect(path) as db:
        sql = []
        db.set_trace_callback(sql.append)
        assert SqliteInventoryUsageRepository(db).stock.current('robot','physical')['a'] == row
        assert not any('FROM os_station_usage ' in q or 'FROM os_supply_loads ' in q for q in sql)


def test_partial_pool_never_infers_loaded_positions_from_installation_choices():
    repo = SqliteInventoryUsageRepository(sqlite3.connect(':memory:'))
    repo.stock.configure('robot','physical',{'a':2}, {'a':['1','2','3']})
    repo.record_usage('pick','robot',{'a':1}, 'physical')
    row = repo.stock.current('robot','physical')['a']
    assert row['remaining'] == 1 and row['available'] is None
    repo.record_usage('pick','robot',{'a':1}, 'physical', {'a':['3']})
    row = repo.stock.current('robot','physical')['a']
    assert row['blocked'] == ['3'] and row['remaining'] == 1
    assert row['available'] is None
    repo.close()


def test_returns_are_evidence_scoped_and_replayable(tmp_path):
    path = tmp_path / 'ledger.db'
    repo = SqliteInventoryUsageRepository(sqlite3.connect(path))
    usage = InventoryUsageInteractor(repo)
    fact = SimpleNamespace(evidence_id='id', mode='simulation', consumed_resources={'rack': 1},
                           payload={'consumable_positions': {'rack': ['B5']}})
    for invalid in ({'other': ['B5']}, {'rack': ['B6']}, {'rack': ['B5', 'B5']}, {'rack': 'B5'}):
        fact.payload['returned_tip_positions'] = invalid
        with pytest.raises(ValueError, match='RETURNS_INVALID'):
            usage.record(fact, 'robot')
        assert usage.known('robot') == {}
    fact.payload['returned_tip_positions'] = {'rack': ['B5']}
    usage.record(fact, 'robot')
    with repo.connection:
        repo.connection.execute('DELETE FROM os_stock_initialized')
    repo.close()
    repo = SqliteInventoryUsageRepository(sqlite3.connect(path))
    usage = InventoryUsageInteractor(repo)
    assert repo.stock.current('robot', 'simulation')['rack']['returned_tip_positions'] == ['B5']
    assert repo.stock.current('robot', 'physical') == {}
    del fact.payload['returned_tip_positions']
    assert not usage.recorded(fact, 'robot')
    with pytest.raises(ValueError, match='RETURNS_CONFLICT'):
        usage.record(fact, 'robot')
    assert usage.known('robot') == {'rack': 1}
    repo.close()
