"""Station and simulator identities are independent, including across cold starts."""
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import sqlite3

import pytest

from culsma_os.bootstrap import OSApplicationFactory
from culsma_os.driver_framework.execution_mode import ExecutionMode, ExecutionSelection
from culsma_os.program_manager.models import HostBuildContext
from culsma_os.system.state.storage import StationPathInteractor, SystemStateStore


@pytest.fixture
def context(tmp_path):
    return HostBuildContext(tmp_path / 'run.sqlite3', 'test', None, tmp_path / 'artifacts',
                            station_id='lab', station_root=tmp_path / 'stations',
                            execution_selection=ExecutionSelection(ExecutionMode.SIMULATION, 'vendor'))


def test_storage_owns_the_station_scope_and_reuses_physical_database(context, monkeypatch):
    paths = StationPathInteractor()
    env_context = replace(context, station_id=None, station_root=None)
    bound = paths.bind(env_context)
    monkeypatch.setenv('CULSMA_OS_STATION_ID', 'changed')
    monkeypatch.setenv('CULSMA_OS_STATION_ROOT', str(context.station_root))
    assert bound.station_id == 'test-station' and paths.station_root(bound) != context.station_root
    assert paths.device_state_directory(bound) == bound.device_state_dir
    assert paths.host_lock_path(bound) == paths.legacy_database_path(bound).with_suffix('.host.lock')
    physical = SystemStateStore.for_context(replace(context, execution_selection=ExecutionSelection(ExecutionMode.PHYSICAL)))
    legacy = SystemStateStore.for_context(replace(context, execution_selection=None))
    vendor = SystemStateStore.for_context(context)
    model = SystemStateStore.for_context(replace(
        context, execution_selection=ExecutionSelection(ExecutionMode.SIMULATION, 'model')))
    assert vendor.local.path == model.local.path == physical.local.path == legacy.local.path
    assert physical.local.path == context.database_path
    assert physical.legacy_station == context.station_root / (sha256(b'lab').hexdigest() + '.sqlite3')
    assert vendor.dispatch_lock_path == physical.dispatch_lock_path == physical.legacy_station.with_suffix('.dispatch.lock')
    assert len({physical.local.environment, vendor.local.environment, model.local.environment}) == 3
    assert len({physical.scope.system_id, vendor.scope.system_id, model.scope.system_id}) == 3
    assert vendor.legacy_simulation == context.station_root / 'simulation/station-lab/simulator-vendor.sqlite3'
    assert not context.station_root.exists()


def test_virtual_workflow_settings_survive_reopen_and_never_adopt_unscoped_settings(context):
    from culsma_os.lifecycle_manager.repository import SqliteWorkflowSimulationSettingRepository
    first = SystemStateStore.for_context(context)
    other = SystemStateStore.for_context(replace(context,
        execution_selection=ExecutionSelection(ExecutionMode.SIMULATION, 'model')))
    with closing(first.open()) as db, db:
        db.execute('CREATE TABLE os_workflow_simulation_settings(driver TEXT PRIMARY KEY, enabled INTEGER, revision INTEGER)')
        db.execute("INSERT INTO os_workflow_simulation_settings VALUES('test',1,5)")
    with closing(first.open()) as db:
        settings = SqliteWorkflowSimulationSettingRepository(db, 'test')
        assert settings.read() == {'enabled': False, 'revision': 0}
        assert settings.update(True, 0) == {'enabled': True, 'revision': 1}
    with closing(other.open()) as db:
        assert SqliteWorkflowSimulationSettingRepository(db, 'test').read() == {'enabled': False, 'revision': 0}
    with closing(first.open()) as db:
        assert SqliteWorkflowSimulationSettingRepository(db, 'test').read() == {'enabled': True, 'revision': 1}
        assert db.execute("SELECT enabled,revision FROM os_workflow_simulation_settings WHERE environment=''").fetchone() == (1, 5)


def test_simulation_keys_do_not_alias_or_escape_the_station_root(context):
    paths = StationPathInteractor()
    keys = ('A', 'a', '~A', '../a', '..\\a', '%2fa', '/a', 'CON', '\u5de5\u4f4d', 'a' * 310, 'a' * 309 + 'b')
    assert len({paths.scope_key(name).casefold() for name in keys}) == len(keys)
    assert all(len(part) < 160 for part in paths.scope_path('station', keys[-1]).parts)
    locations = [paths.simulation_path(replace(context, station_id=name), simulator)
                 for name in keys for simulator in keys]
    assert len({str(p).casefold() for p in locations}) == len(keys) ** 2
    assert all(p.resolve().is_relative_to(context.station_root.resolve()) for p in locations)
    assert not context.station_root.exists()


def test_simulated_writes_and_snapshots_use_the_same_isolated_store(context):
    first = SystemStateStore.for_context(context)
    second = SystemStateStore.for_context(replace(context, station_id='other'))
    from culsma_os.system.state.storage.positions import SqliteLabwarePositionRepository
    with closing(first.open()) as db:
        SqliteLabwarePositionRepository(db).initialize('robot', 'v1', {'plate': 'A'})
    assert first.local.path == second.local.path == context.database_path
    for store, expected in ((first, (('robot',),)), (second, ())):
        with store.read():
            assert store.local.active
            assert store.local.scoped_rows('os_labware_positions',
                'SELECT device_id FROM os_labware_positions WHERE {scope}') == expected


def test_unowned_shared_simulation_is_preserved_without_assigning_it_to_any_station(context):
    context.station_root.mkdir()
    previous = context.station_root / ('motion-simulation-' + sha256(b'vendor').hexdigest()[:12] + '.sqlite3')
    with closing(sqlite3.connect(previous)) as old, old:
        old.execute('CREATE TABLE os_workspace_updates(request_id TEXT PRIMARY KEY)')
        old.execute("INSERT INTO os_workspace_updates VALUES('unattributed')")
    before = previous.read_bytes()
    for name in ('one', 'two'):
        with pytest.warns(RuntimeWarning, match='no station identity'):
            store = SystemStateStore.for_context(replace(context, station_id=name))
        with closing(store.open()) as motion:
            assert not motion.execute("SELECT name FROM sqlite_master WHERE name='os_workspace_updates'").fetchall()
    assert previous.read_bytes() == before


def test_resident_default_selection_matches_explicit_worker_without_a_config_file(context):
    class DefaultProvider:
        def execution_implementations(self):
            raise AssertionError('Inspection should not build the simulator')

        def legacy_execution_selection(self, configuration):
            assert configuration == {}
            return {'mode': 'simulation', 'simulator': 'vendor'}

    apps = OSApplicationFactory({})
    store = apps.inspection_store(replace(context, execution_selection=None), DefaultProvider())
    assert store.local.path == SystemStateStore.for_context(context).local.path
    inspector = apps.inspector_from_store(store, None)
    assert inspector.state.inspection.store is store
    assert inspector.execute()['devices'] == []
    assert not context.station_root.exists()


def test_run_store_upgrade_preserves_old_paths_and_scopes_new_ones(context):
    from culsma_os.scheduler.access.storage.reservations import SqliteRunReservationRepository
    from culsma_os.system.state.storage.current_state import SqliteStateInspectionRepository

    first = SystemStateStore.for_context(context)
    second = SystemStateStore.for_context(replace(context,
        execution_selection=ExecutionSelection(ExecutionMode.SIMULATION, 'second')))
    with closing(first.open()) as db, db:
        db.execute('CREATE TABLE os_run_stores(path TEXT PRIMARY KEY)')
        db.execute("INSERT INTO os_run_stores VALUES('legacy')")
    for store, expected in [(first, ['legacy']), (second, ['legacy']), (first, ['legacy', 'vendor'])]:
        inspector = SqliteStateInspectionRepository(store.local, scope=store.scope)
        with store.read():
            assert inspector.run_stores() == expected
        with closing(SqliteRunReservationRepository(store.open(), store.dispatch_lock_path,
                                                     scope=store.scope)) as repo:
            assert list(repo.run_stores()) == expected
            if len(expected) == 1:
                name = store.scope.simulator
                reservation = repo.claim(store.scope.station_id, name, 'worker', name, ())
                repo.release_run(reservation, {})
        with store.read():
            assert inspector.run_stores() == sorted({'legacy', store.scope.simulator})


def test_attempt_ownership_is_fixed_at_admission_and_checked_as_a_whole(context):
    from types import SimpleNamespace
    from culsma_os.device_manager.models import DeviceConfigurationSnapshot
    from culsma_os.event_journal.models import AttemptRecord

    scope = SystemStateStore.for_context(context).scope
    device = DeviceConfigurationSnapshot('robot', 'simulation', 'v1', ())
    owner = scope.owner(device)
    assert owner == {'station_id': 'lab', 'simulator': 'vendor', 'scope': 'station'}
    attempt = AttemptRecord('a', 'r', 'e', 'simulation', {'device_id': 'robot', 'state_owner': owner})
    occupancy = SimpleNamespace(get=lambda run: SimpleNamespace(station_id='lab'))
    assert scope.selector(device, occupancy)(attempt)
    assert not replace(scope, station_id='other').owns(attempt, device)
    assert not replace(scope, simulator='other').owns(attempt, device)
    assert not scope.owns(attempt, replace(device, simulation_scope='run'))
    assert not scope.owns(attempt, replace(device, device_id='other'))
    physical = replace(device, mode='physical')
    assert not scope.owns(attempt, physical)
    assert scope.import_source(physical, context.database_path) != scope.import_source(device, context.database_path)
    legacy = replace(attempt, context={'device_id': 'robot'})
    assert not scope.selector(device, occupancy)(legacy)
    assert replace(scope, simulator=None).selector(device, occupancy)(legacy)
    assert not replace(scope, simulator=None, station_id='other').selector(device, occupancy)(legacy)


def test_first_writable_host_pins_a_single_absolute_path(context):
    paths = StationPathInteractor()
    other = replace(context, database_path=context.database_path.with_name('different.sqlite3'))
    assert paths.database_path(context) == context.database_path and not paths.locator(context).exists()
    assert paths.activate(context).database_path == paths.activate(other).database_path
    assert not other.database_path.exists()
    context.database_path.rename(context.database_path.with_suffix('.offline'))
    with pytest.raises(FileNotFoundError):
        paths.activate(other)
    assert not other.database_path.exists()


def test_old_inventory_and_simulation_import_once_with_no_double_charge(context):
    from culsma_os.resource_manager.repository import SqliteInventoryUsageRepository
    from culsma_os.system.state.storage.migration import SystemDatabaseMigration
    store = SystemStateStore.for_context(context)
    originals = {}
    for path, used in ((store.legacy_station, 3), (store.legacy_simulation, 7)):
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE os_station_usage(evidence_id TEXT PRIMARY KEY,device_id TEXT,consumption TEXT)')
            db.execute('INSERT INTO os_station_usage VALUES(?,?,?)', (str(used), 'robot', '{"tips":%d}' % used))
        originals[path] = path.read_bytes()
    for _ in range(2):
        with closing(store.open()) as db:
            stock = SqliteInventoryUsageRepository(db).stock
            SystemDatabaseMigration(store).apply(db)
            assert stock.read('robot','simulation','tips')['total'] == 7
            assert db.execute('SELECT count(*) FROM os_station_usage').fetchone() == (2,)
            assert db.execute('SELECT count(*) FROM os_state_imports').fetchone() == (2,)
        default = SystemStateStore.for_context(replace(context, execution_selection=None))
        with closing(default.open()) as db:
            assert SqliteInventoryUsageRepository(db).stock.read('robot','simulation','tips')['total'] == 3
        assert all(path.read_bytes() == original for path, original in originals.items())


def test_original_station_projection_load_history_and_services_survive_import(context):
    import json
    from culsma_os.resource_manager.repository import SqliteInventoryUsageRepository
    from culsma_os.scheduler.access.storage.reservations import SqliteRunReservationRepository
    store = SystemStateStore.for_context(replace(context, execution_selection=None))
    store.legacy_station.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(store.legacy_station)) as old, old:
        old.executescript("""
            CREATE TABLE os_station_usage(evidence_id TEXT PRIMARY KEY,device_id TEXT,consumption TEXT,mode TEXT);
            CREATE TABLE os_station_usage_positions(evidence_id TEXT PRIMARY KEY,positions TEXT);
            CREATE TABLE os_current_stock(device_id TEXT,mode TEXT,resource_id TEXT,state TEXT);
            CREATE TABLE os_stock_initialized(version INTEGER PRIMARY KEY);
            CREATE TABLE os_supply_loads(sequence INTEGER PRIMARY KEY,request_id TEXT,device_id TEXT,record TEXT);
            CREATE TABLE station_floor_plan(id INTEGER PRIMARY KEY,revision INTEGER,record TEXT);
            CREATE TABLE os_station_services(request_id TEXT,identity TEXT,state TEXT,result TEXT);
            CREATE TABLE os_workflow_simulation_settings(driver TEXT,enabled INTEGER,revision INTEGER);
            INSERT INTO station_floor_plan VALUES(1,2,'{}');
            INSERT INTO os_station_services VALUES('service','{}','completed','{}');
            INSERT INTO os_workflow_simulation_settings VALUES('test',1,5);
            INSERT INTO os_stock_initialized VALUES(1);
            INSERT INTO os_station_usage VALUES('pick','robot','{"tips": 1}','physical');
            INSERT INTO os_station_usage_positions VALUES('pick','{"tips": ["1"]}');
        """)
        load = dict(request_id='box', device_id='robot', mode='physical', resource_id='tips',
                    status='applied', baseline=0, positions=['1','2'])
        current = dict(capacity=2, initial=['1','2'], total=1, consumed=1, reserved=0,
                       blocked=['1'], available=['2'], remaining=1, load=load)
        old.execute("INSERT INTO os_supply_loads VALUES(4,'box','robot',?)", (json.dumps(load),))
        old.execute("INSERT INTO os_current_stock VALUES('robot','physical','tips',?)", (json.dumps(current),))
    original = store.legacy_station.read_bytes()
    with closing(SqliteRunReservationRepository(store.open(), store.dispatch_lock_path)) as guard:
        db = guard.connection
        inventory = SqliteInventoryUsageRepository(db)
        for _ in range(2):
            OSApplicationFactory.migrate_state(store, db)
            inventory.record_usage('pick','robot',{'tips':1},'physical',{'tips':['1']})
            assert inventory.stock.read('robot','physical','tips') == current
            assert db.execute('SELECT request_id FROM os_supply_loads').fetchall() == [('box',)]
            assert db.execute('SELECT state FROM os_station_services').fetchone() == ('completed',)
            assert db.execute('SELECT revision FROM station_floor_plan').fetchone() == (2,)
            assert db.execute('SELECT enabled,revision FROM os_workflow_simulation_settings').fetchone() == (1,5)
            assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
    assert store.legacy_station.read_bytes() == original
